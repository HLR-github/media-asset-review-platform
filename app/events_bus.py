"""Redis Pub/Sub event bus + SSE streaming helpers.

Events are published ONLY after the business transaction commits.  Publishing
failure is logged and counted, but never rolls back the already-committed write.
"""
import json
import logging
import time

from flask import Response, current_app, stream_with_context

from app.metrics import EVENT_PUBLISH_FAILURES, SSE_CONNECTIONS
from app.models import iso, utcnow

logger = logging.getLogger("app.events")


def get_redis():
    return current_app.extensions["redis"]


def publish_event(event_type: str, entity_id: int, recipient_ids, data: dict | None = None) -> dict | None:
    recipient_ids = sorted({int(uid) for uid in recipient_ids if uid})
    if not recipient_ids:
        return None
    r = get_redis()
    history_size = int(current_app.config["EVENTS_HISTORY_SIZE"])
    try:
        event_id = r.incr("events:seq")
        payload = {
            "event_id": str(event_id),
            "type": event_type,
            "entity_id": entity_id,
            "occurred_at": iso(utcnow()),
            "data": data or {},
        }
        text = json.dumps(payload, ensure_ascii=False, default=str)
        pipe = r.pipeline()
        for uid in recipient_ids:
            key = f"sse:recent:{uid}"
            pipe.lpush(key, text)
            pipe.ltrim(key, 0, history_size - 1)
            pipe.expire(key, 7 * 24 * 3600)
            pipe.publish(f"sse:user:{uid}", text)
        pipe.execute()
        return payload
    except Exception:
        EVENT_PUBLISH_FAILURES.inc()
        logger.exception("failed to publish event %s (business transaction already committed)", event_type)
        return None


def sse_response(user_id: int, last_event_id: str | None):
    app = current_app._get_current_object()
    redis_url = app.config["REDIS_URL"]
    heartbeat = float(app.config["SSE_HEARTBEAT_SECONDS"])
    poll_timeout = float(app.config.get("SSE_POLL_TIMEOUT", 1.0))
    last_event_id = (last_event_id or "").strip()

    def generate():
        import redis as redis_lib

        r = redis_lib.Redis.from_url(redis_url, decode_responses=True, socket_keepalive=True)
        pubsub = r.pubsub(ignore_subscribe_messages=True)
        SSE_CONNECTIONS.inc()
        try:
            pubsub.subscribe(f"sse:user:{user_id}")
            yield "retry: 2000\n: connected\n\n"
            last_seen = int(last_event_id) if last_event_id.isdigit() else None
            recent = list(reversed(r.lrange(f"sse:recent:{user_id}", 0, -1)))
            for text in recent:
                try:
                    payload = json.loads(text)
                    eid = int(payload.get("event_id", 0))
                except (ValueError, TypeError, json.JSONDecodeError):
                    continue
                if last_seen is not None and eid <= last_seen:
                    continue
                if last_seen is None or eid > last_seen:
                    last_seen = max(last_seen or 0, eid)
                yield f"id: {payload.get('event_id')}\ndata: {text}\n\n"

            next_heartbeat = time.monotonic() + heartbeat
            while True:
                message = pubsub.get_message(timeout=min(poll_timeout, max(0.05, heartbeat)))
                if message and message.get("type") == "message":
                    text = message["data"]
                    try:
                        payload = json.loads(text)
                        event_id = int(payload.get("event_id", 0))
                    except (ValueError, TypeError, json.JSONDecodeError):
                        payload = None
                        event_id = 0
                    # An event published between SUBSCRIBE and the history replay
                    # appears in both; ignore it if its id was already sent.
                    if payload is not None and event_id and (
                            last_seen is None or event_id > last_seen):
                        last_seen = max(last_seen or 0, event_id)
                        yield f"id: {payload['event_id']}\ndata: {text}\n\n"
                        next_heartbeat = time.monotonic() + heartbeat
                    continue
                now = time.monotonic()
                if now >= next_heartbeat:
                    yield ": heartbeat\n\n"
                    next_heartbeat = now + heartbeat
        except GeneratorExit:  # client disconnected
            raise
        except Exception:  # pragma: no cover - network failure during stream
            logger.exception("SSE stream error for user %s", user_id)
        finally:
            SSE_CONNECTIONS.dec()
            try:
                pubsub.close()
            except Exception:
                pass
            try:
                r.close()
            except Exception:
                pass

    response = Response(stream_with_context(generate()), mimetype="text/event-stream")
    response.headers["Cache-Control"] = "no-cache, no-transform"
    response.headers["X-Accel-Buffering"] = "no"
    response.headers["Connection"] = "keep-alive"
    return response
