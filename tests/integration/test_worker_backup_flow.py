"""Integration tests for the backup worker, backup-job API and audit-log API.

These tests run against real MySQL / Redis / RustFS using the isolated
``*_test_w`` resources selected by the TEST_* environment variables (see
tests/conftest.py).  Run with::

    TEST_DATABASE_URL='mysql+pymysql://media:media_pass@127.0.0.1:3306/media_review_test_w?charset=utf8mb4' \\
    TEST_REDIS_URL='redis://127.0.0.1:6379/14' \\
    TEST_PRIMARY_BUCKET='media-primary-test-w' \\
    TEST_BACKUP_BUCKET='media-backup-test-w' \\
    .venv/bin/python -m pytest tests/integration/test_worker_backup_flow.py -q --no-header --maxfail=1
"""
from __future__ import annotations

import csv
import hashlib
import io
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from app import worker
from app.extensions import db
from app.models import Asset, AssetVersion, AuditLog, BackupJob, utcnow
from app.storage import StorageError
from tests.conftest import PNG_BYTES, PNG_BYTES_2

# --- helpers ---------------------------------------------------------------


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_due(app, job_id):
    """Force a job to be due now.

    MySQL DATETIME(0) rounds microseconds to the nearest second, so a
    next_attempt_at of utcnow() can sit up to 0.5s in the future and the first
    claim would skip the fresh job. Tests therefore move the clock explicitly.
    """
    _set_job(app, job_id, next_attempt_at=utcnow() - timedelta(seconds=5))


def _upload(app, login, upload_asset, activity, content=PNG_BYTES, filename="测试素材.png", **extra):
    asset = upload_asset(
        login("photographer"), activity_id=activity["id"], content=content, filename=filename, **extra
    )
    # The upload creates the PENDING job with next_attempt_at=utcnow(); make it
    # unequivocally due so the next claim is deterministic (see _make_due).
    for job_id in _job_ids(app, asset["id"]):
        _make_due(app, job_id)
    return asset


def _job_ids(app, asset_id=None):
    with app.app_context():
        stmt = select(BackupJob.id).order_by(BackupJob.id)
        if asset_id is not None:
            stmt = stmt.where(BackupJob.asset_id == asset_id)
        return list(db.session.execute(stmt).scalars())


def _job(app, job_id):
    with app.app_context():
        row = db.session.get(BackupJob, job_id)
        assert row is not None, f"backup job {job_id} missing"
        return {c.name: getattr(row, c.name) for c in BackupJob.__table__.columns}


def _asset(app, asset_id):
    with app.app_context():
        row = db.session.get(Asset, asset_id)
        assert row is not None, f"asset {asset_id} missing"
        return {c.name: getattr(row, c.name) for c in Asset.__table__.columns}


