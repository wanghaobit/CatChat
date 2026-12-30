"""Safe 30-day trash bin for retired CatChat bot directories.

The trash layout is deliberately local and simple::

    <home>/.trash/bots/<bot_id>__<YYYYMMDD_HHMMSS>/
        .catchat_trash_meta.json   (mode 0600)

Only directories carrying a valid ``.catchat_trash_meta.json`` are ever
listed, revived, or deleted.  Non-CatChat folders that happen to live under
the trash root are always left untouched.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import time
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

TRASH_RETENTION_DAYS = 30
TRASH_META_FILENAME = ".catchat_trash_meta.json"
TRASH_DAY_MS = 24 * 60 * 60 * 1000
_BOT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")


class TrashNotFoundError(FileNotFoundError, ValueError):
    """Raised when no matching trash entry can be found."""


class TrashConflictError(FileExistsError, ValueError):
    """Raised when reviving would overwrite an existing bot directory."""


def _validate_bot_id(value: Any) -> str:
    cleaned = str(value or "").strip()
    if not cleaned or not _BOT_ID_PATTERN.fullmatch(cleaned):
        raise ValueError(
            "invalid bot id: must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$"
        )
    return cleaned


def _resolve_now_ms(now_ms: Any) -> int:
    if now_ms is None:
        return int(time.time() * 1000)
    try:
        return int(now_ms)
    except (TypeError, ValueError) as exc:
        raise ValueError("now_ms must be an integer timestamp") from exc


def _trash_bots_root(home: str | Path) -> Path:
    return Path(home) / ".trash" / "bots"


def _write_meta(meta_path: Path, meta: Mapping[str, Any]) -> None:
    payload = json.dumps(dict(meta), ensure_ascii=False, indent=2) + "\n"
    tmp_path = meta_path.with_name(f".{meta_path.name}.tmp")
    payload_bytes = payload.encode("utf-8")
    try:
        fd = os.open(
            str(tmp_path),
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
            0o600,
        )
        try:
            os.write(fd, payload_bytes)
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, meta_path)
        try:
            os.chmod(meta_path, 0o600)
        except OSError:
            pass
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _read_meta(directory: Path) -> dict[str, Any] | None:
    meta_path = directory / TRASH_META_FILENAME
    if not meta_path.is_file() or meta_path.is_symlink():
        return None
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    try:
        version = int(raw.get("version", 0) or 0)
    except (TypeError, ValueError):
        return None
    if version != 1:
        return None
    bot_id = str(raw.get("botId") or "").strip()
    if not bot_id or not _BOT_ID_PATTERN.fullmatch(bot_id):
        return None
    expires_raw = raw.get("expiresAt")
    deleted_raw = raw.get("deletedAt")
    try:
        if expires_raw is not None:
            expires_at = int(expires_raw)
        elif deleted_raw is not None and raw.get("retentionDays") is not None:
            expires_at = int(deleted_raw) + int(
                raw.get("retentionDays")
            ) * TRASH_DAY_MS
        else:
            return None
        deleted_at = (
            int(deleted_raw)
            if deleted_raw is not None
            else expires_at
            - int(raw.get("retentionDays", TRASH_RETENTION_DAYS) or 0)
            * TRASH_DAY_MS
        )
    except (TypeError, ValueError):
        return None
    meta = dict(raw)
    meta["version"] = version
    meta["botId"] = bot_id
    meta["deletedAt"] = deleted_at
    meta["expiresAt"] = expires_at
    return meta


def _entry_view(
    directory: Path,
    meta: Mapping[str, Any],
    *,
    now_ms: int,
) -> dict[str, Any]:
    expires_at = int(meta["expiresAt"])
    remaining_ms = max(0, expires_at - now_ms)
    remaining_days = (
        math.ceil(remaining_ms / TRASH_DAY_MS)
        if remaining_ms > 0
        else 0
    )
    return {
        **dict(meta),
        "meta": dict(meta),
        "remainingDays": remaining_days,
        "expired": now_ms >= expires_at,
        "trashDir": str(directory),
        "trashPath": str(directory),
        "path": str(directory),
        "metaPath": str(directory / TRASH_META_FILENAME),
    }


def move_bot_to_trash(
    home: str | Path,
    bot_id: str,
    *,
    bots_dir: str | Path | None = None,
    account_id: str | None = None,
    display_name: str = "",
    bots_yaml_entry: Any = None,
    now_ms: int | None = None,
    retention_days: int = TRASH_RETENTION_DAYS,
) -> dict[str, Any]:
    """Move ``bots/<bot_id>`` into ``<home>/.trash/bots/`` with 0600 metadata.

    A missing source directory is tolerated by creating an empty snapshot
    directory that still carries the metadata tombstone; the returned dict
    clearly reports ``moved=False`` and ``sourceExisted=False``.
    """

    home_path = Path(home)
    bot_key = _validate_bot_id(bot_id)
    bots_root = (
        Path(bots_dir) if bots_dir is not None else home_path / "bots"
    )
    source = bots_root / bot_key
    deleted_at = _resolve_now_ms(now_ms)
    try:
        retention = int(retention_days)
    except (TypeError, ValueError) as exc:
        raise ValueError("retention_days must be an integer") from exc
    if retention < 0:
        raise ValueError("retention_days must be >= 0")
    expires_at = deleted_at + retention * TRASH_DAY_MS
    trash_root = _trash_bots_root(home_path)
    trash_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromtimestamp(deleted_at / 1000).strftime(
        "%Y%m%d_%H%M%S"
    )
    base_name = f"{bot_key}__{stamp}"
    target = trash_root / base_name
    suffix = 2
    while target.exists():
        target = trash_root / f"{base_name}_{suffix}"
        suffix += 1

    moved = False
    source_existed = False
    if source.is_symlink():
        raise ValueError("bot directory cannot be a symlink")
    if source.exists():
        if not source.is_dir():
            raise ValueError(f"bot path is not a directory: {source}")
        source_existed = True
        try:
            source.rename(target)
        except OSError:
            if target.exists():
                raise
            shutil.move(str(source), str(target))
        moved = True
    else:
        target.mkdir(parents=True, exist_ok=False)

    meta: dict[str, Any] = {
        "version": 1,
        "botId": bot_key,
        "accountId": str(account_id if account_id is not None else bot_key),
        "displayName": str(display_name or ""),
        "deletedAt": deleted_at,
        "expiresAt": expires_at,
        "retentionDays": retention,
        "botsYamlEntry": bots_yaml_entry,
    }
    meta_path = target / TRASH_META_FILENAME
    _write_meta(meta_path, meta)
    return {
        **meta,
        "ok": True,
        "meta": meta,
        "moved": moved,
        "sourceExisted": source_existed,
        "trashDir": str(target),
        "trashPath": str(target),
        "path": str(target),
        "metaPath": str(meta_path),
    }


def list_trashed_bots(
    home: str | Path, *, now_ms: int | None = None
) -> list[dict[str, Any]]:
    """List valid trash entries sorted by ``deletedAt`` descending."""

    now = _resolve_now_ms(now_ms)
    root = _trash_bots_root(home)
    if not root.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    try:
        children = list(root.iterdir())
    except OSError:
        return []
    for child in children:
        if child.is_symlink() or not child.is_dir():
            continue
        meta = _read_meta(child)
        if meta is None:
            continue
        entries.append(_entry_view(child, meta, now_ms=now))
    entries.sort(
        key=lambda item: (
            int(item.get("deletedAt", 0)),
            str(item.get("trashDir", "")),
        ),
        reverse=True,
    )
    return entries


def find_trashed_bot(
    home: str | Path,
    query: str,
    *,
    now_ms: int | None = None,
) -> list[dict[str, Any]]:
    """Find trash entries by botId, accountId, or displayName."""

    wanted = str(query or "").strip().lower()
    if not wanted:
        return []
    matches: list[dict[str, Any]] = []
    for entry in list_trashed_bots(home, now_ms=now_ms):
        candidates = {
            str(entry.get("botId") or "").strip().lower(),
            str(entry.get("accountId") or "").strip().lower(),
            str(entry.get("displayName") or "").strip().lower(),
        }
        if wanted in candidates:
            matches.append(entry)
    return matches


def _entry_directory(
    home: Path, entry: Mapping[str, Any]
) -> Path:
    raw_path = (
        entry.get("trashDir")
        or entry.get("trashPath")
        or entry.get("path")
    )
    if not raw_path:
        raise TrashNotFoundError("trash entry has no directory path")
    directory = Path(str(raw_path))
    root = _trash_bots_root(home)
    try:
        root_resolved = root.resolve()
        child_resolved = directory.resolve()
    except OSError as exc:
        raise TrashNotFoundError(str(directory)) from exc
    if child_resolved.parent != root_resolved:
        raise ValueError(
            f"trash entry path escapes trash root: {directory}"
        )
    if directory.is_symlink() or not directory.is_dir():
        raise TrashNotFoundError(f"trash entry not found: {directory}")
    return directory


def revive_bot_from_trash(
    home: str | Path,
    query_or_entry: Any,
    *,
    bots_dir: str | Path | None = None,
    as_id: str | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Restore a trashed bot directory to ``bots/<target_id>``."""

    home_path = Path(home)
    entry: Mapping[str, Any] | None = None
    if isinstance(query_or_entry, Mapping):
        entry = query_or_entry
    elif isinstance(query_or_entry, Path):
        directory = Path(query_or_entry)
        meta = _read_meta(directory)
        if meta is None:
            raise TrashNotFoundError(f"trash entry not found: {directory}")
        entry = _entry_view(directory, meta, now_ms=_resolve_now_ms(now_ms))
    else:
        query = str(query_or_entry or "").strip()
        maybe_dir = Path(query) if query else None
        if (
            maybe_dir is not None
            and maybe_dir.is_dir()
            and _read_meta(maybe_dir) is not None
        ):
            meta = _read_meta(maybe_dir)
            assert meta is not None
            entry = _entry_view(
                maybe_dir, meta, now_ms=_resolve_now_ms(now_ms)
            )
        else:
            matches = find_trashed_bot(home_path, query, now_ms=now_ms)
            if not matches:
                raise TrashNotFoundError(f"trash entry not found: {query}")
            entry = matches[0]

    trash_dir = _entry_directory(home_path, entry)
    meta = _read_meta(trash_dir)
    if meta is None:
        raise TrashNotFoundError(f"invalid trash metadata: {trash_dir}")

    target_id_raw = as_id if as_id is not None else meta.get("botId")
    target_id = _validate_bot_id(target_id_raw)
    bots_root = (
        Path(bots_dir) if bots_dir is not None else home_path / "bots"
    )
    bots_root.mkdir(parents=True, exist_ok=True)
    target_dir = bots_root / target_id
    if target_dir.exists() or target_dir.is_symlink():
        raise TrashConflictError(
            f"target bot directory already exists: {target_dir}"
        )

    meta_path = trash_dir / TRASH_META_FILENAME
    try:
        meta_path.unlink()
    except FileNotFoundError as exc:
        raise TrashNotFoundError(
            f"trash metadata missing: {meta_path}"
        ) from exc
    try:
        try:
            os.replace(trash_dir, target_dir)
        except OSError:
            shutil.move(str(trash_dir), str(target_dir))
    except Exception:
        # Best-effort metadata restoration if moving failed.
        try:
            if trash_dir.is_dir() and not meta_path.exists():
                _write_meta(meta_path, meta)
        except OSError:
            pass
        raise

    return {
        **meta,
        "ok": True,
        "meta": meta,
        "botId": target_id,
        "originalBotId": str(meta.get("botId") or ""),
        "path": str(target_dir),
        "botDir": str(target_dir),
        "targetPath": str(target_dir),
        "trashDir": str(trash_dir),
        "trashPath": str(trash_dir),
        "metaPath": str(meta_path),
    }


