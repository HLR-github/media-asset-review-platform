"""Object storage abstraction (MinIO / S3-compatible) + upload validation helpers."""
from __future__ import annotations

from pathlib import PurePosixPath

from minio import Minio
from minio.error import S3Error

from app.errors import ApiError

ALLOWED_EXTENSIONS = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
}
ALLOWED_MIME_TYPES = set(ALLOWED_EXTENSIONS.values()) | {"application/octet-stream"}
SIDES = ("primary", "backup")


class StorageError(Exception):
    pass


def sniff_mime(head: bytes) -> str | None:
    """Detect only the supported image/video formats from magic bytes (never from name)."""
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand == b"qt  ":
            return "video/quicktime"
        return "video/mp4"
    return None


def sanitize_filename(name: str | None) -> str:
    """Take only the final path component and strip characters that could be dangerous."""
    if not name:
        return "upload"
    normalized = str(name).replace("\\", "/").split("/")[-1]
    normalized = "".join(ch for ch in normalized if ch >= " " and ch not in '<>:"|?*')
    normalized = normalized.strip().strip(".").strip()
    normalized = normalized[:180]
    return normalized or "upload"


def validate_upload(filename: str | None, declared_mime: str | None, head: bytes) -> tuple[str, str]:
    safe = sanitize_filename(filename)
    ext = PurePosixPath(safe).suffix.lower()
    expected = ALLOWED_EXTENSIONS.get(ext)
    if expected is None:
        raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE", "仅支持 JPG/JPEG/PNG/WebP/MP4/MOV 文件")
    sniffed = sniff_mime(head)
    if sniffed is None or sniffed != expected:
        raise ApiError(415, "MIME_MISMATCH", "文件内容类型与扩展名不一致")
    declared = (declared_mime or "").split(";")[0].strip().lower()
    if declared and declared not in (expected, "application/octet-stream"):
        raise ApiError(415, "MIME_MISMATCH", "声明的 Content-Type 与文件内容不一致")
    return safe, expected


class ObjectStorage:
    def __init__(self, config: dict):
        self.config = config
        self.buckets = {"primary": config["PRIMARY_BUCKET"], "backup": config["BACKUP_BUCKET"]}
        self.clients = {
            "primary": Minio(
                config["PRIMARY_ENDPOINT"],
                access_key=config["PRIMARY_ACCESS_KEY"],
                secret_key=config["PRIMARY_SECRET_KEY"],
                secure=bool(config.get("PRIMARY_SECURE", False)),
            ),
            "backup": Minio(
                config["BACKUP_ENDPOINT"],
                access_key=config["BACKUP_ACCESS_KEY"],
                secret_key=config["BACKUP_SECRET_KEY"],
                secure=bool(config.get("BACKUP_SECURE", False)),
            ),
        }

    def _check_side(self, side: str):
        if side not in SIDES:
            raise StorageError(f"unknown storage side: {side}")

    def ensure_buckets(self):
        for side in SIDES:
            bucket = self.buckets[side]
            if not self.clients[side].bucket_exists(bucket):
                self.clients[side].make_bucket(bucket)

    def check(self) -> None:
        for side in SIDES:
            if not self.clients[side].bucket_exists(self.buckets[side]):
                raise StorageError(f"{side} bucket missing: {self.buckets[side]}")

    def put_object(self, side: str, key: str, data, length: int, content_type: str = "application/octet-stream"):
        self._check_side(side)
        try:
            self.clients[side].put_object(
                self.buckets[side], key, data, length, content_type=content_type
            )
        except S3Error as exc:
            raise StorageError(f"{side} put_object failed: {exc.code}") from exc

    def get_object_bytes(self, side: str, key: str, offset: int | None = None, length: int | None = None) -> bytes:
        self._check_side(side)
        try:
            response = self.clients[side].get_object(
                self.buckets[side], key, offset=offset or 0, length=length or 0
            )
            try:
                return response.read()
            finally:
                response.close()
                response.release_conn()
        except S3Error as exc:
            if exc.code == "NoSuchKey":
                raise StorageError("object not found") from exc
            raise StorageError(f"{side} get_object failed: {exc.code}") from exc

    def stat_object(self, side: str, key: str) -> dict | None:
        self._check_side(side)
        try:
            stat = self.clients[side].stat_object(self.buckets[side], key)
            return {"size": stat.size, "etag": stat.etag}
        except S3Error as exc:
            if exc.code in ("NoSuchKey", "NoSuchObject"):
                return None
            raise StorageError(f"{side} stat_object failed: {exc.code}") from exc

    def list_keys(self, side: str, prefix: str = "") -> list[str]:
        self._check_side(side)
        return [
            obj.object_name
            for obj in self.clients[side].list_objects(self.buckets[side], prefix=prefix, recursive=True)
        ]

    def remove_object(self, side: str, key: str) -> None:
        self._check_side(side)
        try:
            self.clients[side].remove_object(self.buckets[side], key)
        except S3Error:
            pass
