"""Provider interface for the Quality Agent."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.quality_agent.tools import WorkspaceTools


@dataclass
class AnalysisContext:
    """Bounded inputs handed to a provider.

    Raw logs can be large; the provider gets the text but is expected to use the
    helpers and limit what it sends to an LLM.  The CLI reports the per-file
    character caps in the trace, so context management is observable.
    """

    tools: WorkspaceTools
    pytest_text: str
    pytest_log_path: str
    git_diff_text: str = ""
    git_diff_path: str | None = None
    app_log_text: str = ""
    app_log_path: str | None = None
    test_summary: str = ""
    test_summary_path: str | None = None
    fault_mode: str | None = None
    case_id: str | None = None
    max_evidence: int = 4
    inputs: dict[str, Any] = field(default_factory=dict)


class BaseProvider:
    """The subset of an LLM/tool-loop provider this project needs."""

    name = "base"

    def analyze(self, context: AnalysisContext) -> dict[str, Any]:
        raise NotImplementedError
