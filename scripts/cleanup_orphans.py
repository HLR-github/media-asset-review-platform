#!/usr/bin/env python3
"""Report (and optionally remove) objects that no database row references.

Default mode is a read-only dry run. Pass ``--apply`` to delete the reported
objects. Assets are referenced by every AssetVersion row (all versions, not
just the current one); backup objects are referenced by the recorded
BackupJob.remote_key. Never touches database rows.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import AssetVersion, BackupJob  # noqa: E402


def find_orphans(storage, session) -> dict[str, list[str]]:
    keep_primary = set(session.execute(select(AssetVersion.storage_key)).scalars().all())
    keep_backup = {
        key for key in session.execute(select(BackupJob.remote_key)).scalars().all() if key
    }
    return {
        "primary": sorted(set(storage.list_keys("primary")) - keep_primary),
        "backup": sorted(set(storage.list_keys("backup")) - keep_backup),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Find or delete unreferenced object-store objects")
    parser.add_argument("--apply", action="store_true", help="delete reported orphan objects")
    args = parser.parse_args(argv)
    app = create_app()
    with app.app_context():
        storage = app.extensions["storage"]
        orphans = find_orphans(storage, db.session)
        total = len(orphans["primary"]) + len(orphans["backup"])
        print(json.dumps({"mode": "apply" if args.apply else "dry-run", "orphans": orphans,
                          "total": total}, ensure_ascii=False, indent=2))
        if args.apply:
            for side in ("primary", "backup"):
                for key in orphans[side]:
                    storage.remove_object(side, key)
            print(f"deleted {total} orphan object(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
