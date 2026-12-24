"""Gunicorn config: multi-worker to exercise cross-process Redis Pub/Sub SSE."""
import os

bind = os.getenv("GUNICORN_BIND", "0.0.0.0:8000")
workers = int(os.getenv("GUNICORN_WORKERS", "2"))
threads = int(os.getenv("GUNICORN_THREADS", "4"))
timeout = int(os.getenv("GUNICORN_TIMEOUT", "120"))
graceful_timeout = 30
keepalive = 5
accesslog = None  # structured access logs are emitted by the Flask app
errorlog = "-"
loglevel = os.getenv("GUNICORN_LOG_LEVEL", "info")
