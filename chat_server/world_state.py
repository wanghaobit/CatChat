"""Authoritative shared world state and co-presence arbitration engine."""

from __future__ import annotations

import json
import re
import time
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import ServerConfig
from .db import ChatDatabase
from .errors import ApiError, forbidden, not_found, validation_error

TIER_DEFAULT_TTL_MINUTES = {
    "transient": 15,
    "activity": 90,
    "stable": 240,
}
TIER_MAX_TTL_MINUTES = {
    "transient": 45,
    "activity": 480,
    "stable": 720,
}
USER_NOTE_DEFAULT_TTL_MINUTES = 120
COALESCE_WINDOW_MS = 15 * 60 * 1000
_HHMM_RE = re.compile(r"^(\d{2}):(\d{2})$")


def _parse_hhmm(value: Any, *, allow_24: bool = True) -> int | None:
    text = str(value or "").strip()
    match = _HHMM_RE.match(text)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2))
    if minute > 59:
        return None
    if hour == 24:
        if minute != 0 or not allow_24:
            return None
        return 24 * 60
    if hour < 0 or hour > 23:
        return None
    return hour * 60 + minute


def _normalize_text(value: str) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _text_overlap(left: str, right: str) -> bool:
    a = _normalize_text(left)
    b = _normalize_text(right)
    if not a or not b:
        return False
    if a == b or a in b or b in a:
        return True
    if len(a) >= 2 and len(b) >= 2:
        shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
        for index in range(len(shorter) - 1):
            piece = shorter[index : index + 2]
            if piece.strip() and piece in longer:
                return True
    return False


def _get_zone(tz_name: str | None) -> Any:
    name = str(tz_name or "").strip()
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    try:
        return datetime.now().astimezone().tzinfo
    except Exception:  # noqa: BLE001
        return None


def _local_minute(now_ms: Any, tz_name: str | None) -> int:
    if isinstance(now_ms, str) and ":" in now_ms:
        parsed = _parse_hhmm(now_ms)
        if parsed is not None:
            return parsed % (24 * 60)
    zone = _get_zone(tz_name)
    timestamp = float(now_ms or 0) / 1000.0
    if zone is None:
        dt = datetime.fromtimestamp(timestamp)
    else:
        dt = datetime.fromtimestamp(timestamp, tz=zone)
    return dt.hour * 60 + dt.minute


