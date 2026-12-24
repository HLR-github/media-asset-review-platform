#!/usr/bin/env python3
"""Run one strict integration test per fault mode and record whether the
guard catches the injected defect.

Each mode is a separate pytest subprocess because the testing config only
allows FAULT_INJECTION_MODE to be set through the explicit benchmark env var
(FAULT_BENCHMARK_MODE), and production startup refuses it entirely.

Usage: .venv/bin/python scripts/fault_benchmark.py
Output: reports/fault_injection.csv
"""
from __future__ import annotations

import csv
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "reports" / "fault_injection.csv"

# A failing test (pytest exit 1) means the strict guard observed the injected defect.
MODE_TO_TEST = {
    "cache_stale": "tests/integration/test_core_utility_flow.py::test_asset_detail_cache_hit_and_write_invalidation",
    "duplicate_review": "tests/integration/test_documents_versions_flow.py::test_document_return_new_version_and_duplicate_review",
    "permission_bypass": "tests/integration/test_assets_lifecycle_flow.py::test_upload_validation_duplicate_version_download",
    "duplicate_upload": "tests/integration/test_assets_lifecycle_flow.py::test_upload_validation_duplicate_version_download",
    "illegal_state_transition": "tests/integration/test_assets_lifecycle_flow.py::test_asset_review_publish_archive_permissions",
    "version_mismatch": "tests/integration/test_documents_versions_flow.py::test_document_review_publish_archive_and_copy_to_push",
    "orphan_file": "tests/integration/test_assets_lifecycle_flow.py::test_upload_validation_duplicate_version_download",
    "audit_missing": "tests/integration/test_audit_fault_flow.py::test_audit_missing_fault_suppresses_audit",
}


def main() -> int:
    rows = []
    all_detected = True
    for mode, node in MODE_TO_TEST.items():
        env = os.environ.copy()
        env["FAULT_BENCHMARK_MODE"] = mode
        started = time.monotonic()
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-x", "--no-header", node],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=180,
            )
            returncode = proc.returncode
            output = (proc.stdout or "") + "\n" + (proc.stderr or "")
        except subprocess.TimeoutExpired as exc:
            returncode = 124
            output = f"timeout after 180s: {exc}"
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        summary = lines[-1] if lines else ""
        detected = returncode == 1
        all_detected = all_detected and detected
        rows.append({
            "fault_mode": mode,
            "test_node": node,
            "detected": "YES" if detected else "NO",
            "pytest_exit_code": returncode,
            "duration_seconds": round(time.monotonic() - started, 2),
            "failure_summary": summary[:400],
        })
        print(f"{mode:24} detected={detected} rc={returncode} ({rows[-1]['duration_seconds']}s) {summary[:120]}")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {OUT}; all_detected={all_detected}")
    return 0 if all_detected else 1


if __name__ == "__main__":
    raise SystemExit(main())