def _version(app, asset_id, version_no=1):
    with app.app_context():
        row = db.session.execute(
            select(AssetVersion).where(
                AssetVersion.asset_id == asset_id, AssetVersion.version_no == version_no
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return {
            "id": row.id,
            "storage_key": row.storage_key,
            "sha256": row.sha256,
            "size": row.size,
            "mime": row.mime,
        }


def _audits(app, action=None):
    with app.app_context():
        stmt = select(AuditLog).order_by(AuditLog.id)
        if action is not None:
            stmt = stmt.where(AuditLog.action == action)
        rows = db.session.execute(stmt).scalars().all()
        return [
            {
                "id": r.id,
                "actor_id": r.actor_id,
                "action": r.action,
                "entity_type": r.entity_type,
                "entity_id": r.entity_id,
                "request_id": r.request_id,
                "detail": r.detail,
            }
            for r in rows
        ]


def _claim(app):
    with app.app_context():
        return worker.claim_next_job()


def _process(app, job_id):
    with app.app_context():
        return worker.process_job(job_id)


def _claim_and_process(app):
    with app.app_context():
        job_id = worker.claim_next_job()
        assert job_id is not None, "expected a due backup job to claim"
        assert worker.process_job(job_id) is True
        return job_id


def _set_job(app, job_id, **fields):
    with app.app_context():
        row = db.session.get(BackupJob, job_id)
        assert row is not None
        for name, value in fields.items():
            setattr(row, name, value)
        db.session.commit()


def _backed_up_asset(app, login, upload_asset, activity, content, filename, **extra):
    """Upload an asset, run one claim+process cycle, and assert the backup succeeded."""
    asset = _upload(app, login, upload_asset, activity, content=content, filename=filename, **extra)
    job_id = _job_ids(app, asset["id"])[0]
    with app.app_context():
        assert worker.claim_next_job() == job_id
        assert worker.process_job(job_id) is True
    assert _job(app, job_id)["status"] == "SUCCESS"
    return asset, job_id


# --- worker: claim locking semantics --------------------------------------


def test_claim_next_job_sets_running_increments_attempts_and_enforces_limits(
    app, login, activity, upload_asset
):
    asset = _upload(app, login, upload_asset, activity, filename="claim.png")
    job_id = _job_ids(app, asset["id"])[0]
    max_attempts = app.config["BACKUP_MAX_ATTEMPTS"]
    initial = _job(app, job_id)
    assert (initial["status"], initial["attempts"], initial["max_attempts"]) == (
        "PENDING",
        0,
        max_attempts,
    )
    assert _job(app, job_id)["asset_id"] == asset["id"]

    assert _claim(app) == job_id
    claimed = _job(app, job_id)
    assert (claimed["status"], claimed["attempts"]) == ("RUNNING", 1)
    assert claimed["updated_at"] is not None
    # A RUNNING job is never handed out to a second claim.
    assert _claim(app) is None

    # A FAILED job with attempts left is reclaimed and the counter keeps growing.
    _set_job(app, job_id, status="FAILED", attempts=2, next_attempt_at=utcnow() - timedelta(seconds=1))
    assert _claim(app) == job_id
    assert (_job(app, job_id)["status"], _job(app, job_id)["attempts"]) == ("RUNNING", 3)

    # Exhausted FAILED / PENDING jobs are not claimable, even when due.
    _set_job(app, job_id, status="FAILED", attempts=max_attempts, next_attempt_at=utcnow() - timedelta(seconds=1))
    assert _claim(app) is None
    _set_job(app, job_id, status="PENDING", attempts=max_attempts, next_attempt_at=utcnow() - timedelta(seconds=1))
    assert _claim(app) is None

    # A PENDING job with attempts left but a future next_attempt_at is not due yet.
    _set_job(app, job_id, status="PENDING", attempts=0, next_attempt_at=utcnow() + timedelta(hours=1))
    assert _claim(app) is None
    _set_job(app, job_id, next_attempt_at=utcnow() - timedelta(seconds=1))
    assert _claim(app) == job_id
    assert (_job(app, job_id)["status"], _job(app, job_id)["attempts"]) == ("RUNNING", 1)


def test_claim_next_job_orders_by_next_attempt_then_id(app, login, activity, upload_asset):
    a1 = _upload(app, login, upload_asset, activity, content=PNG_BYTES, filename="order1.png")
    a2 = _upload(app, login, upload_asset, activity, content=PNG_BYTES_2, filename="order2.png")
    j1 = _job_ids(app, a1["id"])[0]
    j2 = _job_ids(app, a2["id"])[0]
    assert j1 < j2

    # j1 is due later, j2 earlier -> j2 wins even though its id is larger.
    _set_job(app, j1, next_attempt_at=utcnow() + timedelta(hours=1))
    _set_job(app, j2, next_attempt_at=utcnow() - timedelta(minutes=1))
    assert _claim(app) == j2
    # Now j1 is the only due job.
    _set_job(app, j1, next_attempt_at=utcnow() - timedelta(seconds=1))
    assert _claim(app) == j1

    # Same next_attempt_at -> the lower id is claimed first.
    same = utcnow() - timedelta(minutes=2)
    _set_job(app, j1, status="PENDING", attempts=0, next_attempt_at=same)
    _set_job(app, j2, status="PENDING", attempts=0, next_attempt_at=same)
    assert _claim(app) == j1
    assert _claim(app) == j2


def test_claim_next_job_skips_row_locked_by_another_transaction(
    app, login, activity, upload_asset
):
    """SKIP LOCKED: a row locked by a concurrent transaction is skipped, not waited on."""
    asset = _upload(app, login, upload_asset, activity, filename="locked.png")
    job_id = _job_ids(app, asset["id"])[0]
    with app.app_context():
        with db.engine.connect() as lock_conn:
            trans = lock_conn.begin()
            locked = lock_conn.execute(
                select(BackupJob.id).where(BackupJob.id == job_id).with_for_update()
            ).scalar_one()
            assert locked == job_id
            # Another session cannot see the lock, so with SKIP LOCKED there is nothing to claim.
            assert _claim(app) is None
            trans.rollback()
        # Once the competing lock is released, the job is claimable exactly once.
        assert _claim(app) == job_id
        assert _claim(app) is None


# --- worker: success / failure / retries ---------------------------------


def test_process_job_success_copies_object_and_writes_metadata_and_audit(
    app, login, activity, upload_asset
):
    asset = _upload(app, login, upload_asset, activity, filename="success.png", title="成功备份素材")
    aid = asset["id"]
    job_id = _job_ids(app, aid)[0]
    assert _job(app, job_id)["status"] == "PENDING"

    assert _claim(app) == job_id
    assert _process(app, job_id) is True

    job = _job(app, job_id)
    digest = _sha(PNG_BYTES)
    version = _version(app, aid)
    # The backup key mirrors the generated (hash-named) primary storage key.
    expected_key = f"backup/assets/{aid}/v1/{Path(version['storage_key']).name}"
    assert job["status"] == "SUCCESS"
    assert job["attempts"] == 1 and job["max_attempts"] == app.config["BACKUP_MAX_ATTEMPTS"]
    assert job["last_error"] is None and job["completed_at"] is not None
    assert job["remote_key"] == expected_key
    assert job["remote_sha256"] == digest
    assert job["next_attempt_at"] is not None

    asset_row = _asset(app, aid)
    assert asset_row["backup_status"] == "SUCCESS"
    assert asset_row["backup_updated_at"] is not None
    assert asset_row["sha256"] == digest

    storage = app.extensions["storage"]
    assert storage.list_keys("backup") == [expected_key]
    assert storage.get_object_bytes("backup", expected_key) == PNG_BYTES
    version = _version(app, aid)
    assert version["sha256"] == digest
    assert storage.get_object_bytes("primary", version["storage_key"]) == PNG_BYTES

    audits = _audits(app, "asset_backup_succeeded")
    assert len(audits) == 1
    entry = audits[0]
    assert (entry["entity_type"], entry["entity_id"]) == ("asset", aid)
    assert entry["actor_id"] is None  # worker context has no authenticated user
    assert entry["detail"] == {
        "version_no": 1,
        "job_id": job_id,
        "remote_key": expected_key,
        "sha256": digest,
        "attempt": 1,
    }

    # A second process_job call on a finished job is a no-op.
    assert _process(app, job_id) is False
    assert _job(app, job_id)["status"] == "SUCCESS"
    assert len(_audits(app, "asset_backup_succeeded")) == 1


def test_missing_asset_version_failure_exhaustion_and_manual_retry(
    app, login, activity, upload_asset, monkeypatch
):
    asset = _upload(app, login, upload_asset, activity, filename="missing-version.png")
    aid = asset["id"]
    job_id = _job_ids(app, aid)[0]
    max_attempts = app.config["BACKUP_MAX_ATTEMPTS"]
    # Make retries immediately due so the whole attempt sequence is deterministic and fast.
    monkeypatch.setenv("BACKUP_BACKOFF_BASE_SECONDS", "0")

    with app.app_context():
        version = db.session.execute(
            select(AssetVersion).where(AssetVersion.asset_id == aid)
        ).scalar_one()
        db.session.delete(version)
        db.session.commit()

    for attempt in range(1, max_attempts + 1):
        if attempt > 1:
            # _fail_job schedules the retry at utcnow(); DATETIME rounding can push
            # that up to 0.5s ahead, so make the retry explicitly due.
            _make_due(app, job_id)
        assert _claim(app) == job_id, f"attempt {attempt} should be claimable"
        assert _process(app, job_id) is True
        job = _job(app, job_id)
        assert job["status"] == "FAILED"
        assert job["attempts"] == attempt
        assert job["last_error"] == "RuntimeError: asset version does not exist"
        assert job["remote_key"] is None and job["remote_sha256"] is None
        assert job["next_attempt_at"] is not None

    # Exhausted: the worker claim query refuses the job even though next_attempt_at is now due.
    exhausted = _job(app, job_id)
    assert exhausted["next_attempt_at"] <= utcnow() + timedelta(seconds=1)
    assert _claim(app) is None
    assert _asset(app, aid)["backup_status"] == "FAILED"

    audits = _audits(app, "asset_backup_failed")
    assert len(audits) == max_attempts
    assert [a["detail"]["attempt"] for a in audits] == list(range(1, max_attempts + 1))
    assert all(a["detail"]["job_id"] == job_id for a in audits)
    assert all(a["detail"]["max_attempts"] == max_attempts for a in audits)
    assert audits[0]["detail"]["version_no"] == 1
    assert audits[0]["detail"]["error"] == "RuntimeError: asset version does not exist"

    # A director can manually reset an exhausted job; the worker can then claim it again.
    director = login("director")
    resp = director.post(f"/api/backup-jobs/{job_id}/retry")
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()["job"]
    assert body["status"] == "PENDING"
    assert body["attempts"] == 0
    assert body["last_error"] is None and body["completed_at"] is None
    reset = _job(app, job_id)
    assert reset["status"] == "PENDING" and reset["attempts"] == 0
    assert _asset(app, aid)["backup_status"] == "PENDING"
    retry_audits = _audits(app, "backup_retry_requested")
    assert len(retry_audits) == 1
    assert retry_audits[0]["entity_type"] == "backup_job"
    assert retry_audits[0]["entity_id"] == job_id
    assert retry_audits[0]["actor_id"] == director.user_id
    assert retry_audits[0]["detail"] == {"asset_id": aid, "version_no": 1}

    # The manual reset makes the job claimable again with a fresh attempt counter.
    _make_due(app, job_id)
    assert _claim(app) == job_id
    assert (_job(app, job_id)["status"], _job(app, job_id)["attempts"]) == ("RUNNING", 1)


def test_process_job_fails_on_primary_hash_mismatch_and_backup_size_verification(
    app, login, activity, upload_asset, monkeypatch
):
    # Keep failed-attempt backoff far in the future so a failed job never becomes due mid-test.
    monkeypatch.setenv("BACKUP_BACKOFF_BASE_SECONDS", "100")
    storage = app.extensions["storage"]

    # 1) The primary object was corrupted after upload (same size, different bytes).
    a1 = _upload(app, login, upload_asset, activity, filename="corrupt-primary.png")
    version = _version(app, a1["id"])
    corrupted = PNG_BYTES[:-1] + bytes([PNG_BYTES[-1] ^ 0xFF])
    assert len(corrupted) == len(PNG_BYTES)
    storage.put_object("primary", version["storage_key"], io.BytesIO(corrupted), len(corrupted), "image/png")
    job_id = _claim_and_process(app)
    job = _job(app, job_id)
    assert job["status"] == "FAILED"
    assert job["attempts"] == 1
    assert job["last_error"] == "RuntimeError: primary sha256 mismatch vs AssetVersion metadata"
    assert job["remote_key"] is None
    assert _asset(app, a1["id"])["backup_status"] == "FAILED"
    assert storage.list_keys("backup") == []
    assert len(_audits(app, "asset_backup_failed")) == 1

    # 2) The backup target reports a wrong size during verification.
    a2 = _upload(app, login, upload_asset, activity, content=PNG_BYTES_2, filename="verify-size.png")
    real_stat = storage.stat_object

    def lying_stat(side, key):
        if side == "backup":
            return {"size": 1, "etag": "fake"}
        return real_stat(side, key)

    monkeypatch.setattr(storage, "stat_object", lying_stat)
    job_id2 = _claim_and_process(app)
    job2 = _job(app, job_id2)
    assert job2["status"] == "FAILED"
    assert job2["attempts"] == 1
    assert job2["last_error"] == "RuntimeError: backup object size verification failed"
    assert _asset(app, a2["id"])["backup_status"] == "FAILED"
    assert job2["completed_at"] is None


def test_process_job_fails_when_backup_sha_verification_mismatch(
    app, login, activity, upload_asset, monkeypatch
):
    monkeypatch.setenv("BACKUP_BACKOFF_BASE_SECONDS", "100")
    storage = app.extensions["storage"]
    asset = _upload(app, login, upload_asset, activity, filename="verify-sha.png")
    real_get = storage.get_object_bytes

    def corrupt_backup_read(side, key, offset=None, length=None):
        data = real_get(side, key, offset=offset, length=length)
        if side == "backup":
            return data[:-1] + bytes([data[-1] ^ 0xFF])
        return data

    monkeypatch.setattr(storage, "get_object_bytes", corrupt_backup_read)
    job_id = _claim_and_process(app)
    job = _job(app, job_id)
    assert job["status"] == "FAILED"
    assert job["attempts"] == 1
    assert job["last_error"] == "RuntimeError: backup object sha256 verification failed"
    assert job["remote_key"] is None
    assert job["completed_at"] is None
    assert _asset(app, asset["id"])["backup_status"] == "FAILED"
    failed = _audits(app, "asset_backup_failed")
    assert len(failed) == 1
    assert failed[0]["detail"]["attempt"] == 1
    assert failed[0]["detail"]["error"] == job["last_error"]


# --- worker: stale RUNNING recovery --------------------------------------


def test_recover_stale_running_requeues_fresh_and_exhausts_old_jobs(app, login, activity, upload_asset):
    asset = _upload(app, login, upload_asset, activity, filename="stale.png")
    aid = asset["id"]
    job_id = _job_ids(app, aid)[0]
    max_attempts = app.config["BACKUP_MAX_ATTEMPTS"]

    assert _claim(app) == job_id  # RUNNING, attempts 1, updated_at = now
    with app.app_context():
        # A freshly updated RUNNING job is not touched.
        assert worker.recover_stale_running(max_age_seconds=900) == 0
        row = db.session.get(BackupJob, job_id)
        assert row.status == "RUNNING" and row.attempts == 1

    with app.app_context():
        row = db.session.get(BackupJob, job_id)
        row.updated_at = utcnow() - timedelta(seconds=1000)
        db.session.commit()

    with app.app_context():
        assert worker.recover_stale_running(max_age_seconds=900) == 1
        row = db.session.get(BackupJob, job_id)
        assert row.status == "PENDING"  # attempts 1 < max -> requeued, counter untouched
        assert row.attempts == 1
        # next_attempt_at is set to utcnow(); allow for MySQL's 1-second rounding.
        assert row.next_attempt_at <= utcnow() + timedelta(seconds=1)
        assert row.last_error == "recovered from stale RUNNING"
        assert worker.recover_stale_running(max_age_seconds=900) == 0

    _make_due(app, job_id)
    assert _claim(app) == job_id
    assert (_job(app, job_id)["status"], _job(app, job_id)["attempts"]) == ("RUNNING", 2)

    # Stale RUNNING at the attempt limit becomes terminal FAILED and the asset is flagged.
    with app.app_context():
        row = db.session.get(BackupJob, job_id)
        row.attempts = max_attempts
        row.updated_at = utcnow() - timedelta(seconds=1000)
        db.session.commit()
    with app.app_context():
        assert worker.recover_stale_running(max_age_seconds=900) == 1
        row = db.session.get(BackupJob, job_id)
        assert row.status == "FAILED"
        assert row.attempts == max_attempts
        assert row.next_attempt_at <= utcnow() + timedelta(seconds=1)  # DATETIME rounding
        # NOTE: the implementation concatenates the recovery marker without a separator.
        assert row.last_error.count("recovered from stale RUNNING") == 2
    assert _asset(app, aid)["backup_status"] == "FAILED"
    assert _claim(app) is None


# --- worker: reconciliation ----------------------------------------------


def test_reconcile_ok_status_repair_and_csv_output(app, login, activity, upload_asset, tmp_path):
    asset, job_id = _backed_up_asset(
        app, login, upload_asset, activity, PNG_BYTES, "reconcile-ok.png"
    )
    aid = asset["id"]

    with app.app_context():
        summary = worker.reconcile_backups(reports_dir=str(tmp_path))

    csv_path = tmp_path / "backup_reconciliation.csv"
    assert summary["checked"] == 1
    assert summary["requeued"] == 0
    assert summary["ok"] == 1
    assert summary["csv"] == str(csv_path)
    assert csv_path.is_file()

    with csv_path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == [
            "asset_id", "version_no", "primary", "backup", "action", "detail", "checked_at",
        ]
        rows = list(reader)
    assert len(rows) == 1
    row = rows[0]
    assert (row["asset_id"], row["version_no"]) == (str(aid), "1")
    assert row["primary"] == "ok" and row["backup"] == "ok" and row["action"] == "ok"
    assert row["detail"] == ""
    assert row["checked_at"].endswith("Z")

    # A stale asset.backup_status is repaired without creating another job.
    with app.app_context():
        asset_row = db.session.get(Asset, aid)
        asset_row.backup_status = "FAILED"
        db.session.commit()
    jobs_before = _job_ids(app, aid)

    with app.app_context():
        repaired = worker.reconcile_backups(write_csv=False)
    assert repaired == {"checked": 1, "requeued": 0, "ok": 0}  # action is "status-repaired"
    assert _asset(app, aid)["backup_status"] == "SUCCESS"
    assert _job_ids(app, aid) == jobs_before == [job_id]

    # write_csv=False must not touch the filesystem, even if reports_dir does not exist.
    missing_dir = tmp_path / "never-created"
    with app.app_context():
        # The repaired asset now reports ok; no directory is created when write_csv=False.
        assert worker.reconcile_backups(write_csv=False, reports_dir=str(missing_dir)) == {
            "checked": 1, "requeued": 0, "ok": 1,
        }
    assert not missing_dir.exists()


def test_reconcile_requeues_gaps_and_respects_active_jobs(app, login, activity, upload_asset):
    asset = _upload(app, login, upload_asset, activity, filename="reconcile-gap.png")
    aid = asset["id"]
    job_id = _job_ids(app, aid)[0]

    # PENDING job exists -> reconcile leaves it alone and reports active-job.
    with app.app_context():
        assert worker.reconcile_backups(write_csv=False) == {"checked": 1, "requeued": 0, "ok": 0}
    assert _job_ids(app, aid) == [job_id]
    assert _job(app, job_id)["status"] == "PENDING"
    assert _asset(app, aid)["backup_status"] == "PENDING"

    # No success and no active job -> a new PENDING job is created.
    with app.app_context():
        db.session.delete(db.session.get(BackupJob, job_id))
        db.session.commit()
    with app.app_context():
        summary = worker.reconcile_backups(write_csv=False)
    assert summary == {"checked": 1, "requeued": 1, "ok": 0}
    jobs = _job_ids(app, aid)
    assert len(jobs) == 1 and jobs[0] != job_id
    new_job = _job(app, jobs[0])
    assert new_job["status"] == "PENDING"
    assert new_job["attempts"] == 0
    assert new_job["max_attempts"] == app.config["BACKUP_MAX_ATTEMPTS"]
    assert new_job["target"] == "SECONDARY_MINIO"
    assert new_job["version_no"] == 1
    assert new_job["next_attempt_at"] <= utcnow() + timedelta(seconds=1)

    # Reconcile again while the new job is PENDING -> active-job, no duplicate.
    with app.app_context():
        assert worker.reconcile_backups(write_csv=False) == {"checked": 1, "requeued": 0, "ok": 0}
    assert _job_ids(app, aid) == jobs

    # An exhausted FAILED job is not "active": reconcile creates a fresh attempt row.
    with app.app_context():
        row = db.session.get(BackupJob, jobs[0])
        row.status = "FAILED"
        row.attempts = row.max_attempts
        row.last_error = "exhausted"
        db.session.commit()
    with app.app_context():
        assert worker.reconcile_backups(write_csv=False) == {"checked": 1, "requeued": 1, "ok": 0}
    jobs2 = _job_ids(app, aid)
    assert len(jobs2) == 2
    newest = _job(app, jobs2[-1])
    assert newest["status"] == "PENDING" and newest["attempts"] == 0
    assert _asset(app, aid)["backup_status"] == "PENDING"

    # Running the newest job closes the gap and the next reconcile reports ok.
    _make_due(app, jobs2[-1])
    with app.app_context():
        assert worker.claim_next_job() == jobs2[-1]
        assert worker.process_job(jobs2[-1]) is True
    with app.app_context():
        assert worker.reconcile_backups(write_csv=False) == {"checked": 1, "requeued": 0, "ok": 1}
    assert _asset(app, aid)["backup_status"] == "SUCCESS"


def test_reconcile_reports_missing_corrupt_backup_primary_and_version(
    app, login, activity, upload_asset, tmp_path, monkeypatch
):
    storage = app.extensions["storage"]

    ok_asset, _ = _backed_up_asset(app, login, upload_asset, activity, PNG_BYTES, "r-ok.png")
    missing_asset, missing_job = _backed_up_asset(
        app, login, upload_asset, activity, PNG_BYTES_2, "r-missing.png"
    )
    corrupt_asset, corrupt_job = _backed_up_asset(
        app, login, upload_asset, activity, PNG_BYTES + b"c", "r-corrupt.png"
    )
    no_primary_asset, no_primary_job = _backed_up_asset(
        app, login, upload_asset, activity, PNG_BYTES + b"p", "r-noprimary.png"
    )
    no_version_asset, no_version_job = _backed_up_asset(
        app, login, upload_asset, activity, PNG_BYTES + b"v", "r-noversion.png"
    )
    stat_asset, stat_job = _backed_up_asset(
        app, login, upload_asset, activity, PNG_BYTES + b"s", "r-staterr.png"
    )

    # 1) backup object missing
    storage.remove_object("backup", _job(app, missing_job)["remote_key"])
    # 2) backup object corrupt: same size, different content
    corrupt_key = _job(app, corrupt_job)["remote_key"]
    corrupt_payload = (PNG_BYTES + b"c")[:-1] + bytes([(PNG_BYTES + b"c")[-1] ^ 0xFF])
    assert len(corrupt_payload) == len(PNG_BYTES + b"c")
    storage.put_object(
        "backup", corrupt_key, io.BytesIO(corrupt_payload), len(corrupt_payload), "image/png"
    )
    # 3) primary object missing
    storage.remove_object("primary", _version(app, no_primary_asset["id"])["storage_key"])
    # 4) asset version row missing
    with app.app_context():
        version = db.session.execute(
            select(AssetVersion).where(AssetVersion.asset_id == no_version_asset["id"])
        ).scalar_one()
        db.session.delete(version)
        db.session.commit()
    # 5) storage stat raises while inspecting this backup object
    stat_key = _job(app, stat_job)["remote_key"]
    real_stat = storage.stat_object

    def sometimes_failing_stat(side, key):
        if side == "backup" and key == stat_key:
            raise StorageError("simulated stat failure")
        return real_stat(side, key)

    monkeypatch.setattr(storage, "stat_object", sometimes_failing_stat)

    with app.app_context():
        summary = worker.reconcile_backups(reports_dir=str(tmp_path))

    assert summary["checked"] == 6
    assert summary["requeued"] == 3  # missing backup, corrupt backup, stat error
    assert summary["ok"] == 1  # ok_asset only
    csv_path = tmp_path / "backup_reconciliation.csv"
    assert summary["csv"] == str(csv_path)

    with csv_path.open(newline="", encoding="utf-8") as fh:
        rows = {
            int(r["asset_id"]): r
            for r in csv.DictReader(fh)
        }
    assert set(rows) == {
        ok_asset["id"], missing_asset["id"], corrupt_asset["id"],
        no_primary_asset["id"], no_version_asset["id"], stat_asset["id"],
    }

    row = rows[ok_asset["id"]]
    assert (row["primary"], row["backup"], row["action"], row["detail"]) == ("ok", "ok", "ok", "")

    row = rows[missing_asset["id"]]
    assert row["primary"] == "ok"
    assert row["backup"] == "missing-or-bad"
    assert row["action"] == "requeued"
    assert row["detail"] == "backup object missing"

    row = rows[corrupt_asset["id"]]
    assert (row["primary"], row["backup"], row["action"]) == ("ok", "missing-or-bad", "requeued")
    assert row["detail"] == "backup sha256 mismatch"

    row = rows[no_primary_asset["id"]]
    assert row["primary"] == "missing"
    assert row["backup"] == "missing-or-bad"
    assert row["action"] == "primary_missing"
    assert "primary object missing; not requeued" in row["detail"]

    row = rows[no_version_asset["id"]]
    assert row["primary"] == "missing-version"
    assert row["backup"] == "missing"
    assert row["action"] == "none"
    assert row["detail"] == "no version row"

    row = rows[stat_asset["id"]]
    assert row["primary"] == "ok"
    assert row["action"] == "requeued"
    assert row["detail"] == "StorageError: simulated stat failure"

    # Only the three gaps without an active job get a new PENDING job.
    assert len(_job_ids(app, ok_asset["id"])) == 1
    assert len(_job_ids(app, no_primary_asset["id"])) == 1
    assert len(_job_ids(app, no_version_asset["id"])) == 1
    for asset, old_job in (
        (missing_asset, missing_job),
        (corrupt_asset, corrupt_job),
        (stat_asset, stat_job),
    ):
        jobs = _job_ids(app, asset["id"])
        assert len(jobs) == 2 and old_job in jobs
        newest = _job(app, jobs[-1])
        assert newest["status"] == "PENDING" and newest["attempts"] == 0
        assert newest["version_no"] == 1
        assert newest["max_attempts"] == app.config["BACKUP_MAX_ATTEMPTS"]

    assert _asset(app, missing_asset["id"])["backup_status"] == "PENDING"
    assert _asset(app, corrupt_asset["id"])["backup_status"] == "PENDING"
    assert _asset(app, stat_asset["id"])["backup_status"] == "PENDING"
    # a missing primary or version row must not leave a stale SUCCESS indicator
    assert _asset(app, no_primary_asset["id"])["backup_status"] == "FAILED"
    assert _asset(app, no_version_asset["id"])["backup_status"] == "FAILED"


# --- worker: loop + CLI ---------------------------------------------------


def test_run_loop_once_processes_due_job_with_injected_app_context(
    app, login, activity, upload_asset, monkeypatch, tmp_path
):
    asset = _upload(app, login, upload_asset, activity, filename="loop-once.png")
    aid = asset["id"]
    monkeypatch.setattr(worker, "app_context", app.app_context)
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path))  # keep any reconcile CSV out of the repo

    assert worker.run_loop(once=True) == 1
    assert _asset(app, aid)["backup_status"] == "SUCCESS"
    assert _job(app, _job_ids(app, aid)[0])["status"] == "SUCCESS"

    # No further due jobs -> once returns 0 and does not block.
    assert worker.run_loop(once=True) == 0


