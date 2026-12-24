#!/usr/bin/env python3
"""Small real HTTP performance smoke; writes reports/performance.json.

This is a Mac mini/local single-host smoke, not a load test and not a
guarantee of production capacity. Uses the seeded director account.
"""
from __future__ import annotations

import json
import os
import statistics
import time
from pathlib import Path

import requests

BASE = os.getenv("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    s = requests.Session()
    r = s.post(f"{BASE}/api/auth/login", json={"email": "director@demo.local", "password": "Demo@12345"}, timeout=10)
    r.raise_for_status()
    token = r.json()["csrf_token"]
    paths = ["/healthz", "/api/dashboard/summary", "/api/assets?page=1&per_page=20",
             "/api/activities", "/api/documents"]
    results = {}
    for path in paths:
        samples = []
        statuses = []
        for _ in range(20):
            t0 = time.perf_counter()
            resp = s.get(f"{BASE}{path}", headers={"X-CSRF-Token": token}, timeout=15)
            samples.append((time.perf_counter() - t0) * 1000)
            statuses.append(resp.status_code)
        ordered = sorted(samples)
        results[path] = {
            "requests": len(samples), "statuses": sorted(set(statuses)),
            "p50_ms": round(statistics.median(samples), 2),
            "p95_ms": round(ordered[max(0, int(len(ordered) * 0.95) - 1)], 2),
            "max_ms": round(max(samples), 2), "mean_ms": round(statistics.fmean(samples), 2),
        }
    report = {"base_url": BASE, "samples_per_path": 20, "env": "local single host (OrbStack + Gunicorn 2x4)",
              "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "results": results}
    out = ROOT / "reports" / "performance.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    for path, row in results.items():
        print(f"{path}: p95={row['p95_ms']}ms statuses={row['statuses']}")
    return 0 if all(r["statuses"] == [200] for r in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
