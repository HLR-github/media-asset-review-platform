"""Provider registry.  The deterministic rule-based baseline is the default."""
from __future__ import annotations

from app.quality_agent.providers.rule_based import RuleBasedProvider


def get_provider(name: str = "rule_based"):
    if name == "rule_based":
        return RuleBasedProvider()
    raise ValueError(f"unknown provider: {name} (available: rule_based)")