def test_run_loop_max_jobs_processes_at_most_limit(
    app, login, activity, upload_asset, monkeypatch, tmp_path
):
    assets = [
        _upload(app, login, upload_asset, activity, content=PNG_BYTES + b.encode(), filename=f"loop-{b}.png")
        for b in ("1", "2", "3")
    ]
    monkeypatch.setattr(worker, "app_context", app.app_context)
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path))

    processed = worker.run_loop(
        once=False, interval=0.01, reconcile_interval=3600, max_jobs=2
    )
    assert processed == 2
    statuses = sorted(_job(app, _job_ids(app, a["id"])[0])["status"] for a in assets)
    assert statuses == ["PENDING", "SUCCESS", "SUCCESS"]


def test_main_reconcile_only_and_normal_flag_dispatch(
    app, login, activity, upload_asset, monkeypatch, tmp_path, capsys
):
    asset, _job_id = _backed_up_asset(
        app, login, upload_asset, activity, PNG_BYTES, "main-reconcile.png"
    )
    monkeypatch.setattr(worker, "app_context", app.app_context)
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path))

    assert worker.main(["--reconcile-only"]) == 0
    out = capsys.readouterr().out
    assert "'checked': 1" in out
    assert "'ok': 1" in out
    assert (tmp_path / "backup_reconciliation.csv").is_file()

    calls = {}

    def fake_run_loop(**kwargs):
        calls.update(kwargs)
        return 1

    monkeypatch.setattr(worker, "run_loop", fake_run_loop)
    rc = worker.main(
        ["--once", "--interval", "0.25", "--max-jobs", "2", "--reconcile-interval", "60"]
    )
    assert rc == 0
    assert calls == {"once": True, "interval": 0.25, "reconcile_interval": 60.0, "max_jobs": 2}


