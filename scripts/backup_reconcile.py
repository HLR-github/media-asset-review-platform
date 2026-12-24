#!/usr/bin/env python3
"""Verify every current asset version's primary/backup objects and requeue gaps."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from app.worker import reconcile_backups  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backup reconciliation")
    parser.add_argument("--no-csv", action="store_true")
    parser.add_argument("--reports-dir", default=None)
    args = parser.parse_args(argv)
    app = create_app()
    with app.app_context():
        summary = reconcile_backups(write_csv=not args.no_csv, reports_dir=args.reports_dir)
        print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
