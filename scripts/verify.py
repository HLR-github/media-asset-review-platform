#!/usr/bin/env python3
"""Read-only acceptance smoke against a running local stack.

Usage: ``.venv/bin/python scripts/verify.py [BASE_URL]`` (default 127.0.0.1:8000).
This only verifies health/readiness/metrics and login/list APIs; it does not
mutate business data and is safe to run against the seeded demo database.
"""
from __future__ import annotations

import os
import sys

import requests

BASE = (sys.argv[1] if len(sys.argv) > 1 else os.getenv("BASE_URL", "http://127.0.0.1:8000")).rstrip("/")
ACCOUNTS = {
    "director": ("director@demo.local", "Demo@12345"),
    "editor": ("editor@demo.local", "Demo@12345"),
    "photographer": ("photographer@demo.local", "Demo@12345"),
    "viewer": ("viewer@demo.local", "Demo@12345"),
    "contributor": ("contributor@demo.local", "Demo@12345"),
}
checks: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    checks.append((name, bool(cond), detail))
    print(("PASS" if cond else "FAIL") + f" {name}" + (f" :: {detail}" if detail else ""))


def main() -> int:
    try:
        r = requests.get(f"{BASE}/healthz", timeout=5)
        check("GET /healthz", r.status_code == 200, str(r.status_code))
        r = requests.get(f"{BASE}/readyz", timeout=10)
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        check("GET /readyz", r.status_code == 200 and body.get("status") == "ok",
              ", ".join(f"{k}={(v if isinstance(v, str) else v.get('status',''))}" for k, v in (body.get("checks") or {}).items()))
        r = requests.get(f"{BASE}/metrics", headers={"X-Metrics-Token": os.getenv("METRICS_TOKEN", "")}, timeout=5)
        text = r.text
        for name in ("http_requests_total", "http_request_duration_seconds", "backup_jobs_total"):
            check(f"GET /metrics contains {name}", r.status_code == 200 and name in text, str(r.status_code))
    except Exception as exc:
        print(f"FAIL network: {type(exc).__name__}: {exc}")
        return 1
    for role, (email, password) in ACCOUNTS.items():
        s = requests.Session()
        try:
            r = s.post(f"{BASE}/api/auth/login", json={"email": email, "password": password}, timeout=10)
            data = r.json() if r.status_code == 200 else {}
            ok = r.status_code == 200 and data.get("user", {}).get("role") == role
            check(f"login {role}", ok, str(r.status_code))
            r = s.get(f"{BASE}/api/auth/me", timeout=10)
            check(f"/api/auth/me {role}", r.status_code == 200 and r.json().get("user", {}).get("role") == role)
        finally:
            s.close()
    s = requests.Session()
    try:
        r = s.post(f"{BASE}/api/auth/login", json={"email": ACCOUNTS["director"][0],
                                                  "password": ACCOUNTS["director"][1]}, timeout=10)
        token = r.json().get("csrf_token", "")
        for path in ("/api/dashboard/summary", "/api/activities", "/api/tasks", "/api/assets",
                     "/api/documents", "/api/review-inbox", "/api/quality/summary", "/api/audit-logs"):
            r = s.get(f"{BASE}{path}", headers={"X-CSRF-Token": token}, timeout=15)
            check(f"GET {path}", r.status_code == 200, str(r.status_code))
    finally:
        s.close()
    failed = [name for name, ok, _ in checks if not ok]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