def purge_expired_trash(
    home: str | Path,
    *,
    now_ms: int | None = None,
    retention_days: int = TRASH_RETENTION_DAYS,
) -> list[dict[str, Any]]:
    """Physically delete only valid CatChat trash entries past expiry."""

    now = _resolve_now_ms(now_ms)
    del retention_days  # expiry is stored explicitly in each metadata file
    root = _trash_bots_root(home)
    if not root.is_dir() or root.is_symlink():
        return []
    try:
        root_resolved = root.resolve()
        children = sorted(root.iterdir())
    except OSError:
        return []
    cleaned: list[dict[str, Any]] = []
    for child in children:
        if child.is_symlink() or not child.is_dir():
            continue
        meta = _read_meta(child)
        if meta is None:
            continue
        try:
            expires_at = int(meta["expiresAt"])
        except (KeyError, TypeError, ValueError):
            continue
        if now < expires_at:
            continue
        try:
            child_resolved = child.resolve()
            if (
                child_resolved.parent != root_resolved
                or child.name in {".", ".."}
            ):
                continue
            shutil.rmtree(child)
        except OSError:
            continue
        cleaned.append(
            {
                **meta,
                "meta": meta,
                "trashDir": str(child),
                "trashPath": str(child),
                "path": str(child),
            }
        )
    return cleaned


__all__ = [
    "TRASH_DAY_MS",
    "TRASH_META_FILENAME",
    "TRASH_RETENTION_DAYS",
    "TrashConflictError",
    "TrashNotFoundError",
    "find_trashed_bot",
    "list_trashed_bots",
    "move_bot_to_trash",
    "purge_expired_trash",
    "revive_bot_from_trash",
]
