"""SQLite (WAL) repository for the ClawChat chat server."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from .auth import generate_bot_token, hash_bot_token, hash_password
from .config import ServerConfig

UNSET = object()

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    bio TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('admin', 'user')),
    avatar_upload_id TEXT,
    timezone TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS bots (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    bio TEXT NOT NULL DEFAULT '',
    token_hash TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    avatar_upload_id TEXT,
    profile_source TEXT NOT NULL DEFAULT 'config',
    bio_source TEXT NOT NULL DEFAULT 'config',
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL CHECK(type IN ('direct', 'group')),
    title TEXT,
    direct_key TEXT UNIQUE,
    avatar_upload_id TEXT,
    created_by TEXT NOT NULL REFERENCES users(id),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS conversation_members (
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    member_type TEXT NOT NULL CHECK(member_type IN ('user', 'bot')),
    member_id TEXT NOT NULL,
    member_role TEXT NOT NULL DEFAULT 'member' CHECK(member_role IN ('owner', 'admin', 'member')),
    joined_at INTEGER NOT NULL,
    PRIMARY KEY (conversation_id, member_type, member_id)
);
CREATE INDEX IF NOT EXISTS idx_conv_members_lookup
    ON conversation_members(member_type, member_id);

CREATE TABLE IF NOT EXISTS group_settings (
    conversation_id TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
    autonomy_enabled INTEGER NOT NULL DEFAULT 1,
    emergency_max_bot_streak INTEGER NOT NULL DEFAULT 15,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS uploads (
    id TEXT PRIMARY KEY,
    owner_type TEXT NOT NULL CHECK(owner_type IN ('user', 'bot')),
    owner_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('image', 'file', 'audio')),
    filename TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    width INTEGER,
    height INTEGER,
    storage_name TEXT NOT NULL UNIQUE,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    sender_type TEXT NOT NULL CHECK(sender_type IN ('user', 'bot')),
    sender_id TEXT NOT NULL,
    message_type TEXT NOT NULL CHECK(message_type IN ('text', 'image', 'file', 'audio')),
    text TEXT,
    upload_id TEXT REFERENCES uploads(id),
    reply_to_id TEXT REFERENCES messages(id),
    mentioned_bot_ids TEXT NOT NULL DEFAULT '[]',
    client_nonce TEXT,
    deleted_at INTEGER,
    deleted_by_type TEXT,
    deleted_by_id TEXT,
    created_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_nonce
    ON messages(sender_type, sender_id, client_nonce)
    WHERE client_nonce IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_messages_cursor
    ON messages(conversation_id, created_at, id);

CREATE TABLE IF NOT EXISTS feed_posts (
    id TEXT PRIMARY KEY,
    author_type TEXT NOT NULL CHECK(author_type IN ('user', 'bot')),
    author_id TEXT NOT NULL,
    content TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '[]',
    upload_ids TEXT NOT NULL DEFAULT '[]',
    like_count INTEGER NOT NULL DEFAULT 0,
    reply_count INTEGER NOT NULL DEFAULT 0,
    last_reply_at INTEGER,
    deleted_at INTEGER,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feed_posts_timeline
    ON feed_posts(created_at DESC, id DESC)
    WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS feed_likes (
    post_id TEXT NOT NULL REFERENCES feed_posts(id) ON DELETE CASCADE,
    actor_type TEXT NOT NULL CHECK(actor_type IN ('user', 'bot')),
    actor_id TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (post_id, actor_type, actor_id)
);

CREATE TABLE IF NOT EXISTS feed_replies (
    id TEXT PRIMARY KEY,
    post_id TEXT NOT NULL REFERENCES feed_posts(id) ON DELETE CASCADE,
    author_type TEXT NOT NULL CHECK(author_type IN ('user', 'bot')),
    author_id TEXT NOT NULL,
    parent_reply_id TEXT REFERENCES feed_replies(id),
    content TEXT NOT NULL,
    upload_ids TEXT NOT NULL DEFAULT '[]',
    deleted_at INTEGER,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feed_replies_post
    ON feed_replies(post_id, created_at ASC, id ASC);
"""

_TAG_RE = re.compile(r"#([^\s#]+)")
_TAG_TRAILING = "，。,.!！?？;；:：)）]】"


def _new_id() -> str:
    return str(uuid.uuid4())


def _json_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if not value:
        return []
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def normalize_tags(tags: Iterable[str] | None, content: str = "") -> list[str]:
    """Normalize explicit tags and extract #hashtags from content."""

    result: list[str] = []

    def add(raw: str) -> None:
        tag = str(raw).strip().lstrip("#").strip()
        if not tag or "#" in tag or len(tag) > 60:
            return
        if tag not in result:
            result.append(tag)

    if tags:
        for tag in tags:
            add(tag)
    if content:
        for match in _TAG_RE.findall(content):
            add(match.rstrip(_TAG_TRAILING))
    return result


