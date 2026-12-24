#!/usr/bin/env python3
"""Run the offline Quality Agent evaluation set and write measured reports.

The 8 dev cases are replays of captures from the real fault-injection benchmark;
the 5 holdout cases are hand-written log variants.  Ground truth is the
controlled injection label (or the explicit *unknown* case), never a model
self-assessment.  No network or LLM credentials are used.
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.quality_agent.analyzer import analyze_case, render_markdown  # noqa: E402

CASES = ROOT / "reports" / "agent_cases" / "cases.jsonl"
OUT_DIR = ROOT / "reports" / "quality_agent"


def _load_cases() -> list[dict]:
    items = []
    for line in CASES.read_text(encoding="utf-8").splitlines():
        if line.strip():
            items.append(json.loads(line))
    return items


def _pct(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cases = _load_cases()
    rows: list[dict] = []
    reports: dict[str, dict] = {}

    for case in cases:
        report = analyze_case(
            ROOT,
            pytest_log=case["pytest_log"],
            git_diff=case.get("git_diff"),
            app_log=case.get("app_log"),
            test_summary=case.get("test_summary"),
            case_id=case["case_id"],
        )
        expected = case["failure_type"]
        predicted = report["failure_type"]
        diagnosis_types = [c.get("failure_type") for c in report.get("diagnosis", [])[:3]]
        validation = report.get("validation", {})
        elapsed = report.get("trace", {}).get("elapsed_ms_analysis")
        row = {
            "case_id": case["case_id"],
            "split": case.get("split", "unspecified"),
            "source": case.get("source", ""),
            "expected_failure_type": expected,
            "predicted_failure_type": predicted,
            "top1_hit": predicted == expected,
            "top3_hit": expected in diagnosis_types,
            "confidence": report.get("confidence"),
            "evidence_valid": validation.get("evidence_valid", 0),
            "evidence_total": validation.get("evidence_total", 0),
            "evidence_valid_rate": validation.get("evidence_valid_rate"),
            "elapsed_ms": elapsed,
            "needs_human_review": report.get("needs_human_review"),
            "schema_ok": validation.get("schema_valid", False),
        }
        rows.append(row)
        reports[case["case_id"]] = report

    per_case = OUT_DIR / "eval_cases.csv"
    with per_case.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    total = len(rows)
    top1 = sum(bool(r["top1_hit"]) for r in rows)
    top3 = sum(bool(r["top3_hit"]) for r in rows)
    ev_valid = sum(int(r["evidence_valid"] or 0) for r in rows)
    ev_total = sum(int(r["evidence_total"] or 0) for r in rows)
    times = [float(r["elapsed_ms"]) for r in rows if isinstance(r["elapsed_ms"], (int, float))]
    reviews = sum(bool(r["needs_human_review"]) for r in rows)

    def subset(split: str) -> dict:
        got = [r for r in rows if r["split"] == split]
        return {
            "n": len(got),
            "top1_hits": sum(bool(r["top1_hit"]) for r in got),
            "top3_hits": sum(bool(r["top3_hit"]) for r in got),
            "top1_accuracy": _pct(sum(bool(r["top1_hit"]) for r in got), len(got)),
            "top3_accuracy": _pct(sum(bool(r["top3_hit"]) for r in got), len(got)),
        }

    summary = {
        "provider": "rule_based",
        "evaluation_set": "reports/agent_cases/cases.jsonl",
        "per_case_csv": "reports/quality_agent/eval_cases.csv",
        "n_cases": total,
        "top1_hits": top1,
        "top3_hits": top3,
        "top1_accuracy": _pct(top1, total),
        "top3_accuracy": _pct(top3, total),
        "evidence_valid": ev_valid,
        "evidence_total": ev_total,
        "evidence_valid_rate": _pct(ev_valid, ev_total),
        "average_analysis_ms": round(sum(times) / len(times), 2) if times else None,
        "max_analysis_ms": round(max(times), 2) if times else None,
        "needs_human_review_flagged": reviews,
        "needs_human_review_rate": _pct(reviews, total),
        "human_confirmation_rate": "not_measured",
        "human_correction_rate": "not_measured",
        "human_review_note": "没有人工盲审标签；needs_human_review 是 Agent 标记比例，不等同于人工确认率。",
        "splits": {s: subset(s) for s in sorted({r["split"] for r in rows})},
        "definition": {
            "top1": "report.failure_type == expected failure_type from controlled injection label",
            "top3": "expected failure_type is among the first 3 diagnosis[].failure_type entries",
            "evidence": "valid items / all evidence items after schema.finalize_report second-pass re-read",
            "timing": "trace.elapsed_ms_analysis (wall clock of analyze_case, one local run)",
            "labels": "dev=8 real injected-fault pytest replay; holdout=5 hand-written synthetic variants",
        },
        "actions_taken": 0,
    }
    (OUT_DIR / "evaluation_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    sample = reports.get("fault_cache_stale") or next(iter(reports.values()))
    (OUT_DIR / "sample_report.json").write_text(
        json.dumps(sample, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (OUT_DIR / "sample_report.md").write_text(render_markdown(sample), encoding="utf-8")
    (OUT_DIR / "latest_report.json").write_text(
        json.dumps(sample, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    print(f"Quality Agent evaluation: {total} cases")
    print(f"  Top-1 {top1}/{total} = {summary['top1_accuracy']}")
    print(f"  Top-3 {top3}/{total} = {summary['top3_accuracy']}")
    print(f"  evidence {ev_valid}/{ev_total} = {summary['evidence_valid_rate']}")
    print(f"  avg analysis {summary['average_analysis_ms']} ms")
    for split, data in summary["splits"].items():
        print(f"  {split}: n={data['n']} top1={data['top1_accuracy']} top3={data['top3_accuracy']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
