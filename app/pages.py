"""Server-rendered page routes.

The pages are genuine Jinja shells.  All data is fetched from the JSON API by
``static/app.js`` so permissions and business rules stay in one place.
"""
from __future__ import annotations

from datetime import timezone
from functools import wraps
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from flask import Blueprint, g, jsonify, redirect, render_template, request, url_for
from sqlalchemy import select

from app.extensions import db
from app.models import Activity, Asset, Document, DocumentCollaborator, Task, User
from app.permissions import can_access_activity, can_view_asset, can_view_document

pages_bp = Blueprint("pages", __name__)

ROLE_LABELS = {
    "director": "总导演", "editor": "编辑", "photographer": "摄影/摄像",
    "viewer": "审阅", "contributor": "记者/通讯员",
}
STATUS_LABELS = {
    "DRAFT": "草稿", "SUBMITTED": "待审核", "APPROVED": "已通过", "REJECTED": "已退回",
    "RETURNED": "已退回", "PUBLISHED": "已发布", "ARCHIVED": "已归档", "OPEN": "进行中",
    "CLOSED": "已关闭", "TODO": "待办", "DOING": "进行中", "DONE": "已完成",
    "PENDING": "待处理", "RUNNING": "进行中", "SUCCESS": "已成功", "FAILED": "失败",
    "ACCEPTED": "已采纳", "WITHDRAWN": "已撤回", "NEWS": "新闻稿", "PUSH": "推送稿",
}


def _label(value) -> str:
    return STATUS_LABELS.get(str(value or ""), "") or str(value or "")


def _local_dt(value, fmt: str = "%Y-%m-%d %H:%M") -> str:
    if not value:
        return "—"
    try:
        return value.replace(tzinfo=timezone.utc).astimezone(ZoneInfo("Asia/Shanghai")).strftime(fmt)
    except Exception:
        return str(value)


@pages_bp.app_context_processor
def _page_helpers():
    return {
        "role_label": lambda r: ROLE_LABELS.get(r, r or ""),
        "status_label": _label,
        "local_dt": _local_dt,
    }


def _safe_next(value: str | None) -> str:
    """Only permit same-site absolute-path redirects."""
    if not value:
        return url_for("pages.dashboard")
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or not parts.path.startswith("/") or parts.path.startswith("//"):
        return url_for("pages.dashboard")
    return value


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if g.get("user") is None:
            next_url = request.full_path if request.query_string else request.path
            return redirect(url_for("pages.login", next=next_url))
        return view(*args, **kwargs)

    return wrapper


def roles_required(*roles: str):
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            if g.get("user") is None:
                next_url = request.full_path if request.query_string else request.path
                return redirect(url_for("pages.login", next=next_url))
            if g.user.role not in roles:
                return (
                    render_template(
                        "error.html",
                        code=403,
                        title="没有访问权限",
                        message="当前账号无权访问这个页面，请返回工作台或联系导演。",
                        page="error",
                    ),
                    403,
                )
            return view(*args, **kwargs)

        return wrapper

    return decorator


def _forbidden_page():
    return (
        render_template(
            "error.html", code=403, title="没有访问权限",
            message="当前账号无权查看这个条目，请联系导演。", page="error",
        ),
        403,
    )


@pages_bp.get("/login")
def login():
    if g.get("user") is not None:
        return redirect(_safe_next(request.args.get("next")))
    return render_template("login.html", page="login", next_url=request.args.get("next", ""))


@pages_bp.get("/")
@login_required
def dashboard():
    return render_template("dashboard.html", page="dashboard", page_title="工作台")


# ---- directory pages -----------------------------------------------------
def _activities_for_user(user):
    stmt = select(Activity).order_by(Activity.created_at.desc(), Activity.id.desc()).limit(200)
    if user.role == "contributor":
        stmt = stmt.where(
            Activity.id.in_(
                select(Document.activity_id)
                .join(DocumentCollaborator, DocumentCollaborator.document_id == Document.id)
                .where(DocumentCollaborator.user_id == user.id)
            )
        )
    return db.session.execute(stmt).scalars().all()