class ChatDatabase:
    """Thread-safe synchronous repository protected by an asyncio write lock."""

    def __init__(self, config: ServerConfig | str | Path) -> None:
        explicit_db_path: Path | None = None
        if isinstance(config, ServerConfig):
            self.config = config
        else:
            path = Path(config)
            if path.suffix.lower() in {".sqlite", ".db", ".sqlite3"}:
                explicit_db_path = path
                self.config = ServerConfig(data_dir=path.parent)
            else:
                self.config = ServerConfig(data_dir=path)
        self.db_path = explicit_db_path or self.config.db_path
        self.uploads_dir = self.config.uploads_dir
        self.config.data_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)

        self._db_lock = threading.RLock()
        self._write_lock = asyncio.Lock()
        self._last_ts = 0
        self.conn = sqlite3.connect(
            str(self.db_path), check_same_thread=False, timeout=5.0
        )
        self.conn.row_factory = sqlite3.Row
        self.initialize()

    # ------------------------------------------------------------------
    # Lifecycle / schema
    # ------------------------------------------------------------------
    def initialize(self) -> None:
        with self._db_lock:
            self.conn.execute("PRAGMA foreign_keys = ON")
            self.conn.execute("PRAGMA journal_mode = WAL")
            self.conn.execute("PRAGMA busy_timeout = 5000")
            self.conn.executescript(SCHEMA_SQL)
            self._migrate_schema()
            self.conn.commit()
        self._ensure_default_admin()

    def _table_columns(self, table: str) -> set[str]:
        rows = self.conn.execute(f"PRAGMA table_info({table})").fetchall()
        return {str(row["name"]) for row in rows}

    def _migrate_schema(self) -> None:
        """Additive, backwards-compatible column migrations for old databases."""

        user_columns = self._table_columns("users")
        if "timezone" not in user_columns:
            self.conn.execute(
                "ALTER TABLE users ADD COLUMN timezone TEXT NOT NULL DEFAULT ''"
            )
        bot_columns = self._table_columns("bots")
        if "profile_source" not in bot_columns:
            self.conn.execute(
                "ALTER TABLE bots ADD COLUMN profile_source "
                "TEXT NOT NULL DEFAULT 'config'"
            )
        if "bio_source" not in bot_columns:
            self.conn.execute(
                "ALTER TABLE bots ADD COLUMN bio_source "
                "TEXT NOT NULL DEFAULT 'config'"
            )

    # Backwards-friendly alias.
    init_schema = initialize

    def _ensure_default_admin(self) -> None:
        username = self.config.admin_username
        admin = self.get_user_by_username(username)
        if admin is None:
            admin = self.create_user(
                username,
                username,
                password=self.config.admin_password,
                role="admin",
            )
        self._ensure_default_admin_avatar(admin)

    def _ensure_default_admin_avatar(self, admin: dict[str, Any]) -> None:
        if admin.get("avatar_upload_id"):
            return
        asset_path = (
            Path(__file__).resolve().parent
            / "assets"
            / "default_admin_avatar.jpg"
        )
        if not asset_path.is_file():
            return
        try:
            data = asset_path.read_bytes()
        except OSError:
            return
        if not data:
            return
        storage_name = f"{uuid.uuid4().hex}.jpg"
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        target = self.uploads_dir / storage_name
        try:
            target.write_bytes(data)
        except OSError:
            return
        try:
            upload = self.create_upload(
                "user",
                admin["id"],
                "image",
                "default_admin_avatar.jpg",
                "image/jpeg",
                len(data),
                width=512,
                height=512,
                storage_name=storage_name,
            )
            self.update_user(
                admin["id"], avatar_upload_id=upload["id"]
            )
        except Exception:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def close(self) -> None:
        with self._db_lock:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass

    async def write_transaction(
        self, func: Callable[..., Any], *args: Any, **kwargs: Any
    ) -> Any:
        """Run a synchronous write operation while holding the asyncio lock."""

        async with self._write_lock:
            return func(*args, **kwargs)

    def _next_timestamp(self) -> int:
        with self._db_lock:
            ts = int(time.time() * 1000)
            if ts <= self._last_ts:
                ts = self._last_ts + 1
            self._last_ts = ts
            return ts

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    # ------------------------------------------------------------------
    # Users
    # ------------------------------------------------------------------
    def create_user(
        self,
        username: str,
        display_name: str,
        password: str | None = None,
        *,
        password_hash: str | None = None,
        role: str = "user",
        bio: str = "",
    ) -> dict[str, Any]:
        password_hash = password_hash or hash_password(password or "")
        user_id = _new_id()
        ts = self._next_timestamp()
        with self._db_lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO users (id, username, display_name, bio, password_hash,
                                   role, avatar_upload_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (user_id, username, display_name, bio, password_hash, role, ts),
            )
        user = self.get_user(user_id)
        assert user is not None
        return user

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        with self._db_lock:
            return self._row(
                self.conn.execute(
                    "SELECT * FROM users WHERE id = ?", (user_id,)
                ).fetchone()
            )

    def get_user_by_username(self, username: str) -> dict[str, Any] | None:
        with self._db_lock:
            return self._row(
                self.conn.execute(
                    "SELECT * FROM users WHERE username = ?", (username,)
                ).fetchone()
            )

    def list_users(self) -> list[dict[str, Any]]:
        with self._db_lock:
            rows = self.conn.execute(
                "SELECT * FROM users ORDER BY created_at ASC, id ASC"
            ).fetchall()
        return [dict(row) for row in rows]

    def update_user(
        self,
        user_id: str,
        *,
        display_name: Any = UNSET,
        bio: Any = UNSET,
        avatar_upload_id: Any = UNSET,
        timezone: Any = UNSET,
    ) -> dict[str, Any] | None:
        fields: list[str] = []
        values: list[Any] = []
        if display_name is not UNSET:
            fields.append("display_name = ?")
            values.append(display_name)
        if bio is not UNSET:
            fields.append("bio = ?")
            values.append(bio)
        if avatar_upload_id is not UNSET:
            fields.append("avatar_upload_id = ?")
            values.append(avatar_upload_id)
        if timezone is not UNSET:
            fields.append("timezone = ?")
            values.append(timezone)
        if not fields:
            return self.get_user(user_id)
        values.append(user_id)
        with self._db_lock, self.conn:
            cur = self.conn.execute(
                f"UPDATE users SET {', '.join(fields)} WHERE id = ?", values
            )
            if cur.rowcount == 0:
                return None
        return self.get_user(user_id)

    # ------------------------------------------------------------------
    # Bots
    # ------------------------------------------------------------------
    def create_bot(
        self, account_id: str, display_name: str, bio: str = ""
    ) -> tuple[dict[str, Any], str]:
        token = generate_bot_token()
        bot_id = _new_id()
        ts = self._next_timestamp()
        with self._db_lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO bots (id, account_id, display_name, bio, token_hash,
                                  enabled, avatar_upload_id, created_at)
                VALUES (?, ?, ?, ?, ?, 1, NULL, ?)
                """,
                (
                    bot_id,
                    account_id,
                    display_name,
                    bio,
                    hash_bot_token(token),
                    ts,
                ),
            )
        bot = self.get_bot(bot_id)
        assert bot is not None
        return bot, token

    def get_bot(self, bot_id: str) -> dict[str, Any] | None:
        with self._db_lock:
            return self._row(
                self.conn.execute(
                    "SELECT * FROM bots WHERE id = ?", (bot_id,)
                ).fetchone()
            )

    def get_bot_by_account(self, account_id: str) -> dict[str, Any] | None:
        with self._db_lock:
            return self._row(
                self.conn.execute(
                    "SELECT * FROM bots WHERE account_id = ?", (account_id,)
                ).fetchone()
            )

    def list_bots(self) -> list[dict[str, Any]]:
        with self._db_lock:
            rows = self.conn.execute(
                "SELECT * FROM bots ORDER BY created_at ASC, id ASC"
            ).fetchall()
        return [dict(row) for row in rows]

    def update_bot(
        self,
        bot_id: str,
        *,
        display_name: Any = UNSET,
        bio: Any = UNSET,
        avatar_upload_id: Any = UNSET,
    ) -> dict[str, Any] | None:
        return self.update_bot_profile(
            bot_id,
            display_name=display_name,
            bio=bio,
            avatar_upload_id=avatar_upload_id,
        )

    def update_bot_profile(
        self,
        bot_id: str,
        *,
        display_name: Any = UNSET,
        bio: Any = UNSET,
        avatar_upload_id: Any = UNSET,
        profile_source: Any = UNSET,
        bio_source: Any = UNSET,
    ) -> dict[str, Any] | None:
        fields: list[str] = []
        values: list[Any] = []
        if display_name is not UNSET:
            fields.append("display_name = ?")
            values.append(display_name)
        if bio is not UNSET:
            fields.append("bio = ?")
            values.append(bio)
        if avatar_upload_id is not UNSET:
            fields.append("avatar_upload_id = ?")
            values.append(avatar_upload_id)
        if profile_source is not UNSET:
            fields.append("profile_source = ?")
            values.append(profile_source)
        if bio_source is not UNSET:
            fields.append("bio_source = ?")
            values.append(bio_source)
        if not fields:
            return self.get_bot(bot_id)
        values.append(bot_id)
        with self._db_lock, self.conn:
            cur = self.conn.execute(
                f"UPDATE bots SET {', '.join(fields)} WHERE id = ?", values
            )
            if cur.rowcount == 0:
                return None
        return self.get_bot(bot_id)

    def reset_bot_token(self, bot_id: str) -> str | None:
        if self.get_bot(bot_id) is None:
            return None
        token = generate_bot_token()
        with self._db_lock, self.conn:
            self.conn.execute(
                "UPDATE bots SET token_hash = ? WHERE id = ?",
                (hash_bot_token(token), bot_id),
            )
        return token

    # ------------------------------------------------------------------
    # Conversations / members / settings
    # ------------------------------------------------------------------
    @staticmethod
    def _direct_key(creator_id: str, target_type: str, target_id: str) -> str:
        return "|".join(
            sorted([f"user:{creator_id}", f"{target_type}:{target_id}"])
        )

    def _insert_member(
        self,
        conversation_id: str,
        member_type: str,
        member_id: str,
        role: str,
        joined_at: int,
    ) -> None:
        self.conn.execute(
            """
            INSERT OR IGNORE INTO conversation_members
                (conversation_id, member_type, member_id, member_role, joined_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (conversation_id, member_type, member_id, role, joined_at),
        )

    def get_or_create_direct(
        self, creator_id: str, target_type: str, target_id: str
    ) -> tuple[dict[str, Any], bool]:
        direct_key = self._direct_key(creator_id, target_type, target_id)
        with self._db_lock:
            existing = self.conn.execute(
                "SELECT * FROM conversations WHERE direct_key = ?", (direct_key,)
            ).fetchone()
            if existing is not None:
                return dict(existing), False
            conv_id = _new_id()
            ts = self._next_timestamp()
            with self.conn:
                self.conn.execute(
                    """
                    INSERT INTO conversations
                        (id, type, title, direct_key, avatar_upload_id,
                         created_by, created_at, updated_at)
                    VALUES (?, 'direct', NULL, ?, NULL, ?, ?, ?)
                    """,
                    (conv_id, direct_key, creator_id, ts, ts),
                )
                self._insert_member(conv_id, "user", creator_id, "owner", ts)
                self._insert_member(
                    conv_id, target_type, target_id, "member", ts
                )
                self.conn.execute(
                    """
                    INSERT INTO group_settings
                        (conversation_id, autonomy_enabled,
                         emergency_max_bot_streak, updated_at)
                    VALUES (?, 1, ?, ?)
                    """,
                    (
                        conv_id,
                        self.config.emergency_max_bot_streak,
                        ts,
                    ),
                )
        row = self.get_conversation(conv_id)
        assert row is not None
        return row, True

    def create_group(
        self,
        creator_id: str,
        title: str | None,
        user_ids: Iterable[str] = (),
        bot_ids: Iterable[str] = (),
    ) -> dict[str, Any]:
        conv_id = _new_id()
        ts = self._next_timestamp()
        with self._db_lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO conversations
                    (id, type, title, direct_key, avatar_upload_id,
                     created_by, created_at, updated_at)
                VALUES (?, 'group', ?, NULL, NULL, ?, ?, ?)
                """,
                (conv_id, title, creator_id, ts, ts),
            )
            self._insert_member(conv_id, "user", creator_id, "owner", ts)
            seen_users: set[str] = {creator_id}
            for uid in user_ids:
                if uid in seen_users:
                    continue
                seen_users.add(uid)
                self._insert_member(conv_id, "user", uid, "member", ts)
            seen_bots: set[str] = set()
            for bid in bot_ids:
                if bid in seen_bots:
                    continue
                seen_bots.add(bid)
                self._insert_member(conv_id, "bot", bid, "member", ts)
            self.conn.execute(
                """
                INSERT INTO group_settings
                    (conversation_id, autonomy_enabled,
                     emergency_max_bot_streak, updated_at)
                VALUES (?, 1, ?, ?)
                """,
                (conv_id, self.config.emergency_max_bot_streak, ts),
            )
        row = self.get_conversation(conv_id)
        assert row is not None
        return row

    def get_conversation(self, conv_id: str) -> dict[str, Any] | None:
        with self._db_lock:
            return self._row(
                self.conn.execute(
                    "SELECT * FROM conversations WHERE id = ?", (conv_id,)
                ).fetchone()
            )

    def list_conversations_for_user(
        self, user_id: str
    ) -> list[dict[str, Any]]:
        with self._db_lock:
            rows = self.conn.execute(
                """
                SELECT c.* FROM conversations c
                JOIN conversation_members m ON m.conversation_id = c.id
                WHERE m.member_type = 'user' AND m.member_id = ?
                ORDER BY c.updated_at DESC, c.id DESC
                """,
                (user_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_conversations_for_bot(
        self, bot_id: str
    ) -> list[dict[str, Any]]:
        with self._db_lock:
            rows = self.conn.execute(
                """
                SELECT c.* FROM conversations c
                JOIN conversation_members m ON m.conversation_id = c.id
                WHERE m.member_type = 'bot' AND m.member_id = ?
                ORDER BY c.updated_at DESC, c.id DESC
                """,
                (bot_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_members(self, conv_id: str) -> list[dict[str, Any]]:
        with self._db_lock:
            rows = self.conn.execute(
                """
                SELECT * FROM conversation_members
                WHERE conversation_id = ?
                ORDER BY
                    CASE member_role
                        WHEN 'owner' THEN 0
                        WHEN 'admin' THEN 1
                        ELSE 2
                    END ASC,
                    joined_at ASC, member_type ASC, member_id ASC
                """,
                (conv_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_member(
        self, conv_id: str, member_type: str, member_id: str
    ) -> dict[str, Any] | None:
        with self._db_lock:
            return self._row(
                self.conn.execute(
                    """
                    SELECT * FROM conversation_members
                    WHERE conversation_id = ? AND member_type = ?
                      AND member_id = ?
                    """,
                    (conv_id, member_type, member_id),
                ).fetchone()
            )

    def is_member(
        self, conv_id: str, member_type: str, member_id: str
    ) -> bool:
        return self.get_member(conv_id, member_type, member_id) is not None

    def add_members(
        self,
        conv_id: str,
        user_ids: Iterable[str] = (),
        bot_ids: Iterable[str] = (),
    ) -> int:
        ts = self._next_timestamp()
        added = 0
        with self._db_lock, self.conn:
            for member_type, ids in (("user", user_ids), ("bot", bot_ids)):
                seen: set[str] = set()
                for member_id in ids:
                    if member_id in seen:
                        continue
                    seen.add(member_id)
                    cur = self.conn.execute(
                        """
                        INSERT OR IGNORE INTO conversation_members
                            (conversation_id, member_type, member_id,
                             member_role, joined_at)
                        VALUES (?, ?, ?, 'member', ?)
                        """,
                        (conv_id, member_type, member_id, ts),
                    )
                    added += max(cur.rowcount, 0)
            if added:
                self.conn.execute(
                    "UPDATE conversations SET updated_at = ? WHERE id = ?",
                    (ts, conv_id),
                )
        return added

    def remove_member(
        self, conv_id: str, member_type: str, member_id: str
    ) -> bool:
        ts = self._next_timestamp()
        with self._db_lock, self.conn:
            cur = self.conn.execute(
                """
                DELETE FROM conversation_members
                WHERE conversation_id = ? AND member_type = ?
                  AND member_id = ?
                """,
                (conv_id, member_type, member_id),
            )
            if cur.rowcount == 0:
                return False
            self.conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (ts, conv_id),
            )
        return True

    def update_conversation(
        self,
        conv_id: str,
        *,
        title: Any = UNSET,
        avatar_upload_id: Any = UNSET,
    ) -> dict[str, Any] | None:
        fields: list[str] = []
        values: list[Any] = []
        if title is not UNSET:
            fields.append("title = ?")
            values.append(title)
        if avatar_upload_id is not UNSET:
            fields.append("avatar_upload_id = ?")
            values.append(avatar_upload_id)
        if not fields:
            return self.get_conversation(conv_id)
        ts = self._next_timestamp()
        fields.append("updated_at = ?")
        values.append(ts)
        values.append(conv_id)
        with self._db_lock, self.conn:
            cur = self.conn.execute(
                f"UPDATE conversations SET {', '.join(fields)} WHERE id = ?",
                values,
            )
            if cur.rowcount == 0:
                return None
        return self.get_conversation(conv_id)

    def touch_conversation(
        self, conv_id: str, ts: int | None = None
    ) -> None:
        stamp = self._next_timestamp() if ts is None else ts
        with self._db_lock, self.conn:
            self.conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (stamp, conv_id),
            )

    def get_settings(self, conv_id: str) -> dict[str, Any]:
        with self._db_lock:
            row = self.conn.execute(
                "SELECT * FROM group_settings WHERE conversation_id = ?",
                (conv_id,),
            ).fetchone()
        if row is not None:
            return dict(row)
        return {
            "conversation_id": conv_id,
            "autonomy_enabled": 1,
            "emergency_max_bot_streak": self.config.emergency_max_bot_streak,
            "updated_at": None,
        }

    def update_settings(
        self,
        conv_id: str,
        *,
        autonomy_enabled: Any = UNSET,
        emergency_max_bot_streak: Any = UNSET,
    ) -> dict[str, Any]:
        ts = self._next_timestamp()
        with self._db_lock, self.conn:
            exists = self.conn.execute(
                "SELECT 1 FROM group_settings WHERE conversation_id = ?",
                (conv_id,),
            ).fetchone()
            if exists is None:
                self.conn.execute(
                    """
                    INSERT INTO group_settings
                        (conversation_id, autonomy_enabled,
                         emergency_max_bot_streak, updated_at)
                    VALUES (?, 1, ?, ?)
                    """,
                    (conv_id, self.config.emergency_max_bot_streak, ts),
                )
            fields: list[str] = []
            values: list[Any] = []
            if autonomy_enabled is not UNSET:
                fields.append("autonomy_enabled = ?")
                values.append(1 if autonomy_enabled else 0)
            if emergency_max_bot_streak is not UNSET:
                fields.append("emergency_max_bot_streak = ?")
                values.append(int(emergency_max_bot_streak))
            fields.append("updated_at = ?")
            values.append(ts)
            values.append(conv_id)
            self.conn.execute(
                f"UPDATE group_settings SET {', '.join(fields)} "
                "WHERE conversation_id = ?",
                values,
            )
        return self.get_settings(conv_id)

    def user_shares_conversation_with_bot(
        self, user_id: str, bot_id: str
    ) -> bool:
        with self._db_lock:
            row = self.conn.execute(
                """
                SELECT 1 FROM conversation_members a
                JOIN conversation_members b
                  ON b.conversation_id = a.conversation_id
                WHERE a.member_type = 'user' AND a.member_id = ?
                  AND b.member_type = 'bot' AND b.member_id = ?
                LIMIT 1
                """,
                (user_id, bot_id),
            ).fetchone()
        return row is not None

    def is_upload_in_user_conversation(
        self, upload_id: str, user_id: str
    ) -> bool:
        with self._db_lock:
            row = self.conn.execute(
                """
                SELECT 1 FROM messages m
                JOIN conversation_members cm
                  ON cm.conversation_id = m.conversation_id
                WHERE m.upload_id = ? AND cm.member_type = 'user'
                  AND cm.member_id = ?
                LIMIT 1
                """,
                (upload_id, user_id),
            ).fetchone()
        return row is not None

    def is_upload_in_bot_conversation(
        self, upload_id: str, bot_id: str
    ) -> bool:
        with self._db_lock:
            row = self.conn.execute(
                """
                SELECT 1 FROM messages m
                JOIN conversation_members cm
                  ON cm.conversation_id = m.conversation_id
                WHERE m.upload_id = ? AND cm.member_type = 'bot'
                  AND cm.member_id = ?
                LIMIT 1
                """,
                (upload_id, bot_id),
            ).fetchone()
        return row is not None

    # ------------------------------------------------------------------
    # Messages
    # ------------------------------------------------------------------
    def get_message(self, message_id: str) -> dict[str, Any] | None:
        with self._db_lock:
            return self._row(
                self.conn.execute(
                    "SELECT * FROM messages WHERE id = ?", (message_id,)
                ).fetchone()
            )

    def get_message_by_nonce(
        self, sender_type: str, sender_id: str, client_nonce: str | None
    ) -> dict[str, Any] | None:
        if not client_nonce:
            return None
        with self._db_lock:
            return self._row(
                self.conn.execute(
                    """
                    SELECT * FROM messages
                    WHERE sender_type = ? AND sender_id = ?
                      AND client_nonce = ?
                    """,
                    (sender_type, sender_id, client_nonce),
                ).fetchone()
            )

    def create_message(
        self,
        conv_id: str,
        sender_type: str,
        sender_id: str,
        message_type: str,
        *,
        text: str | None = None,
        upload_id: str | None = None,
        reply_to_id: str | None = None,
        mentioned_bot_ids: Iterable[str] | None = None,
        client_nonce: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        mentioned = list(dict.fromkeys(mentioned_bot_ids or []))
        with self._db_lock:
            if client_nonce:
                existing = self.conn.execute(
                    """
                    SELECT * FROM messages
                    WHERE sender_type = ? AND sender_id = ?
                      AND client_nonce = ?
                    """,
                    (sender_type, sender_id, client_nonce),
                ).fetchone()
                if existing is not None:
                    return dict(existing), False
            message_id = _new_id()
            ts = self._next_timestamp()
            try:
                with self.conn:
                    self.conn.execute(
                        """
                        INSERT INTO messages
                            (id, conversation_id, sender_type, sender_id,
                             message_type, text, upload_id, reply_to_id,
                             mentioned_bot_ids, client_nonce, deleted_at,
                             deleted_by_type, deleted_by_id, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL,
                                NULL, ?)
                        """,
                        (
                            message_id,
                            conv_id,
                            sender_type,
                            sender_id,
                            message_type,
                            text,
                            upload_id,
                            reply_to_id,
                            json.dumps(mentioned, ensure_ascii=False),
                            client_nonce,
                            ts,
                        ),
                    )
                    self.conn.execute(
                        "UPDATE conversations SET updated_at = ? WHERE id = ?",
                        (ts, conv_id),
                    )
            except sqlite3.IntegrityError:
                if client_nonce:
                    existing = self.get_message_by_nonce(
                        sender_type, sender_id, client_nonce
                    )
                    if existing is not None:
                        return existing, False
                raise
        row = self.get_message(message_id)
        assert row is not None
        return row, True

    def list_messages(
        self,
        conv_id: str,
        *,
        after: int = 0,
        after_id: str = "",
        before: int | None = None,
        before_id: str = "",
        limit: int = 50,
        q: str | None = None,
        message_type: str | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        limit = max(1, min(int(limit), 200))
        where = ["conversation_id = ?"]
        params: list[Any] = [conv_id]
        search = q.strip() if q else ""
        if search:
            where.append("text LIKE ? ESCAPE '\\'")
            params.append(f"%{_escape_like(search)}%")
        if message_type:
            where.append("deleted_at IS NULL")
            where.append("message_type = ?")
            params.append(message_type)
        base = " AND ".join(where)

        with self._db_lock:
            if before is not None:
                if before_id:
                    cursor_sql = (
                        "(created_at < ? OR (created_at = ? AND id < ?))"
                    )
                    cursor_params: list[Any] = [
                        int(before),
                        int(before),
                        before_id,
                    ]
                else:
                    cursor_sql = "created_at < ?"
                    cursor_params = [int(before)]
                rows = self.conn.execute(
                    f"""
                    SELECT * FROM messages WHERE {base}
                      AND {cursor_sql}
                    ORDER BY created_at DESC, id DESC
                    LIMIT ?
                    """,
                    [*params, *cursor_params, limit + 1],
                ).fetchall()
                has_more = len(rows) > limit
                rows = rows[:limit]
                return [dict(r) for r in reversed(rows)], has_more

            if int(after or 0) > 0 or after_id:
                if after_id:
                    cursor_sql = (
                        "(created_at > ? OR (created_at = ? AND id > ?))"
                    )
                    cursor_params: list[Any] = [
                        int(after or 0),
                        int(after or 0),
                        after_id,
                    ]
                else:
                    cursor_sql = "created_at > ?"
                    cursor_params = [int(after or 0)]
                rows = self.conn.execute(
                    f"""
                    SELECT * FROM messages WHERE {base} AND {cursor_sql}
                    ORDER BY created_at ASC, id ASC
                    LIMIT ?
                    """,
                    [*params, *cursor_params, limit + 1],
                ).fetchall()
                has_more = len(rows) > limit
                rows = rows[:limit]
                return [dict(r) for r in rows], has_more

            rows = self.conn.execute(
                f"""
                SELECT * FROM messages WHERE {base}
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                [*params, limit + 1],
            ).fetchall()
            has_more = len(rows) > limit
            rows = rows[:limit]
            return [dict(r) for r in reversed(rows)], has_more

    def get_latest_message(self, conv_id: str) -> dict[str, Any] | None:
        with self._db_lock:
            return self._row(
                self.conn.execute(
                    """
                    SELECT * FROM messages WHERE conversation_id = ?
                    ORDER BY created_at DESC, id DESC LIMIT 1
                    """,
                    (conv_id,),
                ).fetchone()
            )

    def get_recent_bot_messages(
        self, conv_id: str, limit: int = 4
    ) -> list[dict[str, Any]]:
        with self._db_lock:
            rows = self.conn.execute(
                """
                SELECT * FROM messages
                WHERE conversation_id = ? AND sender_type = 'bot'
                ORDER BY created_at DESC, id DESC LIMIT ?
                """,
                (conv_id, max(1, int(limit))),
            ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def delete_message(
        self,
        message_id: str,
        deleted_by_type: str,
        deleted_by_id: str,
        ts: int | None = None,
    ) -> dict[str, Any] | None:
        with self._db_lock:
            existing = self.conn.execute(
                "SELECT * FROM messages WHERE id = ?", (message_id,)
            ).fetchone()
            if existing is None:
                return None
            if existing["deleted_at"] is not None:
                return dict(existing)
            deleted_at = self._next_timestamp() if ts is None else ts
            with self.conn:
                self.conn.execute(
                    """
                    UPDATE messages
                    SET deleted_at = ?, text = NULL, upload_id = NULL,
                        deleted_by_type = ?, deleted_by_id = ?
                    WHERE id = ?
                    """,
                    (deleted_at, deleted_by_type, deleted_by_id, message_id),
                )
            return self.get_message(message_id)

    # ------------------------------------------------------------------
    # Uploads
    # ------------------------------------------------------------------
    def create_upload(
        self,
        owner_type: str,
        owner_id: str,
        kind: str,
        filename: str,
        mime_type: str,
        size_bytes: int,
        *,
        width: int | None = None,
        height: int | None = None,
        storage_name: str | None = None,
    ) -> dict[str, Any]:
        upload_id = _new_id()
        storage = storage_name or f"{uuid.uuid4().hex}.bin"
        ts = self._next_timestamp()
        with self._db_lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO uploads
                    (id, owner_type, owner_id, kind, filename, mime_type,
                     size_bytes, width, height, storage_name, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    upload_id,
                    owner_type,
                    owner_id,
                    kind,
                    filename,
                    mime_type,
                    int(size_bytes),
                    width,
                    height,
                    storage,
                    ts,
                ),
            )
        row = self.get_upload(upload_id)
        assert row is not None
        return row

    def get_upload(self, upload_id: str) -> dict[str, Any] | None:
        with self._db_lock:
            return self._row(
                self.conn.execute(
                    "SELECT * FROM uploads WHERE id = ?", (upload_id,)
                ).fetchone()
            )

    def is_upload_avatar(self, upload_id: str) -> bool:
        """True when the upload is bound as a user/bot/conversation avatar."""

        with self._db_lock:
            row = self.conn.execute(
                """
                SELECT 1 WHERE
                    EXISTS(SELECT 1 FROM users WHERE avatar_upload_id = ?)
                    OR EXISTS(SELECT 1 FROM bots WHERE avatar_upload_id = ?)
                    OR EXISTS(
                        SELECT 1 FROM conversations
                        WHERE avatar_upload_id = ?
                    )
                """,
                (upload_id, upload_id, upload_id),
            ).fetchone()
        return row is not None

    def is_upload_public(self, upload_id: str) -> bool:
        """True when the upload belongs to a non-deleted public feed item."""

        with self._db_lock:
            posts = self.conn.execute(
                "SELECT upload_ids FROM feed_posts WHERE deleted_at IS NULL"
            ).fetchall()
            for row in posts:
                if upload_id in _json_list(row["upload_ids"]):
                    return True
            replies = self.conn.execute(
                """
                SELECT r.upload_ids FROM feed_replies r
                JOIN feed_posts p ON p.id = r.post_id
                WHERE r.deleted_at IS NULL AND p.deleted_at IS NULL
                """
            ).fetchall()
            for row in replies:
                if upload_id in _json_list(row["upload_ids"]):
                    return True
        return False

    # ------------------------------------------------------------------
    # Feed
    # ------------------------------------------------------------------
    def create_feed_post(
        self,
        author_type: str,
        author_id: str,
        content: str,
        tags: Iterable[str] | None = None,
        upload_ids: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        post_id = _new_id()
        ts = self._next_timestamp()
        normalized_tags = normalize_tags(tags, content)
        normalized_uploads = list(dict.fromkeys(upload_ids or []))
        with self._db_lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO feed_posts
                    (id, author_type, author_id, content, tags, upload_ids,
                     like_count, reply_count, last_reply_at, deleted_at,
                     created_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, 0, NULL, NULL, ?)
                """,
                (
                    post_id,
                    author_type,
                    author_id,
                    content,
                    json.dumps(normalized_tags, ensure_ascii=False),
                    json.dumps(normalized_uploads, ensure_ascii=False),
                    ts,
                ),
            )
        row = self.get_feed_post(post_id)
        assert row is not None
        return row

    def get_feed_post(
        self, post_id: str, *, include_deleted: bool = False
    ) -> dict[str, Any] | None:
        with self._db_lock:
            row = self.conn.execute(
                "SELECT * FROM feed_posts WHERE id = ?", (post_id,)
            ).fetchone()
        if row is None:
            return None
        if not include_deleted and row["deleted_at"] is not None:
            return None
        return dict(row)

    def list_feed_posts(
        self,
        *,
        limit: int = 20,
        before: int | None = None,
        before_id: str = "",
        tag: str | None = None,
        q: str | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        limit = max(1, min(int(limit), 100))
        tag_filter = tag.strip().lstrip("#") if tag else ""
        query = q.strip().lower() if q else ""
        with self._db_lock:
            rows = self.conn.execute(
                """
                SELECT * FROM feed_posts WHERE deleted_at IS NULL
                ORDER BY created_at DESC, id DESC
                """
            ).fetchall()
        result: list[dict[str, Any]] = []
        has_more = False
        for row in rows:
            if before is not None:
                created_at = int(row["created_at"])
                if before_id:
                    if not (
                        created_at < int(before)
                        or (
                            created_at == int(before)
                            and row["id"] < before_id
                        )
                    ):
                        continue
                elif created_at >= int(before):
                    continue
            if tag_filter and tag_filter not in _json_list(row["tags"]):
                continue
            if query and query not in str(row["content"]).lower():
                continue
            if len(result) == limit:
                has_more = True
                break
            result.append(dict(row))
        return result, has_more

    def delete_feed_post(self, post_id: str) -> dict[str, Any] | None:
        with self._db_lock:
            existing = self.conn.execute(
                "SELECT * FROM feed_posts WHERE id = ?", (post_id,)
            ).fetchone()
            if existing is None:
                return None
            if existing["deleted_at"] is not None:
                return dict(existing)
            ts = self._next_timestamp()
            with self.conn:
                self.conn.execute(
                    "UPDATE feed_posts SET deleted_at = ? WHERE id = ?",
                    (ts, post_id),
                )
            return self.get_feed_post(post_id, include_deleted=True)

    def is_feed_liked(
        self, post_id: str, actor_type: str, actor_id: str
    ) -> bool:
        with self._db_lock:
            row = self.conn.execute(
                """
                SELECT 1 FROM feed_likes
                WHERE post_id = ? AND actor_type = ? AND actor_id = ?
                """,
                (post_id, actor_type, actor_id),
            ).fetchone()
        return row is not None

    def like_feed_post(
        self, post_id: str, actor_type: str, actor_id: str
    ) -> tuple[int, bool] | None:
        with self._db_lock:
            post = self.conn.execute(
                "SELECT like_count FROM feed_posts "
                "WHERE id = ? AND deleted_at IS NULL",
                (post_id,),
            ).fetchone()
            if post is None:
                return None
            ts = self._next_timestamp()
            with self.conn:
                cur = self.conn.execute(
                    """
                    INSERT OR IGNORE INTO feed_likes
                        (post_id, actor_type, actor_id, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (post_id, actor_type, actor_id, ts),
                )
                changed = cur.rowcount > 0
                if changed:
                    self.conn.execute(
                        """
                        UPDATE feed_posts SET like_count = like_count + 1
                        WHERE id = ?
                        """,
                        (post_id,),
                    )
                row = self.conn.execute(
                    "SELECT like_count FROM feed_posts WHERE id = ?",
                    (post_id,),
                ).fetchone()
            return int(row["like_count"]), changed

    def unlike_feed_post(
        self, post_id: str, actor_type: str, actor_id: str
    ) -> tuple[int, bool] | None:
        with self._db_lock:
            post = self.conn.execute(
                "SELECT like_count FROM feed_posts "
                "WHERE id = ? AND deleted_at IS NULL",
                (post_id,),
            ).fetchone()
            if post is None:
                return None
            with self.conn:
                cur = self.conn.execute(
                    """
                    DELETE FROM feed_likes
                    WHERE post_id = ? AND actor_type = ? AND actor_id = ?
                    """,
                    (post_id, actor_type, actor_id),
                )
                changed = cur.rowcount > 0
                if changed:
                    self.conn.execute(
                        """
                        UPDATE feed_posts
                        SET like_count = CASE WHEN like_count > 0
                                              THEN like_count - 1 ELSE 0 END
                        WHERE id = ?
                        """,
                        (post_id,),
                    )
                row = self.conn.execute(
                    "SELECT like_count FROM feed_posts WHERE id = ?",
                    (post_id,),
                ).fetchone()
            return int(row["like_count"]), changed

    def create_feed_reply(
        self,
        post_id: str,
        author_type: str,
        author_id: str,
        content: str,
        *,
        parent_reply_id: str | None = None,
        upload_ids: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        reply_id = _new_id()
        ts = self._next_timestamp()
        normalized_uploads = list(dict.fromkeys(upload_ids or []))
        with self._db_lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO feed_replies
                    (id, post_id, author_type, author_id, parent_reply_id,
                     content, upload_ids, deleted_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)
                """,
                (
                    reply_id,
                    post_id,
                    author_type,
                    author_id,
                    parent_reply_id,
                    content,
                    json.dumps(normalized_uploads, ensure_ascii=False),
                    ts,
                ),
            )
            self.conn.execute(
                """
                UPDATE feed_posts
                SET reply_count = reply_count + 1, last_reply_at = ?
                WHERE id = ?
                """,
                (ts, post_id),
            )
        row = self.get_feed_reply(reply_id)
        assert row is not None
        return row

    def get_feed_reply(
        self, reply_id: str, *, include_deleted: bool = False
    ) -> dict[str, Any] | None:
        with self._db_lock:
            row = self.conn.execute(
                "SELECT * FROM feed_replies WHERE id = ?", (reply_id,)
            ).fetchone()
        if row is None:
            return None
        if not include_deleted and row["deleted_at"] is not None:
            return None
        return dict(row)

    def list_feed_replies(
        self,
        post_id: str,
        *,
        after: int | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        where = ["post_id = ?", "deleted_at IS NULL"]
        params: list[Any] = [post_id]
        if after is not None:
            where.append("created_at > ?")
            params.append(int(after))
        with self._db_lock:
            rows = self.conn.execute(
                f"""
                SELECT * FROM feed_replies
                WHERE {' AND '.join(where)}
                ORDER BY created_at ASC, id ASC LIMIT ?
                """,
                [*params, limit],
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_feed_reply(self, reply_id: str) -> dict[str, Any] | None:
        with self._db_lock:
            existing = self.conn.execute(
                "SELECT * FROM feed_replies WHERE id = ?", (reply_id,)
            ).fetchone()
            if existing is None:
                return None
            if existing["deleted_at"] is not None:
                return dict(existing)
            ts = self._next_timestamp()
            post_id = existing["post_id"]
            with self.conn:
                self.conn.execute(
                    "UPDATE feed_replies SET deleted_at = ? WHERE id = ?",
                    (ts, reply_id),
                )
                self.conn.execute(
                    """
                    UPDATE feed_posts
                    SET reply_count = CASE WHEN reply_count > 0
                                           THEN reply_count - 1 ELSE 0 END
                    WHERE id = ?
                    """,
                    (post_id,),
                )
                latest = self.conn.execute(
                    """
                    SELECT MAX(created_at) AS latest FROM feed_replies
                    WHERE post_id = ? AND deleted_at IS NULL
                    """,
                    (post_id,),
                ).fetchone()
                self.conn.execute(
                    "UPDATE feed_posts SET last_reply_at = ? WHERE id = ?",
                    (latest["latest"], post_id),
                )
            return self.get_feed_reply(reply_id, include_deleted=True)

    def count_feed_posts(
        self, author_type: str, author_id: str, since_ms: int
    ) -> int:
        with self._db_lock:
            row = self.conn.execute(
                """
                SELECT COUNT(*) AS n FROM feed_posts
                WHERE author_type = ? AND author_id = ?
                  AND created_at >= ? AND deleted_at IS NULL
                """,
                (author_type, author_id, int(since_ms)),
            ).fetchone()
        return int(row["n"])

    # ------------------------------------------------------------------
    # Small helpers used by serializers
    # ------------------------------------------------------------------
    @staticmethod
    def parse_mentioned_bot_ids(row: Mapping[str, Any]) -> list[str]:
        return [str(item) for item in _json_list(row.get("mentioned_bot_ids"))]

    @staticmethod
    def parse_json_list(value: Any) -> list[Any]:
        return _json_list(value)
