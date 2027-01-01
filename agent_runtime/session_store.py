"""Single-session SQLite store and cross-process file lock for one bot.

Every bot owns one ``session.sqlite`` (WAL) that captures its entire cross-channel
timeline.  ``SessionFileLock`` (``fcntl.flock(LOCK_EX | LOCK_NB)``) guarantees
that only one local process can write to that timeline at any moment.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Self

from .text_search import build_fts_query, tokenize_for_fts


class SessionLockError(RuntimeError):
    """Raised when a bot session is already owned by another process."""


class SessionFileLock:
    """Non-blocking exclusive advisory lock on ``session.lock``."""

    def __init__(self, lock_path: str | Path) -> None:
        self._path = self._resolve_lock_path(Path(lock_path))
        self._fd: int | None = None
        self._guard = threading.RLock()

    @staticmethod
    def _resolve_lock_path(path: Path) -> Path:
        if path.suffix == ".lock":
            return path
        if path.is_dir():
            return path / "session.lock"
        if path.exists():
            return path
        # A non-existent path without a .lock suffix is treated as a bot dir.
        if path.suffix:
            return path
        return path / "session.lock"

    @property
    def path(self) -> Path:
        return self._path

    @property
    def locked(self) -> bool:
        return self._fd is not None

    def fileno(self) -> int:
        if self._fd is None:
            raise SessionLockError("session lock is not held")
        return self._fd

    def acquire(self) -> SessionFileLock:
        with self._guard:
            if self._fd is not None:
                return self
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(self._path), os.O_RDWR | os.O_CREAT, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                try:
                    owner = os.pread(fd, 64, 0).decode("utf-8", "ignore").strip()
                except OSError:  # pragma: no cover - best effort only
                    owner = ""
                os.close(fd)
                if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                    holder = f" (pid {owner})" if owner else ""
                    raise SessionLockError(
                        f"Session lock is already held by another process{holder}: "
                        f"{self._path}"
                    ) from exc
                raise SessionLockError(
                    f"Unable to acquire session lock {self._path}: {exc}"
                ) from exc
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                os.ftruncate(fd, 0)
                os.write(fd, f"{os.getpid()}\n".encode("ascii"))
                os.fsync(fd)
            except OSError:  # pragma: no cover - pid annotation is best effort
                pass
            self._fd = fd
            return self

    def release(self) -> None:
        with self._guard:
            if self._fd is None:
                return
            fd = self._fd
            self._fd = None
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:  # pragma: no cover - closing releases the lock anyway
                pass
            try:
                os.close(fd)
            except OSError:  # pragma: no cover
                pass

    def __enter__(self) -> Self:
        return self.acquire()

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.release()


class SessionEvent(dict):
    """Row mapping that also supports attribute access (``event.seq``)."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


class CompactionEpoch(dict):
    """Epoch row mapping with attribute access."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


class AuditLog(dict):
    """Audit row mapping with attribute access."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


class Reminder(dict):
    """Reminder row mapping with attribute access."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


class BackgroundJob(dict):
    """Background job row mapping with attribute access."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


_UNSET = object()


