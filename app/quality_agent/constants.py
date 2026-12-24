"""Shared constants for the P2 Quality Agent."""

from __future__ import annotations

SCHEMA_VERSION = "1.0"
REPORT_SCHEMA = "quality-agent-report.schema.json"

FAILURE_TYPES = (
    "cache_stale",
    "permission_bypass",
    "duplicate_review",
    "duplicate_upload",
    "illegal_state_transition",
    "version_mismatch",
    "orphan_file",
    "audit_missing",
    "test_data_pollution",
    "environment_error",
    "unknown",
)

# These are the only read-only operations exposed to an analysis provider.
# The names are deliberately stable so a future LLM adapter can be given a
# tiny tool schema without exposing the subprocess or file-system directly.
ALLOWED_TOOLS = (
    "read_file",
    "search_repo",
    "read_pytest_log",
    "read_git_diff",
    "run_pytest_node",
    "read_runtime_status",
)

BLOCKED_PATH_PARTS = {".git", ".venv", "node_modules", "__pycache__", ".docker", ".ssh", ".orbstack"}
ALLOWED_SUFFIXES = {
    ".py", ".md", ".txt", ".log", ".json", ".jsonl", ".patch", ".diff",
    ".html", ".js", ".css", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".csv",
}
