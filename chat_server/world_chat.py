"""World-place automatic temporary group chats (v2 Stage 2)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from typing import Any

from .serializers import conversation_view

SUPPRESS_KEY_PREFIX = "world_chat_suppress:"


def _conversation_created_at(conv: Mapping[str, Any]) -> int:
    try:
        return int(conv.get("created_at") or 0)
    except (TypeError, ValueError):
        return 0


class WorldChatManager:
    """Reconciles ``kind='world'`` group chats from present local actors."""

    def __init__(self, db: Any, hub: Any = None) -> None:
        self.db = db
        self.hub = hub

    # ------------------------------------------------------------------
    # Presence helpers
    # ------------------------------------------------------------------
    def place_present_actors_tx(
        self, conn: Any, place_id: str, now_ms: int
    ) -> tuple[list[str], list[str]]:
        place = conn.execute(
            "SELECT * FROM world_places WHERE id = ?", (str(place_id),)
        ).fetchone()
        if place is None:
            return [], []
        if str(place["visibility"] or "open") != "open":
            return [], []
        if str(place["scope"] or "local") != "local":
            return [], []
        rows = conn.execute(
            """
            SELECT a.actor_type, a.actor_id
            FROM world_actors a
            WHERE a.place_id = ?
              AND COALESCE(a.movement_state, 'present') = 'present'
              AND (a.expires_at IS NULL OR a.expires_at > ?)
              AND (
                  a.actor_type != 'bot' OR NOT EXISTS (
                      SELECT 1 FROM bots b
                      WHERE b.id = a.actor_id AND b.enabled = 0
                  )
              )
            ORDER BY a.updated_at ASC, a.actor_type ASC, a.actor_id ASC
            """,
            (str(place_id), int(now_ms)),
        ).fetchall()
        users: list[str] = []
        bots: list[str] = []
        for row in rows:
            if str(row["actor_type"]) == "user":
                if str(row["actor_id"]) not in users:
                    users.append(str(row["actor_id"]))
            elif (
                str(row["actor_type"]) == "bot"
                and str(row["actor_id"]) not in bots
            ):
                bots.append(str(row["actor_id"]))
        return users, bots

    def get_active_world_chat_tx(
        self, conn: Any, place_id: str
    ) -> dict[str, Any] | None:
        return self._active_world_chat_tx(conn, place_id)

    def _active_world_chat_tx(
        self, conn: Any, place_id: str
    ) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM conversations "
            "WHERE kind = 'world' AND world_place_id = ? "
            "AND archived_at IS NULL "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (str(place_id),),
        ).fetchone()
        return dict(row) if row is not None else None

    def _get_suppression_tx(
        self, conn: Any, place_id: str
    ) -> set[str] | None:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?",
            (f"{SUPPRESS_KEY_PREFIX}{place_id}",),
        ).fetchone()
        if row is None:
            return None
        try:
            parsed = json.loads(str(row["value"] or "[]"))
        except (TypeError, ValueError):
            return set()
        if not isinstance(parsed, list):
            return set()
        return {str(item) for item in parsed if str(item or "").strip()}

    def _set_suppression_tx(
        self,
        conn: Any,
        place_id: str,
        actor_keys: set[str],
        now_ms: int,
    ) -> None:
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) "
            "VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
            "value = excluded.value, updated_at = excluded.updated_at",
            (
                f"{SUPPRESS_KEY_PREFIX}{place_id}",
                json.dumps(sorted(actor_keys), ensure_ascii=False),
                int(now_ms),
            ),
        )

    def clear_suppression_tx(self, conn: Any, place_id: str) -> None:
        if not place_id:
            return
        conn.execute(
            "DELETE FROM app_settings WHERE key = ?",
            (f"{SUPPRESS_KEY_PREFIX}{place_id}",),
        )

    @staticmethod
    def _actor_keys(users: list[str], bots: list[str]) -> set[str]:
        return {f"user:{uid}" for uid in users} | {
            f"bot:{bid}" for bid in bots
        }

    # ------------------------------------------------------------------
    # Event builders
    # ------------------------------------------------------------------
    def _user_conversation_events_tx(
        self,
        conn: Any,
        conv: Mapping[str, Any],
        user_ids: list[str],
        *,
        event_type: str,
        events: list[dict[str, Any]],
    ) -> None:
        for uid in user_ids:
            view = conversation_view(
                self.db,
                self.hub,
                conv,
                viewer_type="user",
                viewer_id=str(uid),
            )
            events.append(
                {
                    "userIds": [str(uid)],
                    "type": event_type,
                    "conversation": view,
                }
            )

    def _bot_conversation_events_tx(
        self,
        conn: Any,
        conv: Mapping[str, Any],
        bot_ids: list[str],
        *,
        event_type: str,
        events: list[dict[str, Any]],
    ) -> None:
        for bid in bot_ids:
            view = conversation_view(
                self.db,
                self.hub,
                conv,
                viewer_type="bot",
                viewer_id=str(bid),
            )
            events.append(
                {
                    "botIds": [str(bid)],
                    "type": event_type,
                    "conversation": view,
                }
            )

    def _archived_event(
        self,
        conversation_id: str,
        reason: str,
        archived_at: int,
        user_ids: list[str],
        bot_ids: list[str],
    ) -> dict[str, Any]:
        event: dict[str, Any] = {
            "type": "conversation.archived",
            "conversationId": str(conversation_id),
            "reason": str(reason),
            "archivedAt": int(archived_at),
        }
        if user_ids:
            event["userIds"] = [str(uid) for uid in user_ids]
        if bot_ids:
            event["botIds"] = [str(bid) for bid in bot_ids]
        return event

    @staticmethod
    def _conversation_member_ids_tx(
        conn: Any, conv_id: str
    ) -> tuple[list[str], list[str]]:
        rows = conn.execute(
            "SELECT member_type, member_id FROM conversation_members "
            "WHERE conversation_id = ?",
            (str(conv_id),),
        ).fetchall()
        users: list[str] = []
        bots: list[str] = []
        for row in rows:
            if str(row["member_type"]) == "user":
                if str(row["member_id"]) not in users:
                    users.append(str(row["member_id"]))
            elif (
                str(row["member_type"]) == "bot"
                and str(row["member_id"]) not in bots
            ):
                bots.append(str(row["member_id"]))
        return users, bots

    # ------------------------------------------------------------------
    # Archive / create / reconcile
    # ------------------------------------------------------------------
    def _archive_conversation_tx(
        self,
        conn: Any,
        conv: Mapping[str, Any],
        now_ms: int,
        reason: str,
        events: list[dict[str, Any]],
        *,
        archived_at: int | None = None,
    ) -> None:
        conv_id = str(conv["id"])
        ts = int(archived_at if archived_at is not None else now_ms)
        users, bots = self._conversation_member_ids_tx(conn, conv_id)
        conn.execute(
            "UPDATE conversations SET archived_at = ?, archive_reason = ?, "
            "closing_at = NULL, closing_reason = NULL, updated_at = ? "
            "WHERE id = ? AND archived_at IS NULL",
            (ts, str(reason), int(now_ms), conv_id),
        )
        conn.execute(
            "UPDATE world_chat_memberships SET left_at = ? "
            "WHERE conversation_id = ? AND left_at IS NULL",
            (ts, conv_id),
        )
        events.append(
            self._archived_event(conv_id, reason, ts, users, bots)
        )

    def _request_close_or_archive_tx(
        self,
        conn: Any,
        conv: Mapping[str, Any],
        now_ms: int,
        reason: str,
        events: list[dict[str, Any]],
    ) -> None:
        conv_id = str(conv["id"])
        if reason == "disabled":
            self._archive_conversation_tx(
                conn, conv, now_ms, reason, events
            )
            return
        if conv.get("closing_at") is not None:
            return
        try:
            grace = max(
                0,
                min(
                    60,
                    int(
                        getattr(
                            self.db.config,
                            "world_chat_close_grace_seconds",
                            15,
                        )
                    ),
                ),
            )
        except (TypeError, ValueError):
            grace = 15
        if grace <= 0:
            self._archive_conversation_tx(
                conn, conv, now_ms, reason, events
            )
            return
        close_at = int(now_ms) + grace * 1000
        users, bots = self._conversation_member_ids_tx(conn, conv_id)
        conn.execute(
            "UPDATE conversations SET closing_at = ?, closing_reason = ?, "
            "updated_at = ? WHERE id = ? AND archived_at IS NULL "
            "AND closing_at IS NULL",
            (close_at, str(reason), int(now_ms), conv_id),
        )
        event: dict[str, Any] = {
            "type": "conversation.closing",
            "conversationId": conv_id,
            "reason": str(reason),
            "closeAt": close_at,
            "graceSeconds": grace,
        }
        if users:
            event["userIds"] = [str(uid) for uid in users]
        if bots:
            event["botIds"] = [str(bid) for bid in bots]
        events.append(event)

    def settle_closing_chats_tx(
        self,
        conn: Any,
        now_ms: int,
        events: list[dict[str, Any]],
    ) -> None:
        rows = conn.execute(
            "SELECT * FROM conversations WHERE kind = 'world' "
            "AND archived_at IS NULL AND closing_at IS NOT NULL "
            "AND closing_at <= ? ORDER BY closing_at ASC, id ASC",
            (int(now_ms),),
        ).fetchall()
        for raw in rows:
            conv = dict(raw)
            try:
                close_at = int(conv.get("closing_at") or now_ms)
            except (TypeError, ValueError):
                close_at = int(now_ms)
            reason = str(conv.get("closing_reason") or "empty")
            self._archive_conversation_tx(
                conn,
                conv,
                now_ms,
                reason,
                events,
                archived_at=close_at,
            )

    def _create_world_chat_tx(
        self,
        conn: Any,
        place: Mapping[str, Any],
        users: list[str],
        bots: list[str],
        now_ms: int,
        events: list[dict[str, Any]],
    ) -> dict[str, Any]:
        place_id = str(place["id"])
        place_name = str(
            place.get("display_name")
            or place.get("normalized_name")
            or place_id
        )
        conv_id = f"conv-world-{uuid.uuid4().hex[:16]}"
        title = f"📍 {place_name}"
        creator = users[0]
        conn.execute(
            """
            INSERT INTO conversations
                (id, type, kind, title, direct_key, avatar_upload_id,
                 world_place_id, archived_at, archive_reason,
                 created_by, created_at, updated_at)
            VALUES (?, 'group', 'world', ?, NULL, NULL, ?, NULL, NULL,
                    ?, ?, ?)
            """,
            (conv_id, title, place_id, creator, int(now_ms), int(now_ms)),
        )
        conn.execute(
            """
            INSERT INTO group_settings
                (conversation_id, autonomy_enabled,
                 emergency_max_bot_streak, updated_at)
            VALUES (?, 1, ?, ?)
            """,
            (
                conv_id,
                int(getattr(self.db.config, "emergency_max_bot_streak", 15)),
                int(now_ms),
            ),
        )
        for index, uid in enumerate(users):
            role = "owner" if index == 0 else "member"
            conn.execute(
                """
                INSERT OR IGNORE INTO conversation_members
                    (conversation_id, member_type, member_id,
                     member_role, joined_at)
                VALUES (?, 'user', ?, ?, ?)
                """,
                (conv_id, str(uid), role, int(now_ms)),
            )
            conn.execute(
                "INSERT INTO world_chat_memberships("
                "conversation_id, actor_type, actor_id, joined_at, left_at"
                ") VALUES (?, 'user', ?, ?, NULL)",
                (conv_id, str(uid), int(now_ms)),
            )
        for bid in bots:
            conn.execute(
                """
                INSERT OR IGNORE INTO conversation_members
                    (conversation_id, member_type, member_id,
                     member_role, joined_at)
                VALUES (?, 'bot', ?, 'member', ?)
                """,
                (conv_id, str(bid), int(now_ms)),
            )
            conn.execute(
                "INSERT INTO world_chat_memberships("
                "conversation_id, actor_type, actor_id, joined_at, left_at"
                ") VALUES (?, 'bot', ?, ?, NULL)",
                (conv_id, str(bid), int(now_ms)),
            )
        self.clear_suppression_tx(conn, place_id)
        row = conn.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        assert row is not None
        conv = dict(row)
        self._user_conversation_events_tx(
            conn,
            conv,
            users,
            event_type="conversation.created",
            events=events,
        )
        self._bot_conversation_events_tx(
            conn,
            conv,
            bots,
            event_type="conversation.updated",
            events=events,
        )
        return conv

    def _reconcile_existing_chat_tx(
        self,
        conn: Any,
        conv: Mapping[str, Any],
        now_ms: int,
        events: list[dict[str, Any]],
    ) -> None:
        place_id = str(conv.get("world_place_id") or "")
        place_row = conn.execute(
            "SELECT * FROM world_places WHERE id = ?", (place_id,)
        ).fetchone()
        place = dict(place_row) if place_row is not None else None
        place_ok = bool(
            place is not None
            and str(place.get("visibility") or "open") == "open"
            and str(place.get("scope") or "local") == "local"
        )
        present_users, present_bots = (
            self.place_present_actors_tx(conn, place_id, now_ms)
            if place_ok
            else ([], [])
        )
        present_user_set = set(present_users)
        present_bot_set = set(present_bots)
        existing_users, existing_bots = self._conversation_member_ids_tx(
            conn, str(conv["id"])
        )
        existing_user_set = set(existing_users)
        existing_bot_set = set(existing_bots)
        can_stay_open = bool(
            place_ok
            and present_users
            and present_bots
            and all(
                uid in present_user_set for uid in existing_user_set
            )
        )
        if conv.get("closing_at") is not None:
            closing_reason = str(conv.get("closing_reason") or "")
            if closing_reason == "ended":
                return
            if not can_stay_open:
                # Keep the originally scheduled deadline untouched; never
                # reset the 15s grace timer on repeated reconciliation.
                return
            conn.execute(
                "UPDATE conversations SET closing_at = NULL, "
                "closing_reason = NULL, updated_at = ? WHERE id = ?",
                (int(now_ms), str(conv["id"])),
            )
            refreshed = conn.execute(
                "SELECT * FROM conversations WHERE id = ?",
                (str(conv["id"]),),
            ).fetchone()
            if refreshed is not None:
                conv = dict(refreshed)
            self._user_conversation_events_tx(
                conn,
                conv,
                present_users,
                event_type="conversation.updated",
                events=events,
            )
            self._bot_conversation_events_tx(
                conn,
                conv,
                present_bots,
                event_type="conversation.updated",
                events=events,
            )
        if not can_stay_open:
            if (
                not place_ok
                or not present_users
                or any(
                    uid not in present_user_set
                    for uid in existing_user_set
                )
            ):
                reason = "user_left" if existing_user_set else "empty"
            else:
                reason = "empty"
            self._request_close_or_archive_tx(
                conn, conv, now_ms, reason, events
            )
            return

        changed = False
        new_users = [
            uid for uid in present_users if uid not in existing_user_set
        ]
        new_bots = [
            bid for bid in present_bots if bid not in existing_bot_set
        ]
        removed_bots = [
            bid for bid in existing_bots if bid not in present_bot_set
        ]
        conv_id = str(conv["id"])
        for uid in new_users:
            conn.execute(
                """
                INSERT OR IGNORE INTO conversation_members
                    (conversation_id, member_type, member_id,
                     member_role, joined_at)
                VALUES (?, 'user', ?, 'member', ?)
                """,
                (conv_id, str(uid), int(now_ms)),
            )
            conn.execute(
                "INSERT INTO world_chat_memberships("
                "conversation_id, actor_type, actor_id, joined_at, left_at"
                ") VALUES (?, 'user', ?, ?, NULL)",
                (conv_id, str(uid), int(now_ms)),
            )
            changed = True
        for bid in new_bots:
            conn.execute(
                """
                INSERT OR IGNORE INTO conversation_members
                    (conversation_id, member_type, member_id,
                     member_role, joined_at)
                VALUES (?, 'bot', ?, 'member', ?)
                """,
                (conv_id, str(bid), int(now_ms)),
            )
            conn.execute(
                "INSERT INTO world_chat_memberships("
                "conversation_id, actor_type, actor_id, joined_at, left_at"
                ") VALUES (?, 'bot', ?, ?, NULL)",
                (conv_id, str(bid), int(now_ms)),
            )
            changed = True
        for bid in removed_bots:
            conn.execute(
                "DELETE FROM conversation_members "
                "WHERE conversation_id = ? AND member_type = 'bot' "
                "AND member_id = ?",
                (conv_id, str(bid)),
            )
            conn.execute(
                "UPDATE world_chat_memberships SET left_at = ? "
                "WHERE conversation_id = ? AND actor_type = 'bot' "
                "AND actor_id = ? AND left_at IS NULL",
                (int(now_ms), conv_id, str(bid)),
            )
            changed = True
        if not changed:
            return
        conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (int(now_ms), conv_id),
        )
        row = conn.execute(
            "SELECT * FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if row is None:
            return
        updated = dict(row)
        self._user_conversation_events_tx(
            conn,
            updated,
            present_users,
            event_type="conversation.updated",
            events=events,
        )
        self._bot_conversation_events_tx(
            conn,
            updated,
            present_bots,
            event_type="conversation.updated",
            events=events,
        )

    def _maybe_create_chat_for_place_tx(
        self,
        conn: Any,
        place: Mapping[str, Any],
        now_ms: int,
        events: list[dict[str, Any]],
    ) -> None:
        place_id = str(place["id"])
        users, bots = self.place_present_actors_tx(
            conn, place_id, now_ms
        )
        if not users or not bots:
            return
        suppressed = self._get_suppression_tx(conn, place_id)
        if suppressed is not None:
            current_keys = self._actor_keys(users, bots)
            if current_keys - suppressed:
                self.clear_suppression_tx(conn, place_id)
            else:
                if current_keys != suppressed:
                    self._set_suppression_tx(
                        conn, place_id, current_keys, now_ms
                    )
                return
        if self._active_world_chat_tx(conn, place_id) is not None:
            return
        self._create_world_chat_tx(
            conn, place, users, bots, now_ms, events
        )

    def _reconcile_suppressions_tx(
        self, conn: Any, now_ms: int
    ) -> None:
        rows = conn.execute(
            "SELECT key, value FROM app_settings WHERE key LIKE ?",
            (f"{SUPPRESS_KEY_PREFIX}%",),
        ).fetchall()
        for row in rows:
            key = str(row["key"] or "")
            place_id = key[len(SUPPRESS_KEY_PREFIX) :]
            if not place_id:
                continue
            try:
                parsed = json.loads(str(row["value"] or "[]"))
            except (TypeError, ValueError):
                parsed = []
            stored = (
                {str(item) for item in parsed if str(item or "").strip()}
                if isinstance(parsed, list)
                else set()
            )
            users, bots = self.place_present_actors_tx(
                conn, place_id, now_ms
            )
            current = self._actor_keys(users, bots)
            if current - stored:
                self.clear_suppression_tx(conn, place_id)
            elif current != stored:
                self._set_suppression_tx(
                    conn, place_id, current, now_ms
                )

    def reconcile_world_chats_tx(
        self,
        conn: Any,
        now_ms: int,
        events: list[dict[str, Any]],
    ) -> None:
        self._reconcile_suppressions_tx(conn, now_ms)
        active_rows = conn.execute(
            "SELECT * FROM conversations WHERE kind = 'world' "
            "AND archived_at IS NULL ORDER BY created_at ASC, id ASC"
        ).fetchall()
        for raw in active_rows:
            self._reconcile_existing_chat_tx(
                conn, dict(raw), now_ms, events
            )
        candidate_rows = conn.execute(
            """
            SELECT p.* FROM world_places p
            WHERE p.visibility = 'open'
              AND COALESCE(p.scope, 'local') = 'local'
              AND EXISTS (
                  SELECT 1 FROM world_actors u
                  WHERE u.place_id = p.id AND u.actor_type = 'user'
                    AND COALESCE(u.movement_state, 'present') = 'present'
                    AND (u.expires_at IS NULL OR u.expires_at > ?)
              )
              AND EXISTS (
                  SELECT 1 FROM world_actors b
                  WHERE b.place_id = p.id AND b.actor_type = 'bot'
                    AND COALESCE(b.movement_state, 'present') = 'present'
                    AND (b.expires_at IS NULL OR b.expires_at > ?)
                    AND NOT EXISTS (
                        SELECT 1 FROM bots bb
                        WHERE bb.id = b.actor_id AND bb.enabled = 0
                    )
              )
            ORDER BY p.updated_at ASC, p.id ASC
            """,
            (int(now_ms), int(now_ms)),
        ).fetchall()
        for raw in candidate_rows:
            self._maybe_create_chat_for_place_tx(
                conn, dict(raw), now_ms, events
            )

    def suppress_place_after_end_tx(
        self,
        conn: Any,
        place_id: str,
        now_ms: int,
        events: list[dict[str, Any]],
    ) -> None:
        place_id = str(place_id or "").strip()
        if not place_id:
            return
        active_rows = conn.execute(
            "SELECT * FROM conversations WHERE kind = 'world' "
            "AND world_place_id = ? AND archived_at IS NULL",
            (place_id,),
        ).fetchall()
        if not active_rows:
            return
        for raw in active_rows:
            self._request_close_or_archive_tx(
                conn, dict(raw), now_ms, "ended", events
            )
        users, bots = self.place_present_actors_tx(
            conn, place_id, now_ms
        )
        self._set_suppression_tx(
            conn, place_id, self._actor_keys(users, bots), now_ms
        )

    def archive_all_world_chats(
        self, reason: str = "disabled", now_ms: int | None = None
    ) -> list[dict[str, Any]]:
        ts = int(now_ms if now_ms is not None else self.db._next_timestamp())
        archived: list[dict[str, Any]] = []
        with self.db._db_lock, self.db.conn:
            conn = self.db.conn
            rows = conn.execute(
                "SELECT * FROM conversations WHERE kind = 'world' "
                "AND archived_at IS NULL"
            ).fetchall()
            for raw in rows:
                conv = dict(raw)
                users, bots = self._conversation_member_ids_tx(
                    conn, str(conv["id"])
                )
                conn.execute(
                    "UPDATE conversations SET archived_at = ?, "
                    "archive_reason = ?, closing_at = NULL, "
                    "closing_reason = NULL, updated_at = ? WHERE id = ? "
                    "AND archived_at IS NULL",
                    (ts, str(reason), ts, str(conv["id"])),
                )
                conn.execute(
                    "UPDATE world_chat_memberships SET left_at = ? "
                    "WHERE conversation_id = ? AND left_at IS NULL",
                    (ts, str(conv["id"])),
                )
                archived.append(
                    {
                        "conversationId": str(conv["id"]),
                        "reason": str(reason),
                        "archivedAt": ts,
                        "userIds": users,
                        "botIds": bots,
                    }
                )
        return archived


__all__ = ["SUPPRESS_KEY_PREFIX", "WorldChatManager"]
