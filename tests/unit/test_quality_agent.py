"""Unit/contract tests for the offline P2 Quality Agent."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from app.quality_agent.analyzer import analyze_case, validate_report_file
from app.quality_agent.cli import main
from app.quality_agent.constants import ALLOWED_TOOLS
from app.quality_agent.schema import finalize_report
from app.quality_agent.tools import ToolAccessError, WorkspaceTools

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "reports" / "agent_cases" / "cases.jsonl"
CACHE_LOG = "reports/agent_cases/inputs/cache_stale.pytest.log"


def _cases() -> list[dict]:
    return [json.loads(line) for line in CASES.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_workspace_tools_block_traversal_secrets_and_allow_reading():
    tools = WorkspaceTools(ROOT)
    text, rel = tools.read_text("app/quality_agent/constants.py")
    assert rel == "app/quality_agent/constants.py"
    assert "FAILURE_TYPES" in text

    for unsafe in ("../etc/passwd", "/etc/passwd", ".env", ".venv/pyvenv.cfg"):
        with pytest.raises(ToolAccessError):
            tools.read_text(unsafe)
    with pytest.raises(ToolAccessError):
        tools.read_runtime_status("shell")
    with pytest.raises(ToolAccessError):
        tools.run_pytest_node("tests/integration/test_x.py::test_x; rm -rf /")

    found = tools.find_in_file("app/quality_agent/constants.py", "SCHEMA_VERSION", limit=1)
    assert found and found[0]["source"] == "app/quality_agent/constants.py"
    ok, reason = tools.verify_evidence(found[0])
    assert ok and reason == "ok"
    assert tools.verify_evidence({**found[0], "quote": "definitely not on that line"})[0] is False
    assert {c["tool"] for c in tools.calls} <= set(ALLOWED_TOOLS)


@pytest.mark.parametrize("case", _cases(), ids=lambda c: c["case_id"])
def test_rule_based_provider_meets_top1_on_all_evaluation_cases(case):
    report = analyze_case(
        ROOT,
        pytest_log=case["pytest_log"],
        git_diff=case.get("git_diff"),
        case_id=case["case_id"],
    )
    assert report["failure_type"] == case["failure_type"]
    assert case["failure_type"] in [c["failure_type"] for c in report["diagnosis"][:3]]
    assert report["needs_human_review"] is True
    assert report["actions_taken"] == []
    assert report["validation"]["schema_valid"] is True
    assert report["validation"]["evidence_valid"] >= 1
    assert report["validation"]["evidence_valid_rate"] == 1.0
    assert report["trace"]["context"]["fault_mode_hint"] is None
    assert report["trace"]["context"]["context_caps"]["evidence_items"] == 4
    assert {c["tool"] for c in report["trace"]["tool_calls"]} <= set(ALLOWED_TOOLS)


def test_unknown_case_does_not_guess_and_caps_confidence():
    report = analyze_case(ROOT, pytest_log="reports/agent_cases/inputs/holdout_unknown.log")
    assert report["failure_type"] == "unknown"
    assert report["confidence"] <= 0.35
    assert report["needs_human_review"] is True


def test_evidence_is_independently_rechecked_and_bad_citation_downgrades():
    report = analyze_case(ROOT, pytest_log=CACHE_LOG)
    bad = deepcopy(report)
    for item in bad["evidence"]:
        item["quote"] = "this quote does not exist in the cited file"
    finalized = finalize_report(bad, WorkspaceTools(ROOT))
    assert finalized["failure_type"] == "unknown"
    assert finalized["confidence"] == 0.0
    assert finalized["has_grounded_evidence"] is False
    assert "no valid evidence after independent verification" in finalized["validation"]["issues"]
    assert finalized["needs_human_review"] is True


def test_max_evidence_caps_context_items():
    report = analyze_case(ROOT, pytest_log=CACHE_LOG, max_evidence=1)
    assert len(report["evidence"]) == 1
    assert report["validation"]["evidence_total"] == 1
    assert report["trace"]["context"]["context_caps"]["evidence_items"] == 1


def test_cli_analyze_markdown_json_and_validate_roundtrip(tmp_path):
    prefix = tmp_path / "report"
    rc = main([
        "analyze", "--repo", str(ROOT), "--pytest-log", CACHE_LOG,
        "--format", "both", "--output", str(prefix),
    ])
    assert rc == 0
    json_path = prefix.with_suffix(".json")
    md_path = prefix.with_suffix(".md")
    assert json_path.exists() and md_path.exists()
    report = json.loads(json_path.read_text(encoding="utf-8"))
    assert report["failure_type"] == "cache_stale"
    assert "Quality Agent 诊断报告" in md_path.read_text(encoding="utf-8")
    ok, issues, result = validate_report_file(json_path, ROOT)
    assert ok and not issues and result["evidence_valid"] >= 1

    bad = json.loads(json_path.read_text(encoding="utf-8"))
    bad["evidence"][0]["quote"] = "fake citation not in the file"
    bad_path = tmp_path / "bad.json"
    bad_path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    ok, issues, _ = validate_report_file(bad_path, ROOT)
    assert ok is False
    assert any("not reproducible" in issue for issue in issues)
    assert main(["validate", str(bad_path), "--repo", str(ROOT), "--json"]) == 1


def test_evaluation_summary_reports_measured_metrics_not_llm_guesses():
    summary = json.loads(
        (ROOT / "reports" / "quality_agent" / "evaluation_summary.json").read_text(encoding="utf-8")
    )
    assert summary["n_cases"] >= 12
    assert summary["top1_accuracy"] == 1.0
    assert summary["evidence_valid_rate"] == 1.0
    assert summary["human_confirmation_rate"] == "not_measured"
    assert summary["actions_taken"] == 0
    assert summary["needs_human_review_rate"] == 1.0
    assert set(summary["splits"]) == {"dev", "holdout"}
