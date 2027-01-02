"""Authoritative shared world state and co-presence arbitration engine."""

from __future__ import annotations

import asyncio
import json
import logging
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
from .world_chat import WorldChatManager

logger = logging.getLogger(__name__)

TIER_DEFAULT_TTL_MINUTES = {
    "transient": 15,
    "activity": 120,
    "stable": 240,
}
TIER_MAX_TTL_MINUTES = {
    "transient": 45,
    "activity": 480,
    "stable": 720,
}
USER_NOTE_DEFAULT_TTL_MINUTES = 120
COALESCE_WINDOW_MS = 15 * 60 * 1000
WORLD_EVENT_INSTANT_TTL_SECONDS = 30
WORLD_EVENT_ONGOING_MIN_SECONDS = 30
WORLD_EVENT_ONGOING_MAX_SECONDS = 600
WORLD_EVENT_DESCRIPTION_MAX_LENGTH = 80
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


_PLACE_PUNCT_RE = re.compile(
    r"[\s，,。.!！?？、：:；;\"'“”‘’()（）【】\[\]<>《》]"
)
_GENERIC_LOCATIONS = {
    "",
    "unknown",
    "未知",
    "某地",
    "某处",
    "任意地点",
    "不限",
    "附近",
    "随便",
    "待定",
    "tbd",
    "somewhere",
    "anywhere",
    "外面",
    "线上",
    "线下",
    "online",
    "offline",
}


