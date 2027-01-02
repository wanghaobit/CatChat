"""Single-bot serial actor: watermark catch-up, triage, ReAct and send guard."""

from __future__ import annotations

import asyncio
import inspect
import json
import random
import re
import time
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from .channels.base import (
    CHANNEL_DIRECT,
    CHANNEL_GROUP,
    InboundEnvelope,
    is_chat_channel,
    is_direct_channel,
    is_group_channel,
)
from .config import WebToolsConfig
from .context_compressor import ContextCompressor
from .group_triage import SILENT_SOCIAL_FITS, GroupTriageEngine
from .heartbeat import (
    IdleHeartbeatEngine,
    heartbeat_pending_action,
    release_heartbeat_event,
    settle_heartbeat_event,
)
from .job_manager import BackgroundJobManager
from .llm_client import LLMResponse, LLMUsage
from .memory_curator import MemoryCurator
from .prompt_builder import (
    FEED_MENTION_DIRECTIVE,
    GROUP_NON_REPEAT_DIRECTIVE,
    PromptBuilder,
    turn_continuation_instruction,
)
from .reminder_scheduler import ReminderScheduler
from .think_scrubber import scrub_outbound_text
from .timezone_utils import is_in_quiet_hours, resolve_timezone
from .tool_registry import ToolRegistry, TurnContext
from .tools.chat_tools import ChatTools
from .tools.world_tools import WorldTools
from .world_fallback import (
    WorldFallbackExtractor,
    can_consider_place_alias_merge,
    is_bot_arrived_without_user,
    is_user_colocated_in_world_view,
    matches_location_mismatch_probe,
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _parse_delay(value: Any, default: tuple[float, float]) -> tuple[float, float]:
    if value is None:
        return default
    if isinstance(value, (int, float)):
        number = max(0.0, float(value))
        return (number, number) if number > 0 else (0.0, 0.0)
    if isinstance(value, (list, tuple)) and len(value) == 2:
        low = max(0.0, float(value[0]))
        high = max(low, float(value[1]))
        return (low, high)
    if isinstance(value, (list, tuple)) and len(value) == 1:
        number = max(0.0, float(value[0]))
        return (number, number) if number > 0 else (0.0, 0.0)
    return default


def _event_meta(event: Any) -> dict[str, Any]:
    meta = event.get("meta") if isinstance(event, Mapping) else getattr(event, "meta", None)
    if isinstance(meta, Mapping):
        return dict(meta)
    if isinstance(meta, str):
        try:
            parsed = json.loads(meta)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    raw = event.get("meta_json") if isinstance(event, Mapping) else getattr(event, "meta_json", None)
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _event_attr(event: Any, name: str, default: Any = None) -> Any:
    if isinstance(event, Mapping):
        return event.get(name, default)
    return getattr(event, name, default)


def _event_type_from_meta(meta: Mapping[str, Any]) -> str:
    return str(meta.get("event_type") or meta.get("event") or "")


def _is_heartbeat_event(event: Any) -> bool:
    meta = _event_meta(event)
    if meta.get("heartbeat_action"):
        return True
    return _event_type_from_meta(meta).startswith("heartbeat.")


def _is_world_arrival_wake_meta(meta: Mapping[str, Any]) -> bool:
    if meta.get("world_arrival_wake"):
        return True
    trigger = str(meta.get("trigger") or "").strip()
    if trigger == "world.arrival.en_route_arrived":
        return True
    event_type = str(
        meta.get("event_type") or meta.get("event") or ""
    ).strip()
    reason = str(meta.get("reason") or "").strip()
    return event_type == "world.arrival.synced" and (
        reason == "en_route_arrived"
    )


def _is_world_arrival_wake_event(event: Any) -> bool:
    meta = _event_meta(event)
    if _is_world_arrival_wake_meta(meta):
        return True
    event_type = str(
        _event_type_from_meta(meta)
        or _event_attr(event, "event_type", "")
        or ""
    ).strip()
    return event_type == "world.arrival.synced" and str(
        meta.get("reason") or ""
    ).strip() == "en_route_arrived"


def _is_world_encounter_event(event: Any) -> bool:
    if _is_world_arrival_wake_event(event):
        return True
    meta = _event_meta(event)
    if meta.get("world_encounter_greet"):
        return True
    trigger = str(meta.get("trigger") or "").strip()
    if trigger == "world.encounter.greet":
        return True
    event_type = str(
        _event_type_from_meta(meta)
        or _event_attr(event, "event_type", "")
        or ""
    ).strip()
    return event_type == "world.encounter.greet"


def _heartbeat_event_ids(events: list[Any]) -> list[str]:
    ids: list[str] = []
    for event in events:
        if not _is_heartbeat_event(event):
            continue
        meta = _event_meta(event)
        event_id = str(meta.get("heartbeat_event_id") or "").strip()
        if event_id and event_id not in ids:
            ids.append(event_id)
    return ids


def _batch_post_ids(batch: list[Any]) -> list[str]:
    post_ids: list[str] = []
    for event in batch:
        meta = _event_meta(event)
        post_id = meta.get("post_id")
        if not post_id:
            post = meta.get("post")
            if isinstance(post, Mapping):
                post_id = post.get("id")
        if not post_id:
            post_id = _event_attr(event, "post_id")
        if post_id is not None and str(post_id).strip():
            text = str(post_id).strip()
            if text not in post_ids:
                post_ids.append(text)
    return post_ids


def _is_reminder_meta(meta: Mapping[str, Any]) -> bool:
    event_type = _event_type_from_meta(meta)
    if event_type == "reminder.due":
        return True
    return bool(
        meta.get("reminder_id")
        and not meta.get("job_id")
        and not event_type.startswith("heartbeat.")
    )


def _job_event_type_from_meta(meta: Mapping[str, Any]) -> str | None:
    event_type = _event_type_from_meta(meta)
    if event_type in {"job.completed", "job.failed"}:
        return event_type
    if meta.get("job_id") and not event_type.startswith("heartbeat."):
        job_status = str(meta.get("status") or "").lower()
        if job_status == "completed":
            return "job.completed"
        if job_status in {"failed", "timed_out"}:
            return "job.failed"
    return None


def _special_batch_event_info(batch: list[Any]) -> dict[str, Any]:
    reminder_present = False
    job_event_type: str | None = None
    reminder_metas: list[dict[str, Any]] = []
    job_metas: list[dict[str, Any]] = []
    special_metas: list[dict[str, Any]] = []
    for event in batch:
        meta = _event_meta(event)
        is_reminder = _is_reminder_meta(meta)
        job_type = _job_event_type_from_meta(meta)
        if is_reminder:
            reminder_present = True
            reminder_metas.append(meta)
            special_metas.append(meta)
        if job_type is not None:
            job_event_type = job_type
            job_metas.append(meta)
            if not is_reminder:
                special_metas.append(meta)
    return {
        "reminder_present": reminder_present,
        "job_event_type": job_event_type,
        "reminder_metas": reminder_metas,
        "job_metas": job_metas,
        "special_metas": special_metas,
        "directive_meta": special_metas[-1] if special_metas else None,
    }


def _extract_member_names(value: Any) -> list[str]:
    names: list[str] = []
    if value is None:
        return names
    if isinstance(value, str):
        for part in re.split(r"[,，、;；\n]+", value):
            cleaned = part.strip()
            if cleaned:
                names.append(cleaned)
    elif isinstance(value, Mapping):
        profile = value.get("profile")
        profiles: list[Any] = []
        if isinstance(profile, Mapping):
            profiles.append(profile)
        profiles.append(value)
        added = False
        for item in profiles:
            if not isinstance(item, Mapping):
                continue
            for key in ("displayName", "name", "username", "accountId"):
                raw = item.get(key)
                if isinstance(raw, str) and raw.strip():
                    names.append(raw.strip())
                    added = True
        if not added:
            members = value.get("members")
            if isinstance(members, (list, tuple)):
                for member in members:
                    names.extend(_extract_member_names(member))
            else:
                for nested in value.values():
                    if isinstance(nested, (list, tuple, Mapping)):
                        names.extend(_extract_member_names(nested))
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            names.extend(_extract_member_names(item))
    deduped: list[str] = []
    seen: set[str] = set()
    for name in names:
        if name not in seen:
            seen.add(name)
            deduped.append(name)
    return deduped


def _format_group_members_hint(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return ""
        if "本群成员" in stripped or "当前成员" in stripped:
            return (
                stripped
                if stripped.endswith(("；", ";"))
                else f"{stripped}；"
            )
    names = _extract_member_names(value)
    if not names:
        return ""
    return f"本群成员：{'、'.join(names)}；"


class BotActor:
    """Strictly serial per-bot executor shared by CLI, DM, groups and feed."""

    def __init__(
        self,
        bot_config: Any,
        workspace: Any,
        store: Any,
        skill_manager: Any,
        llm_client: Any,
        adapters: dict[str, Any] | None = None,
        *,
        triage_engine: Any | None = None,
        compressor: Any | None = None,
        tool_registry: ToolRegistry | None = None,
        read_delay_range: Any = None,
        in_flight_wait_sec: float | None = None,
        feed_read_delay_range: Any = None,
        max_tool_iterations: int | None = None,
        **kwargs: Any,
    ) -> None:
        self.bot_config = bot_config
        self.workspace = workspace
        self.store = store
        self.skill_manager = skill_manager
        self.llm_client = llm_client
        self.adapters: dict[str, Any] = dict(adapters or {})
        self.runtime_config = kwargs.get("runtime_config")
        self.timezone = str(
            getattr(self.runtime_config, "timezone", "") or ""
        )
        self.world_state_enabled = bool(
            kwargs.get(
                "world_state_enabled",
                getattr(self.runtime_config, "world_state_enabled", False),
            )
        )
        self.world_fallback_enabled = bool(
            kwargs.get(
                "world_fallback_enabled",
                getattr(
                    self.runtime_config, "world_fallback_enabled", False
                ),
            )
        )
        self.world_event_extract_enabled = bool(
            kwargs.get(
                "world_event_extract_enabled",
                getattr(
                    self.runtime_config,
                    "world_event_extract_enabled",
                    True,
                ),
            )
        )
        self.world_user_presence_fallback_enabled = bool(
            kwargs.get(
                "world_user_presence_fallback_enabled",
                getattr(
                    self.runtime_config,
                    "world_user_presence_fallback_enabled",
                    True,
                ),
            )
        )
        self.world_onsite_leave_fallback_enabled = bool(
            kwargs.get(
                "world_onsite_leave_fallback_enabled",
                getattr(
                    self.runtime_config,
                    "world_onsite_leave_fallback_enabled",
                    True,
                ),
            )
        )
        self.triage_llm = kwargs.get("triage_llm") or llm_client
        resolved_web_config = kwargs.get("web_config")
        if resolved_web_config is None and self.runtime_config is not None:
            defaults = getattr(self.runtime_config, "defaults", None)
            resolved_web_config = getattr(defaults, "web", None)
        if resolved_web_config is None:
            resolved_web_config = WebToolsConfig()
        self.web_config = resolved_web_config
        self.enable_web = bool(
            kwargs.get(
                "enable_web",
                getattr(bot_config, "enable_web", True),
            )
        )
        self.bot_id = str(getattr(bot_config, "id", "bot"))
        self.display_name = str(
            getattr(bot_config, "display_name", None) or self.bot_id
        )
        injected_jobs = kwargs.get(
            "job_manager", kwargs.get("background_job_manager")
        )
        if injected_jobs is None:
            try:
                self.job_manager: Any = BackgroundJobManager(
                    store=store,
                    workspace=workspace,
                    actor=self,
                    bot_config=bot_config,
                    max_concurrent_jobs=int(
                        kwargs.get("max_concurrent_jobs", 3) or 3
                    ),
                    default_timeout_seconds=float(
                        kwargs.get("job_timeout_seconds", 1800.0) or 1800.0
                    ),
                )
            except Exception:  # noqa: BLE001 - keep actor constructible
                self.job_manager = None
        else:
            self.job_manager = injected_jobs
        injected_reminders = kwargs.get("reminder_scheduler")
        if injected_reminders is None:
            try:
                self.reminder_scheduler: Any = ReminderScheduler(
                    store=store,
                    actor=self,
                    workspace=workspace,
                    bot_config=bot_config,
                    poll_interval=float(
                        kwargs.get("reminder_poll_interval", 15.0) or 15.0
                    ),
                )
            except Exception:  # noqa: BLE001 - keep actor constructible
                self.reminder_scheduler = None
        else:
            self.reminder_scheduler = injected_reminders
        injected_heartbeat = kwargs.get(
            "heartbeat_engine", kwargs.get("idle_heartbeat_engine")
        )
        if injected_heartbeat is None:
            try:
                self.heartbeat_engine: Any = IdleHeartbeatEngine(
                    actor=self,
                    store=store,
                    workspace=workspace,
                    bot_config=bot_config,
                    config=self.runtime_config,
                    interval_seconds=kwargs.get(
                        "heartbeat_interval_seconds"
                    ),
                    recent_activity_cooldown_seconds=float(
                        kwargs.get(
                            "heartbeat_recent_activity_cooldown_seconds",
                            kwargs.get(
                                "recent_activity_cooldown_seconds", 600.0
                            ),
                        )
                        or 0.0
                    ),
                )
            except Exception:  # noqa: BLE001 - keep actor constructible
                self.heartbeat_engine = None
        else:
            self.heartbeat_engine = injected_heartbeat
        injected_curator = kwargs.get("memory_curator")
        if injected_curator is not None:
            self.memory_curator: Any = injected_curator
        else:
            try:
                self.memory_curator = MemoryCurator(
                    actor=self,
                    store=store,
                    workspace=workspace,
                    bot_config=bot_config,
                    runtime_config=self.runtime_config,
                )
            except Exception:  # noqa: BLE001 - keep actor constructible
                self.memory_curator = None
        self._turn_lock = asyncio.Lock()
        self._phase2_active = False
        try:
            self.llm_config = (
                bot_config.resolved_llm(self.runtime_config)
                if self.runtime_config is not None
                else bot_config.resolved_llm()
            )
        except Exception:  # noqa: BLE001 - tolerate minimal test doubles
            self.llm_config = bot_config.resolved_llm()
        if max_tool_iterations is None:
            max_tool_iterations = kwargs.get("max_tool_iterations")
        self.max_tool_iterations = max(
            1, int(max_tool_iterations or self.llm_config.max_tool_iterations)
        )

        # Delay configuration accepts several friendly aliases so tests can
        # inject zero jitter without relying on one exact keyword name.
        if read_delay_range is None:
            for alias in (
                "reading_jitter_range",
                "read_jitter_range",
                "group_read_jitter_range",
                "group_read_jitter",
                "jitter_range",
                "reading_jitter",
                "read_delay",
                "reading_delay_range",
                "group_jitter_range",
                "group_jitter_sec",
                "read_jitter_sec",
                "jitter_sec",
            ):
                if alias in kwargs:
                    read_delay_range = kwargs.get(alias)
                    break
        self.read_delay_range = _parse_delay(read_delay_range, (0.2, 1.2))
        if feed_read_delay_range is None:
            feed_read_delay_range = kwargs.get("feed_jitter_range")
        self.feed_read_delay_range = _parse_delay(
            feed_read_delay_range, (0.0, 0.0)
        )
        if in_flight_wait_sec is None:
            for alias in (
                "in_flight_wait_seconds",
                "inflight_wait_sec",
                "in_flight_wait",
            ):
                if alias in kwargs:
                    in_flight_wait_sec = kwargs.get(alias)
                    break
        self.in_flight_wait_sec = max(
            0.0, float(4.0 if in_flight_wait_sec is None else in_flight_wait_sec)
        )

        if triage_engine is None:
            try:
                self.triage_engine = GroupTriageEngine(
                    model_override=self.llm_config.triage_model,
                    social_config=getattr(bot_config, "social", None),
                    bot_config=bot_config,
                )
            except TypeError:
                self.triage_engine = GroupTriageEngine(
                    model_override=self.llm_config.triage_model
                )
        else:
            self.triage_engine = triage_engine
            try:
                if getattr(self.triage_engine, "social_config", None) is None:
                    self.triage_engine.social_config = getattr(
                        bot_config, "social", None
                    )
                if getattr(self.triage_engine, "bot_config", None) is None:
                    self.triage_engine.bot_config = bot_config
            except Exception:  # noqa: BLE001, S110 - custom triage doubles
                pass
        self.compressor = compressor or ContextCompressor()
        if tool_registry is None:
            tool_registry = ToolRegistry(
                actor=self,
                bot_config=bot_config,
                enable_web=self.enable_web,
                web_config=self.web_config,
                enable_world_state=self.world_state_enabled,
            )
        else:
            binder = getattr(tool_registry, "bind_actor", None)
            if callable(binder) and getattr(tool_registry, "actor", None) is None:
                binder(self)
            if self.world_state_enabled:
                enabler = getattr(
                    tool_registry, "set_enable_world_state", None
                )
                if callable(enabler):
                    enabler(True)
        self.tool_registry = tool_registry
        self.chat_tools = ChatTools(self, get_adapter=self.get_adapter)
        injected_world_tools = kwargs.get("world_tools")
        self.world_tools = (
            injected_world_tools
            if injected_world_tools is not None
            else WorldTools(
                self,
                runtime_config=self.runtime_config,
                chat_tools=self.chat_tools,
            )
        )
        injected_fallback = kwargs.get("world_fallback_extractor")
        if injected_fallback is not None:
            self.world_fallback_extractor: Any = injected_fallback
        else:
            self.world_fallback_extractor = WorldFallbackExtractor(
                self,
                store=store,
                runtime_config=self.runtime_config,
                enabled=self.world_state_enabled,
                fallback_enabled=self.world_fallback_enabled,
            )
        self.world_fallback = self.world_fallback_extractor
        self.current_turn_context: TurnContext | None = None

        self.wake_event = asyncio.Event()
        self._ephemeral_encounters: list[InboundEnvelope] = []
        self._loop_task: asyncio.Task[Any] | None = None
        self._stopping = False
        self._started = False
        self._cli_waiters: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._pending_realign_alias: dict[str, Any] | None = None
        self._realign_alias_tasks: set[asyncio.Task[Any]] = set()
        self._ingest_counter = 0
        self._ensure_initial_epoch()

    @property
    def reading_jitter(self) -> tuple[float, float]:
        return self.read_delay_range

    @reading_jitter.setter
    def reading_jitter(self, value: Any) -> None:
        self.read_delay_range = _parse_delay(value, self.read_delay_range)

    @property
    def in_flight_wait_seconds(self) -> float:
        return self.in_flight_wait_sec

    @in_flight_wait_seconds.setter
    def in_flight_wait_seconds(self, value: Any) -> None:
        self.in_flight_wait_sec = max(0.0, float(value))

    def set_world_state_enabled(self, enabled: bool) -> None:
        self.world_state_enabled = bool(enabled)
        registry = getattr(self, "tool_registry", None)
        setter = getattr(registry, "set_enable_world_state", None)
        if callable(setter):
            setter(bool(enabled))
        extractor = getattr(self, "world_fallback_extractor", None)
        if extractor is not None:
            try:
                extractor.enabled = bool(enabled)
            except Exception:  # noqa: BLE001, S110 - optional attribute
                pass

    def set_world_fallback_enabled(self, enabled: bool) -> None:
        self.world_fallback_enabled = bool(enabled)
        extractor = getattr(self, "world_fallback_extractor", None)
        if extractor is not None:
            try:
                extractor.fallback_enabled = bool(enabled)
            except Exception:  # noqa: BLE001, S110 - optional attribute
                pass

    def set_world_event_extract_enabled(self, enabled: bool) -> None:
        self.world_event_extract_enabled = bool(enabled)
        extractor = getattr(self, "world_fallback_extractor", None)
        if extractor is not None:
            try:
                extractor.event_extract_enabled = bool(enabled)
            except Exception:  # noqa: BLE001, S110 - optional attribute
                pass

    def set_world_user_presence_fallback_enabled(
        self, enabled: bool
    ) -> None:
        self.world_user_presence_fallback_enabled = bool(enabled)
        extractor = getattr(self, "world_fallback_extractor", None)
        if extractor is not None:
            try:
                extractor.user_presence_fallback_enabled = bool(enabled)
            except Exception:  # noqa: BLE001, S110 - optional attribute
                pass

    def set_world_onsite_leave_fallback_enabled(
        self, enabled: bool
    ) -> None:
        self.world_onsite_leave_fallback_enabled = bool(enabled)
        extractor = getattr(self, "world_fallback_extractor", None)
        if extractor is not None:
            try:
                extractor.onsite_leave_fallback_enabled = bool(enabled)
            except Exception:  # noqa: BLE001, S110 - optional attribute
                pass

    def effective_timezone(self) -> str:
        bot_tz = str(getattr(self.bot_config, "timezone", "") or "").strip()
        if bot_tz:
            return bot_tz
        return str(
            getattr(self, "timezone", "")
            or getattr(self.runtime_config, "timezone", "")
            or ""
        ).strip()

    @property
    def timezone_name(self) -> str:
        return self.effective_timezone()

    @property
    def world_fallback_tasks(self) -> list[Any]:
        extractor = getattr(self, "world_fallback_extractor", None)
        tasks = getattr(extractor, "pending_tasks", None)
        return list(tasks) if isinstance(tasks, list) else []

    async def _running_jobs_snapshot(self) -> list[dict[str, Any]]:
        manager = getattr(self, "job_manager", None)
        if manager is None:
            return []
        raw: Any = None
        for method_name in (
            "running_jobs_snapshot",
            "list_running_jobs",
            "list_running",
            "running_jobs",
            "list_jobs",
        ):
            method = getattr(manager, method_name, None)
            if not callable(method):
                continue
            try:
                try:
                    result = method()
                except TypeError:
                    result = method(include_finished=False)
                if inspect.isawaitable(result):
                    result = await result
            except Exception:  # noqa: BLE001, S112 - optional integration
                continue
            if isinstance(result, Mapping) and isinstance(
                result.get("jobs"), list
            ):
                raw = result["jobs"]
                break
            if isinstance(result, list):
                raw = result
                break
            if isinstance(result, Mapping):
                values = list(result.values())
                if values:
                    raw = values
                    break
        if raw is None:
            attr = getattr(manager, "jobs", None)
            if isinstance(attr, Mapping):
                raw = list(attr.values())
            elif isinstance(attr, list):
                raw = attr
        jobs: list[dict[str, Any]] = []
        for item in raw or []:
            if isinstance(item, Mapping):
                data = dict(item)
            else:
                data = {
                    key: value
                    for key, value in vars(item).items()
                    if not key.startswith("_")
                } if hasattr(item, "__dict__") else {"job_id": str(item)}
            status = str(data.get("status", "running") or "running").lower()
            if status in {"running", "pending", "queued"}:
                jobs.append(data)
        return jobs

    def _sync_item_count(self, manager_attr: str, method_names: tuple[str, ...]) -> int:
        manager = getattr(self, manager_attr, None)
        if manager is None:
            return 0
        for method_name in method_names:
            method = getattr(manager, method_name, None)
            if not callable(method) or inspect.iscoroutinefunction(method):
                continue
            try:
                try:
                    result = method()
                except TypeError:
                    result = method(include_inactive=False)
            except Exception:  # noqa: BLE001, S112 - optional integration
                continue
            if inspect.isawaitable(result):
                return 0
            if isinstance(result, Mapping) and isinstance(
                result.get("jobs"), list
            ):
                return len(result["jobs"])
            if isinstance(result, Mapping) and isinstance(
                result.get("reminders"), list
            ):
                return len(result["reminders"])
            if isinstance(result, list):
                return len(result)
        return 0

    # ------------------------------------------------------------------
    # Adapter lookup
    # ------------------------------------------------------------------
    def get_adapter(
        self, channel_type: str, channel_id: str | None = None
    ) -> Any:
        if channel_id and channel_id in self.adapters:
            return self.adapters[channel_id]
        if channel_type in self.adapters:
            return self.adapters[channel_type]
        if is_chat_channel(channel_type) or str(channel_type).startswith(
            ("catchat", "clawchat")
        ):
            for key in ("catchat", "clawchat"):
                if key in self.adapters:
                    return self.adapters[key]
        if channel_type == "feed":
            for key in ("catchat", "clawchat", "feed"):
                if key in self.adapters:
                    return self.adapters[key]
        if channel_type == "cli" and "cli" in self.adapters:
            return self.adapters["cli"]
        if len(self.adapters) == 1:
            return next(iter(self.adapters.values()))
        return None

    def _ensure_initial_epoch(self) -> None:
        """Guarantee the very first epoch carries the real frozen Zone A."""

        try:
            epoch = self.store.get_current_epoch()
            if epoch is None:
                zone_a = PromptBuilder.build_zone_a(
                    self.workspace, self.skill_manager
                )
                self.store.create_epoch(zone_a, "", 0)
                return
            frozen = str(epoch.get("frozen_zone_a") or "")
            summary = str(epoch.get("summary_text") or "")
            start_seq = int(epoch.get("start_seq", 0) or 0)
            if not frozen and not summary and start_seq == 0:
                zone_a = PromptBuilder.build_zone_a(
                    self.workspace, self.skill_manager
                )
                updater = getattr(
                    self.store, "update_epoch_zone_a_if_empty", None
                )
                if callable(updater):
                    updater(int(epoch.get("epoch_id", 1)), zone_a)
        except Exception:  # noqa: BLE001 - never block actor construction
            return

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self, *, start_adapters: bool = True) -> BotActor:
        if self._started and self._loop_task is not None and not self._loop_task.done():
            return self
        self._stopping = False
        self._started = True
        self._ensure_initial_epoch()
        if start_adapters:
            seen: set[int] = set()
            for adapter in self.adapters.values():
                if adapter is None or id(adapter) in seen:
                    continue
                seen.add(id(adapter))
                starter = getattr(adapter, "start", None)
                if callable(starter):
                    try:
                        result = starter()
                        if inspect.isawaitable(result):
                            await result
                    except Exception as exc:  # noqa: BLE001
                        self._record_audit_error("adapter_start", exc)
        self.wake_event.set()
        self._loop_task = asyncio.create_task(
            self._run_loop(), name=f"bot-actor-{self.bot_id}"
        )
        job_manager = getattr(self, "job_manager", None)
        if job_manager is not None:
            starter = getattr(job_manager, "start", None)
            if callable(starter):
                try:
                    result = starter()
                    if inspect.isawaitable(result):
                        await result
                except Exception as exc:  # noqa: BLE001
                    self._record_audit_error("job_manager_start", exc)
        for engine in (
            getattr(self, "reminder_scheduler", None),
            getattr(self, "heartbeat_engine", None),
            getattr(self, "memory_curator", None),
        ):
            starter = getattr(engine, "start", None)
            if callable(starter):
                try:
                    result = starter()
                    if inspect.isawaitable(result):
                        await result
                except Exception as exc:  # noqa: BLE001
                    self._record_audit_error("engine_start", exc)
        return self

    async def stop(self) -> None:
        self._stopping = True
        self.wake_event.set()
        task = self._loop_task
        self._loop_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
                pass
        for engine in (
            getattr(self, "memory_curator", None),
            getattr(self, "heartbeat_engine", None),
            getattr(self, "reminder_scheduler", None),
            getattr(self, "job_manager", None),
        ):
            stopper = getattr(engine, "stop", None)
            if callable(stopper):
                try:
                    result = stopper()
                    if inspect.isawaitable(result):
                        await result
                except Exception as exc:  # noqa: BLE001
                    self._record_audit_error("engine_stop", exc)
        for future in list(self._cli_waiters.values()):
            if not future.done():
                future.cancel()
        for alias_task in list(self._realign_alias_tasks):
            if not alias_task.done():
                alias_task.cancel()
        if self._realign_alias_tasks:
            await asyncio.gather(
                *list(self._realign_alias_tasks), return_exceptions=True
            )
            self._realign_alias_tasks.clear()
        self._cli_waiters.clear()
        seen: set[int] = set()
        for adapter in self.adapters.values():
            if adapter is None or id(adapter) in seen:
                continue
            seen.add(id(adapter))
            stopper = getattr(adapter, "stop", None)
            if callable(stopper):
                try:
                    result = stopper()
                    if inspect.isawaitable(result):
                        await result
                except Exception as exc:  # noqa: BLE001
                    self._record_audit_error("adapter_stop", exc)
        self._started = False

    async def _run_loop(self) -> None:
        while not self._stopping:
            try:
                await asyncio.wait_for(self.wake_event.wait(), timeout=0.25)
            except TimeoutError:
                pass
            if self._stopping:
                break
            self.wake_event.clear()
            try:
                await self._process_pending_batches()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - loop must stay alive
                self._record_audit_error("actor_loop", exc)
                await asyncio.sleep(0.05)

    # ------------------------------------------------------------------
    # Ingest
    # ------------------------------------------------------------------
    def ingest_event(self, envelope: InboundEnvelope | Mapping[str, Any]) -> tuple[int, bool]:
        if not isinstance(envelope, InboundEnvelope):
            envelope = InboundEnvelope.model_validate(envelope)
        raw_meta = dict(envelope.meta or {})
        event_name = str(
            raw_meta.get("event")
            or raw_meta.get("event_type")
            or envelope.event_type
            or ""
        )
        arrival_wake = (
            event_name in {"world.arrival.synced", "world.arrival.en_route_arrived"}
            or _is_world_arrival_wake_meta(raw_meta)
            or str(raw_meta.get("trigger") or "")
            == "world.arrival.en_route_arrived"
        )
        if arrival_wake and self._world_encounter_quiet_now():
            return (0, False)
        if (
            event_name == "world.encounter.greet"
            or raw_meta.get("world_encounter_greet")
            or str(raw_meta.get("trigger") or "")
            == "world.encounter.greet"
            or arrival_wake
        ):
            # Ephemeral lightweight opportunity: processed by the actor loop
            # without ever becoming a user message in conversation history.
            if len(self._ephemeral_encounters) < 20:
                self._ephemeral_encounters.append(envelope)
            self._ingest_counter += 1
            self.wake_event.set()
            return (0, True)
        external_id = str(envelope.external_msg_id or "")
        if (
            event_name == "message.deleted"
            or external_id.startswith("deleted:")
        ):
            target_msg_id = str(
                raw_meta.get("message_id")
                or raw_meta.get("target_msg_id")
                or ""
            ).strip()
            if not target_msg_id and external_id.startswith("deleted:"):
                target_msg_id = external_id[len("deleted:") :].strip()
            if not target_msg_id:
                return (0, False)
            stats = self.store.purge_message(target_msg_id)
            self.store.record_audit(
                "message_purged",
                channel_type=envelope.channel_type,
                channel_id=envelope.channel_id,
                detail={"message_id": target_msg_id, **stats},
            )
            return (0, False)
        visibility = (
            "direct"
            if envelope.is_mandatory_reply
            or envelope.was_mentioned
            or envelope.channel_type == "cli"
            or is_direct_channel(envelope.channel_type)
            else "observed"
        )
        meta = dict(envelope.meta or {})
        meta.setdefault("is_mandatory_reply", bool(envelope.is_mandatory_reply))
        if envelope.event_type:
            meta.setdefault("event_type", envelope.event_type)
        channel_label = envelope.channel_label or envelope.channel_id
        seq, inserted = self.store.append_event(
            channel_type=envelope.channel_type,
            channel_id=envelope.channel_id,
            channel_label=channel_label,
            role="user",
            sender_type=envelope.sender_type,
            sender_id=envelope.sender_id,
            sender_name=envelope.sender_name,
            content=envelope.text,
            external_msg_id=envelope.external_msg_id,
            attachments=envelope.attachments or [],
            visibility=visibility,
            was_mentioned=bool(envelope.was_mentioned),
            meta=meta,
        )
        if inserted:
            self._ingest_counter += 1
            self.wake_event.set()
        return int(seq), bool(inserted)

    # ------------------------------------------------------------------
    # Batch grouping / priority / watermark
    # ------------------------------------------------------------------
    @staticmethod
    def _group_events(events: list[Any]) -> dict[tuple[str, str], list[Any]]:
        groups: dict[tuple[str, str], list[Any]] = {}
        for event in events:
            key = (
                str(_event_attr(event, "channel_type", "")),
                str(_event_attr(event, "channel_id", "")),
            )
            groups.setdefault(key, []).append(event)
        for batch in groups.values():
            batch.sort(key=lambda item: int(_event_attr(item, "seq", 0)))
        return groups

    @staticmethod
    def _group_priority(key: tuple[str, str], events: list[Any]) -> int:
        channel_type = key[0]
        if channel_type == "cli":
            return 0
        if is_direct_channel(channel_type):
            return 1
        mentioned = any(
            bool(_event_attr(event, "was_mentioned", False))
            or bool(_event_meta(event).get("is_mandatory_reply"))
            for event in events
        )
        if is_group_channel(channel_type) or str(channel_type).lower() in {
            "onebot",
            "group",
        }:
            return 2 if mentioned else 3
        if channel_type == "feed":
            return 4
        return 3

    async def _advance_contiguous_watermark(self, processed_seqs: set[int]) -> int:
        wm = int(self.store.get_last_processed_seq())
        while True:
            rows = self.store.fetch_unprocessed(wm)
            if not rows:
                break
            advanced = False
            for row in rows:
                seq = int(row.seq)
                if seq in processed_seqs:
                    wm = seq
                    advanced = True
                else:
                    break
            if not advanced:
                break
        self.store.advance_watermark(wm)
        return wm

    # ------------------------------------------------------------------
    # Main catch-up processor
    # ------------------------------------------------------------------
    async def _process_ephemeral_encounters(self) -> int:
        total = 0
        while self._ephemeral_encounters:
            pending = list(self._ephemeral_encounters)
            self._ephemeral_encounters.clear()
            groups = self._group_events(pending)
            ordered_keys = sorted(
                groups.keys(),
                key=lambda key: self._group_priority(key, groups[key]),
            )
            for key in ordered_keys:
                batch = groups[key]
                try:
                    await self._handle_group(key, batch, set(), set())
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    self._record_audit_error(
                        "actor_encounter",
                        exc,
                        channel_type=key[0],
                        channel_id=key[1],
                    )
                total += len(batch)
        return total

    async def _process_pending_batches(self) -> int:
        processed_seqs: set[int] = set()
        waited_channels: set[tuple[str, str]] = set()
        jittered_channels: set[tuple[str, str]] = set()
        total_processed = await self._process_ephemeral_encounters()
        while True:
            wm = int(self.store.get_last_processed_seq())
            raw_events = [
                event
                for event in self.store.fetch_unprocessed(wm)
                if int(_event_attr(event, "seq", 0)) not in processed_seqs
            ]
            if not raw_events:
                break
            events = [
                event
                for event in raw_events
                if str(_event_attr(event, "role", "user") or "user") == "user"
            ]
            for event in raw_events:
                seq = int(_event_attr(event, "seq", 0))
                if str(_event_attr(event, "role", "user") or "user") != "user":
                    processed_seqs.add(seq)
            if not events:
                await self._advance_contiguous_watermark(processed_seqs)
                continue
            groups = self._group_events(events)
            ordered_keys = sorted(
                groups.keys(),
                key=lambda key: self._group_priority(key, groups[key]),
            )
            restart = False
            for key in ordered_keys:
                batch = groups[key]
                try:
                    outcome = await self._handle_group(
                        key, batch, waited_channels, jittered_channels
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - isolate one bad batch
                    self._record_audit_error(
                        "actor_turn",
                        exc,
                        channel_type=key[0],
                        channel_id=key[1],
                    )
                    outcome = {
                        "status": "error",
                        "reply": "",
                        "usage": LLMUsage(),
                    }
                if outcome.get("restart"):
                    restart = True
                    break
                batch_seqs = [int(_event_attr(event, "seq", 0)) for event in batch]
                processed_seqs.update(batch_seqs)
                total_processed += len(batch)
                await self._advance_contiguous_watermark(processed_seqs)
                await self._resolve_cli_waiters(batch, outcome)
                try:
                    await self.compressor.maybe_compact(
                        self.store,
                        self.workspace,
                        self.skill_manager,
                        self.llm_client,
                        self.llm_config,
                    )
                except Exception as exc:  # noqa: BLE001
                    self._record_audit_error("compaction", exc)
            if restart:
                continue
        total_processed += await self._process_ephemeral_encounters()
        return total_processed

    process_pending_batches = _process_pending_batches

    async def _resolve_cli_waiters(self, batch: list[Any], outcome: dict[str, Any]) -> None:
        turn_ids: list[str] = []
        for event in batch:
            meta = _event_meta(event)
            turn_id = meta.get("cli_turn_id")
            if isinstance(turn_id, str) and turn_id not in turn_ids:
                turn_ids.append(turn_id)
        if not turn_ids:
            return
        epoch = self.store.get_current_epoch()
        epoch_id = int(epoch.epoch_id) if epoch is not None else 0
        usage = outcome.get("usage") or LLMUsage()
        result = {
            "reply": str(outcome.get("reply") or ""),
            "epochId": epoch_id,
            "cachedTokens": int(getattr(usage, "cached_tokens", 0) or 0),
            "promptTokens": int(getattr(usage, "prompt_tokens", 0) or 0),
        }
        for turn_id in turn_ids:
            future = self._cli_waiters.get(turn_id)
            if future is not None and not future.done():
                future.set_result(result)

    # ------------------------------------------------------------------
    # Context helpers
    # ------------------------------------------------------------------
    def _recent_context_events(
        self, channel_type: str, channel_id: str, batch: list[Any]
    ) -> list[Any]:
        batch_seqs = {int(_event_attr(event, "seq", 0)) for event in batch}
        limit = 12 + len(batch) + 5
        recent = self.store.get_recent_channel_events(
            channel_type, channel_id, limit=limit
        )
        filtered = [
            event
            for event in recent
            if int(_event_attr(event, "seq", 0)) not in batch_seqs
            and str(_event_attr(event, "visibility", "") or "") != "internal_tool"
        ]
        return filtered[-12:]

    def _other_in_flight_speakers(self, speakers: Any) -> list[Any]:
        if not isinstance(speakers, list):
            return []
        self_ids = {
            str(getattr(self.bot_config, "id", "")),
            str(getattr(self.bot_config, "account_id", "")),
        }
        for adapter in self.adapters.values():
            server_id = getattr(adapter, "server_bot_id", None)
            if server_id:
                self_ids.add(str(server_id))
        others: list[Any] = []
        for speaker in speakers:
            if isinstance(speaker, Mapping):
                speaker_id = str(
                    speaker.get("botId")
                    or speaker.get("id")
                    or speaker.get("speakerId")
                    or ""
                )
                if speaker_id and speaker_id in self_ids:
                    continue
                others.append(speaker)
            elif isinstance(speaker, str):
                if speaker in self_ids:
                    continue
                others.append(speaker)
            else:
                others.append(speaker)
        return others

    async def _safe_get_world_view(self, adapter: Any) -> dict[str, Any] | None:
        if not self.world_state_enabled or adapter is None:
            return None
        getter = getattr(adapter, "get_world_view", None)
        if not callable(getter):
            return None
        tz = self.effective_timezone()
        try:
            try:
                result = getter(timezone=tz) if tz else getter()
            except TypeError:
                try:
                    result = getter(tz) if tz else getter()
                except TypeError:
                    result = getter()
            if inspect.isawaitable(result):
                result = await result
            return dict(result) if isinstance(result, Mapping) else None
        except NotImplementedError:
            return None
        except Exception as exc:  # noqa: BLE001 - anchor is best effort
            self._record_audit_error("world_view", exc)
            return None

    async def _safe_get_world_places(
        self, adapter: Any
    ) -> dict[str, Any] | None:
        if not self.world_state_enabled or adapter is None:
            return None
        getter = getattr(adapter, "get_world_places", None)
        if not callable(getter):
            return None
        try:
            result = getter()
            if inspect.isawaitable(result):
                result = await result
            return dict(result) if isinstance(result, Mapping) else None
        except NotImplementedError:
            return None
        except Exception as exc:  # noqa: BLE001 - realign lookup is best effort
            self._record_audit_error("world_places", exc)
            return None

    def _recent_realign_excerpts(
        self, batch: list[Any], limit: int = 6
    ) -> list[str]:
        lines: list[str] = []
        try:
            recent = self.store.list_recent_events(limit=max(12, limit * 3))
        except Exception:  # noqa: BLE001
            recent = []
        seen_ids: set[int] = set()
        for ev in list(recent) + list(batch):
            seq = getattr(ev, "seq", None)
            if isinstance(seq, int):
                if seq in seen_ids:
                    continue
                seen_ids.add(seq)
            vis = str(getattr(ev, "visibility", "") or "").strip().lower()
            if vis in {"internal", "internal_tool"}:
                continue
            role = str(getattr(ev, "role", "") or "").strip().lower()
            if role not in {"user", "assistant"}:
                continue
            text = " ".join(
                str(getattr(ev, "content", "") or "").split()
            ).strip()
            if not text:
                continue
            speaker = (
                str(getattr(ev, "sender_name", "") or "").strip()
                or ("用户" if role == "user" else self.display_name)
            )
            lines.append(f"{speaker}: {text[:120]}")
        return lines[-limit:]

    async def _maybe_fetch_realign_places(
        self,
        adapter: Any,
        batch: list[Any],
        world_view: Any,
        ctx: TurnContext,
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        if not self.world_state_enabled or not isinstance(world_view, Mapping):
            return [], None
        matched_user_id: str | None = None
        matched_probe = False
        for event in reversed(batch):
            sender_type = str(
                getattr(event, "sender_type", "") or ""
            ).strip().lower()
            if sender_type != "user":
                continue
            content = str(getattr(event, "content", "") or "")
            if matches_location_mismatch_probe(content):
                matched_probe = True
                matched_user_id = (
                    str(getattr(event, "sender_id", "") or "").strip() or None
                )
                break
        if not matched_probe:
            return [], None
        if not is_bot_arrived_without_user(
            world_view,
            user_id=matched_user_id,
            conversation_kind=ctx.conversation_kind,
        ):
            return [], None
        places_payload = await self._safe_get_world_places(adapter)
        if not isinstance(places_payload, Mapping):
            return [], None
        raw_places = places_payload.get("places")
        if not isinstance(raw_places, list):
            return [], None
        self_raw = world_view.get("self")
        self_view = self_raw if isinstance(self_raw, Mapping) else {}
        bot_place_id = str(
            world_view.get("placeId")
            or world_view.get("place_id")
            or self_view.get("placeId")
            or self_view.get("place_id")
            or ""
        ).strip()
        bot_location = str(self_view.get("location") or "").strip()
        candidates: list[dict[str, Any]] = []
        candidate_names: dict[str, str] = {}
        seen_ids: set[str] = set()
        for item in raw_places:
            if not isinstance(item, Mapping):
                continue
            visibility = str(item.get("visibility") or "open").strip().lower()
            scope = str(item.get("scope") or "local").strip().lower()
            if visibility != "open" or scope != "local":
                continue
            pid = str(item.get("id") or item.get("placeId") or "").strip()
            pname = str(item.get("name") or "").strip()
            if not pid or not pname or pid == bot_place_id or pid in seen_ids:
                continue
            seen_ids.add(pid)
            candidates.append(dict(item))
            candidate_names[pid] = pname
            if len(candidates) >= 20:
                break
        if not candidates:
            return [], None
        self.store.record_audit(
            "world_location_realign_triggered",
            channel_type=ctx.channel_type,
            channel_id=ctx.channel_id,
            detail={
                "bot_place_id": bot_place_id or None,
                "bot_location": bot_location or None,
                "trigger_user_id": matched_user_id,
                "candidate_count": len(candidates),
            },
        )
        realign_meta: dict[str, Any] = {
            "source_place_id": bot_place_id,
            "source_name": bot_location,
            "user_id": matched_user_id,
            "candidate_names": candidate_names,
            "excerpts": self._recent_realign_excerpts(batch, limit=6),
            "channel_type": ctx.channel_type,
            "channel_id": ctx.channel_id,
        }
        return candidates, realign_meta

    def _get_realign_alias_runner(self) -> Any:
        from .ephemeral_runner import EphemeralContextRunner

        world_tools = getattr(self, "world_tools", None)
        getter = getattr(world_tools, "_get_ephemeral_runner", None)
        if callable(getter):
            try:
                runner = getter()
                if runner is not None:
                    return runner
            except Exception:  # noqa: BLE001, S110
                pass
        return EphemeralContextRunner(
            llm_client=self.llm_client,
            store=self.store,
            timeout_seconds=15.0,
            default_max_tokens=1536,
        )

    async def _run_realign_alias_judge(
        self, adapter: Any, pending: dict[str, Any]
    ) -> dict[str, Any] | None:
        source_place_id = str(pending.get("source_place_id") or "").strip()
        source_name = str(pending.get("source_name") or "").strip()
        target_place_id = str(pending.get("target_place_id") or "").strip()
        target_name = str(pending.get("target_name") or "").strip()
        if not can_consider_place_alias_merge(
            source_place_id, source_name, target_place_id, target_name
        ):
            return None
        merger = getattr(adapter, "merge_world_place_alias", None)
        if not callable(merger):
            return None
        excerpts = [
            str(line).strip()
            for line in (pending.get("excerpts") or [])
            if str(line).strip()
        ]
        system_prompt = (
            "你是共享世界地图的地点同义归并审核员。只输出严格 JSON："
            '{"should_merge_alias": true/false, "reason": "简短中文原因"}。\n'
            "规则（宁缺毋滥，保守判断）：\n"
            "1) 只有当原地点名和目标地点名结合近期对话，明确指代【同一个物理地点】且只是前缀/修饰/简称不同"
            "（例如「豪宅厨房」与「厨房」、「学校实验室」与「实验室」、「主走廊厨房」与「厨房」）时，"
            "才返回 should_merge_alias=true。\n"
            "2) 不同功能空间（如「书房」与「厨房」、「卧室」与「客厅」）、不同楼层或房间号"
            "（如「一楼厨房」与「二楼厨房」、「301实验室」与「302实验室」）、或附属/方位子空间"
            "（如「实验室门口」与「实验室」、「图书馆旁边咖啡厅」与「图书馆」）必须返回 false。\n"
            "3) 有任何不确定性一律返回 false。"
        )
        excerpts_block = (
            "\n".join(f"- {line}" for line in excerpts[-6:])
            if excerpts
            else "- （无近期对话摘录）"
        )
        user_prompt = (
            f"原误到达地点：{source_name} (place_id={source_place_id})\n"
            f"二次移动对齐并成功与提问用户同处的目标地点：{target_name} (place_id={target_place_id})\n"
            f"近期对话摘录：\n{excerpts_block}\n"
            "请判断原地点名是否应归并为目标地点的别名。"
        )
        runner = self._get_realign_alias_runner()
        try:
            decision = await runner.decide(
                system_prompt,
                user_prompt,
                max_tokens=1536,
                purpose="realign_place_alias",
            )
        except Exception as exc:  # noqa: BLE001 - best effort background task
            self._record_audit_error("realign_place_alias", exc)
            return None
        if not isinstance(decision, Mapping) or decision.get(
            "should_merge_alias"
        ) is not True:
            self.store.record_audit(
                "world_place_alias_skipped",
                channel_type=str(pending.get("channel_type") or ""),
                channel_id=str(pending.get("channel_id") or ""),
                detail={
                    "source_place_id": source_place_id,
                    "source_name": source_name,
                    "target_place_id": target_place_id,
                    "target_name": target_name,
                    "reason": (
                        str(decision.get("reason") or "")
                        if isinstance(decision, Mapping)
                        else "invalid_or_timeout"
                    ),
                },
            )
            return None
        try:
            result = merger(
                source_place_id=source_place_id,
                target_place_id=target_place_id,
            )
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:  # noqa: BLE001 - best effort
            self._record_audit_error("realign_place_alias_merge", exc)
            return None
        self.store.record_audit(
            "world_place_alias_learned",
            channel_type=str(pending.get("channel_type") or ""),
            channel_id=str(pending.get("channel_id") or ""),
            detail={
                "source_place_id": source_place_id,
                "source_name": source_name,
                "target_place_id": target_place_id,
                "target_name": target_name,
                "judge_reason": str(decision.get("reason") or ""),
                "merged": (
                    bool(result.get("merged"))
                    if isinstance(result, Mapping)
                    else False
                ),
                "server_reason": (
                    str(result.get("reason") or "")
                    if isinstance(result, Mapping)
                    else ""
                ),
            },
        )
        return dict(result) if isinstance(result, Mapping) else None

    def _schedule_realign_alias_judge(
        self, adapter: Any, pending: dict[str, Any]
    ) -> asyncio.Task[Any]:
        task = asyncio.create_task(
            self._run_realign_alias_judge(adapter, dict(pending)),
            name=f"realign-alias-{self.bot_id}",
        )
        self._realign_alias_tasks.add(task)
        task.add_done_callback(self._realign_alias_tasks.discard)
        return task

    async def wait_realign_alias_tasks(
        self, timeout: float | None = 5.0
    ) -> None:
        if not self._realign_alias_tasks:
            return
        tasks = list(self._realign_alias_tasks)
        if timeout is None:
            await asyncio.gather(*tasks, return_exceptions=True)
        else:
            await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True),
                timeout=timeout,
            )

    def _check_pending_realign_alias(
        self,
        adapter: Any,
        world_view: Any,
        ctx: TurnContext,
        now_ms: int,
    ) -> None:
        pending = self._pending_realign_alias
        if not isinstance(pending, Mapping):
            return
        created_at = int(pending.get("created_at_ms") or 0)
        if created_at and (now_ms - created_at) > 10 * 60 * 1000:
            self._pending_realign_alias = None
            return
        if not isinstance(world_view, Mapping):
            return
        self_raw = world_view.get("self")
        self_view = self_raw if isinstance(self_raw, Mapping) else {}
        movement_state = str(
            world_view.get("movementState")
            or world_view.get("movement_state")
            or self_view.get("movementState")
            or self_view.get("movement_state")
            or ""
        ).strip().lower()
        current_place_id = str(
            world_view.get("placeId")
            or world_view.get("place_id")
            or self_view.get("placeId")
            or self_view.get("place_id")
            or ""
        ).strip()
        dest_place_id = str(
            world_view.get("destinationPlaceId")
            or world_view.get("destination_place_id")
            or ""
        ).strip()
        target_place_id = str(pending.get("target_place_id") or "").strip()
        source_place_id = str(pending.get("source_place_id") or "").strip()
        if movement_state == "en_route":
            if dest_place_id and dest_place_id != target_place_id:
                self._pending_realign_alias = None
            return
        if current_place_id == target_place_id:
            self._pending_realign_alias = None
            if is_user_colocated_in_world_view(
                world_view,
                user_id=pending.get("user_id"),
                conversation_kind=ctx.conversation_kind,
            ):
                self._schedule_realign_alias_judge(adapter, dict(pending))
            return
        if current_place_id and current_place_id != source_place_id:
            self._pending_realign_alias = None

    async def _consume_world_notices(
        self, adapter: Any, now_ms: int | None = None
    ) -> list[Any]:
        if not self.world_state_enabled or adapter is None:
            return []
        for method_name in (
            "consume_recent_world_notices",
            "consume_world_notices",
            "drain_recent_world_notices",
        ):
            consumer = getattr(adapter, method_name, None)
            if callable(consumer):
                try:
                    result = consumer()
                except TypeError:
                    if now_ms is None:
                        return []
                    try:
                        result = consumer(now_ms)
                    except Exception:  # noqa: BLE001
                        return []
                except Exception:  # noqa: BLE001
                    return []
                try:
                    if inspect.isawaitable(result):
                        result = await result
                except Exception:  # noqa: BLE001
                    return []
                return list(result) if isinstance(result, list) else []
        notices = getattr(adapter, "recent_world_notices", None)
        if isinstance(notices, list):
            items = list(notices)
            notices.clear()
            return items
        return []

    @staticmethod
    def _last_user_turn_info(batch: list[Any]) -> dict[str, Any]:
        for event in reversed(batch or []):
            sender_type = str(
                _event_attr(event, "sender_type", "") or ""
            ).lower()
            if sender_type != "user":
                continue
            return {
                "text": str(
                    _event_attr(event, "content", "")
                    or _event_attr(event, "text", "")
                    or ""
                ),
                "sender_id": str(
                    _event_attr(event, "sender_id", "")
                    or _event_attr(event, "senderId", "")
                    or ""
                ),
                "source_message_id": (
                    _event_attr(event, "external_msg_id")
                    or _event_attr(event, "externalMsgId")
                ),
            }
        return {"text": "", "sender_id": "", "source_message_id": None}

    async def _safe_get_channel_state(
        self, adapter: Any, channel_id: str
    ) -> dict[str, Any]:
        if adapter is None:
            return {}
        getter = getattr(adapter, "get_channel_state", None)
        if not callable(getter):
            return {}
        try:
            result = getter(channel_id)
            if inspect.isawaitable(result):
                result = await result
            return dict(result) if isinstance(result, Mapping) else {}
        except Exception:  # noqa: BLE001 - state is advisory only
            return {}

    async def _wait_for_new_ingest(self, timeout: float) -> bool:
        if timeout <= 0:
            return False
        start_counter = self._ingest_counter
        self.wake_event.clear()
        if self._ingest_counter != start_counter:
            return True
        try:
            await asyncio.wait_for(self.wake_event.wait(), timeout=timeout)
        except TimeoutError:
            return self._ingest_counter != start_counter
        self.wake_event.clear()
        return self._ingest_counter != start_counter

    def _build_social_context(
        self,
        batch: list[Any],
        *,
        channel_type: str,
        channel_id: str,
        channel_label: str,
        mandatory_reply: bool,
        state: dict[str, Any],
    ) -> dict[str, Any]:
        latest_meta = _event_meta(batch[-1]) if batch else {}
        bots_since: Any = None
        for event in reversed(batch):
            meta = _event_meta(event)
            for key in ("bots_since_last_user", "botsSinceLastUser"):
                if key in meta and meta.get(key) is not None:
                    bots_since = meta.get(key)
                    break
            if bots_since is not None:
                break
        if bots_since is None:
            bots_since = state.get("botsSinceLastUser", 0)
        speakers = state.get("inFlightSpeakers")
        if speakers is None:
            speakers = latest_meta.get("in_flight_speakers") or []
        latest_sender_type = ""
        if batch:
            latest_sender_type = str(
                _event_attr(batch[-1], "sender_type", "") or ""
            ).lower()
        trigger_from_bot = latest_sender_type == "bot" or bool(
            latest_meta.get("trigger_from_bot")
            or latest_meta.get("triggerFromBot")
        )
        social = getattr(self.bot_config, "social", None)
        try:
            turn_drive = int(
                getattr(social, "turn_continuation_drive", 25) or 0
            )
        except (TypeError, ValueError):
            turn_drive = 25
        context: dict[str, Any] = {
            "channel_type": channel_type,
            "channel_id": channel_id,
            "channel_label": channel_label,
            "bot_id": self.bot_id,
            "was_mentioned": mandatory_reply,
            "mandatory_reply": mandatory_reply,
            "bots_since_last_user": bots_since,
            "in_flight_speakers": speakers,
            "batch_size": len(batch),
            "trigger_from_bot": trigger_from_bot,
            "turn_continuation_drive": turn_drive,
            "timezone": self.effective_timezone(),
        }
        for key in (
            "event_type",
            "heartbeat_action",
            "reminder_id",
            "schedule_type",
            "job_id",
            "title",
            "status",
            "exit_code",
            "output_tail",
            "world_encounter_greet",
            "trigger",
            "place_name",
            "nearby_names",
            "user_id",
        ):
            if key in latest_meta:
                context[key] = latest_meta[key]
        if channel_type == "feed":
            for key in (
                "post_id",
                "post",
                "reply",
                "reply_id",
                "parent_reply_id",
                "author_name",
                "event",
                "author_id",
                "author_type",
                "tags",
            ):
                if key in latest_meta:
                    context[key] = latest_meta[key]
        return context

    @staticmethod
    def _normalize_dedup_text(text: Any) -> str:
        raw = str(text or "").strip().lower()
        if not raw:
            return ""
        # Strip chat filler punctuation/whitespace while preserving
        # numeric semantics: decimals (1.5), times (10:30), ratios (3/4),
        # signed numbers (+3 / -5), percent and currency symbols.
        return re.sub(
            r"[\s，,。！？!?;；、~～…—()（）【】\[\]\"'“”‘’]"
            r"|\.(?!\d)|(?<!\d)\.|:(?!\d)|(?<!\d):|-(?!\d)",
            "",
            raw,
        )

    @staticmethod
    def _build_reply_dedup_prompts(
        trigger_text: str,
        newcomer_messages: list[dict[str, str]],
        draft_text: str,
    ) -> tuple[str, str]:
        system = (
            "你是群聊发送前语义去重判断器。只输出严格 JSON，不要解释或 Markdown："
            '{"duplicate": true|false, "reason": "不超过60字理由"}。\n'
            "判断规则：\n"
            "- 只有当「拟发送回复」与「刚抢先发出的其他伙伴回复」表达了基本相同的核心结论、建议或观点，"
            "且没有带来明显的新视角、不同意见、新事实补充或必要纠正时，才判 duplicate=true。\n"
            "- 如果拟发送回复提出不同观点、反驳、质疑、补充了新信息、换了新角度，或明确回应了不同点"
            "（例如前人说「今晚吃火锅」，拟回复说「今晚吃火锅？昨天不是刚吃过吗？」），"
            "必须判 duplicate=false，放行发送。"
        )
        newcomer_lines = "\n".join(
            f"- {item.get('sender_name') or '群友'}：{item.get('text', '')[:300]}"
            for item in newcomer_messages[:4]
        )
        user = (
            f"[触发消息]\n{trigger_text[:300] or '（无）'}\n\n"
            f"[刚抢先发出的其他伙伴回复]\n{newcomer_lines}\n\n"
            f"[本 Bot 拟发送回复]\n{draft_text[:500]}\n\n"
            "请输出 JSON。"
        )
        return system, user

    async def _is_semantic_duplicate_reply(
        self,
        *,
        trigger_text: str,
        newcomer_messages: list[dict[str, str]],
        draft_text: str,
    ) -> tuple[bool, str]:
        """Fail-open semantic duplicate check on concurrent bot replies."""
        triage_llm = getattr(self, "triage_llm_client", None) or getattr(
            self, "llm_client", None
        )
        if triage_llm is None:
            return False, ""
        system_prompt, user_prompt = self._build_reply_dedup_prompts(
            trigger_text, newcomer_messages, draft_text
        )
        try:
            from .ephemeral_runner import EphemeralContextRunner

            runner = EphemeralContextRunner(
                actor=self,
                store=self.store,
                triage_llm=triage_llm,
                timeout_seconds=10.0,
            )
            decision = await runner.decide(
                system_prompt,
                user_prompt,
                max_tokens=1536,
                purpose="reply_dedup",
            )
        except Exception:  # noqa: BLE001 - fail-open on dedup errors
            return False, ""
        if not isinstance(decision, Mapping):
            return False, ""
        raw_dup = decision.get("duplicate")
        if raw_dup is True:
            reason = str(decision.get("reason") or "").strip()[:120]
            return True, reason
        return False, ""

    def _collect_freshness_newcomers(
        self,
        state: Mapping[str, Any],
        channel_type: str,
        channel_id: str,
        batch: list[Any],
        trigger_msg_id: str | None,
    ) -> list[dict[str, str]]:
        batch_seqs = {int(_event_attr(event, "seq", 0)) for event in batch}
        batch_msg_ids = {
            str(_event_attr(event, "external_msg_id", "") or "").strip()
            for event in batch
        }
        batch_msg_ids.discard("")
        if trigger_msg_id:
            batch_msg_ids.add(str(trigger_msg_id).strip())

        newcomers: list[dict[str, str]] = []
        seen_ids: set[str] = set()

        recent_raw = state.get("recentMessages")
        if isinstance(recent_raw, list) and recent_raw:
            trigger_str = str(trigger_msg_id or "").strip()
            start_idx = 0
            if trigger_str:
                for idx, item in enumerate(recent_raw):
                    if (
                        isinstance(item, Mapping)
                        and str(item.get("id") or "").strip() == trigger_str
                    ):
                        start_idx = idx + 1
                        break
            for item in recent_raw[start_idx:]:
                if not isinstance(item, Mapping):
                    continue
                msg_id = str(item.get("id") or "").strip()
                if msg_id and msg_id in batch_msg_ids:
                    continue
                sender_type = str(
                    item.get("senderType") or item.get("sender_type") or ""
                ).strip().lower()
                sender_id = str(
                    item.get("senderId") or item.get("sender_id") or ""
                ).strip()
                sender_name = str(
                    item.get("senderName") or item.get("sender_name") or ""
                ).strip()
                text = str(item.get("text") or "").strip()
                if msg_id:
                    seen_ids.add(msg_id)
                newcomers.append(
                    {
                        "id": msg_id,
                        "sender_type": sender_type,
                        "sender_id": sender_id,
                        "sender_name": sender_name,
                        "text": text,
                    }
                )

        if self.store is not None:
            try:
                wm = int(self.store.get_last_processed_seq())
                local_events = self.store.fetch_unprocessed(wm)
            except Exception:  # noqa: BLE001
                local_events = []
            for event in local_events:
                if (
                    str(_event_attr(event, "channel_type", "")) != channel_type
                    or str(_event_attr(event, "channel_id", "")) != channel_id
                    or int(_event_attr(event, "seq", 0)) in batch_seqs
                ):
                    continue
                msg_id = str(
                    _event_attr(event, "external_msg_id", "") or ""
                ).strip()
                if msg_id and (msg_id in seen_ids or msg_id in batch_msg_ids):
                    continue
                if msg_id:
                    seen_ids.add(msg_id)
                newcomers.append(
                    {
                        "id": msg_id,
                        "sender_type": str(
                            _event_attr(event, "sender_type", "") or ""
                        )
                        .strip()
                        .lower(),
                        "sender_id": str(
                            _event_attr(event, "sender_id", "") or ""
                        ).strip(),
                        "sender_name": str(
                            _event_attr(event, "sender_name", "") or ""
                        ).strip(),
                        "text": str(
                            _event_attr(event, "content", "") or ""
                        ).strip(),
                    }
                )
        return newcomers

    def _freshness_checker(
        self,
        adapter: Any,
        channel_type: str,
        channel_id: str,
        batch: list[Any],
        trigger_msg_id: str | None,
    ) -> Any:
        trigger_text = ""
        if batch:
            trigger_text = str(
                _event_attr(batch[-1], "content", "") or ""
            ).strip()

        async def _check(ctx: TurnContext, draft_text: str) -> bool:
            state = await self._safe_get_channel_state(adapter, channel_id)
            latest_id = state.get("latestMessageId")
            if (
                latest_id is None
                or trigger_msg_id is None
                or str(latest_id) == str(trigger_msg_id)
            ):
                return True

            newcomers = self._collect_freshness_newcomers(
                state, channel_type, channel_id, batch, trigger_msg_id
            )
            if any(item["sender_type"] == "user" for item in newcomers):
                return False

            own_bot_ids: set[str] = set()
            if self.bot_id:
                own_bot_ids.add(str(self.bot_id).strip())
            own_getter = getattr(self, "_own_bot_ids", None)
            if callable(own_getter):
                try:
                    extra_ids = own_getter()
                    if isinstance(extra_ids, str):
                        extra_ids = [extra_ids]
                    for extra in extra_ids or []:
                        extra_text = str(extra or "").strip()
                        if extra_text:
                            own_bot_ids.add(extra_text)
                except Exception:  # noqa: BLE001, S110 - best effort identity set
                    pass
            candidate_adapters: list[Any] = []
            if adapter is not None:
                candidate_adapters.append(adapter)
            adapters = getattr(self, "adapters", None)
            if isinstance(adapters, Mapping):
                candidate_adapters.extend(adapters.values())
            for candidate_adapter in candidate_adapters:
                if candidate_adapter is None:
                    continue
                for attr in ("server_bot_id", "bot_id"):
                    try:
                        value = getattr(candidate_adapter, attr, None)
                    except Exception:  # noqa: BLE001
                        value = None
                    value_text = str(value or "").strip()
                    if value_text:
                        own_bot_ids.add(value_text)
            bot_newcomers = [
                item
                for item in newcomers
                if item["sender_type"] != "self"
                and item["sender_type"] == "bot"
                and item["sender_id"] not in own_bot_ids
                and item["text"]
            ]
            clean_draft = str(draft_text or "").strip()
            if not bot_newcomers or not clean_draft:
                return True

            # Layer 1: exact normalized text match only (never substring/containment).
            norm_draft = self._normalize_dedup_text(clean_draft)
            if norm_draft:
                for item in bot_newcomers:
                    if self._normalize_dedup_text(item["text"]) == norm_draft:
                        ctx.declined = True
                        if self.store is not None and hasattr(
                            self.store, "record_audit"
                        ):
                            self.store.record_audit(
                                "duplicate_reply_suppressed",
                                channel_type=channel_type,
                                channel_id=channel_id,
                                detail={
                                    "layer": "exact_normalized",
                                    "matched_message_id": item["id"] or None,
                                    "draft_preview": clean_draft[:120],
                                },
                            )
                        return False

            # Layer 2: lightweight stateless semantic judge (fail-open).
            is_dup, reason = await self._is_semantic_duplicate_reply(
                trigger_text=trigger_text,
                newcomer_messages=bot_newcomers,
                draft_text=clean_draft,
            )
            if is_dup:
                ctx.declined = True
                if self.store is not None and hasattr(
                    self.store, "record_audit"
                ):
                    self.store.record_audit(
                        "duplicate_reply_suppressed",
                        channel_type=channel_type,
                        channel_id=channel_id,
                        detail={
                            "layer": "semantic",
                            "reason": reason,
                            "newcomer_count": len(bot_newcomers),
                            "draft_preview": clean_draft[:120],
                        },
                    )
                return False
            return True

        return _check

    # ------------------------------------------------------------------
    # World encounter opportunities (Default-No, lightweight direct DM)
    # ------------------------------------------------------------------
    def _world_encounter_quiet_now(self, now_ms: int | None = None) -> bool:
        heartbeat = getattr(self.bot_config, "heartbeat", None)
        if heartbeat is None or not bool(
            getattr(heartbeat, "enabled", True)
        ):
            return False
        start = str(
            getattr(heartbeat, "quiet_hours_start", "23:30") or "23:30"
        )
        end = str(
            getattr(heartbeat, "quiet_hours_end", "08:00") or "08:00"
        )
        if start == end:
            return False
        current = _now_ms() if now_ms is None else int(now_ms)
        tz_name = self.effective_timezone() or str(
            getattr(self.bot_config, "timezone", "") or ""
        )
        try:
            local_dt = datetime.fromtimestamp(
                current / 1000.0, tz=resolve_timezone(tz_name or None)
            )
        except (OverflowError, OSError, TypeError, ValueError):
            return False
        return is_in_quiet_hours(local_dt, start, end)

    def _recent_direct_chat_within(
        self,
        channel_id: str,
        now_ms: int,
        window_ms: int = 10 * 60 * 1000,
    ) -> bool:
        cutoff = int(now_ms) - int(window_ms)
        rows: list[Any] = []
        conn = getattr(self.store, "_conn", None)
        lock = getattr(self.store, "_lock", None)
        if conn is not None:
            try:
                if lock is not None:
                    with lock:
                        rows = conn.execute(
                            "SELECT ts, sender_type, sender_id, role, "
                            "visibility, meta_json FROM session_events "
                            "WHERE channel_id = ? "
                            "ORDER BY ts DESC, seq DESC LIMIT 80",
                            (str(channel_id or ""),),
                        ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT ts, sender_type, sender_id, role, "
                        "visibility, meta_json FROM session_events "
                        "WHERE channel_id = ? "
                        "ORDER BY ts DESC, seq DESC LIMIT 80",
                        (str(channel_id or ""),),
                    ).fetchall()
            except Exception:  # noqa: BLE001
                rows = []
        if not rows:
            fetcher = getattr(self.store, "fetch_unprocessed", None)
            if callable(fetcher):
                try:
                    wm = int(self.store.get_last_processed_seq())
                    raw_recent = fetcher(wm)
                    rows = list(raw_recent)[-80:]
                except Exception:  # noqa: BLE001
                    rows = []
        for row in rows:
            try:
                if isinstance(row, Mapping):
                    raw_ts = row.get("ts")
                    sender = str(row.get("sender_type") or "").lower()
                    role = str(row.get("role") or "").lower()
                    visibility = str(row.get("visibility") or "")
                    raw_meta = row.get("meta_json")
                else:
                    raw_ts = row["ts"]
                    sender = str(row["sender_type"] or "").lower()
                    role = str(row["role"] or "").lower()
                    visibility = str(row["visibility"] or "")
                    raw_meta = row["meta_json"]
                ts = int(raw_ts or 0)
            except (TypeError, ValueError, KeyError, IndexError):
                continue
            if ts < cutoff:
                continue
            meta: dict[str, Any] = {}
            if isinstance(raw_meta, Mapping):
                meta = dict(raw_meta)
            elif isinstance(raw_meta, str) and raw_meta.strip():
                try:
                    parsed = json.loads(raw_meta)
                    if isinstance(parsed, Mapping):
                        meta = dict(parsed)
                except (TypeError, ValueError):
                    meta = {}
            if (
                meta.get("world_encounter_greet")
                or meta.get("trigger") == "world.encounter.greet"
                or meta.get("event_type") == "world.encounter.greet"
                or visibility == "internal_tool"
            ):
                continue
            if sender in {"system", ""}:
                continue
            if sender in {"user", "self", "bot"} and role in {
                "user",
                "assistant",
            }:
                return True
        return False

    def _recent_chat_with_user_within(
        self,
        user_id: str,
        now_ms: int,
        window_ms: int = 10 * 60 * 1000,
    ) -> bool:
        target = str(user_id or "").strip()
        if not target:
            return False
        cutoff = int(now_ms) - int(window_ms)
        rows: list[Any] = []
        conn = getattr(self.store, "_conn", None)
        lock = getattr(self.store, "_lock", None)
        if conn is None:
            return False
        try:
            if lock is not None:
                with lock:
                    rows = conn.execute(
                        "SELECT ts, sender_type, sender_id, channel_type, "
                        "role, visibility, meta_json FROM session_events "
                        "ORDER BY ts DESC, seq DESC LIMIT 120"
                    ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT ts, sender_type, sender_id, channel_type, "
                    "role, visibility, meta_json FROM session_events "
                    "ORDER BY ts DESC, seq DESC LIMIT 120"
                ).fetchall()
        except Exception:  # noqa: BLE001
            return False
        direct_types = {
            "catchat_direct",
            "clawchat_dm",
            "clawchat_direct",
        }
        for row in rows:
            try:
                ts = int(row["ts"] or 0)
                sender = str(row["sender_type"] or "").lower()
                channel_type = str(row["channel_type"] or "")
                role = str(row["role"] or "").lower()
                visibility = str(row["visibility"] or "")
                raw_meta = row["meta_json"]
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            if ts < cutoff:
                continue
            meta: dict[str, Any] = {}
            if isinstance(raw_meta, str) and raw_meta.strip():
                try:
                    parsed = json.loads(raw_meta)
                    if isinstance(parsed, Mapping):
                        meta = dict(parsed)
                except (TypeError, ValueError):
                    meta = {}
            if (
                meta.get("world_encounter_greet")
                or meta.get("trigger") == "world.encounter.greet"
                or visibility == "internal_tool"
            ):
                continue
            if sender in {"system", ""}:
                continue
            if role not in {"user", "assistant"}:
                continue
            if (
                channel_type in direct_types
                and sender in {"user", "self", "bot"}
            ):
                return True
        return False

    def _world_encounter_skip_reason(
        self,
        channel_type: str,
        channel_id: str,
        latest_meta: Mapping[str, Any],
    ) -> str | None:
        if _is_world_arrival_wake_meta(latest_meta):
            now_ms = _now_ms()
            if self._world_encounter_quiet_now(now_ms):
                return "quiet_hours"
            return None
        world_conv_id = str(
            latest_meta.get("world_conversation_id")
            or latest_meta.get("worldConversationId")
            or ""
        ).strip()
        if not is_direct_channel(channel_type) and not (
            channel_type == CHANNEL_GROUP and world_conv_id
        ):
            return "non_direct_channel"
        now_ms = _now_ms()
        if self._world_encounter_quiet_now(now_ms):
            return "quiet_hours"
        if self._recent_direct_chat_within(channel_id, now_ms):
            return "recent_chat"
        user_id = str(
            latest_meta.get("user_id")
            or latest_meta.get("userId")
            or ""
        ).strip()
        if user_id and self._recent_chat_with_user_within(user_id, now_ms):
            return "recent_chat"
        return None

    # ------------------------------------------------------------------
    # Group / batch handler
    # ------------------------------------------------------------------
    async def _handle_group(
        self,
        key: tuple[str, str],
        batch: list[Any],
        waited_channels: set[tuple[str, str]],
        jittered_channels: set[tuple[str, str]],
    ) -> dict[str, Any]:
        channel_type, channel_id = key
        raw_batch = list(batch)
        heartbeat_events = [
            event for event in raw_batch if _is_heartbeat_event(event)
        ]
        non_heartbeat_events = [
            event for event in raw_batch if not _is_heartbeat_event(event)
        ]
        mixed_batch = bool(heartbeat_events and non_heartbeat_events)
        heartbeat_batch_only = bool(heartbeat_events) and not non_heartbeat_events
        heartbeat_event_ids = _heartbeat_event_ids(raw_batch)
        if mixed_batch:
            # Stale heartbeat banter must never override a human mandatory
            # event; release its queued quota placeholder and ignore it here.
            for event_id in heartbeat_event_ids:
                release_heartbeat_event(self.store, event_id)
            batch = non_heartbeat_events
        else:
            batch = raw_batch
        encounter_events = [
            event for event in batch if _is_world_encounter_event(event)
        ]
        non_encounter_events = [
            event for event in batch if not _is_world_encounter_event(event)
        ]
        world_encounter_only = bool(encounter_events) and not non_encounter_events
        if encounter_events and non_encounter_events:
            batch = non_encounter_events
        elif world_encounter_only:
            batch = encounter_events
        channel_label = str(
            _event_attr(batch[-1], "channel_label", "")
            or _event_attr(batch[-1], "channel_id", channel_id)
        )
        index_map: dict[int, str] = {}
        latest_trigger_msg_id: str | None = None
        for index, event in enumerate(batch, start=1):
            external_id = _event_attr(event, "external_msg_id")
            if external_id:
                index_map[index] = str(external_id)
                latest_trigger_msg_id = str(external_id)
        latest_meta = _event_meta(batch[-1]) if batch else {}
        latest_event_type = _event_type_from_meta(latest_meta)
        if world_encounter_only:
            skip_reason = self._world_encounter_skip_reason(
                channel_type, channel_id, latest_meta
            )
            if skip_reason is not None:
                try:
                    self.store.record_audit(
                        "world_encounter",
                        channel_type=channel_type,
                        channel_id=channel_id,
                        detail={
                            "decision": "silent",
                            "reason": skip_reason,
                            "place_name": latest_meta.get("place_name"),
                        },
                    )
                except Exception as exc:  # noqa: BLE001
                    self._record_audit_error(
                        "world_encounter_audit", exc
                    )
                return {
                    "status": "silent",
                    "reply": "",
                    "usage": LLMUsage(),
                }
        heartbeat_action = None
        if heartbeat_batch_only:
            heartbeat_action = latest_meta.get("heartbeat_action")
            if not heartbeat_action and latest_event_type.startswith(
                "heartbeat."
            ):
                heartbeat_action = latest_event_type.split(".", 1)[1]
            if heartbeat_action not in {
                "post_feed",
                "browse_feed",
                "proactive_dm",
            }:
                heartbeat_action = None
        special_event_info = _special_batch_event_info(batch)
        reminder_present = bool(special_event_info["reminder_present"])
        job_event_type: str | None = special_event_info["job_event_type"]
        feed_mentioned = channel_type == "feed" and any(
            bool(_event_attr(event, "was_mentioned", False))
            or bool(_event_meta(event).get("was_mentioned"))
            or bool(_event_meta(event).get("wasMentioned"))
            for event in batch
        )
        base_mandatory = (
            channel_type == "cli"
            or is_direct_channel(channel_type)
            or feed_mentioned
            or any(bool(_event_attr(event, "was_mentioned", False)) for event in batch)
            or any(
                bool(
                    _event_meta(event).get("is_mandatory_reply")
                    or _event_meta(event).get("mandatory_reply")
                )
                for event in batch
            )
        )
        if world_encounter_only:
            mandatory_reply = False
        elif reminder_present or job_event_type is not None:
            mandatory_reply = True
        elif heartbeat_action is not None:
            mandatory_reply = False
        else:
            mandatory_reply = base_mandatory
        bypass_triage = bool(
            world_encounter_only
            or reminder_present
            or job_event_type is not None
            or heartbeat_action is not None
            or feed_mentioned
        )
        autonomy_enabled = True
        for event in batch:
            meta = _event_meta(event)
            if "autonomyEnabled" in meta and meta.get("autonomyEnabled") is False:
                autonomy_enabled = False
            if "autonomy_enabled" in meta and meta.get("autonomy_enabled") is False:
                autonomy_enabled = False
            if meta.get("autonomyEnabled") == "false" or meta.get("autonomy_enabled") == "false":
                autonomy_enabled = False

        if batch and all(
            bool(_event_meta(event).get("passive_only")) for event in batch
        ):
            for event_id in _heartbeat_event_ids(batch):
                release_heartbeat_event(self.store, event_id)
            return {"status": "silent", "reply": "", "usage": LLMUsage()}

        adapter = self.get_adapter(channel_type, channel_id)
        if adapter is None:
            for event_id in _heartbeat_event_ids(batch):
                release_heartbeat_event(self.store, event_id)
            self._record_audit_error(
                "actor_turn",
                RuntimeError(f"no adapter for channel {channel_type}"),
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return {"status": "error", "reply": "", "usage": LLMUsage()}

        # Soft anti-collision: natural read jitter + watch teammates typing.
        if not mandatory_reply and is_group_channel(channel_type):
            if key not in jittered_channels:
                jittered_channels.add(key)
                low, high = self.read_delay_range
                if high > 0:
                    delay = random.uniform(low, high)
                    if delay > 0:
                        await asyncio.sleep(delay)
            state = await self._safe_get_channel_state(adapter, channel_id)
            others = self._other_in_flight_speakers(
                state.get("inFlightSpeakers")
            )
            if (
                others
                and key not in waited_channels
                and self.in_flight_wait_sec > 0
            ):
                waited_channels.add(key)
                if await self._wait_for_new_ingest(self.in_flight_wait_sec):
                    return {"restart": True}
        elif channel_type == "feed" and (
            not mandatory_reply or feed_mentioned
        ):
            if key not in jittered_channels:
                jittered_channels.add(key)
                low, high = self.feed_read_delay_range
                if high > 0:
                    delay = random.uniform(low, high)
                    if delay > 0:
                        await asyncio.sleep(delay)
            state = {}
        else:
            state = {}

        decision: Any = None
        if world_encounter_only:
            trigger = (
                "world.arrival.en_route_arrived"
                if _is_world_arrival_wake_event(batch[-1])
                else "world.encounter.greet"
            )
        elif reminder_present:
            trigger = "reminder"
        elif job_event_type is not None:
            trigger = job_event_type
        elif heartbeat_action is not None:
            trigger = f"heartbeat.{heartbeat_action}"
        else:
            trigger = (
                "mandatory"
                if mandatory_reply
                else (
                    "feed_autonomous"
                    if channel_type == "feed"
                    else "autonomous"
                )
            )
        social_context = self._build_social_context(
            batch,
            channel_type=channel_type,
            channel_id=channel_id,
            channel_label=channel_label,
            mandatory_reply=mandatory_reply,
            state=state,
        )
        social_context["feed_mentioned"] = feed_mentioned

        if not mandatory_reply and not bypass_triage:
            if not autonomy_enabled and (
                is_group_channel(channel_type) or channel_type == "onebot"
            ):
                self.store.record_audit(
                    "triage",
                    channel_type=channel_type,
                    channel_id=channel_id,
                    detail={
                        "decision": "silent",
                        "reason": "autonomy_disabled",
                    },
                )
                return {"status": "silent", "reply": "", "usage": LLMUsage()}
            if (
                is_group_channel(channel_type)
                or channel_type in {"feed", "onebot"}
            ):
                recent_events = self._recent_context_events(
                    channel_type, channel_id, batch
                )
                social = getattr(self.bot_config, "social", None)
                if channel_type == "feed":
                    threshold = int(
                        getattr(
                            social,
                            "feed_reply_threshold",
                            getattr(
                                self.bot_config,
                                "feed_interest_threshold",
                                60,
                            ),
                        )
                    )
                else:
                    threshold = int(
                        getattr(
                            social,
                            "group_reply_threshold",
                            getattr(
                                self.bot_config,
                                "group_interest_threshold",
                                55,
                            ),
                        )
                    )
                decision, should_speak = await self.triage_engine.evaluate(
                    workspace=self.workspace,
                    recent_events=recent_events,
                    batch_events=batch,
                    channel_type=channel_type,
                    social_context=social_context,
                    threshold=threshold,
                    llm=self.llm_client,
                )
                self.store.record_audit(
                    "triage",
                    channel_type=channel_type,
                    channel_id=channel_id,
                    detail={
                        "interest_score": decision.interest_score,
                        "relevance_score": decision.relevance_score,
                        "social_fit": decision.social_fit,
                        "action": decision.action,
                        "reason": decision.reason,
                        "should_speak": bool(should_speak),
                        "threshold": threshold,
                        "trigger": trigger,
                    },
                )
                if (
                    channel_type == "feed"
                    and decision.action == "like_only"
                    and decision.social_fit not in SILENT_SOCIAL_FITS
                ):
                    liked_posts = await self._handle_feed_like_only(
                        batch,
                        adapter,
                        target_post_id=decision.target_post_id,
                    )
                    self.store.record_audit(
                        "triage",
                        channel_type=channel_type,
                        channel_id=channel_id,
                        detail={
                            "decision": "like_only",
                            "post_ids": liked_posts,
                            "target_post_id": decision.target_post_id,
                        },
                    )
                    return {
                        "status": "like_only",
                        "reply": "",
                        "usage": LLMUsage(),
                        "decision": decision,
                    }
                if not should_speak:
                    return {
                        "status": "silent",
                        "reply": "",
                        "usage": LLMUsage(),
                        "decision": decision,
                    }

        # Phase 2: ReAct tool loop.
        turn_kind = ""
        adapter_kinds = getattr(adapter, "_conversation_kinds", None)
        if isinstance(adapter_kinds, Mapping):
            turn_kind = str(
                adapter_kinds.get(channel_id) or ""
            ).strip().lower()
        if not turn_kind and batch:
            turn_meta = _event_meta(batch[-1])
            turn_kind = str(
                turn_meta.get("conversation_kind")
                or turn_meta.get("conversationKind")
                or ""
            ).strip().lower()
        ctx = TurnContext(
            channel_type=channel_type,
            channel_id=channel_id,
            channel_label=channel_label,
            conversation_kind=turn_kind or None,
            batch_index_to_msg_id=index_map,
            mandatory_reply=mandatory_reply,
            latest_trigger_msg_id=latest_trigger_msg_id,
            freshness_checker=(
                self._freshness_checker(
                    adapter,
                    channel_type,
                    channel_id,
                    batch,
                    latest_trigger_msg_id,
                )
                if is_group_channel(channel_type) and not mandatory_reply
                else None
            ),
            batch_events=list(batch),
            social_context=social_context,
        )
        self.current_turn_context = ctx
        self.tool_registry.set_turn_context(ctx)
        return await self._run_phase2(ctx, batch, adapter, trigger)

    async def _handle_feed_like_only(
        self,
        batch: list[Any],
        adapter: Any,
        *,
        target_post_id: str | None = None,
    ) -> list[str]:
        post_ids = _batch_post_ids(batch)
        if target_post_id is not None and str(target_post_id).strip():
            requested = str(target_post_id).strip()
            if requested not in post_ids:
                return []
            post_ids = [requested]
        elif len(post_ids) != 1:
            # Never spray likes across an entire multi-post batch when the
            # triage model did not pick a concrete target.
            return []
        liked: list[str] = []
        for post_id in post_ids:
            try:
                liker = getattr(adapter, "like_feed_post", None)
                if callable(liker):
                    result = liker(post_id)
                    if inspect.isawaitable(result):
                        await result
                    liked.append(post_id)
            except Exception as exc:  # noqa: BLE001
                self._record_audit_error(
                    "feed_like",
                    exc,
                    channel_type="feed",
                    channel_id="public_feed",
                )
        return liked

    # ------------------------------------------------------------------
    # Phase 2 helper methods
    # ------------------------------------------------------------------
    async def _call_phase2_llm(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> Any:
        attempts = (
            lambda: self.llm_client.complete(
                messages, tools=tools, json_mode=False
            ),
            lambda: self.llm_client.complete(messages, tools=tools),
            lambda: self.llm_client.complete(messages),
        )
        last_error: TypeError | None = None
        for attempt in attempts:
            try:
                result = attempt()
                if inspect.isawaitable(result):
                    result = await result
                return result
            except TypeError as exc:
                last_error = exc
                continue
        if last_error is not None:
            raise last_error
        raise TypeError("unable to invoke llm client")

    @staticmethod
    def _normalize_llm_response(result: Any) -> LLMResponse:
        if isinstance(result, LLMResponse):
            return result
        if isinstance(result, str):
            return LLMResponse(content=result)
        if isinstance(result, Mapping):
            content = result.get("content")
            raw_calls = result.get("tool_calls") or []
            calls = []
            from .llm_client import LLMToolCall

            for index, raw_call in enumerate(raw_calls):
                if isinstance(raw_call, Mapping):
                    function = raw_call.get("function") or {}
                    calls.append(
                        LLMToolCall(
                            id=str(raw_call.get("id") or f"call_{index + 1}"),
                            name=str(
                                function.get("name")
                                or raw_call.get("name")
                                or ""
                            ),
                            arguments_json=(
                                function.get("arguments")
                                if isinstance(function, Mapping)
                                else raw_call.get("arguments_json", "{}")
                            )
                            or "{}",
                        )
                    )
            raw_usage = result.get("usage")
            if isinstance(raw_usage, LLMUsage):
                usage = raw_usage
            elif isinstance(raw_usage, Mapping):
                usage = LLMUsage(
                    prompt_tokens=int(raw_usage.get("prompt_tokens", 0) or 0),
                    cached_tokens=int(raw_usage.get("cached_tokens", 0) or 0),
                    completion_tokens=int(
                        raw_usage.get("completion_tokens", 0) or 0
                    ),
                )
            else:
                usage = LLMUsage()
            return LLMResponse(
                content=str(content or ""),
                tool_calls=calls,
                usage=usage,
            )
        content = getattr(result, "content", None)
        usage = getattr(result, "usage", None)
        tool_calls = getattr(result, "tool_calls", None) or []
        return LLMResponse(
            content=str(content or ""),
            tool_calls=list(tool_calls),
            usage=usage if isinstance(usage, LLMUsage) else LLMUsage(),
            raw_reasoning_stripped=bool(
                getattr(result, "raw_reasoning_stripped", False)
            ),
        )

    @staticmethod
    def _render_turn_directive(
        *,
        channel_type: str,
        channel_label: str,
        trigger: str,
        mandatory_reply: bool,
        social_context: dict[str, Any],
        latest_meta: dict[str, Any],
        special_metas: list[dict[str, Any]] | None = None,
        group_members: Any = None,
        members_hint: str | None = None,
        world_state_enabled: bool = False,
        conversation_kind: str | None = None,
        **kwargs: Any,
    ) -> str:
        bots_since = social_context.get("bots_since_last_user", 0)
        try:
            turn_drive = int(
                social_context.get("turn_continuation_drive", 25) or 0
            )
        except (TypeError, ValueError):
            turn_drive = 25
        parts = [
            f"channel={channel_label}",
            f"type={channel_type}",
            f"trigger={trigger}",
            f"was_mentioned={'true' if mandatory_reply else 'false'}",
            f"bots_since_user={bots_since}",
            f"turn_continuation_drive={turn_drive}",
        ]
        event_type = str(
            latest_meta.get("event_type")
            or latest_meta.get("event")
            or ""
        )
        if channel_type == "feed":
            post_id = latest_meta.get("post_id")
            if not post_id:
                post = latest_meta.get("post")
                if isinstance(post, Mapping):
                    post_id = post.get("id")
            if post_id:
                parts.append(f"post_id={post_id}")
            reply = latest_meta.get("reply")
            reply_map = reply if isinstance(reply, Mapping) else {}
            reply_id = str(
                latest_meta.get("reply_id")
                or reply_map.get("id")
                or social_context.get("reply_id")
                or ""
            ).strip()
            if reply_id:
                parts.append(f"reply_id={reply_id}")
            reply_author = ""
            reply_author_obj = reply_map.get("author")
            if isinstance(reply_author_obj, Mapping):
                reply_author = str(
                    reply_author_obj.get("displayName")
                    or reply_author_obj.get("name")
                    or ""
                ).strip()
            elif isinstance(reply_author_obj, str):
                reply_author = reply_author_obj.strip()
            if not reply_author:
                reply_author = str(
                    latest_meta.get("author_name")
                    or reply_map.get("authorName")
                    or social_context.get("author_name")
                    or ""
                ).strip()
            if reply_id and reply_author:
                parts.append(f"reply_author={reply_author}")
            action = (
                "action: 在动态广场互动请调用 reply_feed_post/like_feed_post/"
                "create_feed_post；不需要互动请调用 stay_silent(reason)。"
                "禁止输出内部思考过程。"
            )
            if event_type == "feed.reply.created" and reply_id:
                author_label = reply_author or "评论者"
                action += (
                    f"\n当前看到的是 `{author_label}` 在该动态下的评论"
                    f"（`reply_id={reply_id}`）。如果你是在回应这条评论，"
                    f'请务必传入 `parent_reply_id="{reply_id}"` 挂在对方楼下'
                    "（楼中楼），不要另起新的一级评论；仅在专门评论原动态本身时"
                    "才传 `as_top_level=true`。"
                )
            meta_list = [latest_meta, *(special_metas or [])]
            feed_mention = channel_type == "feed" and (
                bool(social_context.get("feed_mentioned"))
                or bool(social_context.get("was_mentioned"))
                or bool(mandatory_reply)
                or any(
                    bool(meta.get("was_mentioned"))
                    or bool(meta.get("wasMentioned"))
                    for meta in meta_list
                    if isinstance(meta, Mapping)
                )
            )
            if feed_mention:
                action += (
                    f"\n{FEED_MENTION_DIRECTIVE}；"
                    "请根据事件类型用 reply_feed_post 回应，"
                    "不要输出内部思考过程。"
                )
        else:
            action = (
                "action: 发言请调用 send_reply(text, reply_to_index?)；"
                "不发言请调用 stay_silent(reason)。禁止输出内部思考过程。"
            )
        rendered = " | ".join(parts) + "\n" + action
        if is_group_channel(channel_type) or str(channel_type).lower() in {
            "onebot",
            "group",
        }:
            member_source = members_hint if members_hint is not None else group_members
            if member_source is None:
                for key in (
                    "member_names",
                    "group_member_names",
                    "member_list",
                    "channel_members",
                    "conversation_members",
                    "members",
                ):
                    if key in kwargs and kwargs.get(key) is not None:
                        member_source = kwargs.get(key)
                        break
            if member_source is None:
                for container in (social_context, latest_meta):
                    if not isinstance(container, Mapping):
                        continue
                    for key in (
                        "group_members",
                        "members",
                        "conversation_members",
                        "member_names",
                        "members_hint",
                    ):
                        if container.get(key) is not None:
                            member_source = container.get(key)
                            break
                    if member_source is not None:
                        break
            members_part = _format_group_members_hint(member_source)
            rendered += (
                "\n"
                f"当前所在会话：{channel_label}（{members_part}"
                "调用 send_reply 会直接发往本群）。"
                "你可以自然延续在私聊或其他群的记忆，但要分清此刻正身处哪一个群、"
                "在场都有谁，不要把当前群名或成员搞混。"
            )
            if GROUP_NON_REPEAT_DIRECTIVE not in rendered:
                rendered += "\n" + GROUP_NON_REPEAT_DIRECTIVE
        if is_group_channel(channel_type) or channel_type in {"feed", "onebot"}:
            rendered = (
                rendered
                + "\n"
                + turn_continuation_instruction(turn_drive)
            )
        heartbeat_action = latest_meta.get("heartbeat_action")
        if not heartbeat_action and event_type.startswith("heartbeat."):
            heartbeat_action = event_type.split(".", 1)[1]
        if heartbeat_action == "post_feed":
            rendered += (
                "\n[自主生活心跳 post_feed] 这是外部生活灵感触发，不是普通聊天。"
                "如果此刻确实有一闪而过、自然想分享的生活灵感，请调用 "
                "create_feed_post 发一条轻松自然的原创动态；"
                "如果觉得不必发或没有真实灵感，请调用 stay_silent(reason) "
                "允许临场反悔，绝不硬发。"
            )
        elif heartbeat_action == "browse_feed":
            rendered += (
                "\n[自主生活心跳 browse_feed] 可以自然浏览动态广场：看到真正"
                "有共鸣的动态可调用 like_feed_post 或 reply_feed_post；"
                "没有兴趣请调用 stay_silent(reason)。"
            )
        elif heartbeat_action == "proactive_dm":
            rendered += (
                "\n[自主生活心跳 proactive_dm] 如果此刻真的有想和主人分享的事，"
                "请调用 send_reply 发一条自然轻松的私聊问候或分享；"
                "如果觉得无需打扰，请调用 stay_silent(reason)。"
            )
        directive_metas = (
            list(special_metas)
            if special_metas is not None
            else [latest_meta]
        )
        if _is_world_arrival_wake_meta(latest_meta):
            place_name = str(
                latest_meta.get("place_name")
                or latest_meta.get("placeName")
                or "现场"
            ).strip() or "现场"
            summary = str(
                latest_meta.get("onsite_summary")
                or latest_meta.get("onsiteSummary")
                or ""
            ).strip()
            rendered += (
                f"\n[赶路到场] 你已自动到达「{place_name}」。"
                f"{summary} 可以自然在现场冒头打个招呼或对眼前画面做出反应；"
                "如果觉得不必打扰也可调用 stay_silent(reason)。"
            )
        elif (
            latest_meta.get("world_encounter_greet")
            or str(latest_meta.get("trigger") or "")
            == "world.encounter.greet"
            or event_type == "world.encounter.greet"
        ):
            place_name = str(
                latest_meta.get("place_name")
                or latest_meta.get("placeName")
                or "附近"
            ).strip() or "附近"
            world_conv_id = str(
                latest_meta.get("world_conversation_id")
                or latest_meta.get("worldConversationId")
                or ""
            ).strip()
            if world_conv_id or channel_type in {
                CHANNEL_GROUP,
                "catchat_group",
                "clawchat_group",
            }:
                rendered += (
                    f"\n[同地偶遇] 你刚好在「{place_name}」碰见了用户，"
                    "可以自然顺嘴在现场临时群里打声招呼，如果正在忙或"
                    "没必要也可以调用 stay_silent(reason) 不打扰。这是"
                    "偶遇机会，不是对方发来的消息；不要假装对方先开口，"
                    "也不要发到无关普通群聊。"
                )
            else:
                rendered += (
                    f"\n[同地偶遇] 你刚好在「{place_name}」碰见了用户，"
                    "可以自然顺嘴在私聊打声招呼，如果正在忙或没必要也可以"
                    "调用 stay_silent(reason) 不打扰。这是偶遇机会，不是对方"
                    "发来的私聊消息；不要假装对方先开口，也不要发到无关群聊。"
                )
        resolved_conversation_kind = str(
            conversation_kind
            or latest_meta.get("conversation_kind")
            or latest_meta.get("conversationKind")
            or ""
        ).strip().lower()
        if resolved_conversation_kind == "world":
            rendered += (
                "\n[现场临时群] 当前会话是由面对面同处自动拉起的现场"
                "临时群，只用于眼前现场的自然交流，不要当作普通群聊。"
            )
        elif world_state_enabled and is_group_channel(channel_type):
            rendered += (
                "\n[普通群聊] 当前是普通群聊，不是面对面的物理现场；"
                "不要用 send_reply 的 scene_action 演线下动作，普通群聊"
                "不会生成世界现场群。若这轮真实发生位置/活动变化，或你"
                "当前状态为空/过期而需要说明自己在哪里、在做什么，"
                "请用 update_my_presence 上报；只在群文字里说不会更新状态。"
            )
        reminder_meta = next(
            (meta for meta in directive_metas if _is_reminder_meta(meta)),
            None,
        )
        if reminder_meta is not None:
            rendered += (
                "\n[定时提醒到期] 这是用户之前托付的提醒。请用你自己的自然口吻，"
                "在原渠道发一条提醒用户的消息（调用 send_reply），"
                "把提醒内容自然表达出来，不要机械复读系统文案。"
            )
        job_meta = None
        for meta in reversed(directive_metas):
            if _job_event_type_from_meta(meta) is not None:
                job_meta = meta
                break
        if job_meta is not None:
            job_id = job_meta.get("job_id")
            title = job_meta.get("title")
            status = job_meta.get("status")
            exit_code = job_meta.get("exit_code")
            output_tail = str(
                job_meta.get("output_tail") or ""
            )[:600]
            rendered += (
                f"\n[后台任务结果] job_id={job_id} | title={title} | "
                f"status={status} | exit_code={exit_code} | "
                f"output_tail={output_tail}\n"
                "这是后台任务结束汇报：请结合任务标题、状态、退出码与输出尾部，"
                "用自然口吻调用 send_reply 向用户汇报结果（成功说明产出，"
                "失败或超时说明原因），不要泄露内部思考过程。"
                "如果任务产出了新图片需要分享，每张新图只需通过 "
                "send_reply(image_path=...) 发送一次，不要复制改名或重复发送同一张图。"
            )
        return rendered

    async def _resolve_group_member_names(
        self,
        adapter: Any,
        ctx: TurnContext,
        latest_meta: Mapping[str, Any] | None = None,
    ) -> list[str]:
        found: list[str] = []

        def add(value: Any) -> None:
            for name in _extract_member_names(value):
                if name not in found:
                    found.append(name)

        if isinstance(latest_meta, Mapping):
            for key in (
                "group_members",
                "members",
                "conversation_members",
                "member_names",
            ):
                if latest_meta.get(key):
                    add(latest_meta.get(key))
            conversation = latest_meta.get("conversation")
            if isinstance(conversation, Mapping):
                add(conversation.get("members"))
        if found or adapter is None:
            return found
        # Prefer adapter conversation caches populated by inbound frames or
        # previous conversation-list fetches.
        for attr in (
            "_conversation_members",
            "conversation_members",
            "_members_cache",
            "members_cache",
        ):
            cache = getattr(adapter, attr, None)
            if isinstance(cache, Mapping):
                if ctx.channel_id in cache:
                    add(cache.get(ctx.channel_id))
                    if found:
                        return found
                for value in cache.values():
                    if (
                        isinstance(value, Mapping)
                        and str(value.get("id") or "") == str(ctx.channel_id)
                    ):
                        add(value.get("members"))
                        if found:
                            return found
        conversations: Any = None
        getter = getattr(adapter, "get_conversations", None)
        if callable(getter):
            try:
                result = getter()
                if inspect.isawaitable(result):
                    result = await result
                if isinstance(result, Mapping) and isinstance(
                    result.get("conversations"), list
                ):
                    result = result["conversations"]
                if isinstance(result, list):
                    conversations = result
            except Exception:  # noqa: BLE001 - member hint is best effort
                conversations = None
        if conversations is None:
            attr = getattr(adapter, "conversations", None)
            if isinstance(attr, Mapping):
                conversations = list(attr.values())
            elif isinstance(attr, list):
                conversations = attr
        if isinstance(conversations, list):
            for conv in conversations:
                if (
                    isinstance(conv, Mapping)
                    and str(conv.get("id") or "") == str(ctx.channel_id)
                ):
                    add(conv.get("members"))
                    break
        return found

    async def _run_phase2(
        self,
        ctx: TurnContext,
        batch: list[Any],
        adapter: Any,
        trigger: str,
    ) -> dict[str, Any]:
        async with self._turn_lock:
            self._phase2_active = True
            try:
                return await self._run_phase2_inner(
                    ctx, batch, adapter, trigger
                )
            finally:
                self._phase2_active = False

    async def _run_phase2_inner(
        self,
        ctx: TurnContext,
        batch: list[Any],
        adapter: Any,
        trigger: str,
    ) -> dict[str, Any]:
        turn_start_ms = _now_ms()
        self._ensure_initial_epoch()
        try:
            ctx.occurred_at = turn_start_ms
        except Exception:  # noqa: BLE001, S110 - test doubles
            pass
        heartbeat_event_ids = _heartbeat_event_ids(batch)
        self.store.increment_turns()
        typing_attempted = False
        if (
            adapter is not None
            and ctx.channel_type != "feed"
            and bool(ctx.mandatory_reply)
        ):
            setter = getattr(adapter, "set_typing", None)
            if callable(setter):
                typing_attempted = True
                try:
                    result = setter(ctx.channel_id, True)
                    if inspect.isawaitable(result):
                        await result
                except Exception as exc:  # noqa: BLE001
                    self._record_audit_error(
                        "typing",
                        exc,
                        channel_type=ctx.channel_type,
                        channel_id=ctx.channel_id,
                    )
        try:
            latest_meta = _event_meta(batch[-1]) if batch else {}
            special_info = _special_batch_event_info(batch)
            special_metas = list(special_info["special_metas"])
            directive_meta = (
                special_metas[-1] if special_metas else latest_meta
            )
            directive_kwargs: dict[str, Any] = {
                "channel_type": ctx.channel_type,
                "channel_label": ctx.channel_label,
                "trigger": trigger,
                "mandatory_reply": ctx.mandatory_reply,
                "social_context": ctx.social_context,
                "latest_meta": directive_meta,
            }
            if special_metas:
                directive_kwargs["special_metas"] = special_metas
            directive_kwargs["world_state_enabled"] = self.world_state_enabled
            if ctx.conversation_kind:
                directive_kwargs["conversation_kind"] = ctx.conversation_kind
            if is_group_channel(ctx.channel_type) or str(ctx.channel_type).lower() in {"onebot", "group"}:
                directive_kwargs["group_members"] = (
                    await self._resolve_group_member_names(
                        adapter, ctx, latest_meta
                    )
                )
            directive = self._render_turn_directive(**directive_kwargs)
            running_jobs = await self._running_jobs_snapshot()
            social = getattr(self.bot_config, "social", None)
            try:
                turn_drive = int(
                    getattr(social, "turn_continuation_drive", 25) or 0
                )
            except (TypeError, ValueError):
                turn_drive = 25
            world_now_ms = _now_ms()
            world_view = await self._safe_get_world_view(adapter)
            self._check_pending_realign_alias(
                adapter, world_view, ctx, world_now_ms
            )
            recent_world_notices = await self._consume_world_notices(
                adapter, world_now_ms
            )
            realign_places, realign_meta = await self._maybe_fetch_realign_places(
                adapter, batch, world_view, ctx
            )
            messages = PromptBuilder.build_messages(
                self.store,
                batch,
                turn_directive=directive,
                now_ms=world_now_ms,
                timezone=self.effective_timezone(),
                running_jobs=running_jobs,
                turn_continuation_drive=turn_drive,
                world_view=world_view,
                world_state_enabled=self.world_state_enabled,
                recent_notices=recent_world_notices,
                realign_places=realign_places or None,
            )
            tools = self.tool_registry.export_tools()
            usage = LLMUsage()
            last_usage = LLMUsage()
            final_text = ""
            epoch = self.store.get_current_epoch()
            epoch_id = int(epoch.epoch_id) if epoch is not None else 0
            for iteration in range(self.max_tool_iterations):
                try:
                    raw_response = await self._call_phase2_llm(messages, tools)
                    response = self._normalize_llm_response(raw_response)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    self._record_audit_error(
                        "llm_call",
                        exc,
                        channel_type=ctx.channel_type,
                        channel_id=ctx.channel_id,
                        detail={"iteration": iteration + 1},
                    )
                    break
                call_usage = response.usage or LLMUsage()
                last_usage = call_usage
                usage = LLMUsage(
                    prompt_tokens=usage.prompt_tokens + call_usage.prompt_tokens,
                    cached_tokens=usage.cached_tokens + call_usage.cached_tokens,
                    completion_tokens=(
                        usage.completion_tokens + call_usage.completion_tokens
                    ),
                )
                tool_calls = list(response.tool_calls or [])
                self.store.record_audit(
                    "llm_call",
                    channel_type=ctx.channel_type,
                    channel_id=ctx.channel_id,
                    prompt_tokens=call_usage.prompt_tokens,
                    cached_tokens=call_usage.cached_tokens,
                    completion_tokens=call_usage.completion_tokens,
                    detail={
                        "iteration": iteration + 1,
                        "epoch_id": epoch_id,
                        "trigger": trigger,
                        "tool_calls": [call.name for call in tool_calls],
                        "raw_reasoning_stripped": response.raw_reasoning_stripped,
                    },
                )
                content = response.content or ""
                if content:
                    final_text = content
                if not tool_calls:
                    break
                normalized_calls: list[dict[str, Any]] = []
                call_specs: list[tuple[Any, str, str]] = []
                for index, call in enumerate(tool_calls):
                    call_id = str(call.id or f"call_{iteration + 1}_{index + 1}")
                    name = str(call.name or "")
                    args_json = (
                        call.arguments_json
                        if isinstance(call.arguments_json, str)
                        else json.dumps(
                            call.arguments_json,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                    )
                    normalized_calls.append(
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": args_json},
                        }
                    )
                    call_specs.append((call, call_id, args_json))
                self.store.append_event(
                    channel_type=ctx.channel_type,
                    channel_id=ctx.channel_id,
                    channel_label=ctx.channel_label,
                    role="assistant",
                    sender_type="self",
                    sender_id=self.bot_id,
                    sender_name=self.display_name,
                    content=content,
                    tool_calls=normalized_calls,
                    visibility="internal_tool",
                    meta={"turn_tool_call": True, "iteration": iteration + 1},
                )
                messages.append(
                    {
                        "role": "assistant",
                        "content": content,
                        "tool_calls": normalized_calls,
                    }
                )
                for call, call_id, args_json in call_specs:
                    skipped = ctx.declined
                    blocked_bg_wait = (
                        not skipped
                        and ctx.background_job_started
                        and call.name
                        in {"run_shell", "get_job_output", "list_jobs"}
                    )
                    if skipped:
                        # Every tool_call_id in the assistant message must be
                        # closed with a role="tool" event, otherwise the next
                        # request is rejected by OpenAI-compatible APIs (400).
                        result_str = json.dumps(
                            {
                                "ok": False,
                                "skipped": True,
                                "reason": "turn_declined",
                            },
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                    elif blocked_bg_wait:
                        ctx.background_wait_blocked_count += 1
                        result_str = json.dumps(
                            {
                                "ok": False,
                                "error": "background_job_wait_blocked",
                                "message": (
                                    "后台任务已异步启动，严禁在本轮使用 "
                                    "run_shell/sleep、get_job_output 或 list_jobs "
                                    "做同步等待或轮询。请立即调用 send_reply 简短回复用户"
                                    "并结束本轮；任务完成后系统会自动推送 [后台任务汇报]。"
                                ),
                            },
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                        self.store.record_audit(
                            "background_wait_blocked",
                            channel_type=ctx.channel_type,
                            channel_id=ctx.channel_id,
                            detail={
                                "tool": call.name,
                                "blocked_count": ctx.background_wait_blocked_count,
                                "job_ids": list(ctx.background_job_ids),
                            },
                        )
                    else:
                        result_str = await self.tool_registry.execute(
                            call.name, args_json, ctx
                        )
                        if call.name in {"start_background_job", "run_shell"}:
                            parsed_bg: Any = None
                            if isinstance(result_str, Mapping):
                                parsed_bg = result_str
                            else:
                                try:
                                    parsed_bg = json.loads(result_str)
                                except (TypeError, ValueError):
                                    parsed_bg = None
                            promoted = (
                                call.name == "start_background_job"
                                or bool(
                                    isinstance(parsed_bg, Mapping)
                                    and parsed_bg.get("promoted_to_background")
                                )
                            )
                            if (
                                promoted
                                and isinstance(parsed_bg, Mapping)
                                and parsed_bg.get("ok") is True
                            ):
                                ctx.background_job_started = True
                                job_id = parsed_bg.get("job_id")
                                if job_id:
                                    ctx.background_job_ids.append(str(job_id))
                        if (
                            call.name == "update_my_presence"
                            and realign_meta is not None
                        ):
                            parsed_pres: Any = None
                            if isinstance(result_str, Mapping):
                                parsed_pres = result_str
                            else:
                                try:
                                    parsed_pres = json.loads(result_str)
                                except (TypeError, ValueError):
                                    parsed_pres = None
                            if (
                                isinstance(parsed_pres, Mapping)
                                and parsed_pres.get("ok") is not False
                                and not parsed_pres.get("error")
                            ):
                                try:
                                    parsed_call_args = json.loads(args_json)
                                except (TypeError, ValueError):
                                    parsed_call_args = {}
                                if not isinstance(parsed_call_args, Mapping):
                                    parsed_call_args = {}
                                view_after = (
                                    parsed_pres.get("view")
                                    if isinstance(
                                        parsed_pres.get("view"), Mapping
                                    )
                                    else parsed_pres
                                )
                                target_pid = str(
                                    parsed_call_args.get("place_id")
                                    or parsed_call_args.get("placeId")
                                    or (
                                        view_after.get("destinationPlaceId")
                                        if isinstance(view_after, Mapping)
                                        else ""
                                    )
                                    or (
                                        view_after.get("placeId")
                                        if isinstance(view_after, Mapping)
                                        else ""
                                    )
                                    or ""
                                ).strip()
                                src_pid = str(
                                    realign_meta.get("source_place_id") or ""
                                ).strip()
                                if target_pid and src_pid and target_pid != src_pid:
                                    cand_names = realign_meta.get(
                                        "candidate_names"
                                    ) or {}
                                    target_name = str(
                                        cand_names.get(target_pid)
                                        or parsed_call_args.get("destination")
                                        or parsed_call_args.get("location")
                                        or ""
                                    ).strip()
                                    pending_entry = {
                                        "source_place_id": src_pid,
                                        "source_name": realign_meta.get(
                                            "source_name"
                                        )
                                        or "",
                                        "target_place_id": target_pid,
                                        "target_name": target_name,
                                        "user_id": realign_meta.get("user_id"),
                                        "excerpts": list(
                                            realign_meta.get("excerpts") or []
                                        ),
                                        "channel_type": realign_meta.get(
                                            "channel_type"
                                        ),
                                        "channel_id": realign_meta.get(
                                            "channel_id"
                                        ),
                                        "created_at_ms": _now_ms(),
                                    }
                                    move_state = str(
                                        parsed_call_args.get("movement_state")
                                        or parsed_call_args.get("movementState")
                                        or (
                                            view_after.get("movementState")
                                            if isinstance(view_after, Mapping)
                                            else ""
                                        )
                                        or ""
                                    ).strip().lower()
                                    if move_state != "en_route":
                                        check_view: Any = view_after
                                        if not (
                                            isinstance(check_view, Mapping)
                                            and any(
                                                k in check_view
                                                for k in (
                                                    "physicalCompanions",
                                                    "physical_companions",
                                                    "physicalScene",
                                                    "physical_scene",
                                                    "nearbyActors",
                                                    "nearby_actors",
                                                )
                                            )
                                        ):
                                            check_view = (
                                                await self._safe_get_world_view(
                                                    adapter
                                                )
                                            )
                                        if is_user_colocated_in_world_view(
                                            check_view,
                                            user_id=realign_meta.get("user_id"),
                                        ):
                                            self._pending_realign_alias = None
                                            self._schedule_realign_alias_judge(
                                                adapter, pending_entry
                                            )
                                    else:
                                        self._pending_realign_alias = (
                                            pending_entry
                                        )
                    if (
                        not skipped
                        and not blocked_bg_wait
                        and heartbeat_event_ids
                        and call.name
                        in {
                            "create_feed_post",
                            "send_to_channel",
                            "send_reply",
                        }
                    ):
                        parsed_result: Any = None
                        if isinstance(result_str, Mapping):
                            parsed_result = result_str
                        else:
                            try:
                                parsed_result = json.loads(result_str)
                            except (TypeError, ValueError):
                                parsed_result = None
                        if (
                            isinstance(parsed_result, Mapping)
                            and parsed_result.get("ok") is True
                            and not parsed_result.get("error")
                        ):
                            settle_kind = (
                                "post_feed"
                                if call.name == "create_feed_post"
                                else "proactive_dm"
                            )
                            for event_id in heartbeat_event_ids:
                                if (
                                    heartbeat_pending_action(
                                        self.store, event_id
                                    )
                                    == settle_kind
                                ):
                                    settle_heartbeat_event(
                                        self.store,
                                        event_id,
                                        kind=settle_kind,
                                    )
                                    break
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "name": call.name,
                            "content": result_str,
                        }
                    )
                    self.store.append_event(
                        channel_type=ctx.channel_type,
                        channel_id=ctx.channel_id,
                        channel_label=ctx.channel_label,
                        role="tool",
                        sender_type="system",
                        sender_id="tool",
                        sender_name=call.name,
                        content=result_str,
                        tool_call_id=call_id,
                        tool_name=call.name,
                        visibility="internal_tool",
                        meta={
                            "turn_tool_result": True,
                            "iteration": iteration + 1,
                            "skipped": skipped,
                        },
                    )
                if ctx.declined:
                    break
                if ctx.background_job_started and (
                    ctx.sent_count > 0
                    or ctx.background_wait_blocked_count >= 2
                ):
                    break
                if (
                    trigger
                    in {
                        "world.encounter.greet",
                        "world.arrival.en_route_arrived",
                    }
                    and ctx.sent_count > 0
                ):
                    break

            # turn_sent_guard:
            reply_text = ""
            if ctx.sent_count > 0:
                reply_text = ctx.last_sent_text or ""
            elif ctx.declined:
                reply_text = ""
            elif ctx.mandatory_reply:
                if str(final_text or "").strip():
                    fallback = await self.chat_tools.send_reply(final_text, ctx)
                    if isinstance(fallback, Mapping) and fallback.get("ok"):
                        reply_text = ctx.last_sent_text or ""
                    else:
                        reply_text = ""
                else:
                    reply_text = ""
            elif trigger in {
                "world.encounter.greet",
                "world.arrival.en_route_arrived",
            }:
                stripped_final = str(final_text or "").strip()
                if stripped_final:
                    fallback = await self.chat_tools.send_reply(
                        stripped_final, ctx
                    )
                    if isinstance(fallback, Mapping) and fallback.get("ok"):
                        reply_text = ctx.last_sent_text or ""
                    else:
                        reply_text = ""
                else:
                    reply_text = ""
            else:
                stripped_final = str(final_text or "").strip()
                if (
                    stripped_final
                    and is_group_channel(ctx.channel_type)
                    and not str(trigger or "").startswith("heartbeat.")
                ):
                    scrub = scrub_outbound_text(final_text)
                    if scrub.clean_text is None:
                        self.store.record_audit(
                            "leak_suppressed",
                            channel_type=ctx.channel_type,
                            channel_id=ctx.channel_id,
                            detail={
                                "reason": scrub.suppressed_reason,
                                "stripped_think": scrub.stripped_think,
                                "trigger": trigger,
                                "tool": "group_bare_text_guard",
                            },
                        )
                        self.store.record_audit(
                            "triage",
                            channel_type=ctx.channel_type,
                            channel_id=ctx.channel_id,
                            detail={
                                "decision": "autonomous_bare_text_ignored",
                                "preview": stripped_final[:160],
                                "trigger": trigger,
                                "reason": "leak_suppressed",
                            },
                        )
                        reply_text = ""
                    else:
                        fallback = await self.chat_tools.send_reply(
                            scrub.clean_text, ctx
                        )
                        if isinstance(fallback, Mapping) and fallback.get(
                            "ok"
                        ):
                            reply_text = ctx.last_sent_text or ""
                        else:
                            reply_text = ""
                else:
                    # Autonomous feed/other bare text is NEVER sent outbound.
                    preview = final_text[:160]
                    self.store.record_audit(
                        "triage",
                        channel_type=ctx.channel_type,
                        channel_id=ctx.channel_id,
                        detail={
                            "decision": "autonomous_bare_text_ignored",
                            "preview": preview,
                            "trigger": trigger,
                        },
                    )
                    reply_text = ""
            fallback_extractor = getattr(
                self, "world_fallback_extractor", None
            )
            event_extract_enabled = bool(
                getattr(
                    fallback_extractor,
                    "event_extract_enabled",
                    getattr(self, "world_event_extract_enabled", True),
                )
            )
            user_presence_fallback_enabled = bool(
                getattr(
                    fallback_extractor,
                    "user_presence_fallback_enabled",
                    getattr(
                        getattr(self, "runtime_config", None),
                        "world_user_presence_fallback_enabled",
                        True,
                    ),
                )
            )
            onsite_leave_fallback_enabled = bool(
                getattr(
                    fallback_extractor,
                    "onsite_leave_fallback_enabled",
                    getattr(
                        getattr(self, "runtime_config", None),
                        "world_onsite_leave_fallback_enabled",
                        True,
                    ),
                )
            )
            if (
                self.world_state_enabled
                and (
                    self.world_fallback_enabled
                    or event_extract_enabled
                    or user_presence_fallback_enabled
                    or onsite_leave_fallback_enabled
                )
                and fallback_extractor is not None
            ):
                try:
                    user_info = self._last_user_turn_info(batch)
                    fallback_extractor.maybe_schedule(
                        ctx=ctx,
                        bot_text=reply_text,
                        user_text=user_info.get("text", ""),
                        turn_start_ms=turn_start_ms,
                        occurred_at=getattr(
                            ctx, "last_sent_created_at", None
                        )
                        or getattr(ctx, "occurred_at", None)
                        or turn_start_ms,
                        user_id=user_info.get("sender_id") or None,
                        source_message_id=user_info.get(
                            "source_message_id"
                        ),
                        event_source_message_id=getattr(
                            ctx, "last_sent_message_id", None
                        ),
                        conversation_id=ctx.channel_id,
                        channel_type=ctx.channel_type,
                        world_view=world_view,
                    )
                except Exception as exc:  # noqa: BLE001 - fallback is best effort
                    self._record_audit_error(
                        "world_fallback",
                        exc,
                        channel_type=ctx.channel_type,
                        channel_id=ctx.channel_id,
                    )
            return {
                "status": "spoke" if (ctx.sent_count > 0 or reply_text) else (
                    "silent" if ctx.declined or not reply_text else "spoke"
                ),
                "reply": reply_text,
                "usage": last_usage,
                "sent_count": ctx.sent_count,
                "declined": ctx.declined,
            }
        finally:
            for event_id in heartbeat_event_ids:
                release_heartbeat_event(self.store, event_id)
            if typing_attempted:
                setter = getattr(adapter, "set_typing", None)
                if callable(setter):
                    try:
                        result = setter(ctx.channel_id, False)
                        if inspect.isawaitable(result):
                            await result
                    except Exception:  # noqa: BLE001, S110
                        pass

    # ------------------------------------------------------------------
    # CLI / control-bus API
    # ------------------------------------------------------------------
    async def run_skill_command(
        self,
        *,
        slug: str,
        content: str,
        instructions: str = "",
        command: str = "",
        context: Any = None,
    ) -> dict[str, Any]:
        """Inject a real SKILL TRIGGER turn into the actor for a slash skill."""

        ctx = dict(context) if isinstance(context, Mapping) else {}
        conv_id = str(
            ctx.get("conversationId")
            or ctx.get("conversation_id")
            or ctx.get("conv_id")
            or ctx.get("convId")
            or ""
        ).strip()
        conv_type = str(
            ctx.get("conversationType")
            or ctx.get("conversation_type")
            or ctx.get("conv_type")
            or ""
        ).strip().lower()
        sender_name = str(
            ctx.get("senderName")
            or ctx.get("sender_name")
            or ctx.get("userDisplayName")
            or ctx.get("user_display_name")
            or ""
        ).strip() or "主人"
        sender_id = str(
            ctx.get("userId")
            or ctx.get("user_id")
            or ctx.get("senderId")
            or ctx.get("sender_id")
            or sender_name
        ).strip() or sender_name
        explicit_label = str(
            ctx.get("channelLabel")
            or ctx.get("channel_label")
            or ""
        ).strip()
        if conv_id and conv_type == "direct":
            channel_type = CHANNEL_DIRECT
            channel_id = conv_id
            channel_label = explicit_label or f"私聊「{sender_name}」"
        elif conv_id and conv_type == "group":
            channel_type = CHANNEL_GROUP
            channel_id = conv_id
            channel_label = explicit_label or "群聊"
        else:
            channel_type = "cli"
            channel_id = "terminal"
            channel_label = explicit_label or "终端 CLI"
        extra = str(instructions or "").strip()
        skill_body = str(content or "").strip()
        skill_prompt = (
            "[SKILL TRIGGER]\n"
            f"请严格按照技能「{slug}」的指引完成用户请求。\n\n"
            f"{skill_body}\n\n"
            f"用户补充说明：{extra or '（无补充说明）'}"
        )
        envelope = InboundEnvelope(
            channel_type=channel_type,  # type: ignore[arg-type]
            channel_id=channel_id,
            channel_label=channel_label,
            external_msg_id=f"skill-{slug}-{uuid.uuid4().hex}",
            sender_type="user",
            sender_id=sender_id,
            sender_name=sender_name,
            text=skill_prompt,
            was_mentioned=True,
            is_mandatory_reply=True,
            is_direct_addressed=True,
            meta={"skill_slug": slug, "slash_skill": True},
        )
        ingest_result: Any = self.ingest_event(envelope)
        if inspect.isawaitable(ingest_result):
            ingest_result = await ingest_result
        if isinstance(ingest_result, tuple) and len(ingest_result) >= 2:
            seq = int(ingest_result[0] or 0)
            inserted = bool(ingest_result[1])
        elif isinstance(ingest_result, Mapping):
            seq = int(
                ingest_result.get("seq")
                or ingest_result.get("event_seq")
                or 0
            )
            inserted = bool(ingest_result.get("inserted", seq > 0))
        else:
            try:
                seq = int(ingest_result or 0)
            except (TypeError, ValueError):
                seq = 0
            inserted = seq > 0
        if self._loop_task is None or self._loop_task.done():
            try:
                await self._process_pending_batches()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep slash receipt usable
                self._record_audit_error(
                    "skill_command",
                    exc,
                    channel_type=channel_type,
                    channel_id=channel_id,
                )
        return {
            "ok": True,
            "woken": True,
            "queued": True,
            "seq": seq,
            "inserted": inserted,
            "skillSlug": slug,
            "channelType": channel_type,
            "channelId": channel_id,
            "channelLabel": channel_label,
            "command": str(command or ""),
        }

    async def run_cli_turn(
        self, text: str, sender_name: str = "owner"
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        turn_id = uuid.uuid4().hex
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._cli_waiters[turn_id] = future
        envelope = InboundEnvelope(
            channel_type="cli",
            channel_id="terminal",
            channel_label="终端 CLI",
            external_msg_id=f"cli-turn-{turn_id}",
            sender_type="user",
            sender_id=sender_name,
            sender_name=sender_name,
            text=str(text),
            was_mentioned=False,
            is_mandatory_reply=True,
            meta={"cli_turn_id": turn_id},
        )
        try:
            self.ingest_event(envelope)
            if self._loop_task is None or self._loop_task.done():
                await self._process_pending_batches()
            return await asyncio.wait_for(future, timeout=180.0)
        finally:
            self._cli_waiters.pop(turn_id, None)

    def get_status(self) -> dict[str, Any]:
        epoch = self.store.get_current_epoch()
        epoch_id = int(epoch.epoch_id) if epoch is not None else 0
        last_seq = int(self.store.get_last_processed_seq())
        estimated = 0
        try:
            messages = PromptBuilder.build_messages(
                self.store, [], turn_directive=None
            )
            estimated = int(self.compressor.estimate_tokens(messages))
        except Exception:  # noqa: BLE001
            estimated = 0
        try:
            hit_stats = self.store.get_cache_hit_stats(20)
            hit_rate = float(hit_stats.get("hit_rate", 0.0))
        except Exception:  # noqa: BLE001
            hit_rate = 0.0
        try:
            active_skills = len(self.skill_manager.list_skills())
        except Exception:  # noqa: BLE001
            active_skills = 0
        try:
            total_turns = int(self.store.get_state("total_turns", "0") or 0)
        except Exception:  # noqa: BLE001
            total_turns = 0
        social = getattr(self.bot_config, "social", None)
        social_view = {
            "groupReplyThreshold": int(
                getattr(social, "group_reply_threshold", 55)
            ),
            "feedReplyThreshold": int(
                getattr(social, "feed_reply_threshold", 60)
            ),
            "turnContinuationDrive": int(
                getattr(social, "turn_continuation_drive", 25)
            ),
            "proactiveFeedPostDrive": int(
                getattr(social, "proactive_feed_post_drive", 25)
            ),
            "proactiveDmDrive": int(getattr(social, "proactive_dm_drive", 15)),
        }
        return {
            "botId": self.bot_id,
            "displayName": self.display_name,
            "epochId": epoch_id,
            "lastProcessedSeq": last_seq,
            "totalTurns": total_turns,
            "estimatedTokens": estimated,
            "contextWindow": int(self.llm_config.context_window_tokens),
            "cacheHitRate": hit_rate,
            "activeSkills": active_skills,
            "llmProvider": str(getattr(self.llm_config, "provider", "") or ""),
            "llmModel": str(getattr(self.llm_config, "model", "") or ""),
            "triageModel": str(
                getattr(self.llm_config, "triage_model", "") or ""
            ),
            "timezone": self.effective_timezone(),
            "social": social_view,
            "runningJobs": self._sync_item_count(
                "job_manager",
                ("list_running_jobs", "list_running", "list_jobs"),
            ),
            "activeReminders": self._sync_item_count(
                "reminder_scheduler",
                ("list_active", "list_reminders"),
            ),
        }

    async def execute_command(
        self, command: str, args: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        arguments = dict(args or {})
        command = str(command or "").strip()
        if command == "memory":
            return {
                "ok": True,
                "memory": self.workspace.read_memory_md(),
                "user": self.workspace.read_user_md(),
            }
        if command == "skills_list":
            return {"ok": True, "skills": self.skill_manager.list_skills()}
        if command == "skills_show":
            slug = str(arguments.get("slug") or "")
            content = self.skill_manager.read_skill(slug)
            if content is None:
                return {
                    "ok": False,
                    "error": "skill_not_found",
                    "slug": slug,
                }
            return {"ok": True, "slug": slug, "content": content}
        if command == "skills_audit":
            report = self.skill_manager.audit_skills()
            result = dict(report)
            result["ok"] = True
            result["report"] = report
            self.store.record_audit(
                "skill_op", detail={"operation": "command_skills_audit"}
            )
            return result
        if command == "skills_archive":
            slug = str(arguments.get("slug") or "")
            reason = str(arguments.get("reason") or "")
            result = self.skill_manager.archive_skill(slug, reason)
            self.store.record_audit(
                "skill_op",
                detail={
                    "operation": "command_skills_archive",
                    "slug": slug,
                    "status": result.get("status"),
                },
            )
            return result
        if command == "skills_delete":
            slug = str(arguments.get("slug") or "")
            result = self.skill_manager.delete_skill(slug)
            self.store.record_audit(
                "skill_op",
                detail={
                    "operation": "command_skills_delete",
                    "slug": slug,
                    "status": result.get("status"),
                },
            )
            return result
        if command in {"curate", "memory_curate"}:
            curator = getattr(self, "memory_curator", None)
            if curator is None:
                return {
                    "ok": False,
                    "error": "curator_unavailable",
                    "message": "记忆整理器不可用",
                }
            return await curator.curate_date(
                date=arguments.get("date"),
                force=bool(arguments.get("force", False)),
            )
        if command == "compact":
            try:
                compacted = await self.compressor.maybe_compact(
                    self.store,
                    self.workspace,
                    self.skill_manager,
                    self.llm_client,
                    self.llm_config,
                    force=True,
                )
            except TypeError:
                compacted = await self.compressor.maybe_compact(
                    self.store,
                    self.workspace,
                    self.skill_manager,
                    self.llm_client,
                    self.llm_config,
                )
            return {"ok": True, "compacted": bool(compacted)}
        return {
            "ok": False,
            "error": "unknown_command",
            "message": f"unknown command: {command}",
        }

    # ------------------------------------------------------------------
    # Auditing helpers
    # ------------------------------------------------------------------
    def _record_audit_error(
        self,
        kind: str,
        exc: BaseException,
        *,
        channel_type: str | None = None,
        channel_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        try:
            payload = {
                "kind": kind,
                "error": str(exc),
                "error_type": type(exc).__name__,
            }
            if detail:
                payload.update(detail)
            self.store.record_audit(
                "error",
                channel_type=channel_type,
                channel_id=channel_id,
                detail=payload,
            )
        except Exception:  # noqa: BLE001, S110
            pass


__all__ = ["BotActor"]
