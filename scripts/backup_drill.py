#!/usr/bin/env python3
"""Queue backup work for current assets and verify every backup byte-for-byte.

This is the operational drill used by ``make backup-drill``. It reconciles the
current asset versions, drains pending backup jobs in-process, and compares
the SHA-256 and size of each current primary object with its verified backup
copy. Results are printed and written to reports/backup_drill.json.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402

from app import create_app  # noqa: E402
from app.config import BASE_DIR  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import Asset, AssetVersion, BackupJob  # noqa: E402
from app.worker import claim_next_job, process_job, reconcile_backups  # noqa: E402


def main() -> int:
    app = create_app()
    with app.app_context():
        storage = app.extensions["storage"]
        summary = reconcile_backups(write_csv=True)
        processed = 0
        while processed < 200:
            job_id = claim_next_job()
            if job_id is None:
                break
            process_job(job_id)
            processed += 1
        assets = db.session.execute(select(Asset).order_by(Asset.id)).scalars().all()
        rows = []
        for asset in assets:
            version = db.session.execute(
                select(AssetVersion).where(
                    AssetVersion.asset_id == asset.id,
                    AssetVersion.version_no == asset.current_version,
                )
            ).scalar_one_or_none()
            if version is None:
                rows.append({"asset_id": asset.id, "ok": False, "reason": "no current version"})
                continue
            primary = storage.get_object_bytes("primary", version.storage_key)
            job = db.session.execute(
                select(BackupJob).where(
                    BackupJob.asset_id == asset.id,
                    BackupJob.version_no == version.version_no,
                    BackupJob.status == "SUCCESS",
                ).order_by(BackupJob.id.desc()).limit(1)
            ).scalar_one_or_none()
            backup = storage.get_object_bytes("backup", job.remote_key) if job and job.remote_key else None
            primary_sha = hashlib.sha256(primary).hexdigest()
            backup_sha = hashlib.sha256(backup).hexdigest() if backup is not None else None
            ok = bool(job and job.remote_key and primary_sha == version.sha256
                      and backup_sha == primary_sha and len(backup) == len(primary))
            rows.append({
                "asset_id": asset.id, "version_no": version.version_no,
                "primary_sha256": primary_sha, "backup_sha256": backup_sha,
                "size": len(primary), "backup_key": job.remote_key if job else None, "ok": ok,
            })
        report = {"reconcile": summary, "processed_jobs": processed,
                  "verified": sum(1 for row in rows if row["ok"]), "assets": len(rows), "rows": rows}
        out = Path(BASE_DIR) / "reports" / "backup_drill.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: report[k] for k in ("processed_jobs", "verified", "assets")}, ensure_ascii=False))
        return 0 if report["verified"] == report["assets"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
