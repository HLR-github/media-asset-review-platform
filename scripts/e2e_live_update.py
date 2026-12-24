#!/usr/bin/env python3
"""Two independent browser sessions verify cross-worker SSE live refresh.

Prerequisites: the Gunicorn server (2 workers) and seeded demo data are running.

Usage: .venv/bin/python scripts/e2e_live_update.py
Outputs: reports/live_update.json
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
CHROME = os.getenv("CHROME_PATH", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
OUT = Path(__file__).resolve().parent.parent / "reports" / "live_update.json"
DOC_ID = int(os.getenv("LIVE_DOC_ID", "1"))
ORIGINAL_TITLE = "【合成演示】文化节开幕综述"
UPDATED_TITLE = "【合成演示】文化节开幕综述 · 实时同步验证"


def _login(page, email):
    page.goto(f"{BASE}/login", wait_until="domcontentloaded")
    page.fill("#login-email", email)
    page.fill("#login-password", "Demo@12345")
    page.click("#login-submit")
    page.wait_for_url(f"{BASE}/", timeout=15000)


def _patch_title(page, title):
    return page.evaluate(
        """async ({docId, title}) => {
            const csrf = document.querySelector('meta[name="csrf-token"]').content;
            const res = await fetch('/api/documents/' + docId, {
                method: 'PATCH',
                headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
                body: JSON.stringify({title}),
            });
            return {status: res.status, body: await res.json()};
        }""",
        {"docId": DOC_ID, "title": title},
    )


def main() -> int:
    report = {"base_url": BASE, "document_id": DOC_ID, "passed": False}
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, headless=True)
        ctx_a = browser.new_context(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
        ctx_b = browser.new_context(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
        page_a = ctx_a.new_page()
        page_b = ctx_b.new_page()
        errors = []
        page_a.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))

        _login(page_a, "editor@demo.local")
        _login(page_b, "editor@demo.local")

        # Ensure a known baseline even if a previous script run was interrupted.
        baseline = _patch_title(page_b, ORIGINAL_TITLE)
        if baseline["status"] != 200:
            raise RuntimeError(f"baseline patch failed: {baseline}")
        page_a.goto(f"{BASE}/documents/{DOC_ID}", wait_until="domcontentloaded")
        page_a.wait_for_selector("#doc-title", timeout=15000)
        page_a.wait_for_function(
            "document.querySelector('#doc-title').textContent.trim().length > 0", timeout=15000
        )
        page_a.wait_for_timeout(900)  # allow EventSource handshake
        before = page_a.locator("#doc-title").inner_text().strip()
        report["observed_title_before"] = before

        started = time.monotonic()
        patched = _patch_title(page_b, UPDATED_TITLE)
        report["patch_response_status"] = patched["status"]
        if patched["status"] != 200:
            raise RuntimeError(f"live patch failed: {patched}")
        page_a.wait_for_function(
            "(title) => document.querySelector('#doc-title').textContent.trim() === title",
            arg=UPDATED_TITLE,
            timeout=15000,
        )
        report["seconds_to_update"] = round(time.monotonic() - started, 3)
        report["observed_title_after"] = page_a.locator("#doc-title").inner_text().strip()

        # Restore the seeded title (and confirm a second live refresh as well).
        restored = _patch_title(page_b, ORIGINAL_TITLE)
        page_a.wait_for_function(
            "(title) => document.querySelector('#doc-title').textContent.trim() === title",
            arg=ORIGINAL_TITLE,
            timeout=15000,
        )
        report["restore_status"] = restored["status"]
        report["passed"] = (
            report["observed_title_after"] == UPDATED_TITLE
            and report["seconds_to_update"] < 10
        )
        report["browser_errors"] = errors
        ctx_a.close()
        ctx_b.close()
        browser.close()

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] and not report["browser_errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
