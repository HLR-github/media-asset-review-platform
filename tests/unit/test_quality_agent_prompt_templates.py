"""Contract tests for P2 prompt templates and the optional DSH adapter."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

from app.quality_agent.analyzer import analyze_case
from app.quality_agent.cli import main
from app.quality_agent.constants import FAILURE_TYPES
from app.quality_agent.prompt_templates import (
    render_dsh_task,
    render_system_prompt,
    render_user_prompt,
)
from app.quality_agent.tools import WorkspaceTools

ROOT = Path(__file__).resolve().parents[2]
CACHE_LOG = "reports/agent_cases/inputs/cache_stale.pytest.log"


def test_prompt_templates_cover_schema_contract_and_have_no_placeholders():
    system = render_system_prompt()
    user = render_user_prompt(
        repo=".",
        pytest_log=CACHE_LOG,
        git_diff="reports/agent_cases/diffs/sample_cache_stale.diff",
        case_id="prompt-case-1",
        max_evidence=3,
    )
    assert len(system) > 500
    for failure_type in FAILURE_TYPES:
        assert failure_type in system
    for key in ("evidence", "needs_human_review", "actions_taken", "diagnosis", "schema_version"):
        assert key in system
    assert "prompt-case-1" in user
    assert CACHE_LOG in user
    assert "（未提供）" in user
    assert "$repo" not in user and "$pytest_log" not in user

    task = render_dsh_task(repo=".", pytest_log=CACHE_LOG, case_id="prompt-case-1")
    assert task.startswith(system.strip())
    assert "本次质量巡检任务" in task


def test_cli_prompt_renders_read_only_and_blocks_bad_paths(tmp_path, capsys):
    (tmp_path / "pytest.log").write_text("FAILED tests/test_a.py::test_a - assert 1 == 0\n")
    rc = main([
        "prompt", "--repo", str(tmp_path), "--pytest-log", "pytest.log",
        "--role", "user", "--case-id", "case-prompt",
    ])
    out = capsys.readouterr().out
    assert rc == 0
    assert "case-prompt" in out and "pytest.log" in out
    assert "质量巡检 Agent" not in out

    dest = tmp_path / "prompt.txt"
    rc = main([
        "prompt", "--repo", str(tmp_path), "--pytest-log", "pytest.log",
        "--role", "both", "--output", str(dest),
    ])
    assert rc == 0
    combined = dest.read_text(encoding="utf-8")
    assert "质量巡检 Agent" in combined and "本次质量巡检任务" in combined

    rc = main(["prompt", "--repo", str(tmp_path), "--pytest-log", "../outside.log"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "escapes" in err or "not allowed" in err


def test_dsh_adapter_dry_run_and_response_normalization(tmp_path):
    (tmp_path / "pytest.log").write_text("FAILED tests/test_a.py::test_a - assert 1 == 0\n")
    dry = subprocess.run(
        [
            sys.executable, str(ROOT / "scripts" / "run_quality_agent_harness.py"),
            "--dry-run", "--repo", str(tmp_path), "--pytest-log", "pytest.log",
        ],
        cwd=ROOT, text=True, capture_output=True, check=False,
    )
    assert dry.returncode == 0, dry.stderr
    bundle = json.loads(dry.stdout)
    assert bundle["command"][-3:] == ["--profile", "headless", "-"]
    assert "质量巡检 Agent" in bundle["prompt"]
    assert bundle["case_id"].startswith("dsh-")

    source = analyze_case(ROOT, pytest_log=CACHE_LOG)
    raw = deepcopy(source)
    raw["provider"] = "candidate-provider"
    adapter = deepcopy(raw)
    adapter.pop("actions_taken", None)
    fake = tmp_path / "fake_dsh.py"
    fake.write_text(
        "import sys\n"
        "sys.stdin.read()\n"
        f"print({json.dumps(adapter, ensure_ascii=False)!r})\n",
        encoding="utf-8",
    )
    output = tmp_path / "adapter-report.json"
    run = subprocess.run(
        [
            sys.executable, str(ROOT / "scripts" / "run_quality_agent_harness.py"),
            "--repo", str(ROOT), "--pytest-log", CACHE_LOG,
            "--dsh-command", f"{shlex.quote(sys.executable)} {shlex.quote(str(fake))}",
            "--json-out", str(output),
        ],
        cwd=ROOT, text=True, capture_output=True, check=False,
    )
    assert run.returncode == 0, run.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["provider"] == "deepseek_harness"
    assert report["needs_human_review"] is True
    assert report["actions_taken"] == []
    assert report["validation"]["schema_valid"] is True
    assert report["trace"]["adapter"] == "scripts/run_quality_agent_harness.py"


def test_extract_report_json_accepts_fenced_or_chattering_output():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "quality_agent_harness", ROOT / "scripts" / "run_quality_agent_harness.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    text = 'analysis prose\n```json\n{"failure_type":"unknown","evidence":[]}\n```\n'
    assert module.extract_report_json(text)["failure_type"] == "unknown"
    assert module.build_command("dsh")[-3:] == ["--profile", "headless", "-"]
    assert WorkspaceTools(ROOT).verify_evidence({
        "source": CACHE_LOG, "line": 1,
        "quote": Path(ROOT / CACHE_LOG).read_text(encoding="utf-8").splitlines()[0],
    })[0] is True
