"""JSON structured logging used by API and worker processes."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone


class JsonFormatter(logging.Formatter):
    """Emit one JSON object per line with the fields required by the spec."""

    EXTRA_FIELDS = (
        "request_id", "user_id", "method", "path", "status", "latency_ms", "exception",
    )

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for field in self.EXTRA_FIELDS:
            if field == "exception":
                continue
            if hasattr(record, field):
                payload[field] = getattr(record, field)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        elif hasattr(record, "exception"):
            payload["exception"] = record.exception
        return json.dumps(payload, ensure_ascii=False, default=str)
