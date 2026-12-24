#!/usr/bin/env python3
"""Optional DeepSeek Harness adapter for the read-only Quality Agent.

This wrapper renders the prompt templates and sends them to a DSH headless
profile through stdin.  It does not hard-code or read an API key: the DSH
profile's own configuration supplies any model credentials.

The deterministic ``rule_based`` CLI remains the default and the only path
used in CI.  DSH's own tool permissions are controlled by its profile, so use
a read-only profile for this adapter.  The wrapper still validates the
returned JSON and independently re-checks its evidence before writing it.

Examples:

    .venv/bin/python scripts/run_quality_agent_harness.py --dry-run \
      --pytest-log reports/agent_cases/inputs/cache_stale.pytest.log

    DSH_COMMAND=dsh .venv/bin/python scripts/run_quality_agent_harness.py \
      --repo . --pytest-log reports/agent_cases/inputs/cache_stale.pytest.log \
      --git-diff reports/agent_cases/diffs/sample_cache_stale.diff \
      --json-out reports/quality_agent/dsh_report.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.quality_agent.prompt_templates import render_dsh_task  # noqa: E402
from app.quality_agent.schema import (  # noqa: E402
    ReportSchemaError,
    finalize_report,
    validate_report_shape,
)
from app.quality_agent.tools import ToolAccessError, WorkspaceTools  # noqa: E402


def build_command(dsh_command: str) -> list[str]:
    """Turn a user-supplied DSH executable string into an argv list."""
    argv = shlex.split(dsh_command)
    if not argv:
        raise ValueError("empty DSH command")
    return [*argv, "--profile", "headless", "-"]


def extract_report_json(text: str) -> dict[str, Any]:
    """Extract the first object that looks like a Quality Agent report."""
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            candidate, _ = decoder.raw_decode(text[match.start():])
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict) and "failure_type" in candidate:
            return candidate
    raise ValueError("DSH output did not contain a JSON Quality Agent report")


def _case_id_for(tools: WorkspaceTools, pytest_log: str) -> str:
    text, _ = tools.read_text(pytest_log, tool_name="read_pytest_log")
    return "dsh-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def normalize_and_validate(
    raw: dict[str, Any], repo: Path, case_id: str, *, provider: str = "deepseek_harness"
) -> dict[str, Any]:
    """Fill deterministic envelope fields, validate schema, re-check evidence."""
    report = dict(raw)
    report["schema_version"] = "1.0"
    report["case_id"] = case_id
    report["provider"] = provider
    report["generated_at"] = report.get("generated_at") or datetime.now(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    report.setdefault("needs_human_review", True)
    report["needs_human_review"] = True
    report["actions_taken"] = []
    report.setdefault("suggested_checks", [])
    if not isinstance(report.get("diagnosis"), list) or not report.get("diagnosis"):
        report["diagnosis"] = [{
            "rank": 1,
            "failure_type": report.get("failure_type", "unknown"),
            "root_cause": report.get("root_cause", ""),
            "summary": report.get("summary", ""),
            "confidence": report.get("confidence", 0),
            "evidence": report.get("evidence", []),
            "suggested_fix": report.get("suggested_fix", ""),
        }]
    trace = report.setdefault("trace", {})
    if isinstance(trace, dict):
        trace.setdefault("rounds", [])
        trace.setdefault("tool_calls", [])
        trace.setdefault("provider", provider)
        trace["adapter"] = "scripts/run_quality_agent_harness.py"

    issues = validate_report_shape(report)
    if issues:
        raise ReportSchemaError("; ".join(issues[:12]))
    tools = WorkspaceTools(repo)
    finalized = finalize_report(report, tools)
    finalized.setdefault("trace", {}).setdefault("adapter", "scripts/run_quality_agent_harness.py")
    return finalized


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Optional DeepSeek Harness headless adapter for the read-only Quality Agent."
    )
    parser.add_argument("--repo", default=".", help="仓库根目录（默认当前目录）")
    parser.add_argument("--pytest-log", required=True, help="pytest 失败日志（仓库内路径）")
    parser.add_argument("--git-diff", default=None)
    parser.add_argument("--app-log", default=None)
    parser.add_argument("--test-summary", default=None)
    parser.add_argument("--fault-mode", default=None)
    parser.add_argument("--case-id", default=None)
    parser.add_argument("--max-evidence", type=int, default=4)
    parser.add_argument(
        "--dsh-command",
        default=os.environ.get("DSH_COMMAND", "dsh"),
        help="DSH launcher command; shell-like quoting allowed (default: $DSH_COMMAND or dsh)",
    )
    parser.add_argument("--timeout", type=int, default=300, help="DSH run timeout in seconds")
    parser.add_argument("--json-out", default=None, help="validated JSON report output path")
    parser.add_argument("--dry-run", action="store_true", help="print command + prompt; do not invoke DSH")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = Path(args.repo).resolve()
    try:
        tools = WorkspaceTools(repo)
        tools.read_text(args.pytest_log, tool_name="read_pytest_log")
        if args.git_diff:
            tools.read_text(args.git_diff, tool_name="read_git_diff")
        for optional in (args.app_log, args.test_summary):
            if optional:
                tools.read_text(optional, tool_name="read_file")
        case_id = args.case_id or _case_id_for(tools, args.pytest_log)
        task = render_dsh_task(
            repo=str(repo),
            pytest_log=args.pytest_log,
            git_diff=args.git_diff,
            app_log=args.app_log,
            test_summary=args.test_summary,
            fault_mode=args.fault_mode,
            case_id=case_id,
            max_evidence=args.max_evidence,
        )
        command = build_command(args.dsh_command)
    except (ToolAccessError, ValueError, OSError) as exc:
        print(f"quality_agent_harness: {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        print(json.dumps({
            "command": command,
            "cwd": str(repo),
            "case_id": case_id,
            "task_chars": len(task),
            "prompt": task,
        }, ensure_ascii=False, indent=2))
        return 0

    try:
        proc = subprocess.run(
            command,
            input=task,
            text=True,
            capture_output=True,
            cwd=str(repo),
            timeout=args.timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"quality_agent_harness: cannot run DSH: {exc}", file=sys.stderr)
        return 2
    if proc.returncode != 0:
        print(proc.stderr[-4000:], file=sys.stderr)
        print(f"quality_agent_harness: DSH exited {proc.returncode}", file=sys.stderr)
        return proc.returncode or 1
    try:
        raw = extract_report_json(proc.stdout)
        report = normalize_and_validate(raw, repo, case_id)
    except (ValueError, ReportSchemaError) as exc:
        print(f"quality_agent_harness: invalid DSH report: {exc}", file=sys.stderr)
        return 3

    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.json_out:
        output = Path(args.json_out)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