def _normalize_place(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = _PLACE_PUNCT_RE.sub("", text)
    for prefix in ("在", "去", "到", "位于"):
        if text.startswith(prefix) and len(text) > len(prefix):
            text = text[len(prefix) :]
            break
    return text


def _longest_common_substring(left: str, right: str) -> int:
    if not left or not right:
        return 0
    best = 0
    previous = [0] * (len(right) + 1)
    for i in range(1, len(left) + 1):
        current = [0] * (len(right) + 1)
        for j in range(1, len(right) + 1):
            if left[i - 1] == right[j - 1]:
                current[j] = previous[j - 1] + 1
                best = max(best, current[j])
        previous = current
    return best


def _activity_match(left: Any, right: Any) -> bool:
    a = _normalize_place(left)
    b = _normalize_place(right)
    if not a or not b:
        return False
    if a == b or a in b or b in a:
        return True
    common = _longest_common_substring(a, b)
    return common >= 2


_LOCATION_HINT_RE = re.compile(
    r"(城东|城西|城南|城北|东城|西城|南城|北城|东区|西区|南区|北区|"
    r"东路|西路|南路|北路|东街|西街|南街|北街|东门|西门|南门|北门)"
)


def _location_hints(value: Any) -> set[str]:
    return set(_LOCATION_HINT_RE.findall(_normalize_place(value)))


def _is_generic_location(value: Any) -> bool:
    key = _normalize_place(value)
    return key in _GENERIC_LOCATIONS


def _location_match(left: Any, right: Any) -> bool:
    a = _normalize_place(left)
    b = _normalize_place(right)
    if not a or not b:
        return True
    if _is_generic_location(left) or _is_generic_location(right):
        return True
    return bool(a == b or a in b or b in a)


def _activity_core(activity: Any, location: Any) -> str:
    act = _normalize_place(activity)
    loc = _normalize_place(location)
    if (
        act
        and loc
        and loc not in _GENERIC_LOCATIONS
        and loc in act
    ):
        stripped = act.replace(loc, "", 1)
        stripped = re.sub(
            r"^(?:去|在|到|参加|一起)+", "", stripped
        )
        if stripped:
            return stripped
    return act


def _coalesce_activity_location_match(
    location_a: Any,
    activity_a: Any,
    location_b: Any,
    activity_b: Any,
) -> bool:
    if not _location_match(location_a, location_b):
        return False
    if _is_generic_location(location_a) or _is_generic_location(location_b):
        hints_a = _location_hints(activity_a)
        hints_b = _location_hints(activity_b)
        if hints_a and hints_b and hints_a.isdisjoint(hints_b):
            return False
    core_a = _activity_core(activity_a, location_a)
    core_b = _activity_core(activity_b, location_b)
    if _activity_match(core_a, core_b):
        return True
    if core_a != _normalize_place(activity_a) or core_b != _normalize_place(
        activity_b
    ):
        return False
    return _activity_match(activity_a, activity_b)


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


_PRIVATE_GENERIC_PLACES = frozenset(
    {
        "家里",
        "家",
        "自己家",
        "住处",
        "自己住处",
        "宿舍",
        "自己宿舍",
        "卧室",
        "自己卧室",
        "房间",
        "自己房间",
        "书桌",
        "床上",
        "浴室",
        "厕所",
        "洗手间",
        "卫生间",
        "公司",
        "办公室",
        "工位",
        "路上",
        "外面",
        "地铁",
        "公交",
        "车上",
        "unknown",
    }
)
_PLACE_NAME_PUNCT_RE = re.compile(
    r"[，,。.!！?？、：:；;\"'“”‘’()（）【】\[\]<>《》·—\-_~`]"
)
ENCOUNTER_GREET_COOLDOWN_MS = 30 * 60 * 1000
RECENT_PLACES_LIMIT = 8


def normalize_location_name(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"\s+", " ", text)
    text = _PLACE_NAME_PUNCT_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def is_private_generic_location(value: Any) -> bool:
    return normalize_location_name(value) in _PRIVATE_GENERIC_PLACES


def can_join_scene(
    actor_key: str,
    scene: Mapping[str, Any] | None,
    proposal: Mapping[str, Any] | None,
    now_ms: int,
) -> tuple[bool, str]:
    """Unified scene-join eligibility check for all join paths."""

    if not isinstance(scene, Mapping):
        return False, "scene_not_found"
    if str(scene.get("status") or "") != "active":
        return False, "scene_not_active"
    if isinstance(proposal, Mapping):
        status = str(proposal.get("status") or "proposed").strip().lower()
        if status in {"cancelled", "rejected", "expired"}:
            return False, f"proposal_{status}"
        try:
            expires_at = int(proposal.get("expires_at") or 0)
        except (TypeError, ValueError):
            expires_at = 0
        if expires_at <= int(now_ms):
            return False, "proposal_expired"
        responses = _parse_json_obj(proposal.get("responses_json"))
        response = responses.get(str(actor_key or ""))
        if isinstance(response, Mapping):
            decision = str(response.get("decision") or "").strip().lower()
            if decision in {"decline", "declined"}:
                return False, "actor_declined"
            if decision in {"withdraw", "withdrawn"}:
                return False, "actor_withdrew"
            if decision in {"cancel", "cancelled"}:
                return False, "actor_cancelled"
    return True, "ok"


def _summary_member_names(raw: Any) -> list[str]:
    names: list[str] = []
    if not isinstance(raw, list):
        return names
    for item in raw:
        if isinstance(item, Mapping):
            name = str(
                item.get("displayName")
                or item.get("display_name")
                or item.get("actorId")
                or item.get("actor_id")
                or item.get("id")
                or ""
            ).strip()
        else:
            name = str(item or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def format_onsite_summary(view: Mapping[str, Any] | None) -> str:
    """Build a concise Chinese onsite witness summary from a world view."""

    if not isinstance(view, Mapping):
        return ""
    self_view = view.get("self")
    self_map = self_view if isinstance(self_view, Mapping) else {}
    location = str(
        self_map.get("location")
        or view.get("location")
        or ""
    ).strip()
    if not location or location.lower() == "unknown":
        location = "现场"
    parts = [f"你刚到达「{location}」。"]
    raw_events = view.get(
        "observableEvents", view.get("observable_events")
    )
    event_lines: list[str] = []
    if isinstance(raw_events, list):
        for raw_event in raw_events:
            if not isinstance(raw_event, Mapping):
                continue
            description = str(
                raw_event.get("description")
                or raw_event.get("action")
                or ""
            ).strip()
            if not description:
                continue
            actor_name = str(
                raw_event.get("actorName")
                or raw_event.get("actor_name")
                or raw_event.get("actorId")
                or raw_event.get("actor_id")
                or ""
            ).strip()
            event_id = str(
                raw_event.get("id")
                or raw_event.get("eventId")
                or ""
            ).strip()
            kind = str(raw_event.get("kind") or "ongoing").strip().lower()
            subject = actor_name or "有人"
            verb = "正在这里" if kind != "instant" else "在这里"
            line = f"{subject}{verb}「{description}」"
            if event_id:
                line += f"[{event_id}]"
            if line not in event_lines:
                event_lines.append(line)
    if event_lines:
        parts.append("你眼前看到：" + "；".join(event_lines) + "。")
    companions = _summary_member_names(
        view.get("physicalCompanions", view.get("physical_companions"))
    )
    for name in _summary_member_names(
        view.get("virtualCompanions", view.get("virtual_companions"))
    ):
        if name not in companions:
            companions.append(name)
    if companions:
        parts.append("同处同伴：" + "、".join(companions) + "。")
    raw_scenes = view.get("nearbyScenes", view.get("nearby_scenes"))
    scene_bits: list[str] = []
    if isinstance(raw_scenes, list):
        for scene in raw_scenes:
            if not isinstance(scene, Mapping):
                continue
            activity = str(scene.get("activity") or "").strip()
            names = _summary_member_names(scene.get("members"))
            if not names:
                names = _summary_member_names(
                    scene.get("memberNames")
                    or scene.get("member_names")
                )
            if not activity and not names:
                continue
            bit = ""
            if names:
                bit += "、".join(names)
            if activity:
                bit += f"正在「{activity}」"
            if bit and bit not in scene_bits:
                scene_bits.append(bit)
    if scene_bits:
        parts.append("附近场景：" + "；".join(scene_bits) + "。")
    raw_actors = view.get("nearbyActors", view.get("nearby_actors"))
    actor_names: list[str] = []
    if isinstance(raw_actors, list):
        for actor in raw_actors:
            if not isinstance(actor, Mapping):
                continue
            name = str(
                actor.get("displayName")
                or actor.get("display_name")
                or actor.get("actorId")
                or actor.get("actor_id")
                or ""
            ).strip()
            if name and name not in actor_names:
                actor_names.append(name)
    if actor_names:
        parts.append("附近还有：" + "、".join(actor_names) + "。")
    return "".join(parts)


class WorldStateArbitrator:
    """Single authoritative world state engine (Fog-of-War + lazy leases)."""

    def __init__(
        self,
        db: ChatDatabase,
        config: ServerConfig,
        clock: Any = None,
        hub: Any = None,
    ) -> None:
        self.db = db
        self.config = config
        self.clock = clock
        self.hub = hub
        self.world_chats = WorldChatManager(db, hub)
        self._timer_task: asyncio.Task[Any] | None = None
        self._timer_loop: asyncio.AbstractEventLoop | None = None
        self._timer_deadline_ms: int | None = None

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

    @staticmethod
    def _pointer_column(mode: str) -> str:
        return (
            "virtual_scene_id"
            if str(mode or "physical") == "virtual"
            else "physical_scene_id"
        )

    @staticmethod
    def _other_pointer_column(mode: str) -> str:
        return (
            "physical_scene_id"
            if str(mode or "physical") == "virtual"
            else "virtual_scene_id"
        )

    def _scene_mode(self, conn: Any, scene_id: str) -> str:
        row = conn.execute(
            "SELECT mode FROM world_scenes WHERE id = ?", (scene_id,)
        ).fetchone()
        return str(row["mode"] if row is not None else "physical")

    def _scene_member_rows(
        self,
        conn: Any,
        scene_id: str,
        mode: str | None = None,
    ) -> list[dict[str, Any]]:
        scene_mode = mode or self._scene_mode(conn, scene_id)
        column = self._pointer_column(scene_mode)
        rows = conn.execute(
            f"SELECT * FROM world_actors WHERE {column} = ? "
            "ORDER BY updated_at ASC, actor_type ASC, actor_id ASC",
            (scene_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def _active_scene_row(
        self, conn: Any, scene_id: Any
    ) -> dict[str, Any] | None:
        key = str(scene_id or "").strip()
        if not key:
            return None
        row = conn.execute(
            "SELECT * FROM world_scenes WHERE id = ?", (key,)
        ).fetchone()
        if row is None:
            return None
        scene = dict(row)
        if scene.get("status") != "active":
            return None
        return scene

    def _actor_mode_scene(
        self, conn: Any, actor: Mapping[str, Any], mode: str
    ) -> dict[str, Any] | None:
        column = self._pointer_column(mode)
        return self._active_scene_row(conn, actor.get(column))

    def _sync_legacy_scene_id(
        self, conn: Any, actor_type: str, actor_id: str
    ) -> None:
        conn.execute(
            "UPDATE world_actors SET scene_id = "
            "COALESCE(physical_scene_id, virtual_scene_id) "
            "WHERE actor_type = ? AND actor_id = ?",
            (actor_type, actor_id),
        )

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

    # ------------------------------------------------------------------
    # World places / effective physical presence
    # ------------------------------------------------------------------
    @staticmethod
    def can_join_scene(
        actor_key: str,
        scene: Mapping[str, Any] | None,
        proposal: Mapping[str, Any] | None,
        now_ms: int,
    ) -> tuple[bool, str]:
        return can_join_scene(actor_key, scene, proposal, now_ms)

    @staticmethod
    def _validate_place_scope(value: Any, default: str = "local") -> str:
        scope = str(value or default).strip().lower() or default
        if scope not in {"local", "area"}:
            raise validation_error("scope 必须是 local 或 area")
        return scope

    def _bump_places_version_tx(
        self,
        conn: Any,
        now_ms: int,
        *,
        place_id: str | None = None,
    ) -> int:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?",
            ("world_places_version",),
        ).fetchone()
        try:
            current = max(0, int(row["value"])) if row is not None else 0
        except (TypeError, ValueError):
            current = 0
        version = current + 1
        conn.execute(
            "INSERT INTO app_settings(key, value, updated_at) "
            "VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
            "value = excluded.value, updated_at = excluded.updated_at",
            ("world_places_version", str(version), int(now_ms)),
        )
        if place_id:
            history_row = conn.execute(
                "SELECT value FROM app_settings WHERE key = ?",
                ("world_places_version_history",),
            ).fetchone()
            history: list[dict[str, Any]] = []
            if history_row is not None:
                try:
                    parsed = json.loads(str(history_row["value"] or "[]"))
                    if isinstance(parsed, list):
                        history = [
                            dict(item)
                            for item in parsed
                            if isinstance(item, Mapping)
                        ]
                except (TypeError, ValueError):
                    history = []
            history.append(
                {"version": int(version), "placeId": str(place_id)}
            )
            history = history[-200:]
            conn.execute(
                "INSERT INTO app_settings(key, value, updated_at) "
                "VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                "value = excluded.value, updated_at = excluded.updated_at",
                (
                    "world_places_version_history",
                    json.dumps(history, ensure_ascii=False),
                    int(now_ms),
                ),
            )
        return version

    def _place_aliases_tx(
        self, conn: Any, place_id: str
    ) -> list[str]:
        rows = conn.execute(
            "SELECT raw_alias FROM world_place_aliases "
            "WHERE place_id = ? ORDER BY created_at ASC, normalized_alias ASC",
            (str(place_id),),
        ).fetchall()
        aliases: list[str] = []
        for row in rows:
            value = str(row["raw_alias"] or "").strip()
            if value and value not in aliases:
                aliases.append(value)
        return aliases

    def _place_public_view_tx(
        self, conn: Any, place: Mapping[str, Any]
    ) -> dict[str, Any]:
        place_id = str(place.get("id") or "")
        return {
            "id": place_id,
            "name": str(
                place.get("display_name")
                or place.get("normalized_name")
                or place_id
            ),
            "scope": str(place.get("scope") or "local"),
            "visibility": str(place.get("visibility") or "open"),
            "aliases": self._place_aliases_tx(conn, place_id),
        }

    def _find_unique_open_alias_place_tx(
        self, conn: Any, normalized_alias: str
    ) -> dict[str, Any] | None:
        alias_key = str(normalized_alias or "").strip()
        if not alias_key:
            return None
        rows = conn.execute(
            "SELECT DISTINCT p.* FROM world_place_aliases a "
            "JOIN world_places p ON p.id = a.place_id "
            "WHERE a.normalized_alias = ? AND p.visibility = 'open' "
            "AND p.merged_into_place_id IS NULL",
            (alias_key,),
        ).fetchall()
        if len(rows) != 1:
            return None
        return dict(rows[0])

    def resolve_or_create_place_tx(
        self,
        conn: Any,
        actor_key: str,
        raw_location: Any,
        now_ms: int,
        *,
        visibility_hint: str | None = None,
        scope_hint: str | None = None,
    ) -> dict[str, Any] | None:
        normalized = normalize_location_name(raw_location)
        if not normalized:
            return None
        hint = None
        if visibility_hint is not None:
            hint = str(visibility_hint or "").strip().lower()
            if hint not in {"open", "private"}:
                raise validation_error("visibility 必须是 open 或 private")
        scope = self._validate_place_scope(scope_hint)
        owner_key = str(actor_key or "").strip()
        if normalized in _PRIVATE_GENERIC_PLACES:
            place_id = f"private:{owner_key}:{normalized}"
            normalized_key = place_id
            visibility = "private"
            owner_actor_key = owner_key or None
        else:
            visibility = hint or "open"
            normalized_key = normalized
            place_id = f"place:{normalized}"
            owner_actor_key = owner_key if visibility == "private" else None
        raw_text = re.sub(r"\s+", " ", str(raw_location or "").strip())
        display_name = raw_text[:80] or normalized
        existing_row = conn.execute(
            "SELECT * FROM world_places WHERE normalized_name = ? "
            "OR id = ? ORDER BY CASE WHEN normalized_name = ? THEN 0 ELSE 1 END "
            "LIMIT 1",
            (normalized_key, place_id, normalized_key),
        ).fetchone()
        existing: dict[str, Any] | None = (
            dict(existing_row) if existing_row is not None else None
        )
        if existing is not None and existing.get("merged_into_place_id"):
            existing = self._place_row_by_id(
                conn, existing.get("merged_into_place_id")
            )
        if existing is None and visibility == "open":
            existing = self._find_unique_open_alias_place_tx(
                conn, normalized
            )
        if existing is not None:
            updates: list[str] = []
            params: list[Any] = []
            if (
                hint == "private"
                and existing.get("visibility") != "private"
            ):
                updates.append("visibility = 'private'")
                if not str(existing.get("owner_actor_key") or "").strip():
                    updates.append("owner_actor_key = ?")
                    params.append(owner_actor_key)
            if scope_hint is not None and str(
                existing.get("scope") or "local"
            ) != scope:
                updates.append("scope = ?")
                params.append(scope)
            updates.append("updated_at = ?")
            params.append(int(now_ms))
            params.extend(
                [str(existing.get("id")), str(existing.get("normalized_name"))]
            )
            conn.execute(
                f"UPDATE world_places SET {', '.join(updates)} "
                "WHERE id = ? AND normalized_name = ?",
                tuple(params),
            )
            refreshed = conn.execute(
                "SELECT * FROM world_places WHERE id = ?",
                (existing.get("id"),),
            ).fetchone()
            return dict(refreshed) if refreshed is not None else existing
        conn.execute(
            "INSERT INTO world_places("
            "id, normalized_name, display_name, visibility, scope, "
            "owner_actor_key, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                place_id,
                normalized_key,
                display_name,
                visibility,
                scope,
                owner_actor_key,
                int(now_ms),
                int(now_ms),
            ),
        )
        if visibility == "open":
            self._bump_places_version_tx(
                conn, int(now_ms), place_id=place_id
            )
        row = conn.execute(
            "SELECT * FROM world_places WHERE id = ?", (place_id,)
        ).fetchone()
        assert row is not None
        return dict(row)

    def _resolve_write_place_tx(
        self,
        conn: Any,
        actor_key: str,
        raw_location: Any,
        now_ms: int,
        *,
        place_id: str | None = None,
        place_scope: str | None = None,
        visibility_hint: str | None = None,
    ) -> dict[str, Any] | None:
        scope = (
            self._validate_place_scope(place_scope)
            if place_scope is not None
            else None
        )
        explicit = self._place_row_by_id(conn, place_id) if place_id else None
        if explicit is not None:
            updates: list[str] = []
            params: list[Any] = []
            if scope is not None and str(
                explicit.get("scope") or "local"
            ) != scope:
                updates.append("scope = ?")
                params.append(scope)
            if (
                visibility_hint == "private"
                and str(explicit.get("visibility") or "open") != "private"
            ):
                updates.append("visibility = 'private'")
                if not str(explicit.get("owner_actor_key") or "").strip():
                    updates.append("owner_actor_key = ?")
                    params.append(str(actor_key or "").strip() or None)
            if updates:
                updates.append("updated_at = ?")
                params.append(int(now_ms))
                params.append(str(explicit["id"]))
                conn.execute(
                    f"UPDATE world_places SET {', '.join(updates)} "
                    "WHERE id = ?",
                    tuple(params),
                )
                explicit = self._place_row_by_id(
                    conn, explicit["id"]
                ) or explicit
            return explicit
        return self.resolve_or_create_place_tx(
            conn,
            actor_key,
            raw_location,
            now_ms,
            visibility_hint=visibility_hint,
            scope_hint=scope,
        )

    def list_open_places(
        self, now_ms: int | None = None
    ) -> dict[str, Any]:
        del now_ms
        with self.db._db_lock:
            conn = self.db.conn
            version = self.db.get_world_places_version()
            rows = conn.execute(
                "SELECT * FROM world_places "
                "WHERE visibility = 'open' AND merged_into_place_id IS NULL "
                "ORDER BY updated_at DESC, created_at DESC, rowid DESC"
            ).fetchall()
            places = [
                self._place_public_view_tx(conn, dict(row))
                for row in rows
            ]
        return {"placesVersion": int(version), "places": places}

    def _open_places_since_tx(
        self, conn: Any, expected_version: int
    ) -> list[dict[str, Any]]:
        history_row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?",
            ("world_places_version_history",),
        ).fetchone()
        place_ids: list[str] = []
        if history_row is not None:
            try:
                parsed = json.loads(str(history_row["value"] or "[]"))
            except (TypeError, ValueError):
                parsed = []
            if isinstance(parsed, list):
                for item in parsed:
                    if not isinstance(item, Mapping):
                        continue
                    try:
                        change_version = int(item.get("version") or 0)
                    except (TypeError, ValueError):
                        continue
                    if change_version <= expected_version:
                        continue
                    place_id = str(item.get("placeId") or "").strip()
                    if place_id and place_id not in place_ids:
                        place_ids.append(place_id)
        places: list[dict[str, Any]] = []
        if place_ids:
            for place_id in place_ids:
                row = conn.execute(
                    "SELECT * FROM world_places WHERE id = ? "
                    "AND visibility = 'open' AND merged_into_place_id IS NULL",
                    (place_id,),
                ).fetchone()
                if row is not None:
                    places.append(
                        self._place_public_view_tx(conn, dict(row))
                    )
        else:
            rows = conn.execute(
                "SELECT * FROM world_places "
                "WHERE visibility = 'open' AND merged_into_place_id IS NULL "
                "ORDER BY updated_at DESC, created_at DESC, rowid DESC"
            ).fetchall()
            places = [
                self._place_public_view_tx(conn, dict(row))
                for row in rows
            ]
        return places

    def _create_or_reuse_open_place_tx(
        self,
        conn: Any,
        *,
        actor_key: str,
        raw_text: str,
        canonical_text: str,
        scope: str,
        visibility: str,
        now_ms: int,
    ) -> tuple[dict[str, Any], bool, int]:
        canonical_norm = normalize_location_name(canonical_text)
        if not canonical_norm:
            raise validation_error("地点名称不能为空")
        owner_key = str(actor_key or "").strip()
        is_private_name = canonical_norm in _PRIVATE_GENERIC_PLACES
        if is_private_name or visibility == "private":
            actual_visibility = "private"
            if is_private_name:
                place_id = f"private:{owner_key}:{canonical_norm}"
                normalized_key = place_id
            else:
                place_id = f"place:{canonical_norm}"
                normalized_key = canonical_norm
            owner_actor_key = owner_key or None
        else:
            actual_visibility = "open"
            place_id = f"place:{canonical_norm}"
            normalized_key = canonical_norm
            owner_actor_key = None
        existing_row = conn.execute(
            "SELECT * FROM world_places WHERE normalized_name = ? OR id = ? "
            "ORDER BY CASE WHEN normalized_name = ? THEN 0 ELSE 1 END LIMIT 1",
            (normalized_key, place_id, normalized_key),
        ).fetchone()
        existing: dict[str, Any] | None = (
            dict(existing_row) if existing_row is not None else None
        )
        if existing is not None and existing.get("merged_into_place_id"):
            existing = self._place_row_by_id(
                conn, existing.get("merged_into_place_id")
            )
        if existing is None and actual_visibility == "open":
            existing = self._find_unique_open_alias_place_tx(
                conn, canonical_norm
            )
        if existing is not None:
            if str(existing.get("visibility") or "open") == "open":
                conn.execute(
                    "UPDATE world_places SET updated_at = ? WHERE id = ?",
                    (int(now_ms), str(existing["id"])),
                )
            refreshed = conn.execute(
                "SELECT * FROM world_places WHERE id = ?",
                (str(existing["id"]),),
            ).fetchone()
            place = dict(refreshed) if refreshed is not None else existing
            return place, False, self.db.get_world_places_version()
        display_name = (
            re.sub(r"\s+", " ", str(canonical_text or "").strip())[:80]
            or raw_text[:80]
            or canonical_norm
        )
        conn.execute(
            "INSERT INTO world_places("
            "id, normalized_name, display_name, visibility, scope, "
            "owner_actor_key, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                place_id,
                normalized_key,
                display_name,
                actual_visibility,
                scope,
                owner_actor_key,
                int(now_ms),
                int(now_ms),
            ),
        )
        version = self._bump_places_version_tx(
            conn, int(now_ms), place_id=place_id
        )
        row = conn.execute(
            "SELECT * FROM world_places WHERE id = ?", (place_id,)
        ).fetchone()
        assert row is not None
        return dict(row), True, version

    def resolve_place(
        self,
        *,
        actor_key: str,
        raw_location: Any,
        decision: str,
        place_id: str | None = None,
        canonical_name: str | None = None,
        scope: str = "local",
        visibility: str = "open",
        add_alias: bool = True,
        expected_places_version: int | None = None,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        now = self._now(now_ms)
        raw_text = re.sub(
            r"\s+", " ", str(raw_location or "").strip()
        )[:80]
        if not raw_text:
            raise validation_error("rawLocation 不能为空")
        normalized_raw = normalize_location_name(raw_text)
        if not normalized_raw:
            raise validation_error("rawLocation 不能为空")
        decision_value = str(decision or "").strip().lower()
        if decision_value not in {"reuse", "create"}:
            raise validation_error("decision 必须是 reuse 或 create")
        scope_value = self._validate_place_scope(scope)
        visibility_value = str(visibility or "open").strip().lower()
        if visibility_value not in {"open", "private"}:
            raise validation_error("visibility 必须是 open 或 private")
        expected: int | None = None
        if expected_places_version is not None:
            if isinstance(expected_places_version, bool):
                raise validation_error("expectedPlacesVersion 必须是整数")
            try:
                expected = int(expected_places_version)
            except (TypeError, ValueError) as exc:
                raise validation_error(
                    "expectedPlacesVersion 必须是整数"
                ) from exc
            if expected < 0:
                raise validation_error("expectedPlacesVersion 不能为负")
        with self.db._db_lock, self.db.conn:
            conn = self.db.conn
            if decision_value == "create":
                current_version = self.db.get_world_places_version()
                if expected is not None and current_version > expected:
                    raise ApiError(
                        "PLACES_VERSION_CONFLICT",
                        "开放地点版本已更新，请复检后重试",
                        409,
                        {
                            "placesVersion": int(current_version),
                            "newPlaces": self._open_places_since_tx(
                                conn, expected
                            ),
                        },
                    )
                canonical = (
                    re.sub(
                        r"\s+",
                        " ",
                        str(canonical_name or "").strip(),
                    )[:80]
                    or raw_text
                )
                place, created, version = (
                    self._create_or_reuse_open_place_tx(
                        conn,
                        actor_key=actor_key,
                        raw_text=raw_text,
                        canonical_text=canonical,
                        scope=scope_value,
                        visibility=visibility_value,
                        now_ms=now,
                    )
                )
                if (
                    created
                    and add_alias
                    and str(place.get("visibility") or "open") == "open"
                ):
                    target_norm = normalize_location_name(
                        place.get("normalized_name") or ""
                    )
                    display_norm = normalize_location_name(
                        place.get("display_name") or ""
                    )
                    if (
                        normalized_raw
                        and normalized_raw != target_norm
                        and normalized_raw != display_norm
                    ):
                        conn.execute(
                            "INSERT OR IGNORE INTO world_place_aliases("
                            "normalized_alias, place_id, raw_alias, created_at"
                            ") VALUES (?, ?, ?, ?)",
                            (
                                normalized_raw,
                                str(place["id"]),
                                raw_text,
                                int(now),
                            ),
                        )
                return {
                    "ok": True,
                    "placesVersion": int(version),
                    "place": self._place_public_view_tx(conn, place),
                    "reused": not created,
                    "forcedCreate": False,
                }
            # reuse path
            target_id = str(place_id or "").strip()
            target = self._place_row_by_id(conn, target_id)
            if (
                target is None
                or str(target.get("visibility") or "open") != "open"
            ):
                raise validation_error("placeId 不存在或不是开放地点")
            raw_numbers = re.findall(r"\d+", raw_text)
            target_numbers = re.findall(
                r"\d+",
                f"{target.get('display_name') or ''} "
                f"{target.get('normalized_name') or ''}",
            )
            if (
                raw_numbers
                and target_numbers
                and set(raw_numbers) != set(target_numbers)
            ):
                place, created, version = (
                    self._create_or_reuse_open_place_tx(
                        conn,
                        actor_key=actor_key,
                        raw_text=raw_text,
                        canonical_text=raw_text,
                        scope=scope_value,
                        visibility=visibility_value,
                        now_ms=now,
                    )
                )
                return {
                    "ok": True,
                    "placesVersion": int(version),
                    "place": self._place_public_view_tx(conn, place),
                    "reused": False,
                    "forcedCreate": True,
                }
            version = self.db.get_world_places_version()
            if add_alias:
                target_norm = normalize_location_name(
                    target.get("normalized_name") or ""
                )
                display_norm = normalize_location_name(
                    target.get("display_name") or ""
                )
                if (
                    normalized_raw
                    and normalized_raw != target_norm
                    and normalized_raw != display_norm
                ):
                    cursor = conn.execute(
                        "INSERT OR IGNORE INTO world_place_aliases("
                        "normalized_alias, place_id, raw_alias, created_at"
                        ") VALUES (?, ?, ?, ?)",
                        (
                            normalized_raw,
                            target_id,
                            raw_text,
                            int(now),
                        ),
                    )
                    if cursor.rowcount and cursor.rowcount > 0:
                        version = self._bump_places_version_tx(
                            conn, int(now), place_id=target_id
                        )
                conn.execute(
                    "UPDATE world_places SET updated_at = ? WHERE id = ?",
                    (int(now), target_id),
                )
                target = self._place_row_by_id(conn, target_id) or target
            return {
                "ok": True,
                "placesVersion": int(version),
                "place": self._place_public_view_tx(conn, target),
                "reused": True,
                "forcedCreate": False,
            }

    @staticmethod
    def _extract_place_number_tokens(text: Any) -> set[str]:
        raw = str(text or "")
        tokens: set[str] = set(re.findall(r"\d+", raw))
        cn_digits = {
            "一": "1",
            "二": "2",
            "两": "2",
            "三": "3",
            "四": "4",
            "五": "5",
            "六": "6",
            "七": "7",
            "八": "8",
            "九": "9",
            "十": "10",
            "负一": "-1",
            "地下一": "-1",
            "地下二": "-2",
        }
        for match in re.finditer(
            r"(负一|地下一|地下二|[一二两三四五六七八九十])(?:楼|层|号|室|区|栋|座|馆)",
            raw,
        ):
            mapped = cn_digits.get(match.group(1))
            if mapped:
                tokens.add(f"f:{mapped}")
        for match in re.finditer(r"(\d+)(?:楼|层|f|F)", raw):
            tokens.add(f"f:{match.group(1)}")
        return tokens

    @staticmethod
    def _has_attached_subspace_mismatch(name_a: Any, name_b: Any) -> bool:
        subspaces = (
            "门口",
            "门外",
            "门前",
            "旁边",
            "对面",
            "外面",
            "外边",
            "楼下",
            "楼上",
            "停车场",
            "咖啡厅",
            "咖啡馆",
            "楼梯间",
            "楼梯口",
            "电梯口",
            "卫生间",
            "洗手间",
            "厕所",
            "阳台",
            "天台",
        )
        a = str(name_a or "").strip()
        b = str(name_b or "").strip()
        for token in subspaces:
            if (token in a) != (token in b):
                return True
        return False

    def merge_place_as_alias(
        self,
        *,
        actor_key: str,
        source_place_id: str,
        target_place_id: str,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        """Logically merge an unoccupied duplicate open place into target as alias.

        Preserves the source row with ``merged_into_place_id`` instead of
        physically deleting it so historical ``world_events``, ``world_scenes``
        and ``world_proposals`` references remain intact.
        """

        now = self._now(now_ms)
        raw_source_id = str(source_place_id or "").strip()
        raw_target_id = str(target_place_id or "").strip()
        if not raw_source_id or not raw_target_id:
            raise validation_error("sourcePlaceId 与 targetPlaceId 不能为空")
        with self.db._db_lock, self.db.conn:
            conn = self.db.conn
            self._materialize_tx(conn, now)
            raw_source_row = conn.execute(
                "SELECT * FROM world_places WHERE id = ?", (raw_source_id,)
            ).fetchone()
            target = self._place_row_by_id(conn, raw_target_id)
            if raw_source_row is None or target is None:
                raise validation_error("源地点或目标地点不存在")
            source = self._place_row_by_id(conn, raw_source_id)
            if source is None:
                raise validation_error("源地点不存在")
            version = self.db.get_world_places_version()
            if str(source["id"]) == str(target["id"]):
                already = bool(dict(raw_source_row).get("merged_into_place_id"))
                return {
                    "ok": True,
                    "merged": False,
                    "alreadyMerged": already,
                    "reason": "already_same_place",
                    "placesVersion": int(version),
                    "place": self._place_public_view_tx(conn, target),
                }
            if (
                str(source.get("visibility") or "open") != "open"
                or str(target.get("visibility") or "open") != "open"
            ):
                return {
                    "ok": True,
                    "merged": False,
                    "reason": "non_open_place",
                    "placesVersion": int(version),
                }
            if str(target.get("scope") or "local") != "local":
                return {
                    "ok": True,
                    "merged": False,
                    "reason": "target_not_local",
                    "placesVersion": int(version),
                }
            src_name = str(source.get("display_name") or "").strip()
            tgt_name = str(target.get("display_name") or "").strip()
            src_nums = self._extract_place_number_tokens(src_name)
            tgt_nums = self._extract_place_number_tokens(tgt_name)
            if src_nums and tgt_nums and src_nums != tgt_nums:
                return {
                    "ok": True,
                    "merged": False,
                    "reason": "number_conflict",
                    "placesVersion": int(version),
                }
            if self._has_attached_subspace_mismatch(src_name, tgt_name):
                return {
                    "ok": True,
                    "merged": False,
                    "reason": "subspace_mismatch",
                    "placesVersion": int(version),
                }
            src_id = str(source["id"])
            tgt_id = str(target["id"])
            occupied_actor = conn.execute(
                "SELECT 1 FROM world_actors "
                "WHERE (place_id = ? AND movement_state != 'unknown' "
                "  AND (expires_at IS NULL OR expires_at > ?)) "
                "OR (destination_place_id = ? AND movement_state = 'en_route') "
                "LIMIT 1",
                (src_id, int(now), src_id),
            ).fetchone()
            occupied_scene = conn.execute(
                "SELECT 1 FROM world_scenes "
                "WHERE status = 'active' AND place_id = ? LIMIT 1",
                (src_id,),
            ).fetchone()
            occupied_chat = conn.execute(
                "SELECT 1 FROM conversations "
                "WHERE kind = 'world' AND world_place_id = ? "
                "AND archived_at IS NULL LIMIT 1",
                (src_id,),
            ).fetchone()
            if occupied_actor or occupied_scene or occupied_chat:
                return {
                    "ok": True,
                    "merged": False,
                    "reason": "source_place_occupied",
                    "placesVersion": int(version),
                }
            target_norms = {
                normalize_location_name(target.get("normalized_name") or ""),
                normalize_location_name(tgt_name),
            }
            src_norm = normalize_location_name(src_name)
            if src_norm and src_norm not in target_norms:
                conn.execute(
                    "INSERT OR IGNORE INTO world_place_aliases("
                    "normalized_alias, place_id, raw_alias, created_at"
                    ") VALUES (?, ?, ?, ?)",
                    (src_norm, tgt_id, src_name, int(now)),
                )
            old_aliases = conn.execute(
                "SELECT normalized_alias, raw_alias, created_at "
                "FROM world_place_aliases WHERE place_id = ?",
                (src_id,),
            ).fetchall()
            for alias_row in old_aliases:
                norm_alias = str(alias_row["normalized_alias"] or "").strip()
                if norm_alias and norm_alias not in target_norms:
                    conn.execute(
                        "INSERT OR IGNORE INTO world_place_aliases("
                        "normalized_alias, place_id, raw_alias, created_at"
                        ") VALUES (?, ?, ?, ?)",
                        (
                            norm_alias,
                            tgt_id,
                            str(alias_row["raw_alias"] or norm_alias),
                            int(alias_row["created_at"] or now),
                        ),
                    )
            conn.execute(
                "DELETE FROM world_place_aliases WHERE place_id = ?",
                (src_id,),
            )
            conn.execute(
                "UPDATE world_places SET merged_into_place_id = ?, updated_at = ? "
                "WHERE id = ? OR merged_into_place_id = ?",
                (tgt_id, int(now), src_id, src_id),
            )
            conn.execute(
                "UPDATE world_places SET updated_at = ? WHERE id = ?",
                (int(now), tgt_id),
            )
            version = self._bump_places_version_tx(
                conn, int(now), place_id=tgt_id
            )
            actor_type, actor_id = self._parse_actor_key(actor_key)
            self._insert_transition(
                conn,
                int(now),
                actor_type or "system",
                actor_id or "world",
                "place_merged_alias",
                summary=f"地点「{src_name}」归并为「{tgt_name}」的别名",
                detail={
                    "sourcePlaceId": src_id,
                    "sourceName": src_name,
                    "targetPlaceId": tgt_id,
                    "targetName": tgt_name,
                },
            )
            refreshed = self._place_row_by_id(conn, tgt_id) or target
            return {
                "ok": True,
                "merged": True,
                "sourcePlaceId": src_id,
                "targetPlaceId": tgt_id,
                "placesVersion": int(version),
                "place": self._place_public_view_tx(conn, refreshed),
            }

    def _place_row_by_id(
        self, conn: Any, place_id: Any
    ) -> dict[str, Any] | None:
        key = str(place_id or "").strip()
        if not key:
            return None
        seen: set[str] = set()
        current: dict[str, Any] | None = None
        for _ in range(8):
            if not key or key in seen:
                break
            seen.add(key)
            row = conn.execute(
                "SELECT * FROM world_places WHERE id = ?", (key,)
            ).fetchone()
            if row is None:
                return current
            current = dict(row)
            merged_into = str(
                current.get("merged_into_place_id") or ""
            ).strip()
            if not merged_into or merged_into in seen:
                return current
            key = merged_into
        return current

    def _scene_place_tx(
        self,
        conn: Any,
        scene: Mapping[str, Any],
        now_ms: int,
    ) -> dict[str, Any] | None:
        existing = self._place_row_by_id(conn, scene.get("place_id"))
        if existing is not None:
            if (
                str(existing.get("visibility") or "open") == "private"
                and str(scene.get("visibility") or "open") != "private"
            ):
                conn.execute(
                    "UPDATE world_scenes SET visibility = 'private' "
                    "WHERE id = ?",
                    (str(scene["id"]),),
                )
            return existing
        creator_key = self._actor_key(
            str(scene.get("created_by_type") or "system"),
            str(scene.get("created_by_id") or "system"),
        )
        place = self.resolve_or_create_place_tx(
            conn,
            creator_key,
            scene.get("location"),
            now_ms,
            visibility_hint=(
                "private"
                if str(scene.get("visibility") or "open") == "private"
                else None
            ),
        )
        if place is None:
            return None
        conn.execute(
            "UPDATE world_scenes SET place_id = ?, updated_at = ? "
            "WHERE id = ?",
            (place["id"], int(now_ms), str(scene["id"])),
        )
        if (
            place.get("visibility") == "private"
            and str(scene.get("visibility") or "open") != "private"
        ):
            conn.execute(
                "UPDATE world_scenes SET visibility = 'private' WHERE id = ?",
                (str(scene["id"]),),
            )
        return place

    def _actor_effective_place_tx(
        self,
        conn: Any,
        row: Mapping[str, Any],
        now_ms: int,
        tz_map: Mapping[Any, Any] | None = None,
        explicit_tz: str | None = None,
        *,
        projection: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        actor_type = str(row.get("actor_type") or "")
        actor_id = str(row.get("actor_id") or "")
        actor_key = self._actor_key(actor_type, actor_id)
        proj = (
            dict(projection)
            if isinstance(projection, Mapping)
            else self._resolve_actor_projection(
                conn,
                row,
                now_ms,
                tz_map,
                explicit_tz=explicit_tz,
            )
        )
        movement_state = str(
            row.get("movement_state") or "present"
        ).strip().lower()
        if movement_state != "present":
            return None, proj
        physical_scene = proj.get("physical_scene")
        if isinstance(physical_scene, Mapping):
            place = self._scene_place_tx(
                conn, physical_scene, now_ms
            )
            return place, proj
        virtual_scene = proj.get("virtual_scene")
        if proj.get("transient_active"):
            raw_location = str(
                proj.get("personal_location") or ""
            ).strip()
        elif virtual_scene is not None and physical_scene is None:
            # Pure online co-play must still project from the physical
            # personal location / routine baseline, never the virtual scene.
            raw_location = str(
                proj.get("personal_location") or ""
            ).strip()
            if not raw_location or raw_location.lower() == "unknown":
                raw_location = str(proj.get("location") or "").strip()
        else:
            raw_location = str(proj.get("location") or "").strip()
        if not raw_location or raw_location.lower() == "unknown":
            stored_place = self._place_row_by_id(
                conn, row.get("place_id")
            )
            if stored_place is not None:
                return stored_place, proj
            return None, proj
        stored_place_id = str(row.get("place_id") or "").strip()
        if (
            stored_place_id
            and str(proj.get("confidence") or "").lower() != "routine"
        ):
            stored_place = self._place_row_by_id(conn, stored_place_id)
            if stored_place is not None:
                return stored_place, proj
        place = self.resolve_or_create_place_tx(
            conn, actor_key, raw_location, now_ms
        )
        if place is not None:
            current_place_id = str(row.get("place_id") or "").strip()
            if current_place_id != str(place.get("id") or ""):
                conn.execute(
                    "UPDATE world_actors SET place_id = ?, "
                    "place_arrived_at = ? "
                    "WHERE actor_type = ? AND actor_id = ?",
                    (
                        str(place["id"]),
                        int(now_ms),
                        actor_type,
                        actor_id,
                    ),
                )
        return place, proj

    def _snapshot_actor_place_tx(
        self,
        conn: Any,
        row: Mapping[str, Any],
        now_ms: int,
        tz_map: Mapping[Any, Any] | None = None,
        explicit_tz: str | None = None,
    ) -> tuple[str | None, str]:
        movement = str(
            row.get("movement_state") or "present"
        ).strip().lower()
        if movement != "present":
            return None, movement
        place, _proj = self._actor_effective_place_tx(
            conn,
            row,
            now_ms,
            tz_map,
            explicit_tz=explicit_tz,
        )
        return (
            str(place["id"]) if place is not None else None,
            movement,
        )

    def _online_bot_ids_for_world(self) -> set[str] | None:
        hub = self.hub
        if hub is None:
            return None
        is_online = getattr(hub, "is_bot_online", None)
        if callable(is_online):
            try:
                rows = self.db.conn.execute(
                    "SELECT id FROM bots"
                ).fetchall()
            except Exception:  # noqa: BLE001
                rows = []
            online_ids = {
                str(row["id"])
                for row in rows
                if bool(is_online(str(row["id"])))
            }
            if online_ids:
                return online_ids
            # An explicitly overridden predicate (e.g. tests simulating all
            # offline bots) is authoritative.  A bare real hub with no sockets
            # yet keeps offline-safe best effort notifications available when
            # callers only spy on hub.send_to_bot.
            try:
                hub_dict = getattr(hub, "__dict__", {})
            except Exception:  # noqa: BLE001
                hub_dict = {}
            if "is_bot_online" in hub_dict:
                return set()
            # Only allow the legacy spy-only test path to see all enabled
            # bots when hub dispatch itself has been replaced.
            if callable(hub_dict.get("send_to_bot")) or callable(
                hub_dict.get("send_to_user")
            ):
                return None
            return set()
        online_ids = getattr(hub, "online_bot_ids", None)
        if callable(online_ids):
            try:
                return {str(item) for item in (online_ids() or [])}
            except Exception:  # noqa: BLE001
                return set()
        return None

    def _is_bot_online_for_world(self, bot_id: str) -> bool:
        online = self._online_bot_ids_for_world()
        return online is None or str(bot_id) in online

    def _actors_at_place_tx(
        self,
        conn: Any,
        place_id: str,
        now_ms: int,
        tz_map: Mapping[Any, Any] | None = None,
        *,
        exclude: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        place_row = self._place_row_by_id(conn, place_id)
        if place_row is None:
            return []
        if str(place_row.get("visibility") or "open") != "open":
            return []
        if str(place_row.get("scope") or "local") != "local":
            return []
        rows = conn.execute(
            "SELECT * FROM world_actors ORDER BY updated_at ASC, "
            "actor_type ASC, actor_id ASC"
        ).fetchall()
        result: list[dict[str, Any]] = []
        for raw in rows:
            row = dict(raw)
            actor_type = str(row.get("actor_type") or "")
            actor_id = str(row.get("actor_id") or "")
            if not actor_type or not actor_id:
                continue
            if exclude is not None and (actor_type, actor_id) == exclude:
                continue
            if actor_type == "bot":
                bot_row = conn.execute(
                    "SELECT enabled FROM bots WHERE id = ?",
                    (actor_id,),
                ).fetchone()
                if bot_row is not None and not bool(bot_row["enabled"]):
                    continue
            projection = self._resolve_actor_projection(
                conn, row, now_ms, tz_map
            )
            place, _ = self._actor_effective_place_tx(
                conn,
                row,
                now_ms,
                tz_map,
                projection=projection,
            )
            if place is None or str(place.get("id") or "") != str(place_id):
                continue
            if str(place.get("visibility") or "open") != "open":
                continue
            physical_scene = projection.get("physical_scene")
            scene_id = (
                str(physical_scene.get("id"))
                if isinstance(physical_scene, Mapping)
                else None
            )
            scene_activity = (
                str(physical_scene.get("activity") or "")
                if isinstance(physical_scene, Mapping)
                else ""
            )
            location = str(projection.get("location") or "").strip()
            stored_place_matches = (
                str(row.get("place_id") or "") == str(place.get("id") or "")
            )
            if not location or location.lower() == "unknown":
                if stored_place_matches:
                    location = str(place.get("display_name") or "").strip()
                if not location or location.lower() == "unknown":
                    continue
            tier = str(projection.get("tier") or "unknown")
            confidence = str(projection.get("confidence") or "unknown")
            if (
                (tier.lower() == "unknown" or confidence.lower() == "unknown")
                and (scene_id is not None or stored_place_matches)
            ):
                if tier.lower() == "unknown":
                    tier = "activity"
                if confidence.lower() == "unknown":
                    confidence = "authoritative"
            if tier.lower() == "unknown" or confidence.lower() == "unknown":
                continue
            activity = str(projection.get("activity") or "").strip()
            if not activity or activity.lower() == "unknown":
                activity = scene_activity or str(
                    place.get("display_name") or "在场"
                )
            result.append(
                {
                    "row": row,
                    "projection": projection,
                    "place": place,
                    "actorType": actor_type,
                    "actorId": actor_id,
                    "displayName": self._display_name(
                        conn, actor_type, actor_id
                    ),
                    "activity": activity,
                    "confidence": confidence,
                    "tier": tier,
                    "physicalSceneId": scene_id,
                    "sceneActivity": scene_activity,
                    "movementState": str(
                        row.get("movement_state") or "present"
                    ),
                }
            )
        return result

    def _nearby_tx(
        self,
        conn: Any,
        actor_type: str,
        actor_id: str,
        row: Mapping[str, Any],
        projection: Mapping[str, Any],
        place: Mapping[str, Any] | None,
        now_ms: int,
        tz_map: Mapping[Any, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if place is None:
            return [], []
        if str(place.get("visibility") or "open") != "open":
            return [], []
        if str(place.get("scope") or "local") != "local":
            return [], []
        if str(row.get("movement_state") or "present").lower() != "present":
            return [], []
        physical_scene = projection.get("physical_scene")
        virtual_scene = projection.get("virtual_scene")
        if virtual_scene is not None and physical_scene is None:
            # Only-online companions must never observe physical nearby data.
            return [], []
        place_id = str(place.get("id") or "")
        viewer_scene_id = (
            str(physical_scene.get("id"))
            if isinstance(physical_scene, Mapping)
            else None
        )
        nearby_actors: list[dict[str, Any]] = []
        for item in self._actors_at_place_tx(
            conn,
            place_id,
            now_ms,
            tz_map,
            exclude=(actor_type, actor_id),
        ):
            other_scene_id = item.get("physicalSceneId")
            if (
                viewer_scene_id is not None
                and other_scene_id == viewer_scene_id
            ):
                continue
            nearby_actors.append(
                {
                    "actorType": item["actorType"],
                    "actorId": item["actorId"],
                    "displayName": item["displayName"],
                    "activity": item["activity"],
                    "sceneId": other_scene_id,
                    "sceneActivity": item["sceneActivity"] or None,
                    "confidence": item["confidence"],
                }
            )
        nearby_scenes: list[dict[str, Any]] = []
        scene_rows = conn.execute(
            "SELECT * FROM world_scenes WHERE place_id = ? "
            "AND status = 'active' AND mode = 'physical' "
            "AND COALESCE(visibility, 'open') = 'open' "
            "ORDER BY updated_at DESC, id DESC",
            (place_id,),
        ).fetchall()
        for raw_scene in scene_rows:
            scene = dict(raw_scene)
            scene_id = str(scene["id"])
            if viewer_scene_id == scene_id:
                continue
            members = [
                {
                    "actorType": str(member["actor_type"]),
                    "actorId": str(member["actor_id"]),
                    "displayName": self._display_name(
                        conn,
                        str(member["actor_type"]),
                        str(member["actor_id"]),
                    ),
                }
                for member in self._scene_member_rows(
                    conn, scene_id, "physical"
                )
            ]
            nearby_scenes.append(
                {
                    "id": scene_id,
                    "activity": str(scene.get("activity") or ""),
                    "location": str(scene.get("location") or ""),
                    "members": members,
                    "memberNames": [
                        str(item["displayName"]) for item in members
                    ],
                }
            )
        return nearby_actors, nearby_scenes

    def _recent_places_tx(
        self, conn: Any, limit: int = RECENT_PLACES_LIMIT
    ) -> list[str]:
        rows = conn.execute(
            "SELECT display_name FROM world_places "
            "WHERE visibility = 'open' "
            "AND normalized_name NOT LIKE 'private:%' "
            "ORDER BY updated_at DESC, created_at DESC, rowid DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        names: list[str] = []
        for row in rows:
            name = str(row["display_name"] or "").strip()
            if name and name not in names:
                names.append(name)
        return names

    def _build_user_view_payload_tx(
        self,
        conn: Any,
        user_id: str,
        now_ms: int,
        tz_name: str | None = None,
        tz_map: Mapping[Any, Any] | None = None,
    ) -> dict[str, Any]:
        view = self._build_view_tx(
            conn, "user", user_id, now_ms, tz_name, tz_map
        )
        view["recentPlaces"] = self._recent_places_tx(conn)
        return view

    def _make_user_event(
        self, user_id: str, view: Mapping[str, Any]
    ) -> dict[str, Any]:
        return {
            "userIds": [str(user_id)],
            "type": "world.view.updated",
            "view": dict(view),
        }

    @staticmethod
    def _online_user_models(conn: Any) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in conn.execute(
                "SELECT id, username, display_name FROM users "
                "ORDER BY id ASC"
            ).fetchall()
        ]

    def _append_user_view_event_tx(
        self,
        conn: Any,
        user_id: str,
        now_ms: int,
        events: list[dict[str, Any]],
        tz_name: str | None = None,
        tz_map: Mapping[Any, Any] | None = None,
    ) -> None:
        uid = str(user_id or "").strip()
        if not uid:
            return
        try:
            view = self._build_user_view_payload_tx(
                conn, uid, now_ms, tz_name, tz_map
            )
        except Exception:  # noqa: BLE001 - view event is best effort
            return
        events.append(self._make_user_event(uid, view))

    def _bot_unfinished_interactions_tx(
        self, conn: Any, bot_key: str, user_key: str | None, now_ms: int
    ) -> int:
        rows = conn.execute(
            "SELECT * FROM world_proposals "
            "WHERE status = 'proposed' AND expires_at > ?",
            (int(now_ms),),
        ).fetchall()
        score = 0
        for raw in rows:
            proposal = dict(raw)
            participants = {
                self._actor_key(
                    str(proposal.get("proposer_type") or ""),
                    str(proposal.get("proposer_id") or ""),
                )
            }
            participants.update(
                str(item)
                for item in _parse_json_list(
                    proposal.get("targets_json")
                )
            )
            if bot_key not in participants:
                continue
            score += 1
            if user_key and user_key in participants:
                score += 1
        return score

    def _maybe_greet_candidate_tx(
        self,
        conn: Any,
        arriver_type: str,
        arriver_id: str,
        arriver_name: str,
        place: Mapping[str, Any],
        now_ms: int,
        events: list[dict[str, Any]],
        tz_map: Mapping[Any, Any] | None = None,
    ) -> dict[str, Any] | None:
        if str(place.get("visibility") or "open") != "open":
            return None
        if str(place.get("scope") or "local") != "local":
            return None
        place_id = str(place.get("id") or "")
        if not place_id:
            return None
        place_name = str(place.get("display_name") or "").strip()
        present = self._actors_at_place_tx(
            conn, place_id, now_ms, tz_map
        )
        users = [item for item in present if item["actorType"] == "user"]
        bots = [item for item in present if item["actorType"] == "bot"]
        user_id = ""
        if arriver_type == "user":
            user_id = arriver_id
            if not bots:
                return None
        elif arriver_type == "bot":
            if not users:
                return None
            user_id = str(users[0]["actorId"])
        else:
            return None
        user_key = (
            self._actor_key("user", user_id) if user_id else None
        )
        candidates: list[tuple[tuple[int, int, str], dict[str, Any]]] = []
        online_ids = self._online_bot_ids_for_world()
        for item in bots:
            bot_id = str(item["actorId"])
            if online_ids is not None and bot_id not in online_ids:
                continue
            if str(item.get("tier") or "").lower() == "transient":
                continue
            projection = item.get("projection") or {}
            if projection.get("transient_active"):
                continue
            if (
                projection.get("virtual_scene") is not None
                and projection.get("physical_scene") is None
            ):
                continue
            row = item["row"]
            last_greet = row.get("last_encounter_greet_at")
            if last_greet is not None:
                try:
                    if int(now_ms) - int(last_greet) <= ENCOUNTER_GREET_COOLDOWN_MS:
                        continue
                except (TypeError, ValueError):
                    pass
            unfinished = self._bot_unfinished_interactions_tx(
                conn,
                self._actor_key("bot", bot_id),
                user_key,
                now_ms,
            )
            updated_at = int(row.get("updated_at") or 0)
            score = (-unfinished, -updated_at, bot_id)
            candidates.append((score, item))
        if not candidates:
            return None
        candidates.sort(key=lambda pair: pair[0])
        chosen = candidates[0][1]
        chosen_id = str(chosen["actorId"])
        conn.execute(
            "UPDATE world_actors SET last_encounter_greet_at = ? "
            "WHERE actor_type = 'bot' AND actor_id = ?",
            (int(now_ms), chosen_id),
        )
        nearby_names: list[str] = []
        for item in present:
            if (
                item["actorType"] == "bot"
                and str(item["actorId"]) == chosen_id
            ):
                continue
            name = str(item.get("displayName") or "").strip()
            if name and name not in nearby_names:
                nearby_names.append(name)
        trigger_actor = {
            "actorType": arriver_type,
            "actorId": arriver_id,
            "displayName": arriver_name,
            "type": arriver_type,
            "id": arriver_id,
            "name": arriver_name,
        }
        active_world_chat = (
            self.world_chats.get_active_world_chat_tx(conn, place_id)
        )
        event = self._make_event(
            "world.encounter.greet_candidate",
            [chosen_id],
            placeId=place_id,
            placeName=place_name,
            triggerActor=trigger_actor,
            nearbyNames=nearby_names,
            userId=user_id or None,
            worldConversationId=(
                str(active_world_chat["id"])
                if active_world_chat is not None
                else None
            ),
            suggestedChannelType="direct",
            reason="encounter_greet",
        )
        events.append(event)
        return {
            "candidateBotId": chosen_id,
            "event": event,
            "userId": user_id or None,
            "placeId": place_id,
        }

    def _sync_place_arrived_at_tx(
        self,
        conn: Any,
        actor_type: str,
        actor_id: str,
        old_place_id: str | None,
        old_movement: str,
        new_place_id: str | None,
        new_movement: str,
        now_ms: int,
    ) -> None:
        old_present = bool(old_place_id) and old_movement == "present"
        new_present = bool(new_place_id) and new_movement == "present"
        if new_present and (
            not old_present or str(old_place_id or "") != str(new_place_id or "")
        ):
            conn.execute(
                "UPDATE world_actors SET place_arrived_at = ? "
                "WHERE actor_type = ? AND actor_id = ?",
                (int(now_ms), actor_type, actor_id),
            )
        elif not new_present:
            conn.execute(
                "UPDATE world_actors SET place_arrived_at = NULL "
                "WHERE actor_type = ? AND actor_id = ?",
                (actor_type, actor_id),
            )

    def _record_place_leave_tx(
        self,
        conn: Any,
        actor_type: str,
        actor_id: str,
        actor_name: str,
        old_place_id: str,
        old_place_name: str | None,
        new_place_id: str | None,
        new_movement: str,
        now_ms: int,
    ) -> None:
        if not old_place_id:
            return
        self._insert_transition(
            conn,
            now_ms,
            actor_type,
            actor_id,
            "place_leave",
            summary=(
                f"{actor_name} 离开了{old_place_name or ''}"
                if old_place_name
                else f"{actor_name} 离开了现场"
            ),
            detail={
                "placeId": str(old_place_id),
                "newPlaceId": new_place_id,
                "movementState": new_movement,
            },
        )

    @staticmethod
    def _world_event_target_keys(row: Mapping[str, Any]) -> list[str]:
        return [
            str(item)
            for item in _parse_json_list(row.get("target_keys_json"))
            if str(item or "").strip()
        ]

    @staticmethod
    def _world_event_actor_key(row: Mapping[str, Any]) -> str:
        return (
            f"{str(row.get('actor_type') or '').strip()}:"
            f"{str(row.get('actor_id') or '').strip()}"
        )

    def _world_event_view(
        self, conn: Any, row: Mapping[str, Any]
    ) -> dict[str, Any]:
        actor_type = str(row.get("actor_type") or "")
        actor_id = str(row.get("actor_id") or "")
        targets: list[dict[str, Any]] = []
        for key in self._world_event_target_keys(row):
            target_type, target_id = self._parse_actor_key(key)
            if not target_type or not target_id:
                continue
            targets.append(
                {
                    "actorType": target_type,
                    "actorId": target_id,
                    "displayName": self._display_name(
                        conn, target_type, target_id
                    ),
                }
            )
        return {
            "id": str(row["id"]),
            "placeId": str(row.get("place_id") or ""),
            "actorType": actor_type,
            "actorId": actor_id,
            "actorName": self._display_name(
                conn, actor_type, actor_id
            ),
            "targets": targets,
            "description": str(row.get("description") or ""),
            "kind": str(row.get("kind") or "ongoing"),
            "createdAt": int(row.get("created_at") or 0),
            "expiresAt": int(row.get("expires_at") or 0),
        }

    def _end_world_events_for_departure_tx(
        self,
        conn: Any,
        actor_key: str,
        old_place_id: str | None,
        now_ms: int,
    ) -> None:
        place_id = str(old_place_id or "").strip()
        if not place_id or not actor_key:
            return
        rows = conn.execute(
            "SELECT * FROM world_events WHERE place_id = ? "
            "AND status = 'active' AND kind = 'ongoing'",
            (place_id,),
        ).fetchall()
        for raw in rows:
            row = dict(raw)
            keys = {
                self._world_event_actor_key(row),
                *self._world_event_target_keys(row),
            }
            if actor_key not in keys:
                continue
            conn.execute(
                "UPDATE world_events SET status = 'ended', ended_at = ? "
                "WHERE id = ? AND status = 'active'",
                (int(now_ms), str(row["id"])),
            )

    def _observable_events_tx(
        self,
        conn: Any,
        row: Mapping[str, Any],
        projection: Mapping[str, Any],
        place: Mapping[str, Any] | None,
        now_ms: int,
    ) -> list[dict[str, Any]]:
        if place is None:
            return []
        if str(place.get("visibility") or "open") != "open":
            return []
        if str(place.get("scope") or "local") != "local":
            return []
        if str(row.get("movement_state") or "present").lower() != "present":
            return []
        try:
            arrived_at = int(row.get("place_arrived_at") or 0)
        except (TypeError, ValueError):
            arrived_at = 0
        rows = conn.execute(
            "SELECT * FROM world_events WHERE place_id = ? "
            "AND status = 'active' AND expires_at > ? "
            "ORDER BY occurred_at DESC, created_at DESC, id DESC",
            (str(place["id"]), int(now_ms)),
        ).fetchall()
        visible: list[dict[str, Any]] = []
        for raw in rows:
            event = dict(raw)
            kind = str(event.get("kind") or "ongoing").lower()
            try:
                occurred_at = int(event.get("occurred_at") or 0)
            except (TypeError, ValueError):
                occurred_at = 0
            if kind == "instant" and arrived_at > occurred_at:
                continue
            visible.append(self._world_event_view(conn, event))
        return visible

    def _append_world_event_events_tx(
        self,
        conn: Any,
        place_id: str,
        now_ms: int,
        events: list[dict[str, Any]],
        *,
        actor_type: str,
        actor_id: str,
        caller_bot_id: str,
        event_id: str,
        description: str,
        kind: str,
        reason: str = "world_event",
        extra_user_ids: list[str] | None = None,
        tz_name: str | None = None,
        tz_map: Mapping[Any, Any] | None = None,
    ) -> None:
        present = self._actors_at_place_tx(
            conn, place_id, now_ms, tz_map
        )
        bot_ids = [
            str(item["actorId"])
            for item in present
            if item["actorType"] == "bot"
            and str(item["actorId"]) != str(caller_bot_id or "")
        ]
        online_ids = self._online_bot_ids_for_world()
        recipients = [
            bot_id
            for bot_id in bot_ids
            if online_ids is None or bot_id in online_ids
        ]
        if recipients:
            events.append(
                self._make_event(
                    "world.scene.updated",
                    recipients,
                    reason=reason,
                    eventId=event_id,
                    placeId=place_id,
                    actorType=actor_type,
                    actorId=actor_id,
                    actorName=self._display_name(
                        conn, actor_type, actor_id
                    ),
                    description=description,
                    kind=kind,
                    message=f"[现场动态] {description}",
                )
            )
        self._emit_place_user_view_events_tx(
            conn,
            place_id,
            now_ms,
            events,
            extra_user_ids=extra_user_ids,
            tz_name=tz_name,
            tz_map=tz_map,
        )

    def _is_stale_world_event_tx(
        self,
        conn: Any,
        place_id: str,
        participant_keys: set[str],
        occurred_at: int,
    ) -> bool:
        ended_rows = conn.execute(
            "SELECT actor_type, actor_id, target_keys_json, ended_at, expires_at "
            "FROM world_events WHERE place_id = ? AND status = 'ended' "
            "AND ended_at IS NOT NULL AND ended_at > ? "
            "AND ended_at < expires_at",
            (place_id, int(occurred_at)),
        ).fetchall()
        for raw in ended_rows:
            row = dict(raw)
            keys = {
                self._world_event_actor_key(row),
                *self._world_event_target_keys(row),
            }
            if keys & participant_keys:
                return True
        for key in participant_keys:
            actor_type, actor_id = self._parse_actor_key(key)
            if not actor_type or not actor_id:
                continue
            rows = conn.execute(
                "SELECT ts, event_kind, detail_json FROM world_transitions "
                "WHERE actor_type = ? AND actor_id = ? AND ts > ? "
                "ORDER BY ts ASC, id ASC",
                (actor_type, actor_id, int(occurred_at)),
            ).fetchall()
            for raw in rows:
                row = dict(raw)
                if str(row.get("event_kind") or "") != "place_leave":
                    continue
                detail = _parse_json_obj(row.get("detail_json"))
                detail_place = str(
                    detail.get("placeId")
                    or detail.get("place_id")
                    or detail.get("oldPlaceId")
                    or ""
                )
                if detail_place == str(place_id):
                    return True
        return False

    def _eta_seconds_value(self, eta_seconds: Any = None) -> int:
        if eta_seconds is None:
            raw = getattr(
                self.config, "world_en_route_default_seconds", 25
            )
        else:
            raw = eta_seconds
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = int(
                getattr(
                    self.config, "world_en_route_default_seconds", 25
                )
            )
        return max(5, min(300, value))

    def _active_world_conversation_id_tx(
        self, conn: Any, place_id: str | None
    ) -> str | None:
        if not place_id:
            return None
        chat = self.world_chats.get_active_world_chat_tx(
            conn, str(place_id)
        )
        if chat is None:
            return None
        return str(chat.get("id") or "") or None

    def _append_arrival_synced_event_tx(
        self,
        conn: Any,
        actor_id: str,
        place_id: str,
        now_ms: int,
        events: list[dict[str, Any]],
        *,
        reason: str,
        tz_map: Mapping[Any, Any] | None = None,
        view: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        place = self._place_row_by_id(conn, place_id)
        if place is None:
            return None
        view_data = (
            dict(view)
            if isinstance(view, Mapping)
            else self._build_view_tx(
                conn, "bot", actor_id, now_ms, None, tz_map
            )
        )
        summary = format_onsite_summary(view_data)
        conversation_id = self._active_world_conversation_id_tx(
            conn, place_id
        )
        co_located_user_ids: list[str] = []
        try:
            for item in self._actors_at_place_tx(
                conn,
                str(place_id),
                now_ms,
                tz_map,
                exclude=("bot", str(actor_id)),
            ):
                if item.get("actorType") == "user":
                    uid = str(item.get("actorId") or "").strip()
                    if uid and uid not in co_located_user_ids:
                        co_located_user_ids.append(uid)
        except Exception:  # noqa: BLE001
            co_located_user_ids = []
        event = self._make_event(
            "world.arrival.synced",
            [str(actor_id)],
            reason=str(reason),
            view=view_data,
            onsiteSummary=summary,
            worldConversationId=conversation_id,
            placeId=str(place_id),
            placeName=str(
                place.get("display_name")
                or place.get("normalized_name")
                or ""
            ),
            coLocatedUserIds=co_located_user_ids,
            userId=(
                co_located_user_ids[0]
                if co_located_user_ids
                else None
            ),
        )
        events.append(event)
        return event

    def _notify_place_transition_tx(
        self,
        conn: Any,
        actor_type: str,
        actor_id: str,
        old_place_id: str | None,
        old_movement: str,
        new_place_id: str | None,
        new_movement: str,
        now_ms: int,
        events: list[dict[str, Any]],
        *,
        explicit: bool = True,
        tz_name: str | None = None,
        tz_map: Mapping[Any, Any] | None = None,
        arrival_reason: str | None = None,
    ) -> None:
        if not explicit:
            return
        actor_key = self._actor_key(actor_type, actor_id)
        actor_name = self._display_name(conn, actor_type, actor_id)
        self._sync_place_arrived_at_tx(
            conn,
            actor_type,
            actor_id,
            old_place_id,
            old_movement,
            new_place_id,
            new_movement,
            now_ms,
        )
        old_present = (
            bool(old_place_id) and old_movement == "present"
        )
        new_present = (
            bool(new_place_id) and new_movement == "present"
        )
        old_place = (
            self._place_row_by_id(conn, old_place_id)
            if old_present
            else None
        )
        new_place = (
            self._place_row_by_id(conn, new_place_id)
            if new_present
            else None
        )
        old_open = bool(
            old_place
            and str(old_place.get("visibility") or "open") == "open"
            and str(old_place.get("scope") or "local") == "local"
        )
        new_open = bool(
            new_place
            and str(new_place.get("visibility") or "open") == "open"
            and str(new_place.get("scope") or "local") == "local"
        )
        place_changed = (
            str(old_place_id or "") != str(new_place_id or "")
            or old_movement != new_movement
        )
        departed = bool(
            old_present
            and old_open
            and (
                not new_present
                or str(new_place_id or "") != str(old_place_id or "")
            )
        )
        arrived = bool(
            new_present
            and new_open
            and (
                not old_present
                or str(old_place_id or "") != str(new_place_id or "")
            )
        )
        affected_users: list[str] = []
        if actor_type == "user":
            affected_users.append(actor_id)
        if departed and old_place is not None:
            self._end_world_events_for_departure_tx(
                conn, actor_key, str(old_place["id"]), now_ms
            )
            self._record_place_leave_tx(
                conn,
                actor_type,
                actor_id,
                actor_name,
                str(old_place["id"]),
                str(old_place.get("display_name") or ""),
                new_place_id,
                new_movement,
                now_ms,
            )
            old_actors = self._actors_at_place_tx(
                conn,
                str(old_place["id"]),
                now_ms,
                tz_map,
                exclude=(actor_type, actor_id),
            )
            old_bots = [
                str(item["actorId"])
                for item in old_actors
                if item["actorType"] == "bot"
                and not (
                    (item.get("projection") or {}).get("virtual_scene")
                    is not None
                    and (item.get("projection") or {}).get("physical_scene")
                    is None
                )
            ]
            online_ids = self._online_bot_ids_for_world()
            recipients = [
                bot_id
                for bot_id in old_bots
                if online_ids is None or bot_id in online_ids
            ]
            if recipients:
                events.append(
                    self._make_event(
                        "world.scene.updated",
                        recipients,
                        reason="place_leave",
                        placeId=str(old_place["id"]),
                        location=str(
                            old_place.get("display_name") or ""
                        ),
                        placeName=str(
                            old_place.get("display_name") or ""
                        ),
                        actorId=actor_id,
                        actorName=actor_name,
                        actorType=actor_type,
                        mode="physical",
                        message=(
                            f"{actor_name} 离开了"
                            f"{old_place.get('display_name') or ''}"
                        ),
                    )
                )
            for item in old_actors:
                if item["actorType"] == "user":
                    uid = str(item["actorId"])
                    if uid not in affected_users:
                        affected_users.append(uid)
        if arrived and new_place is not None:
            new_actors = self._actors_at_place_tx(
                conn,
                str(new_place["id"]),
                now_ms,
                tz_map,
                exclude=(actor_type, actor_id),
            )
            new_bots = [
                str(item["actorId"])
                for item in new_actors
                if item["actorType"] == "bot"
                and not (
                    (item.get("projection") or {}).get("virtual_scene")
                    is not None
                    and (item.get("projection") or {}).get("physical_scene")
                    is None
                )
            ]
            online_ids = self._online_bot_ids_for_world()
            recipients = [
                bot_id
                for bot_id in new_bots
                if online_ids is None or bot_id in online_ids
            ]
            if recipients:
                events.append(
                    self._make_event(
                        "world.scene.updated",
                        recipients,
                        reason="place_arrival",
                        placeId=str(new_place["id"]),
                        location=str(
                            new_place.get("display_name") or ""
                        ),
                        placeName=str(
                            new_place.get("display_name") or ""
                        ),
                        actorId=actor_id,
                        actorName=actor_name,
                        actorType=actor_type,
                        mode="physical",
                        message=(
                            f"{actor_name} 来到了"
                            f"{new_place.get('display_name') or ''}"
                        ),
                    )
                )
            for item in new_actors:
                if item["actorType"] == "user":
                    uid = str(item["actorId"])
                    if uid not in affected_users:
                        affected_users.append(uid)
            self.world_chats.reconcile_world_chats_tx(
                conn, now_ms, events
            )
            if not (
                actor_type == "bot"
                and arrival_reason == "en_route_arrived"
            ):
                self._maybe_greet_candidate_tx(
                    conn,
                    actor_type,
                    actor_id,
                    actor_name,
                    new_place,
                    now_ms,
                    events,
                    tz_map,
                )
        if actor_type == "user" and (actor_id not in affected_users):
            affected_users.append(actor_id)
        for uid in affected_users:
            self._append_user_view_event_tx(
                conn, uid, now_ms, events, tz_name, tz_map
            )
        self.world_chats.reconcile_world_chats_tx(
            conn, now_ms, events
        )
        if (
            actor_type == "bot"
            and arrived
            and new_place is not None
            and new_open
        ):
            try:
                arrival_view = self._build_view_tx(
                    conn, "bot", actor_id, now_ms, tz_name, tz_map
                )
                observable = arrival_view.get("observableEvents") or []
                others = self._actors_at_place_tx(
                    conn,
                    str(new_place["id"]),
                    now_ms,
                    tz_map,
                    exclude=("bot", actor_id),
                )
                if observable or others:
                    self._append_arrival_synced_event_tx(
                        conn,
                        actor_id,
                        str(new_place["id"]),
                        now_ms,
                        events,
                        reason=arrival_reason or "arrived",
                        tz_map=tz_map,
                        view=arrival_view,
                    )
            except Exception:  # noqa: BLE001, S110 - arrival sync best effort
                pass
        _ = (actor_key, place_changed)

    def _emit_place_user_view_events_tx(
        self,
        conn: Any,
        place_id: str | None,
        now_ms: int,
        events: list[dict[str, Any]],
        *,
        extra_user_ids: list[str] | None = None,
        tz_name: str | None = None,
        tz_map: Mapping[Any, Any] | None = None,
    ) -> None:
        user_ids: list[str] = []
        if place_id:
            place = self._place_row_by_id(conn, place_id)
            if place is not None and str(
                place.get("visibility") or "open"
            ) == "open":
                for item in self._actors_at_place_tx(
                    conn, place_id, now_ms, tz_map
                ):
                    if item["actorType"] == "user":
                        uid = str(item["actorId"])
                        if uid not in user_ids:
                            user_ids.append(uid)
        for uid in extra_user_ids or []:
            uid_text = str(uid or "").strip()
            if uid_text and uid_text not in user_ids:
                user_ids.append(uid_text)
        for uid in user_ids:
            self._append_user_view_event_tx(
                conn, uid, now_ms, events, tz_name, tz_map
            )

    def _end_physical_scene_activity_tx(
        self,
        conn: Any,
        actor_row: Mapping[str, Any],
        now_ms: int,
        tz_map: Mapping[Any, Any] | None,
        events: list[dict[str, Any]],
    ) -> str | None:
        actor_type = str(actor_row["actor_type"])
        actor_id = str(actor_row["actor_id"])
        scene = self._actor_mode_scene(conn, actor_row, "physical")
        if scene is None:
            return None
        scene_id = str(scene["id"])
        mode = "physical"
        place = self._scene_place_tx(conn, scene, now_ms)
        place_id = (
            str(place["id"]) if place is not None else scene.get("place_id")
        )
        members = self._scene_member_rows(conn, scene_id, mode)
        bot_members: list[str] = []
        for member in members:
            m_type = str(member["actor_type"])
            m_id = str(member["actor_id"])
            if m_type == "bot":
                bot_members.append(m_id)
            conn.execute(
                "UPDATE world_actors SET physical_scene_id = NULL, "
                "scene_id = virtual_scene_id, place_id = ?, "
                "movement_state = 'present', updated_at = ? "
                "WHERE actor_type = ? AND actor_id = ?",
                (place_id, now_ms, m_type, m_id),
            )
            self._insert_transition(
                conn,
                now_ms,
                m_type,
                m_id,
                "scene_end_activity",
                scene_id=scene_id,
                summary=(
                    f"共享活动「{scene.get('activity')}」集体散场，"
                    "留在原地"
                ),
                detail={
                    "mode": mode,
                    "location": scene.get("location"),
                    "placeId": place_id,
                },
            )
        conn.execute(
            "UPDATE world_scenes SET status = 'ended', "
            "version = version + 1, updated_at = ? WHERE id = ?",
            (now_ms, scene_id),
        )
        online_ids = self._online_bot_ids_for_world()
        recipients = [
            bot_id
            for bot_id in bot_members
            if online_ids is None or bot_id in online_ids
        ]
        if recipients:
            events.append(
                self._make_event(
                    "world.scene.updated",
                    recipients,
                    sceneId=scene_id,
                    conversationId=str(
                        scene.get("conversation_id") or ""
                    ),
                    mode=mode,
                    location=str(scene.get("location") or ""),
                    activity=str(scene.get("activity") or ""),
                    tier=str(scene.get("tier") or "activity"),
                    status="ended",
                    reason="end_activity",
                    actorId=actor_id,
                    actorName=self._display_name(
                        conn, actor_type, actor_id
                    ),
                    message=(
                        f"[场景变化] 共享活动「{scene.get('activity')}」"
                        "已散场，大家仍留在原地"
                    ),
                )
            )
        self._insert_transition(
            conn,
            now_ms,
            actor_type,
            actor_id,
            "scene_end_activity",
            scene_id=scene_id,
            summary=f"结束共享活动「{scene.get('activity')}」",
            detail={
                "location": scene.get("location"),
                "placeId": place_id,
                "remainingPlace": True,
            },
        )
        if place_id:
            self.world_chats.suppress_place_after_end_tx(
                conn, str(place_id), now_ms, events
            )
        self._emit_place_user_view_events_tx(
            conn,
            str(place_id) if place_id else None,
            now_ms,
            events,
            extra_user_ids=[actor_id] if actor_type == "user" else None,
            tz_map=tz_map,
        )
        return scene_id

    def _restore_actor_baseline_place_tx(
        self,
        conn: Any,
        actor_type: str,
        actor_id: str,
        now_ms: int,
        tz_map: Mapping[Any, Any] | None = None,
        tz_name: str | None = None,
    ) -> tuple[str | None, str]:
        conn.execute(
            "UPDATE world_actors SET place_id = NULL, "
            "place_arrived_at = NULL, en_route_arrive_at = NULL "
            "WHERE actor_type = ? AND actor_id = ?",
            (actor_type, actor_id),
        )
        row = self._fetch_actor(conn, actor_type, actor_id)
        if row is None:
            return None, "unknown"
        actor_key = self._actor_key(actor_type, actor_id)
        proj = self._resolve_actor_projection(
            conn, row, now_ms, tz_map, explicit_tz=tz_name
        )
        if proj.get("transient_active"):
            location = str(proj.get("personal_location") or "").strip()
        else:
            location = str(proj.get("location") or "").strip()
        if not location or location.lower() == "unknown":
            conn.execute(
                "UPDATE world_actors SET place_id = NULL, "
                "movement_state = 'unknown', updated_at = ? "
                "WHERE actor_type = ? AND actor_id = ?",
                (now_ms, actor_type, actor_id),
            )
            return None, "unknown"
        place = self.resolve_or_create_place_tx(
            conn, actor_key, location, now_ms
        )
        place_id = str(place["id"]) if place is not None else None
        conn.execute(
            "UPDATE world_actors SET place_id = ?, "
            "movement_state = 'present', destination_place_id = NULL, "
            "destination_location = NULL, updated_at = ?, "
            "place_arrived_at = ? "
            "WHERE actor_type = ? AND actor_id = ?",
            (
                place_id,
                now_ms,
                now_ms if place_id else None,
                actor_type,
                actor_id,
            ),
        )
        return place_id, "present"

    def _personal_layer_state(
        self,
        actor: Mapping[str, Any],
        now_ms: int,
        tz_map: Mapping[Any, Any] | None = None,
        explicit_tz: str | None = None,
    ) -> tuple[str, str, str, str]:
        if str(actor.get("movement_state") or "").strip().lower() == "unknown":
            return "unknown", "unknown", "unknown", "unknown"
        baseline = self._baseline_for_row(
            actor, now_ms, tz_map, explicit_tz=explicit_tz
        )
        tier = str(actor.get("tier") or "unknown")
        confidence = str(actor.get("confidence") or "unknown")
        personal_loc = str(
            actor.get("personal_location") or "unknown"
        ).strip() or "unknown"
        personal_act = str(
            actor.get("personal_activity") or "unknown"
        ).strip() or "unknown"
        expires_at = actor.get("expires_at")
        try:
            lease_valid = expires_at is None or int(expires_at) > now_ms
        except (TypeError, ValueError):
            lease_valid = True
        if (
            tier in {"transient", "activity", "stable"}
            and confidence in {"authoritative", "inferred"}
            and personal_loc != "unknown"
            and lease_valid
        ):
            return personal_loc, personal_act, tier, confidence
        if baseline[0] != "unknown":
            return baseline[0], baseline[1], "stable", baseline[2]
        return "unknown", "unknown", "unknown", "unknown"

    def _resolve_actor_projection(
        self,
        conn: Any,
        actor: Mapping[str, Any],
        now_ms: int,
        tz_map: Mapping[Any, Any] | None = None,
        explicit_tz: str | None = None,
    ) -> dict[str, Any]:
        physical_scene = self._actor_mode_scene(
            conn, actor, "physical"
        )
        virtual_scene = self._actor_mode_scene(
            conn, actor, "virtual"
        )
        personal_location, personal_activity, personal_tier, personal_confidence = (
            self._personal_layer_state(
                actor, now_ms, tz_map, explicit_tz=explicit_tz
            )
        )
        transient_active = False
        transient_location = str(
            actor.get("transient_location") or ""
        ).strip()
        transient_activity = str(
            actor.get("transient_activity") or ""
        ).strip()
        try:
            transient_expires_at = actor.get("transient_expires_at")
            if (
                transient_location
                and transient_activity
                and transient_expires_at is not None
                and int(transient_expires_at) > now_ms
            ):
                transient_active = True
        except (TypeError, ValueError):
            transient_active = False
        primary_scene = physical_scene or virtual_scene
        if transient_active:
            location = transient_location
            activity = transient_activity
            tier = "transient"
            confidence = (
                "inferred"
                if personal_confidence == "inferred"
                else "authoritative"
            )
        elif physical_scene is not None:
            location = str(physical_scene.get("location") or "unknown")
            activity = str(physical_scene.get("activity") or "unknown")
            tier = str(physical_scene.get("tier") or "activity")
            confidence = "authoritative"
        elif virtual_scene is not None:
            location = personal_location
            activity = str(virtual_scene.get("activity") or "unknown")
            tier = str(virtual_scene.get("tier") or "activity")
            confidence = "authoritative"
        else:
            location = personal_location
            activity = personal_activity
            tier = personal_tier
            confidence = personal_confidence
            if (
                location == "unknown"
                and str(actor.get("movement_state") or "present") == "present"
                and actor.get("place_id")
            ):
                place_row = conn.execute(
                    "SELECT display_name FROM world_places WHERE id = ?",
                    (actor.get("place_id"),),
                ).fetchone()
                if place_row is not None and str(
                    place_row["display_name"] or ""
                ).strip():
                    location = str(place_row["display_name"]).strip()
                    if activity == "unknown":
                        activity = "在场"
        if transient_active:
            expires_at = actor.get("transient_expires_at")
        elif physical_scene is not None:
            expires_at = physical_scene.get("expires_at")
        elif virtual_scene is not None:
            expires_at = virtual_scene.get("expires_at")
        else:
            expires_at = actor.get("expires_at")
        return {
            "physical_scene": physical_scene,
            "virtual_scene": virtual_scene,
            "primary_scene": primary_scene,
            "personal_location": personal_location,
            "personal_activity": personal_activity,
            "personal_tier": personal_tier,
            "personal_confidence": personal_confidence,
            "transient_active": transient_active,
            "transient_location": transient_location,
            "transient_activity": transient_activity,
            "transient_expires_at": actor.get("transient_expires_at"),
            "location": location,
            "activity": activity,
            "tier": tier,
            "confidence": confidence,
            "expires_at": expires_at,
        }

    def _actor_effective_state(
        self,
        conn: Any,
        actor: Mapping[str, Any],
        now_ms: int,
        tz_map: Mapping[Any, Any] | None = None,
        explicit_tz: str | None = None,
    ) -> tuple[str, str, str, str, dict[str, Any] | None]:
        projection = self._resolve_actor_projection(
            conn, actor, now_ms, tz_map, explicit_tz=explicit_tz
        )
        return (
            str(projection["location"]),
            str(projection["activity"]),
            str(projection["tier"]),
            str(projection["confidence"]),
            projection["primary_scene"],
        )

    # ------------------------------------------------------------------
    # Lazy clock materialization
    # ------------------------------------------------------------------
    def notify_world_message_deleted(
        self,
        message_id: str,
        *,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        target_message_id = str(message_id or "").strip()
        if not target_message_id:
            return {"ok": True, "placeIds": [], "events": []}
        now = self._now(now_ms)
        events: list[dict[str, Any]] = []
        place_ids: list[str] = []
        with self.db._db_lock, self.db.conn:
            conn = self.db.conn
            rows = conn.execute(
                "SELECT place_id FROM world_events "
                "WHERE source_message_id = ? ORDER BY created_at ASC, id ASC",
                (target_message_id,),
            ).fetchall()
            for raw in rows:
                place_id = str(raw["place_id"] or "").strip()
                if place_id and place_id not in place_ids:
                    place_ids.append(place_id)
            for place_id in place_ids:
                self._emit_place_user_view_events_tx(
                    conn,
                    place_id,
                    now,
                    events,
                    tz_map=None,
                )
        return {"ok": True, "placeIds": place_ids, "events": events}

    def _normalize_world_event_targets_tx(
        self,
        conn: Any,
        raw_targets: Any,
        conversation_id: str,
        caller_key: str,
    ) -> list[str]:
        if raw_targets is None:
            items: list[Any] = []
        elif isinstance(raw_targets, str):
            items = [raw_targets]
        elif isinstance(raw_targets, (list, tuple, set)):
            items = list(raw_targets)
        else:
            items = [raw_targets]
        result: list[str] = []
        for item in items:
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
            else:
                text = str(item or "").strip()
                if ":" in text:
                    actor_type, actor_id = text.split(":", 1)
                    actor_type = actor_type.strip().lower()
                    actor_id = actor_id.strip()
                else:
                    actor_type, actor_id = "bot", text
            if not actor_id:
                continue
            if actor_type == "bot":
                row = conn.execute(
                    "SELECT id FROM bots WHERE id = ? OR account_id = ? LIMIT 1",
                    (actor_id, actor_id),
                ).fetchone()
                if row is None:
                    raise validation_error("目标 Bot 不存在")
                key = self._actor_key("bot", str(row["id"]))
            elif actor_type == "user":
                row = conn.execute(
                    "SELECT id FROM users WHERE id = ? OR username = ? LIMIT 1",
                    (actor_id, actor_id),
                ).fetchone()
                if row is None:
                    if (
                        actor_id.lower()
                        in {"", "current", "user", "me", "self", "我"}
                        and conversation_id
                    ):
                        user = self._resolve_user_actor(
                            conn, actor_id, conversation_id
                        )
                        key = self._actor_key("user", str(user["id"]))
                    else:
                        raise validation_error("目标用户不存在")
                else:
                    key = self._actor_key("user", str(row["id"]))
            else:
                raise validation_error(
                    "targetIds 必须为 actorType:actorId 形式"
                )
            if key == caller_key or key in result:
                continue
            result.append(key)
        return result

    @staticmethod
    def _rewrite_world_event_pronouns(
        description: str,
        *,
        single_target_name: str = "",
        second_person_name: str = "",
        plural_target_names: list[str] | None = None,
    ) -> str:
        text = " ".join(
            str(description or "")
            .replace("\r", " ")
            .replace("\n", " ")
            .split()
        ).strip()
        if not text:
            return ""
        # Strip leading or clause-initial standalone first-person "我"
        # (never touching 我们 / 自我 / 忘我).
        text = re.sub(r"^我(?![们自])", "", text).strip()
        text = re.sub(r"([，,；;。、])我(?![们自])", r"\1", text)

        plural = [
            str(name).strip()
            for name in (plural_target_names or [])
            if str(name or "").strip()
        ]
        if len(plural) >= 2:
            plural_joined = "、".join(plural[:4])
            text = re.sub(r"(?:他们|她们|你们)", plural_joined, text)

        target_name = str(single_target_name or "").strip()
        if target_name:
            text = text.replace("对方", target_name)
            text = re.sub(
                r"(?<![其吉维利排自])([他她])(?![们人命])",
                target_name,
                text,
            )

        second_name = str(second_person_name or target_name or "").strip()
        if second_name:
            text = re.sub(
                r"(?<![迷])([你您])(?![们])",
                second_name,
                text,
            )

        text = " ".join(text.split()).strip()
        return text[:WORLD_EVENT_DESCRIPTION_MAX_LENGTH]

    def _normalize_world_event_description_tx(
        self,
        conn: Any,
        description: str,
        *,
        place_id: str,
        caller_id: str,
        target_keys: list[str],
        conv_id: str | None,
        source_msg_id: str | None,
        now_ms: int,
        tz_map: Mapping[Any, Any] | None = None,
    ) -> str:
        target_names: list[str] = []
        for key in target_keys:
            a_type, a_id = self._parse_actor_key(key)
            if not a_type or not a_id:
                continue
            name = self._display_name(conn, a_type, a_id)
            if name and name not in target_names:
                target_names.append(name)

        other_actors = self._actors_at_place_tx(
            conn,
            place_id,
            now_ms,
            tz_map,
            exclude=("bot", caller_id),
        )
        other_keys = {
            self._actor_key(
                str(item.get("actorType") or ""),
                str(item.get("actorId") or ""),
            )
            for item in other_actors
        }
        other_names: list[str] = []
        for item in other_actors:
            name = str(item.get("displayName") or "").strip()
            if name and name not in other_names:
                other_names.append(name)

        partner_name = ""
        if source_msg_id:
            src_row = conn.execute(
                "SELECT conversation_id, reply_to_id, created_at "
                "FROM messages WHERE id = ?",
                (source_msg_id,),
            ).fetchone()
            if src_row is not None:
                reply_to = str(src_row["reply_to_id"] or "").strip()
                if reply_to:
                    replied = conn.execute(
                        "SELECT sender_type, sender_id FROM messages WHERE id = ?",
                        (reply_to,),
                    ).fetchone()
                    if replied is not None:
                        r_key = self._actor_key(
                            str(replied["sender_type"] or ""),
                            str(replied["sender_id"] or ""),
                        )
                        if r_key != self._actor_key("bot", caller_id) and (
                            not other_keys or r_key in other_keys
                        ):
                            partner_name = self._display_name(
                                conn,
                                str(replied["sender_type"] or ""),
                                str(replied["sender_id"] or ""),
                            )
                if not partner_name:
                    eff_conv = conv_id or str(
                        src_row["conversation_id"] or ""
                    )
                    if eff_conv:
                        prev_row = conn.execute(
                            "SELECT sender_type, sender_id FROM messages "
                            "WHERE conversation_id = ? AND deleted_at IS NULL "
                            "AND NOT (sender_type = 'bot' AND sender_id = ?) "
                            "AND id != ? "
                            "ORDER BY created_at DESC, id DESC LIMIT 1",
                            (eff_conv, caller_id, source_msg_id),
                        ).fetchone()
                        if prev_row is not None:
                            p_key = self._actor_key(
                                str(prev_row["sender_type"] or ""),
                                str(prev_row["sender_id"] or ""),
                            )
                            if not other_keys or p_key in other_keys:
                                partner_name = self._display_name(
                                    conn,
                                    str(prev_row["sender_type"] or ""),
                                    str(prev_row["sender_id"] or ""),
                                )
        if not partner_name and conv_id:
            prev_row = conn.execute(
                "SELECT sender_type, sender_id FROM messages "
                "WHERE conversation_id = ? AND deleted_at IS NULL "
                "AND NOT (sender_type = 'bot' AND sender_id = ?) "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                (conv_id, caller_id),
            ).fetchone()
            if prev_row is not None:
                p_key = self._actor_key(
                    str(prev_row["sender_type"] or ""),
                    str(prev_row["sender_id"] or ""),
                )
                if not other_keys or p_key in other_keys:
                    partner_name = self._display_name(
                        conn,
                        str(prev_row["sender_type"] or ""),
                        str(prev_row["sender_id"] or ""),
                    )

        single_target_name = ""
        if len(target_names) == 1:
            single_target_name = target_names[0]
        elif len(target_names) == 0:
            if len(other_names) == 1:
                single_target_name = other_names[0]
            elif partner_name:
                single_target_name = partner_name

        second_person_name = single_target_name or partner_name
        plural_names = (
            target_names
            if len(target_names) >= 2
            else (other_names if 2 <= len(other_names) <= 4 else [])
        )
        rewritten = self._rewrite_world_event_pronouns(
            description,
            single_target_name=single_target_name,
            second_person_name=second_person_name,
            plural_target_names=plural_names,
        )
        return rewritten or description

    def report_world_event(
        self,
        caller_bot_id: str,
        *,
        conversation_id: str | None = None,
        place_id: str | None = None,
        source_message_id: str | None = None,
        occurred_at: int | None = None,
        description: str = "",
        target_ids: Any = None,
        kind: str = "ongoing",
        duration_seconds: int | None = None,
        end_event_ids: Any = None,
        source: str = "tool",
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        now = self._now(now_ms)
        caller_id = str(caller_bot_id or "").strip()
        if not caller_id:
            raise validation_error("缺少调用 Bot 身份")
        kind_value = str(kind or "ongoing").strip().lower()
        if kind_value not in {"instant", "ongoing"}:
            raise validation_error("kind 必须是 instant 或 ongoing")
        clean_desc = " ".join(
            str(description or "")
            .replace("\r", " ")
            .replace("\n", " ")
            .split()
        )[:WORLD_EVENT_DESCRIPTION_MAX_LENGTH]
        if not clean_desc:
            raise validation_error("description 不能为空")
        source_msg = (
            str(source_message_id).strip()
            if source_message_id is not None
            and str(source_message_id).strip()
            else None
        )
        conv_id = (
            str(conversation_id).strip()
            if conversation_id is not None
            and str(conversation_id).strip()
            else None
        )
        tz_map = None
        try:
            occurred_value = (
                int(occurred_at) if occurred_at is not None else int(now)
            )
        except (TypeError, ValueError) as exc:
            raise validation_error("occurredAt 必须是毫秒时间戳") from exc
        with self.db._db_lock, self.db.conn:
            conn = self.db.conn
            # Ordinary group chats are not physical scenes. Reject both a
            # direct conversation id and a source message from such a group;
            # the server is the final authority even if an older runtime or a
            # custom caller still sends a scene report.
            if conv_id:
                conv_row = conn.execute(
                    "SELECT type, kind FROM conversations WHERE id = ?",
                    (conv_id,),
                ).fetchone()
                if conv_row is not None:
                    conversation = dict(conv_row)
                    if (
                        str(conversation.get("type") or "") == "group"
                        and str(conversation.get("kind") or "normal")
                        != "world"
                    ):
                        raise ApiError(
                            "SCENE_ACTION_DISABLED",
                            "普通群聊不支持物理现场场景动作；位置和活动"
                            "请使用 update_my_presence 更新。",
                            400,
                        )
            if source_msg:
                source_row = conn.execute(
                    "SELECT c.type AS type, c.kind AS kind "
                    "FROM messages m JOIN conversations c "
                    "ON c.id = m.conversation_id WHERE m.id = ?",
                    (source_msg,),
                ).fetchone()
                if source_row is not None:
                    source_conv = dict(source_row)
                    if (
                        str(source_conv.get("type") or "") == "group"
                        and str(source_conv.get("kind") or "normal")
                        != "world"
                    ):
                        raise ApiError(
                            "SCENE_ACTION_DISABLED",
                            "普通群聊中的消息不能作为物理现场事件来源；"
                            "位置和活动请使用 update_my_presence 更新。",
                            400,
                        )
            materialized = self._materialize_tx(conn, now, tz_map)
            caller_row = self._fetch_actor(conn, "bot", caller_id)
            if (
                caller_row is None
                or str(caller_row.get("movement_state") or "")
                .strip()
                .lower()
                != "present"
            ):
                raise ApiError(
                    "NOT_IN_LOCAL_PLACE",
                    "你当前不在开放现场地点，无法记录现场事件",
                    400,
                )
            caller_place, _projection = self._actor_effective_place_tx(
                conn, caller_row, now, tz_map
            )
            requested_place_id = str(
                place_id or ""
            ).strip()
            if requested_place_id:
                place_row = self._place_row_by_id(
                    conn, requested_place_id
                )
                if place_row is None:
                    raise ApiError(
                        "NOT_IN_LOCAL_PLACE",
                        "你当前不在开放现场地点，无法记录现场事件",
                        400,
                    )
                current_place_id = (
                    str(caller_place["id"])
                    if caller_place is not None
                    else ""
                )
                if current_place_id != str(place_row["id"]):
                    raise ApiError(
                        "NOT_IN_LOCAL_PLACE",
                        "你当前不在开放现场地点，无法记录现场事件",
                        400,
                    )
            elif caller_place is not None:
                place_row = caller_place
            else:
                place_row = None
            if (
                place_row is None
                or str(place_row.get("visibility") or "open") != "open"
                or str(place_row.get("scope") or "local") != "local"
            ):
                raise ApiError(
                    "NOT_IN_LOCAL_PLACE",
                    "你当前不在开放现场地点，无法记录现场事件",
                    400,
                )
            place_id_value = str(place_row["id"])
            caller_key = self._actor_key("bot", caller_id)
            target_keys = self._normalize_world_event_targets_tx(
                conn, target_ids, conv_id or "", caller_key
            )
            clean_desc = self._normalize_world_event_description_tx(
                conn,
                clean_desc,
                place_id=place_id_value,
                caller_id=caller_id,
                target_keys=target_keys,
                conv_id=conv_id,
                source_msg_id=source_msg,
                now_ms=now,
                tz_map=tz_map,
            )
            if source_msg:
                existing = conn.execute(
                    "SELECT * FROM world_events WHERE source_message_id = ? "
                    "ORDER BY created_at ASC, id ASC LIMIT 1",
                    (source_msg,),
                ).fetchone()
                if existing is not None:
                    return {
                        "ok": True,
                        "ignored": False,
                        "deduplicated": True,
                        "event": self._world_event_view(
                            conn, dict(existing)
                        ),
                        "events": materialized,
                    }
            config_ttl = int(
                getattr(
                    self.config,
                    "world_event_ongoing_ttl_seconds",
                    150,
                )
            )
            if kind_value == "instant":
                duration_value = WORLD_EVENT_INSTANT_TTL_SECONDS
            else:
                if duration_seconds is None:
                    duration_value = config_ttl
                else:
                    try:
                        duration_value = int(duration_seconds)
                    except (TypeError, ValueError):
                        duration_value = config_ttl
                duration_value = max(
                    WORLD_EVENT_ONGOING_MIN_SECONDS,
                    min(
                        WORLD_EVENT_ONGOING_MAX_SECONDS,
                        duration_value,
                    ),
                )
            expires_at = occurred_value + duration_value * 1000
            if expires_at <= now:
                return {
                    "ok": True,
                    "ignored": True,
                    "reason": "stale_event_ignored",
                    "events": materialized,
                }
            participant_keys = {caller_key, *target_keys}
            if self._is_stale_world_event_tx(
                conn,
                place_id_value,
                participant_keys,
                occurred_value,
            ):
                return {
                    "ok": True,
                    "ignored": True,
                    "reason": "stale_event_ignored",
                    "events": materialized,
                }
            end_ids_raw: list[Any]
            if end_event_ids is None:
                end_ids_raw = []
            elif isinstance(end_event_ids, str):
                end_ids_raw = [end_event_ids]
            elif isinstance(end_event_ids, (list, tuple, set)):
                end_ids_raw = list(end_event_ids)
            else:
                end_ids_raw = [end_event_ids]
            ended_ids: list[str] = []
            for raw_end_id in end_ids_raw:
                end_id = str(raw_end_id or "").strip()
                if not end_id:
                    continue
                end_row = conn.execute(
                    "SELECT * FROM world_events WHERE id = ?",
                    (end_id,),
                ).fetchone()
                if end_row is None:
                    continue
                end_event = dict(end_row)
                if (
                    str(end_event.get("place_id") or "")
                    != place_id_value
                    or str(end_event.get("status") or "") != "active"
                ):
                    continue
                end_keys = {
                    self._world_event_actor_key(end_event),
                    *self._world_event_target_keys(end_event),
                }
                if caller_key not in end_keys:
                    continue
                conn.execute(
                    "UPDATE world_events SET status = 'ended', "
                    "ended_at = ? WHERE id = ? AND status = 'active'",
                    (int(now), end_id),
                )
                ended_ids.append(end_id)
            superseded_rows = conn.execute(
                "SELECT id FROM world_events WHERE place_id = ? "
                "AND actor_type = 'bot' AND actor_id = ? "
                "AND status = 'active'",
                (place_id_value, caller_id),
            ).fetchall()
            superseded_ids = [
                str(r["id"]) for r in superseded_rows if r["id"]
            ]
            if superseded_ids:
                conn.execute(
                    "UPDATE world_events SET status = 'ended', "
                    "ended_at = ? WHERE place_id = ? "
                    "AND actor_type = 'bot' AND actor_id = ? "
                    "AND status = 'active'",
                    (int(occurred_value), place_id_value, caller_id),
                )
                for sid in superseded_ids:
                    if sid not in ended_ids:
                        ended_ids.append(sid)
            event_id = f"we_{uuid.uuid4().hex[:16]}"
            conn.execute(
                "INSERT INTO world_events("
                "id, place_id, conversation_id, source_message_id, "
                "actor_type, actor_id, target_keys_json, description, "
                "kind, status, occurred_at, created_at, expires_at, "
                "ended_at) VALUES (?, ?, ?, ?, 'bot', ?, ?, ?, ?, "
                "'active', ?, ?, ?, NULL)",
                (
                    event_id,
                    place_id_value,
                    conv_id,
                    source_msg,
                    caller_id,
                    _json_dump(target_keys),
                    clean_desc,
                    kind_value,
                    int(occurred_value),
                    int(now),
                    int(expires_at),
                ),
            )
            event_row = conn.execute(
                "SELECT * FROM world_events WHERE id = ?", (event_id,)
            ).fetchone()
            assert event_row is not None
            event_view = self._world_event_view(
                conn, dict(event_row)
            )
            events = list(materialized)
            self._append_world_event_events_tx(
                conn,
                place_id_value,
                now,
                events,
                actor_type="bot",
                actor_id=caller_id,
                caller_bot_id=caller_id,
                event_id=event_id,
                description=clean_desc,
                kind=kind_value,
            )
            response: dict[str, Any] = {
                "ok": True,
                "ignored": False,
                "event": event_view,
                "events": events,
            }
            if ended_ids:
                response["endedEventIds"] = ended_ids
            return response

    def end_world_event(
        self,
        caller_bot_id: str,
        event_id: str,
        *,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        now = self._now(now_ms)
        caller_id = str(caller_bot_id or "").strip()
        target_event_id = str(event_id or "").strip()
        if not target_event_id:
            raise validation_error("eventId 不能为空")
        with self.db._db_lock, self.db.conn:
            conn = self.db.conn
            materialized = self._materialize_tx(conn, now)
            row = conn.execute(
                "SELECT * FROM world_events WHERE id = ?",
                (target_event_id,),
            ).fetchone()
            if row is None:
                raise not_found("现场事件不存在")
            event = dict(row)
            caller_key = self._actor_key("bot", caller_id)
            participant_keys = {
                self._world_event_actor_key(event),
                *self._world_event_target_keys(event),
            }
            if caller_key not in participant_keys:
                raise forbidden("只有事件发起者或目标人物可以结束该事件")
            events = list(materialized)
            if str(event.get("status") or "") == "active":
                conn.execute(
                    "UPDATE world_events SET status = 'ended', "
                    "ended_at = ? WHERE id = ? AND status = 'active'",
                    (int(now), target_event_id),
                )
                self._append_world_event_events_tx(
                    conn,
                    str(event.get("place_id") or ""),
                    now,
                    events,
                    actor_type=str(event.get("actor_type") or "bot"),
                    actor_id=str(event.get("actor_id") or ""),
                    caller_bot_id=caller_id,
                    event_id=target_event_id,
                    description=str(event.get("description") or ""),
                    kind=str(event.get("kind") or "ongoing"),
                    reason="world_event_ended",
                )
            return {
                "ok": True,
                "eventId": target_event_id,
                "status": "ended",
                "events": events,
            }

    def _sync_en_route_arrivals_tx(
        self,
        conn: Any,
        now_ms: int,
        tz_map: Mapping[Any, Any] | None,
        events: list[dict[str, Any]],
    ) -> None:
        rows = conn.execute(
            "SELECT * FROM world_actors "
            "WHERE movement_state = 'en_route' "
            "AND en_route_arrive_at IS NOT NULL "
            "AND en_route_arrive_at <= ? "
            "ORDER BY en_route_arrive_at ASC, actor_type ASC, actor_id ASC",
            (int(now_ms),),
        ).fetchall()
        for raw in rows:
            actor = dict(raw)
            actor_type = str(actor.get("actor_type") or "")
            actor_id = str(actor.get("actor_id") or "")
            if actor_type not in {"user", "bot"} or not actor_id:
                continue
            destination_location = str(
                actor.get("destination_location") or ""
            ).strip()
            destination_place_id = str(
                actor.get("destination_place_id") or ""
            ).strip()
            dest_place = (
                self._place_row_by_id(conn, destination_place_id)
                if destination_place_id
                else None
            )
            if dest_place is None and destination_location:
                dest_place = self.resolve_or_create_place_tx(
                    conn,
                    self._actor_key(actor_type, actor_id),
                    destination_location,
                    now_ms,
                )
            new_place_id = (
                str(dest_place["id"]) if dest_place is not None else None
            )
            loc_value = (
                destination_location
                or str(
                    (dest_place or {}).get("display_name") or ""
                ).strip()
                or str(actor.get("personal_location") or "").strip()
                or "unknown"
            )
            act_value = str(
                actor.get("personal_activity") or ""
            ).strip()
            if not act_value or act_value.lower() in {
                "unknown",
                "在路上",
            }:
                act_value = "在场"
            old_place_id = (
                str(actor.get("place_id"))
                if actor.get("place_id")
                else None
            )
            conn.execute(
                "UPDATE world_actors SET movement_state = 'present', "
                "place_id = ?, personal_location = ?, "
                "personal_activity = ?, place_arrived_at = ?, "
                "destination_place_id = NULL, destination_location = NULL, "
                "en_route_arrive_at = NULL, updated_at = ?, "
                "tier = CASE WHEN tier = 'unknown' THEN 'activity' "
                "ELSE tier END WHERE actor_type = ? AND actor_id = ?",
                (
                    new_place_id,
                    loc_value,
                    act_value,
                    int(now_ms),
                    int(now_ms),
                    actor_type,
                    actor_id,
                ),
            )
            self._insert_transition(
                conn,
                now_ms,
                actor_type,
                actor_id,
                "en_route_arrived",
                summary=f"已到达{loc_value}",
                detail={
                    "location": loc_value,
                    "placeId": new_place_id,
                    "reason": "en_route_arrived",
                },
            )
            self._mark_proposal_arrivals_tx(
                conn,
                actor_type,
                actor_id,
                loc_value,
                new_place_id,
                now_ms,
                tz_map,
                events,
            )
            self._notify_place_transition_tx(
                conn,
                actor_type,
                actor_id,
                old_place_id,
                "en_route",
                new_place_id,
                "present",
                now_ms,
                events,
                explicit=True,
                tz_map=tz_map,
                arrival_reason="en_route_arrived",
            )
            if (
                actor_type == "bot"
                and new_place_id
                and dest_place is not None
            ):
                already_emitted = any(
                    isinstance(ev, Mapping)
                    and str(ev.get("type") or "") == "world.arrival.synced"
                    and actor_id
                    in [
                        str(item)
                        for item in (
                            ev.get("botIds")
                            or ev.get("recipientBotIds")
                            or []
                        )
                    ]
                    for ev in events
                )
                if not already_emitted:
                    self._append_arrival_synced_event_tx(
                        conn,
                        actor_id,
                        new_place_id,
                        now_ms,
                        events,
                        reason="en_route_arrived",
                        tz_map=tz_map,
                    )
        if rows:
            self.world_chats.reconcile_world_chats_tx(
                conn, now_ms, events
            )

    def _next_world_deadline_ms(self) -> int | None:
        try:
            with self.db._db_lock:
                row = self.db.conn.execute(
                    "SELECT MIN(deadline) AS deadline FROM ("
                    "SELECT en_route_arrive_at AS deadline "
                    "FROM world_actors WHERE movement_state = 'en_route' "
                    "AND en_route_arrive_at IS NOT NULL "
                    "UNION ALL "
                    "SELECT expires_at AS deadline FROM world_actors "
                    "WHERE expires_at IS NOT NULL "
                    "UNION ALL "
                    "SELECT transient_expires_at AS deadline "
                    "FROM world_actors WHERE transient_expires_at IS NOT NULL "
                    "UNION ALL "
                    "SELECT closing_at AS deadline FROM conversations "
                    "WHERE kind = 'world' AND archived_at IS NULL "
                    "AND closing_at IS NOT NULL "
                    "UNION ALL "
                    "SELECT expires_at AS deadline FROM world_events "
                    "WHERE status = 'active' AND expires_at IS NOT NULL "
                    "UNION ALL "
                    "SELECT expires_at AS deadline FROM world_scenes "
                    "WHERE status = 'active' AND expires_at IS NOT NULL "
                    "UNION ALL "
                    "SELECT expires_at AS deadline FROM world_proposals "
                    "WHERE status = 'proposed' AND expires_at IS NOT NULL"
                    ")"
                ).fetchone()
        except Exception:  # noqa: BLE001
            return None
        if row is None or row["deadline"] is None:
            return None
        try:
            return int(row["deadline"])
        except (TypeError, ValueError):
            return None

    def schedule_world_timers(
        self, now_ms: int | None = None
    ) -> asyncio.Task[Any] | None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        deadline = self._next_world_deadline_ms()
        if deadline is None:
            return None
        existing = self._timer_task
        if (
            existing is not None
            and not existing.done()
            and self._timer_loop is loop
            and self._timer_deadline_ms is not None
            and self._timer_deadline_ms <= deadline
        ):
            return existing
        if existing is not None and not existing.done():
            existing.cancel()
        now = self._now(now_ms)
        delay = max(0.0, float(deadline - now) / 1000.0)
        self._timer_loop = loop
        self._timer_deadline_ms = deadline
        task = loop.create_task(
            self._run_world_timer_once(delay),
            name="world-state-timers",
        )
        self._timer_task = task
        return task

    async def _run_world_timer_once(self, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            # Detach this finished timer before ticking so the tick can arm
            # the *next* deadline. Otherwise schedule_world_timers sees this
            # still-running task as the current timer and drops the next one.
            if self._timer_task is asyncio.current_task():
                self._timer_task = None
                self._timer_deadline_ms = None
            await self.tick_world_timers()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.debug("world timer tick failed: %s", exc)
        finally:
            try:
                if self._timer_task is asyncio.current_task():
                    self._timer_task = None
                    self._timer_deadline_ms = None
            except Exception:  # noqa: BLE001, S110
                pass

    async def _dispatch_world_events(
        self, events: list[dict[str, Any]] | None
    ) -> None:
        hub = self.hub
        if hub is None:
            return
        for event in events or []:
            if not isinstance(event, Mapping):
                continue
            bot_recipients = (
                event.get("botIds")
                or event.get("recipientBotIds")
                or []
            )
            if isinstance(bot_recipients, str):
                bot_recipients = [bot_recipients]
            user_recipients = (
                event.get("userIds")
                or event.get("recipientUserIds")
                or []
            )
            if isinstance(user_recipients, str):
                user_recipients = [user_recipients]
            payload = {
                key: value
                for key, value in event.items()
                if key
                not in {
                    "botIds",
                    "recipientBotIds",
                    "userIds",
                    "recipientUserIds",
                }
            }
            for bot_id in bot_recipients:
                bot_key = str(bot_id or "").strip()
                sender = getattr(hub, "send_to_bot", None)
                if bot_key and callable(sender):
                    try:
                        result = sender(bot_key, payload)
                        if asyncio.iscoroutine(result):
                            await result
                    except Exception:  # noqa: BLE001, S110
                        pass
            for user_id in user_recipients:
                user_key = str(user_id or "").strip()
                sender = getattr(hub, "send_to_user", None)
                if user_key and callable(sender):
                    try:
                        result = sender(user_key, payload)
                        if asyncio.iscoroutine(result):
                            await result
                    except Exception:  # noqa: BLE001, S110
                        pass

    async def tick_world_timers(
        self, now_ms: int | None = None
    ) -> list[dict[str, Any]]:
        now = self._now(now_ms)
        with self.db._db_lock, self.db.conn:
            events = self._materialize_tx(self.db.conn, now)
        await self._dispatch_world_events(events)
        self.schedule_world_timers(now_ms=now)
        return events

    async def shutdown_world_timers(self) -> None:
        task = self._timer_task
        self._timer_task = None
        self._timer_deadline_ms = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001, S110
                pass

    cancel_world_timers = shutdown_world_timers

    def _materialize_tx(
        self,
        conn: Any,
        now_ms: int,
        tz_map: Mapping[Any, Any] | None = None,
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []

        # 0) Expire short-lived observable world events + settle closing chats.
        conn.execute(
            "UPDATE world_events SET status = 'ended', "
            "ended_at = expires_at "
            "WHERE status = 'active' AND expires_at <= ?",
            (int(now_ms),),
        )
        self.world_chats.settle_closing_chats_tx(
            conn, now_ms, events
        )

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

        # 2) Expire active scenes; each mode pointer is settled orthogonally.
        expired_scenes = conn.execute(
            "SELECT * FROM world_scenes "
            "WHERE status = 'active' AND expires_at IS NOT NULL "
            "AND expires_at <= ?",
            (now_ms,),
        ).fetchall()
        for scene_raw in expired_scenes:
            scene = dict(scene_raw)
            scene_id = str(scene["id"])
            mode = str(scene.get("mode") or "physical")
            mode_value = "virtual" if mode == "virtual" else "physical"
            pointer_col = self._pointer_column(mode)
            other_col = self._other_pointer_column(mode)
            members = self._scene_member_rows(conn, scene_id, mode)
            bot_members: list[str] = []
            old_location = str(scene.get("location") or "")
            note = (
                f"刚才去了{old_location}，现已回来"
                if old_location
                else "刚才的活动已结束，现已回来"
            )
            scene_place_id = str(scene.get("place_id") or "")
            for member in members:
                actor_type = str(member["actor_type"])
                actor_id = str(member["actor_id"])
                member_row = self._fetch_actor(
                    conn, actor_type, actor_id
                ) or {}
                old_member_place_id = str(
                    member_row.get("place_id")
                    or scene_place_id
                    or ""
                )
                old_member_movement = str(
                    member_row.get("movement_state") or "present"
                )
                if actor_type == "bot":
                    bot_members.append(actor_id)
                if mode_value == "physical":
                    conn.execute(
                        f"UPDATE world_actors SET {pointer_col} = NULL, "
                        f"scene_id = {other_col}, place_id = NULL, "
                        "last_transition_note = ?, updated_at = ? "
                        "WHERE actor_type = ? AND actor_id = ?",
                        (note, now_ms, actor_type, actor_id),
                    )
                else:
                    conn.execute(
                        f"UPDATE world_actors SET {pointer_col} = NULL, "
                        f"scene_id = {other_col}, last_transition_note = ?, "
                        "updated_at = ? WHERE actor_type = ? AND actor_id = ?",
                        (note, now_ms, actor_type, actor_id),
                    )
                if mode_value == "physical":
                    self._sync_place_arrived_at_tx(
                        conn,
                        actor_type,
                        actor_id,
                        old_member_place_id,
                        old_member_movement,
                        None,
                        "unknown",
                        now_ms,
                    )
                    if old_member_place_id:
                        actor_key = self._actor_key(
                            actor_type, actor_id
                        )
                        self._end_world_events_for_departure_tx(
                            conn,
                            actor_key,
                            old_member_place_id,
                            now_ms,
                        )
                        self._record_place_leave_tx(
                            conn,
                            actor_type,
                            actor_id,
                            self._display_name(
                                conn, actor_type, actor_id
                            ),
                            old_member_place_id,
                            old_location,
                            None,
                            "unknown",
                            now_ms,
                        )
                    refreshed = self._fetch_actor(
                        conn, actor_type, actor_id
                    )
                    if refreshed is not None:
                        self._actor_effective_place_tx(
                            conn, refreshed, now_ms, tz_map
                        )
                self._insert_transition(
                    conn,
                    now_ms,
                    actor_type,
                    actor_id,
                    "scene_expire",
                    scene_id=scene_id,
                    summary=note,
                    detail={"mode": mode, "location": old_location},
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
                    "mode": mode,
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
                        mode=mode,
                        location=old_location,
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

        # 3) Expire independent transient actions (never touch lower layers).
        expired_transient = conn.execute(
            "SELECT * FROM world_actors WHERE transient_expires_at IS NOT NULL "
            "AND transient_expires_at <= ?",
            (now_ms,),
        ).fetchall()
        for row_raw in expired_transient:
            row = dict(row_raw)
            actor_type = str(row["actor_type"])
            actor_id = str(row["actor_id"])
            old_loc = str(row.get("transient_location") or "").strip()
            old_act = str(row.get("transient_activity") or "").strip()
            note = (
                f"刚才去了{old_loc}，现已回来"
                if old_loc and old_loc != "unknown"
                else "刚才的临时动作已结束"
            )
            conn.execute(
                "UPDATE world_actors SET transient_location = NULL, "
                "transient_activity = NULL, transient_expires_at = NULL, "
                "last_transition_note = ?, updated_at = ? "
                "WHERE actor_type = ? AND actor_id = ?",
                (note, now_ms, actor_type, actor_id),
            )
            self._insert_transition(
                conn,
                now_ms,
                actor_type,
                actor_id,
                "solo_update",
                summary=note,
                detail={
                    "kind": "transient_expire",
                    "transientLocation": old_loc,
                    "transientActivity": old_act,
                },
            )

        # 4) Expire personal leases independently of scene pointers.
        expired_personal = conn.execute(
            "SELECT * FROM world_actors WHERE expires_at IS NOT NULL "
            "AND expires_at <= ?",
            (now_ms,),
        ).fetchall()
        for row_raw in expired_personal:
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
                # Legacy rows written before independent transient columns.
                prev_loc = str(row.get("prev_stable_location") or "").strip()
                prev_act = str(row.get("prev_stable_activity") or "").strip()
                if prev_loc and prev_loc != "unknown":
                    new_loc = prev_loc
                    new_act = prev_act or "unknown"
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
            actor_key = self._actor_key(actor_type, actor_id)
            active_physical_scene = None
            if row.get("physical_scene_id"):
                active_physical_scene = self._active_scene_row(
                    conn, row.get("physical_scene_id")
                )
            if active_physical_scene is not None:
                new_place_id = row.get("place_id")
                new_movement = str(
                    row.get("movement_state") or "present"
                )
            elif str(row.get("movement_state") or "").lower() == "en_route":
                new_place_id = None
                new_movement = "en_route"
            elif new_loc and new_loc.lower() != "unknown":
                place_row = self.resolve_or_create_place_tx(
                    conn, actor_key, new_loc, now_ms
                )
                new_place_id = (
                    str(place_row["id"])
                    if place_row is not None
                    else None
                )
                new_movement = "present"
            else:
                new_place_id = None
                new_movement = "unknown"
            old_place_id = str(row.get("place_id") or "")
            old_movement = str(
                row.get("movement_state") or "present"
            )
            conn.execute(
                "UPDATE world_actors SET personal_location = ?, "
                "personal_activity = ?, tier = ?, confidence = ?, "
                "prev_stable_location = NULL, prev_stable_activity = NULL, "
                "place_id = ?, movement_state = ?, "
                "last_transition_note = ?, updated_at = ?, "
                "expires_at = NULL WHERE actor_type = ? AND actor_id = ?",
                (
                    new_loc,
                    new_act,
                    new_tier,
                    new_conf,
                    new_place_id,
                    new_movement,
                    note,
                    now_ms,
                    actor_type,
                    actor_id,
                ),
            )
            self._sync_place_arrived_at_tx(
                conn,
                actor_type,
                actor_id,
                old_place_id,
                old_movement,
                new_place_id,
                new_movement,
                now_ms,
            )
            if (
                old_place_id
                and old_movement == "present"
                and (
                    str(new_place_id or "") != old_place_id
                    or new_movement != "present"
                )
            ):
                self._end_world_events_for_departure_tx(
                    conn,
                    actor_key,
                    old_place_id,
                    now_ms,
                )
                old_place_row = self._place_row_by_id(
                    conn, old_place_id
                )
                self._record_place_leave_tx(
                    conn,
                    actor_type,
                    actor_id,
                    self._display_name(conn, actor_type, actor_id),
                    old_place_id,
                    str(
                        (old_place_row or {}).get("display_name") or ""
                    ),
                    new_place_id,
                    new_movement,
                    now_ms,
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

        # 5) Silently sync routine-baseline places after clock/time changes.
        # Pure routine switches never fire encounter greeting or leave events.
        routine_rows = conn.execute(
            "SELECT * FROM world_actors "
            "WHERE COALESCE(movement_state, 'present') = 'present'"
        ).fetchall()
        for raw_actor in routine_rows:
            actor = dict(raw_actor)
            if actor.get("physical_scene_id"):
                continue
            actor_type = str(actor.get("actor_type") or "")
            actor_id = str(actor.get("actor_id") or "")
            if not actor_type or not actor_id:
                continue
            projection = self._resolve_actor_projection(
                conn, actor, now_ms, tz_map
            )
            if projection.get("transient_active"):
                continue
            if str(projection.get("confidence") or "").lower() != "routine":
                continue
            location = str(projection.get("location") or "").strip()
            if not location or location.lower() == "unknown":
                continue
            place = self.resolve_or_create_place_tx(
                conn,
                self._actor_key(actor_type, actor_id),
                location,
                now_ms,
            )
            if place is None:
                continue
            if str(actor.get("place_id") or "") != str(place["id"]):
                old_place_id = str(actor.get("place_id") or "")
                conn.execute(
                    "UPDATE world_actors SET place_id = ?, "
                    "place_arrived_at = ? "
                    "WHERE actor_type = ? AND actor_id = ?",
                    (str(place["id"]), now_ms, actor_type, actor_id),
                )
                if old_place_id:
                    self._end_world_events_for_departure_tx(
                        conn,
                        self._actor_key(actor_type, actor_id),
                        old_place_id,
                        now_ms,
                    )
                    old_place_row = self._place_row_by_id(
                        conn, old_place_id
                    )
                    self._record_place_leave_tx(
                        conn,
                        actor_type,
                        actor_id,
                        self._display_name(conn, actor_type, actor_id),
                        old_place_id,
                        str(
                            (old_place_row or {}).get("display_name")
                            or ""
                        ),
                        str(place["id"]),
                        "present",
                        now_ms,
                    )
        self._sync_en_route_arrivals_tx(
            conn, now_ms, tz_map, events
        )
        self.world_chats.reconcile_world_chats_tx(
            conn, now_ms, events
        )
        return events

    def materialize_world(
        self,
        now_ms: int | None = None,
        tz_map: Mapping[Any, Any] | None = None,
    ) -> list[dict[str, Any]]:
        now = self._now(now_ms)
        with self.db._db_lock, self.db.conn:
            events = self._materialize_tx(self.db.conn, now, tz_map)
        self.schedule_world_timers(now_ms=now)
        return events

    # ------------------------------------------------------------------
    # Fog-of-War projection
    # ------------------------------------------------------------------
    def _active_scene(
        self, conn: Any, actor: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        return (
            self._actor_mode_scene(conn, actor, "physical")
            or self._actor_mode_scene(conn, actor, "virtual")
        )

    def _scene_companions(
        self,
        conn: Any,
        scene_id: str,
        self_type: str,
        self_id: str,
    ) -> list[dict[str, Any]]:
        rows = [
            item
            for item in self._scene_member_rows(conn, scene_id)
            if not (
                str(item.get("actor_type")) == self_type
                and str(item.get("actor_id")) == self_id
            )
        ]
        companions: list[dict[str, Any]] = []
        for item in rows:
            actor_type = str(item["actor_type"])
            actor_id = str(item["actor_id"])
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
        mode = str(scene.get("mode") or "physical")
        members = self._scene_member_rows(conn, scene_id, mode)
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
            "mode": mode,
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
            "placeId": scene.get("place_id"),
            "visibility": str(scene.get("visibility") or "open"),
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
                "physical_scene_id": None,
                "virtual_scene_id": None,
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
                "source_conversation_id": None,
                "last_source_message_ts": None,
                "transient_location": None,
                "transient_activity": None,
                "transient_expires_at": None,
                "place_id": None,
                "movement_state": "present",
                "destination_place_id": None,
                "destination_location": None,
                "last_encounter_greet_at": None,
                "place_arrived_at": None,
                "updated_at": now_ms,
                "expires_at": None,
            }
        effective_tz = tz_name or self._tz_for_actor(
            actor_type, actor_id, tz_map
        )
        projection = self._resolve_actor_projection(
            conn,
            row,
            now_ms,
            tz_map,
            explicit_tz=effective_tz,
        )
        physical_scene = projection["physical_scene"]
        virtual_scene = projection["virtual_scene"]
        physical_scene_view = (
            self._scene_view(
                conn, physical_scene, actor_type, actor_id
            )
            if physical_scene is not None
            else None
        )
        virtual_scene_view = (
            self._scene_view(
                conn, virtual_scene, actor_type, actor_id
            )
            if virtual_scene is not None
            else None
        )
        scene_view = physical_scene_view or virtual_scene_view
        place_row, _effective_projection = self._actor_effective_place_tx(
            conn,
            row,
            now_ms,
            tz_map,
            explicit_tz=effective_tz,
            projection=projection,
        )
        nearby_actors, nearby_scenes = self._nearby_tx(
            conn,
            actor_type,
            actor_id,
            row,
            projection,
            place_row,
            now_ms,
            tz_map,
        )
        observable_events = self._observable_events_tx(
            conn, row, projection, place_row, now_ms
        )
        movement_state = str(
            row.get("movement_state") or "present"
        ).strip().lower()
        place_id_value = (
            str(place_row.get("id"))
            if place_row is not None
            else None
        )
        destination_location = str(
            row.get("destination_location") or ""
        ).strip()
        destination_place_id = row.get("destination_place_id")
        physical_companions = (
            list(physical_scene_view.get("companions") or [])
            if physical_scene_view is not None
            else []
        )
        virtual_companions = (
            list(virtual_scene_view.get("companions") or [])
            if virtual_scene_view is not None
            else []
        )
        routine_slots = _parse_routine_raw(row)
        home_location = str(row.get("home_location") or "")
        home_activity = str(row.get("home_activity") or "")

        pending: list[dict[str, Any]] = []
        self_key = self._actor_key(actor_type, actor_id)
        proposal_rows = conn.execute(
            "SELECT * FROM world_proposals "
            "WHERE status IN ('proposed', 'committed') "
            "AND expires_at > ? "
            "ORDER BY created_at DESC, id DESC",
            (now_ms,),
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
            if self_key == proposer_key:
                continue
            if self_key not in targets:
                continue
            responses = _parse_json_obj(
                proposal.get("responses_json")
            )
            if self_key in responses:
                continue
            status = str(proposal.get("status") or "proposed")
            if status == "committed":
                committed_scene = self._active_scene_row(
                    conn, proposal.get("committed_scene_id")
                )
                if committed_scene is None:
                    continue
            elif status != "proposed":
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
                "location": projection["location"],
                "activity": projection["activity"],
                "personalLocation": projection["personal_location"],
                "personalActivity": projection["personal_activity"],
                "tier": projection["tier"],
                "confidence": projection["confidence"],
                "homeLocation": home_location,
                "homeActivity": home_activity,
                "routineSlots": routine_slots,
                "needsHomeSetup": bool(
                    actor_type == "bot"
                    and not home_location.strip()
                    and not routine_slots
                ),
                "placeId": place_id_value,
                "movementState": movement_state,
                "destinationLocation": destination_location or None,
                "lastTransitionNote": str(
                    row.get("last_transition_note") or ""
                ),
                "updatedAt": int(row.get("updated_at") or now_ms),
                "expiresAt": projection["expires_at"],
            },
            "placeId": place_id_value,
            "movementState": movement_state,
            "destinationPlaceId": destination_place_id,
            "destinationLocation": destination_location or None,
            "physicalCompanions": physical_companions,
            "virtualCompanions": virtual_companions,
            "nearbyActors": nearby_actors,
            "nearbyScenes": nearby_scenes,
            "observableEvents": observable_events,
            "physicalScene": physical_scene_view,
            "virtualScene": virtual_scene_view,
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

    def project_user_view_with_events(
        self,
        user_id: str,
        now_ms: int | None = None,
        tz_name: str | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        now = self._now(now_ms)
        with self.db._db_lock, self.db.conn:
            events = self._materialize_tx(self.db.conn, now)
            view = self._build_user_view_payload_tx(
                self.db.conn, str(user_id), now, tz_name
            )
            return view, events

    # ------------------------------------------------------------------
    # Scene membership helpers
    # ------------------------------------------------------------------
    def _withdraw_or_cancel_intentions_tx(
        self,
        conn: Any,
        actor_type: str,
        actor_id: str,
        mode: str,
        now_ms: int,
        *,
        exclude_proposal_id: str | None = None,
        cancel_own: bool = True,
        withdraw_accepts: bool = True,
    ) -> None:
        actor_key = self._actor_key(actor_type, actor_id)
        rows = conn.execute(
            "SELECT * FROM world_proposals "
            "WHERE mode = ? AND status = 'proposed' "
            "ORDER BY created_at DESC, id DESC",
            (str(mode or "physical"),),
        ).fetchall()
        for raw_row in rows:
            proposal = dict(raw_row)
            proposal_id = str(proposal["id"])
            if exclude_proposal_id and proposal_id == exclude_proposal_id:
                continue
            proposer_key = self._actor_key(
                str(proposal.get("proposer_type") or ""),
                str(proposal.get("proposer_id") or ""),
            )
            if cancel_own and proposer_key == actor_key:
                conn.execute(
                    "UPDATE world_proposals SET status = 'cancelled', "
                    "updated_at = ?, resolved_at = ? "
                    "WHERE id = ? AND status = 'proposed'",
                    (now_ms, now_ms, proposal_id),
                )
                self._insert_transition(
                    conn,
                    now_ms,
                    actor_type,
                    actor_id,
                    "proposal_cancel",
                    proposal_id=proposal_id,
                    summary="切换同模式新活动，取消旧提案",
                    detail={"mode": mode},
                )
                continue
            if not withdraw_accepts:
                continue
            responses = _parse_json_obj(
                proposal.get("responses_json")
            )
            response = responses.get(actor_key)
            if not isinstance(response, Mapping):
                continue
            if str(response.get("decision") or "").lower() != "accept":
                continue
            if response.get("arrived") is False:
                continue
            responses.pop(actor_key, None)
            conn.execute(
                "UPDATE world_proposals SET responses_json = ?, "
                "updated_at = ? WHERE id = ? AND status = 'proposed'",
                (_json_dump(responses), now_ms, proposal_id),
            )
            self._insert_transition(
                conn,
                now_ms,
                actor_type,
                actor_id,
                "proposal_withdraw",
                proposal_id=proposal_id,
                summary="切换同模式新活动，撤回旧同意记录",
                detail={"mode": mode},
            )

    def _leave_scene_tx(
        self,
        conn: Any,
        actor_row: Mapping[str, Any],
        mode: str,
        now_ms: int,
        events: list[dict[str, Any]],
        *,
        reason: str = "scene_leave",
    ) -> str | None:
        mode_value = "virtual" if str(mode) == "virtual" else "physical"
        pointer_col = self._pointer_column(mode_value)
        other_col = self._other_pointer_column(mode_value)
        old_scene_id = str(actor_row.get(pointer_col) or "").strip()
        if not old_scene_id:
            return None
        old_scene_row = conn.execute(
            "SELECT * FROM world_scenes WHERE id = ?", (old_scene_id,)
        ).fetchone()
        old_scene = dict(old_scene_row) if old_scene_row is not None else None
        conn.execute(
            f"UPDATE world_actors SET {pointer_col} = NULL, "
            f"scene_id = {other_col}, updated_at = ? "
            "WHERE actor_type = ? AND actor_id = ?",
            (
                now_ms,
                str(actor_row["actor_type"]),
                str(actor_row["actor_id"]),
            ),
        )
        remaining = self._scene_member_rows(
            conn, old_scene_id, mode_value
        )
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
                    mode=mode_value,
                    location=str(old_scene.get("location") or ""),
                    activity=str(old_scene.get("activity") or ""),
                    tier=str(old_scene.get("tier") or "activity"),
                    status=("ended" if not remaining else "active"),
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
            detail={"mode": mode_value, "remaining": len(remaining)},
        )
        return old_scene_id

    def _leave_old_scene_tx(
        self,
        conn: Any,
        actor_row: Mapping[str, Any],
        now_ms: int,
        events: list[dict[str, Any]],
        *,
        reason: str = "scene_leave",
    ) -> str | None:
        left: str | None = None
        for mode in ("physical", "virtual"):
            current = self._fetch_actor(
                conn,
                str(actor_row["actor_type"]),
                str(actor_row["actor_id"]),
            )
            if current is None:
                break
            result = self._leave_scene_tx(
                conn, current, mode, now_ms, events, reason=reason
            )
            if result and left is None:
                left = result
        return left

    def _join_actor_to_scene_tx(
        self,
        conn: Any,
        actor_type: str,
        actor_id: str,
        scene: Mapping[str, Any],
        now_ms: int,
        tz_map: Mapping[Any, Any] | None,
        events: list[dict[str, Any]],
        *,
        exclude_proposal_id: str | None = None,
        trigger_place_events: bool = True,
    ) -> None:
        actor = self._ensure_actor_row(conn, actor_type, actor_id, now_ms)
        scene_id = str(scene["id"])
        mode = str(scene.get("mode") or "physical")
        pointer_col = self._pointer_column(mode)
        join_proposal: dict[str, Any] | None = None
        if exclude_proposal_id:
            prop_row = conn.execute(
                "SELECT * FROM world_proposals WHERE id = ?",
                (str(exclude_proposal_id),),
            ).fetchone()
            join_proposal = dict(prop_row) if prop_row is not None else None
        else:
            prop_row = conn.execute(
                "SELECT * FROM world_proposals WHERE committed_scene_id = ? "
                "AND status = 'committed' "
                "ORDER BY updated_at DESC, id DESC LIMIT 1",
                (scene_id,),
            ).fetchone()
            join_proposal = dict(prop_row) if prop_row is not None else None
        if join_proposal is not None or exclude_proposal_id:
            allowed_join, _join_reason = can_join_scene(
                self._actor_key(actor_type, actor_id),
                scene,
                join_proposal,
                now_ms,
            )
            if not allowed_join:
                return
        old_scene_id = str(actor.get(pointer_col) or "").strip()
        old_place_id, old_movement = self._snapshot_actor_place_tx(
            conn, actor, now_ms, tz_map
        )
        if old_scene_id and old_scene_id != scene_id:
            self._leave_scene_tx(
                conn, actor, mode, now_ms, events
            )
            actor = self._ensure_actor_row(
                conn, actor_type, actor_id, now_ms
            )
        self._withdraw_or_cancel_intentions_tx(
            conn,
            actor_type,
            actor_id,
            mode,
            now_ms,
            exclude_proposal_id=exclude_proposal_id,
        )
        if old_scene_id == scene_id:
            self._sync_legacy_scene_id(conn, actor_type, actor_id)
            return
        new_place_id: str | None = None
        if mode == "physical":
            scene_place = self._scene_place_tx(conn, scene, now_ms)
            new_place_id = (
                str(scene_place["id"]) if scene_place is not None else None
            )
            conn.execute(
                f"UPDATE world_actors SET {pointer_col} = ?, "
                "place_id = ?, movement_state = 'present', "
                "destination_place_id = NULL, destination_location = NULL, "
                "updated_at = ? WHERE actor_type = ? AND actor_id = ?",
                (scene_id, new_place_id, now_ms, actor_type, actor_id),
            )
            self._sync_place_arrived_at_tx(
                conn,
                actor_type,
                actor_id,
                old_place_id,
                old_movement,
                new_place_id,
                "present",
                now_ms,
            )
            if new_place_id:
                self.world_chats.clear_suppression_tx(
                    conn, new_place_id
                )
        else:
            conn.execute(
                f"UPDATE world_actors SET {pointer_col} = ?, updated_at = ? "
                "WHERE actor_type = ? AND actor_id = ?",
                (scene_id, now_ms, actor_type, actor_id),
            )
        self._sync_legacy_scene_id(conn, actor_type, actor_id)
        conn.execute(
            "UPDATE world_scenes SET version = version + 1, "
            "updated_at = ? WHERE id = ?",
            (now_ms, scene_id),
        )
        actor_name = self._display_name(conn, actor_type, actor_id)
        location = str(scene.get("location") or "")
        activity = str(scene.get("activity") or "")
        self._insert_transition(
            conn,
            now_ms,
            actor_type,
            actor_id,
            "scene_join",
            scene_id=scene_id,
            summary=f"{actor_name} 加入共享场景「{location}」",
            detail={
                "mode": mode,
                "activity": activity,
                "placeId": new_place_id,
            },
        )
        if mode == "physical" and trigger_place_events:
            self._notify_place_transition_tx(
                conn,
                actor_type,
                actor_id,
                old_place_id,
                old_movement,
                new_place_id,
                "present",
                now_ms,
                events,
                explicit=True,
                tz_map=tz_map,
            )

    # ------------------------------------------------------------------
    # Single-actor presence update
    # ------------------------------------------------------------------
    def _resolve_leave_modes_tx(
        self,
        conn: Any,
        row: Mapping[str, Any],
        *,
        leave_scene: bool | None,
        leave_mode: str | None,
        tier: str | None = None,
    ) -> set[str]:
        if leave_mode is not None:
            if leave_mode == "all":
                return {"physical", "virtual"}
            return {leave_mode}
        if leave_scene is False:
            return set()
        active_physical = self._actor_mode_scene(
            conn, row, "physical"
        ) is not None
        active_virtual = self._actor_mode_scene(
            conn, row, "virtual"
        ) is not None
        if leave_scene is True:
            if active_physical and active_virtual:
                return {"physical", "virtual"}
            if active_physical:
                return {"physical"}
            if active_virtual:
                return {"virtual"}
            return set()
        if tier in {"activity", "stable"} and active_physical:
            return {"physical"}
        return set()

    def update_actor_presence(
        self,
        actor_type: str,
        actor_id: str,
        *,
        location: str | None = None,
        place_id: str | None = None,
        place_scope: str | None = None,
        activity: str | None = None,
        tier: str | None = None,
        ttl_minutes: int | None = None,
        leave_scene: bool | None = None,
        leave_mode: str | None = None,
        scene_action: str | None = None,
        visibility: str | None = None,
        movement_state: str | None = None,
        destination: str | None = None,
        eta_seconds: int | None = None,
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
        leave_mode_value: str | None = None
        if leave_mode is not None:
            raw_leave_mode = str(leave_mode).strip().lower()
            if raw_leave_mode not in {"physical", "virtual", "all"}:
                raise validation_error(
                    "leaveMode 必须是 physical、virtual 或 all"
                )
            leave_mode_value = raw_leave_mode
        scene_action_value: str | None = None
        if scene_action is not None:
            raw_scene_action = str(scene_action).strip().lower()
            if raw_scene_action not in {"leave", "end_activity"}:
                raise validation_error(
                    "sceneAction 必须是 leave 或 end_activity"
                )
            scene_action_value = raw_scene_action
        visibility_value: str | None = None
        if visibility is not None:
            raw_visibility = str(visibility).strip().lower()
            if raw_visibility not in {"open", "private"}:
                raise validation_error("visibility 必须是 open 或 private")
            visibility_value = raw_visibility
        place_scope_value: str | None = None
        if place_scope is not None:
            place_scope_value = self._validate_place_scope(place_scope)
        movement_value: str | None = None
        if movement_state is not None:
            raw_movement = str(movement_state).strip().lower()
            if raw_movement not in {"present", "en_route"}:
                raise validation_error(
                    "movementState 必须是 present 或 en_route"
                )
            movement_value = raw_movement
        destination_value = (
            _clean_field(destination, "destination", 40)
            if destination is not None and str(destination).strip()
            else None
        )
        if destination_value and movement_value is None:
            movement_value = "en_route"
        if (
            movement_value == "present"
            and location is None
            and activity is None
            and destination_value
        ):
            location = destination_value
            activity = activity or "到达"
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
            old_place_id, old_movement = self._snapshot_actor_place_tx(
                conn, row, now, None, explicit_tz=timezone
            )
            new_place_id: str | None = old_place_id
            new_movement: str = old_movement
            transition_needed = False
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
            if (
                (home_location is not None or home_activity is not None
                 or normalized_routine is not None)
                and not status_requested
                and movement_value != "en_route"
                and scene_action_value != "end_activity"
            ):
                # Routine updates sync place_id for the currently active
                # baseline without firing encounter/greeting notifications.
                self._actor_effective_place_tx(
                    conn,
                    row,
                    now,
                    None,
                    explicit_tz=timezone,
                )
                row = self._ensure_actor_row(
                    conn, actor_type, actor_id, now
                )
                new_place_id = (
                    str(row.get("place_id"))
                    if row.get("place_id")
                    else None
                )
                new_movement = str(
                    row.get("movement_state") or "present"
                )
            left_physical: str | None = None
            left_virtual: str | None = None
            ended_scene_id: str | None = None
            arrived_location_value: str | None = None
            handled_movement = False
            leave_priority = bool(
                scene_action_value == "leave"
                and movement_value != "en_route"
            )
            if leave_priority and location is not None and str(location).strip():
                requested_location = _clean_field(
                    location, "location", 40
                )
                requested_norm = _normalize_place(requested_location)
                current_norms: set[str] = set()
                if old_place_id:
                    current_norms.add(_normalize_place(old_place_id))
                    old_place_row = self._place_row_by_id(
                        conn, str(old_place_id)
                    )
                    if old_place_row is not None:
                        current_norms.add(
                            _normalize_place(
                                old_place_row.get("display_name")
                            )
                        )
                        current_norms.add(
                            _normalize_place(
                                old_place_row.get("normalized_name")
                            )
                        )
                personal_norm = _normalize_place(
                    row.get("personal_location")
                )
                if personal_norm and personal_norm != "unknown":
                    current_norms.add(personal_norm)
                if requested_norm and requested_norm not in current_norms:
                    leave_priority = False
            elif (
                leave_priority
                and place_id is not None
                and str(place_id).strip()
                and str(place_id) != str(old_place_id or "")
            ):
                leave_priority = False
            if scene_action_value == "end_activity":
                row = self._ensure_actor_row(
                    conn, actor_type, actor_id, now
                )
                ended_scene_id = self._end_physical_scene_activity_tx(
                    conn, row, now, None, events
                )
                row = self._ensure_actor_row(
                    conn, actor_type, actor_id, now
                )
                if not status_requested and movement_value != "en_route":
                    new_place_id = (
                        str(row.get("place_id"))
                        if row.get("place_id")
                        else None
                    )
                    new_movement = str(
                        row.get("movement_state") or "present"
                    )
            if movement_value == "en_route":
                handled_movement = True
                row = self._ensure_actor_row(
                    conn, actor_type, actor_id, now
                )
                if self._actor_mode_scene(conn, row, "physical") is not None:
                    left_physical = self._leave_scene_tx(
                        conn,
                        row,
                        "physical",
                        now,
                        events,
                        reason="movement_en_route",
                    )
                    row = self._ensure_actor_row(
                        conn, actor_type, actor_id, now
                    )
                self._withdraw_or_cancel_intentions_tx(
                    conn, actor_type, actor_id, "physical", now
                )
                dest_value = destination_value or (
                    _clean_field(location, "location", 40)
                    if location is not None
                    else None
                )
                actor_key = self._actor_key(actor_type, actor_id)
                dest_place = (
                    self._resolve_write_place_tx(
                        conn,
                        actor_key,
                        dest_value,
                        now,
                        place_id=place_id,
                        place_scope=place_scope_value,
                        visibility_hint=visibility_value,
                    )
                    if dest_value
                    else None
                )
                loc_value = (
                    _clean_field(location, "location", 40)
                    if location is not None
                    else (dest_value or "unknown")
                )
                act_value = (
                    _clean_field(activity, "activity", 40)
                    if activity is not None
                    else "在路上"
                )
                tier_value = str(tier or "activity").strip().lower()
                if tier_value not in TIER_DEFAULT_TTL_MINUTES:
                    raise validation_error(
                        "tier 必须是 transient、activity 或 stable"
                    )
                if ttl_minutes is None:
                    ttl_value = TIER_DEFAULT_TTL_MINUTES[tier_value]
                else:
                    ttl_value = max(
                        1,
                        min(
                            int(ttl_minutes),
                            TIER_MAX_TTL_MINUTES[tier_value],
                        ),
                    )
                expires_at = now + ttl_value * 60 * 1000
                confidence = (
                    "inferred"
                    if source_value == "fallback"
                    else "authoritative"
                )
                eta_value = self._eta_seconds_value(eta_seconds)
                en_route_arrive_at = now + eta_value * 1000
                conn.execute(
                    "UPDATE world_actors SET personal_location = ?, "
                    "personal_activity = ?, tier = ?, confidence = ?, "
                    "prev_stable_location = NULL, "
                    "prev_stable_activity = NULL, last_transition_note = '', "
                    "place_id = NULL, movement_state = 'en_route', "
                    "destination_place_id = ?, destination_location = ?, "
                    "en_route_arrive_at = ?, "
                    "transient_location = NULL, transient_activity = NULL, "
                    "transient_expires_at = NULL, updated_at = ?, "
                    "expires_at = ? WHERE actor_type = ? AND actor_id = ?",
                    (
                        loc_value,
                        act_value,
                        tier_value,
                        confidence,
                        dest_place["id"] if dest_place is not None else None,
                        dest_value or None,
                        en_route_arrive_at,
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
                    "movement_en_route",
                    summary=f"前往{dest_value or '未知目的地'}路上",
                    detail={
                        "destination": dest_value,
                        "destinationPlaceId": (
                            dest_place["id"]
                            if dest_place is not None
                            else None
                        ),
                        "etaSeconds": eta_value,
                        "enRouteArriveAt": en_route_arrive_at,
                    },
                )
                new_place_id = None
                new_movement = "en_route"
                transition_needed = True
            elif scene_action_value == "leave" and leave_priority:
                handled_movement = True
                row = self._ensure_actor_row(
                    conn, actor_type, actor_id, now
                )
                had_physical_scene = (
                    self._actor_mode_scene(conn, row, "physical")
                    is not None
                )
                transient_location = str(
                    row.get("transient_location") or ""
                ).strip()
                raw_transient_exp = row.get("transient_expires_at")
                try:
                    transient_exp = int(raw_transient_exp or 0)
                except (TypeError, ValueError):
                    transient_exp = 0
                had_effective_transient = bool(
                    transient_location
                    and transient_location.lower() != "unknown"
                    and (transient_exp <= 0 or transient_exp > now)
                )
                row_place_id = row.get("place_id")
                old_movement_value = str(
                    old_movement or row.get("movement_state") or ""
                ).strip().lower()
                already_absent = (
                    not old_place_id
                    and not row_place_id
                    and not had_physical_scene
                    and old_movement_value != "en_route"
                    and not had_effective_transient
                )
                if already_absent:
                    cleanup_needed = bool(
                        str(row.get("personal_location") or "")
                        not in {"", "unknown"}
                        or str(row.get("personal_activity") or "")
                        not in {"", "unknown"}
                        or str(row.get("tier") or "") not in {"", "unknown"}
                        or str(row.get("confidence") or "")
                        not in {"", "unknown"}
                        or row.get("place_id") is not None
                        or row.get("place_arrived_at") is not None
                        or str(row.get("movement_state") or "")
                        not in {"", "unknown"}
                        or row.get("destination_place_id") is not None
                        or row.get("destination_location") is not None
                        or row.get("en_route_arrive_at") is not None
                        or row.get("expires_at") is not None
                        or row.get("transient_location") is not None
                        or row.get("transient_activity") is not None
                        or row.get("transient_expires_at") is not None
                    )
                    if cleanup_needed:
                        conn.execute(
                            "UPDATE world_actors SET "
                            "personal_location = 'unknown', "
                            "personal_activity = 'unknown', "
                            "tier = 'unknown', confidence = 'unknown', "
                            "prev_stable_location = NULL, "
                            "prev_stable_activity = NULL, "
                            "last_transition_note = '', expires_at = NULL, "
                            "place_id = NULL, place_arrived_at = NULL, "
                            "movement_state = 'unknown', "
                            "destination_place_id = NULL, "
                            "destination_location = NULL, "
                            "en_route_arrive_at = NULL, "
                            "transient_location = NULL, "
                            "transient_activity = NULL, "
                            "transient_expires_at = NULL, updated_at = ? "
                            "WHERE actor_type = ? AND actor_id = ?",
                            (now, actor_type, actor_id),
                        )
                else:
                    if had_physical_scene:
                        left_physical = self._leave_scene_tx(
                            conn,
                            row,
                            "physical",
                            now,
                            events,
                            reason="scene_action_leave",
                        )
                        row = self._ensure_actor_row(
                            conn, actor_type, actor_id, now
                        )
                    conn.execute(
                        "UPDATE world_actors SET "
                        "personal_location = 'unknown', "
                        "personal_activity = 'unknown', "
                        "tier = 'unknown', confidence = 'unknown', "
                        "prev_stable_location = NULL, "
                        "prev_stable_activity = NULL, "
                        "last_transition_note = '', expires_at = NULL, "
                        "place_id = NULL, place_arrived_at = NULL, "
                        "movement_state = 'unknown', "
                        "destination_place_id = NULL, "
                        "destination_location = NULL, "
                        "en_route_arrive_at = NULL, "
                        "transient_location = NULL, "
                        "transient_activity = NULL, "
                        "transient_expires_at = NULL, updated_at = ? "
                        "WHERE actor_type = ? AND actor_id = ?",
                        (now, actor_type, actor_id),
                    )
                new_place_id = None
                new_movement = "unknown"
                transition_needed = not already_absent
            if status_requested and not handled_movement:
                tier_value = str(tier or "activity").strip().lower()
                if tier_value not in TIER_DEFAULT_TTL_MINUTES:
                    raise validation_error(
                        "tier 必须是 transient、activity 或 stable"
                    )
                projection = self._resolve_actor_projection(
                    conn,
                    row,
                    now,
                    None,
                    explicit_tz=timezone,
                )
                if location is not None:
                    loc_value = _clean_field(location, "location", 40)
                elif projection["personal_location"] not in (
                    "",
                    "unknown",
                ):
                    loc_value = str(projection["personal_location"])
                elif projection["location"] != "unknown":
                    loc_value = str(projection["location"])
                else:
                    raise validation_error("location 不能为空")
                if activity is not None:
                    act_value = _clean_field(
                        activity, "activity", 40
                    )
                elif projection["personal_activity"] not in (
                    "",
                    "unknown",
                ):
                    act_value = str(projection["personal_activity"])
                elif projection["activity"] != "unknown":
                    act_value = str(projection["activity"])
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
                if tier_value == "transient":
                    # Independent transient layer: never touches lower
                    # personal/scene pointers or their leases.
                    conn.execute(
                        "UPDATE world_actors SET transient_location = ?, "
                        "transient_activity = ?, transient_expires_at = ?, "
                        "en_route_arrive_at = NULL, "
                        "updated_at = ? WHERE actor_type = ? AND actor_id = ?",
                        (
                            loc_value,
                            act_value,
                            expires_at,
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
                        (
                            "fallback_update"
                            if source_value == "fallback"
                            else "solo_update"
                        ),
                        scene_id=row.get("scene_id"),
                        summary=f"{loc_value}｜{act_value}",
                        detail={
                            "tier": "transient",
                            "transient": True,
                            "ttlMinutes": ttl_value,
                            "location": loc_value,
                            "activity": act_value,
                        },
                    )
                else:
                    leave_modes = self._resolve_leave_modes_tx(
                        conn,
                        row,
                        leave_scene=leave_scene,
                        leave_mode=leave_mode_value,
                        tier=tier_value,
                    )
                    if "physical" in leave_modes:
                        row = self._ensure_actor_row(
                            conn, actor_type, actor_id, now
                        )
                        left_physical = self._leave_scene_tx(
                            conn,
                            row,
                            "physical",
                            now,
                            events,
                            reason="presence_update",
                        )
                        row = self._ensure_actor_row(
                            conn, actor_type, actor_id, now
                        )
                    if "virtual" in leave_modes:
                        row = self._ensure_actor_row(
                            conn, actor_type, actor_id, now
                        )
                        left_virtual = self._leave_scene_tx(
                            conn,
                            row,
                            "virtual",
                            now,
                            events,
                            reason="presence_update",
                        )
                        row = self._ensure_actor_row(
                            conn, actor_type, actor_id, now
                        )
                    # A new physical activity supersedes old same-mode intents.
                    self._withdraw_or_cancel_intentions_tx(
                        conn,
                        actor_type,
                        actor_id,
                        "physical",
                        now,
                    )
                    actor_key = self._actor_key(actor_type, actor_id)
                    arrival_place = self._resolve_write_place_tx(
                        conn,
                        actor_key,
                        loc_value,
                        now,
                        place_id=place_id,
                        place_scope=place_scope_value,
                        visibility_hint=visibility_value,
                    )
                    new_place_id = (
                        str(arrival_place["id"])
                        if arrival_place is not None
                        else None
                    )
                    new_movement = "present"
                    confidence = (
                        "inferred"
                        if source_value == "fallback"
                        else "authoritative"
                    )
                    conn.execute(
                        "UPDATE world_actors SET personal_location = ?, "
                        "personal_activity = ?, tier = ?, confidence = ?, "
                        "prev_stable_location = NULL, "
                        "prev_stable_activity = NULL, "
                        "last_transition_note = '', place_id = ?, "
                        "movement_state = 'present', "
                        "destination_place_id = NULL, "
                        "destination_location = NULL, "
                        "en_route_arrive_at = NULL, updated_at = ?, "
                        "expires_at = ?, transient_location = NULL, "
                        "transient_activity = NULL, "
                        "transient_expires_at = NULL "
                        "WHERE actor_type = ? AND actor_id = ?",
                        (
                            loc_value,
                            act_value,
                            tier_value,
                            confidence,
                            new_place_id,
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
                        scene_id=row.get("scene_id"),
                        summary=f"{loc_value}｜{act_value}",
                        detail={
                            "tier": tier_value,
                            "ttlMinutes": ttl_value,
                            "location": loc_value,
                            "activity": act_value,
                            "placeId": new_place_id,
                        },
                    )
                    arrived_location_value = loc_value
                    transition_needed = True
            elif (
                leave_scene is not None
                or leave_mode_value is not None
            ) and not handled_movement and scene_action_value != "end_activity":
                leave_modes = self._resolve_leave_modes_tx(
                    conn,
                    row,
                    leave_scene=leave_scene,
                    leave_mode=leave_mode_value,
                )
                if "physical" in leave_modes:
                    left_physical = self._leave_scene_tx(
                        conn,
                        row,
                        "physical",
                        now,
                        events,
                        reason="presence_update",
                    )
                    row = self._ensure_actor_row(
                        conn, actor_type, actor_id, now
                    )
                    new_place_id, new_movement = (
                        self._restore_actor_baseline_place_tx(
                            conn,
                            actor_type,
                            actor_id,
                            now,
                            None,
                            timezone,
                        )
                    )
                    row = self._ensure_actor_row(
                        conn, actor_type, actor_id, now
                    )
                    transition_needed = True
                if "virtual" in leave_modes:
                    left_virtual = self._leave_scene_tx(
                        conn,
                        row,
                        "virtual",
                        now,
                        events,
                        reason="presence_update",
                    )
                    row = self._ensure_actor_row(
                        conn, actor_type, actor_id, now
                    )
                    if actor_type == "user" and not transition_needed:
                        new_place_id = (
                            str(row.get("place_id"))
                            if row.get("place_id")
                            else new_place_id
                        )
                        transition_needed = True
            if (
                visibility_value is not None
                and not status_requested
                and movement_value != "en_route"
                and scene_action_value != "end_activity"
            ):
                current_row = self._fetch_actor(
                    conn, actor_type, actor_id
                )
                if current_row is not None:
                    phys_scene = self._actor_mode_scene(
                        conn, current_row, "physical"
                    )
                    if phys_scene is not None:
                        place = self._scene_place_tx(
                            conn, phys_scene, now
                        )
                        if place is not None:
                            conn.execute(
                                "UPDATE world_places SET visibility = ?, "
                                "owner_actor_key = CASE WHEN ? = 'private' "
                                "THEN COALESCE(owner_actor_key, ?) "
                                "ELSE owner_actor_key END, updated_at = ? "
                                "WHERE id = ?",
                                (
                                    visibility_value,
                                    visibility_value,
                                    self._actor_key(
                                        actor_type, actor_id
                                    ),
                                    now,
                                    place["id"],
                                ),
                            )
                        conn.execute(
                            "UPDATE world_scenes SET visibility = ?, "
                            "updated_at = ? WHERE id = ?",
                            (
                                visibility_value,
                                now,
                                str(phys_scene["id"]),
                            ),
                        )
            if (
                arrived_location_value is not None
                and new_place_id
                and new_movement == "present"
            ):
                self._mark_proposal_arrivals_tx(
                    conn,
                    actor_type,
                    actor_id,
                    arrived_location_value,
                    new_place_id,
                    now,
                    None,
                    events,
                )
            if transition_needed:
                self._notify_place_transition_tx(
                    conn,
                    actor_type,
                    actor_id,
                    old_place_id,
                    old_movement,
                    new_place_id,
                    new_movement,
                    now,
                    events,
                    explicit=True,
                    tz_name=timezone,
                )
            else:
                self.world_chats.reconcile_world_chats_tx(
                    conn, now, events
                )
            view = self._build_view_tx(
                conn, actor_type, actor_id, now, timezone
            )
            onsite_summary = format_onsite_summary(view)
            world_conversation_id = (
                self._active_world_conversation_id_tx(
                    conn, view.get("placeId")
                )
            )
            self.schedule_world_timers(now_ms=now)
            left_scene_id = left_physical or left_virtual
            return {
                **view,
                "view": view,
                "onsiteSummary": onsite_summary,
                "worldConversationId": world_conversation_id,
                "ok": True,
                "ignored": False,
                "leftSceneId": left_scene_id,
                "leftPhysicalSceneId": left_physical,
                "leftVirtualSceneId": left_virtual,
                "endedSceneId": ended_scene_id,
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
        accepted = []
        for key in target_keys:
            response = responses.get(key)
            if not isinstance(response, Mapping):
                continue
            if str(response.get("decision") or "").lower() != "accept":
                continue
            if response.get("arrived") is False:
                continue
            accepted.append(key)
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

    def _cancel_proposal_decision_tx(
        self,
        conn: Any,
        proposal: Mapping[str, Any],
        responder_key: str,
        proposer_key: str,
        now_ms: int,
        events: list[dict[str, Any]],
        tz_map: Mapping[Any, Any] | None,
    ) -> dict[str, Any]:
        del tz_map
        proposal_id = str(proposal["id"])
        if responder_key != proposer_key:
            raise forbidden("只有发起人可以取消提案")
        status = str(proposal.get("status") or "proposed")
        if status != "proposed":
            if status == "cancelled":
                return {
                    "ok": True,
                    "ignored": True,
                    "reason": "proposal_cancelled",
                    "proposal": self._proposal_summary(conn, proposal),
                    "scene": None,
                    "events": events,
                }
            raise ApiError(
                "CONFLICT",
                "只有未成行提案可以取消",
                409,
                {"status": status},
            )
        conn.execute(
            "UPDATE world_proposals SET status = 'cancelled', "
            "updated_at = ?, resolved_at = ? WHERE id = ?",
            (now_ms, now_ms, proposal_id),
        )
        proposal = dict(proposal)
        proposal["status"] = "cancelled"
        proposal["updated_at"] = now_ms
        proposal["resolved_at"] = now_ms
        self._insert_transition(
            conn,
            now_ms,
            str(proposal.get("proposer_type") or ""),
            str(proposal.get("proposer_id") or ""),
            "proposal_cancel",
            proposal_id=proposal_id,
            summary="发起人取消未成行提案",
            detail={
                "conversationId": proposal.get("conversation_id"),
                "mode": proposal.get("mode"),
                "location": proposal.get("location"),
                "activity": proposal.get("activity"),
            },
        )
        targets = [
            str(item)
            for item in _parse_json_list(proposal.get("targets_json"))
        ]
        invited_bots = [
            self._parse_actor_key(key)[1]
            for key in targets
            if key.startswith("bot:") and key != proposer_key
        ]
        invited_bots = [item for item in invited_bots if item]
        online_ids = self._online_bot_ids_for_world()
        recipients = [
            bot_id
            for bot_id in invited_bots
            if online_ids is None or bot_id in online_ids
        ]
        if recipients:
            events.append(
                self._make_event(
                    "world.proposal.resolved",
                    recipients,
                    proposalId=proposal_id,
                    status="cancelled",
                    reason="cancelled_by_proposer",
                    conversationId=str(
                        proposal.get("conversation_id") or ""
                    ),
                    mode=str(proposal.get("mode") or "physical"),
                    location=str(proposal.get("location") or ""),
                    activity=str(proposal.get("activity") or ""),
                    notes=[],
                )
            )
        return {
            "ok": True,
            "proposal": self._proposal_summary(conn, proposal),
            "scene": None,
            "events": events,
        }

    def _withdraw_proposal_decision_tx(
        self,
        conn: Any,
        proposal: Mapping[str, Any],
        responder_key: str,
        proposer_key: str,
        now_ms: int,
        tz_map: Mapping[Any, Any] | None,
        events: list[dict[str, Any]],
    ) -> dict[str, Any]:
        proposal_id = str(proposal["id"])
        proposal = dict(proposal)
        status = str(proposal.get("status") or "proposed")
        if responder_key == proposer_key:
            raise validation_error("发起人请使用 cancel 取消提案")
        responses = _parse_json_obj(proposal.get("responses_json"))
        previous = responses.get(responder_key)
        if not isinstance(previous, Mapping) or str(
            previous.get("decision") or ""
        ).lower() != "accept":
            raise validation_error("只有已接受的参与者可以撤回")
        if status == "proposed":
            responses.pop(responder_key, None)
            conn.execute(
                "UPDATE world_proposals SET responses_json = ?, "
                "updated_at = ? WHERE id = ?",
                (_json_dump(responses), now_ms, proposal_id),
            )
            proposal["responses_json"] = _json_dump(responses)
            proposal["updated_at"] = now_ms
            self._insert_transition(
                conn,
                now_ms,
                *self._parse_actor_key(responder_key),
                "proposal_withdraw",
                proposal_id=proposal_id,
                summary="参与者撤回同意，移除其 accept",
                detail={
                    "conversationId": proposal.get("conversation_id"),
                    "mode": proposal.get("mode"),
                },
            )
            return {
                "ok": True,
                "proposal": self._proposal_summary(conn, proposal),
                "scene": None,
                "events": events,
            }
        if status == "committed":
            actor_type, actor_id = self._parse_actor_key(responder_key)
            scene_id = str(proposal.get("committed_scene_id") or "")
            scene_row = (
                conn.execute(
                    "SELECT * FROM world_scenes WHERE id = ?",
                    (scene_id,),
                ).fetchone()
                if scene_id
                else None
            )
            scene = dict(scene_row) if scene_row is not None else None
            if scene is not None and str(scene.get("status") or "") == "active":
                actor_row = self._fetch_actor(conn, actor_type, actor_id)
                if actor_row is not None:
                    mode = str(scene.get("mode") or "physical")
                    pointer_col = self._pointer_column(mode)
                    if str(actor_row.get(pointer_col) or "") == scene_id:
                        old_place_id, old_movement = (
                            self._snapshot_actor_place_tx(
                                conn, actor_row, now_ms, tz_map
                            )
                        )
                        self._leave_scene_tx(
                            conn,
                            actor_row,
                            mode,
                            now_ms,
                            events,
                            reason="proposal_withdraw",
                        )
                        if mode == "physical":
                            new_place_id, new_movement = (
                                self._restore_actor_baseline_place_tx(
                                    conn,
                                    actor_type,
                                    actor_id,
                                    now_ms,
                                    tz_map,
                                )
                            )
                            self._notify_place_transition_tx(
                                conn,
                                actor_type,
                                actor_id,
                                old_place_id,
                                old_movement,
                                new_place_id,
                                new_movement,
                                now_ms,
                                events,
                                explicit=True,
                                tz_map=tz_map,
                            )
                        elif actor_type == "user":
                            self._emit_place_user_view_events_tx(
                                conn,
                                None,
                                now_ms,
                                events,
                                extra_user_ids=[actor_id],
                                tz_map=tz_map,
                            )
            responses[responder_key] = {
                "decision": "withdraw",
                "note": str(previous.get("note") or ""),
                "at": now_ms,
            }
            conn.execute(
                "UPDATE world_proposals SET responses_json = ?, "
                "updated_at = ? WHERE id = ?",
                (_json_dump(responses), now_ms, proposal_id),
            )
            proposal["responses_json"] = _json_dump(responses)
            proposal["updated_at"] = now_ms
            self._insert_transition(
                conn,
                now_ms,
                actor_type,
                actor_id,
                "proposal_withdraw",
                scene_id=scene_id or None,
                proposal_id=proposal_id,
                summary="参与者撤回意愿并离场，提案其余成员继续",
                detail={
                    "mode": str(scene.get("mode") or "physical")
                    if scene
                    else None,
                },
            )
            refreshed_scene_row = (
                conn.execute(
                    "SELECT * FROM world_scenes WHERE id = ?",
                    (scene_id,),
                ).fetchone()
                if scene_id
                else None
            )
            refreshed_scene = (
                dict(refreshed_scene_row)
                if refreshed_scene_row is not None
                else None
            )
            return {
                "ok": True,
                "proposal": self._proposal_summary(
                    conn, proposal
                ),
                "scene": (
                    self._scene_view(conn, refreshed_scene)
                    if refreshed_scene is not None
                    and str(refreshed_scene.get("status") or "")
                    == "active"
                    else None
                ),
                "events": events,
            }
        if status == "cancelled":
            return {
                "ok": True,
                "ignored": True,
                "reason": "proposal_cancelled",
                "proposal": self._proposal_summary(conn, proposal),
                "scene": None,
                "events": events,
            }
        raise ApiError(
            "CONFLICT",
            "提案已结束，无法撤回",
            409,
            {"status": status},
        )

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
        mode = str(proposal.get("mode") or "physical")
        proposal_created_at = int(proposal.get("created_at") or now_ms)
        accepted_target_keys = [
            key
            for key in targets
            if key != proposer_key
            and isinstance(responses.get(key), Mapping)
            and str(
                (responses.get(key) or {}).get("decision") or ""
            ).lower()
            == "accept"
            and (responses.get(key) or {}).get("arrived") is not False
        ]
        participant_keys: list[str] = []
        seen: set[str] = set()

        def add_participant_key(key: str) -> None:
            if not key or key in seen:
                return
            actor_type, actor_id = self._parse_actor_key(key)
            if actor_type not in {"user", "bot"} or not actor_id:
                return
            seen.add(key)
            participant_keys.append(key)

        # If the proposer has already moved into a newer same-mode scene,
        # never drag them back into this stale activity.
        proposer_stale = False
        proposer_actor = self._fetch_actor(
            conn, proposer_type, proposer_id
        )
        if proposer_actor is not None:
            pointer_col = self._pointer_column(mode)
            newer_scene = self._active_scene_row(
                conn, proposer_actor.get(pointer_col)
            )
            if (
                newer_scene is not None
                and int(newer_scene.get("created_at") or 0)
                > proposal_created_at
            ):
                proposer_stale = True
        if not proposer_stale:
            add_participant_key(proposer_key)
        for key in accepted_target_keys:
            add_participant_key(key)
        if len(participant_keys) < 2:
            conn.execute(
                "UPDATE world_proposals SET status = 'cancelled', "
                "committed_scene_id = NULL, updated_at = ?, resolved_at = ? "
                "WHERE id = ? AND status = 'proposed'",
                (now_ms, now_ms, proposal_id),
            )
            self._insert_transition(
                conn,
                now_ms,
                proposer_type,
                proposer_id,
                "proposal_cancel",
                proposal_id=proposal_id,
                summary=(
                    "发起人已切入更新场景且有效同意人数不足，取消旧提案"
                    if proposer_stale
                    else "有效参与人数不足，取消提案"
                ),
                detail={
                    "proposerStale": proposer_stale,
                    "acceptedParticipants": participant_keys,
                },
            )
            updated_row = conn.execute(
                "SELECT * FROM world_proposals WHERE id = ?",
                (proposal_id,),
            ).fetchone()
            assert updated_row is not None
            return dict(updated_row), None
        participants = [
            self._parse_actor_key(key) for key in participant_keys
        ]
        scene_id = f"ws_{uuid.uuid4().hex[:16]}"
        expires_at = now_ms + max(
            1, int(proposal.get("ttl_minutes") or 20)
        ) * 60 * 1000
        scene_place_id: str | None = None
        scene_visibility = "open"
        if mode == "physical":
            scene_place = self._resolve_write_place_tx(
                conn,
                proposer_key,
                proposal.get("location"),
                now_ms,
                place_id=(
                    str(proposal.get("place_id") or "").strip()
                    or None
                ),
                place_scope=proposal.get("place_scope"),
            )
            if scene_place is not None:
                scene_place_id = str(scene_place["id"])
                scene_visibility = str(
                    scene_place.get("visibility") or "open"
                )
        conn.execute(
            "INSERT INTO world_scenes("
            "id, mode, location, activity, tier, status, conversation_id, "
            "trigger_message_id, place_id, visibility, created_by_type, "
            "created_by_id, version, created_at, updated_at, expires_at"
            ") VALUES (?, ?, ?, ?, 'activity', 'active', ?, ?, ?, ?, ?, ?, "
            "1, ?, ?, ?)",
            (
                scene_id,
                mode,
                str(proposal.get("location") or ""),
                str(proposal.get("activity") or ""),
                str(proposal.get("conversation_id") or ""),
                proposal.get("trigger_message_id"),
                scene_place_id,
                scene_visibility,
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
                exclude_proposal_id=proposal_id,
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
                    mode=mode,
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
        place_id: str | None = None,
        place_scope: str | None = None,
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
        proposal_place_id = (
            str(place_id or "").strip() or None
        )
        proposal_place_scope = (
            self._validate_place_scope(place_scope)
            if place_scope is not None
            else None
        )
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
            cleanup_keys = [self._actor_key("bot", str(caller_bot["id"]))]
            if proposer_is_user:
                user_key = self._actor_key("user", proposer_id)
                if user_key not in cleanup_keys:
                    cleanup_keys.append(user_key)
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
                if not _coalesce_activity_location_match(
                    loc_value,
                    act_value,
                    candidate.get("location"),
                    candidate.get("activity"),
                ):
                    continue
                try:
                    if int(candidate.get("expires_at") or 0) <= now:
                        continue
                except (TypeError, ValueError):
                    continue
                caller_actor_key = self._actor_key(
                    "bot", str(caller_bot["id"])
                )
                existing_cand_responses = _parse_json_obj(
                    candidate.get("responses_json")
                )
                existing_cand_decision = str(
                    (
                        existing_cand_responses.get(caller_actor_key)
                        or existing_cand_responses.get(proposer_key)
                        or {}
                    ).get("decision")
                    or ""
                ).lower()
                if existing_cand_decision in {
                    "decline",
                    "declined",
                    "withdraw",
                    "withdrawn",
                    "cancel",
                    "cancelled",
                }:
                    continue
                for cleanup_key in cleanup_keys:
                    cleanup_type, cleanup_id = self._parse_actor_key(
                        cleanup_key
                    )
                    if cleanup_type in {"user", "bot"} and cleanup_id:
                        self._withdraw_or_cancel_intentions_tx(
                            conn,
                            cleanup_type,
                            cleanup_id,
                            mode_value,
                            now,
                            exclude_proposal_id=str(candidate["id"]),
                        )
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
                merged_place_id = (
                    candidate.get("place_id") or proposal_place_id
                )
                merged_place_scope = (
                    candidate.get("place_scope") or proposal_place_scope
                )
                conn.execute(
                    "UPDATE world_proposals SET targets_json = ?, "
                    "responses_json = ?, place_id = ?, place_scope = ?, "
                    "updated_at = ? WHERE id = ?",
                    (
                        _json_dump(cand_targets),
                        _json_dump(cand_responses),
                        merged_place_id,
                        merged_place_scope,
                        now,
                        candidate["id"],
                    ),
                )
                candidate["targets_json"] = _json_dump(cand_targets)
                candidate["responses_json"] = _json_dump(cand_responses)
                candidate["place_id"] = merged_place_id
                candidate["place_scope"] = merged_place_scope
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
                if not _coalesce_activity_location_match(
                    loc_value,
                    act_value,
                    scene_candidate.get("location"),
                    scene_candidate.get("activity"),
                ):
                    continue
                committed_prop_row = conn.execute(
                    "SELECT * FROM world_proposals "
                    "WHERE committed_scene_id = ? AND status = 'committed' "
                    "ORDER BY updated_at DESC, id DESC LIMIT 1",
                    (str(scene_candidate["id"]),),
                ).fetchone()
                committed_prop = (
                    dict(committed_prop_row)
                    if committed_prop_row is not None
                    else None
                )
                allowed_join, _join_reason = can_join_scene(
                    self._actor_key("bot", str(caller_bot["id"])),
                    scene_candidate,
                    committed_prop,
                    now,
                )
                if not allowed_join:
                    continue
                for cleanup_key in cleanup_keys:
                    cleanup_type, cleanup_id = self._parse_actor_key(
                        cleanup_key
                    )
                    if cleanup_type in {"user", "bot"} and cleanup_id:
                        self._withdraw_or_cancel_intentions_tx(
                            conn,
                            cleanup_type,
                            cleanup_id,
                            mode_value,
                            now,
                        )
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
            for cleanup_key in cleanup_keys:
                cleanup_type, cleanup_id = self._parse_actor_key(
                    cleanup_key
                )
                if cleanup_type in {"user", "bot"} and cleanup_id:
                    self._withdraw_or_cancel_intentions_tx(
                        conn,
                        cleanup_type,
                        cleanup_id,
                        mode_value,
                        now,
                    )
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
                "location, place_id, place_scope, activity, ttl_minutes, "
                "join_policy, status, targets_json, responses_json, "
                "committed_scene_id, created_at, updated_at, expires_at, "
                "resolved_at"
                ") VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, "
                "'proposed', ?, ?, NULL, ?, ?, ?, NULL)",
                (
                    proposal_id,
                    conv_id,
                    trigger,
                    proposer_type,
                    proposer_id,
                    mode_value,
                    loc_value,
                    proposal_place_id,
                    proposal_place_scope,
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

    def _set_proposal_accept_en_route_tx(
        self,
        conn: Any,
        actor_type: str,
        actor_id: str,
        proposal: Mapping[str, Any],
        now_ms: int,
        tz_map: Mapping[Any, Any] | None,
        events: list[dict[str, Any]],
        eta_seconds: int | None = None,
    ) -> None:
        row = self._ensure_actor_row(conn, actor_type, actor_id, now_ms)
        old_place_id, old_movement = self._snapshot_actor_place_tx(
            conn, row, now_ms, tz_map
        )
        if self._actor_mode_scene(conn, row, "physical") is not None:
            left = self._leave_scene_tx(
                conn,
                row,
                "physical",
                now_ms,
                events,
                reason="proposal_accept_en_route",
            )
            _ = left
            row = self._ensure_actor_row(
                conn, actor_type, actor_id, now_ms
            )
        self._withdraw_or_cancel_intentions_tx(
            conn,
            actor_type,
            actor_id,
            "physical",
            now_ms,
            exclude_proposal_id=str(proposal.get("id") or ""),
        )
        actor_key = self._actor_key(actor_type, actor_id)
        location = str(proposal.get("location") or "").strip()
        dest_place = (
            self._resolve_write_place_tx(
                conn,
                actor_key,
                location,
                now_ms,
                place_id=(
                    str(proposal.get("place_id") or "").strip() or None
                ),
                place_scope=proposal.get("place_scope"),
            )
            if location
            else None
        )
        try:
            ttl_minutes = max(
                1, int(proposal.get("ttl_minutes") or 90)
            )
        except (TypeError, ValueError):
            ttl_minutes = 90
        expires_at = now_ms + ttl_minutes * 60 * 1000
        loc_value = location or "unknown"
        eta_value = self._eta_seconds_value(eta_seconds)
        en_route_arrive_at = now_ms + eta_value * 1000
        conn.execute(
            "UPDATE world_actors SET personal_location = ?, "
            "personal_activity = '在路上', tier = 'activity', "
            "confidence = 'authoritative', prev_stable_location = NULL, "
            "prev_stable_activity = NULL, last_transition_note = '', "
            "place_id = NULL, movement_state = 'en_route', "
            "destination_place_id = ?, destination_location = ?, "
            "en_route_arrive_at = ?, "
            "transient_location = NULL, transient_activity = NULL, "
            "transient_expires_at = NULL, updated_at = ?, expires_at = ? "
            "WHERE actor_type = ? AND actor_id = ?",
            (
                loc_value,
                dest_place["id"] if dest_place is not None else None,
                location or None,
                en_route_arrive_at,
                now_ms,
                expires_at,
                actor_type,
                actor_id,
            ),
        )
        self._insert_transition(
            conn,
            now_ms,
            actor_type,
            actor_id,
            "movement_en_route",
            proposal_id=str(proposal.get("id") or ""),
            summary=f"答应赴约，前往{location or '目的地'}路上",
            detail={
                "destination": location,
                "destinationPlaceId": (
                    dest_place["id"] if dest_place is not None else None
                ),
                "arrived": False,
                "etaSeconds": eta_value,
                "enRouteArriveAt": en_route_arrive_at,
            },
        )
        self._notify_place_transition_tx(
            conn,
            actor_type,
            actor_id,
            old_place_id,
            old_movement,
            None,
            "en_route",
            now_ms,
            events,
            explicit=True,
            tz_map=tz_map,
        )
        self.schedule_world_timers(now_ms=now_ms)

    def _mark_proposal_arrivals_tx(
        self,
        conn: Any,
        actor_type: str,
        actor_id: str,
        location: str | None,
        new_place_id: str | None,
        now_ms: int,
        tz_map: Mapping[Any, Any] | None,
        events: list[dict[str, Any]],
    ) -> None:
        actor_key = self._actor_key(actor_type, actor_id)
        rows = conn.execute(
            "SELECT * FROM world_proposals WHERE status IN "
            "('proposed', 'committed') ORDER BY created_at ASC, id ASC"
        ).fetchall()
        arrived_loc = normalize_location_name(location or "")
        for raw in rows:
            proposal = dict(raw)
            targets = [
                str(item)
                for item in _parse_json_list(
                    proposal.get("targets_json")
                )
            ]
            if actor_key not in targets:
                continue
            responses = _parse_json_obj(
                proposal.get("responses_json")
            )
            response = responses.get(actor_key)
            if not isinstance(response, Mapping):
                continue
            if str(response.get("decision") or "").lower() != "accept":
                continue
            if response.get("arrived") is not False:
                continue
            proposal_loc = normalize_location_name(
                proposal.get("location") or ""
            )
            proposal_place_id = str(
                proposal.get("place_id") or ""
            ).strip()
            matches_location = bool(
                arrived_loc and proposal_loc and arrived_loc == proposal_loc
            )
            matches_place = bool(
                proposal_place_id
                and new_place_id
                and str(new_place_id) == proposal_place_id
            )
            if not (matches_location or matches_place):
                continue
            response = dict(response)
            response["arrived"] = True
            response["arrivedAt"] = int(now_ms)
            responses[actor_key] = response
            proposal["responses_json"] = _json_dump(responses)
            proposal["updated_at"] = int(now_ms)
            conn.execute(
                "UPDATE world_proposals SET responses_json = ?, "
                "updated_at = ? WHERE id = ?",
                (
                    _json_dump(responses),
                    int(now_ms),
                    str(proposal["id"]),
                ),
            )
            status = str(proposal.get("status") or "proposed")
            if status == "committed":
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
                if scene_row is not None and str(
                    scene_row["status"] or ""
                ) == "active":
                    self._join_actor_to_scene_tx(
                        conn,
                        actor_type,
                        actor_id,
                        dict(scene_row),
                        now_ms,
                        tz_map,
                        events,
                        exclude_proposal_id=str(proposal["id"]),
                    )
            elif status == "proposed" and self._proposal_commit_ready(
                proposal
            ):
                self._commit_proposal_tx(
                    conn,
                    proposal,
                    now_ms,
                    tz_map,
                    events,
                )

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
        arrived: bool = True,
        eta_seconds: int | None = None,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        now = self._now(now_ms)
        arrived_value = (
            arrived
            if isinstance(arrived, bool)
            else str(arrived).strip().lower()
            not in {"false", "0", "no", "off"}
        )
        proposal_key = str(proposal_id or "").strip()
        if not proposal_key:
            raise validation_error("proposalId 不能为空")
        decision_value = str(decision or "").strip().lower()
        if decision_value not in {"accept", "decline", "cancel", "withdraw"}:
            raise validation_error(
                "decision 必须是 accept、decline、cancel 或 withdraw"
            )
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
            if status == "cancelled":
                return {
                    "ok": True,
                    "ignored": True,
                    "reason": "proposal_cancelled",
                    "proposal": self._proposal_summary(
                        conn, proposal
                    ),
                    "scene": None,
                    "events": events,
                }
            if status in {"expired", "rejected"}:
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
                if responder_key not in targets and not (
                    decision_value == "cancel"
                    and responder_key == proposer_key
                ):
                    raise forbidden("该用户不是提案目标")
            else:
                responder_key = caller_bot_key
                if (
                    responder_key != proposer_key
                    and responder_key not in targets
                ):
                    raise forbidden("调用者不属于该提案参与者")
            if decision_value == "cancel":
                return self._cancel_proposal_decision_tx(
                    conn,
                    proposal,
                    responder_key,
                    proposer_key,
                    now,
                    events,
                    tz_map,
                )
            if decision_value == "withdraw":
                return self._withdraw_proposal_decision_tx(
                    conn,
                    proposal,
                    responder_key,
                    proposer_key,
                    now,
                    tz_map,
                    events,
                )
            existing_response = responses.get(responder_key)
            existing_decision = str(
                (
                    existing_response
                    if isinstance(existing_response, Mapping)
                    else {}
                ).get("decision")
                or ""
            ).lower()
            if decision_value == "accept" and existing_decision in {
                "decline",
                "declined",
                "withdraw",
                "withdrawn",
                "cancel",
                "cancelled",
            }:
                return {
                    "ok": True,
                    "ignored": True,
                    "reason": (
                        "actor_withdrew"
                        if existing_decision in {"withdraw", "withdrawn"}
                        else "actor_declined"
                    ),
                    "proposal": self._proposal_summary(conn, proposal),
                    "scene": None,
                    "events": events,
                }
            if decision_value == "accept" and status == "committed":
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
                check_scene = (
                    dict(scene_row) if scene_row is not None else None
                )
                allowed_join, join_reason = can_join_scene(
                    responder_key, check_scene, proposal, now
                )
                if not allowed_join:
                    return {
                        "ok": True,
                        "ignored": True,
                        "reason": join_reason,
                        "proposal": self._proposal_summary(
                            conn, proposal
                        ),
                        "scene": None,
                        "events": events,
                    }
            response_record: dict[str, Any] = {
                "decision": decision_value,
                "note": note_value,
                "at": now,
            }
            if decision_value == "accept":
                response_record["arrived"] = bool(arrived_value)
            responses[responder_key] = response_record
            conn.execute(
                "UPDATE world_proposals SET responses_json = ?, "
                "updated_at = ? WHERE id = ?",
                (_json_dump(responses), now, proposal_key),
            )
            proposal["responses_json"] = _json_dump(responses)
            proposal["updated_at"] = now
            if decision_value == "accept" and not arrived_value:
                actor_type, actor_id = self._parse_actor_key(
                    responder_key
                )
                self._set_proposal_accept_en_route_tx(
                    conn,
                    actor_type,
                    actor_id,
                    proposal,
                    now,
                    tz_map,
                    events,
                    eta_seconds=eta_seconds,
                )
                proposal_row_after = conn.execute(
                    "SELECT * FROM world_proposals WHERE id = ?",
                    (proposal_key,),
                ).fetchone()
                assert proposal_row_after is not None
                return {
                    "ok": True,
                    "arrived": False,
                    "proposal": self._proposal_summary(
                        conn, dict(proposal_row_after)
                    ),
                    "scene": None,
                    "events": events,
                }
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
                                exclude_proposal_id=proposal_key,
                            )
                            self.world_chats.reconcile_world_chats_tx(
                                conn, now, events
                            )
                            if (
                                str(scene.get("mode") or "physical")
                                == "physical"
                            ):
                                scene_place = self._scene_place_tx(
                                    conn, scene, now
                                )
                                if scene_place is not None:
                                    updated_view_users: set[str] = set()
                                    for raw_event in events:
                                        if not isinstance(raw_event, Mapping):
                                            continue
                                        if str(
                                            raw_event.get("type") or ""
                                        ) != "world.view.updated":
                                            continue
                                        for uid in (
                                            raw_event.get("userIds")
                                            or raw_event.get("recipientUserIds")
                                            or []
                                        ):
                                            updated_view_users.add(str(uid))
                                    for item in self._actors_at_place_tx(
                                        conn,
                                        str(scene_place["id"]),
                                        now,
                                        tz_map,
                                    ):
                                        if item["actorType"] != "user":
                                            continue
                                        uid = str(item["actorId"])
                                        if uid in updated_view_users:
                                            continue
                                        self._append_user_view_event_tx(
                                            conn,
                                            uid,
                                            now,
                                            events,
                                            tz_name=None,
                                            tz_map=tz_map,
                                        )
                                        updated_view_users.add(uid)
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
    # User presence (inferred note + direct user API)
    # ------------------------------------------------------------------
    def _apply_user_presence_state_tx(
        self,
        conn: Any,
        user_id: str,
        *,
        presence_action: str,
        location: str,
        activity: str,
        destination: str | None,
        ttl_value: int,
        now: int,
        confidence: str,
        source_value: str,
        timezone: str | None,
        events: list[dict[str, Any]],
        place_id: str | None = None,
        place_scope: str | None = None,
        eta_seconds: int | None = None,
    ) -> dict[str, Any]:
        now_dt = int(now)
        actor_type = "user"
        row = self._ensure_actor_row(conn, actor_type, user_id, now_dt)
        actor_key = self._actor_key(actor_type, user_id)
        old_place_id, old_movement = self._snapshot_actor_place_tx(
            conn, row, now_dt, None, explicit_tz=timezone
        )
        new_place_id: str | None = None
        new_movement = "present"
        expires_at = now_dt + ttl_value * 60 * 1000
        user_place_scope = (
            self._validate_place_scope(place_scope)
            if place_scope is not None
            else None
        )
        if presence_action == "present":
            arrival_place = self._resolve_write_place_tx(
                conn,
                actor_key,
                location,
                now_dt,
                place_id=place_id,
                place_scope=user_place_scope,
            )
            new_place_id = (
                str(arrival_place["id"])
                if arrival_place is not None
                else None
            )
            physical_scene = self._actor_mode_scene(
                conn, row, "physical"
            )
            if physical_scene is not None:
                scene_place = self._scene_place_tx(
                    conn, physical_scene, now_dt
                )
                if (
                    scene_place is None
                    or str(scene_place.get("id") or "") != str(
                        new_place_id or ""
                    )
                ):
                    self._leave_scene_tx(
                        conn,
                        row,
                        "physical",
                        now_dt,
                        events,
                        reason="user_presence_move",
                    )
                    row = self._ensure_actor_row(
                        conn, actor_type, user_id, now_dt
                    )
            self._withdraw_or_cancel_intentions_tx(
                conn, actor_type, user_id, "physical", now_dt
            )
            conn.execute(
                "UPDATE world_actors SET personal_location = ?, "
                "personal_activity = ?, tier = 'activity', "
                "confidence = ?, prev_stable_location = NULL, "
                "prev_stable_activity = NULL, last_transition_note = '', "
                "place_id = ?, movement_state = 'present', "
                "destination_place_id = NULL, destination_location = NULL, "
                "en_route_arrive_at = NULL, "
                "transient_location = NULL, transient_activity = NULL, "
                "transient_expires_at = NULL, updated_at = ?, expires_at = ? "
                "WHERE actor_type = 'user' AND actor_id = ?",
                (
                    location,
                    activity,
                    confidence,
                    new_place_id,
                    now_dt,
                    expires_at,
                    user_id,
                ),
            )
            self._insert_transition(
                conn,
                now_dt,
                actor_type,
                user_id,
                (
                    "fallback_update"
                    if source_value == "fallback"
                    else "solo_update"
                ),
                scene_id=row.get("scene_id"),
                summary=f"用户近况：{location}｜{activity}",
                detail={
                    "kind": "user_presence_present",
                    "location": location,
                    "activity": activity,
                    "ttlMinutes": ttl_value,
                    "placeId": new_place_id,
                },
            )
            new_movement = "present"
        elif presence_action == "depart":
            physical_scene = self._actor_mode_scene(
                conn, row, "physical"
            )
            if physical_scene is not None:
                self._leave_scene_tx(
                    conn,
                    row,
                    "physical",
                    now_dt,
                    events,
                    reason="user_presence_depart",
                )
                row = self._ensure_actor_row(
                    conn, actor_type, user_id, now_dt
                )
            self._withdraw_or_cancel_intentions_tx(
                conn, actor_type, user_id, "physical", now_dt
            )
            dest_text = str(destination or "").strip() or location
            dest_place = (
                self._resolve_write_place_tx(
                    conn,
                    actor_key,
                    dest_text,
                    now_dt,
                    place_id=place_id,
                    place_scope=user_place_scope,
                )
                if dest_text
                else None
            )
            stored_location = location or dest_text or "unknown"
            stored_activity = activity or "在路上"
            eta_value = self._eta_seconds_value(eta_seconds)
            en_route_arrive_at = now_dt + eta_value * 1000
            conn.execute(
                "UPDATE world_actors SET personal_location = ?, "
                "personal_activity = ?, tier = 'activity', "
                "confidence = ?, prev_stable_location = NULL, "
                "prev_stable_activity = NULL, last_transition_note = '', "
                "place_id = NULL, movement_state = 'en_route', "
                "destination_place_id = ?, destination_location = ?, "
                "en_route_arrive_at = ?, "
                "transient_location = NULL, transient_activity = NULL, "
                "transient_expires_at = NULL, updated_at = ?, expires_at = ? "
                "WHERE actor_type = 'user' AND actor_id = ?",
                (
                    stored_location,
                    stored_activity,
                    confidence,
                    dest_place["id"] if dest_place is not None else None,
                    dest_text or None,
                    en_route_arrive_at,
                    now_dt,
                    expires_at,
                    user_id,
                ),
            )
            self._insert_transition(
                conn,
                now_dt,
                actor_type,
                user_id,
                (
                    "fallback_update"
                    if source_value == "fallback"
                    else "solo_update"
                ),
                scene_id=None,
                summary=f"用户在前往{dest_text or '未知目的地'}路上",
                detail={
                    "kind": "user_presence_depart",
                    "destination": dest_text or None,
                    "destinationPlaceId": (
                        dest_place["id"]
                        if dest_place is not None
                        else None
                    ),
                    "etaSeconds": eta_value,
                    "enRouteArriveAt": en_route_arrive_at,
                },
            )
            new_place_id = None
            new_movement = "en_route"
        else:  # leave
            physical_scene = self._actor_mode_scene(
                conn, row, "physical"
            )
            if physical_scene is not None:
                self._leave_scene_tx(
                    conn,
                    row,
                    "physical",
                    now_dt,
                    events,
                    reason="user_presence_leave",
                )
                row = self._ensure_actor_row(
                    conn, actor_type, user_id, now_dt
                )
            self._withdraw_or_cancel_intentions_tx(
                conn, actor_type, user_id, "physical", now_dt
            )
            conn.execute(
                "UPDATE world_actors SET personal_location = 'unknown', "
                "personal_activity = 'unknown', tier = 'unknown', "
                "confidence = 'unknown', prev_stable_location = NULL, "
                "prev_stable_activity = NULL, last_transition_note = '', "
                "place_id = NULL, movement_state = 'unknown', "
                "destination_place_id = NULL, destination_location = NULL, "
                "en_route_arrive_at = NULL, "
                "transient_location = NULL, transient_activity = NULL, "
                "transient_expires_at = NULL, updated_at = ?, "
                "expires_at = NULL WHERE actor_type = 'user' "
                "AND actor_id = ?",
                (now_dt, user_id),
            )
            self._insert_transition(
                conn,
                now_dt,
                actor_type,
                user_id,
                (
                    "fallback_update"
                    if source_value == "fallback"
                    else "solo_update"
                ),
                scene_id=None,
                summary="用户离开当前地点，去向未知",
                detail={"kind": "user_presence_leave"},
            )
            new_place_id = None
            new_movement = "unknown"
        if (
            presence_action == "present"
            and new_place_id
            and new_movement == "present"
        ):
            self._mark_proposal_arrivals_tx(
                conn,
                actor_type,
                user_id,
                location,
                new_place_id,
                now_dt,
                None,
                events,
            )
        self._notify_place_transition_tx(
            conn,
            actor_type,
            user_id,
            old_place_id,
            old_movement,
            new_place_id,
            new_movement,
            now_dt,
            events,
            explicit=True,
            tz_name=timezone,
        )
        updated = self._fetch_actor(conn, actor_type, user_id)
        assert updated is not None
        self.schedule_world_timers(now_ms=now_dt)
        return {
            "actorType": actor_type,
            "actorId": user_id,
            "location": str(updated.get("personal_location") or "unknown"),
            "activity": str(updated.get("personal_activity") or "unknown"),
            "expiresAt": updated.get("expires_at"),
            "updatedAt": now_dt,
            "placeId": updated.get("place_id"),
            "movementState": str(
                updated.get("movement_state") or "present"
            ),
            "destinationLocation": (
                str(updated.get("destination_location") or "") or None
            ),
        }

    def update_user_presence_api(
        self,
        user_id: str,
        *,
        action: str = "present",
        location: str | None = None,
        activity: str | None = None,
        destination: str | None = None,
        eta_seconds: int | None = None,
        ttl_minutes: int | None = None,
        timezone: str | None = None,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        now = self._now(now_ms)
        uid = str(user_id or "").strip()
        if not uid:
            raise validation_error("缺少用户身份")
        action_value = str(action or "").strip().lower()
        if action_value not in {"present", "depart", "leave"}:
            raise validation_error("action 必须是 present、depart 或 leave")
        if ttl_minutes is None:
            ttl_value = USER_NOTE_DEFAULT_TTL_MINUTES
        else:
            ttl_value = max(1, min(480, int(ttl_minutes)))
        with self.db._db_lock, self.db.conn:
            conn = self.db.conn
            events = self._materialize_tx(conn, now)
            user = self._resolve_user_actor(conn, uid, "")
            target_user_id = str(user["id"])
            loc_value = ""
            act_value = ""
            dest_value: str | None = None
            if action_value == "present":
                if location is None or not str(location).strip():
                    raise validation_error("location 不能为空")
                loc_value = _clean_field(location, "location", 40)
                act_value = (
                    _clean_field(activity, "activity", 40)
                    if activity is not None and str(activity).strip()
                    else "在场"
                )
            elif action_value == "depart":
                dest_raw = (
                    destination
                    if destination is not None
                    and str(destination).strip()
                    else location
                )
                dest_value = (
                    _clean_field(dest_raw, "destination", 40)
                    if dest_raw is not None and str(dest_raw).strip()
                    else None
                )
                loc_value = (
                    _clean_field(location, "location", 40)
                    if location is not None and str(location).strip()
                    else (dest_value or "")
                )
                act_value = (
                    _clean_field(activity, "activity", 40)
                    if activity is not None and str(activity).strip()
                    else "在路上"
                )
            result = self._apply_user_presence_state_tx(
                conn,
                target_user_id,
                presence_action=action_value,
                location=loc_value,
                activity=act_value,
                destination=dest_value,
                ttl_value=ttl_value,
                now=now,
                confidence="authoritative",
                source_value="tool",
                timezone=timezone,
                events=events,
                eta_seconds=eta_seconds,
            )
            view = self._build_user_view_payload_tx(
                conn, target_user_id, now, timezone
            )
            return {
                **view,
                "ok": True,
                "events": events,
                **{
                    key: value
                    for key, value in result.items()
                    if key in {"placeId", "movementState", "destinationLocation"}
                },
            }

    def note_user_presence(
        self,
        caller_bot_id: str,
        *,
        user_id: str = "",
        conversation_id: str = "",
        location: str = "",
        activity: str = "",
        ttl_minutes: int | None = None,
        source_message_id: str | None = None,
        source_message_ts: int | None = None,
        if_not_updated_since: int | None = None,
        source: str = "tool",
        timezone: str | None = None,
        presence_action: str = "present",
        destination: str | None = None,
        eta_seconds: int | None = None,
        place_id: str | None = None,
        place_scope: str | None = None,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        now = self._now(now_ms)
        conv_id = str(conversation_id or "").strip()
        _ = caller_bot_id
        source_value = str(source or "tool").strip().lower()
        if source_value not in {"tool", "fallback"}:
            raise validation_error("source 必须是 tool 或 fallback")
        action_value = str(presence_action or "present").strip().lower()
        if action_value not in {"present", "depart", "leave"}:
            raise validation_error(
                "presenceAction 必须是 present、depart 或 leave"
            )
        if ttl_minutes is None:
            ttl_value = USER_NOTE_DEFAULT_TTL_MINUTES
        else:
            ttl_value = max(1, min(480, int(ttl_minutes)))
        dest_value: str | None = None
        if action_value == "present":
            loc_value = _clean_field(location, "location", 40)
            act_value = _clean_field(activity, "activity", 40)
        elif action_value == "depart":
            dest_raw = (
                destination
                if destination is not None and str(destination).strip()
                else location
            )
            dest_value = (
                _clean_field(dest_raw, "destination", 40)
                if dest_raw is not None and str(dest_raw).strip()
                else None
            )
            loc_value = (
                _clean_field(location, "location", 40)
                if location is not None and str(location).strip()
                else (dest_value or "")
            )
            act_value = (
                _clean_field(activity, "activity", 40)
                if activity is not None and str(activity).strip()
                else "在路上"
            )
        else:
            loc_value = ""
            act_value = ""
        source_msg = (
            str(source_message_id).strip()
            if source_message_id is not None
            and str(source_message_id).strip()
            else None
        )
        with self.db._db_lock, self.db.conn:
            conn = self.db.conn
            events = self._materialize_tx(conn, now)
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
            resolved_source_ts: int | None = None
            if source_msg:
                message_row = conn.execute(
                    "SELECT created_at FROM messages WHERE id = ?",
                    (source_msg,),
                ).fetchone()
                if message_row is not None and message_row[
                    "created_at"
                ] is not None:
                    try:
                        resolved_source_ts = int(
                            message_row["created_at"]
                        )
                    except (TypeError, ValueError):
                        resolved_source_ts = None
            if resolved_source_ts is None and source_message_ts is not None:
                try:
                    resolved_source_ts = int(source_message_ts)
                except (TypeError, ValueError):
                    resolved_source_ts = None
            if resolved_source_ts is None:
                resolved_source_ts = int(now)
            source_ts = int(resolved_source_ts)
            if existing is not None:
                previous_source = str(
                    existing.get("last_source_message_id") or ""
                ).strip()
                previous_source_ts: int | None = None
                raw_previous_ts = existing.get(
                    "last_source_message_ts"
                )
                if raw_previous_ts is not None:
                    try:
                        previous_source_ts = int(raw_previous_ts)
                    except (TypeError, ValueError):
                        previous_source_ts = None
                if (
                    previous_source_ts is not None
                    and source_ts < previous_source_ts
                ):
                    return {
                        "ok": True,
                        "deduplicated": True,
                        "reason": "older_source_message",
                    }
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
            result = self._apply_user_presence_state_tx(
                conn,
                target_user_id,
                presence_action=action_value,
                location=loc_value,
                activity=act_value,
                destination=dest_value,
                ttl_value=ttl_value,
                now=now,
                confidence="inferred",
                source_value=source_value,
                timezone=timezone,
                events=events,
                place_id=place_id,
                place_scope=place_scope,
                eta_seconds=eta_seconds,
            )
            conn.execute(
                "UPDATE world_actors SET last_source_message_id = ?, "
                "source_conversation_id = ?, last_source_message_ts = ? "
                "WHERE actor_type = 'user' AND actor_id = ?",
                (
                    source_msg,
                    conv_id or None,
                    source_ts,
                    target_user_id,
                ),
            )
            updated = self._fetch_actor(conn, "user", target_user_id)
            assert updated is not None
            return {
                "ok": True,
                "deduplicated": False,
                "ignored": False,
                "actorType": "user",
                "actorId": target_user_id,
                "location": result["location"],
                "activity": result["activity"],
                "expiresAt": result["expiresAt"],
                "updatedAt": now,
                "placeId": result["placeId"],
                "movementState": result["movementState"],
                "destinationLocation": result["destinationLocation"],
                "sourceConversationId": conv_id or None,
                "sourceMessageTs": source_ts,
                "events": events,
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
                if str(scene.get("mode") or "") == "physical":
                    scene_place = self._scene_place_tx(
                        conn, scene, now
                    )
                    if scene_place is not None:
                        scene["place_id"] = scene_place["id"]
                        if str(
                            scene_place.get("visibility") or "open"
                        ) == "private":
                            scene["visibility"] = "private"
                scenes.append(
                    {
                        "id": str(scene["id"]),
                        "mode": str(scene["mode"]),
                        "location": str(scene["location"]),
                        "activity": str(scene["activity"]),
                        "tier": str(scene["tier"]),
                        "placeId": scene.get("place_id"),
                        "visibility": str(
                            scene.get("visibility") or "open"
                        ),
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
                actor_projection = self._resolve_actor_projection(
                    conn, actor, now, tz_map
                )
                actor_place, _ = self._actor_effective_place_tx(
                    conn,
                    actor,
                    now,
                    tz_map,
                    projection=actor_projection,
                )
                if actor_place is not None:
                    actor["place_id"] = actor_place["id"]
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
                        "physicalSceneId": actor.get(
                            "physical_scene_id"
                        ),
                        "virtualSceneId": actor.get(
                            "virtual_scene_id"
                        ),
                        "placeId": actor.get("place_id"),
                        "movementState": str(
                            actor.get("movement_state") or "present"
                        ),
                        "destinationPlaceId": actor.get(
                            "destination_place_id"
                        ),
                        "destinationLocation": actor.get(
                            "destination_location"
                        ),
                        "lastEncounterGreetAt": actor.get(
                            "last_encounter_greet_at"
                        ),
                        "placeArrivedAt": actor.get("place_arrived_at"),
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
                        "sourceConversationId": actor.get(
                            "source_conversation_id"
                        ),
                        "lastSourceMessageTs": actor.get(
                            "last_source_message_ts"
                        ),
                        "transientLocation": actor.get(
                            "transient_location"
                        ),
                        "transientActivity": actor.get(
                            "transient_activity"
                        ),
                        "transientExpiresAt": actor.get(
                            "transient_expires_at"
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
            places = []
            for place_row in conn.execute(
                "SELECT * FROM world_places "
                "ORDER BY updated_at DESC, id ASC"
            ).fetchall():
                place = dict(place_row)
                places.append(
                    {
                        "id": str(place["id"]),
                        "normalizedName": str(place["normalized_name"]),
                        "displayName": str(place["display_name"]),
                        "scope": str(place.get("scope") or "local"),
                        "aliases": self._place_aliases_tx(
                            conn, str(place["id"])
                        ),
                        "visibility": str(place["visibility"]),
                        "ownerActorKey": place["owner_actor_key"],
                        "createdAt": int(place["created_at"]),
                        "updatedAt": int(place["updated_at"]),
                    }
                )
            world_chat_rows = conn.execute(
                "SELECT * FROM conversations WHERE kind = 'world' "
                "AND archived_at IS NULL "
                "ORDER BY created_at ASC, id ASC"
            ).fetchall()
            world_chats = []
            for raw_chat in world_chat_rows:
                chat = dict(raw_chat)
                member_rows = conn.execute(
                    "SELECT member_type, member_id, member_role "
                    "FROM conversation_members WHERE conversation_id = ? "
                    "ORDER BY joined_at ASC, member_type ASC, member_id ASC",
                    (str(chat["id"]),),
                ).fetchall()
                chat_members = [
                    {
                        "actorType": str(member["member_type"]),
                        "actorId": str(member["member_id"]),
                        "displayName": self._display_name(
                            conn,
                            str(member["member_type"]),
                            str(member["member_id"]),
                        ),
                    }
                    for member in member_rows
                ]
                world_chats.append(
                    {
                        "id": str(chat["id"]),
                        "title": str(chat.get("title") or ""),
                        "worldPlaceId": chat.get("world_place_id"),
                        "members": chat_members,
                        "createdAt": int(chat.get("created_at") or 0),
                    }
                )
            world_event_rows = conn.execute(
                "SELECT * FROM world_events WHERE status = 'active' "
                "AND expires_at > ? "
                "ORDER BY occurred_at DESC, id DESC",
                (int(now),),
            ).fetchall()
            world_events = [
                self._world_event_view(conn, dict(raw_event))
                for raw_event in world_event_rows
            ]
            return {
                "enabled": True,
                "nowMs": int(now),
                "placesVersion": int(
                    self.db.get_world_places_version()
                ),
                "places": places,
                "scenes": scenes,
                "actors": actors,
                "proposals": proposals,
                "recentTransitions": transitions,
                "worldChats": world_chats,
                "worldEvents": world_events,
            }


__all__ = [
    "WorldStateArbitrator",
    "resolve_routine_baseline",
    "validate_routine_slots",
]
