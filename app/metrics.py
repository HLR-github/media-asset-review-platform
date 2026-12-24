"""Prometheus metrics.  Metric objects are created once at import time."""
from prometheus_client import Counter, Gauge, Histogram

HTTP_REQUESTS = Counter(
    "http_requests_total",
    "Total HTTP requests",
    ["method", "path", "status"],
)
HTTP_DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency",
    ["method", "path"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
UPLOAD_FAILURES = Counter(
    "upload_failures_total",
    "Upload requests (new asset or new version) that ended with an error status",
)
REVIEW_ACTIONS = Counter(
    "review_actions_total",
    "Review decisions",
    ["decision"],
)
AGENT_ANALYSES = Counter(
    "agent_analysis_total",
    "Quality-agent analyses (P2; reserved, unused by P0/P1)",
    ["outcome"],
)
BACKUP_FAILURES = Counter(
    "backup_failures_total",
    "Backup job failures",
    ["reason"],
)
BACKUP_QUEUE = Gauge(
    "backup_queue_length",
    "Backup jobs by status",
    ["status"],
)
SSE_CONNECTIONS = Gauge(
    "sse_connections",
    "Currently open SSE connections served by this process",
)
EVENT_PUBLISH_FAILURES = Counter(
    "event_publish_failures_total",
    "SSE event publish failures (main business transaction already committed)",
)
BACKUP_JOBS_TOTAL = Counter(
    "backup_jobs_total",
    "Backup job terminal outcomes",
    ["outcome"],
)

# Pre-create label combinations so /metrics shows zeros after a fresh start.
for _s in ("PENDING", "RUNNING", "SUCCESS", "FAILED"):
    BACKUP_QUEUE.labels(status=_s).set(0)


def refresh_backup_queue_metrics():
    """Best-effort gauge refresh; never raises to callers."""
    try:
        from sqlalchemy import func, select

        from app.extensions import db
        from app.models import BackupJob

        rows = dict(db.session.execute(
            select(BackupJob.status, func.count()).group_by(BackupJob.status)
        ).all())
        for status in ("PENDING", "RUNNING", "SUCCESS", "FAILED"):
            BACKUP_QUEUE.labels(status=status).set(int(rows.get(status, 0)))
    except Exception:  # pragma: no cover - metrics must never break a request
        pass


def reset_metrics_for_tests():
    """Reset in-process Prometheus counters/gauges (test isolation only)."""
    for metric in (
        HTTP_REQUESTS, HTTP_DURATION, UPLOAD_FAILURES, REVIEW_ACTIONS,
        BACKUP_FAILURES, BACKUP_JOBS_TOTAL, EVENT_PUBLISH_FAILURES, SSE_CONNECTIONS,
    ):
        try:
            metric.clear()
        except Exception:
            pass
    for status in ("PENDING", "RUNNING", "SUCCESS", "FAILED"):
        BACKUP_QUEUE.labels(status=status).set(0)
