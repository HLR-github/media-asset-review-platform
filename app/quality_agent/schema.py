"""Shape validation and an independent second pass over evidence.

The rule-based provider fills a report; ``finalize_report`` validates the
required fields and re-reads every cited file/line.  A citation that cannot be
reproduced is removed and the analysis is downgraded to ``unknown`` instead of
being sent out as a confident guess.
"""

from __future__ import annotations

import time
from typing import Any

from app.quality_agent.constants import FAILURE_TYPES
from app.quality_agent.tools import WorkspaceTools

REQUIRED_TOP = (
    "schema_version", "case_id", "provider", "generated_at", "failure_type",
    "summary", "root_cause", "evidence", "suggested_fix", "confidence",
    "needs_human_review", "diagnosis", "trace",
)


class ReportSchemaError(ValueError):
    """The provider's report is not a valid Quality Agent report."""


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def validate_report_shape(report: Any) -> list[str]:
    """Return schema problems (empty list means valid)."""
    issues: list[str] = []
    if not isinstance(report, dict):
        return ["report must be a JSON object"]
    for key in REQUIRED_TOP:
        if key not in report:
            issues.append(f"missing required field: {key}")
    if issues:
        return issues
    if report["schema_version"] != "1.0":
        issues.append("schema_version must be 1.0")
    if not isinstance(report["case_id"], str) or not report["case_id"]:
        issues.append("case_id must be a non-empty string")
    if report["failure_type"] not in FAILURE_TYPES:
        issues.append("failure_type is not one of the supported values")
    for key in ("summary", "root_cause", "suggested_fix"):
        if not isinstance(report[key], str):
            issues.append(f"{key} must be a string")
    if not isinstance(report["confidence"], (int, float)) or isinstance(report["confidence"], bool):
        issues.append("confidence must be a number")
    elif not 0 <= report["confidence"] <= 1:
        issues.append("confidence must be in [0, 1]")
    if not isinstance(report["needs_human_review"], bool):
        issues.append("needs_human_review must be boolean")
    if not isinstance(report["evidence"], list):
        issues.append("evidence must be an array")
    else:
        for i, ev in enumerate(report["evidence"]):
            issues.extend(_evidence_issues(ev, f"evidence[{i}]"))
    if not isinstance(report["diagnosis"], list) or not report["diagnosis"]:
        issues.append("diagnosis must be a non-empty array")
    else:
        for i, cand in enumerate(report["diagnosis"]):
            where = f"diagnosis[{i}]"
            if not isinstance(cand, dict):
                issues.append(f"{where} must be an object")
                continue
            for key in ("rank", "failure_type", "root_cause", "summary", "confidence", "evidence"):
                if key not in cand:
                    issues.append(f"{where} missing {key}")
            if "failure_type" in cand and cand["failure_type"] not in FAILURE_TYPES:
                issues.append(f"{where}.failure_type invalid")
            if not isinstance(cand.get("evidence"), list):
                issues.append(f"{where}.evidence must be an array")
            else:
                for j, ev in enumerate(cand["evidence"]):
                    issues.extend(_evidence_issues(ev, f"{where}.evidence[{j}]"))
    if not isinstance(report["trace"], dict):
        issues.append("trace must be an object")
    return issues


def _evidence_issues(ev: Any, where: str) -> list[str]:
    out: list[str] = []
    if not isinstance(ev, dict):
        return [f"{where} must be an object"]
    if not isinstance(ev.get("source"), str) or not ev["source"]:
        out.append(f"{where}.source must be a non-empty string")
    if not _is_int(ev.get("line")) or ev["line"] < 1:
        out.append(f"{where}.line must be a positive integer")
    if not isinstance(ev.get("quote"), str) or not ev["quote"].strip():
        out.append(f"{where}.quote must be a non-empty string")
    return out


def _check_evidence(tools: WorkspaceTools, items: list[Any]) -> tuple[list[dict], list[dict]]:
    valid: list[dict] = []
    rejected: list[dict] = []
    for ev in items:
        ok, reason = tools.verify_evidence(ev)
        if ok:
            valid.append(ev)
        else:
            rejected.append({**ev, "reason": reason} if isinstance(ev, dict) else {"value": ev, "reason": reason})
    return valid, rejected


def finalize_report(report: dict[str, Any], tools: WorkspaceTools) -> dict[str, Any]:
    """Validate, re-verify every citation and downgrade if nothing is grounded."""
    issues = validate_report_shape(report)
    if issues:
        raise ReportSchemaError("; ".join(issues[:12]))

    started = time.monotonic()
    valid, rejected = _check_evidence(tools, list(report.get("evidence") or []))
    report["evidence"] = valid

    # Every candidate is checked too.  Claims without a valid citation are
    # removed from that candidate's evidence list (the candidate may remain as
    # a low-confidence alternative, but it can never be the top claim).
    for cand in report["diagnosis"]:
        cv, cr = _check_evidence(tools, list(cand.get("evidence") or []))
        cand["evidence"] = cv
        if cr:
            rejected.extend([{**e, "candidate": cand.get("failure_type")} for e in cr])

    report["rejected_evidence"] = rejected
    report["has_grounded_evidence"] = bool(valid)

    if report["failure_type"] != "unknown" and not valid:
        issues.append("no valid evidence after independent verification")
        report["failure_type"] = "unknown"
        report["confidence"] = 0.0
        report["root_cause"] = "证据复核未通过，现有材料不足以给出可复核根因。"
        report["summary"] = (
            "已生成候选，但引用的文件/行号/原文未能通过二次校验；"
            "本次结果降级为 unknown，请补充真实日志与代码上下文后重跑。"
        )
        report["suggested_fix"] = "补充真实失败的 pytest 日志、git diff 和当前仓库上下文后重新分析；先人工复核。"
        report["suggested_checks"] = ["确认引用文件与行号存在且 quote 一致", "确认失败是否可复现"]
        report["diagnosis"] = [{
            "rank": 1, "failure_type": "unknown", "root_cause": report["root_cause"],
            "summary": report["summary"], "confidence": 0.0, "evidence": [],
            "suggested_fix": report["suggested_fix"],
        }]
    if report["failure_type"] == "unknown" and valid:
        # Unknown may legitimately cite log lines, but never pretend certainty.
        report["confidence"] = min(float(report["confidence"]), 0.35)

    # The Quality Agent is advice only.  This flag is deliberately always true:
    # suggestions may not be submitted or written back without a human.
    report["needs_human_review"] = True
    report["actions_taken"] = []

    total = len(report["evidence"]) + len(rejected)
    report["validation"] = {
        "schema_valid": True,
        "issues": issues,
        "evidence_total": total,
        "evidence_valid": len(report["evidence"]),
        "evidence_valid_rate": (len(report["evidence"]) / total) if total else 1.0,
        "actions_taken": [],
        "checks_elapsed_ms": round((time.monotonic() - started) * 1000, 2),
    }
    return report