@pages_bp.get("/activities")
@login_required
def activities():
    rows = _activities_for_user(g.user)
    return render_template("activities.html", page="activities", page_title="活动", activities=rows)


@pages_bp.get("/activities/<int:activity_id>")
@login_required
def activity_detail(activity_id: int):
    activity = db.session.get(Activity, activity_id)
    if activity is None:
        return render_template("error.html", code=404, title="活动不存在", message="该活动可能已被删除。", page="error"), 404
    if not can_access_activity(g.user, activity):
        return _forbidden_page()
    return render_template("activity_detail.html", page="activity", page_id=activity_id,
                           page_title=activity.title, activity=activity)


@pages_bp.get("/tasks")
@login_required
def tasks():
    rows = db.session.execute(select(Task).order_by(Task.id.desc()).limit(200)).scalars().all()
    activities_list = _activities_for_user(g.user)
    return render_template("tasks.html", page="tasks", page_title="任务", tasks=rows,
                           activities_list=activities_list)


@pages_bp.get("/assets")
@login_required
def assets():
    activities_list = _activities_for_user(g.user)
    return render_template("assets.html", page="assets", page_title="媒体素材", activities_list=activities_list)


@pages_bp.get("/assets/<int:asset_id>")
@login_required
def asset_detail(asset_id: int):
    asset = db.session.get(Asset, asset_id)
    if asset is None:
        return render_template("error.html", code=404, title="素材不存在", message="该素材可能已被删除。", page="error"), 404
    if not can_view_asset(g.user, asset):
        return _forbidden_page()
    return render_template("asset_detail.html", page="asset", page_id=asset_id, page_title=asset.title, asset=asset)


@pages_bp.get("/documents")
@login_required
def documents():
    activities_list = _activities_for_user(g.user)
    return render_template("documents.html", page="documents", page_title="文稿", activities_list=activities_list)


@pages_bp.get("/documents/<int:doc_id>")
@login_required
def document_detail(doc_id: int):
    doc = db.session.get(Document, doc_id)
    if doc is None:
        return render_template("error.html", code=404, title="文稿不存在", message="该文稿可能已被删除。", page="error"), 404
    if not can_view_document(g.user, doc):
        return _forbidden_page()
    return render_template("document_detail.html", page="document", page_id=doc_id, page_title=doc.title, document=doc)


@pages_bp.get("/review-inbox")
@roles_required("director", "editor")
def review_inbox():
    return render_template("review_inbox.html", page="review_inbox", page_title="待审核")


@pages_bp.get("/backup")
@roles_required("director", "editor")
def backup():
    return render_template("backup.html", page="backup", page_title="备份中心")


@pages_bp.get("/quality")
@roles_required("director", "editor")
def quality():
    return render_template("quality.html", page="quality", page_title="质量看板")


@pages_bp.get("/audit")
@roles_required("director")
def audit():
    users = db.session.execute(select(User).where(User.is_active.is_(True)).order_by(User.name)).scalars().all()
    return render_template("audit.html", page="audit", page_title="审计日志", users=users)


@pages_bp.get("/users")
@roles_required("director")
def users():
    return render_template("users.html", page="users", page_title="用户管理")


# ---- small helpers for templates / API probes -----------------------------
@pages_bp.get("/api-docs")
@login_required
def api_docs():
    """A tiny endpoint catalogue for the review environment (HTML rendered client-side)."""
    rules = []
    for rule in sorted(current_app.url_map.iter_rules(), key=lambda r: r.rule):
        if rule.rule.startswith("/api/") or rule.rule in ("/healthz", "/readyz", "/metrics"):
            rules.append({"rule": str(rule), "methods": sorted(rule.methods - {"HEAD", "OPTIONS"})})
    return jsonify({"endpoints": rules})


from flask import current_app  # noqa: E402  (kept at the bottom to keep the blueprint imports obvious)
