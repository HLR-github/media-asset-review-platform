"""Explicit fault injection used only for the verification drill.

A single mode may be active.  Production startup refuses any non-empty mode.
"""
from flask import current_app

FAULT_MODES = (
    "cache_stale",
    "duplicate_review",
    "permission_bypass",
    "duplicate_upload",
    "illegal_state_transition",
    "version_mismatch",
    "orphan_file",
    "audit_missing",
)


def current_fault() -> str:
    return (current_app.config.get("FAULT_INJECTION_MODE") or "").strip()


def has_fault(name: str) -> bool:
    return current_fault() == name