# --- backup-job API -------------------------------------------------------


def test_backup_api_permission_matrix(app, login, activity, upload_asset, expect_error):
    asset = _upload(app, login, upload_asset, activity, filename="perm.png")
    job_id = _job_ids(app, asset["id"])[0]
    director = login("director")
    editor = login("editor")

    assert director.get("/api/backup-jobs").status_code == 200
    assert editor.get("/api/backup-jobs").status_code == 200
    assert director.get("/api/backup-jobs/summary").status_code == 200
    assert editor.get("/api/backup-jobs/summary").status_code == 200

    # Only a director may mutate; editors can read.
    expect_error(editor.post(f"/api/backup-jobs/{job_id}/retry"), 403, "FORBIDDEN")

    for role in ("photographer", "viewer", "contributor"):
        client = login(role)
        expect_error(client.get("/api/backup-jobs"), 403, "FORBIDDEN")
        expect_error(client.get("/api/backup-jobs/summary"), 403, "FORBIDDEN")
        expect_error(client.post(f"/api/backup-jobs/{job_id}/retry"), 403, "FORBIDDEN")

    anon = app.test_client()
    expect_error(anon.get("/api/backup-jobs"), 401, "UNAUTHENTICATED")
    expect_error(anon.get("/api/backup-jobs/summary"), 401, "UNAUTHENTICATED")
    expect_error(anon.post(f"/api/backup-jobs/{job_id}/retry"), 401, "UNAUTHENTICATED")

    # The forbidden calls must not have mutated the job.
    assert _job(app, job_id)["status"] == "PENDING"
    assert _audits(app, "backup_retry_requested") == []


