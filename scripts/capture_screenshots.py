#!/usr/bin/env python3
"""Capture real screenshots from the running local demo.

Requires a running server (default http://127.0.0.1:8000) seeded by
scripts/seed_demo.py, plus Playwright installed in .venv and Chrome at the
standard macOS path. Set CHROME_PATH to override the browser executable.

Usage: .venv/bin/python scripts/capture_screenshots.py
Outputs: reports/screenshots/*.png
"""
from __future__ import annotations

import os
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
CHROME = os.getenv("CHROME_PATH", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
OUT = Path(__file__).resolve().parent.parent / "reports" / "screenshots"
OUT.mkdir(parents=True, exist_ok=True)


def main() -> int:
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME, headless=True)
        ctx = browser.new_context(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
        page = ctx.new_page()
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
        page.on(
            "console",
            lambda msg: errors.append(f"console: {msg.text} @ {msg.location.get('url','')}")
            if msg.type == "error" and "favicon" not in (msg.location or {}).get("url", "")
            else None,
        )

        page.goto(f"{BASE}/login", wait_until="domcontentloaded")
        page.wait_for_timeout(500)
        page.screenshot(path=str(OUT / "01-login.png"), full_page=True)

        page.fill("#login-email", "director@demo.local")
        page.fill("#login-password", "Demo@12345")
        page.click("#login-submit")
        page.wait_for_url(f"{BASE}/", timeout=15000)
        page.wait_for_timeout(1400)
        page.screenshot(path=str(OUT / "02-dashboard.png"), full_page=True)

        pages = [
            ("03-activity-detail.png", "/activities/1"),
            ("04-asset-detail.png", "/assets/1"),
            ("05-document-detail.png", "/documents/1"),
            ("06-review-inbox.png", "/review-inbox"),
            ("07-quality.png", "/quality"),
            ("08-backup.png", "/backup"),
            ("09-documents-list.png", "/documents"),
        ]
        for filename, path in pages:
            page.goto(f"{BASE}{path}", wait_until="domcontentloaded")
            page.wait_for_timeout(1400)
            page.screenshot(path=str(OUT / filename), full_page=True)
            print(f"captured {filename} <- {path} (title: {page.title()})")

        browser.close()

    if errors:
        print("Browser errors:")
        for item in errors[:20]:
            print(" ", item)
        return 1
    print(f"Captured {len(list(OUT.glob('*.png')))} screenshots into {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