def _parse_routine_raw(actor: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw: Any = actor.get("routine_json")
    if raw is None:
        raw = actor.get("routineSlots")
    if raw is None:
        raw = actor.get("routine_slots", [])
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = []
    if not isinstance(raw, list):
        return []
    slots: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        start = _parse_hhmm(item.get("start"), allow_24=False)
        end = _parse_hhmm(item.get("end"), allow_24=True)
        location = str(item.get("location") or "").strip()
        activity = str(item.get("activity") or "").strip()
        if start is None or end is None or not location or not activity:
            continue
        if start == end:
            continue
        slots.append(
            {
                "start": str(item.get("start")).strip(),
                "end": str(item.get("end")).strip(),
                "location": location[:40],
                "activity": activity[:40],
            }
        )
        if len(slots) >= 6:
            break
    return slots


def validate_routine_slots(slots: Any) -> list[dict[str, Any]]:
    """Validate and canonicalize 0..6 HH:MM routine slots."""

    if not isinstance(slots, list):
        raise validation_error("routineSlots 必须是数组")
    if len(slots) > 6:
        raise validation_error("routineSlots 最多 6 条")
    result: list[dict[str, Any]] = []
    for item in slots:
        if not isinstance(item, Mapping):
            raise validation_error("routineSlots 的每一项必须是对象")
        start = _parse_hhmm(item.get("start"), allow_24=False)
        end = _parse_hhmm(item.get("end"), allow_24=True)
        if start is None or end is None or start == end:
            raise validation_error("routineSlots 时间必须是合法的 HH:MM")
        raw_location = item.get("location")
        raw_activity = item.get("activity")
        location = _clean_field(raw_location, "location", 40)
        activity = _clean_field(raw_activity, "activity", 40)
        result.append(
            {
                "start": str(item.get("start")).strip(),
                "end": str(item.get("end")).strip(),
                "location": location,
                "activity": activity,
            }
        )
    return result


def _clean_field(
    value: Any,
    field_name: str,
    max_len: int = 40,
    *,
    allow_empty: bool = False,
) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\r", " ").replace("\n", " ").strip()
    text = " ".join(text.split())
    if not text:
        if allow_empty:
            return ""
        raise validation_error(f"{field_name} 不能为空")
    if len(text) > max_len:
        raise validation_error(f"{field_name} 不能超过 {max_len} 个字符")
    return text


def resolve_routine_baseline(
    actor: Mapping[str, Any] | None,
    now_ms: Any,
    tz_name: str | None = None,
) -> tuple[str, str, str]:
    """Resolve scheduled routine/home baseline for an actor row."""

    row = dict(actor or {})
    local_minute = _local_minute(now_ms, tz_name or row.get("timezone"))
    for slot in _parse_routine_raw(row):
        start = _parse_hhmm(slot.get("start"), allow_24=False)
        end = _parse_hhmm(slot.get("end"), allow_24=True)
        if start is None or end is None:
            continue
        if start < end:
            matched = start <= local_minute < end
        else:
            matched = local_minute >= start or local_minute < end
        if matched:
            return (
                str(slot.get("location") or "unknown"),
                str(slot.get("activity") or "unknown"),
                "routine",
            )
    home_location = str(
        row.get("home_location") or row.get("homeLocation") or ""
    ).strip()
    if home_location:
        home_activity = str(
            row.get("home_activity") or row.get("homeActivity") or ""
        ).strip()
        return (
            home_location,
            home_activity or "在家待着",
            "routine",
        )
    return ("unknown", "unknown", "unknown")


def _parse_json_obj(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if not value:
        return {}
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError):
        return {}
    return dict(parsed) if isinstance(parsed, Mapping) else {}


def _parse_json_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return list(value)
    if not value:
        return []
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError):
        return []
    return list(parsed) if isinstance(parsed, list) else []


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class WorldStateArbitrator:
    """Single authoritative world state engine (Fog-of-War + lazy leases)."""

    def __init__(
        self,
        db: ChatDatabase,
        config: ServerConfig,
        clock: Any = None,
    ) -> None:
        self.db = db
        self.config = config
        self.clock = clock

    # ------------------------------------------------------------------
    # Clock / timezone helpers
    # ------------------------------------------------------------------
    def _now(self, explicit_ms: int | None = None) -> int:
        if explicit_ms is not None:
            return int(explicit_ms)
        if callable(self.clock):
            return int(self.clock())
        if isinstance(self.clock, (int, float)):
            return int(self.clock)
        return int(time.time() * 1000)

    def _tz_for_actor(
        self,
        actor_type: str,
        actor_id: str,
        tz_map: Mapping[Any, Any] | None = None,
        explicit: str | None = None,
    ) -> str:
        if explicit:
            return str(explicit)
        if tz_map:
            for key in (
                f"{actor_type}:{actor_id}",
                actor_id,
                (actor_type, actor_id),
                (actor_id,),
            ):
                try:
                    value = tz_map.get(key)  # type: ignore[arg-type]
                except Exception:  # noqa: BLE001
                    value = None
                if value:
                    return str(value)
        if actor_type == "user":
            user = self.db.get_user(actor_id)
            if user and str(user.get("timezone") or "").strip():
                return str(user["timezone"]).strip()
        return str(self.config.default_timezone or "")

    def _baseline_for_row(
        self,
        row: Mapping[str, Any] | None,
        now_ms: int,
        tz_map: Mapping[Any, Any] | None = None,
        explicit_tz: str | None = None,
    ) -> tuple[str, str, str]:
        data = dict(row or {})
        actor_type = str(data.get("actor_type") or "bot")
        actor_id = str(data.get("actor_id") or "")
        tz_name = self._tz_for_actor(
            actor_type, actor_id, tz_map, explicit_tz
        )
        return resolve_routine_baseline(data, now_ms, tz_name)

    @staticmethod
    def resolve_routine_baseline(
        actor: Mapping[str, Any] | None,
        now_ms: Any,
        tz_name: str | None = None,
    ) -> tuple[str, str, str]:
        return resolve_routine_baseline(actor, now_ms, tz_name)

    # ------------------------------------------------------------------
    # Internal DB helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _actor_key(actor_type: str, actor_id: str) -> str:
        return f"{actor_type}:{actor_id}"

    @staticmethod
    def _parse_actor_key(key: str) -> tuple[str, str]:
        text = str(key or "").strip()
        if ":" not in text:
            return ("", "")
        actor_type, actor_id = text.split(":", 1)
        return (actor_type.strip().lower(), actor_id.strip())

    @staticmethod
    def _row_dict(row: Any) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    def _fetch_actor(
        self,
        conn: Any,
        actor_type: str,
        actor_id: str,
    ) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM world_actors "
            "WHERE actor_type = ? AND actor_id = ?",
            (actor_type, actor_id),
        ).fetchone()
        return self._row_dict(row)

    def _ensure_actor_row(
        self,
        conn: Any,
        actor_type: str,
        actor_id: str,
        now_ms: int,
    ) -> dict[str, Any]:
        row = self._fetch_actor(conn, actor_type, actor_id)
        if row is not None:
            return row
        conn.execute(
            "INSERT OR IGNORE INTO world_actors("
            "actor_type, actor_id, scene_id, personal_location, "
            "personal_activity, tier, confidence, home_location, "
            "home_activity, routine_json, prev_stable_location, "
            "prev_stable_activity, last_transition_note, "
            "last_source_message_id, updated_at, expires_at"
            ") VALUES (?, ?, NULL, 'unknown', 'unknown', 'unknown', "
            "'unknown', '', '', '[]', NULL, NULL, '', NULL, ?, NULL)",
            (actor_type, actor_id, now_ms),
        )
        row = self._fetch_actor(conn, actor_type, actor_id)
        assert row is not None
        return row

    def _display_name(
        self, conn: Any, actor_type: str, actor_id: str
    ) -> str:
        if actor_type == "bot":
            row = conn.execute(
                "SELECT display_name FROM bots WHERE id = ?", (actor_id,)
            ).fetchone()
            if row is not None and str(row["display_name"] or "").strip():
                return str(row["display_name"])
        elif actor_type == "user":
            row = conn.execute(
                "SELECT display_name FROM users WHERE id = ?", (actor_id,)
            ).fetchone()
            if row is not None and str(row["display_name"] or "").strip():
                return str(row["display_name"])
        return actor_id

    def _scene_member_rows(
        self, conn: Any, scene_id: str
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM world_actors WHERE scene_id = ? "
            "ORDER BY updated_at ASC, actor_type ASC, actor_id ASC",
            (scene_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def _insert_transition(
        self,
        conn: Any,
        now_ms: int,
        actor_type: str,
        actor_id: str,
        event_kind: str,
        *,
        scene_id: str | None = None,
        proposal_id: str | None = None,
        summary: str = "",
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        conn.execute(
            "INSERT INTO world_transitions("
            "ts, actor_type, actor_id, event_kind, scene_id, proposal_id, "
            "summary, detail_json"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(now_ms),
                str(actor_type),
                str(actor_id),
                str(event_kind),
                scene_id,
                proposal_id,
                str(summary or ""),
                _json_dump(dict(detail or {})),
            ),
        )

    @staticmethod
    def _make_event(
        event_type: str,
        bot_ids: list[str],
        **fields: Any,
    ) -> dict[str, Any]:
        recipients = [str(item) for item in bot_ids if str(item or "").strip()]
        event: dict[str, Any] = {
            "type": event_type,
            "passiveOnly": True,
            "passive_only": True,
            "silent": True,
            "botIds": recipients,
            "recipientBotIds": recipients,
        }
        event.update(fields)
        return event

    def _actor_effective_state(
        self,
        conn: Any,
        actor: Mapping[str, Any],
        now_ms: int,
        tz_map: Mapping[Any, Any] | None = None,
        explicit_tz: str | None = None,
    ) -> tuple[str, str, str, str, dict[str, Any] | None]:
        scene_id = str(actor.get("scene_id") or "").strip()
        scene = None
        if scene_id:
            scene_row = conn.execute(
                "SELECT * FROM world_scenes WHERE id = ?", (scene_id,)
            ).fetchone()
            if scene_row is not None:
                scene = dict(scene_row)
            if scene is not None and scene.get("status") != "active":
                scene = None
                scene_id = ""
        baseline = self._baseline_for_row(
            actor, now_ms, tz_map, explicit_tz=explicit_tz
        )
        if scene is not None:
            mode = str(scene.get("mode") or "physical")
            if mode == "physical":
                location = str(scene.get("location") or "unknown")
                activity = str(scene.get("activity") or "unknown")
            else:
                stored_loc = str(actor.get("personal_location") or "").strip()
                if stored_loc and stored_loc != "unknown":
                    location = stored_loc
                elif baseline[0] != "unknown":
                    location = baseline[0]
                else:
                    location = "unknown"
                activity = str(scene.get("activity") or "unknown")
            tier = str(scene.get("tier") or "activity")
            confidence = "authoritative"
            return location, activity, tier, confidence, scene
        tier = str(actor.get("tier") or "unknown")
        confidence = str(actor.get("confidence") or "unknown")
        personal_loc = str(actor.get("personal_location") or "unknown").strip()
        personal_act = str(actor.get("personal_activity") or "unknown").strip()
        if (
            tier in {"transient", "activity", "stable"}
            and confidence in {"authoritative", "inferred"}
            and personal_loc
            and personal_loc != "unknown"
        ):
            return (
                personal_loc,
                personal_act or "unknown",
                tier,
                confidence,
                None,
            )
        if baseline[0] != "unknown":
            baseline_tier = "stable"
            return (
                baseline[0],
                baseline[1],
                baseline_tier,
                baseline[2],
                None,
            )
        return ("unknown", "unknown", "unknown", "unknown", None)

    # ------------------------------------------------------------------
    # Lazy clock materialization
    # ------------------------------------------------------------------
    def _materialize_tx(
        self,
        conn: Any,
        now_ms: int,
        tz_map: Mapping[Any, Any] | None = None,
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []

        # 1) Expire waiting proposals.
        expired_proposals = conn.execute(
            "SELECT * FROM world_proposals "
            "WHERE status = 'proposed' AND expires_at <= ?",
            (now_ms,),
        ).fetchall()
        for row_raw in expired_proposals:
            row = dict(row_raw)
            proposal_id = str(row["id"])
            conn.execute(
                "UPDATE world_proposals SET status = 'expired', "
                "updated_at = ?, resolved_at = ? "
                "WHERE id = ? AND status = 'proposed'",
                (now_ms, now_ms, proposal_id),
            )
            self._insert_transition(
                conn,
                now_ms,
                str(row["proposer_type"]),
                str(row["proposer_id"]),
                "proposal_expire",
                proposal_id=proposal_id,
                summary=f"提案 {proposal_id} 超时过期",
                detail={"conversationId": row["conversation_id"]},
            )
            if str(row["proposer_type"]) == "bot":
                events.append(
                    self._make_event(
                        "world.proposal.resolved",
                        [str(row["proposer_id"])],
                        proposalId=proposal_id,
                        status="expired",
                        reason="expired",
                        conversationId=str(row.get("conversation_id") or ""),
                        notes=[],
                    )
                )

        # 2) Expire active scenes and smoothly return members to baseline.
        expired_scenes = conn.execute(
            "SELECT * FROM world_scenes "
            "WHERE status = 'active' AND expires_at IS NOT NULL "
            "AND expires_at <= ?",
            (now_ms,),
        ).fetchall()
        for scene_raw in expired_scenes:
            scene = dict(scene_raw)
            scene_id = str(scene["id"])
            members = self._scene_member_rows(conn, scene_id)
            bot_members: list[str] = []
            for member in members:
                actor_type = str(member["actor_type"])
                actor_id = str(member["actor_id"])
                if actor_type == "bot":
                    bot_members.append(actor_id)
                baseline = self._baseline_for_row(
                    member, now_ms, tz_map
                )
                if baseline[0] != "unknown":
                    new_loc, new_act, new_conf = baseline
                    new_tier = "stable"
                else:
                    new_loc, new_act, new_conf = (
                        "unknown",
                        "unknown",
                        "unknown",
                    )
                    new_tier = "unknown"
                old_location = str(scene.get("location") or "")
                note = (
                    f"刚才去了{old_location}，现已回来"
                    if old_location
                    else "刚才的活动已结束，现已回来"
                )
                conn.execute(
                    "UPDATE world_actors SET scene_id = NULL, "
                    "personal_location = ?, personal_activity = ?, "
                    "tier = ?, confidence = ?, "
                    "prev_stable_location = NULL, "
                    "prev_stable_activity = NULL, "
                    "last_transition_note = ?, updated_at = ?, "
                    "expires_at = NULL WHERE actor_type = ? AND actor_id = ?",
                    (
                        new_loc,
                        new_act,
                        new_tier,
                        new_conf,
                        note,
                        now_ms,
                        actor_type,
                        actor_id,
                    ),
                )
                self._insert_transition(
                    conn,
                    now_ms,
                    actor_type,
                    actor_id,
                    "scene_expire",
                    scene_id=scene_id,
                    summary=note,
                    detail={"location": new_loc, "activity": new_act},
                )
            conn.execute(
                "UPDATE world_scenes SET status = 'ended', "
                "version = version + 1, updated_at = ? WHERE id = ?",
                (now_ms, scene_id),
            )
            self._insert_transition(
                conn,
                now_ms,
                str(scene["created_by_type"]),
                str(scene["created_by_id"]),
                "scene_expire",
                scene_id=scene_id,
                summary=f"共享场景「{scene['location']}」已自然结束",
                detail={
                    "mode": scene["mode"],
                    "activity": scene["activity"],
                },
            )
            if bot_members:
                events.append(
                    self._make_event(
                        "world.scene.updated",
                        bot_members,
                        sceneId=scene_id,
                        conversationId=str(scene.get("conversation_id") or ""),
                        mode=str(scene.get("mode") or "physical"),
                        location=str(scene.get("location") or ""),
                        activity=str(scene.get("activity") or ""),
                        tier=str(scene.get("tier") or "activity"),
                        status="ended",
                        reason="scene_expired",
                        message=(
                            f"[场景变化] 位于{scene['location']}的"
                            f"{scene['activity']}活动已结束"
                        ),
                    )
                )

        # 3) Expire stand-alone actor leases (including inferred user notes).
        expired_actors = conn.execute(
            "SELECT * FROM world_actors WHERE scene_id IS NULL "
            "AND expires_at IS NOT NULL AND expires_at <= ?",
            (now_ms,),
        ).fetchall()
        for row_raw in expired_actors:
            row = dict(row_raw)
            actor_type = str(row["actor_type"])
            actor_id = str(row["actor_id"])
            old_loc = str(row.get("personal_location") or "unknown")
            old_act = str(row.get("personal_activity") or "unknown")
            tier = str(row.get("tier") or "unknown")
            confidence = str(row.get("confidence") or "unknown")
            baseline = self._baseline_for_row(row, now_ms, tz_map)
            if actor_type == "user" and confidence == "inferred":
                new_loc, new_act = "unknown", "unknown"
                new_tier, new_conf = "unknown", "unknown"
                note = "刚才提到的近况已过期"
            elif tier == "transient":
                prev_loc = str(row.get("prev_stable_location") or "").strip()
                prev_act = str(row.get("prev_stable_activity") or "").strip()
                started_at = int(
                    row.get("updated_at") or now_ms
                )
                baseline_start = self._baseline_for_row(
                    row, started_at, tz_map
                )
                crossed_slot = (
                    baseline_start[0] != baseline[0]
                    or baseline_start[1] != baseline[1]
                )
                if crossed_slot and baseline[0] != "unknown":
                    new_loc, new_act, new_conf = baseline
                    new_tier = "stable"
                elif prev_loc and prev_loc != "unknown":
                    new_loc = prev_loc
                    new_act = prev_act or "unknown"
                    if (
                        baseline[0] != "unknown"
                        and baseline[0] == new_loc
                        and baseline[1] == new_act
                    ):
                        new_conf = baseline[2]
                    else:
                        new_conf = "authoritative"
                    new_tier = "stable"
                elif baseline[0] != "unknown":
                    new_loc, new_act, new_conf = baseline
                    new_tier = "stable"
                else:
                    new_loc, new_act = "unknown", "unknown"
                    new_conf, new_tier = "unknown", "unknown"
                note = (
                    f"刚才去了{old_loc}，现已回来"
                    if old_loc and old_loc != "unknown"
                    else "刚才的状态已结束"
                )
            else:
                if baseline[0] != "unknown":
                    new_loc, new_act, new_conf = baseline
                    new_tier = "stable"
                else:
                    new_loc, new_act = "unknown", "unknown"
                    new_conf, new_tier = "unknown", "unknown"
                note = (
                    f"刚才去了{old_loc}，现已回来"
                    if old_loc and old_loc != "unknown"
                    else "刚才的状态已结束"
                )
            conn.execute(
                "UPDATE world_actors SET personal_location = ?, "
                "personal_activity = ?, tier = ?, confidence = ?, "
                "prev_stable_location = NULL, prev_stable_activity = NULL, "
                "last_transition_note = ?, updated_at = ?, "
                "expires_at = NULL WHERE actor_type = ? AND actor_id = ?",
                (
                    new_loc,
                    new_act,
                    new_tier,
                    new_conf,
                    note,
                    now_ms,
                    actor_type,
                    actor_id,
                ),
            )
            self._insert_transition(
                conn,
                now_ms,
                actor_type,
                actor_id,
                "solo_update",
                summary=note,
                detail={
                    "expiredTier": tier,
                    "expiredLocation": old_loc,
                    "expiredActivity": old_act,
                },
            )
        return events

    def materialize_world(
        self,
        now_ms: int | None = None,
        tz_map: Mapping[Any, Any] | None = None,
    ) -> list[dict[str, Any]]:
        now = self._now(now_ms)
        with self.db._db_lock, self.db.conn:
            return self._materialize_tx(self.db.conn, now, tz_map)

    # ------------------------------------------------------------------
    # Fog-of-War projection
    # ------------------------------------------------------------------
    def _active_scene(
        self, conn: Any, actor: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        scene_id = str(actor.get("scene_id") or "").strip()
        if not scene_id:
            return None
        row = conn.execute(
            "SELECT * FROM world_scenes WHERE id = ?", (scene_id,)
        ).fetchone()
        if row is None:
            return None
        scene = dict(row)
        if scene.get("status") != "active":
            return None
        return scene

    def _scene_companions(
        self,
        conn: Any,
        scene_id: str,
        self_type: str,
        self_id: str,
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT actor_type, actor_id FROM world_actors "
            "WHERE scene_id = ? AND NOT (actor_type = ? AND actor_id = ?) "
            "ORDER BY updated_at ASC, actor_type ASC, actor_id ASC",
            (scene_id, self_type, self_id),
        ).fetchall()
        companions: list[dict[str, Any]] = []
        for row in rows:
            actor_type = str(row["actor_type"])
            actor_id = str(row["actor_id"])
            companions.append(
                {
                    "actorType": actor_type,
                    "actorId": actor_id,
                    "displayName": self._display_name(
                        conn, actor_type, actor_id
                    ),
                }
            )
        return companions

    def _proposal_summary(
        self,
        conn: Any,
        row: Mapping[str, Any],
        for_actor_type: str | None = None,
        for_actor_id: str | None = None,
    ) -> dict[str, Any]:
        responses = _parse_json_obj(row.get("responses_json"))
        targets = [
            str(item)
            for item in _parse_json_list(row.get("targets_json"))
        ]
        proposer_type = str(row.get("proposer_type") or "")
        proposer_id = str(row.get("proposer_id") or "")
        proposer_key = self._actor_key(proposer_type, proposer_id)
        accepted_names: list[str] = []
        proposer_name = self._display_name(
            conn, proposer_type, proposer_id
        )
        if proposer_name:
            accepted_names.append(proposer_name)
        for key in targets:
            decision = str(
                (responses.get(key) or {}).get("decision") or ""
            ).lower()
            if decision == "accept":
                actor_type, actor_id = self._parse_actor_key(key)
                name = self._display_name(conn, actor_type, actor_id)
                if name and name not in accepted_names:
                    accepted_names.append(name)
        my_key = (
            self._actor_key(for_actor_type, for_actor_id)
            if for_actor_type and for_actor_id
            else None
        )
        my_status = "pending"
        if my_key:
            if my_key in responses:
                my_status = str(
                    (responses.get(my_key) or {}).get("decision")
                    or "pending"
                )
            elif my_key == proposer_key:
                my_status = "accept"
        return {
            "id": str(row["id"]),
            "conversationId": str(row.get("conversation_id") or ""),
            "triggerMessageId": row.get("trigger_message_id"),
            "proposerType": proposer_type,
            "proposerId": proposer_id,
            "proposerName": proposer_name,
            "mode": str(row.get("mode") or "physical"),
            "location": str(row.get("location") or ""),
            "activity": str(row.get("activity") or ""),
            "ttlMinutes": int(row.get("ttl_minutes") or 0),
            "joinPolicy": str(row.get("join_policy") or "partial_ok"),
            "status": str(row.get("status") or "proposed"),
            "targets": targets,
            "responses": responses,
            "committedSceneId": row.get("committed_scene_id"),
            "createdAt": int(row.get("created_at") or 0),
            "updatedAt": int(row.get("updated_at") or 0),
            "expiresAt": int(row.get("expires_at") or 0),
            "resolvedAt": row.get("resolved_at"),
            "myStatus": my_status,
            "acceptedNames": accepted_names,
        }

    def _scene_view(
        self,
        conn: Any,
        scene: Mapping[str, Any],
        viewer_type: str | None = None,
        viewer_id: str | None = None,
    ) -> dict[str, Any]:
        scene_id = str(scene["id"])
        members = self._scene_member_rows(conn, scene_id)
        member_views = [
            {
                "actorType": str(item["actor_type"]),
                "actorId": str(item["actor_id"]),
                "displayName": self._display_name(
                    conn, str(item["actor_type"]), str(item["actor_id"])
                ),
            }
            for item in members
        ]
        companions: list[dict[str, Any]] = []
        if viewer_type and viewer_id:
            for item in member_views:
                if (
                    item["actorType"] == viewer_type
                    and item["actorId"] == viewer_id
                ):
                    continue
                companions.append(dict(item))
        return {
            "id": scene_id,
            "mode": str(scene.get("mode") or "physical"),
            "location": str(scene.get("location") or ""),
            "activity": str(scene.get("activity") or ""),
            "tier": str(scene.get("tier") or "activity"),
            "status": str(scene.get("status") or "active"),
            "conversationId": str(scene.get("conversation_id") or "") or None,
            "triggerMessageId": scene.get("trigger_message_id"),
            "createdByType": str(scene.get("created_by_type") or ""),
            "createdById": str(scene.get("created_by_id") or ""),
            "version": int(scene.get("version") or 1),
            "createdAt": int(scene.get("created_at") or 0),
            "updatedAt": int(scene.get("updated_at") or 0),
            "expiresAt": scene.get("expires_at"),
            "members": member_views,
            "companions": companions,
        }

    def _build_view_tx(
        self,
        conn: Any,
        actor_type: str,
        actor_id: str,
        now_ms: int,
        tz_name: str | None = None,
        tz_map: Mapping[Any, Any] | None = None,
    ) -> dict[str, Any]:
        row = self._fetch_actor(conn, actor_type, actor_id)
        if row is None:
            row = {
                "actor_type": actor_type,
                "actor_id": actor_id,
                "scene_id": None,
                "personal_location": "unknown",
                "personal_activity": "unknown",
                "tier": "unknown",
                "confidence": "unknown",
                "home_location": "",
                "home_activity": "",
                "routine_json": "[]",
                "prev_stable_location": None,
                "prev_stable_activity": None,
                "last_transition_note": "",
                "last_source_message_id": None,
                "updated_at": now_ms,
                "expires_at": None,
            }
        effective_tz = tz_name or self._tz_for_actor(
            actor_type, actor_id, tz_map
        )
        location, activity, tier, confidence, scene = (
            self._actor_effective_state(
                conn,
                row,
                now_ms,
                tz_map,
                explicit_tz=effective_tz,
            )
        )
        routine_slots = _parse_routine_raw(row)
        home_location = str(row.get("home_location") or "")
        home_activity = str(row.get("home_activity") or "")
        personal_loc = str(
            row.get("personal_location") or "unknown"
        ).strip()
        personal_act = str(
            row.get("personal_activity") or "unknown"
        ).strip()
        if not personal_loc or personal_loc == "unknown":
            personal_loc = location
        if not personal_act or personal_act == "unknown":
            personal_act = activity
        scene_view = None
        if scene is not None:
            scene_view = self._scene_view(
                conn, scene, actor_type, actor_id
            )
        pending: list[dict[str, Any]] = []
        self_key = self._actor_key(actor_type, actor_id)
        proposal_rows = conn.execute(
            "SELECT * FROM world_proposals "
            "WHERE status = 'proposed' ORDER BY created_at DESC, id DESC"
        ).fetchall()
        for proposal_raw in proposal_rows:
            proposal = dict(proposal_raw)
            targets = [
                str(item)
                for item in _parse_json_list(
                    proposal.get("targets_json")
                )
            ]
            proposer_key = self._actor_key(
                str(proposal.get("proposer_type") or ""),
                str(proposal.get("proposer_id") or ""),
            )
            if self_key != proposer_key and self_key not in targets:
                continue
            pending.append(
                self._proposal_summary(
                    conn, proposal, actor_type, actor_id
                )
            )
        return {
            "enabled": True,
            "nowMs": int(now_ms),
            "self": {
                "actorType": actor_type,
                "actorId": actor_id,
                "displayName": self._display_name(
                    conn, actor_type, actor_id
                ),
                "location": location,
                "activity": activity,
                "personalLocation": personal_loc,
                "personalActivity": personal_act,
                "tier": tier,
                "confidence": confidence,
                "homeLocation": home_location,
                "homeActivity": home_activity,
                "routineSlots": routine_slots,
                "needsHomeSetup": bool(
                    actor_type == "bot"
                    and not home_location.strip()
                    and not routine_slots
                ),
                "lastTransitionNote": str(
                    row.get("last_transition_note") or ""
                ),
                "updatedAt": int(row.get("updated_at") or now_ms),
                "expiresAt": row.get("expires_at"),
            },
            "scene": scene_view,
            "pendingProposals": pending,
        }

    def project_actor_view(
        self,
        actor_type: str,
        actor_id: str,
        now_ms: int | None = None,
        tz_name: str | None = None,
    ) -> dict[str, Any]:
        view, _events = self.project_view_with_events(
            actor_type, actor_id, now_ms, tz_name
        )
        return view

    def project_view_with_events(
        self,
        actor_type: str,
        actor_id: str,
        now_ms: int | None = None,
        tz_name: str | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        now = self._now(now_ms)
        with self.db._db_lock, self.db.conn:
            events = self._materialize_tx(self.db.conn, now)
            view = self._build_view_tx(
                self.db.conn,
                actor_type,
                actor_id,
                now,
                tz_name,
            )
            return view, events

    # ------------------------------------------------------------------
    # Scene membership helpers
    # ------------------------------------------------------------------
    def _leave_old_scene_tx(
        self,
        conn: Any,
        actor_row: Mapping[str, Any],
        now_ms: int,
        events: list[dict[str, Any]],
        *,
        reason: str = "scene_leave",
    ) -> str | None:
        old_scene_id = str(actor_row.get("scene_id") or "").strip()
        if not old_scene_id:
            return None
        old_scene_row = conn.execute(
            "SELECT * FROM world_scenes WHERE id = ?", (old_scene_id,)
        ).fetchone()
        old_scene = dict(old_scene_row) if old_scene_row is not None else None
        conn.execute(
            "UPDATE world_actors SET scene_id = NULL, updated_at = ? "
            "WHERE actor_type = ? AND actor_id = ?",
            (
                now_ms,
                str(actor_row["actor_type"]),
                str(actor_row["actor_id"]),
            ),
        )
        remaining = self._scene_member_rows(conn, old_scene_id)
        remaining_bot_ids = [
            str(item["actor_id"])
            for item in remaining
            if str(item["actor_type"]) == "bot"
        ]
        if remaining:
            conn.execute(
                "UPDATE world_scenes SET version = version + 1, "
                "updated_at = ? WHERE id = ?",
                (now_ms, old_scene_id),
            )
        else:
            conn.execute(
                "UPDATE world_scenes SET status = 'ended', "
                "version = version + 1, updated_at = ? WHERE id = ?",
                (now_ms, old_scene_id),
            )
        actor_name = self._display_name(
            conn,
            str(actor_row["actor_type"]),
            str(actor_row["actor_id"]),
        )
        if old_scene is not None and remaining_bot_ids:
            events.append(
                self._make_event(
                    "world.scene.updated",
                    remaining_bot_ids,
                    sceneId=old_scene_id,
                    conversationId=str(
                        old_scene.get("conversation_id") or ""
                    ),
                    mode=str(old_scene.get("mode") or "physical"),
                    location=str(old_scene.get("location") or ""),
                    activity=str(old_scene.get("activity") or ""),
                    tier=str(old_scene.get("tier") or "activity"),
                    status=(
                        "ended" if not remaining else "active"
                    ),
                    reason=reason,
                    actorId=str(actor_row["actor_id"]),
                    actorName=actor_name,
                    message=(
                        f"[场景变化] {actor_name}先离开"
                        f"{old_scene.get('location') or ''}了"
                    ),
                )
            )
        self._insert_transition(
            conn,
            now_ms,
            str(actor_row["actor_type"]),
            str(actor_row["actor_id"]),
            "scene_leave",
            scene_id=old_scene_id,
            summary=(
                f"{actor_name} 离开共享场景"
                f"「{old_scene.get('location') if old_scene else ''}」"
            ),
            detail={"remaining": len(remaining)},
        )
        return old_scene_id

    def _join_actor_to_scene_tx(
        self,
        conn: Any,
        actor_type: str,
        actor_id: str,
        scene: Mapping[str, Any],
        now_ms: int,
        tz_map: Mapping[Any, Any] | None,
        events: list[dict[str, Any]],
    ) -> None:
        actor = self._ensure_actor_row(conn, actor_type, actor_id, now_ms)
        scene_id = str(scene["id"])
        old_scene_id = str(actor.get("scene_id") or "").strip()
        if old_scene_id and old_scene_id != scene_id:
            self._leave_old_scene_tx(conn, actor, now_ms, events)
            actor = self._ensure_actor_row(
                conn, actor_type, actor_id, now_ms
            )
        if old_scene_id == scene_id:
            # Already a member; just refresh lease.
            conn.execute(
                "UPDATE world_actors SET expires_at = ?, updated_at = ? "
                "WHERE actor_type = ? AND actor_id = ?",
                (
                    scene.get("expires_at"),
                    now_ms,
                    actor_type,
                    actor_id,
                ),
            )
            return
        mode = str(scene.get("mode") or "physical")
        location = str(scene.get("location") or "")
        activity = str(scene.get("activity") or "")
        if mode == "physical":
            personal_location = location
            personal_activity = activity
        else:
            existing_loc = str(actor.get("personal_location") or "").strip()
            baseline = self._baseline_for_row(actor, now_ms, tz_map)
            if existing_loc and existing_loc != "unknown":
                personal_location = existing_loc
            elif baseline[0] != "unknown":
                personal_location = baseline[0]
            elif str(actor.get("home_location") or "").strip():
                personal_location = str(actor["home_location"]).strip()
            else:
                personal_location = "unknown"
            existing_act = str(
                actor.get("personal_activity") or ""
            ).strip()
            personal_activity = (
                existing_act
                if existing_act and existing_act != "unknown"
                else activity
            )
        conn.execute(
            "UPDATE world_actors SET scene_id = ?, "
            "personal_location = ?, personal_activity = ?, "
            "tier = ?, confidence = 'authoritative', "
            "prev_stable_location = NULL, prev_stable_activity = NULL, "
            "last_transition_note = '', updated_at = ?, expires_at = ? "
            "WHERE actor_type = ? AND actor_id = ?",
            (
                scene_id,
                personal_location,
                personal_activity,
                str(scene.get("tier") or "activity"),
                now_ms,
                scene.get("expires_at"),
                actor_type,
                actor_id,
            ),
        )
        conn.execute(
            "UPDATE world_scenes SET version = version + 1, "
            "updated_at = ? WHERE id = ?",
            (now_ms, scene_id),
        )
        actor_name = self._display_name(conn, actor_type, actor_id)
        self._insert_transition(
            conn,
            now_ms,
            actor_type,
            actor_id,
            "scene_join",
            scene_id=scene_id,
            summary=f"{actor_name} 加入共享场景「{location}」",
            detail={"mode": mode, "activity": activity},
        )

    # ------------------------------------------------------------------
    # Single-actor presence update
    # ------------------------------------------------------------------
    def update_actor_presence(
        self,
        actor_type: str,
        actor_id: str,
        *,
        location: str | None = None,
        activity: str | None = None,
        tier: str | None = None,
        ttl_minutes: int | None = None,
        leave_scene: bool | None = None,
        home_location: str | None = None,
        home_activity: str | None = None,
        routine_slots: list[dict[str, Any]] | None = None,
        timezone: str | None = None,
        if_not_updated_since: int | None = None,
        source: str = "tool",
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        now = self._now(now_ms)
        actor_type = str(actor_type or "").strip().lower()
        actor_id = str(actor_id or "").strip()
        if actor_type not in {"bot", "user"} or not actor_id:
            raise validation_error("无效的 actor 身份")
        source_value = str(source or "tool").strip().lower()
        if source_value not in {"tool", "fallback"}:
            raise validation_error("source 必须是 tool 或 fallback")
        status_requested = location is not None or activity is not None
        normalized_routine: list[dict[str, Any]] | None = None
        if routine_slots is not None:
            normalized_routine = validate_routine_slots(routine_slots)
        with self.db._db_lock, self.db.conn:
            conn = self.db.conn
            events = self._materialize_tx(conn, now)
            existing = self._fetch_actor(conn, actor_type, actor_id)
            if (
                if_not_updated_since is not None
                and existing is not None
                and int(existing.get("updated_at") or 0)
                > int(if_not_updated_since)
            ):
                return {
                    "ok": True,
                    "ignored": True,
                    "reason": "stale_fallback_ignored",
                }
            row = self._ensure_actor_row(
                conn, actor_type, actor_id, now
            )
            old_scene_id = str(row.get("scene_id") or "").strip() or None
            left_scene_id: str | None = None
            if home_location is not None or home_activity is not None:
                home_loc_value = (
                    _clean_field(
                        home_location,
                        "homeLocation",
                        40,
                        allow_empty=True,
                    )
                    if home_location is not None
                    else str(row.get("home_location") or "")
                )
                home_act_value = (
                    _clean_field(
                        home_activity,
                        "homeActivity",
                        40,
                        allow_empty=True,
                    )
                    if home_activity is not None
                    else str(row.get("home_activity") or "")
                )
                conn.execute(
                    "UPDATE world_actors SET home_location = ?, "
                    "home_activity = ?, updated_at = ? "
                    "WHERE actor_type = ? AND actor_id = ?",
                    (
                        home_loc_value,
                        home_act_value,
                        now,
                        actor_type,
                        actor_id,
                    ),
                )
                self._insert_transition(
                    conn,
                    now,
                    actor_type,
                    actor_id,
                    "routine_set",
                    summary="更新常驻点",
                    detail={
                        "homeLocation": home_loc_value,
                        "homeActivity": home_act_value,
                    },
                )
                row = self._ensure_actor_row(
                    conn, actor_type, actor_id, now
                )
            if normalized_routine is not None:
                conn.execute(
                    "UPDATE world_actors SET routine_json = ?, "
                    "updated_at = ? "
                    "WHERE actor_type = ? AND actor_id = ?",
                    (
                        _json_dump(normalized_routine),
                        now,
                        actor_type,
                        actor_id,
                    ),
                )
                self._insert_transition(
                    conn,
                    now,
                    actor_type,
                    actor_id,
                    "routine_set",
                    summary=f"更新分时段作息（{len(normalized_routine)} 条）",
                    detail={"count": len(normalized_routine)},
                )
                row = self._ensure_actor_row(
                    conn, actor_type, actor_id, now
                )
            if status_requested:
                tier_value = str(tier or "activity").strip().lower()
                if tier_value not in TIER_DEFAULT_TTL_MINUTES:
                    raise validation_error(
                        "tier 必须是 transient、activity 或 stable"
                    )
                # Determine previous effective stable state for transient.
                old_effective_loc, old_effective_act, _, _, old_scene = (
                    self._actor_effective_state(
                        conn,
                        row,
                        now,
                        None,
                        explicit_tz=timezone,
                    )
                )
                if location is not None:
                    loc_value = _clean_field(location, "location", 40)
                elif row.get("personal_location") not in (
                    None,
                    "",
                    "unknown",
                ):
                    loc_value = str(row.get("personal_location"))
                elif old_effective_loc != "unknown":
                    loc_value = old_effective_loc
                else:
                    raise validation_error("location 不能为空")
                if activity is not None:
                    act_value = _clean_field(
                        activity, "activity", 40
                    )
                elif row.get("personal_activity") not in (
                    None,
                    "",
                    "unknown",
                ):
                    act_value = str(row.get("personal_activity"))
                elif old_effective_act != "unknown":
                    act_value = old_effective_act
                else:
                    raise validation_error("activity 不能为空")
                default_ttl = TIER_DEFAULT_TTL_MINUTES[tier_value]
                max_ttl = TIER_MAX_TTL_MINUTES[tier_value]
                if ttl_minutes is None:
                    ttl_value = default_ttl
                else:
                    ttl_value = max(
                        1, min(int(ttl_minutes), max_ttl)
                    )
                expires_at = now + ttl_value * 60 * 1000
                should_leave = False
                if old_scene_id and old_scene is not None:
                    if leave_scene is True:
                        should_leave = True
                    elif leave_scene is False:
                        should_leave = False
                    else:
                        should_leave = tier_value in {
                            "activity",
                            "stable",
                        }
                prev_loc = None
                prev_act = None
                if tier_value == "transient":
                    if (
                        str(row.get("tier") or "") == "transient"
                        and str(
                            row.get("prev_stable_location") or ""
                        ).strip()
                    ):
                        prev_loc = str(row["prev_stable_location"])
                        prev_act = str(
                            row.get("prev_stable_activity") or ""
                        )
                    elif (
                        old_effective_loc
                        and old_effective_loc != "unknown"
                    ):
                        prev_loc = old_effective_loc
                        prev_act = (
                            old_effective_act
                            if old_effective_act
                            and old_effective_act != "unknown"
                            else str(
                                row.get("home_activity") or ""
                            ).strip()
                            or None
                        )
                    else:
                        baseline = self._baseline_for_row(
                            row, now, None, explicit_tz=timezone
                        )
                        if baseline[0] != "unknown":
                            prev_loc = baseline[0]
                            prev_act = baseline[1]
                if should_leave and old_scene_id:
                    left_scene_id = self._leave_old_scene_tx(
                        conn,
                        row,
                        now,
                        events,
                        reason="presence_update",
                    )
                confidence = (
                    "inferred"
                    if source_value == "fallback"
                    else "authoritative"
                )
                scene_id_value = (
                    None if should_leave else (old_scene_id or None)
                )
                conn.execute(
                    "UPDATE world_actors SET scene_id = ?, "
                    "personal_location = ?, personal_activity = ?, "
                    "tier = ?, confidence = ?, "
                    "prev_stable_location = ?, "
                    "prev_stable_activity = ?, "
                    "last_transition_note = '', updated_at = ?, "
                    "expires_at = ? WHERE actor_type = ? "
                    "AND actor_id = ?",
                    (
                        scene_id_value,
                        loc_value,
                        act_value,
                        tier_value,
                        confidence,
                        prev_loc if tier_value == "transient" else None,
                        prev_act if tier_value == "transient" else None,
                        now,
                        expires_at,
                        actor_type,
                        actor_id,
                    ),
                )
                self._insert_transition(
                    conn,
                    now,
                    actor_type,
                    actor_id,
                    (
                        "fallback_update"
                        if source_value == "fallback"
                        else "solo_update"
                    ),
                    scene_id=scene_id_value,
                    summary=f"{loc_value}｜{act_value}",
                    detail={
                        "tier": tier_value,
                        "ttlMinutes": ttl_value,
                        "location": loc_value,
                        "activity": act_value,
                    },
                )
            view = self._build_view_tx(
                conn, actor_type, actor_id, now, timezone
            )
            return {
                **view,
                "view": view,
                "ok": True,
                "ignored": False,
                "leftSceneId": left_scene_id,
                "events": events,
            }

    # ------------------------------------------------------------------
    # Proposal target resolution / coalescing / commit
    # ------------------------------------------------------------------
    def _resolve_bot_actor(
        self, conn: Any, raw_id: str
    ) -> dict[str, Any]:
        key = str(raw_id or "").strip()
        if not key:
            raise validation_error("目标 Bot 不能为空")
        row = conn.execute(
            "SELECT * FROM bots WHERE id = ? OR account_id = ? LIMIT 1",
            (key, key),
        ).fetchone()
        if row is None:
            raise validation_error(f"找不到目标 Bot：{key}")
        return dict(row)

    def _resolve_user_actor(
        self,
        conn: Any,
        raw_id: str,
        conversation_id: str,
    ) -> dict[str, Any]:
        key = str(raw_id or "").strip()
        if key.lower() in {"", "current", "user", "me", "self", "我"}:
            members = conn.execute(
                "SELECT member_id FROM conversation_members "
                "WHERE conversation_id = ? AND member_type = 'user' "
                "ORDER BY joined_at ASC, member_id ASC",
                (conversation_id,),
            ).fetchall()
            user_ids = [str(row["member_id"]) for row in members]
            if len(user_ids) == 1:
                key = user_ids[0]
            elif user_ids:
                conv_row = conn.execute(
                    "SELECT created_by FROM conversations WHERE id = ?",
                    (conversation_id,),
                ).fetchone()
                creator = (
                    str(conv_row["created_by"])
                    if conv_row is not None
                    else ""
                )
                if creator in user_ids:
                    key = creator
                else:
                    raise validation_error("无法确定当前用户")
            else:
                raise validation_error("无法确定当前用户")
        row = conn.execute(
            "SELECT * FROM users WHERE id = ? OR username = ? LIMIT 1",
            (key, key),
        ).fetchone()
        if row is None:
            raise validation_error(f"找不到目标用户：{key}")
        return dict(row)

    def _resolve_current_user_tx(
        self, conn: Any, conversation_id: str
    ) -> dict[str, Any]:
        return self._resolve_user_actor(conn, "current", conversation_id)

    def _canonical_targets_tx(
        self,
        conn: Any,
        conversation_id: str,
        raw_targets: list[Any] | None,
        *,
        proposer_type: str,
        proposer_id: str,
        caller_bot_id: str,
        proposer_is_user: bool,
    ) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for item in raw_targets or []:
            if isinstance(item, Mapping):
                actor_type = str(
                    item.get("actor_type")
                    or item.get("actorType")
                    or item.get("type")
                    or ""
                ).strip().lower()
                actor_id = str(
                    item.get("actor_id")
                    or item.get("actorId")
                    or item.get("id")
                    or ""
                ).strip()
            elif isinstance(item, str):
                text = item.strip()
                if ":" in text:
                    actor_type, actor_id = text.split(":", 1)
                else:
                    actor_type, actor_id = "bot", text
                actor_type = actor_type.strip().lower()
                actor_id = actor_id.strip()
            else:
                actor_type = str(
                    getattr(item, "actor_type", "") or ""
                ).strip().lower()
                actor_id = str(
                    getattr(item, "actor_id", "") or ""
                ).strip()
            if actor_type == "bot":
                bot = self._resolve_bot_actor(conn, actor_id)
                key = self._actor_key("bot", str(bot["id"]))
            elif actor_type == "user":
                user = self._resolve_user_actor(
                    conn, actor_id, conversation_id
                )
                key = self._actor_key("user", str(user["id"]))
            else:
                raise validation_error("targets 的 actorType 必须是 bot 或 user")
            if proposer_type == "bot" and key == self._actor_key(
                "bot", proposer_id
            ):
                continue
            if proposer_is_user and proposer_type == "user" and key == self._actor_key(
                "user", proposer_id
            ):
                continue
            if key in seen:
                continue
            seen.add(key)
            result.append(key)
        if proposer_is_user:
            caller_key = self._actor_key("bot", caller_bot_id)
            if caller_key not in seen:
                self._resolve_bot_actor(conn, caller_bot_id)
                result.insert(0, caller_key)
        if not result:
            raise validation_error("提案至少需要一位目标成员")
        return result

    def _proposal_commit_ready(
        self, proposal: Mapping[str, Any]
    ) -> bool:
        targets = [
            str(item)
            for item in _parse_json_list(proposal.get("targets_json"))
        ]
        responses = _parse_json_obj(proposal.get("responses_json"))
        proposer_type = str(proposal.get("proposer_type") or "")
        proposer_id = str(proposal.get("proposer_id") or "")
        proposer_key = self._actor_key(proposer_type, proposer_id)
        target_keys = [key for key in targets if key != proposer_key]
        if not target_keys:
            return False
        accepted = [
            key
            for key in target_keys
            if str(
                (responses.get(key) or {}).get("decision") or ""
            ).lower()
            == "accept"
        ]
        policy = str(proposal.get("join_policy") or "partial_ok")
        if policy == "all_required":
            return len(accepted) == len(target_keys)
        return len(accepted) >= 1

    def _proposal_proposer_bot_id(
        self, proposal: Mapping[str, Any]
    ) -> str | None:
        if str(proposal.get("proposer_type") or "") == "bot":
            return str(proposal.get("proposer_id") or "")
        return None

    def _commit_proposal_tx(
        self,
        conn: Any,
        proposal_row: Mapping[str, Any],
        now_ms: int,
        tz_map: Mapping[Any, Any] | None,
        events: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        proposal = dict(proposal_row)
        proposal_id = str(proposal["id"])
        responses = _parse_json_obj(proposal.get("responses_json"))
        targets = [
            str(item)
            for item in _parse_json_list(proposal.get("targets_json"))
        ]
        proposer_type = str(proposal["proposer_type"])
        proposer_id = str(proposal["proposer_id"])
        proposer_key = self._actor_key(proposer_type, proposer_id)
        participants: list[tuple[str, str]] = []
        seen: set[str] = set()

        def add_participant(key: str) -> None:
            if not key or key in seen:
                return
            actor_type, actor_id = self._parse_actor_key(key)
            if actor_type not in {"user", "bot"} or not actor_id:
                return
            seen.add(key)
            participants.append((actor_type, actor_id))

        add_participant(proposer_key)
        for key in targets:
            if str(
                (responses.get(key) or {}).get("decision") or ""
            ).lower() == "accept":
                add_participant(key)
        for key, response in responses.items():
            if (
                str((response or {}).get("decision") or "").lower()
                == "accept"
                and (
                    key in targets
                    or key == proposer_key
                    or key.startswith("user:")
                )
            ):
                add_participant(str(key))

        scene_id = f"ws_{uuid.uuid4().hex[:16]}"
        expires_at = now_ms + max(
            1, int(proposal.get("ttl_minutes") or 20)
        ) * 60 * 1000
        conn.execute(
            "INSERT INTO world_scenes("
            "id, mode, location, activity, tier, status, conversation_id, "
            "trigger_message_id, created_by_type, created_by_id, version, "
            "created_at, updated_at, expires_at"
            ") VALUES (?, ?, ?, ?, 'activity', 'active', ?, ?, ?, ?, "
            "1, ?, ?, ?)",
            (
                scene_id,
                str(proposal.get("mode") or "physical"),
                str(proposal.get("location") or ""),
                str(proposal.get("activity") or ""),
                str(proposal.get("conversation_id") or ""),
                proposal.get("trigger_message_id"),
                proposer_type,
                proposer_id,
                now_ms,
                now_ms,
                expires_at,
            ),
        )
        scene_row = conn.execute(
            "SELECT * FROM world_scenes WHERE id = ?", (scene_id,)
        ).fetchone()
        assert scene_row is not None
        scene = dict(scene_row)
        for actor_type, actor_id in participants:
            self._join_actor_to_scene_tx(
                conn,
                actor_type,
                actor_id,
                scene,
                now_ms,
                tz_map,
                events,
            )
        conn.execute(
            "UPDATE world_proposals SET status = 'committed', "
            "committed_scene_id = ?, updated_at = ?, resolved_at = ? "
            "WHERE id = ?",
            (scene_id, now_ms, now_ms, proposal_id),
        )
        refreshed_scene_row = conn.execute(
            "SELECT * FROM world_scenes WHERE id = ?", (scene_id,)
        ).fetchone()
        assert refreshed_scene_row is not None
        refreshed_scene = dict(refreshed_scene_row)
        bot_participants = [
            actor_id
            for actor_type, actor_id in participants
            if actor_type == "bot"
        ]
        if bot_participants:
            events.append(
                self._make_event(
                    "world.scene.updated",
                    bot_participants,
                    sceneId=scene_id,
                    conversationId=str(
                        proposal.get("conversation_id") or ""
                    ),
                    mode=str(proposal.get("mode") or "physical"),
                    location=str(proposal.get("location") or ""),
                    activity=str(proposal.get("activity") or ""),
                    tier="activity",
                    version=int(refreshed_scene.get("version") or 1),
                    status="active",
                    reason="proposal_committed",
                    message=(
                        f"[场景变化] 已进入「{proposal.get('location')}」，"
                        f"一起{proposal.get('activity')}"
                    ),
                )
            )
        self._insert_transition(
            conn,
            now_ms,
            proposer_type,
            proposer_id,
            "proposal_commit",
            scene_id=scene_id,
            proposal_id=proposal_id,
            summary=(
                f"提案成行：{proposal.get('location')}｜"
                f"{proposal.get('activity')}"
            ),
            detail={
                "participants": [f"{t}:{i}" for t, i in participants],
                "joinPolicy": proposal.get("join_policy"),
            },
        )
        proposal_row_after = conn.execute(
            "SELECT * FROM world_proposals WHERE id = ?", (proposal_id,)
        ).fetchone()
        assert proposal_row_after is not None
        return dict(proposal_row_after), refreshed_scene

    def create_or_coalesce_proposal(
        self,
        caller_bot_id: str,
        conversation_id: str,
        trigger_message_id: str | None,
        targets: list[Any] | None,
        *,
        mode: str = "physical",
        location: str,
        activity: str,
        ttl_minutes: int | None = None,
        join_policy: str = "partial_ok",
        proposer_is_user: bool = False,
        timezone: str | None = None,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        now = self._now(now_ms)
        mode_value = str(mode or "physical").strip().lower()
        if mode_value not in {"physical", "virtual"}:
            raise validation_error("mode 必须是 physical 或 virtual")
        policy = str(join_policy or "partial_ok").strip().lower()
        if policy not in {"partial_ok", "all_required"}:
            raise validation_error(
                "joinPolicy 必须是 partial_ok 或 all_required"
            )
        conv_id = str(conversation_id or "").strip()
        if not conv_id:
            raise validation_error("conversationId 不能为空")
        loc_value = _clean_field(location, "location", 40)
        act_value = _clean_field(activity, "activity", 40)
        caller_id = str(caller_bot_id or "").strip()
        if not caller_id:
            raise validation_error("缺少调用 Bot 身份")
        trigger = str(trigger_message_id or "").strip() or None
        if ttl_minutes is None:
            ttl_value = max(
                1, min(120, int(self.config.world_proposal_ttl_minutes))
            )
        else:
            ttl_value = max(1, min(120, int(ttl_minutes)))
        tz_map = (
            {
                f"bot:{caller_id}": timezone,
            }
            if timezone
            else None
        )
        with self.db._db_lock, self.db.conn:
            conn = self.db.conn
            events = self._materialize_tx(conn, now, tz_map)
            caller_bot = self._resolve_bot_actor(conn, caller_id)
            if proposer_is_user:
                user = self._resolve_current_user_tx(conn, conv_id)
                proposer_type = "user"
                proposer_id = str(user["id"])
            else:
                proposer_type = "bot"
                proposer_id = str(caller_bot["id"])
            target_keys = self._canonical_targets_tx(
                conn,
                conv_id,
                targets,
                proposer_type=proposer_type,
                proposer_id=proposer_id,
                caller_bot_id=str(caller_bot["id"]),
                proposer_is_user=proposer_is_user,
            )
            proposer_key = self._actor_key(
                proposer_type, proposer_id
            )
            # ---- Case A: coalesce into an active recent proposal.
            active_rows = conn.execute(
                "SELECT * FROM world_proposals "
                "WHERE conversation_id = ? AND mode = ? "
                "AND status = 'proposed' AND created_at >= ? "
                "ORDER BY created_at DESC, id DESC",
                (
                    conv_id,
                    mode_value,
                    now - COALESCE_WINDOW_MS,
                ),
            ).fetchall()
            for raw_row in active_rows:
                candidate = dict(raw_row)
                same_trigger = bool(
                    trigger
                    and candidate.get("trigger_message_id")
                    and str(candidate["trigger_message_id"]) == trigger
                )
                same_text = _text_overlap(
                    loc_value, str(candidate.get("location") or "")
                ) or _text_overlap(
                    act_value, str(candidate.get("activity") or "")
                )
                if not (same_trigger or same_text):
                    continue
                cand_responses = _parse_json_obj(
                    candidate.get("responses_json")
                )
                cand_targets = [
                    str(item)
                    for item in _parse_json_list(
                        candidate.get("targets_json")
                    )
                ]
                for key in target_keys:
                    if key != candidate.get("proposer_type", "") + ":" + str(
                        candidate.get("proposer_id") or ""
                    ) and key not in cand_targets:
                        cand_targets.append(key)
                if (
                    not proposer_is_user
                    and self._actor_key("bot", str(caller_bot["id"]))
                    not in cand_targets
                    and self._actor_key("bot", str(caller_bot["id"]))
                    != self._actor_key(
                        str(candidate.get("proposer_type") or ""),
                        str(candidate.get("proposer_id") or ""),
                    )
                ):
                    cand_targets.append(
                        self._actor_key("bot", str(caller_bot["id"]))
                    )
                accept_key = (
                    proposer_key
                    if proposer_is_user
                    else self._actor_key("bot", str(caller_bot["id"]))
                )
                if proposer_is_user:
                    cand_responses[
                        self._actor_key("user", proposer_id)
                    ] = {
                        "decision": "accept",
                        "note": "",
                        "at": now,
                    }
                    accept_key = self._actor_key(
                        "bot", str(caller_bot["id"])
                    )
                if accept_key not in cand_targets:
                    cand_targets.append(accept_key)
                cand_responses[accept_key] = {
                    "decision": "accept",
                    "note": "",
                    "at": now,
                }
                conn.execute(
                    "UPDATE world_proposals SET targets_json = ?, "
                    "responses_json = ?, updated_at = ? WHERE id = ?",
                    (
                        _json_dump(cand_targets),
                        _json_dump(cand_responses),
                        now,
                        candidate["id"],
                    ),
                )
                candidate["targets_json"] = _json_dump(cand_targets)
                candidate["responses_json"] = _json_dump(cand_responses)
                candidate["updated_at"] = now
                self._insert_transition(
                    conn,
                    now,
                    str(candidate["proposer_type"]),
                    str(candidate["proposer_id"]),
                    "proposal_coalesce",
                    proposal_id=str(candidate["id"]),
                    summary="同源提案自动归并",
                    detail={
                        "by": self._actor_key(
                            "bot", str(caller_bot["id"])
                        ),
                        "triggerMessageId": trigger,
                    },
                )
                scene_result = None
                if self._proposal_commit_ready(candidate):
                    (
                        candidate,
                        scene_result,
                    ) = self._commit_proposal_tx(
                        conn,
                        candidate,
                        now,
                        tz_map,
                        events,
                    )
                else:
                    candidate = dict(
                        conn.execute(
                            "SELECT * FROM world_proposals WHERE id = ?",
                            (candidate["id"],),
                        ).fetchone()
                    )
                return {
                    "ok": True,
                    "coalesced": True,
                    "joinedExistingScene": False,
                    "proposal": self._proposal_summary(
                        conn, candidate
                    ),
                    "scene": (
                        self._scene_view(conn, scene_result)
                        if scene_result is not None
                        else None
                    ),
                    "events": events,
                }

            # ---- Case B: join a just-committed active scene.
            scene_rows = conn.execute(
                "SELECT * FROM world_scenes "
                "WHERE conversation_id = ? AND mode = ? "
                "AND status = 'active' AND created_at >= ? "
                "ORDER BY created_at DESC, id DESC",
                (conv_id, mode_value, now - COALESCE_WINDOW_MS),
            ).fetchall()
            for raw_scene in scene_rows:
                scene_candidate = dict(raw_scene)
                same_trigger = bool(
                    trigger
                    and scene_candidate.get("trigger_message_id")
                    and str(scene_candidate["trigger_message_id"])
                    == trigger
                )
                same_text = _text_overlap(
                    loc_value,
                    str(scene_candidate.get("location") or ""),
                ) or _text_overlap(
                    act_value,
                    str(scene_candidate.get("activity") or ""),
                )
                if not (same_trigger or same_text):
                    continue
                join_bot_id = str(caller_bot["id"])
                self._join_actor_to_scene_tx(
                    conn,
                    "bot",
                    join_bot_id,
                    scene_candidate,
                    now,
                    tz_map,
                    events,
                )
                refreshed_scene_row = conn.execute(
                    "SELECT * FROM world_scenes WHERE id = ?",
                    (scene_candidate["id"],),
                ).fetchone()
                assert refreshed_scene_row is not None
                refreshed_scene = dict(refreshed_scene_row)
                bot_members = [
                    str(item["actor_id"])
                    for item in self._scene_member_rows(
                        conn, scene_candidate["id"]
                    )
                    if str(item["actor_type"]) == "bot"
                ]
                if bot_members:
                    events.append(
                        self._make_event(
                            "world.scene.updated",
                            bot_members,
                            sceneId=scene_candidate["id"],
                            conversationId=conv_id,
                            mode=str(scene_candidate["mode"]),
                            location=str(scene_candidate["location"]),
                            activity=str(scene_candidate["activity"]),
                            tier=str(scene_candidate["tier"]),
                            version=int(
                                refreshed_scene.get("version") or 1
                            ),
                            status="active",
                            reason="coalesced_join",
                            actorId=caller_bot["id"],
                            actorName=str(
                                caller_bot.get("display_name")
                                or caller_bot["id"]
                            ),
                            message=(
                                f"[场景变化] {caller_bot.get('display_name') or caller_bot['id']}"
                                f"也来到{scene_candidate['location']}了"
                            ),
                        )
                    )
                committed_proposal_row = conn.execute(
                    "SELECT * FROM world_proposals "
                    "WHERE committed_scene_id = ? "
                    "ORDER BY updated_at DESC LIMIT 1",
                    (scene_candidate["id"],),
                ).fetchone()
                proposal_view = None
                if committed_proposal_row is not None:
                    committed_proposal = dict(committed_proposal_row)
                    c_targets = [
                        str(item)
                        for item in _parse_json_list(
                            committed_proposal.get("targets_json")
                        )
                    ]
                    c_responses = _parse_json_obj(
                        committed_proposal.get("responses_json")
                    )
                    caller_key = self._actor_key(
                        "bot", str(caller_bot["id"])
                    )
                    if caller_key not in c_targets:
                        c_targets.append(caller_key)
                    c_responses[caller_key] = {
                        "decision": "accept",
                        "note": "",
                        "at": now,
                    }
                    conn.execute(
                        "UPDATE world_proposals SET targets_json = ?, "
                        "responses_json = ?, updated_at = ? WHERE id = ?",
                        (
                            _json_dump(c_targets),
                            _json_dump(c_responses),
                            now,
                            committed_proposal["id"],
                        ),
                    )
                    committed_proposal["targets_json"] = _json_dump(
                        c_targets
                    )
                    committed_proposal["responses_json"] = _json_dump(
                        c_responses
                    )
                    committed_proposal["updated_at"] = now
                    proposal_view = self._proposal_summary(
                        conn, committed_proposal
                    )
                return {
                    "ok": True,
                    "coalesced": True,
                    "joinedExistingScene": True,
                    "proposal": proposal_view,
                    "scene": self._scene_view(
                        conn,
                        refreshed_scene,
                        "bot",
                        join_bot_id,
                    ),
                    "events": events,
                }

            # ---- Case C: create a fresh proposal.
            proposal_id = f"wp_{uuid.uuid4().hex[:16]}"
            responses: dict[str, Any] = {}
            if proposer_is_user:
                responses[self._actor_key("user", proposer_id)] = {
                    "decision": "accept",
                    "note": "",
                    "at": now,
                }
                responses[
                    self._actor_key("bot", str(caller_bot["id"]))
                ] = {
                    "decision": "accept",
                    "note": "",
                    "at": now,
                }
            expires_at = now + ttl_value * 60 * 1000
            conn.execute(
                "INSERT INTO world_proposals("
                "id, conversation_id, trigger_message_id, "
                "proposer_type, proposer_id, mode, target_scene_id, "
                "location, activity, ttl_minutes, join_policy, status, "
                "targets_json, responses_json, committed_scene_id, "
                "created_at, updated_at, expires_at, resolved_at"
                ") VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, "
                "'proposed', ?, ?, NULL, ?, ?, ?, NULL)",
                (
                    proposal_id,
                    conv_id,
                    trigger,
                    proposer_type,
                    proposer_id,
                    mode_value,
                    loc_value,
                    act_value,
                    ttl_value,
                    policy,
                    _json_dump(target_keys),
                    _json_dump(responses),
                    now,
                    now,
                    expires_at,
                ),
            )
            proposal_row = conn.execute(
                "SELECT * FROM world_proposals WHERE id = ?",
                (proposal_id,),
            ).fetchone()
            assert proposal_row is not None
            proposal = dict(proposal_row)
            self._insert_transition(
                conn,
                now,
                proposer_type,
                proposer_id,
                "proposal_create",
                proposal_id=proposal_id,
                summary=(
                    f"发起提案：{loc_value}｜{act_value}"
                ),
                detail={
                    "conversationId": conv_id,
                    "triggerMessageId": trigger,
                    "mode": mode_value,
                    "joinPolicy": policy,
                    "targets": target_keys,
                },
            )
            scene_result = None
            if self._proposal_commit_ready(proposal):
                (
                    proposal,
                    scene_result,
                ) = self._commit_proposal_tx(
                    conn, proposal, now, tz_map, events
                )
            else:
                pending_bot_ids: list[str] = []
                for key in target_keys:
                    if key == self._actor_key(
                        "bot", str(caller_bot["id"])
                    ):
                        continue
                    if key in responses and str(
                        (responses.get(key) or {}).get("decision")
                        or ""
                    ).lower() == "accept":
                        continue
                    actor_type, actor_id = self._parse_actor_key(key)
                    if actor_type == "bot":
                        pending_bot_ids.append(actor_id)
                if pending_bot_ids:
                    events.append(
                        self._make_event(
                            "world.proposal.received",
                            pending_bot_ids,
                            proposalId=proposal_id,
                            proposal=self._proposal_summary(
                                conn,
                                proposal,
                                "bot",
                                pending_bot_ids[0],
                            ),
                            conversationId=conv_id,
                        )
                    )
            return {
                "ok": True,
                "coalesced": False,
                "joinedExistingScene": False,
                "proposal": self._proposal_summary(conn, proposal),
                "scene": (
                    self._scene_view(conn, scene_result)
                    if scene_result is not None
                    else None
                ),
                "events": events,
            }

    def respond_to_proposal(
        self,
        caller_bot_id: str,
        proposal_id: str,
        decision: str,
        *,
        note: str = "",
        on_behalf_of_user: bool = False,
        user_id: str | None = None,
        timezone: str | None = None,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        now = self._now(now_ms)
        proposal_key = str(proposal_id or "").strip()
        if not proposal_key:
            raise validation_error("proposalId 不能为空")
        decision_value = str(decision or "").strip().lower()
        if decision_value not in {"accept", "decline"}:
            raise validation_error("decision 必须是 accept 或 decline")
        caller_id = str(caller_bot_id or "").strip()
        if not caller_id:
            raise validation_error("缺少调用 Bot 身份")
        note_value = str(note or "").replace("\r", " ").replace("\n", " ")
        note_value = " ".join(note_value.split())[:200]
        tz_map = (
            {f"bot:{caller_id}": timezone} if timezone else None
        )
        with self.db._db_lock, self.db.conn:
            conn = self.db.conn
            events = self._materialize_tx(conn, now, tz_map)
            row_raw = conn.execute(
                "SELECT * FROM world_proposals WHERE id = ?",
                (proposal_key,),
            ).fetchone()
            if row_raw is None:
                raise not_found("提案不存在")
            proposal = dict(row_raw)
            status = str(proposal.get("status") or "proposed")
            if status in {"expired", "rejected", "cancelled"}:
                raise ApiError(
                    "CONFLICT",
                    "提案已结束，无法回应",
                    409,
                    {"status": status},
                )
            targets = [
                str(item)
                for item in _parse_json_list(
                    proposal.get("targets_json")
                )
            ]
            responses = _parse_json_obj(
                proposal.get("responses_json")
            )
            proposer_type = str(proposal.get("proposer_type") or "")
            proposer_id = str(proposal.get("proposer_id") or "")
            proposer_key = self._actor_key(
                proposer_type, proposer_id
            )
            caller_bot = self._resolve_bot_actor(conn, caller_id)
            caller_bot_key = self._actor_key(
                "bot", str(caller_bot["id"])
            )
            if on_behalf_of_user:
                conv_id = str(
                    proposal.get("conversation_id") or ""
                )
                if conv_id and not conn.execute(
                    "SELECT 1 FROM conversation_members "
                    "WHERE conversation_id = ? AND member_type = 'bot' "
                    "AND member_id = ?",
                    (conv_id, str(caller_bot["id"])),
                ).fetchone():
                    raise forbidden("调用 Bot 不在该会话中")
                target_user_keys = [
                    key
                    for key in targets
                    if key.startswith("user:")
                ]
                requested_user = str(user_id or "").strip()
                if requested_user.lower() in {
                    "",
                    "current",
                    "user",
                    "me",
                    "self",
                    "我",
                }:
                    if len(target_user_keys) == 1:
                        responder_key = target_user_keys[0]
                    else:
                        user = self._resolve_user_actor(
                            conn, requested_user, conv_id
                        )
                        responder_key = self._actor_key(
                            "user", str(user["id"])
                        )
                else:
                    user = self._resolve_user_actor(
                        conn, requested_user, conv_id
                    )
                    responder_key = self._actor_key(
                        "user", str(user["id"])
                    )
                if responder_key not in targets:
                    raise forbidden("该用户不是提案目标")
            else:
                responder_key = caller_bot_key
                if (
                    responder_key != proposer_key
                    and responder_key not in targets
                ):
                    raise forbidden("调用者不属于该提案参与者")
            responses[responder_key] = {
                "decision": decision_value,
                "note": note_value,
                "at": now,
            }
            conn.execute(
                "UPDATE world_proposals SET responses_json = ?, "
                "updated_at = ? WHERE id = ?",
                (_json_dump(responses), now, proposal_key),
            )
            proposal["responses_json"] = _json_dump(responses)
            proposal["updated_at"] = now
            scene_result: dict[str, Any] | None = None
            if status == "committed":
                if decision_value == "accept":
                    scene_id = str(
                        proposal.get("committed_scene_id") or ""
                    )
                    scene_row = (
                        conn.execute(
                            "SELECT * FROM world_scenes WHERE id = ?",
                            (scene_id,),
                        ).fetchone()
                        if scene_id
                        else None
                    )
                    if scene_row is not None:
                        scene = dict(scene_row)
                        if scene.get("status") == "active":
                            actor_type, actor_id = (
                                self._parse_actor_key(responder_key)
                            )
                            self._join_actor_to_scene_tx(
                                conn,
                                actor_type,
                                actor_id,
                                scene,
                                now,
                                tz_map,
                                events,
                            )
                            refreshed_scene_row = conn.execute(
                                "SELECT * FROM world_scenes WHERE id = ?",
                                (scene_id,),
                            ).fetchone()
                            assert refreshed_scene_row is not None
                            scene_result = dict(refreshed_scene_row)
                            bot_members = [
                                str(item["actor_id"])
                                for item in self._scene_member_rows(
                                    conn, scene_id
                                )
                                if str(item["actor_type"]) == "bot"
                            ]
                            if bot_members:
                                events.append(
                                    self._make_event(
                                        "world.scene.updated",
                                        bot_members,
                                        sceneId=scene_id,
                                        conversationId=str(
                                            proposal.get(
                                                "conversation_id"
                                            )
                                            or ""
                                        ),
                                        mode=str(scene["mode"]),
                                        location=str(
                                            scene["location"]
                                        ),
                                        activity=str(
                                            scene["activity"]
                                        ),
                                        tier=str(scene["tier"]),
                                        version=int(
                                            scene_result.get("version")
                                            or 1
                                        ),
                                        status="active",
                                        reason="late_join",
                                        message=(
                                            "[场景变化] 有伙伴加入"
                                            f"「{scene['location']}」"
                                        ),
                                    )
                                )
                    return {
                        "ok": True,
                        "proposal": self._proposal_summary(
                            conn, proposal
                        ),
                        "scene": (
                            self._scene_view(conn, scene_result)
                            if scene_result is not None
                            else None
                        ),
                        "events": events,
                    }
                return {
                    "ok": True,
                    "proposal": self._proposal_summary(
                        conn, proposal
                    ),
                    "scene": None,
                    "events": events,
                }
            if decision_value == "decline":
                target_keys = [
                    key
                    for key in targets
                    if key != proposer_key
                ]
                policy = str(
                    proposal.get("join_policy") or "partial_ok"
                )
                if responder_key == proposer_key or policy == "all_required":
                    should_reject = True
                else:
                    should_reject = bool(
                        target_keys
                        and all(
                            str(
                                (
                                    responses.get(key) or {}
                                ).get("decision")
                                or ""
                            ).lower()
                            == "decline"
                            for key in target_keys
                        )
                    )
                if should_reject:
                    conn.execute(
                        "UPDATE world_proposals SET status = 'rejected', "
                        "updated_at = ?, resolved_at = ? WHERE id = ?",
                        (now, now, proposal_key),
                    )
                    proposal["status"] = "rejected"
                    proposal["resolved_at"] = now
                    self._insert_transition(
                        conn,
                        now,
                        proposer_type,
                        proposer_id,
                        "proposal_reject",
                        proposal_id=proposal_key,
                        summary="提案被拒绝",
                        detail={
                            "conversationId": proposal.get(
                                "conversation_id"
                            ),
                        },
                    )
                    notes: list[dict[str, Any]] = []
                    for key, response in responses.items():
                        if str(
                            (response or {}).get("decision") or ""
                        ).lower() != "decline":
                            continue
                        actor_type, actor_id = self._parse_actor_key(
                            str(key)
                        )
                        notes.append(
                            {
                                "actorType": actor_type,
                                "actorId": actor_id,
                                "displayName": self._display_name(
                                    conn, actor_type, actor_id
                                ),
                                "note": str(
                                    (response or {}).get("note") or ""
                                ),
                            }
                        )
                    proposer_bot = self._proposal_proposer_bot_id(
                        proposal
                    )
                    if proposer_bot:
                        events.append(
                            self._make_event(
                                "world.proposal.resolved",
                                [proposer_bot],
                                proposalId=proposal_key,
                                status="rejected",
                                reason="rejected",
                                conversationId=str(
                                    proposal.get("conversation_id")
                                    or ""
                                ),
                                notes=notes,
                            )
                        )
                proposal_row_after = conn.execute(
                    "SELECT * FROM world_proposals WHERE id = ?",
                    (proposal_key,),
                ).fetchone()
                assert proposal_row_after is not None
                return {
                    "ok": True,
                    "proposal": self._proposal_summary(
                        conn, dict(proposal_row_after)
                    ),
                    "scene": None,
                    "events": events,
                }
            # decision == accept on a proposed proposal
            if self._proposal_commit_ready(proposal):
                (
                    proposal_after,
                    scene_result,
                ) = self._commit_proposal_tx(
                    conn, proposal, now, tz_map, events
                )
                return {
                    "ok": True,
                    "proposal": self._proposal_summary(
                        conn, proposal_after
                    ),
                    "scene": (
                        self._scene_view(conn, scene_result)
                        if scene_result is not None
                        else None
                    ),
                    "events": events,
                }
            proposal_row_after = conn.execute(
                "SELECT * FROM world_proposals WHERE id = ?",
                (proposal_key,),
            ).fetchone()
            assert proposal_row_after is not None
            return {
                "ok": True,
                "proposal": self._proposal_summary(
                    conn, dict(proposal_row_after)
                ),
                "scene": None,
                "events": events,
            }

    # ------------------------------------------------------------------
    # User inferred presence notes (First-Writer-Wins)
    # ------------------------------------------------------------------
    def note_user_presence(
        self,
        caller_bot_id: str,
        *,
        user_id: str = "",
        conversation_id: str = "",
        location: str,
        activity: str,
        ttl_minutes: int | None = None,
        source_message_id: str | None = None,
        if_not_updated_since: int | None = None,
        source: str = "tool",
        timezone: str | None = None,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        now = self._now(now_ms)
        loc_value = _clean_field(location, "location", 40)
        act_value = _clean_field(activity, "activity", 40)
        conv_id = str(conversation_id or "").strip()
        caller_id = str(caller_bot_id or "").strip()
        source_value = str(source or "tool").strip().lower()
        if source_value not in {"tool", "fallback"}:
            raise validation_error("source 必须是 tool 或 fallback")
        if ttl_minutes is None:
            ttl_value = USER_NOTE_DEFAULT_TTL_MINUTES
        else:
            ttl_value = max(1, min(480, int(ttl_minutes)))
        source_msg = (
            str(source_message_id).strip()
            if source_message_id is not None
            and str(source_message_id).strip()
            else None
        )
        with self.db._db_lock, self.db.conn:
            conn = self.db.conn
            self._materialize_tx(conn, now)
            user = self._resolve_user_actor(
                conn, str(user_id or "current"), conv_id
            )
            target_user_id = str(user["id"])
            existing = self._fetch_actor(
                conn, "user", target_user_id
            )
            if (
                if_not_updated_since is not None
                and existing is not None
                and int(existing.get("updated_at") or 0)
                > int(if_not_updated_since)
            ):
                return {
                    "ok": True,
                    "ignored": True,
                    "reason": "stale_fallback_ignored",
                }
            if existing is not None:
                previous_source = str(
                    existing.get("last_source_message_id") or ""
                ).strip()
                if (
                    source_msg
                    and previous_source
                    and previous_source == source_msg
                ):
                    return {"ok": True, "deduplicated": True}
                cooldown_ms = (
                    max(
                        0,
                        int(
                            self.config.world_user_note_cooldown_seconds
                        ),
                    )
                    * 1000
                )
                if (
                    not source_msg
                    and cooldown_ms > 0
                    and existing.get("updated_at") is not None
                    and now - int(existing["updated_at"]) < cooldown_ms
                ):
                    return {"ok": True, "deduplicated": True}
            row = self._ensure_actor_row(
                conn, "user", target_user_id, now
            )
            expires_at = now + ttl_value * 60 * 1000
            conn.execute(
                "UPDATE world_actors SET personal_location = ?, "
                "personal_activity = ?, tier = 'activity', "
                "confidence = 'inferred', "
                "prev_stable_location = NULL, "
                "prev_stable_activity = NULL, "
                "last_transition_note = '', "
                "last_source_message_id = ?, updated_at = ?, "
                "expires_at = ? WHERE actor_type = 'user' "
                "AND actor_id = ?",
                (
                    loc_value,
                    act_value,
                    source_msg,
                    now,
                    expires_at,
                    target_user_id,
                ),
            )
            self._insert_transition(
                conn,
                now,
                "user",
                target_user_id,
                (
                    "fallback_update"
                    if source_value == "fallback"
                    else "solo_update"
                ),
                scene_id=row.get("scene_id"),
                summary=f"用户近况：{loc_value}｜{act_value}",
                detail={
                    "conversationId": conv_id,
                    "sourceMessageId": source_msg,
                    "byBot": caller_id,
                    "location": loc_value,
                    "activity": act_value,
                    "ttlMinutes": ttl_value,
                },
            )
            updated = self._fetch_actor(conn, "user", target_user_id)
            assert updated is not None
            return {
                "ok": True,
                "deduplicated": False,
                "ignored": False,
                "actorType": "user",
                "actorId": target_user_id,
                "location": loc_value,
                "activity": act_value,
                "expiresAt": expires_at,
                "updatedAt": now,
            }

    # ------------------------------------------------------------------
    # Admin global inspect
    # ------------------------------------------------------------------
    def inspect_world(
        self,
        now_ms: int | None = None,
        tz_map: Mapping[Any, Any] | None = None,
    ) -> dict[str, Any]:
        now = self._now(now_ms)
        with self.db._db_lock, self.db.conn:
            conn = self.db.conn
            self._materialize_tx(conn, now, tz_map)
            scene_rows = conn.execute(
                "SELECT * FROM world_scenes WHERE status = 'active' "
                "ORDER BY updated_at DESC, id DESC"
            ).fetchall()
            scenes = []
            for raw_scene in scene_rows:
                scene = dict(raw_scene)
                scenes.append(
                    {
                        "id": str(scene["id"]),
                        "mode": str(scene["mode"]),
                        "location": str(scene["location"]),
                        "activity": str(scene["activity"]),
                        "tier": str(scene["tier"]),
                        "status": str(scene["status"]),
                        "conversationId": str(
                            scene.get("conversation_id") or ""
                        ),
                        "triggerMessageId": scene.get(
                            "trigger_message_id"
                        ),
                        "createdByType": str(
                            scene.get("created_by_type") or ""
                        ),
                        "createdById": str(
                            scene.get("created_by_id") or ""
                        ),
                        "version": int(scene.get("version") or 1),
                        "createdAt": int(scene.get("created_at") or 0),
                        "updatedAt": int(scene.get("updated_at") or 0),
                        "expiresAt": scene.get("expires_at"),
                        "members": [
                            {
                                "actorType": str(item["actor_type"]),
                                "actorId": str(item["actor_id"]),
                                "displayName": self._display_name(
                                    conn,
                                    str(item["actor_type"]),
                                    str(item["actor_id"]),
                                ),
                            }
                            for item in self._scene_member_rows(
                                conn, str(scene["id"])
                            )
                        ],
                    }
                )
            actor_rows = conn.execute(
                "SELECT * FROM world_actors "
                "ORDER BY updated_at DESC, actor_type ASC, actor_id ASC"
            ).fetchall()
            actors = []
            for raw_actor in actor_rows:
                actor = dict(raw_actor)
                actors.append(
                    {
                        "actorType": str(actor["actor_type"]),
                        "actorId": str(actor["actor_id"]),
                        "displayName": self._display_name(
                            conn,
                            str(actor["actor_type"]),
                            str(actor["actor_id"]),
                        ),
                        "sceneId": actor.get("scene_id"),
                        "personalLocation": str(
                            actor.get("personal_location")
                            or "unknown"
                        ),
                        "personalActivity": str(
                            actor.get("personal_activity")
                            or "unknown"
                        ),
                        "tier": str(actor.get("tier") or "unknown"),
                        "confidence": str(
                            actor.get("confidence") or "unknown"
                        ),
                        "homeLocation": str(
                            actor.get("home_location") or ""
                        ),
                        "homeActivity": str(
                            actor.get("home_activity") or ""
                        ),
                        "routineSlots": _parse_routine_raw(actor),
                        "prevStableLocation": actor.get(
                            "prev_stable_location"
                        ),
                        "prevStableActivity": actor.get(
                            "prev_stable_activity"
                        ),
                        "lastTransitionNote": str(
                            actor.get("last_transition_note") or ""
                        ),
                        "lastSourceMessageId": actor.get(
                            "last_source_message_id"
                        ),
                        "updatedAt": int(
                            actor.get("updated_at") or 0
                        ),
                        "expiresAt": actor.get("expires_at"),
                    }
                )
            proposal_rows = conn.execute(
                "SELECT * FROM world_proposals "
                "ORDER BY created_at DESC, id DESC LIMIT 20"
            ).fetchall()
            proposals = [
                self._proposal_summary(conn, dict(row))
                for row in proposal_rows
            ]
            transition_rows = conn.execute(
                "SELECT * FROM world_transitions "
                "ORDER BY ts DESC, id DESC LIMIT 30"
            ).fetchall()
            transitions = [
                {
                    "id": int(row["id"]),
                    "ts": int(row["ts"]),
                    "actorType": str(row["actor_type"]),
                    "actorId": str(row["actor_id"]),
                    "eventKind": str(row["event_kind"]),
                    "sceneId": row["scene_id"],
                    "proposalId": row["proposal_id"],
                    "summary": str(row["summary"] or ""),
                    "detail": _parse_json_obj(row["detail_json"]),
                }
                for row in transition_rows
            ]
            return {
                "enabled": True,
                "nowMs": int(now),
                "scenes": scenes,
                "actors": actors,
                "proposals": proposals,
                "recentTransitions": transitions,
            }


__all__ = [
    "WorldStateArbitrator",
    "resolve_routine_baseline",
    "validate_routine_slots",
]