def test_backup_jobs_list_filters_and_summary(
    app, login, activity, upload_asset, expect_error, monkeypatch
):
    monkeypatch.setenv("BACKUP_BACKOFF_BASE_SECONDS", "0")
    director = login("director")

    # Upload creates exactly one visible PENDING job.
    a1 = _upload(app, login, upload_asset, activity, content=PNG_BYTES, filename="pending.png", title="待备份")
    j1 = _job_ids(app, a1["id"])[0]
    listed = director.get(f"/api/backup-jobs?asset_id={a1['id']}").get_json()
    assert listed["total"] == 1
    item = listed["items"][0]
    assert item["id"] == j1 and item["asset_id"] == a1["id"] and item["asset_title"] == "待备份"
    assert item["version_no"] == 1 and item["target"] == "SECONDARY_MINIO"
    assert item["status"] == "PENDING" and item["attempts"] == 0
    assert item["max_attempts"] == app.config["BACKUP_MAX_ATTEMPTS"]
    assert item["remote_key"] is None and item["remote_sha256"] is None and item["last_error"] is None
    assert item["completed_at"] is None
    assert item["created_at"] and item["updated_at"] and item["next_attempt_at"]
    assert listed["summary"] == {
        "PENDING": 1, "RUNNING": 0, "SUCCESS": 0, "FAILED": 0, "total": 1,
    }

    # Park j1 so j2 is the job that gets claimed.
    _set_job(app, j1, next_attempt_at=utcnow() + timedelta(hours=1))

    a2 = _upload(app, login, upload_asset, activity, content=PNG_BYTES_2, filename="success.png", title="已备份")
    j2 = _job_ids(app, a2["id"])[0]
    assert _claim(app) == j2
    assert _process(app, j2) is True
    processed = _job(app, j2)
    assert processed["status"] == "SUCCESS"
    assert processed["remote_sha256"] == _sha(PNG_BYTES_2)

    # Third job fails by missing version, leaving a FAILED job with attempts left.
    a3 = _upload(app, login, upload_asset, activity, content=PNG_BYTES + b"3", filename="failed.png", title="失败备份")
    j3 = _job_ids(app, a3["id"])[0]
    with app.app_context():
        version = db.session.execute(
            select(AssetVersion).where(AssetVersion.asset_id == a3["id"])
        ).scalar_one()
        db.session.delete(version)
        db.session.commit()
    assert _claim(app) == j3
    assert _process(app, j3) is True
    assert _job(app, j3)["status"] == "FAILED"

    expected_summary = {"PENDING": 1, "RUNNING": 0, "SUCCESS": 1, "FAILED": 1, "total": 3}
    assert director.get("/api/backup-jobs/summary").get_json() == expected_summary

    listing = director.get("/api/backup-jobs").get_json()
    assert listing["total"] == 3
    assert [it["id"] for it in listing["items"]] == [j3, j2, j1]  # newest first
    assert listing["summary"] == expected_summary

    by_status = director.get("/api/backup-jobs?status=SUCCESS").get_json()
    assert by_status["total"] == 1
    success = by_status["items"][0]
    assert success["id"] == j2 and success["asset_id"] == a2["id"]
    assert success["asset_title"] == "已备份"
    assert success["remote_key"] == processed["remote_key"]
    assert success["remote_sha256"] == processed["remote_sha256"]
    assert success["attempts"] == 1 and success["max_attempts"] == app.config["BACKUP_MAX_ATTEMPTS"]
    assert success["completed_at"] and success["last_error"] is None

    failed = director.get("/api/backup-jobs?status=FAILED").get_json()
    assert failed["total"] == 1
    assert failed["items"][0]["id"] == j3
    assert failed["items"][0]["last_error"] == "RuntimeError: asset version does not exist"
    assert failed["items"][0]["completed_at"] is None

    by_asset = director.get(f"/api/backup-jobs?asset_id={a3['id']}").get_json()
    assert by_asset["total"] == 1 and by_asset["items"][0]["id"] == j3

    # Combined filters AND together.
    combined = director.get("/api/backup-jobs?status=SUCCESS&asset_id=" + str(a2["id"])).get_json()
    assert combined["total"] == 1 and combined["items"][0]["id"] == j2

    expect_error(director.get("/api/backup-jobs?status=NOPE"), 422, "VALIDATION_ERROR")
    expect_error(director.get("/api/backup-jobs?asset_id=abc"), 422, "VALIDATION_ERROR")

    page = director.get("/api/backup-jobs?per_page=2&page=2").get_json()
    assert page["total"] == 3 and page["page"] == 2 and page["pages"] == 2
    assert len(page["items"]) == 1 and page["items"][0]["id"] == j1
    assert page["summary"] == expected_summary


