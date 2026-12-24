"""Command-line entry point for the read-only Quality Agent."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from app.quality_agent.analyzer import (
    analyze_case,
    render_markdown,
    validate_report_file,
)
from app.quality_agent.prompt_templates import (
    render_system_prompt,
    render_user_prompt,
)
from app.quality_agent.schema import ReportSchemaError
from app.quality_agent.tools import ToolAccessError, WorkspaceTools


def _safe_case_id(case_id: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in case_id).strip(".-") or "case"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.quality_agent",
        description="Read-only 质量 Agent：采集有限证据，给出可复核的测试失败诊断。",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    analyze = sub.add_parser("analyze", help="分析一份 pytest 失败日志")
    analyze.add_argument("--repo", default=".", help="仓库根目录（默认当前目录）")
    analyze.add_argument("--pytest-log", required=True, help="pytest 失败日志（仓库内相对路径）")
    analyze.add_argument("--git-diff", default=None, help="相关 git diff（可选）")
    analyze.add_argument("--app-log", default=None, help="应用日志（可选）")
    analyze.add_argument("--test-summary", default=None, help="测试摘要（可选）")
    analyze.add_argument("--provider", default="rule_based", help="provider 名称（默认 rule_based，离线）")
    analyze.add_argument("--case-id", default=None, help="自定义案例 ID（默认由输入内容哈希）")
    analyze.add_argument("--max-evidence", type=int, default=4, help="每条诊断最多证据数")
    analyze.add_argument("--format", choices=("json", "markdown", "both"), default="markdown")
    analyze.add_argument("--output", "--out", dest="output", default=None, help="输出路径；format=both 时作为前缀生成 .json/.md")
    analyze.add_argument("--save-dir", default=None, help="另存到目录：<case_id>.json/.md")
    analyze.add_argument("--print-json", action="store_true", help="在 markdown 输出后也打印 JSON")

    validate = sub.add_parser("validate", help="独立校验 QA 报告 JSON 与证据引用")
    validate.add_argument("report", help="报告 JSON 路径")
    validate.add_argument("--repo", default=".", help="仓库根目录（默认当前目录）")
    validate.add_argument("--json", action="store_true", help="以 JSON 输出校验结果")

    prompt = sub.add_parser("prompt", help="渲染只读 Quality Agent 的提示词模板（不调用模型）")
    prompt.add_argument("--repo", default=".", help="仓库根目录（默认当前目录）")
    prompt.add_argument("--pytest-log", required=True, help="pytest 失败日志（仓库内相对路径）")
    prompt.add_argument("--git-diff", default=None, help="相关 git diff（可选）")
    prompt.add_argument("--app-log", default=None, help="应用日志（可选）")
    prompt.add_argument("--test-summary", default=None, help="测试摘要（可选）")
    prompt.add_argument("--fault-mode", default=None, help="故障模式元数据提示（可选）")
    prompt.add_argument("--case-id", default="prompt-case", help="case_id（默认 prompt-case）")
    prompt.add_argument("--max-evidence", type=int, default=4, help="要求模型最多引用的证据数")
    prompt.add_argument("--role", choices=("system", "user", "both"), default="both")
    prompt.add_argument("--output", "--out", dest="output", default=None, help="写入文件；默认打印到 stdout")
    return parser


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _emit_report(report: dict[str, Any], args: argparse.Namespace) -> None:
    json_text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    md_text = render_markdown(report)
    wrote_anything = False

    if args.output:
        out = Path(args.output)
        if args.format == "both":
            _write_text(out.with_suffix(".json"), json_text)
            _write_text(out.with_suffix(".md"), md_text)
        elif args.format == "json":
            _write_text(out, json_text)
        else:
            _write_text(out, md_text)
        wrote_anything = True

    if args.save_dir:
        folder = Path(args.save_dir)
        stem = _safe_case_id(str(report.get("case_id", "case")))
        if args.format in ("json", "both"):
            _write_text(folder / f"{stem}.json", json_text)
        if args.format in ("markdown", "both"):
            _write_text(folder / f"{stem}.md", md_text)
        wrote_anything = True

    if not args.output and not args.save_dir:
        if args.format == "json":
            print(json_text, end="")
        elif args.format == "markdown":
            print(md_text, end="")
        else:
            print(md_text, end="")
            print(json_text, end="")
    elif args.print_json and args.format != "json":
        print(json_text, end="")
    if wrote_anything and args.print_json and args.format == "markdown":
        print(json_text, end="")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "validate":
        ok, issues, result = validate_report_file(args.report, args.repo)
        if args.json:
            print(json.dumps({"valid": ok, "issues": issues}, ensure_ascii=False))
        elif ok:
            report = result.get("report", {})
            print(
                f"OK: {report.get('failure_type')} · {report.get('case_id')} · "
                f"evidence {result.get('evidence_valid')}/{result.get('evidence_total')} valid"
            )
        else:
            print("INVALID:", file=sys.stderr)
            for issue in issues:
                print(f"- {issue}", file=sys.stderr)
        return 0 if ok else 1

    if args.command == "prompt":
        try:
            tools = WorkspaceTools(args.repo)
            tools.read_text(args.pytest_log, tool_name="read_pytest_log")
            if args.git_diff:
                tools.read_text(args.git_diff, tool_name="read_git_diff")
            for optional in (args.app_log, args.test_summary):
                if optional:
                    tools.read_text(optional, tool_name="read_file")
            user_text = render_user_prompt(
                repo=args.repo,
                pytest_log=args.pytest_log,
                git_diff=args.git_diff,
                app_log=args.app_log,
                test_summary=args.test_summary,
                fault_mode=args.fault_mode,
                case_id=args.case_id,
                max_evidence=args.max_evidence,
            )
        except (ToolAccessError, ValueError, OSError) as exc:
            print(f"quality_agent: {exc}", file=sys.stderr)
            return 2
        parts: list[str] = []
        if args.role in ("system", "both"):
            parts.append(render_system_prompt())
        if args.role in ("user", "both"):
            parts.append(user_text)
        text = "\n\n---\n\n".join(parts) if args.role == "both" else parts[0]
        if args.output:
            _write_text(Path(args.output), text)
        else:
            print(text, end="")
        return 0

    try:
        report = analyze_case(
            repo=args.repo,
            pytest_log=args.pytest_log,
            git_diff=args.git_diff,
            app_log=args.app_log,
            test_summary=args.test_summary,
            provider=args.provider,
            case_id=args.case_id,
            max_evidence=args.max_evidence,
        )
    except (ToolAccessError, ReportSchemaError, ValueError, OSError) as exc:
        print(f"quality_agent: {exc}", file=sys.stderr)
        return 2
    _emit_report(report, args)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
