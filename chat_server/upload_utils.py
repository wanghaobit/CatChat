"""Upload ingestion and media response helpers."""

from __future__ import annotations

import mimetypes
import re
import uuid
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import FileResponse

from .config import ServerConfig
from .db import ChatDatabase
from .errors import ApiError, not_found, validation_error

ALLOWED_UPLOAD_KINDS = {"image", "file", "audio"}
_SAFE_SUFFIX_RE = re.compile(r"^\.[A-Za-z0-9]{1,10}$")
_MIME_RE = re.compile(r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$")


def sanitize_filename(filename: str | None) -> str:
    if not filename:
        return "upload.bin"
    cleaned = filename.replace("\\", "/").split("/")[-1]
    cleaned = cleaned.replace("\x00", "").strip()
    return cleaned or "upload.bin"


def _safe_suffix(filename: str) -> str:
    suffix = Path(filename).suffix
    if _SAFE_SUFFIX_RE.match(suffix):
        return suffix.lower()
    return ".bin"


async def read_upload_payload(
    request: Request,
    config: ServerConfig,
    kind: str,
    filename: str | None,
) -> tuple[bytes, str, str]:
    if kind not in ALLOWED_UPLOAD_KINDS:
        raise validation_error("kind 必须为 image、file 或 audio")
    max_bytes = int(config.max_upload_bytes)
    content_type = request.headers.get("content-type", "") or ""
    content_type_lower = content_type.lower()
    data = b""
    resolved_name: str | None = filename
    mime_type = "application/octet-stream"

    if content_type_lower.startswith("multipart/form-data"):
        try:
            form = await request.form()
        except Exception as exc:  # pragma: no cover - malformed request body
            raise validation_error("无法解析 multipart 表单") from exc
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise validation_error("multipart 表单缺少 file 字段")
        upload_filename = getattr(upload, "filename", None)
        if not resolved_name and upload_filename:
            resolved_name = str(upload_filename)
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = await upload.read(1024 * 1024)
            if not chunk:
                break
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8")
            total += len(chunk)
            if total > max_bytes:
                raise ApiError(
                    "PAYLOAD_TOO_LARGE", "上传文件超过大小限制", 413
                )
            chunks.append(chunk)
        data = b"".join(chunks)
        declared = getattr(upload, "content_type", None)
        if declared and _MIME_RE.match(str(declared)):
            mime_type = str(declared)
        else:
            guessed = mimetypes.guess_type(resolved_name or "")[0]
            mime_type = guessed or "application/octet-stream"
    else:
        chunks = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > max_bytes:
                raise ApiError(
                    "PAYLOAD_TOO_LARGE", "上传文件超过大小限制", 413
                )
            chunks.append(chunk)
        data = b"".join(chunks)
        declared = content_type.split(";")[0].strip()
        if declared and _MIME_RE.match(declared):
            mime_type = declared
        else:
            guessed = mimetypes.guess_type(resolved_name or "")[0]
            mime_type = guessed or "application/octet-stream"

    if len(data) == 0:
        raise validation_error("上传文件内容不能为空")

    safe_name = sanitize_filename(resolved_name)
    return data, safe_name, mime_type


async def ingest_upload(
    request: Request,
    db: ChatDatabase,
    config: ServerConfig,
    *,
    owner_type: str,
    owner_id: str,
    kind: str,
    filename: str | None,
) -> dict[str, Any]:
    data, safe_name, mime_type = await read_upload_payload(
        request, config, kind, filename
    )
    storage_name = f"{uuid.uuid4().hex}{_safe_suffix(safe_name)}"
    db.uploads_dir.mkdir(parents=True, exist_ok=True)
    target = db.uploads_dir / storage_name
    target.write_bytes(data)
    try:
        return await db.write_transaction(
            db.create_upload,
            owner_type,
            owner_id,
            kind,
            safe_name,
            mime_type,
            len(data),
            storage_name=storage_name,
        )
    except Exception:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def resolve_upload_path(db: ChatDatabase, upload: dict[str, Any]) -> Path:
    root = db.uploads_dir.resolve()
    path = (db.uploads_dir / upload["storage_name"]).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise not_found("媒体文件不存在")
    return path


def media_file_response(
    db: ChatDatabase,
    upload: dict[str, Any],
    *,
    cache_control: str = "private, max-age=3600",
) -> FileResponse:
    path = resolve_upload_path(db, upload)
    return FileResponse(
        str(path),
        media_type=upload.get("mime_type") or "application/octet-stream",
        headers={"Cache-Control": cache_control},
    )
