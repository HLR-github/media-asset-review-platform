"""Shared helpers for JSON API blueprints."""
from datetime import datetime, timezone

from flask import request

from app.errors import ApiError


def json_body() -> dict:
    if not request.data:
        return {}
    data = request.get_json(silent=True)
    if data is None:
        raise ApiError(400, "INVALID_JSON", "请求体不是合法的 JSON")
    if not isinstance(data, dict):
        raise ApiError(400, "INVALID_JSON", "请求体必须是 JSON 对象")
    return data


def parse_datetime(value, field: str = "datetime") -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            raise ApiError(422, "VALIDATION_ERROR", f"{field} 不是合法的 ISO 时间", {"fields": [field]})  from None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def page_args(default_per_page: int = 20, max_per_page: int = 100) -> tuple[int, int]:
    try:
        page = int(request.args.get("page", 1))
        per_page = int(request.args.get("per_page", default_per_page))
    except (TypeError, ValueError):
        raise ApiError(422, "VALIDATION_ERROR", "page / per_page 必须是整数")  from None
    page = max(1, page)
    per_page = min(max(1, per_page), max_per_page)
    return page, per_page


def paginated(items: list, total: int, page: int, per_page: int) -> dict:
    return {
        "items": items,
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": max(1, (total + per_page - 1) // per_page),
    }


def text_field(data: dict, name: str, max_len: int, required: bool = False, default: str = "") -> str:
    value = data.get(name, default)
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ApiError(422, "VALIDATION_ERROR", f"{name} 必须是字符串", {"fields": [name]})
    value = value.strip()
    if required and not value:
        raise ApiError(422, "VALIDATION_ERROR", f"{name} 不能为空", {"fields": [name]})
    if len(value) > max_len:
        raise ApiError(422, "VALIDATION_ERROR", f"{name} 超过最大长度 {max_len}", {"fields": [name]})
    return value


def bool_field(value, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return default
