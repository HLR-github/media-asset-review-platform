#!/usr/bin/env python3
"""Turn measured artifacts into a single CSV.

This is a delivery scorecard for P0+P1 plus the measured P2 Quality Agent
baseline (read from reports/quality_agent/evaluation_summary.json).
Missing or malformed evidence never gets replaced by a guessed number.
"""
from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"
OUT = REPORTS / "agent_evaluation.csv"


def read_json(name: str):
    return json.loads((REPORTS / name).read_text(encoding="utf-8"))


def main() -> int:
    rows: list[tuple[str, str, str, str, str]] = []

    def add(category: str, metric: str, value, source: str, note: str = "") -> None:
        rows.append((category, metric, str(value), source, note))

    pytest_path = REPORTS / "pytest.txt"
    if pytest_path.exists():
        text = pytest_path.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"(\d+) passed", text)
        add("P0+P1 delivery", "tests_passed", m.group(1) if m else "unknown",
            "reports/pytest.txt", "真实 MySQL/Redis/S3 集成测试")
        m = re.search(r"Total coverage:\s*([0-9.]+)%", text)
        add("P0+P1 delivery", "coverage_percent", m.group(1) if m else "unknown",
            "reports/pytest.txt", "pytest-cov 终端总计；阈值 80%")
    else:
        add("P0+P1 delivery", "tests_passed", "missing", "reports/pytest.txt", "尚未生成")

    try:
        fc = list(csv.DictReader((REPORTS / "fault_injection.csv").open(encoding="utf-8")))
        detected = sum(1 for r in fc if str(r.get("detected", "")).upper() == "YES")
        add("P0+P1 delivery", "fault_modes_detected", f"{detected}/{len(fc)}",
            "reports/fault_injection.csv", "pytest exit code=1 视为检出")
    except (OSError, ValueError):
        add("P0+P1 delivery", "fault_modes_detected", "unknown", "reports/fault_injection.csv", "")

    try:
        live = read_json("live_update.json")
        add("P0+P1 delivery", "sse_live_update_passed", bool(live.get("passed")),
            "reports/live_update.json", "双浏览器，无刷新看到文稿标题更新")
        add("P0+P1 delivery", "sse_live_update_seconds", live.get("seconds_to_update", "unknown"),
            "reports/live_update.json", "墙钟耗时，单次本机实测")
    except (OSError, ValueError):
        add("P0+P1 delivery", "sse_live_update_passed", "unknown", "reports/live_update.json", "")

    try:
        drill = read_json("backup_drill.json")
        add("P0+P1 delivery", "backup_verified_objects", drill.get("verified", "unknown"),
            "reports/backup_drill.json", "需与 docs/deployment.md 的 DB 恢复界限区分")
    except (OSError, ValueError):
        add("P0+P1 delivery", "backup_verified_objects", "unknown", "reports/backup_drill.json", "")
    shots = sorted((REPORTS / "screenshots").glob("*.png"))
    add("P0+P1 delivery", "screenshots", len(shots), "reports/screenshots/", "Playwright 真实页面截图")

    try:
        perf = read_json("performance.json")
        for path, stat in perf.get("results", {}).items():
            add("P0+P1 delivery", f"http_p95_ms {path}", stat.get("p95_ms", "unknown"),
                "reports/performance.json", "20 samples, loopback; smoke not load test")
    except (OSError, ValueError):
        pass

    try:
        qs = read_json("quality_agent/evaluation_summary.json")
        add("Quality Agent (P2)", "implemented", "yes", "docs/agent_design.md",
            "离线只读规则基线；非在线 LLM")
        add("Quality Agent (P2)", "root_cause_top1", f"{qs['top1_hits']}/{qs['n_cases']}",
            "reports/quality_agent/evaluation_summary.json",
            "8 条真实故障注入日志 + 5 条同作者手写 holdout；非盲测")
        add("Quality Agent (P2)", "top1_accuracy", qs["top1_accuracy"],
            "reports/quality_agent/evaluation_summary.json", "同上，不能当生产准确率")
        add("Quality Agent (P2)", "top3_accuracy", qs["top3_accuracy"],
            "reports/quality_agent/evaluation_summary.json", "")
        add("Quality Agent (P2)", "evidence_valid_rate", qs["evidence_valid_rate"],
            "reports/quality_agent/evaluation_summary.json",
            f"{qs['evidence_valid']}/{qs['evidence_total']} 证据独立重读")
        add("Quality Agent (P2)", "average_analysis_ms", qs["average_analysis_ms"],
            "reports/quality_agent/evaluation_summary.json", "一次本机运行，wall clock")
        add("Quality Agent (P2)", "needs_human_review_rate", qs["needs_human_review_rate"],
            "reports/quality_agent/evaluation_summary.json",
            "Agent 标记比例，不等同于人工确认率")
        add("Quality Agent (P2)", "human_confirmation_rate", qs["human_confirmation_rate"],
            "reports/quality_agent/evaluation_summary.json", "未做人工盲审，不能编造")
        add("Quality Agent (P2)", "actions_taken", qs["actions_taken"],
            "reports/quality_agent/evaluation_summary.json", "只读，不自动改代码")
    except (OSError, ValueError, KeyError):
        add("Quality Agent (P2)", "implemented", "unverified", "reports/quality_agent/evaluation_summary.json",
            "评测摘要缺失/格式错误，未取得指标")
    add("CI", "github_actions_run", "not_run", ".github/workflows/ci.yml", "本地仓库尚无远端/未获得推送凭证")
    add("Ops", "mysql_full_restore_drill", "not_done", "docs/deployment.md", "仅做对象备份对账，不是删库恢复演练")

    with OUT.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["category", "metric", "value", "source", "note"])
        writer.writerows(rows)
    print(f"wrote {OUT} ({len(rows)} rows)")
    for row in rows:
        print("  " + " | ".join(row))
    return 0


if __name__ == "__main__":
    sys.exit(main())
