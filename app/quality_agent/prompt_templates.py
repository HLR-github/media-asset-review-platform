"""Renderable prompt templates for the optional DeepSeek Harness adapter.

The deterministic ``rule_based`` provider is the default and does not need an
LLM.  These templates are for an optional headless-agent run: they describe
the same read-only contract and JSON schema in plain text.  They are rendered
locally only; rendering does not call a model or read any model credential.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from string import Template

PROMPT_DIR = Path(__file__).resolve().parent / "prompts"
SCHEMA_PATH = "app/quality_agent/schema.json"


class PromptTemplateError(ValueError):
    """A prompt template is missing or has an unknown placeholder."""


def _load_template(name: str) -> str:
    path = PROMPT_DIR / name
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:  # pragma: no cover - packaging failure
        raise PromptTemplateError(f"cannot read prompt template {name}: {exc}") from exc


def render_system_prompt() -> str:
    """Return the read-only Quality Agent system prompt."""
    return _load_template("system.md").strip() + "\n"


def render_user_prompt(
    *,
    repo: str = ".",
    pytest_log: str,
    git_diff: str | None = None,
    app_log: str | None = None,
    test_summary: str | None = None,
    fault_mode: str | None = None,
    case_id: str = "prompt-case",
    max_evidence: int = 4,
    generated_at: str | None = None,
) -> str:
    """Render the per-case user prompt; optional inputs are marked absent."""
    stamp = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    values = {
        "repo": repo,
        "case_id": case_id,
        "generated_at": stamp,
        "pytest_log": pytest_log,
        "git_diff": git_diff or "（未提供）",
        "app_log": app_log or "（未提供）",
        "test_summary": test_summary or "（未提供）",
        "fault_mode": fault_mode or "（未提供）",
        "max_evidence": str(max_evidence),
        "schema_path": SCHEMA_PATH,
    }
    try:
        return Template(_load_template("user.md")).substitute(values).strip() + "\n"
    except KeyError as exc:  # missing placeholder in program code
        raise PromptTemplateError(f"unknown prompt placeholder: {exc}") from exc


def render_dsh_task(**kwargs: object) -> str:
    """Combine both prompts into one task for ``dsh --profile headless``."""
    return (
        render_system_prompt()
        + "\n\n---\n\n"
        + render_user_prompt(**kwargs)  # type: ignore[arg-type]
    )


__all__ = [
    "PROMPT_DIR",
    "PromptTemplateError",
    "SCHEMA_PATH",
    "render_dsh_task",
    "render_system_prompt",
    "render_user_prompt",
]
