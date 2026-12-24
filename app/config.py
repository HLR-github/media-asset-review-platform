"""Application configuration.

All values are environment driven.  No production credential has a default.
The defaults in this file are for local development only and are clearly marked.
"""
import os
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Load .env before the Config class body is evaluated (gunicorn imports app.config
# directly, so relying on create_app() to load dotenv would be too late).
try:
    from dotenv import load_dotenv

    load_dotenv(BASE_DIR / ".env")
except Exception:  # pragma: no cover - dotenv is optional for already-exported envs
    pass


def _bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


class Config:
    APP_ENV = os.getenv("APP_ENV", "development")
    # Dev-only fallback; production deployment refuses the placeholder below.
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-insecure-secret-change-me")
    PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://localhost:8080")
    TRUSTED_PROXY_COUNT = int(os.getenv("TRUSTED_PROXY_COUNT", "0"))

    # --- MySQL 8 -----------------------------------------------------------
    SQLALCHEMY_DATABASE_URI = os.getenv(
        "DATABASE_URL",
        "mysql+pymysql://media:media_pass@127.0.0.1:3306/media_review?charset=utf8mb4",
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        # The draft save/review paths take SELECT ... FOR UPDATE and then load
        # related rows.  Under MySQL's default REPEATABLE READ those following
        # consistent reads keep the pre-lock snapshot (the losing concurrent
        # writer could not even see the winner's new version).  READ COMMITTED
        # ensures every statement sees the latest committed state after a lock.
        "isolation_level": "READ COMMITTED",
        "pool_pre_ping": True,
        "pool_recycle": 1800,
        "pool_size": 5,
        "max_overflow": 10,
    }

    # --- Redis 7 -----------------------------------------------------------
    REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")

    # --- Object storage (physical settings; see deploy/) -------------------
    PRIMARY_ENDPOINT = os.getenv("MINIO_ENDPOINT") or os.getenv("MINIO_PRIMARY_ENDPOINT", "127.0.0.1:9000")
    PRIMARY_ACCESS_KEY = os.getenv("MINIO_ACCESS_KEY") or os.getenv("MINIO_PRIMARY_ACCESS_KEY", "mediaadmin")
    PRIMARY_SECRET_KEY = os.getenv("MINIO_SECRET_KEY") or os.getenv("MINIO_PRIMARY_SECRET_KEY", "mediaadmin-secret")
    PRIMARY_BUCKET = os.getenv("MINIO_BUCKET_PRIMARY") or os.getenv("MINIO_PRIMARY_BUCKET", "media-primary")
    PRIMARY_SECURE = _bool("MINIO_SECURE", _bool("MINIO_PRIMARY_SECURE", False))

    # When a dedicated backup endpoint/credentials are not set, the second
    # bucket lives on the primary endpoint.  This matters in containers where
    # MINIO_ENDPOINT is ``minio:9000`` (localhost is the API container itself).
    BACKUP_ENDPOINT = os.getenv("MINIO_BACKUP_ENDPOINT") or PRIMARY_ENDPOINT
    BACKUP_ACCESS_KEY = os.getenv("MINIO_BACKUP_ACCESS_KEY") or PRIMARY_ACCESS_KEY
    BACKUP_SECRET_KEY = os.getenv("MINIO_BACKUP_SECRET_KEY") or PRIMARY_SECRET_KEY
    BACKUP_BUCKET = os.getenv("MINIO_BUCKET_BACKUP") or os.getenv("MINIO_BACKUP_BUCKET") or "media-backup"
    BACKUP_SECURE = _bool("MINIO_BACKUP_SECURE", PRIMARY_SECURE)
    BACKUP_TARGET_CONFIGURED = _bool("BACKUP_TARGET_CONFIGURED", True)

    # --- Uploads / content -------------------------------------------------
    MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "100"))
    MAX_DOCUMENT_CHARS = int(os.getenv("MAX_DOCUMENT_CHARS", "200000"))
    DATA_DIR = os.getenv("DATA_DIR", str(BASE_DIR / "var" / "app"))

    # --- Sessions / CSRF ---------------------------------------------------
    SESSION_COOKIE_NAME = "mar_session"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _bool("SESSION_COOKIE_SECURE", False)
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)

    # --- Login rate limiting ----------------------------------------------
    LOGIN_MAX_ATTEMPTS = int(os.getenv("LOGIN_MAX_ATTEMPTS", "5"))
    LOGIN_WINDOW_SECONDS = int(os.getenv("LOGIN_WINDOW_SECONDS", "60"))

    # --- Cache / SSE -------------------------------------------------------
    CACHE_TTL_SECONDS = int(os.getenv("CACHE_TTL_SECONDS", "60"))
    SSE_HEARTBEAT_SECONDS = float(os.getenv("SSE_HEARTBEAT_SECONDS", "15"))
    SSE_POLL_TIMEOUT = 1.0
    EVENTS_HISTORY_SIZE = int(os.getenv("EVENTS_HISTORY_SIZE", "200"))

    # --- Backup worker -----------------------------------------------------
    BACKUP_MAX_ATTEMPTS = int(os.getenv("BACKUP_MAX_ATTEMPTS", "4"))  # first try + 3 retries
    BACKUP_BACKOFF_BASE_SECONDS = float(os.getenv("BACKUP_BACKOFF_BASE_SECONDS", "2"))
    BACKUP_POLL_INTERVAL_SECONDS = float(os.getenv("BACKUP_POLL_INTERVAL_SECONDS", "1"))
    BACKUP_RECONCILE_INTERVAL_SECONDS = float(
        os.getenv("BACKUP_RECONCILE_INTERVAL_SECONDS", "86400")
    )
    BACKUP_TMP_PREFIX = os.getenv("BACKUP_TMP_PREFIX", "tmp/")

    # --- Observability / fault injection ----------------------------------
    METRICS_TOKEN = os.getenv("METRICS_TOKEN", "")
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
    FAULT_INJECTION_MODE = os.getenv("FAULT_INJECTION_MODE", "").strip()

    # --- Deployment paths (startup checks use these) ----------------------
    MYSQL_DATA_PATH = os.getenv("MYSQL_DATA_PATH", "")
    REDIS_DATA_PATH = os.getenv("REDIS_DATA_PATH", "")
    MINIO_PRIMARY_DATA_PATH = os.getenv("MINIO_PRIMARY_DATA_PATH", "")
    MINIO_BACKUP_DATA_PATH = os.getenv("MINIO_BACKUP_DATA_PATH", "")
    MYSQL_BACKUP_PATH = os.getenv("MYSQL_BACKUP_PATH", "")
