"""Idempotency-Key support for state-changing endpoints.

The first request reserves a row (status_code NULL), performs the business
write and then stores the JSON response.  A sequential replay with the same
(user, endpoint, key) returns the stored response without re-running the view.
"""
import functools
import hashlib
import json
from datetime import timedelta

from flask import g, jsonify, request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.errors import ApiError
from app.extensions import db
from app.models import IdempotencyKey, utcnow

IDEMPOTENCY_TTL_SECONDS = 24 * 3600


def _request_hash() -> str | None:
    if request.is_json:
        payload = request.get_json(silent=True)
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        ).hexdigest()
    return None


def _load(user_id: int, key: str, endpoint: str):
    return db.session.execute(
        select(IdempotencyKey).where(
            IdempotencyKey.user_id == user_id,
            IdempotencyKey.key == key,
            IdempotencyKey.endpoint == endpoint,
        )
    ).scalar_one_or_none()


def _expired(rec) -> bool:
    return rec.expires_at is not None and rec.expires_at < utcnow()


def _replay(rec, request_hash: str | None = None):
    if rec.status_code is not None:
        if (request_hash is not None and rec.request_hash is not None
                and request_hash != rec.request_hash):
            raise ApiError(409, "IDEMPOTENCY_CONFLICT",
                           "同一 Idempotency-Key 不能用于不同的请求内容")
        return jsonify(rec.response_json), rec.status_code
    raise ApiError(409, "IDEMPOTENCY_IN_PROGRESS", "相同 Idempotency-Key 的请求正在处理中，请稍后重试")


def idempotent(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        key = (request.headers.get("Idempotency-Key") or "").strip()
        if not key:
            return func(*args, **kwargs)
        if len(key) > 200:
            raise ApiError(422, "INVALID_IDEMPOTENCY_KEY", "Idempotency-Key 长度不能超过 200")
        user_id = g.user.id
        endpoint = request.path
        request_hash = _request_hash()
        record = _load(user_id, key, endpoint)
        if record is not None and _expired(record):
            db.session.delete(record)
            db.session.commit()
            record = None
        if record is not None:
            return _replay(record, request_hash)

        rec = IdempotencyKey(
            user_id=user_id,
            key=key,
            endpoint=endpoint,
            request_hash=request_hash,
            expires_at=utcnow() + timedelta(seconds=IDEMPOTENCY_TTL_SECONDS),
        )
        db.session.add(rec)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            record = _load(user_id, key, endpoint)
            if record is not None:
                return _replay(record, request_hash)
            raise ApiError(409, "IDEMPOTENCY_IN_PROGRESS", "相同 Idempotency-Key 的请求正在处理中")  from None

        try:
            result = func(*args, **kwargs)
        except Exception:
            # Do not poison the key: release the reservation so the client can retry.
            db.session.rollback()
            try:
                record = _load(user_id, key, endpoint)
                if record is not None and record.status_code is None:
                    db.session.delete(record)
                    db.session.commit()
            except Exception:
                db.session.rollback()
            raise

        if isinstance(result, tuple) and len(result) == 2:
            body, status = result
        else:
            body, status = result, 200
        record = _load(user_id, key, endpoint)
        if record is not None:
            record.status_code = status
            record.response_json = body
            record.completed_at = utcnow()
            db.session.commit()
        if isinstance(body, (dict, list)):
            return jsonify(body), status
        return body, status

    return wrapper
