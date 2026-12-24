"""Redis read-through cache for asset detail (60s TTL by default), invalidated on writes."""
import json
import logging

from flask import current_app

from app.faults import has_fault

logger = logging.getLogger("app.cache")


def asset_cache_key(asset_id: int) -> str:
    return f"asset:detail:{asset_id}"


def get_cached_asset_detail(asset_id: int) -> dict | None:
    try:
        raw = current_app.extensions["redis"].get(asset_cache_key(asset_id))
        if raw is None:
            return None
        return json.loads(raw)
    except Exception:
        logger.warning("asset cache read failed; falling back to MySQL", exc_info=True)
        return None


def set_cached_asset_detail(asset_id: int, data: dict) -> None:
    try:
        ttl = int(current_app.config["CACHE_TTL_SECONDS"])
        current_app.extensions["redis"].setex(
            asset_cache_key(asset_id), ttl, json.dumps(data, ensure_ascii=False, default=str)
        )
    except Exception:
        logger.warning("asset cache write failed", exc_info=True)


def invalidate_asset_cache(asset_id: int) -> None:
    if has_fault("cache_stale"):
        logger.warning("fault injection cache_stale: skipping cache invalidation for asset %s", asset_id)
        return
    try:
        current_app.extensions["redis"].delete(asset_cache_key(asset_id))
    except Exception:
        logger.warning("asset cache invalidation failed", exc_info=True)
