"""Orchestrate a bounded Quality Agent run and its independent evidence pass."""

from __future__ import annotations

import hashlib
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.quality_agent.providers import get_provider
from app.quality_agent.providers.base import AnalysisContext
from app.quality_agent.schema import ReportSchemaError, finalize_report, validate_report_shape
from app.quality_agent.tools import ToolAccessError, WorkspaceTools


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _case_id(pytest_text: str, git_diff_text: str, app_log_text: str) -> str:
    digest = hashlib.sha256(
        ("\x00".join([pytest_text, git_diff_text, app_log_text])).encode("utf-8")
    ).hexdigest()
    return f"case-{digest[:12]}"


def analyze_case(
    repo: str | Path,
    pytest_log: str,
    *,
    git_diff: str | None = None,
    app_log: str | None = None,
    test_summary: str | None = None,
    provider: str = "rule_based",
    case_id: str | None = None,
    max_evidence: int = 4,
    fault_mode: str | None = None,
) -> dict[str, Any]:
    """Read bounded evidence through WorkspaceTools and return a finalized report."""
    started = time.monotonic()
    tools = WorkspaceTools(repo)
    pytest_text, pytest_rel = tools.read_text(pytest_log, tool_name="read_pytest_log")

    diff_text = ""
    diff_rel: str | None = None
    if git_diff:
        diff_text, diff_rel = tools.read_text(git_diff, tool_name="read_git_diff")
    app_text = ""
    app_rel: str | None = None
    if app_log:
        app_text, app_rel = tools.read_text(app_log, tool_name="read_file")
    summary_text = ""
    summary_rel: str | None = None
    if test_summary:
        summary_text, summary_rel = tools.read_text(test_summary, tool_name="read_file")

    if max_evidence < 1:
        raise ValueError("max_evidence must be at least 1")
    generated_at = _utc_now()
    ctx = AnalysisContext(
        tools=tools,
        pytest_text=pytest_text,
        pytest_log_path=pytest_rel,
        git_diff_text=diff_text,
        git_diff_path=diff_rel,
        app_log_text=app_text,
        app_log_path=app_rel,
        test_summary=summary_text,
        test_summary_path=summary_rel,
        fault_mode=fault_mode,
        case_id=case_id or _case_id(pytest_text, diff_text, app_text),
        max_evidence=max_evidence,
        inputs={"generated_at": generated_at},
    )
    report = get_provider(provider).analyze(ctx)

    issues = validate_report_shape(report)
    if issues:
        raise ReportSchemaError("; ".join(issues[:12]))
    report = finalize_report(report, tools)

    # Traceability: this is the second, independent pass, not the provider's
    # own claim of success.
    trace = report.setdefault("trace", {})
    trace["tool_calls"] = list(tools.calls)
    trace["validation"] = {
        "validator": "app.quality_agent.schema.finalize_report",
        "schema_valid": True,
        "evidence_rechecked": True,
        "actions_taken": [],
    }
    trace["rounds"] = list(trace.get("rounds") or [])
    trace["rounds"].append({
        "round": len(trace["rounds"]) + 1,
        "action": "finalize_report",
        "message": "独立复核引用：重读 source 文件与行号，确认 quote 后保留；无可复核证据则降级 unknown。",
    })
    trace["elapsed_ms_analysis"] = round((time.monotonic() - started) * 1000, 2)
    report["actions_taken"] = []
    return report


def validate_report_file(report_path: str | Path, repo: str | Path) -> tuple[bool, list[str], dict[str, Any]]:
    """Validate a report file without trusting its stored validation section."""
    import json

    path = Path(report_path)
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, [f"cannot read JSON report: {exc}"], {}
    issues = validate_report_shape(report)
    if issues:
        return False, issues, report
    tools = WorkspaceTools(repo)
    evidence_total = 0
    evidence_valid = 0
    for ev in report.get("evidence", []):
        evidence_total += 1
        ok, reason = tools.verify_evidence(ev)
        if ok:
            evidence_valid += 1
        else:
            issues.append(f"top-level evidence not reproducible: {ev.get('source')}:{ev.get('line')}: {reason}")
    if report.get("failure_type") != "unknown" and evidence_valid == 0:
        issues.append("non-unknown diagnosis has no verified evidence")
    return not issues, issues, {
        "report": report,
        "evidence_total": evidence_total,
        "evidence_valid": evidence_valid,
    }


def render_markdown(report: dict[str, Any]) -> str:
    """A compact human-readable view of the JSON report."""
    lines: list[str] = []
    lines.append(f"# Quality Agent 诊断报告 · {report.get('case_id')}")
    lines.append("")
    lines.append(f"- Provider: `{report.get('provider')}`")
    lines.append(f"- Failure type: `{report.get('failure_type')}`")
    lines.append(f"- Confidence: `{report.get('confidence')}`")
    lines.append(f"- Needs human review: `{report.get('needs_human_review')}`")
    lines.append(f"- Generated at: `{report.get('generated_at')}`")
    lines.append("")
    lines.append("## 根因")
    lines.append(str(report.get("root_cause", "")))
    lines.append("")
    lines.append("## 摘要")
    lines.append(str(report.get("summary", "")))
    lines.append("")
    lines.append("## 证据")
    evidence = report.get("evidence") or []
    if not evidence:
        lines.append("（暂无通过复核的证据引用，请人工复核。）")
    for i, ev in enumerate(evidence, 1):
        quote = str(ev.get("quote", "")).replace("`", "'").replace("\n", " ")
        lines.append(f"{i}. `{ev.get('source')}:{ev.get('line')}` — {quote}")
    lines.append("")
    lines.append("## 建议修复")
    lines.append(str(report.get("suggested_fix", "")))
    lines.append("")
    lines.append("## 建议检查")
    for check in report.get("suggested_checks") or []:
        lines.append(f"- [ ] {check}")
    lines.append("")
    lines.append("## 诊断候选")
    lines.append("| rank | failure_type | confidence |")
    lines.append("| --- | --- | --- |")
    for c in report.get("diagnosis") or []:
        lines.append(f"| {c.get('rank')} | `{c.get('failure_type')}` | {c.get('confidence')} |")
    lines.append("")
    validation = report.get("validation") or {}
    if validation:
        lines.append(
            f"证据复核：{validation.get('evidence_valid', 0)}/"
            f"{validation.get('evidence_total', 0)} 有效；"
            f"schema_valid={validation.get('schema_valid')}。"
        )
        lines.append("")
    lines.append("> 本报告为只读分析建议；`needs_human_review=true`，未自动修改代码、测试或配置。")
    return "\n".join(lines) + "\n"


__all__ = [
    "ToolAccessError",
    "analyze_case",
    "validate_report_file",
    "render_markdown",
]
