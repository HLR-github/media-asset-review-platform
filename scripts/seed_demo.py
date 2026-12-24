#!/usr/bin/env python3
"""Seed synthetic demo accounts, activities, one asset and two documents.

Run: ``python scripts/seed_demo.py`` (from the repo root, inside .venv).
Idempotent: existing rows are reused by unique email / stable active_key.
All names, addresses and pictures are synthetic; no real people or materials.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import os
import struct
import sys
import zlib
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import (  # noqa: E402
    Activity,
    Asset,
    AssetVersion,
    Document,
    DocumentVersion,
    Task,
    User,
    utcnow,
)
from app.security import hash_password  # noqa: E402

DEMO_PASSWORD = os.getenv("DEMO_PASSWORD", "Demo@12345")
DEMO_USERS = [
    ("director", "王主任（演示）", "director@demo.local", "主任，统筹审核与归档"),
    ("editor", "李编辑（演示）", "editor@demo.local", "编辑，维护新闻稿与发布"),
    ("photographer", "赵摄影（演示）", "photographer@demo.local", "摄影，上传素材"),
    ("viewer", "周访客（演示）", "viewer@demo.local", "访客，只读已发布内容"),
    ("contributor", "陈撰稿（演示）", "contributor@demo.local", "撰稿，协作 PUSH 稿件"),
]


def _png(width: int, height: int, seed: int) -> bytes:
    """Generate a small deterministic synthetic PNG without external libraries."""
    r0, g0, b0 = (40 + seed * 53) % 256, (90 + seed * 37) % 256, (150 + seed * 71) % 256
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            wave = (x * 3 + y * 2 + seed * 23) % 80
            row.extend((min(255, r0 + x * 60 // width), min(255, g0 + y * 80 // height), min(255, b0 + wave)))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def seed(reset_passwords: bool = True) -> None:
    app = create_app()
    with app.app_context():
        users: dict[str, User] = {}
        for role, name, email, _note in DEMO_USERS:
            user = db.session.execute(db.select(User).where(User.email == email)).scalar_one_or_none()
            if user is None:
                user = User(name=name, email=email, role=role, is_active=True,
                            password_hash=hash_password(DEMO_PASSWORD))
                db.session.add(user)
                db.session.flush()
            elif reset_passwords:
                user.password_hash = hash_password(DEMO_PASSWORD)
                user.role = role
                user.is_active = True
            users[role] = user
        db.session.commit()
        director, editor, photographer = users["director"], users["editor"], users["photographer"]

        def ensure_activity(title: str, **kwargs) -> Activity:
            row = db.session.execute(db.select(Activity).where(Activity.title == title)).scalar_one_or_none()
            if row is None:
                row = Activity(title=title, **kwargs)
                db.session.add(row)
                db.session.flush()
            return row

        term = "2026年秋季"
        a1 = ensure_activity(
            "校园文化节 · 全媒体专题（合成演示）", term=term, category="校园文化",
            owner_id=director.id, created_at=utcnow(),
            deadline_at=utcnow() + timedelta(days=10), status="OPEN",
            description="合成演示活动：验证素材采集、新闻稿协同、审核与自动备份流程。所有内容均为虚构。",
        )
        a2 = ensure_activity(
            "秋季运动会 · 图片专题（合成演示）", term=term, category="体育",
            owner_id=director.id, created_at=utcnow(),
            deadline_at=utcnow() + timedelta(days=5), status="OPEN",
            description="合成演示活动：用于展示任务与素材列表。",
        )
        db.session.commit()

        def ensure_task(activity: Activity, title: str, assignee: User, status: str) -> Task:
            row = db.session.execute(db.select(Task).where(
                Task.activity_id == activity.id, Task.title == title)).scalar_one_or_none()
            if row is None:
                row = Task(activity_id=activity.id, title=title, description="合成演示任务",
                           assignee_id=assignee.id, due_at=utcnow() + timedelta(days=3), status=status)
                db.session.add(row)
                db.session.flush()
            return row

        t1 = ensure_task(a1, "拍摄文化节开幕式（合成演示）", photographer, "TODO")
        ensure_task(a1, "整理采访提纲（合成演示）", editor, "DOING")
        ensure_task(a1, "准备归档素材清单（合成演示）", photographer, "DONE")
        ensure_task(a2, "拍摄田径项目（合成演示）", photographer, "TODO")
        db.session.commit()

        # A synthetic asset with one version, directly written into primary storage.
        image = _png(320, 180, 2)
        digest = hashlib.sha256(image).hexdigest()
        existing = db.session.execute(db.select(Asset).where(
            Asset.activity_id == a1.id, Asset.active_key == digest)).scalar_one_or_none()
        if existing is None:
            key = f"seed/{digest[:24]}-demo.png"
            storage = app.extensions["storage"]
            storage.put_object("primary", key, io.BytesIO(image), len(image), "image/png")
            asset = Asset(activity_id=a1.id, task_id=t1.id, uploader_id=photographer.id,
                          title="文化节开幕式 · 合成演示图", description="由 seed_demo.py 程序生成的合成渐变图，非真实照片。",
                          tags=["合成演示", "文化节"], original_filename="synthetic-opening.png",
                          mime="image/png", size=len(image), sha256=digest, current_version=1,
                          status="DRAFT", backup_status="PENDING", active_key=digest)
            db.session.add(asset)
            db.session.flush()
            db.session.add(AssetVersion(asset_id=asset.id, version_no=1, storage_key=key,
                                        original_filename="synthetic-opening.png", mime="image/png",
                                        size=len(image), sha256=digest, created_by=photographer.id,
                                        note="合成演示初始版本"))
            db.session.commit()

        # Two documents owned by editor: a DRAFT news piece and a SUBMITTED push piece.
        def ensure_document(doc_type: str, title: str, content: str, status: str) -> Document:
            row = db.session.execute(db.select(Document).where(
                Document.activity_id == a1.id, Document.title == title)).scalar_one_or_none()
            if row is None:
                row = Document(activity_id=a1.id, doc_type=doc_type, title=title,
                               owner_id=editor.id, status=status)
                db.session.add(row)
                db.session.flush()
                ver = DocumentVersion(document_id=row.id, version_no=1, content=content,
                                      content_hash=hashlib.sha256(content.encode("utf-8")).hexdigest(),
                                      base_version_no=None, author_id=editor.id,
                                      change_summary="seed_demo 初始版本")
                db.session.add(ver)
                db.session.flush()
                row.current_version_no = 1
                if status == "SUBMITTED":
                    row.submitted_version_id = ver.id
                    row.submitted_by_id = editor.id
                    row.submitted_at = utcnow()
                db.session.commit()
            return row

        ensure_document("NEWS", "【合成演示】文化节开幕：青春在校园相聚",
                        "这是一篇全部由合成内容组成的演示新闻稿，用于验证版本保存、提交、审核和发布流程。\n\n"
                        "没有真实人物、真实受访者或真实图片；请勿作为真实报道使用。", "DRAFT")
        ensure_document("PUSH", "【合成演示】文化节开幕提醒",
                        "【合成演示】今晚 19:00，校园文化节将在操场开幕。本推送为虚构演示内容，仅用于测试审核流程。", "SUBMITTED")
        print("Seeded synthetic demo data.")
        print(f"Demo password: {DEMO_PASSWORD}")
        for role, name, email, _ in DEMO_USERS:
            print(f"  {role:12s} {email:24s} {name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed synthetic demo data")
    parser.add_argument("--no-password-reset", action="store_true", help="leave existing password hashes untouched")
    args = parser.parse_args()
    seed(reset_passwords=not args.no_password_reset)
