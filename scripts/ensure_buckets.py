#!/usr/bin/env python3
"""Create the local primary/backup buckets if missing (idempotent)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402


def main() -> int:
    app = create_app()
    with app.app_context():
        storage = app.extensions["storage"]
        storage.ensure_buckets()
        for side in ("primary", "backup"):
            print(f"{side}: {storage.bucket_names[side] if hasattr(storage, 'bucket_names') else 'ok'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