def test_backup_retry_api_state_rules_and_audit(
    app, login, activity, upload_asset, expect_error, monkeypatch
):
    monkeypatch.setenv("BACKUP_BACKOFF_BASE_SECONDS", "0")
    director = login("director")
    asset = _upload(app, login, upload_asset, activity, filename="retry.png")
    aid = asset["id"]
    job_id = _job_ids(app, aid)[0]
    max_attempts = app.config["BACKUP_MAX_ATTEMPTS"]

    # PENDING is queued, not failed: manual retry must not reset a live job.
    expect_error(director.post(f"/api/backup-jobs/{job_id}/retry"), 409, "INVALID_STATE")
    assert _job(app, job_id)["status"] == "PENDING"

    # FAILED with attempts left can be retried and is reset to attempt 0.
    _set_job(app, job_id, status="FAILED", attempts=1, last_error="stale", completed_at=utcnow())
    resp = director.post(f"/api/backup-jobs/{job_id}/retry")
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()["job"]
    assert body["status"] == "PENDING" and body["attempts"] == 0
    assert body["last_error"] is None and body["completed_at"] is None
    row = _job(app, job_id)
    assert row["status"] == "PENDING" and row["attempts"] == 0
    assert row["next_attempt_at"] <= utcnow() + timedelta(seconds=1)  # DATETIME rounding
    assert _asset(app, aid)["backup_status"] == "PENDING"

    audits = _audits(app, "backup_retry_requested")
    assert len(audits) == 1
    assert (audits[0]["entity_type"], audits[0]["entity_id"], audits[0]["actor_id"]) == (
        "backup_job", job_id, director.user_id,
    )
    assert audits[0]["detail"] == {"asset_id": aid, "version_no": 1}

    # RUNNING cannot be retried.
    _make_due(app, job_id)
    assert _claim(app) == job_id
    expect_error(director.post(f"/api/backup-jobs/{job_id}/retry"), 409, "INVALID_STATE")
    row = _job(app, job_id)
    assert row["status"] == "RUNNING" and row["attempts"] == 1

    # FAILED with attempts left can be retried and is reset to attempt 0.
    _set_job(app, job_id, status="FAILED", attempts=1, last_error="boom")
    resp = director.post(f"/api/backup-jobs/{job_id}/retry")
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["job"]["status"] == "PENDING"
    assert resp.get_json()["job"]["attempts"] == 0
    assert _job(app, job_id)["last_error"] is None
    assert len(_audits(app, "backup_retry_requested")) == 2

    # Exhausted FAILED is manually retryable (attempts reset to 0; the worker's
    # automatic claim still refuses it at max).
    _set_job(app, job_id, status="FAILED", attempts=max_attempts, last_error="exhausted")
    assert _claim(app) is None  # automatic worker refuses an exhausted job...
    resp = director.post(f"/api/backup-jobs/{job_id}/retry")
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["job"]["status"] == "PENDING"
    assert resp.get_json()["job"]["attempts"] == 0
    assert _job(app, job_id)["status"] == "PENDING"
    _make_due(app, job_id)
    assert _claim(app) == job_id  # ...but the manual reset makes it claimable again
    assert _job(app, job_id)["attempts"] == 1

    # SUCCESS is terminal for retry.
    _set_job(
        app, job_id, status="SUCCESS", attempts=1, completed_at=utcnow(),
        remote_key="backup/assets/x.png", remote_sha256="abc",
    )
    expect_error(director.post(f"/api/backup-jobs/{job_id}/retry"), 409, "INVALID_STATE")
    assert _job(app, job_id)["status"] == "SUCCESS"

    expect_error(director.post("/api/backup-jobs/999999/retry"), 404, "NOT_FOUND")


