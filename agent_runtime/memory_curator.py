"""Default-No nightly memory curator (Layer 3 diary + Layer 4 updates)."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
from collections.abc import Mapping
from datetime import date as date_cls
from datetime import datetime, timedelta
from datetime import time as dt_time
from typing import Any

from .timezone_utils import now_in_timezone, resolve_timezone

MAX_TRANSCRIPT_CHARS = 24_000
MAX_DIARY_BULLET_CHARS = 3_000
_DIARY_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_hhmm(value: str, fallback: dt_time) -> dt_time:
    parts = str(value or "").strip().split(":")
    if len(parts) != 2:
        return fallback
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except (TypeError, ValueError):
        return fallback
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return fallback
    return dt_time(hour, minute)


def curation_window(bot_config: Any) -> tuple[dt_time, dt_time]:
    """Return the local curation window start/end times for one bot."""

    heartbeat = getattr(bot_config, "heartbeat", None)
    enabled = (
        bool(getattr(heartbeat, "enabled", True))
        if heartbeat is not None
        else True
    )
    start_text = (
        str(getattr(heartbeat, "quiet_hours_start", "23:30") or "23:30")
        if heartbeat is not None
        else "23:30"
    )
    end_text = (
        str(getattr(heartbeat, "quiet_hours_end", "08:00") or "08:00")
        if heartbeat is not None
        else "08:00"
    )
    if not enabled or start_text == end_text:
        return dt_time(2, 0), dt_time(3, 30)
    start = _parse_hhmm(start_text, dt_time(23, 30))
    curator_cfg = getattr(bot_config, "memory_curator", None)
    try:
        window_hours = float(
            getattr(curator_cfg, "window_hours", 2.0) or 2.0
        )
    except (TypeError, ValueError):
        window_hours = 2.0
    window_hours = min(8.0, max(0.25, window_hours))
    start_minutes = start.hour * 60 + start.minute
    end_minutes = (start_minutes + round(window_hours * 60)) % 1440
    return start, dt_time(end_minutes // 60, end_minutes % 60)


def in_curation_window(now_dt: datetime, bot_config: Any) -> bool:
    start, end = curation_window(bot_config)
    current = now_dt.timetz().replace(tzinfo=None)
    if start <= end:
        return start <= current < end
    return current >= start or current < end


def target_date_for(now_dt: datetime, bot_config: Any) -> date_cls:
    """Resolve which local calendar date a curation check should cover."""

    start, end = curation_window(bot_config)
    current = now_dt.timetz().replace(tzinfo=None)
    if start <= end:
        if start >= dt_time(12, 0):
            return now_dt.date()
        return now_dt.date() - timedelta(days=1)
    if current >= start:
        return now_dt.date()
    return now_dt.date() - timedelta(days=1)


def _validate_date(value: Any) -> str:
    raw = "" if value is None else str(value)
    if "\x00" in raw or "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError("invalid date: path traversal rejected")
    text = raw.strip()
    if not _DIARY_DATE_RE.fullmatch(text):
        raise ValueError("invalid date: expected YYYY-MM-DD")
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"invalid date: {text}") from exc
    return text


def _as_string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        cleaned = value.strip()
        return [cleaned] if cleaned else []
    if not isinstance(value, (list, tuple)):
        return []
    result: list[str] = []
    for item in value:
        if item is None:
            continue
        text = " ".join(str(item).split()).strip()
        if text and text not in result:
            result.append(text)
    return result


class MemoryCurator:
    """Nightly background memory curator with manual trigger support."""

    def __init__(
        self,
        actor: Any = None,
        *,
        store: Any = None,
        workspace: Any = None,
        bot_config: Any = None,
        runtime_config: Any = None,
        llm_client: Any = None,
        llm: Any = None,
        poll_interval_seconds: float | None = None,
        now_func: Any = None,
        timezone: str | None = None,
        world_tools: Any | None = None,
    ) -> None:
        self.actor = actor
        self._world_tools_override = world_tools
        self.store = (
            store
            if store is not None
            else getattr(actor, "store", None)
        )
        self.workspace = (
            workspace
            if workspace is not None
            else getattr(actor, "workspace", None)
        )
        self.bot_config = (
            bot_config
            if bot_config is not None
            else getattr(actor, "bot_config", None)
        )
        self.runtime_config = (
            runtime_config
            if runtime_config is not None
            else getattr(actor, "runtime_config", None)
        )
        explicit_client = (
            llm_client if llm_client is not None else llm
        )
        self._explicit_llm_client = explicit_client
        self.now_func = now_func
        self.config = getattr(
            self.bot_config, "memory_curator", None
        )
        if poll_interval_seconds is None:
            poll_interval_seconds = getattr(
                self.config, "poll_interval_seconds", 600.0
            )
        try:
            interval = float(poll_interval_seconds)
        except (TypeError, ValueError):
            interval = 600.0
        self.poll_interval_seconds = max(0.01, interval)
        if timezone is not None:
            self._explicit_timezone: str | None = str(timezone).strip()
            self.timezone = self._explicit_timezone
        else:
            self._explicit_timezone = None
            self.timezone = self._resolve_timezone()
        self._task: asyncio.Task[Any] | None = None
        self._stopping = False
        self._lock = asyncio.Lock()
        self._active_llm_calls = 0

    def _resolve_timezone(self) -> str:
        if self.bot_config is not None:
            value = str(
                getattr(self.bot_config, "timezone", "") or ""
            ).strip()
            if value:
                return value
        if self.runtime_config is not None:
            value = str(
                getattr(self.runtime_config, "timezone", "") or ""
            ).strip()
            if value:
                return value
            defaults = getattr(self.runtime_config, "defaults", None)
            value = str(
                getattr(defaults, "timezone", "") or ""
            ).strip()
            if value:
                return value
        if self.actor is not None:
            effective = getattr(self.actor, "effective_timezone", None)
            if callable(effective):
                try:
                    value = str(effective() or "").strip()
                    if value:
                        return value
                except Exception:  # noqa: BLE001, S110
                    pass
            value = str(
                getattr(self.actor, "timezone", "") or ""
            ).strip()
            if value:
                return value
        return ""

    def _effective_timezone(self) -> str:
        if self._explicit_timezone is not None:
            return self._explicit_timezone
        return self._resolve_timezone()

    @property
    def llm_client(self) -> Any:
        """Return the explicit test client or dynamically follow the actor."""

        if self._explicit_llm_client is not None:
            return self._explicit_llm_client
        if self.actor is not None:
            return getattr(self.actor, "llm_client", None)
        return None

    @llm_client.setter
    def llm_client(self, value: Any) -> None:
        self._explicit_llm_client = value

    @property
    def enabled(self) -> bool:
        if self.config is None:
            return True
        return bool(getattr(self.config, "enabled", True))

    def _normalize_now(self, now: Any = None) -> datetime:
        effective_timezone = self._effective_timezone()
        tz = resolve_timezone(effective_timezone or None)
        if now is not None:
            if isinstance(now, datetime):
                return (
                    now.replace(tzinfo=tz)
                    if now.tzinfo is None
                    else now.astimezone(tz)
                )
            if isinstance(now, (int, float)):
                seconds = (
                    float(now) / 1000.0
                    if float(now) > 10_000_000_000
                    else float(now)
                )
                return datetime.fromtimestamp(seconds, tz=tz)
            raise ValueError("now must be a datetime or timestamp")
        if callable(self.now_func):
            value = self.now_func()
            if isinstance(value, datetime):
                return (
                    value.replace(tzinfo=tz)
                    if value.tzinfo is None
                    else value.astimezone(tz)
                )
            if isinstance(value, (int, float)):
                seconds = (
                    float(value) / 1000.0
                    if float(value) > 10_000_000_000
                    else float(value)
                )
                return datetime.fromtimestamp(seconds, tz=tz)
            raise ValueError("now_func must return datetime or timestamp")
        return now_in_timezone(effective_timezone or None)

    def curation_window(self) -> tuple[dt_time, dt_time]:
        return curation_window(self.bot_config)

    def in_curation_window(self, now_dt: datetime) -> bool:
        return in_curation_window(now_dt, self.bot_config)

    def target_date_for(self, now_dt: datetime) -> date_cls:
        return target_date_for(now_dt, self.bot_config)

    in_window = in_curation_window
    resolve_target_date = target_date_for

    # ------------------------------------------------------------------
    # Background loop
    # ------------------------------------------------------------------
    async def start(self) -> MemoryCurator:
        if self._task is not None and not self._task.done():
            return self
        self._stopping = False
        self._task = asyncio.create_task(
            self._loop(), name="memory-curator"
        )
        return self

    async def stop(self) -> None:
        self._stopping = True
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
                pass

    async def _loop(self) -> None:
        while not self._stopping:
            try:
                await asyncio.sleep(self.poll_interval_seconds)
            except asyncio.CancelledError:
                break
            if self._stopping:
                break
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001, S110 - loop must stay alive
                pass

    async def tick(self, now: Any = None) -> dict[str, Any]:
        now_dt = self._normalize_now(now)
        if not self.enabled:
            return {
                "ok": True,
                "status": "disabled",
                "date": target_date_for(
                    now_dt, self.bot_config
                ).isoformat(),
                "skipped": True,
            }
        if not in_curation_window(now_dt, self.bot_config):
            return {
                "ok": True,
                "status": "outside_window",
                "date": target_date_for(
                    now_dt, self.bot_config
                ).isoformat(),
                "skipped": True,
            }
        target_date = target_date_for(
            now_dt, self.bot_config
        ).isoformat()
        if (
            self.store is not None
            and self.store.get_state("last_curated_date")
            == target_date
        ):
            return {
                "ok": True,
                "status": "skipped_already_curated",
                "date": target_date,
                "skipped": True,
                "diaryPath": f"memory/{target_date}.md",
                "diaryBullets": 0,
                "memoryAdditions": 0,
                "userProfileUpdates": 0,
            }
        return await self.curate_date(target_date, force=False)

    maybe_curate = tick
    run_once = tick

    # ------------------------------------------------------------------
    # Data helpers
    # ------------------------------------------------------------------
    def _day_bounds_ms(
        self, date_value: date_cls
    ) -> tuple[int, int]:
        tz = resolve_timezone(self._effective_timezone() or None)
        start = datetime.combine(date_value, dt_time.min, tzinfo=tz)
        end = start + timedelta(days=1)
        return int(start.timestamp() * 1000), int(end.timestamp() * 1000)

    def _world_state_enabled(self) -> bool:
        if self.runtime_config is not None and hasattr(
            self.runtime_config, "world_state_enabled"
        ):
            return bool(
                getattr(self.runtime_config, "world_state_enabled", False)
            )
        if self.actor is not None:
            return bool(getattr(self.actor, "world_state_enabled", False))
        return False

    @staticmethod
    def _normalize_world_home_update(
        update: Any,
    ) -> dict[str, Any]:
        if not isinstance(update, Mapping):
            return {}
        home_location = update.get(
            "home_location", update.get("homeLocation")
        )
        home_activity = update.get(
            "home_activity", update.get("homeActivity")
        )
        routine_raw = update.get(
            "routine_slots", update.get("routineSlots")
        )
        result: dict[str, Any] = {}
        if home_location is not None:
            cleaned_loc = " ".join(str(home_location).split()).strip()
            if cleaned_loc:
                result["home_location"] = cleaned_loc[:40]
        if home_activity is not None:
            cleaned_act = " ".join(str(home_activity).split()).strip()
            if cleaned_act:
                result["home_activity"] = cleaned_act[:40]
        if isinstance(routine_raw, list) and routine_raw:
            normalized_slots: list[dict[str, Any]] = []
            for item in routine_raw[:6]:
                if not isinstance(item, Mapping):
                    continue
                slot = {
                    "start": str(item.get("start") or "").strip(),
                    "end": str(item.get("end") or "").strip(),
                    "location": str(
                        item.get("location") or ""
                    ).strip()[:40],
                    "activity": str(
                        item.get("activity") or ""
                    ).strip()[:40],
                }
                if (
                    slot["start"]
                    and slot["end"]
                    and slot["location"]
                    and slot["activity"]
                ):
                    normalized_slots.append(slot)
            if normalized_slots:
                result["routine_slots"] = normalized_slots
        return result

    async def _apply_world_home_update(
        self, update: Any, date_text: str = ""
    ) -> bool:
        if not self._world_state_enabled():
            return False
        normalized = self._normalize_world_home_update(update)
        if not normalized:
            return False
        world_tools = self._world_tools_override or (
            getattr(self.actor, "world_tools", None)
            if self.actor is not None
            else None
        )
        method: Any = None
        target: Any = None
        if world_tools is not None:
            method = getattr(world_tools, "update_my_presence", None)
            target = world_tools
        if not callable(method) and self.actor is not None:
            method = getattr(self.actor, "update_my_presence", None)
            target = self.actor
        if not callable(method) and self.actor is not None:
            registry = getattr(self.actor, "tool_registry", None)
            executor = getattr(registry, "execute", None)
            if callable(executor) and callable(
                getattr(registry, "has_tool", None)
            ) and registry.has_tool("update_my_presence"):
                try:
                    from .tool_registry import TurnContext

                    ctx = getattr(self.actor, "current_turn_context", None)
                    if ctx is None:
                        ctx = TurnContext(
                            channel_type="cli",
                            channel_id="terminal",
                            channel_label="夜间记忆整理",
                            mandatory_reply=False,
                        )
                    result = executor(
                        "update_my_presence",
                        json.dumps(normalized, ensure_ascii=False),
                        ctx,
                    )
                    if inspect.isawaitable(result):
                        result = await result
                except Exception:  # noqa: BLE001 - curator must not fail
                    return False
                if isinstance(result, Mapping) and (
                    result.get("ok") is False or result.get("ignored")
                ):
                    return False
                return result is not None
        if not callable(method) and self.actor is not None:
            from .tools.world_tools import WorldTools

            world_tools = WorldTools(
                self.actor,
                get_adapter=getattr(self.actor, "get_adapter", None),
                chat_tools=getattr(self.actor, "chat_tools", None),
            )
            self._world_tools_override = world_tools
            method = getattr(world_tools, "update_my_presence", None)
            target = world_tools
        if not callable(method):
            return False
        try:
            from .tool_registry import TurnContext

            ctx = getattr(self.actor, "current_turn_context", None)
            if ctx is None:
                ctx = TurnContext(
                    channel_type="cli",
                    channel_id="terminal",
                    channel_label="夜间记忆整理",
                    mandatory_reply=False,
                )
        except Exception:  # noqa: BLE001
            ctx = None
        kwargs = {**normalized, "ctx": ctx}
        try:
            signature = inspect.signature(method)
            params = signature.parameters
            if not any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in params.values()
            ):
                accepted = set(params.keys())
                kwargs = {
                    key: value
                    for key, value in kwargs.items()
                    if key in accepted
                }
        except (TypeError, ValueError):
            pass
        try:
            result = method(**kwargs)
            if inspect.isawaitable(result):
                result = await result
        except Exception:  # noqa: BLE001 - curator must not fail
            return False
        _ = target
        return not (
            isinstance(result, Mapping)
            and (result.get("ok") is False or result.get("ignored"))
        )

    def _events_for_date(
        self, date_text: str
    ) -> list[dict[str, Any]]:
        if self.store is None:
            return []
        date_value = datetime.strptime(date_text, "%Y-%m-%d").date()
        start_ms, end_ms = self._day_bounds_ms(date_value)
        conn = getattr(self.store, "connection", None)
        if conn is None:
            return []
        lock = getattr(self.store, "_lock", None)
        query = """
            SELECT * FROM session_events
            WHERE ts >= ? AND ts < ?
              AND role IN ('user', 'assistant')
              AND visibility NOT IN ('internal', 'internal_tool')
              AND TRIM(content) != ''
            ORDER BY seq ASC
        """
        if lock is not None:
            with lock:
                rows = conn.execute(
                    query, (start_ms, end_ms)
                ).fetchall()
        else:
            rows = conn.execute(query, (start_ms, end_ms)).fetchall()
        return [dict(row) for row in rows]

    def _format_transcript(
        self, events: list[dict[str, Any]]
    ) -> str:
        tz = resolve_timezone(self._effective_timezone() or None)
        entries: list[str] = []
        for event in events:
            try:
                dt = datetime.fromtimestamp(
                    float(event.get("ts") or 0) / 1000.0, tz=tz
                ).strftime("%Y-%m-%d %H:%M")
            except (OverflowError, OSError, TypeError, ValueError):
                dt = "--"
            sender = str(event.get("sender_name") or "")
            role = str(event.get("role") or "")
            label = {
                "user": "用户",
                "assistant": "Bot",
            }.get(role, role or "对话")
            content = str(event.get("content") or "").strip()
            entries.append(
                f"[{dt}] {sender or label} ({label}): {content}"
            )
        if not entries:
            return ""
        joined = "\n".join(entries)
        if len(joined) <= MAX_TRANSCRIPT_CHARS:
            return joined
        average = max(1.0, len(joined) / len(entries))
        max_items = max(
            1, int(MAX_TRANSCRIPT_CHARS / average)
        )
        if max_items < len(entries):
            if max_items == 1:
                sampled = [entries[0]]
            else:
                indices = sorted(
                    {
                        round(
                            index
                            * (len(entries) - 1)
                            / (max_items - 1)
                        )
                        for index in range(max_items)
                    }
                )
                sampled = [entries[index] for index in indices]
            joined = "\n".join(sampled)
        if len(joined) > MAX_TRANSCRIPT_CHARS:
            joined = (
                joined[: MAX_TRANSCRIPT_CHARS - 16]
                + "\n...(内容已截断)"
            )
        return joined

    def _record_audit(
        self,
        detail: Mapping[str, Any],
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None:
        if self.store is None:
            return
        try:
            self.store.record_audit(
                "memory_curated",
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                detail=dict(detail),
            )
        except Exception:  # noqa: BLE001, S110 - audit best effort
            pass

    def _set_last_curated(self, date_text: str) -> None:
        if self.store is not None:
            self.store.set_state("last_curated_date", date_text)

    @staticmethod
    def _parse_llm_payload(text: Any) -> dict[str, Any]:
        cleaned = str(text or "").strip()
        if not cleaned:
            return {}
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip().startswith("```"):
                lines = lines[:-1]
            cleaned = "\n".join(lines).strip()
        parsed: Any = None
        try:
            parsed = json.loads(cleaned)
        except (TypeError, ValueError):
            start = cleaned.find("{")
            end = cleaned.rfind("}")
            if start != -1 and end > start:
                try:
                    parsed = json.loads(cleaned[start : end + 1])
                except (TypeError, ValueError):
                    parsed = None
        if not isinstance(parsed, Mapping):
            return {}
        return dict(parsed)

    def _merge_user_profile(
        self, updates: list[str]
    ) -> int:
        if self.workspace is None or not updates:
            return 0
        updater = getattr(self.workspace, "update_user_profile", None)
        if not callable(updater):
            return 0
        try:
            original = (
                self.workspace.read_user_md()
                if hasattr(self.workspace, "read_user_md")
                else ""
            )
        except Exception:  # noqa: BLE001
            original = ""
        text = str(original or "").replace("\r\n", "\n")
        lines = text.splitlines() if text.strip() else ["# USER"]
        existing = {line.strip() for line in lines if line.strip()}
        applied = 0
        append_bullet = getattr(
            self.workspace, "_append_bullet_to_section", None
        )
        for update in updates:
            cleaned = " ".join(str(update).split()).strip()
            if not cleaned:
                continue
            bullet = f"- {cleaned}"
            if bullet in existing or cleaned in existing:
                continue
            if callable(append_bullet):
                current = "\n".join(lines)
                try:
                    lines = append_bullet(
                        current, "近期状态", bullet
                    ).splitlines()
                except Exception:  # noqa: BLE001
                    lines.append(bullet)
            else:
                lines.append(bullet)
            existing.add(bullet)
            applied += 1
        if applied:
            try:
                updater("\n".join(lines).rstrip() + "\n")
            except Exception:  # noqa: BLE001
                return 0
        return applied

    # ------------------------------------------------------------------
    # Curation
    # ------------------------------------------------------------------
    async def curate_date(
        self, date: str | None = None, force: bool = False
    ) -> dict[str, Any]:
        if date is None:
            date_text = self._normalize_now().date().isoformat()
        else:
            date_text = _validate_date(date)
        if (
            not force
            and self.store is not None
            and self.store.get_state("last_curated_date") == date_text
        ):
            return {
                "ok": True,
                "status": "skipped_already_curated",
                "date": date_text,
                "skipped": True,
                "diaryPath": f"memory/{date_text}.md",
                "diaryBullets": 0,
                "memoryAdditions": 0,
                "userProfileUpdates": 0,
            }
        events = self._events_for_date(date_text)
        if len(events) < 2:
            self._set_last_curated(date_text)
            self._record_audit(
                {
                    "status": "skipped_quiet_day",
                    "date": date_text,
                    "effective_events": len(events),
                    "llm_calls": 0,
                    "diary_bullets": 0,
                    "memory_additions": 0,
                    "user_profile_updates": 0,
                }
            )
            return {
                "ok": True,
                "status": "skipped_quiet_day",
                "date": date_text,
                "skipped": True,
                "effectiveEvents": len(events),
                "diaryPath": f"memory/{date_text}.md",
                "diaryBullets": 0,
                "memoryAdditions": 0,
                "userProfileUpdates": 0,
            }
        if self.llm_client is None:
            self._record_audit(
                {
                    "status": "failed",
                    "date": date_text,
                    "error": "llm_unavailable",
                    "ok": False,
                }
            )
            return {
                "ok": False,
                "status": "failed",
                "date": date_text,
                "error": "llm_unavailable",
                "diaryPath": f"memory/{date_text}.md",
                "diaryBullets": 0,
                "memoryAdditions": 0,
                "userProfileUpdates": 0,
            }
        started = time.monotonic()
        transcript = self._format_transcript(events)
        existing_diary = ""
        if self.workspace is not None and hasattr(
            self.workspace, "read_diary"
        ):
            try:
                existing_diary = self.workspace.read_diary(date_text)
            except Exception:  # noqa: BLE001
                existing_diary = ""
        memory_md = (
            self.workspace.read_memory_md()
            if self.workspace is not None
            and hasattr(self.workspace, "read_memory_md")
            else ""
        )
        user_md = (
            self.workspace.read_user_md()
            if self.workspace is not None
            and hasattr(self.workspace, "read_user_md")
            else ""
        )
        world_enabled = self._world_state_enabled()
        world_schema_suffix = (
            ', "world_home_update": null' if world_enabled else ""
        )
        world_prompt_hint = ""
        if world_enabled:
            world_prompt_hint = (
                "\n## 世界状态常驻点维护（可选）\n"
                "若当天对话/日记中出现搬家、换工作、长期作息变动，或你尚未设定"
                "常驻点，可在 JSON 中额外返回可选字段 world_home_update："
                '{"home_location": "...", "home_activity": "...", '
                '"routine_slots": [{"start": "HH:MM", "end": "HH:MM", '
                '"location": "...", "activity": "..."}]}；'
                "没有变化时请省略或留空，严格 Default-No，不要编造。\n"
            )
        user_prompt = (
            f"整理日期（{self._effective_timezone() or '本地时区'}）：{date_text}\n\n"
            "请只输出严格 JSON：\n"
            '{"shouldWriteDiary": true, "diaryBullets": ["..."], '
            '"rememberedDetails": ["..."], "memoryAdditions": ["..."], '
            f'"userProfileUpdates": ["..."]{world_schema_suffix}}}\n'
            "没有内容时对应数组返回空数组，不要编造未出现的事实。\n\n"
            f"## 当前 MEMORY.md\n{memory_md[:6000]}\n\n"
            f"## 当前 USER.md\n{user_md[:4000]}\n\n"
            f"## 当日已有日记\n{existing_diary[:3000]}\n\n"
            f"## 当日有效对话（最多 {MAX_TRANSCRIPT_CHARS} 字符）\n"
            f"{transcript}"
            f"{world_prompt_hint}"
        )
        messages = [
            {
                "role": "system",
                "content": (
                    "你是 CatChat 的夜间后台记忆整理器，只读当日对话并提炼"
                    "值得长期记住的事实、日记片段与用户近况。"
                    "不要扮演聊天人格，不要输出解释或 markdown，只输出严格 JSON 对象。"
                ),
            },
            {"role": "user", "content": user_prompt},
        ]
        prompt_tokens = 0
        completion_tokens = 0
        llm_called = 0
        try:
            llm_called = 1
            llm_client = self.llm_client
            self._active_llm_calls += 1
            try:
                try:
                    response = await llm_client.complete(
                        messages, tools=None, json_mode=True
                    )
                except TypeError:
                    response = await llm_client.complete(
                        messages, json_mode=True
                    )
            finally:
                self._active_llm_calls = max(
                    0, self._active_llm_calls - 1
                )
            usage = getattr(response, "usage", None)
            if usage is not None:
                prompt_tokens = int(
                    getattr(usage, "prompt_tokens", 0) or 0
                )
                completion_tokens = int(
                    getattr(usage, "completion_tokens", 0) or 0
                )
            payload = self._parse_llm_payload(
                getattr(response, "content", "")
            )
        except Exception as exc:  # noqa: BLE001 - structured failure
            duration_ms = int((time.monotonic() - started) * 1000)
            self._record_audit(
                {
                    "status": "failed",
                    "date": date_text,
                    "error": str(exc),
                    "error_type": type(exc).__name__,
                    "ok": False,
                    "effective_events": len(events),
                    "llm_calls": llm_called,
                    "duration_ms": duration_ms,
                },
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            )
            return {
                "ok": False,
                "status": "failed",
                "date": date_text,
                "error": str(exc),
                "diaryPath": f"memory/{date_text}.md",
                "diaryBullets": 0,
                "memoryAdditions": 0,
                "userProfileUpdates": 0,
            }

        diary_bullets = _as_string_list(
            payload.get("diaryBullets", payload.get("diary_bullets"))
        )
        remembered_details = _as_string_list(
            payload.get(
                "rememberedDetails", payload.get("remembered_details")
            )
        )
        memory_additions = _as_string_list(
            payload.get(
                "memoryAdditions", payload.get("memory_additions")
            )
        )
        user_updates = _as_string_list(
            payload.get(
                "userProfileUpdates",
                payload.get("user_profile_updates"),
            )
        )
        raw_should_write = payload.get(
            "shouldWriteDiary", payload.get("should_write_diary")
        )
        if raw_should_write is None:
            should_write_diary = bool(
                diary_bullets or remembered_details
            )
        else:
            should_write_diary = bool(raw_should_write)

        diary_written = 0
        remembered_written = 0
        diary_truncated = False
        if (
            should_write_diary
            and (diary_bullets or remembered_details)
            and self.workspace is not None
        ):
            merge = getattr(
                self.workspace, "merge_diary_sections", None
            )
            if callable(merge):
                try:
                    merged = merge(
                        date_text,
                        diary_bullets,
                        remembered_details,
                    )
                    diary_written = int(
                        merged.get("diaryBullets", 0) or 0
                    )
                    remembered_written = int(
                        merged.get("rememberedDetails", 0) or 0
                    )
                    diary_truncated = bool(
                        merged.get("truncated", False)
                    )
                except Exception:  # noqa: BLE001
                    diary_written = 0
                    remembered_written = 0
            else:
                appender = getattr(
                    self.workspace, "append_diary", None
                )
                if callable(appender):
                    for bullet in diary_bullets:
                        try:
                            appender(
                                bullet,
                                date=date_text,
                                max_chars=MAX_DIARY_BULLET_CHARS,
                            )
                            diary_written += 1
                        except Exception:  # noqa: BLE001, S110
                            pass
                # Remembered details also go to the diary when fallback used.
                for detail in remembered_details:
                    try:
                        if callable(appender):
                            appender(
                                detail,
                                date=date_text,
                                max_chars=MAX_DIARY_BULLET_CHARS,
                            )
                            remembered_written += 1
                    except Exception:  # noqa: BLE001, S110
                        pass

        memory_applied = 0
        if memory_additions and self.workspace is not None:
            append_memory = getattr(
                self.workspace, "append_memory", None
            )
            if callable(append_memory):
                for entry in memory_additions:
                    try:
                        delta = append_memory(entry)
                        if "已存在相同记忆" not in str(delta or ""):
                            memory_applied += 1
                    except Exception:  # noqa: BLE001, S110
                        pass
        user_applied = self._merge_user_profile(user_updates)
        world_home_updated = 0
        if world_enabled:
            raw_world_update = payload.get(
                "world_home_update", payload.get("worldHomeUpdate")
            )
            if isinstance(raw_world_update, Mapping):
                try:
                    applied_world = await self._apply_world_home_update(
                        raw_world_update, date_text
                    )
                except Exception:  # noqa: BLE001 - curation must not fail
                    applied_world = False
                world_home_updated = 1 if applied_world else 0
        self._set_last_curated(date_text)
        duration_ms = int((time.monotonic() - started) * 1000)
        detail = {
            "status": "curated",
            "date": date_text,
            "effective_events": len(events),
            "should_write_diary": should_write_diary,
            "diary_bullets": diary_written,
            "remembered_details": remembered_written,
            "memory_additions": memory_applied,
            "user_profile_updates": user_applied,
            "llm_calls": llm_called,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "duration_ms": duration_ms,
            "truncated": diary_truncated,
            "ok": True,
        }
        if world_enabled:
            detail["world_home_updated"] = world_home_updated
        self._record_audit(
            detail,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        result = {
            "ok": True,
            "status": "curated",
            "date": date_text,
            "diaryPath": f"memory/{date_text}.md",
            "diaryBullets": diary_written,
            "rememberedDetails": remembered_written,
            "memoryAdditions": memory_applied,
            "userProfileUpdates": user_applied,
            "effectiveEvents": len(events),
            "llmCalls": llm_called,
            "truncated": diary_truncated,
        }
        if world_enabled:
            result["worldHomeUpdated"] = world_home_updated
        return result

    curate = curate_date


__all__ = [
    "MAX_TRANSCRIPT_CHARS",
    "MemoryCurator",
    "curation_window",
    "in_curation_window",
    "resolve_curation_window",
    "resolve_target_date",
    "target_date_for",
]

resolve_curation_window = curation_window
resolve_target_date = target_date_for
