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


_JPEG_SOF_MARKERS = {
    0xC0,
    0xC1,
    0xC2,
    0xC3,
    0xC5,
    0xC6,
    0xC7,
    0xC9,
    0xCA,
    0xCB,
    0xCD,
    0xCE,
    0xCF,
}


def _parse_exif_orientation(payload: bytes) -> int | None:
    try:
        if not payload.startswith(b"Exif\x00\x00"):
            return None
        tiff = payload[6:]
        if len(tiff) < 8:
            return None
        endian = tiff[:2]
        if endian == b"II":
            byteorder = "little"
        elif endian == b"MM":
            byteorder = "big"
        else:
            return None
        if int.from_bytes(tiff[2:4], byteorder) != 42:
            return None
        ifd_offset = int.from_bytes(tiff[4:8], byteorder)
        if ifd_offset < 0 or ifd_offset + 2 > len(tiff):
            return None
        position = ifd_offset
        entry_count = int.from_bytes(
            tiff[position : position + 2], byteorder
        )
        position += 2
        for _ in range(min(entry_count, 512)):
            if position + 12 > len(tiff):
                break
            tag = int.from_bytes(tiff[position : position + 2], byteorder)
            if tag == 0x0112:
                value = int.from_bytes(
                    tiff[position + 8 : position + 10], byteorder
                )
                if 1 <= value <= 8:
                    return value
                return None
            position += 12
    except Exception:  # noqa: BLE001 - malformed EXIF must never raise
        return None
    return None


def _probe_png(data: bytes) -> tuple[int | None, int | None]:
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None, None
    if data[12:16] != b"IHDR":
        return None, None
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    if width <= 0 or height <= 0:
        return None, None
    return width, height


def _probe_gif(data: bytes) -> tuple[int | None, int | None]:
    if len(data) < 10 or data[:6] not in {b"GIF87a", b"GIF89a"}:
        return None, None
    width = int.from_bytes(data[6:8], "little")
    height = int.from_bytes(data[8:10], "little")
    if width <= 0 or height <= 0:
        return None, None
    return width, height


def _probe_jpeg(data: bytes) -> tuple[int | None, int | None]:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None, None
    orientation: int | None = None
    index = 2
    length = len(data)
    while index < length:
        if data[index] != 0xFF:
            index += 1
            continue
        while index < length and data[index] == 0xFF:
            index += 1
        if index >= length:
            break
        marker = data[index]
        index += 1
        if marker == 0x00:
            continue
        if marker in {0xD8, 0x01} or 0xD0 <= marker <= 0xD7:
            continue
        if marker in {0xD9, 0xDA}:
            break
        if index + 2 > length:
            break
        segment_length = int.from_bytes(data[index : index + 2], "big")
        if segment_length < 2 or index + segment_length > length:
            break
        if marker == 0xE1 and orientation is None:
            orientation = _parse_exif_orientation(
                data[index + 2 : index + segment_length]
            )
        if marker in _JPEG_SOF_MARKERS and segment_length >= 7:
            height = int.from_bytes(data[index + 3 : index + 5], "big")
            width = int.from_bytes(data[index + 5 : index + 7], "big")
            if width > 0 and height > 0:
                if orientation in {5, 6, 7, 8}:
                    width, height = height, width
                return width, height
        index += segment_length
    return None, None


def _probe_webp(data: bytes) -> tuple[int | None, int | None]:
    if (
        len(data) < 20
        or data[:4] != b"RIFF"
        or data[8:12] != b"WEBP"
    ):
        return None, None
    chunk = data[12:16]
    payload = data[20:]
    if chunk == b"VP8 ":
        if len(payload) < 10 or payload[3:6] != b"\x9d\x01\x2a":
            return None, None
        width = int.from_bytes(payload[6:8], "little") & 0x3FFF
        height = int.from_bytes(payload[8:10], "little") & 0x3FFF
        if width <= 0 or height <= 0:
            return None, None
        return width, height
    if chunk == b"VP8L":
        if len(payload) < 5 or payload[0] != 0x2F:
            return None, None
        bits = int.from_bytes(payload[1:5], "little")
        width = (bits & 0x3FFF) + 1
        height = ((bits >> 14) & 0x3FFF) + 1
        return width, height
    if chunk == b"VP8X":
        if len(payload) < 10:
            return None, None
        width = int.from_bytes(payload[4:7], "little") + 1
        height = int.from_bytes(payload[7:10], "little") + 1
        return width, height
    return None, None


def probe_image_dimensions(
    data: bytes, mime: str | None = None
) -> tuple[int | None, int | None]:
    """Best-effort zero-dependency image dimensions probe (PNG/GIF/JPEG/WebP)."""

    del mime
    try:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            return None, None
        raw = bytes(data)
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            return _probe_png(raw)
        if raw[:6] in {b"GIF87a", b"GIF89a"}:
            return _probe_gif(raw)
        if raw[:2] == b"\xff\xd8":
            return _probe_jpeg(raw)
        if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            return _probe_webp(raw)
        return None, None
    except Exception:  # noqa: BLE001 - corrupted input must degrade safely
        return None, None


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
    width: int | None = None
    height: int | None = None
    if kind == "image":
        width, height = probe_image_dimensions(data, mime_type)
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
            width=width,
            height=height,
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