def _now_ms() -> int:
    return int(time.time() * 1000)


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _json_loads(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


SESSION_EVENTS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS session_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    epoch_id INTEGER NOT NULL,
    ts INTEGER NOT NULL,
    channel_type TEXT NOT NULL CHECK(channel_type IN (
        'cli',
        'catchat_direct',
        'catchat_group',
        'clawchat_dm',
        'clawchat_direct',
        'clawchat_group',
        'feed',
        'onebot',
        'system_delta'
    )),
    channel_id TEXT NOT NULL,
    channel_label TEXT NOT NULL,
    external_msg_id TEXT,
    role TEXT NOT NULL CHECK(role IN ('user', 'assistant', 'tool')),
    sender_type TEXT NOT NULL,
    sender_id TEXT NOT NULL,
    sender_name TEXT NOT NULL,
    content TEXT NOT NULL,
    attachments_json TEXT NOT NULL DEFAULT '[]',
    tool_calls_json TEXT,
    tool_call_id TEXT,
    tool_name TEXT,
    visibility TEXT NOT NULL CHECK(visibility IN ('direct', 'observed', 'self_sent', 'internal_tool')),
    was_mentioned INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
"""

SESSION_EVENTS_INDEX_SQL = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_events_external_dedup
    ON session_events(channel_type, channel_id, external_msg_id)
    WHERE external_msg_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_events_epoch_seq
    ON session_events(epoch_id, seq);
"""

FTS_SCHEMA_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS session_events_fts USING fts5(
    event_seq UNINDEXED,
    channel_id UNINDEXED,
    channel_type UNINDEXED,
    sender_name UNINDEXED,
    created_at UNINDEXED,
    indexed_text,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""

SCHEMA_SQL = (
    SESSION_EVENTS_TABLE_SQL
    + "\n"
    + SESSION_EVENTS_INDEX_SQL
    + """

CREATE TABLE IF NOT EXISTS compaction_epochs (
    epoch_id INTEGER PRIMARY KEY,
    frozen_zone_a TEXT NOT NULL,
    summary_text TEXT NOT NULL DEFAULT '',
    start_seq INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    ended_at INTEGER
);

CREATE TABLE IF NOT EXISTS bot_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runtime_kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    channel_type TEXT,
    channel_id TEXT,
    prompt_tokens INTEGER DEFAULT 0,
    cached_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS reminders (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    content TEXT NOT NULL,
    schedule_type TEXT NOT NULL CHECK(schedule_type IN ('once', 'interval', 'cron')),
    schedule_spec TEXT NOT NULL,
    timezone TEXT NOT NULL DEFAULT '',
    next_run_at INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'fired', 'cancelled')),
    created_at INTEGER NOT NULL,
    last_fired_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_reminders_due
    ON reminders(status, next_run_at);

CREATE TABLE IF NOT EXISTS background_jobs (
    job_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    command TEXT NOT NULL,
    channel TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN (
        'running', 'completed', 'failed', 'cancelled', 'timed_out', 'interrupted'
    )),
    pid INTEGER,
    started_at INTEGER NOT NULL,
    finished_at INTEGER,
    exit_code INTEGER,
    output_tail TEXT NOT NULL DEFAULT '',
    cancel_reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_jobs_status
    ON background_jobs(status, started_at DESC);
"""
)


class SessionStore:
    """SQLite-backed event timeline, epoch snapshots, watermarks and audits."""

    def __init__(self, path: str | Path) -> None:
        raw_path = Path(path)
        if raw_path.suffix.lower() in {".sqlite", ".sqlite3", ".db"} or (
            raw_path.exists() and raw_path.is_file()
        ):
            self.db_path = raw_path
            self.bot_dir = raw_path.parent
        else:
            self.bot_dir = raw_path
            self.db_path = raw_path / "session.sqlite"
        self.bot_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(
            str(self.db_path),
            timeout=5.0,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.execute("PRAGMA synchronous = NORMAL")
        self._init_schema()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def _migrate_session_events_channel_types(self) -> None:
        columns = (
            "seq, epoch_id, ts, channel_type, channel_id, channel_label, "
            "external_msg_id, role, sender_type, sender_id, sender_name, "
            "content, attachments_json, tool_calls_json, tool_call_id, "
            "tool_name, visibility, was_mentioned, meta_json"
        )
        with self._conn:
            self._conn.execute(
                "DROP TABLE IF EXISTS session_events_legacy"
            )
            self._conn.execute(
                "ALTER TABLE session_events RENAME TO session_events_legacy"
            )
            self._conn.execute(SESSION_EVENTS_TABLE_SQL)
            self._conn.execute(
                f"INSERT INTO session_events ({columns}) "
                f"SELECT {columns} FROM session_events_legacy"
            )
            self._conn.execute("DROP TABLE session_events_legacy")
            self._conn.executescript(SESSION_EVENTS_INDEX_SQL)

    def _init_schema(self) -> None:
        with self._lock:
            existing = self._conn.execute(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'table' AND name = 'session_events'"
            ).fetchone()
            if (
                existing is not None
                and "'catchat_direct'" not in str(existing["sql"] or "")
            ):
                self._migrate_session_events_channel_types()
            self._conn.executescript(SCHEMA_SQL)
            columns = {
                str(row["name"])
                for row in self._conn.execute(
                    "PRAGMA table_info(compaction_epochs)"
                ).fetchall()
            }
            if "ended_at" not in columns:
                self._conn.execute(
                    "ALTER TABLE compaction_epochs ADD COLUMN ended_at INTEGER"
                )
            self._init_fts_and_backfill()
            self._conn.commit()

    @staticmethod
    def _fts_indexable(
        role: Any, visibility: Any, content: Any
    ) -> bool:
        role_text = str(role or "")
        visibility_text = str(visibility or "")
        if role_text not in {"user", "assistant"}:
            return False
        if visibility_text in {"internal", "internal_tool"}:
            return False
        return bool(str(content or "").strip())

    def _fts_row_payload(
        self,
        seq: int,
        channel_id: str,
        channel_type: str,
        sender_name: str,
        created_at: int,
        content: str,
    ) -> tuple[Any, ...] | None:
        indexed_text = tokenize_for_fts(content)
        if not indexed_text:
            return None
        return (
            int(seq),
            str(channel_id or ""),
            str(channel_type or ""),
            str(sender_name or ""),
            int(created_at),
            indexed_text,
        )

    def _init_fts_and_backfill(self) -> None:
        self._conn.execute(FTS_SCHEMA_SQL.strip().rstrip(";"))
        row = self._conn.execute(
            "SELECT MAX(event_seq) AS max_seq FROM session_events_fts"
        ).fetchone()
        max_seq = 0
        if row is not None and row["max_seq"] is not None:
            try:
                max_seq = int(row["max_seq"])
            except (TypeError, ValueError):
                max_seq = 0
        events = self._conn.execute(
            """
            SELECT seq, channel_id, channel_type, sender_name, ts, role,
                   visibility, content
            FROM session_events
            WHERE seq > ?
            ORDER BY seq ASC
            """,
            (max_seq,),
        ).fetchall()
        pending: list[tuple[Any, ...]] = []
        for event in events:
            if not self._fts_indexable(
                event["role"], event["visibility"], event["content"]
            ):
                continue
            payload = self._fts_row_payload(
                int(event["seq"]),
                str(event["channel_id"] or ""),
                str(event["channel_type"] or ""),
                str(event["sender_name"] or ""),
                int(event["ts"] or 0),
                str(event["content"] or ""),
            )
            if payload is not None:
                pending.append(payload)
        if pending:
            with self._conn:
                self._conn.executemany(
                    "INSERT INTO session_events_fts("
                    "event_seq, channel_id, channel_type, sender_name, "
                    "created_at, indexed_text"
                    ") VALUES (?, ?, ?, ?, ?, ?)",
                    pending,
                )

    def _delete_fts_rows(self, seqs: set[int]) -> None:
        if not seqs:
            return
        ordered = sorted(int(seq) for seq in seqs)
        for start in range(0, len(ordered), 400):
            chunk = ordered[start : start + 400]
            placeholders = ",".join("?" for _ in chunk)
            self._conn.execute(
                "DELETE FROM session_events_fts "
                f"WHERE event_seq IN ({placeholders})",
                chunk,
            )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._conn.commit()
            finally:
                self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    # ------------------------------------------------------------------
    # bot_state helpers
    # ------------------------------------------------------------------
    def get_state(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM bot_state WHERE key = ?", (key,)
            ).fetchone()
        return default if row is None else str(row["value"])

    def set_state(self, key: str, value: Any) -> None:
        if value is None:
            with self._lock, self._conn:
                self._conn.execute("DELETE FROM bot_state WHERE key = ?", (key,))
            return
        if isinstance(value, str):
            stored = value
        elif isinstance(value, (dict, list, tuple)):
            stored = _json_dumps(list(value) if isinstance(value, tuple) else value)
        else:
            stored = str(value)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO bot_state(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, stored),
            )

    # ------------------------------------------------------------------
    # Runtime key/value store (persistent cursors etc.)
    # ------------------------------------------------------------------
    def get_kv(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM runtime_kv WHERE key = ?",
                (str(key),),
            ).fetchone()
        return None if row is None else str(row["value"])

    def set_kv(self, key: str, value: Any) -> None:
        if isinstance(value, str):
            stored = value
        elif isinstance(value, (dict, list, tuple)):
            stored = _json_dumps(
                list(value) if isinstance(value, tuple) else value
            )
        else:
            stored = str(value)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO runtime_kv(key, value, updated_at) "
                "VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                "value = excluded.value, updated_at = excluded.updated_at",
                (str(key), stored, int(time.time() * 1000)),
            )

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------
    @staticmethod
    def _make_event(row: sqlite3.Row) -> SessionEvent:
        data = dict(row)
        data["attachments"] = _json_loads(data.get("attachments_json"), [])
        data["tool_calls"] = _json_loads(data.get("tool_calls_json"), None)
        data["meta"] = _json_loads(data.get("meta_json"), {})
        return SessionEvent(data)

    def _ensure_epoch_tx(self, ts: int) -> int:
        row = self._conn.execute(
            "SELECT value FROM bot_state WHERE key = 'current_epoch_id'"
        ).fetchone()
        if row is not None:
            try:
                epoch_id = int(row["value"])
            except (TypeError, ValueError):
                epoch_id = 0
            exists = self._conn.execute(
                "SELECT 1 FROM compaction_epochs WHERE epoch_id = ?", (epoch_id,)
            ).fetchone()
            if exists is not None:
                return epoch_id
        existing = self._conn.execute(
            "SELECT MAX(epoch_id) AS max_id FROM compaction_epochs"
        ).fetchone()
        next_id = 1 if existing is None or existing["max_id"] is None else int(existing["max_id"]) + 1
        self._conn.execute(
            "INSERT INTO compaction_epochs(epoch_id, frozen_zone_a, summary_text, start_seq, created_at) "
            "VALUES (?, '', '', 0, ?)",
            (next_id, ts),
        )
        self._conn.execute(
            "INSERT INTO bot_state(key, value) VALUES ('current_epoch_id', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(next_id),),
        )
        return next_id

    def append_event(
        self,
        channel_type: str,
        channel_id: str,
        channel_label: str,
        role: str,
        sender_type: str,
        sender_id: str,
        sender_name: str,
        content: str,
        *,
        epoch_id: int | None = None,
        ts: int | None = None,
        external_msg_id: str | None = None,
        attachments: list[dict[str, Any]] | None = None,
        attachments_json: str | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        tool_calls_json: str | None = None,
        tool_call_id: str | None = None,
        tool_name: str | None = None,
        visibility: str = "observed",
        was_mentioned: bool = False,
        meta: dict[str, Any] | None = None,
        meta_json: str | None = None,
    ) -> tuple[int, bool]:
        """Insert an event; deduplicate on ``(channel_type, channel_id, external_msg_id)``.

        Returns ``(seq, inserted)``.  A duplicate returns the original ``seq``
        and ``inserted=False``.
        """

        timestamp = _now_ms() if ts is None else int(ts)
        if attachments_json is None:
            attachments_json = _json_dumps(attachments or [])
        if tool_calls_json is None and tool_calls is not None:
            tool_calls_json = _json_dumps(tool_calls)
        if meta_json is None:
            meta_json = _json_dumps(meta or {})
        content_text = "" if content is None else str(content)
        with self._lock:
            if external_msg_id is not None:
                existing = self._conn.execute(
                    "SELECT seq FROM session_events "
                    "WHERE channel_type = ? AND channel_id = ? AND external_msg_id = ?",
                    (channel_type, channel_id, external_msg_id),
                ).fetchone()
                if existing is not None:
                    return int(existing["seq"]), False
            with self._conn:
                if epoch_id is None:
                    resolved_epoch_id = self._ensure_epoch_tx(timestamp)
                else:
                    resolved_epoch_id = int(epoch_id)
                try:
                    cursor = self._conn.execute(
                        "INSERT INTO session_events("
                        "epoch_id, ts, channel_type, channel_id, channel_label, "
                        "external_msg_id, role, sender_type, sender_id, sender_name, "
                        "content, attachments_json, tool_calls_json, tool_call_id, "
                        "tool_name, visibility, was_mentioned, meta_json"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            resolved_epoch_id,
                            timestamp,
                            channel_type,
                            channel_id,
                            channel_label,
                            external_msg_id,
                            role,
                            sender_type,
                            sender_id,
                            sender_name,
                            content_text,
                            attachments_json,
                            tool_calls_json,
                            tool_call_id,
                            tool_name,
                            visibility,
                            1 if was_mentioned else 0,
                            meta_json,
                        ),
                    )
                    seq = int(cursor.lastrowid)
                    if self._fts_indexable(
                        role, visibility, content_text
                    ):
                        payload = self._fts_row_payload(
                            seq,
                            channel_id,
                            channel_type,
                            sender_name,
                            timestamp,
                            content_text,
                        )
                        if payload is not None:
                            self._conn.execute(
                                "INSERT INTO session_events_fts("
                                "event_seq, channel_id, channel_type, "
                                "sender_name, created_at, indexed_text"
                                ") VALUES (?, ?, ?, ?, ?, ?)",
                                payload,
                            )
                except sqlite3.IntegrityError:
                    if external_msg_id is None:
                        raise
                    existing = self._conn.execute(
                        "SELECT seq FROM session_events "
                        "WHERE channel_type = ? AND channel_id = ? AND external_msg_id = ?",
                        (channel_type, channel_id, external_msg_id),
                    ).fetchone()
                    if existing is None:
                        raise
                    return int(existing["seq"]), False
            return seq, True

    def fetch_unprocessed(
        self, after_seq: int, limit: int | None = None
    ) -> list[SessionEvent]:
        query = (
            "SELECT * FROM session_events WHERE seq > ? ORDER BY seq ASC"
        )
        params: list[Any] = [int(after_seq)]
        if limit is not None:
            query += " LIMIT ?"
            params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._make_event(row) for row in rows]

    def get_event(self, seq: int) -> SessionEvent | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM session_events WHERE seq = ?", (int(seq),)
            ).fetchone()
        return None if row is None else self._make_event(row)

    def count_events(self, epoch_id: int | None = None) -> int:
        with self._lock:
            if epoch_id is None:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS count FROM session_events"
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS count FROM session_events WHERE epoch_id = ?",
                    (int(epoch_id),),
                ).fetchone()
        return int(row["count"]) if row is not None else 0

    # ------------------------------------------------------------------
    # Watermark
    # ------------------------------------------------------------------
    def get_last_processed_seq(self) -> int:
        raw = self.get_state("last_processed_seq", "0") or "0"
        try:
            return int(raw)
        except ValueError:
            return 0

    def advance_watermark(self, seq: int) -> int:
        with self._lock:
            current = self.get_last_processed_seq()
            new_value = max(current, int(seq))
            if new_value != current or self.get_state("last_processed_seq") is None:
                self.set_state("last_processed_seq", str(new_value))
            return new_value

    # ------------------------------------------------------------------
    # Epochs
    # ------------------------------------------------------------------
    @staticmethod
    def _make_epoch(row: sqlite3.Row) -> CompactionEpoch:
        return CompactionEpoch(dict(row))

    def create_epoch(
        self,
        frozen_zone_a: str,
        summary_text: str = "",
        start_seq: int = 0,
    ) -> int:
        ts = _now_ms()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT MAX(epoch_id) AS max_id FROM compaction_epochs"
            ).fetchone()
            next_id = 1 if row is None or row["max_id"] is None else int(row["max_id"]) + 1
            self._conn.execute(
                "INSERT INTO compaction_epochs("
                "epoch_id, frozen_zone_a, summary_text, start_seq, created_at"
                ") VALUES (?, ?, ?, ?, ?)",
                (next_id, frozen_zone_a, summary_text, int(start_seq), ts),
            )
            self._conn.execute(
                "INSERT INTO bot_state(key, value) VALUES ('current_epoch_id', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(next_id),),
            )
        return next_id

    def get_epoch(self, epoch_id: int) -> CompactionEpoch | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM compaction_epochs WHERE epoch_id = ?",
                (int(epoch_id),),
            ).fetchone()
        return None if row is None else self._make_epoch(row)

    def get_current_epoch(self) -> CompactionEpoch | None:
        with self._lock:
            raw = self.get_state("current_epoch_id")
            epoch_id: int | None = None
            if raw is not None:
                try:
                    epoch_id = int(raw)
                except ValueError:
                    epoch_id = None
            if epoch_id is not None:
                epoch = self.get_epoch(epoch_id)
                if epoch is not None:
                    return epoch
            row = self._conn.execute(
                "SELECT * FROM compaction_epochs ORDER BY epoch_id DESC LIMIT 1"
            ).fetchone()
        return None if row is None else self._make_epoch(row)

    def update_epoch_zone_a_if_empty(
        self, epoch_id: int, zone_a: str
    ) -> bool:
        """Backfill an accidental empty initial Zone A without touching set ones."""

        with self._lock, self._conn:
            cursor = self._conn.execute(
                "UPDATE compaction_epochs SET frozen_zone_a = ? "
                "WHERE epoch_id = ? AND frozen_zone_a = ''",
                (str(zone_a), int(epoch_id)),
            )
            return int(cursor.rowcount) > 0

    def list_epoch_events(
        self, epoch_id: int, up_to_seq: int | None = None
    ) -> list[SessionEvent]:
        query = "SELECT * FROM session_events WHERE epoch_id = ?"
        params: list[Any] = [int(epoch_id)]
        if up_to_seq is not None:
            query += " AND seq <= ?"
            params.append(int(up_to_seq))
        query += " ORDER BY seq ASC"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [self._make_event(row) for row in rows]

    def migrate_events_to_epoch(
        self,
        new_epoch_id: int,
        min_seq: int,
        *,
        old_epoch_id: int | None = None,
    ) -> int:
        with self._lock, self._conn:
            if old_epoch_id is None:
                cursor = self._conn.execute(
                    "UPDATE session_events SET epoch_id = ? WHERE seq >= ?",
                    (int(new_epoch_id), int(min_seq)),
                )
            else:
                cursor = self._conn.execute(
                    "UPDATE session_events SET epoch_id = ? "
                    "WHERE epoch_id = ? AND seq >= ?",
                    (int(new_epoch_id), int(old_epoch_id), int(min_seq)),
                )
            return int(cursor.rowcount)

    def apply_compaction(
        self,
        old_epoch_id: int,
        frozen_zone_a: str,
        summary_text: str,
        start_seq: int,
        keep_from_seq: int | None,
        *,
        prompt_tokens: int = 0,
        cached_tokens: int = 0,
        completion_tokens: int = 0,
        detail: dict[str, Any] | None = None,
    ) -> int:
        """Atomically open a new epoch, migrate the tail, clear deltas and audit."""

        ts = _now_ms()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT MAX(epoch_id) AS max_id FROM compaction_epochs"
            ).fetchone()
            new_epoch_id = (
                1 if row is None or row["max_id"] is None else int(row["max_id"]) + 1
            )
            self._conn.execute(
                "INSERT INTO compaction_epochs("
                "epoch_id, frozen_zone_a, summary_text, start_seq, created_at"
                ") VALUES (?, ?, ?, ?, ?)",
                (
                    new_epoch_id,
                    frozen_zone_a,
                    summary_text,
                    int(start_seq),
                    ts,
                ),
            )
            self._conn.execute(
                "INSERT INTO bot_state(key, value) VALUES ('current_epoch_id', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(new_epoch_id),),
            )
            if keep_from_seq is not None:
                self._conn.execute(
                    "UPDATE session_events SET epoch_id = ? "
                    "WHERE epoch_id = ? AND seq >= ?",
                    (new_epoch_id, int(old_epoch_id), int(keep_from_seq)),
                )
            self._conn.execute(
                "INSERT INTO bot_state(key, value) VALUES ('pending_zone_c_deltas', '[]') "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
            )
            audit_detail = {
                "old_epoch_id": int(old_epoch_id),
                "new_epoch_id": new_epoch_id,
                "start_seq": int(start_seq),
                "keep_from_seq": keep_from_seq,
            }
            if detail:
                audit_detail.update(detail)
            self._conn.execute(
                "INSERT INTO audit_logs("
                "ts, event_type, channel_type, channel_id, prompt_tokens, "
                "cached_tokens, completion_tokens, detail_json"
                ") VALUES (?, 'compaction', NULL, NULL, ?, ?, ?, ?)",
                (
                    ts,
                    int(prompt_tokens),
                    int(cached_tokens),
                    int(completion_tokens),
                    _json_dumps(audit_detail),
                ),
            )
        return new_epoch_id

    # ------------------------------------------------------------------
    # Zone C deltas
    # ------------------------------------------------------------------
    def soft_reset_session(
        self,
        new_frozen_zone_a: str,
        *,
        reason: str = "admin_slash_reset",
        actor_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically close the active epoch and open a clean context epoch.

        Only the session timeline/state is reset; persona/memory/skill files
        on disk are never touched by this method.
        """

        ts = _now_ms()
        with self._lock:
            current = self.get_current_epoch()
            old_epoch_id = (
                int(current["epoch_id"]) if current is not None else 0
            )
            max_row = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS max_id FROM session_events"
            ).fetchone()
            max_seq = int(max_row["max_id"]) if max_row is not None else 0
            with self._conn:
                if current is not None:
                    self._conn.execute(
                        "UPDATE compaction_epochs SET ended_at = ? "
                        "WHERE epoch_id = ? AND ended_at IS NULL",
                        (ts, old_epoch_id),
                    )
                epoch_row = self._conn.execute(
                    "SELECT COALESCE(MAX(epoch_id), 0) AS max_id "
                    "FROM compaction_epochs"
                ).fetchone()
                next_epoch_id = (
                    int(epoch_row["max_id"]) + 1
                    if epoch_row is not None
                    else 1
                )
                new_start_seq = max_seq + 1
                self._conn.execute(
                    "INSERT INTO compaction_epochs("
                    "epoch_id, frozen_zone_a, summary_text, start_seq, "
                    "created_at, ended_at"
                    ") VALUES (?, ?, '', ?, ?, NULL)",
                    (
                        next_epoch_id,
                        str(new_frozen_zone_a),
                        new_start_seq,
                        ts,
                    ),
                )
                self._conn.execute(
                    "INSERT INTO bot_state(key, value) "
                    "VALUES ('current_epoch_id', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(next_epoch_id),),
                )
                self._conn.execute(
                    "INSERT INTO bot_state(key, value) "
                    "VALUES ('last_processed_seq', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(max_seq),),
                )
                self._conn.execute(
                    "INSERT INTO bot_state(key, value) "
                    "VALUES ('pending_zone_c_deltas', '[]') "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
                )
                audit_detail: dict[str, Any] = {
                    "reason": str(reason),
                    "previous_epoch": old_epoch_id,
                    "new_epoch": next_epoch_id,
                    "cleared_events_watermark": max_seq,
                    "start_seq": new_start_seq,
                }
                if actor_meta:
                    audit_detail["actor_meta"] = actor_meta
                self._conn.execute(
                    "INSERT INTO audit_logs("
                    "ts, event_type, channel_type, channel_id, "
                    "prompt_tokens, cached_tokens, completion_tokens, "
                    "detail_json"
                    ") VALUES (?, 'session_reset', NULL, NULL, 0, 0, 0, ?)",
                    (ts, _json_dumps(audit_detail)),
                )
        return {
            "previousEpoch": old_epoch_id,
            "newEpoch": next_epoch_id,
            "clearedEventsWatermark": max_seq,
        }

    def add_zone_c_delta(self, delta: Any) -> list[Any]:
        with self._lock:
            deltas = self.get_zone_c_deltas()
            deltas.append(delta)
            self.set_state("pending_zone_c_deltas", deltas)
            return deltas

    def get_zone_c_deltas(self) -> list[Any]:
        raw = self.get_state("pending_zone_c_deltas")
        if not raw:
            return []
        parsed = _json_loads(raw, [])
        return parsed if isinstance(parsed, list) else []

    def clear_zone_c_deltas(self) -> None:
        self.set_state("pending_zone_c_deltas", [])

    # ------------------------------------------------------------------
    # Reminders
    # ------------------------------------------------------------------
    def create_reminder(
        self,
        channel: str,
        channel_id: str,
        content: str,
        schedule_type: str,
        schedule_spec: str,
        next_run_at: int,
        *,
        timezone: str = "",
        status: str = "active",
        reminder_id: str | None = None,
    ) -> Reminder:
        if schedule_type not in {"once", "interval", "cron"}:
            raise ValueError(f"invalid schedule_type: {schedule_type}")
        rid = reminder_id or uuid.uuid4().hex
        ts = _now_ms()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO reminders("
                "id, channel, channel_id, content, schedule_type, schedule_spec, "
                "timezone, next_run_at, status, created_at, last_fired_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                (
                    rid,
                    str(channel),
                    str(channel_id),
                    str(content),
                    str(schedule_type),
                    str(schedule_spec),
                    str(timezone or ""),
                    int(next_run_at),
                    str(status),
                    ts,
                ),
            )
        row = self.get_reminder(rid)
        assert row is not None
        return row

    def get_reminder(self, reminder_id: str) -> Reminder | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM reminders WHERE id = ?", (str(reminder_id),)
            ).fetchone()
        return None if row is None else Reminder(dict(row))

    def list_reminders(
        self, include_inactive: bool = False
    ) -> list[Reminder]:
        query = "SELECT * FROM reminders"
        if not include_inactive:
            query += " WHERE status = 'active'"
        query += " ORDER BY created_at ASC, id ASC"
        with self._lock:
            rows = self._conn.execute(query).fetchall()
        return [Reminder(dict(row)) for row in rows]

    def list_due_reminders(self, now_ms: int) -> list[Reminder]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM reminders "
                "WHERE status = 'active' AND next_run_at <= ? "
                "ORDER BY next_run_at ASC, id ASC",
                (int(now_ms),),
            ).fetchall()
        return [Reminder(dict(row)) for row in rows]

    def update_reminder_after_fire(
        self,
        reminder_id: str,
        *,
        status: str,
        next_run_at: int | None,
        last_fired_at: int | None,
    ) -> Reminder | None:
        existing = self.get_reminder(reminder_id)
        if existing is None:
            return None
        final_next = (
            int(existing["next_run_at"])
            if next_run_at is None
            else int(next_run_at)
        )
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE reminders SET status = ?, next_run_at = ?, "
                "last_fired_at = ? WHERE id = ?",
                (
                    str(status),
                    final_next,
                    None if last_fired_at is None else int(last_fired_at),
                    str(reminder_id),
                ),
            )
        return self.get_reminder(reminder_id)

    def cancel_reminder(self, reminder_id: str) -> Reminder | None:
        existing = self.get_reminder(reminder_id)
        if existing is None:
            return None
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE reminders SET status = 'cancelled' "
                "WHERE id = ? AND status = 'active'",
                (str(reminder_id),),
            )
        return self.get_reminder(reminder_id)

    # ------------------------------------------------------------------
    # Background jobs
    # ------------------------------------------------------------------
    def create_background_job(
        self,
        job_id: str | None = None,
        title: str = "",
        command: str = "",
        channel: str = "",
        channel_id: str = "",
        pid: int | None = None,
        status: str = "running",
        started_at: int | None = None,
    ) -> BackgroundJob:
        jid = job_id or f"job_{uuid.uuid4().hex[:12]}"
        ts = _now_ms() if started_at is None else int(started_at)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO background_jobs("
                "job_id, title, command, channel, channel_id, status, pid, "
                "started_at, finished_at, exit_code, output_tail, cancel_reason"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, '', '')",
                (
                    jid,
                    str(title),
                    str(command),
                    str(channel),
                    str(channel_id),
                    str(status),
                    None if pid is None else int(pid),
                    ts,
                ),
            )
        row = self.get_background_job(jid)
        assert row is not None
        return row

    def get_background_job(self, job_id: str) -> BackgroundJob | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM background_jobs WHERE job_id = ?",
                (str(job_id),),
            ).fetchone()
        return None if row is None else BackgroundJob(dict(row))

    def list_background_jobs(
        self, include_finished: bool = False, limit: int = 20
    ) -> list[BackgroundJob]:
        query = "SELECT * FROM background_jobs"
        if not include_finished:
            query += " WHERE status = 'running'"
        query += " ORDER BY started_at DESC, job_id DESC LIMIT ?"
        with self._lock:
            rows = self._conn.execute(
                query, (max(1, int(limit)),)
            ).fetchall()
        return [BackgroundJob(dict(row)) for row in rows]

    def update_background_job(
        self,
        job_id: str,
        status: Any = _UNSET,
        pid: Any = _UNSET,
        finished_at: Any = _UNSET,
        exit_code: Any = _UNSET,
        output_tail: Any = _UNSET,
        cancel_reason: Any = _UNSET,
        title: Any = _UNSET,
        command: Any = _UNSET,
        **extra: Any,
    ) -> BackgroundJob | None:
        allowed = {
            "status",
            "pid",
            "finished_at",
            "exit_code",
            "output_tail",
            "cancel_reason",
            "title",
            "command",
        }
        fields = {
            "status": status,
            "pid": pid,
            "finished_at": finished_at,
            "exit_code": exit_code,
            "output_tail": output_tail,
            "cancel_reason": cancel_reason,
            "title": title,
            "command": command,
        }
        for key, value in extra.items():
            if key in allowed:
                fields[key] = value
        assignments: list[str] = []
        values: list[Any] = []
        for key in (
            "status",
            "pid",
            "finished_at",
            "exit_code",
            "output_tail",
            "cancel_reason",
            "title",
            "command",
        ):
            value = fields[key]
            if value is _UNSET:
                continue
            assignments.append(f"{key} = ?")
            values.append(value)
        if not assignments:
            return self.get_background_job(job_id)
        values.append(str(job_id))
        with self._lock, self._conn:
            cursor = self._conn.execute(
                f"UPDATE background_jobs SET {', '.join(assignments)} "
                "WHERE job_id = ?",
                values,
            )
            if cursor.rowcount == 0:
                return None
        return self.get_background_job(job_id)

    def mark_stale_running_jobs_interrupted(self) -> int:
        ts = _now_ms()
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "UPDATE background_jobs SET status = 'interrupted', "
                "finished_at = ? WHERE status = 'running'",
                (ts,),
            )
            return int(cursor.rowcount)

    # ------------------------------------------------------------------
    # Turns
    # ------------------------------------------------------------------
    def increment_turns(self) -> int:
        with self._lock:
            raw = self.get_state("total_turns", "0") or "0"
            try:
                current = int(raw)
            except ValueError:
                current = 0
            new_value = current + 1
            self.set_state("total_turns", str(new_value))
            return new_value

    # ------------------------------------------------------------------
    # Audits and cache stats
    # ------------------------------------------------------------------
    def record_audit(
        self,
        event_type: str,
        channel_type: str | None = None,
        channel_id: str | None = None,
        *,
        prompt_tokens: int = 0,
        cached_tokens: int = 0,
        completion_tokens: int = 0,
        detail: Any = None,
        detail_json: str | None = None,
    ) -> int:
        if detail_json is None:
            detail_json = _json_dumps(detail if detail is not None else {})
        ts = _now_ms()
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "INSERT INTO audit_logs("
                "ts, event_type, channel_type, channel_id, prompt_tokens, "
                "cached_tokens, completion_tokens, detail_json"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ts,
                    event_type,
                    channel_type,
                    channel_id,
                    int(prompt_tokens or 0),
                    int(cached_tokens or 0),
                    int(completion_tokens or 0),
                    detail_json,
                ),
            )
            return int(cursor.lastrowid)

    def list_audit_logs(
        self, event_type: str | None = None, limit: int = 100
    ) -> list[AuditLog]:
        query = "SELECT * FROM audit_logs"
        params: list[Any] = []
        if event_type is not None:
            query += " WHERE event_type = ?"
            params.append(event_type)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        logs: list[AuditLog] = []
        for row in rows:
            data = dict(row)
            data["detail"] = _json_loads(data.get("detail_json"), {})
            logs.append(AuditLog(data))
        return logs

    def get_cache_hit_stats(self, last_n: int = 20) -> dict[str, Any]:
        limit = max(1, int(last_n))
        with self._lock:
            rows = self._conn.execute(
                "SELECT prompt_tokens, cached_tokens, completion_tokens "
                "FROM audit_logs WHERE event_type = 'llm_call' AND prompt_tokens > 0 "
                "ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        ordered = list(reversed(rows))
        prompt_total = sum(int(r["prompt_tokens"] or 0) for r in ordered)
        cached_total = sum(int(r["cached_tokens"] or 0) for r in ordered)
        completion_total = sum(int(r["completion_tokens"] or 0) for r in ordered)
        hit_rate = (cached_total / prompt_total) if prompt_total > 0 else 0.0
        samples = [
            {
                "prompt_tokens": int(r["prompt_tokens"] or 0),
                "cached_tokens": int(r["cached_tokens"] or 0),
                "completion_tokens": int(r["completion_tokens"] or 0),
                "hit_rate": (
                    int(r["cached_tokens"] or 0) / int(r["prompt_tokens"])
                    if int(r["prompt_tokens"] or 0) > 0
                    else 0.0
                ),
            }
            for r in ordered
        ]
        return {
            "samples": len(ordered),
            "n": len(ordered),
            "prompt_tokens": prompt_total,
            "cached_tokens": cached_total,
            "completion_tokens": completion_total,
            "hit_rate": hit_rate,
            "cache_hit_rate": hit_rate,
            "avg_hit_rate": hit_rate,
            "average_hit_rate": hit_rate,
            "avg_cache_hit_rate": hit_rate,
            "weighted_hit_rate": hit_rate,
            "calls": len(ordered),
            "recent": samples,
        }

    def get_recent_channel_events(
        self, channel_type: str, channel_id: str, limit: int = 12
    ) -> list[SessionEvent]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM session_events "
                "WHERE channel_type = ? AND channel_id = ? "
                "ORDER BY seq DESC LIMIT ?",
                (channel_type, channel_id, int(limit)),
            ).fetchall()
        return [self._make_event(row) for row in reversed(rows)]

    # ------------------------------------------------------------------
    # Full-text history search (Layer 2)
    # ------------------------------------------------------------------
    def resolve_channel_id(self, alias: str) -> str:
        key = str(alias or "").strip()
        if not key:
            return ""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT channel_id FROM session_events
                WHERE channel_id = ? OR channel_label = ?
                ORDER BY seq DESC LIMIT 1
                """,
                (key, key),
            ).fetchone()
            if row is None:
                row = self._conn.execute(
                    """
                    SELECT channel_id FROM session_events
                    WHERE channel_label LIKE ? ESCAPE '\\'
                    ORDER BY seq DESC LIMIT 1
                    """,
                    (f"%{key}%",),
                ).fetchone()
        return str(row["channel_id"]) if row is not None else key

    def _history_context(
        self, row: Mapping[str, Any], direction: str
    ) -> dict[str, Any] | None:
        seq = int(row["seq"])
        operator = "<" if direction == "before" else ">"
        order = "DESC" if direction == "before" else "ASC"
        with self._lock:
            context = self._conn.execute(
                "SELECT * FROM session_events "
                "WHERE channel_type = ? AND channel_id = ? AND seq "
                f"{operator} ? ORDER BY seq {order} LIMIT 1",
                (
                    str(row["channel_type"] or ""),
                    str(row["channel_id"] or ""),
                    seq,
                ),
            ).fetchone()
        if context is None:
            return None
        content = str(context["content"] or "")
        if len(content) > 240:
            content = content[:239] + "…"
        return {
            "seq": int(context["seq"]),
            "ts": int(context["ts"] or 0),
            "role": str(context["role"] or ""),
            "sender_name": str(context["sender_name"] or ""),
            "content": content,
        }

    def search_history(
        self,
        query: str,
        *,
        channel_id: str | None = None,
        days: int | None = None,
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        fts_query = build_fts_query(query)
        if not fts_query:
            return []
        try:
            limit_value = int(limit)
        except (TypeError, ValueError):
            limit_value = 8
        limit_value = max(1, min(15, limit_value))
        now_ms = int(time.time() * 1000)
        cutoff: int | None = None
        if days is not None:
            try:
                days_value = int(days)
            except (TypeError, ValueError):
                days_value = 0
            if days_value <= 0:
                return []
            cutoff = now_ms - days_value * 86_400_000
        sql = """
            SELECT e.*, f.rank AS bm25_rank
            FROM (
                SELECT event_seq, bm25(session_events_fts) AS rank
                FROM session_events_fts
                WHERE session_events_fts MATCH ?
            ) AS f
            JOIN session_events AS e ON e.seq = f.event_seq
            WHERE 1 = 1
        """
        params: list[Any] = [fts_query]
        if channel_id:
            sql += " AND e.channel_id = ?"
            params.append(str(channel_id))
        if cutoff is not None:
            sql += " AND e.ts >= ?"
            params.append(cutoff)
        sql += " ORDER BY f.rank ASC, e.ts DESC LIMIT ?"
        params.append(max(64, limit_value * 8))
        with self._lock:
            try:
                rows = self._conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                return []
        scored: list[tuple[float, int, dict[str, Any]]] = []
        for row in rows:
            item = dict(row)
            raw_rank = item.get("bm25_rank")
            try:
                rank = float(raw_rank or 0.0)
            except (TypeError, ValueError):
                rank = 0.0
            relevance = -rank if rank < 0 else rank
            ts = int(item.get("ts") or 0)
            age_days = max(0.0, (now_ms - ts) / 86_400_000.0)
            recency = 1.0 / (1.0 + age_days / 30.0)
            score = relevance + 0.05 * recency
            scored.append((score, ts, item))
        scored.sort(
            key=lambda entry: (
                -entry[0],
                -entry[1],
                int(entry[2].get("seq") or 0),
            )
        )
        results: list[dict[str, Any]] = []
        for score, ts, item in scored[:limit_value]:
            content = str(item.get("content") or "")
            excerpt = (
                content if len(content) <= 240 else content[:239] + "…"
            )
            seq = int(item.get("seq") or 0)
            channel_type = str(item.get("channel_type") or "")
            channel_val = str(item.get("channel_id") or "")
            context_before = self._history_context(item, "before")
            context_after = self._history_context(item, "after")
            results.append(
                SessionEvent(
                    {
                        "seq": seq,
                        "event_seq": seq,
                        "ts": ts,
                        "created_at": ts,
                        "channel_type": channel_type,
                        "channel_id": channel_val,
                        "channel_label": str(
                            item.get("channel_label") or channel_val
                        ),
                        "role": str(item.get("role") or ""),
                        "sender_type": str(
                            item.get("sender_type") or ""
                        ),
                        "sender_id": str(item.get("sender_id") or ""),
                        "sender_name": str(
                            item.get("sender_name") or ""
                        ),
                        "content": content,
                        "text": content,
                        "excerpt": excerpt,
                        "score": round(score, 6),
                        "context_before": context_before,
                        "context_after": context_after,
                    }
                )
            )
        return results

    # ------------------------------------------------------------------
    # Recalled message purging
    # ------------------------------------------------------------------
    @staticmethod
    def _tool_calls_of_row(row: dict[str, Any]) -> list[dict[str, Any]]:
        raw = row.get("tool_calls")
        if raw is None:
            raw = _json_loads(row.get("tool_calls_json"), None)
        if isinstance(raw, str):
            raw = _json_loads(raw, None)
        if not isinstance(raw, list):
            return []
        return [dict(item) for item in raw if isinstance(item, Mapping)]

    def purge_message(self, message_id: str) -> dict[str, int]:
        target_id = str(message_id or "").strip()
        if not target_id:
            return {
                "events_deleted": 0,
                "audits_deleted": 0,
                "jobs_deleted": 0,
            }
        generating_tools = {"send_reply", "send_to_channel", "send_card"}
        target_boundary = (
            r"(?<![A-Za-z0-9_-])"
            + re.escape(target_id)
            + r"(?![A-Za-z0-9_-])"
        ) if target_id else ""
        with self._lock:
            rows: list[dict[str, Any]] = [
                dict(row)
                for row in self._conn.execute(
                    "SELECT * FROM session_events ORDER BY seq ASC"
                ).fetchall()
            ]
            for row in rows:
                row["meta"] = _json_loads(row.get("meta_json"), {}) or {}
                row["tool_calls"] = _json_loads(
                    row.get("tool_calls_json"), None
                )
            by_seq = {int(row["seq"]): row for row in rows}
            delete_seqs: set[int] = set()
            affected_channels: set[tuple[str, str]] = set()

            def channel_of(row: Mapping[str, Any]) -> tuple[str, str]:
                return (
                    str(row.get("channel_type") or ""),
                    str(row.get("channel_id") or ""),
                )

            def mark(seq: int) -> None:
                seq_int = int(seq)
                delete_seqs.add(seq_int)
                row = by_seq.get(seq_int)
                if row is not None:
                    affected_channels.add(channel_of(row))

            def tool_calls_of(row: Mapping[str, Any]) -> list[dict[str, Any]]:
                raw = row.get("tool_calls")
                if raw is None:
                    raw = _json_loads(row.get("tool_calls_json"), None)
                if isinstance(raw, str):
                    raw = _json_loads(raw, None)
                if not isinstance(raw, list):
                    return []
                return [dict(item) for item in raw if isinstance(item, Mapping)]

            def tool_names_of(row: Mapping[str, Any]) -> set[str]:
                names: set[str] = set()
                for call in tool_calls_of(row):
                    function = call.get("function")
                    name = (
                        function.get("name")
                        if isinstance(function, Mapping)
                        else call.get("name")
                    )
                    if name:
                        names.add(str(name))
                return names

            def tool_call_ids_of(row: Mapping[str, Any]) -> set[str]:
                return {
                    str(call.get("id"))
                    for call in tool_calls_of(row)
                    if call.get("id")
                }

            def is_generating_call(row: Mapping[str, Any]) -> bool:
                return str(row.get("role") or "") == "assistant" and bool(
                    tool_names_of(row) & generating_tools
                )

            def text_mentions_target(text: Any) -> bool:
                if not target_id:
                    return False
                value = str(text or "")
                if not value.strip():
                    return False
                if value.strip() == target_id:
                    return True
                return re.search(target_boundary, value) is not None

            def meta_mentions_target(value: Any) -> bool:
                if isinstance(value, Mapping):
                    return any(
                        meta_mentions_target(item)
                        for item in value.values()
                    )
                if isinstance(value, (list, tuple, set)):
                    return any(meta_mentions_target(item) for item in value)
                if isinstance(value, str):
                    return text_mentions_target(value)
                return False

            def references_target(row: Mapping[str, Any]) -> bool:
                if meta_mentions_target(
                    row.get("meta") if isinstance(row.get("meta"), Mapping) else {}
                ):
                    return True
                if text_mentions_target(row.get("content")):
                    return True
                raw_calls = row.get("tool_calls_json")
                return bool(
                    raw_calls is not None
                    and text_mentions_target(raw_calls)
                )

            def previous_boundary_seq(
                channel: tuple[str, str], before_seq: int
            ) -> int:
                boundary = 0
                for candidate in rows:
                    if channel_of(candidate) != channel:
                        continue
                    cseq = int(candidate["seq"])
                    if cseq >= before_seq:
                        continue
                    if (
                        str(candidate.get("role") or "") == "user"
                        or str(candidate.get("visibility") or "") == "self_sent"
                    ):
                        boundary = max(boundary, cseq)
                return boundary

            def find_preceding_send_call(
                target_row: Mapping[str, Any],
            ) -> dict[str, Any] | None:
                channel = channel_of(target_row)
                target_seq = int(target_row["seq"])
                boundary = previous_boundary_seq(channel, target_seq)
                chosen: dict[str, Any] | None = None
                for candidate in rows:
                    if channel_of(candidate) != channel:
                        continue
                    cseq = int(candidate["seq"])
                    if not (boundary < cseq < target_seq):
                        continue
                    if is_generating_call(candidate):
                        chosen = candidate
                return chosen

            def mark_tool_results_and_links(channel: tuple[str, str]) -> None:
                changed = True
                while changed:
                    changed = False
                    call_ids: set[str] = set()
                    for candidate in rows:
                        if channel_of(candidate) != channel:
                            continue
                        if int(candidate["seq"]) not in delete_seqs:
                            continue
                        if str(candidate.get("role") or "") == "assistant":
                            call_ids.update(tool_call_ids_of(candidate))
                    if not call_ids:
                        break
                    for candidate in rows:
                        if channel_of(candidate) != channel:
                            continue
                        seq = int(candidate["seq"])
                        if seq in delete_seqs:
                            continue
                        if (
                            str(candidate.get("role") or "") == "tool"
                            and str(candidate.get("tool_call_id") or "")
                            in call_ids
                        ):
                            mark(seq)
                            changed = True

            def mark_generated_self_sent(channel: tuple[str, str]) -> None:
                for candidate in rows:
                    if channel_of(candidate) != channel:
                        continue
                    if int(candidate["seq"]) not in delete_seqs:
                        continue
                    if not is_generating_call(candidate):
                        continue
                    call_seq = int(candidate["seq"])
                    for later in rows:
                        if channel_of(later) != channel:
                            continue
                        later_seq = int(later["seq"])
                        if later_seq <= call_seq:
                            continue
                        if str(later.get("role") or "") == "user":
                            break
                        if (
                            str(later.get("visibility") or "") == "self_sent"
                        ):
                            mark(later_seq)
                            break

            def mark_chain_from_anchor(
                anchor: Mapping[str, Any],
                channel: tuple[str, str],
            ) -> None:
                anchor_seq = int(anchor["seq"])
                mark(anchor_seq)
                for previous in reversed(rows):
                    if channel_of(previous) != channel:
                        continue
                    pseq = int(previous["seq"])
                    if pseq >= anchor_seq:
                        continue
                    role = str(previous.get("role") or "")
                    visibility = str(previous.get("visibility") or "")
                    if role == "user" or visibility == "self_sent":
                        break
                    if role in {"assistant", "tool"}:
                        mark(pseq)
                        continue
                    break
                mark_tool_results_and_links(channel)
                mark_generated_self_sent(channel)

            def anchor_for_row(
                row: Mapping[str, Any], channel: tuple[str, str]
            ) -> Mapping[str, Any]:
                if str(row.get("role") or "") != "tool":
                    return row
                tid = str(row.get("tool_call_id") or "")
                row_seq = int(row["seq"])
                matching: list[dict[str, Any]] = []
                if tid:
                    for candidate in rows:
                        if channel_of(candidate) != channel:
                            continue
                        if int(candidate["seq"]) >= row_seq:
                            continue
                        if str(candidate.get("role") or "") != "assistant":
                            continue
                        if tid in tool_call_ids_of(candidate):
                            matching.append(candidate)
                if matching:
                    return matching[-1]
                for candidate in reversed(rows):
                    if channel_of(candidate) != channel:
                        continue
                    if int(candidate["seq"]) < row_seq and str(
                        candidate.get("role") or ""
                    ) == "assistant":
                        return candidate
                return row

            def mark_reference_turn(row: Mapping[str, Any]) -> None:
                channel = channel_of(row)
                row_seq = int(row["seq"])
                if (
                    str(row.get("visibility") or "") == "self_sent"
                ):
                    mark(row_seq)
                    send_call = find_preceding_send_call(row)
                    if send_call is not None:
                        mark_chain_from_anchor(send_call, channel)
                    else:
                        mark_chain_from_anchor(row, channel)
                    mark_tool_results_and_links(channel)
                    mark_generated_self_sent(channel)
                    return
                anchor = anchor_for_row(row, channel)
                mark_chain_from_anchor(anchor, channel)
                mark(row_seq)
                next_user_seq: int | None = None
                for candidate in rows:
                    if channel_of(candidate) != channel:
                        continue
                    cseq = int(candidate["seq"])
                    if cseq <= row_seq:
                        continue
                    if str(candidate.get("role") or "") == "user":
                        next_user_seq = cseq
                        break
                for candidate in rows:
                    if channel_of(candidate) != channel:
                        continue
                    cseq = int(candidate["seq"])
                    if cseq <= row_seq:
                        continue
                    if next_user_seq is not None and cseq >= next_user_seq:
                        break
                    if is_generating_call(candidate):
                        mark_chain_from_anchor(candidate, channel)
                mark_tool_results_and_links(channel)
                mark_generated_self_sent(channel)

            # 1) Recalled user message: keep the original immediate
            # same-channel assistant/tool cleanup, then keep scanning later
            # events for explicit references (meta/content) to target_id, e.g.
            # a Bot reply_to after another user interjected in a group.
            for target in rows:
                if (
                    str(target.get("role") or "") != "user"
                    or str(target.get("external_msg_id") or "") != target_id
                ):
                    continue
                mark(int(target["seq"]))
                channel = channel_of(target)
                target_seq = int(target["seq"])
                for row in rows:
                    if int(row["seq"]) <= target_seq:
                        continue
                    if channel_of(row) != channel:
                        continue
                    role = str(row.get("role") or "")
                    if role == "user":
                        break
                    if role in {"assistant", "tool"}:
                        mark(int(row["seq"]))
                referenced_rows = [
                    row
                    for row in rows
                    if int(row["seq"]) > target_seq
                    and channel_of(row) == channel
                    and str(row.get("role") or "") in {"assistant", "tool"}
                    and references_target(row)
                ]
                for referenced in referenced_rows:
                    mark_reference_turn(referenced)

            # 2) Recalled Bot self_sent message: remove the self_sent event and
            # backtrack the ENTIRE continuous assistant/tool turn that produced
            # it (including web_search/fetch_url/recall_history and send_card).
            self_sent_targets: list[dict[str, Any]] = []
            for row in rows:
                if str(row.get("role") or "") != "assistant":
                    continue
                meta = row.get("meta") if isinstance(row.get("meta"), Mapping) else {}
                meta_sent = (
                    str(meta.get("sent_message_id") or "") == target_id
                )
                external_match = (
                    str(row.get("external_msg_id") or "") == target_id
                )
                visibility = str(row.get("visibility") or "")
                if (
                    (visibility == "self_sent" and external_match)
                    or meta_sent
                ):
                    self_sent_targets.append(row)
            for target in self_sent_targets:
                channel = channel_of(target)
                target_seq = int(target["seq"])
                mark(target_seq)
                send_call = find_preceding_send_call(target)
                if send_call is not None:
                    mark_chain_from_anchor(send_call, channel)
                else:
                    mark_chain_from_anchor(target, channel)
                mark_tool_results_and_links(channel)
                mark_generated_self_sent(channel)

            # 3) Remove historical placeholder markers for the same message.
            for row in rows:
                if int(row["seq"]) in delete_seqs:
                    continue
                if str(row.get("content") or "").strip() != "[消息已撤回]":
                    continue
                meta = row.get("meta") if isinstance(row.get("meta"), Mapping) else {}
                external = str(row.get("external_msg_id") or "")
                if (
                    external in {target_id, f"deleted:{target_id}"}
                    or str(meta.get("message_id") or "") == target_id
                ):
                    mark(int(row["seq"]))

            # 4) Clean orphan tool_calls / tool rows remaining after deletion.
            changed = True
            while changed:
                changed = False
                remaining = [
                    row
                    for row in rows
                    if int(row["seq"]) not in delete_seqs
                ]
                by_channel: dict[tuple[str, str], list[dict[str, Any]]] = {}
                for row in remaining:
                    key = channel_of(row)
                    if key not in affected_channels:
                        continue
                    by_channel.setdefault(key, []).append(row)
                orphan_seqs: set[int] = set()
                for events in by_channel.values():
                    pending_assistant: int | None = None
                    pending_ids: set[str] = set()
                    matched_tools: dict[str, int] = {}
                    for row in events:
                        seq = int(row["seq"])
                        role = str(row.get("role") or "")
                        calls = tool_calls_of(row)
                        if role == "assistant" and calls:
                            if pending_assistant is not None and pending_ids:
                                orphan_seqs.add(pending_assistant)
                                orphan_seqs.update(matched_tools.values())
                            pending_ids = {
                                str(call.get("id"))
                                for call in calls
                                if call.get("id")
                            }
                            pending_assistant = seq
                            matched_tools = {}
                        elif role == "tool":
                            tid = str(row.get("tool_call_id") or "")
                            if (
                                pending_assistant is not None
                                and tid in pending_ids
                            ):
                                pending_ids.remove(tid)
                                matched_tools[tid] = seq
                            else:
                                orphan_seqs.add(seq)
                    if pending_assistant is not None and pending_ids:
                        orphan_seqs.add(pending_assistant)
                        orphan_seqs.update(matched_tools.values())
                if orphan_seqs:
                    delete_seqs.update(orphan_seqs)
                    changed = True

            # Compute channel time windows from all actually deleted events.
            windows: dict[tuple[str, str], list[int]] = {}
            for seq in delete_seqs:
                row = by_seq.get(int(seq))
                if row is None:
                    continue
                windows.setdefault(channel_of(row), []).append(
                    int(row.get("ts") or 0)
                )

            audits_deleted = 0
            jobs_deleted = 0
            events_deleted = 0
            with self._conn:
                for channel, timestamps in windows.items():
                    if not timestamps:
                        continue
                    lower = min(timestamps) - 1000
                    upper = max(timestamps)
                    cur = self._conn.execute(
                        "DELETE FROM audit_logs WHERE channel_type = ? "
                        "AND channel_id = ? AND ts >= ? AND ts <= ?",
                        (channel[0], channel[1], lower, upper),
                    )
                    audits_deleted += int(cur.rowcount or 0)
                    cur = self._conn.execute(
                        "DELETE FROM background_jobs WHERE channel = ? "
                        "AND channel_id = ? AND status != 'running' AND "
                        "((started_at BETWEEN ? AND ?) OR "
                        "(finished_at BETWEEN ? AND ?))",
                        (
                            channel[0],
                            channel[1],
                            lower,
                            upper,
                            lower,
                            upper,
                        ),
                    )
                    jobs_deleted += int(cur.rowcount or 0)
                # Explicitly purge audit rows for this channel (or global
                # rows without a channel) whose detail references target_id,
                # even when timestamps fall outside the channel window.
                if affected_channels:
                    conditions = []
                    params: list[Any] = [target_id]
                    for channel in sorted(affected_channels):
                        conditions.append(
                            "(channel_type = ? AND channel_id = ?)"
                        )
                        params.extend([channel[0], channel[1]])
                    scope = (
                        "((channel_type IS NULL OR channel_type = '') "
                        "OR (channel_id IS NULL OR channel_id = '') OR "
                        + " OR ".join(conditions)
                        + ")"
                    )
                    cur = self._conn.execute(
                        "DELETE FROM audit_logs "
                        "WHERE instr(COALESCE(detail_json, ''), ?) > 0 "
                        f"AND {scope}",
                        params,
                    )
                    audits_deleted += int(cur.rowcount or 0)
                for seq in sorted(delete_seqs):
                    cur = self._conn.execute(
                        "DELETE FROM session_events WHERE seq = ?",
                        (int(seq),),
                    )
                    events_deleted += int(cur.rowcount or 0)
                self._delete_fts_rows(delete_seqs)
            return {
                "events_deleted": events_deleted,
                "audits_deleted": audits_deleted,
                "jobs_deleted": jobs_deleted,
            }

__all__ = [
    "FTS_SCHEMA_SQL",
    "SCHEMA_SQL",
    "SESSION_EVENTS_INDEX_SQL",
    "SESSION_EVENTS_TABLE_SQL",
    "AuditLog",
    "BackgroundJob",
    "CompactionEpoch",
    "Reminder",
    "SessionEvent",
    "SessionFileLock",
    "SessionLockError",
    "SessionStore",
]
