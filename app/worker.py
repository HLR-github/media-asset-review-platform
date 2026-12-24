"""Independent backup worker + daily reconciliation loop.

Run with ``python -m app.worker`` (or ``--once`` in tests/CLI). Jobs are claimed
with ``SELECT ... FOR UPDATE SKIP LOCKED`` so multiple worker processes never
handle the same job concurrently. The primary object is copied to the backup
bucket, then size and SHA-256 are verified from a fresh read of the target.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import logging
import os
import time
from datetime import timedelta
from pathlib import Path

from sqlalchemy import and_, or_, select

from app.audit import write_audit
from app.config import BASE_DIR
from app.extensions import db
from app.metrics import BACKUP_FAILURES, BACKUP_JOBS_TOTAL, refresh_backup_queue_metrics
from app.models import Asset, AssetVersion, BackupJob, utcnow

logger = logging.getLogger("app.worker")


def _fail_job(job_id: int, exc: Exception) -> None:
    """Record a failed attempt and schedule exponential retry while attempts remain."""
    cfg_retry_base = float(os.getenv("BACKUP_BACKOFF_BASE_SECONDS", "2"))
    try:
        job = db.session.get(BackupJob, job_id)
        if job is None or job.status != "RUNNING":
            db.session.rollback()
            return
        asset = db.session.get(Asset, job.asset_id)
        job.last_error = f"{type(exc).__name__}: {str(exc)[:280]}"
        job.status = "FAILED"
        job.updated_at = utcnow()
        if job.attempts < job.max_attempts:
            delay = min(cfg_retry_base * (2 ** max(0, job.attempts - 1)), 3600.0)
            job.next_attempt_at = utcnow() + timedelta(seconds=delay)
        else:
            job.next_attempt_at = utcnow()
        if asset is not None and job.version_no == asset.current_version:
            asset.backup_status = "FAILED"
            asset.backup_updated_at = utcnow()
        write_audit(
            "asset_backup_failed", "asset", job.asset_id,
            {"version_no": job.version_no, "job_id": job.id, "attempt": job.attempts,
             "max_attempts": job.max_attempts, "error": job.last_error},
        )
        db.session.commit()
        refresh_backup_queue_metrics()
        BACKUP_JOBS_TOTAL.labels(outcome="failed" if job.attempts >= job.max_attempts else "retry").inc()
        BACKUP_FAILURES.labels(reason="exception").inc()
        logger.warning("backup job %s attempt %s/%s failed: %s", job.id, job.attempts, job.max_attempts, job.last_error)
        # Notify viewers only after the failed-attempt transaction is committed.
        try:
            from app.events_bus import publish_event
            from app.permissions import users_who_can_view_asset

            if asset is not None:
                publish_event("asset.backup_failed", asset.id, users_who_can_view_asset(asset), {
                    "asset_id": asset.id, "version_no": job.version_no, "job_id": job.id,
                    "attempt": job.attempts, "max_attempts": job.max_attempts,
                    "status": job.status,
                })
        except Exception:  # notifications must never break job handling
            logger.exception("could not publish backup failure event for job %s", job_id)
    except Exception:
        db.session.rollback()
        logger.exception("could not persist failure for backup job %s", job_id)


def _complete_job(job_id: int, remote_key: str, digest: str) -> None:
    job = db.session.get(BackupJob, job_id)
    if job is None or job.status != "RUNNING":
        db.session.rollback()
        return
    asset = db.session.get(Asset, job.asset_id)
    job.status = "SUCCESS"
    job.remote_key = remote_key
    job.remote_sha256 = digest
    job.last_error = None
    job.completed_at = utcnow()
    job.next_attempt_at = utcnow()
    if asset is not None and job.version_no == asset.current_version:
        asset.backup_status = "SUCCESS"
        asset.backup_updated_at = utcnow()
    write_audit("asset_backup_succeeded", "asset", job.asset_id,
                {"version_no": job.version_no, "job_id": job.id, "remote_key": remote_key,
                 "sha256": digest, "attempt": job.attempts})
    db.session.commit()
    refresh_backup_queue_metrics()
    BACKUP_JOBS_TOTAL.labels(outcome="success").inc()
    logger.info("backup job %s succeeded: %s", job.id, remote_key)
    try:
        from app.events_bus import publish_event
        from app.permissions import users_who_can_view_asset

        if asset is not None:
            publish_event("asset.backup_succeeded", asset.id, users_who_can_view_asset(asset), {
                "asset_id": asset.id, "version_no": job.version_no, "job_id": job.id,
                "remote_key": remote_key, "status": "SUCCESS",
            })
    except Exception:
        logger.exception("could not publish backup success event for job %s", job_id)


def process_job(job_id: int) -> bool:
    """Process one claimed RUNNING job. Returns True when handled."""
    from flask import current_app

    job = db.session.get(BackupJob, job_id)
    if job is None or job.status != "RUNNING":
        db.session.rollback()
        return False
    asset_id, version_no = job.asset_id, job.version_no
    version = db.session.execute(
        select(AssetVersion).where(
            AssetVersion.asset_id == asset_id, AssetVersion.version_no == version_no
        )
    ).scalar_one_or_none()
    if version is None:
        _fail_job(job_id, RuntimeError("asset version does not exist"))
        return True
    storage_key = version.storage_key
    mime = version.mime
    expected_size = version.size
    expected_sha = version.sha256
    # End the read transaction before network IO so a concurrent new upload is
    # observed when the job finishes (no stale REPEATABLE READ snapshot).
    db.session.rollback()

    storage = current_app.extensions["storage"]
    try:
        data = storage.get_object_bytes("primary", storage_key)
        if len(data) != expected_size:
            raise RuntimeError(f"primary size mismatch: {len(data)} != {expected_size}")
        digest = hashlib.sha256(data).hexdigest()
        if digest != expected_sha:
            raise RuntimeError("primary sha256 mismatch vs AssetVersion metadata")
        remote_key = f"backup/assets/{asset_id}/v{version_no}/{Path(storage_key).name}"
        storage.put_object("backup", remote_key, io.BytesIO(data), len(data), mime)
        stat = storage.stat_object("backup", remote_key)
        if stat is None or int(stat["size"]) != len(data):
            raise RuntimeError("backup object size verification failed")
        remote_data = storage.get_object_bytes("backup", remote_key)
        remote_digest = hashlib.sha256(remote_data).hexdigest()
        if remote_digest != digest:
            raise RuntimeError("backup object sha256 verification failed")
        _complete_job(job_id, remote_key, remote_digest)
        return True
    except Exception as exc:  # noqa: BLE001 - a failed attempt must remain visible in the queue
        _fail_job(job_id, exc)
        return True


def claim_next_job() -> int | None:
    """Claim a due job using SKIP LOCKED and mark it RUNNING."""
    now = utcnow()
    stmt = (
        select(BackupJob.id)
        .where(
            or_(
                BackupJob.status == "PENDING",
                and_(BackupJob.status == "FAILED", BackupJob.attempts < BackupJob.max_attempts),
            ),
            BackupJob.next_attempt_at <= now,
            BackupJob.attempts < BackupJob.max_attempts,
        )
        .order_by(BackupJob.next_attempt_at, BackupJob.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    try:
        job_id = db.session.execute(stmt).scalar_one_or_none()
        if job_id is None:
            db.session.rollback()
            return None
        job = db.session.get(BackupJob, job_id)
        if job is None:
            db.session.rollback()
            return None
        job.status = "RUNNING"
        job.attempts = int(job.attempts) + 1
        job.updated_at = now
        db.session.commit()
        refresh_backup_queue_metrics()
        return job_id
    except Exception:
        db.session.rollback()
        raise


def recover_stale_running(max_age_seconds: int = 900) -> int:
    """Requeue jobs left RUNNING by a crashed worker."""
    cutoff = utcnow() - timedelta(seconds=max_age_seconds)
    rows = db.session.execute(
        select(BackupJob).where(BackupJob.status == "RUNNING", BackupJob.updated_at < cutoff)
    ).scalars().all()
    for job in rows:
        job.status = "FAILED" if job.attempts >= job.max_attempts else "PENDING"
        job.next_attempt_at = utcnow() - timedelta(seconds=1)
        job.updated_at = utcnow()
        previous = (job.last_error or "").strip()
        job.last_error = f"{previous}; recovered from stale RUNNING" if previous else "recovered from stale RUNNING"
        if job.attempts >= job.max_attempts:
            asset = db.session.get(Asset, job.asset_id)
            if asset is not None and asset.current_version == job.version_no:
                asset.backup_status = "FAILED"
    if rows:
        db.session.commit()
        refresh_backup_queue_metrics()
    else:
        db.session.rollback()
    return len(rows)


def reconcile_backups(write_csv: bool = True, reports_dir: str | None = None) -> dict:
    """Verify primary/backup objects for current asset versions and requeue gaps.

    Called daily by the worker and available as ``scripts/backup_reconcile.py``.
    """
    from flask import current_app

    storage = current_app.extensions["storage"]
    assets = db.session.execute(select(Asset).order_by(Asset.id)).scalars().all()
    rows: list[dict] = []
    requeued = 0
    checked = 0
    for asset in assets:
        checked += 1
        version = db.session.execute(
            select(AssetVersion).where(
                AssetVersion.asset_id == asset.id, AssetVersion.version_no == asset.current_version
            )
        ).scalar_one_or_none()
        if version is None:
            if asset.backup_status != "FAILED":
                asset.backup_status = "FAILED"
                asset.backup_updated_at = utcnow()
            rows.append({"asset_id": asset.id, "version_no": asset.current_version, "primary": "missing-version",
                         "backup": "missing", "action": "none", "detail": "no version row"})
            continue
        primary_stat = storage.stat_object("primary", version.storage_key)
        # latest successful job for this exact version
        success_job = db.session.execute(
            select(BackupJob).where(
                BackupJob.asset_id == asset.id, BackupJob.version_no == version.version_no,
                BackupJob.status == "SUCCESS",
            ).order_by(BackupJob.id.desc()).limit(1)
        ).scalar_one_or_none()
        backup_ok = False
        detail = ""
        if success_job and success_job.remote_key:
            try:
                bstat = storage.stat_object("backup", success_job.remote_key)
                if bstat is None:
                    detail = "backup object missing"
                elif primary_stat and int(bstat["size"]) != int(primary_stat["size"]):
                    detail = "backup size mismatch"
                else:
                    pdata = storage.get_object_bytes("primary", version.storage_key)
                    bdata = storage.get_object_bytes("backup", success_job.remote_key)
                    if hashlib.sha256(pdata).hexdigest() != hashlib.sha256(bdata).hexdigest():
                        detail = "backup sha256 mismatch"
                    elif hashlib.sha256(pdata).hexdigest() != version.sha256:
                        detail = "primary sha256 mismatch metadata"
                    else:
                        backup_ok = True
            except Exception as exc:  # missing objects and storage read errors are both gaps
                detail = f"{type(exc).__name__}: {str(exc)[:120]}"
        else:
            detail = "no SUCCESS backup job for current version"
        action = "ok"
        if primary_stat is None:
            action = "primary_missing"
            detail = (detail + "; " if detail else "") + "primary object missing; not requeued"
            asset.backup_status = "FAILED"
            asset.backup_updated_at = utcnow()
        elif not backup_ok:
            active = db.session.execute(
                select(BackupJob).where(
                    BackupJob.asset_id == asset.id, BackupJob.version_no == version.version_no,
                    BackupJob.status.in_(["PENDING", "RUNNING"]),
                ).limit(1)
            ).scalar_one_or_none()
            if active is None:
                db.session.add(BackupJob(
                    asset_id=asset.id, version_no=version.version_no, target="SECONDARY_MINIO",
                    status="PENDING", attempts=0,
                    max_attempts=int(current_app.config["BACKUP_MAX_ATTEMPTS"]),
                    next_attempt_at=utcnow() - timedelta(seconds=1),
                ))
                requeued += 1
                action = "requeued"
            else:
                action = "active-job"
            asset.backup_status = "PENDING"
            asset.backup_updated_at = utcnow()
        else:
            if asset.backup_status != "SUCCESS":
                asset.backup_status = "SUCCESS"
                asset.backup_updated_at = utcnow()
                action = "status-repaired"
        rows.append({
            "asset_id": asset.id, "version_no": version.version_no,
            "primary": "ok" if primary_stat else "missing",
            "backup": "ok" if backup_ok else "missing-or-bad",
            "action": action, "detail": detail,
        })
    db.session.commit()
    refresh_backup_queue_metrics()
    summary = {"checked": checked, "requeued": requeued, "ok": sum(1 for r in rows if r["action"] == "ok")}
    if write_csv:
        out_dir = Path(reports_dir or os.getenv("REPORTS_DIR", str(BASE_DIR / "reports")))
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / "backup_reconciliation.csv"
        fields = ["asset_id", "version_no", "primary", "backup", "action", "detail", "checked_at"]
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=fields)
            writer.writeheader()
            checked_at = utcnow().isoformat() + "Z"
            for row in rows:
                writer.writerow({**row, "checked_at": checked_at})
        summary["csv"] = str(path)
    logger.info("backup reconciliation: %s", summary)
    return summary


def run_loop(once: bool = False, interval: float = 1.0, reconcile_interval: float = 86400.0,
             max_jobs: int | None = None) -> int:
    """Run worker loop in the current process. Returns number of jobs processed."""
    processed = 0
    next_reconcile = time.monotonic() + max(1.0, min(reconcile_interval, 1.0))  # reconcile soon at startup
    while True:
        with app_context():
            try:
                recover_stale_running()
            except Exception:
                db.session.rollback()
                logger.exception("stale RUNNING recovery failed")
            if time.monotonic() >= next_reconcile:
                try:
                    reconcile_backups()
                except Exception:
                    db.session.rollback()
                    logger.exception("backup reconciliation failed")
                next_reconcile = time.monotonic() + max(60.0, reconcile_interval)
            job_id = None
            try:
                job_id = claim_next_job()
            except Exception:
                db.session.rollback()
                logger.exception("claim next backup job failed")
            if job_id is not None:
                processed += 1
                process_job(job_id)
                if once or (max_jobs is not None and processed >= max_jobs):
                    break
                continue
        if once:
            break
        time.sleep(max(0.2, min(interval, 30.0)))
    return processed


# Flask app object is only created lazily inside run_loop so importing this module
# (for unit tests or helper functions) never touches the network.
def app_context():
    from app import create_app

    app = create_app()
    return app.app_context()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Media platform backup worker")
    parser.add_argument("--once", action="store_true", help="claim and process at most one due job")
    parser.add_argument("--interval", type=float, default=float(os.getenv("BACKUP_POLL_INTERVAL_SECONDS", "1")))
    parser.add_argument("--reconcile-interval", type=float, default=float(os.getenv("BACKUP_RECONCILE_INTERVAL_SECONDS", "86400")))
    parser.add_argument("--max-jobs", type=int, default=None)
    parser.add_argument("--reconcile-only", action="store_true", help="run reconciliation once and exit")
    args = parser.parse_args(argv)
    from app.logging_setup import JsonFormatter

    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(
        level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
        handlers=[handler],
        force=True,
    )
    if args.reconcile_only:
        with app_context():
            summary = reconcile_backups()
            print(summary)
        return 0
    try:
        return 0 if run_loop(once=args.once, interval=args.interval,
                             reconcile_interval=args.reconcile_interval, max_jobs=args.max_jobs) >= 0 else 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