# --- audit-log API --------------------------------------------------------


def test_audit_logs_api_permissions_filters_and_backup_audits(
    app, login, activity, upload_asset, expect_error, monkeypatch, seeded
):
    monkeypatch.setenv("BACKUP_BACKOFF_BASE_SECONDS", "0")
    photo = login("photographer")
    director = login("director")
    asset = upload_asset(
        photo, activity_id=activity["id"], content=PNG_BYTES, filename="audit.png", title="审计素材"
    )
    aid = asset["id"]
    job_id = _job_ids(app, aid)[0]
    _make_due(app, job_id)  # direct upload_asset() call; see _make_due docstring

    # Worker success writes an actor-less audit row...
    assert _claim(app) == job_id
    assert _process(app, job_id) is True
    # ...then force a failed job + manual retry to get a director-attributed row.
    _set_job(app, job_id, status="FAILED", attempts=1, last_error="boom")
    resp = director.post(f"/api/backup-jobs/{job_id}/retry")
    assert resp.status_code == 200, resp.get_json()

    success = director.get("/api/audit-logs?action=asset_backup_succeeded").get_json()
    assert success["total"] == 1
    entry = success["items"][0]
    job = _job(app, job_id)
    assert entry["action"] == "asset_backup_succeeded"
    assert entry["entity_type"] == "asset" and entry["entity_id"] == aid
    assert entry["actor_id"] is None and entry["actor_name"] is None
    assert entry["request_id"] is None
    assert entry["created_at"]
    assert entry["detail"] == {
        "version_no": 1,
        "job_id": job_id,
        "remote_key": job["remote_key"],
        "sha256": _sha(PNG_BYTES),
        "attempt": 1,
    }

    retry = director.get("/api/audit-logs?action=backup_retry_requested").get_json()
    assert retry["total"] == 1
    entry = retry["items"][0]
    assert entry["entity_type"] == "backup_job" and entry["entity_id"] == job_id
    assert entry["actor_id"] == director.user_id
    assert entry["actor_name"] == seeded["director"]["name"]
    assert entry["actor_id"] == director.user_id and entry["actor_name"] == "测试主任"
    assert entry["detail"] == {"asset_id": aid, "version_no": 1}

    created = director.get(
        f"/api/audit-logs?action=asset_created&entity_id={aid}&actor_id={photo.user_id}"
    ).get_json()
    assert created["total"] == 1
    entry = created["items"][0]
    assert entry["actor_name"] == seeded["photographer"]["name"]
    assert entry["entity_type"] == "asset" and entry["entity_id"] == aid
    assert entry["detail"]["filename"] == "audit.png"
    assert entry["detail"]["version_no"] == 1
    assert entry["request_id"]  # written inside the upload HTTP request

    # entity_type exact filter, q across action/entity_type, and combined filters.
    by_type = director.get("/api/audit-logs?entity_type=backup_job").get_json()
    assert by_type["total"] == 1 and by_type["items"][0]["id"] == retry["items"][0]["id"]
    q = director.get("/api/audit-logs?q=backup").get_json()
    assert q["total"] == 2
    assert {it["action"] for it in q["items"]} == {
        "asset_backup_succeeded", "backup_retry_requested",
    }
    combined = director.get(
        "/api/audit-logs?entity_type=asset&entity_id=" + str(aid) + "&action=asset_created"
    ).get_json()
    assert combined["total"] == 1
    assert combined["items"][0]["id"] == created["items"][0]["id"]

    expect_error(director.get("/api/audit-logs?entity_id=abc"), 422, "VALIDATION_ERROR")
    expect_error(director.get("/api/audit-logs?actor_id=abc"), 422, "VALIDATION_ERROR")

    # Newest first + pagination envelope.
    all_logs = director.get("/api/audit-logs?per_page=1&page=1").get_json()
    assert all_logs["page"] == 1 and all_logs["per_page"] == 1
    assert len(all_logs["items"]) == 1
    assert all_logs["total"] >= 4  # login rows + asset_created + backup_succeeded + retry
    assert all_logs["pages"] == all_logs["total"]
    second_page = director.get("/api/audit-logs?per_page=1&page=2").get_json()
    assert second_page["items"][0]["id"] < all_logs["items"][0]["id"]

    # Director only.
    for role in ("editor", "photographer", "viewer", "contributor"):
        expect_error(login(role).get("/api/audit-logs"), 403, "FORBIDDEN")
    expect_error(app.test_client().get("/api/audit-logs"), 401, "UNAUTHENTICATED")
