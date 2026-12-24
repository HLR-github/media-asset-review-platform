"""Director-only read API and page block for the latest P2 Quality Agent report."""

from __future__ import annotations

import pytest


@pytest.mark.integration
def test_quality_agent_report_requires_director_and_returns_saved_report(anon, login):
    assert anon.get("/api/quality/agent-report").status_code == 401
    for role in ("editor", "photographer", "viewer"):
        assert login(role).get("/api/quality/agent-report").status_code == 403

    resp = login("director").get("/api/quality/agent-report")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["available"] is True
    assert data["report"]["provider"] == "rule_based"
    assert data["report"]["needs_human_review"] is True
    assert data["report"]["actions_taken"] == []
    assert data["report"]["evidence"]
    assert data["evaluation"]["top1_accuracy"] == 1.0
    assert data["evaluation"]["human_confirmation_rate"] == "not_measured"


@pytest.mark.integration
def test_quality_agent_page_block_only_for_director(login):
    director_html = login("director").get("/quality").get_data(as_text=True)
    editor_html = login("editor").get("/quality").get_data(as_text=True)
    assert 'id="quality-agent-report"' in director_html
    assert 'id="quality-agent-report"' not in editor_html
    assert "质量巡检 Agent" in director_html
    assert "质量巡检 Agent" not in editor_html
    assert "/api/quality/agent-report" not in editor_html
