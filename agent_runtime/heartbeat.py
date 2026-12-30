"""Default-No idle heartbeat engine with zero Zone B pollution on silence."""

from __future__ import annotations

import asyncio
import inspect
import json
import random
import re
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from .channels.base import (
    CHANNEL_DIRECT,
    DIRECT_CHANNEL_TYPES,
    InboundEnvelope,
    is_direct_channel,
)
from .timezone_utils import (
    format_local_datetime,
    is_in_quiet_hours,
    now_in_timezone,
    resolve_timezone,
)

_HEARTBEAT_SYSTEM_PROMPT = (
    "默认选择 `do_nothing`；绝大多数时候什么都不做才像真人，不要为了交任务而硬凑内容。\n"
    "你是同一个 Bot 的自主生活心跳轻量评估器。只输出严格 JSON 对象，不要输出解释或 markdown。\n"
    "字段必须为：\n"
    '- action: "do_nothing" | "post_feed" | "browse_feed" | "proactive_dm"\n'
    "- impulse: 0-100 整数，此刻做这件事的真实冲动强度\n"
    "- reason: 不超过 160 字的内部理由（仅写审计日志，绝不外发）\n"
    "除非真的有一闪而过的生活灵感、想分享的具体事情，或对某条动态有真实想法，"
    "否则保持 do_nothing。不要为了完成任务而硬发内容。"
)


def _heartbeat_drive_guidance(feed_drive: int, dm_drive: int) -> str:
    if feed_drive <= 35:
        feed_text = (
            "主动发帖驱动力偏低（≤35）：保持克制、以静默 do_nothing 为主，"
            "不要为了刷存在感而发帖。"
        )
    elif feed_drive <= 64:
        feed_text = (
            "主动发帖驱动力适中（36–64）：均衡判断，只有确实有值得分享的"
            "具体小事时才发帖。"
        )
    else:
        feed_text = (
            "主动发帖驱动力很高（≥65）：你平时挺爱分享日常小观察，"
            "此刻脑海里如果冒出一个具体的小念头，就可以自然发一条动态；"
            "但仍禁止为了交差硬编内容。"
        )
    if dm_drive <= 35:
        dm_text = (
            "主动私聊驱动力偏低（≤35）：保持克制、以静默 do_nothing 为主，"
            "不要为了交差硬找熟人聊天。"
        )
    elif dm_drive <= 64:
        dm_text = (
            "主动私聊驱动力适中（36–64）：均衡判断，只有确实有具体想对"
            "熟人说的话时再搭话。"
        )
    else:
        dm_text = (
            "主动私聊驱动力很高（≥65）：你平时挺爱找熟人聊两句，"
            "此刻如果确实有具体的小念头或牵挂，就可以自然主动搭话；"
            "仍禁止为了交差硬找话题。"
        )
    return f"{feed_text}\n{dm_text}"


def _clamp_impulse(value: Any) -> int:
    try:
        if isinstance(value, bool):
            return 0
        number = int(float(value))
    except (TypeError, ValueError):
        return 0
    return max(0, min(100, number))


def _strip_json_noise(content: str) -> str:
    text = str(content or "").strip()
    text = re.sub(
        r"<(?:think|thought|reasoning)\b[^>]*>.*?</(?:think|thought|reasoning)\s*>",
        "",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    text = text.strip()
    if not text.startswith("{"):
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    return text


def _extract_json_content(result: Any) -> Any:
    if isinstance(result, Mapping):
        if "action" in result:
            return dict(result)
        content = result.get("content")
        if isinstance(content, Mapping):
            return dict(content)
        if isinstance(content, str):
            return content
        return None
    content = getattr(result, "content", None)
    if content is None and isinstance(result, str):
        return result
    if isinstance(content, Mapping):
        return dict(content)
    return content


class IdleHeartbeatEngine:
    """Schedules and executes Default-No idle heartbeat ticks for one actor."""

    def __init__(
        self,
        actor: Any = None,
        *,
        store: Any = None,
        workspace: Any = None,
        bot_config: Any = None,
        llm_client: Any = None,
        config: Any = None,
        interval_seconds: float | None = None,
        min_interval_seconds: float | None = None,
        max_interval_seconds: float | None = None,
        recent_activity_cooldown_seconds: float = 600.0,
        random_func: Callable[[], float] | None = None,
        now_func: Callable[[], float] | None = None,
    ) -> None:
        if store is None and actor is not None:
            store = getattr(actor, "store", None)
        if workspace is None and actor is not None:
            workspace = getattr(actor, "workspace", None)
        if bot_config is None and actor is not None:
            bot_config = getattr(actor, "bot_config", None)
        if config is None and actor is not None:
            config = getattr(actor, "runtime_config", None)
        self.actor = actor
        self.store = store
        self.workspace = workspace
        self.bot_config = bot_config
        self.runtime_config = config
        self._llm_override = llm_client
        self.interval_seconds = (
            None if interval_seconds is None else float(interval_seconds)
        )
        self.min_interval_seconds = (
            None
            if min_interval_seconds is None
            else float(min_interval_seconds)
        )
        self.max_interval_seconds = (
            None
            if max_interval_seconds is None
            else float(max_interval_seconds)
        )
        self.recent_activity_cooldown_seconds = max(
            0.0, float(recent_activity_cooldown_seconds)
        )
        self.random_func = random_func or random.random
        self.now_func = now_func
        self._task: asyncio.Task[Any] | None = None
        self._stopped = True
        self._stop_event = asyncio.Event()

    # ------------------------------------------------------------------
    # Config / time helpers
    # ------------------------------------------------------------------
    def _effective_timezone(self) -> str:
        if self.actor is not None:
            getter = getattr(self.actor, "effective_timezone", None)
            if callable(getter):
                try:
                    value = str(getter() or "")
                    if value:
                        return value
                except Exception:  # noqa: BLE001, S110 - fallback below
                    pass
        bot_tz = str(getattr(self.bot_config, "timezone", "") or "").strip()
        if bot_tz:
            return bot_tz
        runtime_tz = str(
            getattr(self.runtime_config, "timezone", "") or ""
        ).strip()
        if runtime_tz:
            return runtime_tz
        actor_tz = str(getattr(self.actor, "timezone", "") or "").strip()
        return actor_tz

    def _heartbeat_config(self) -> Any:
        return getattr(self.bot_config, "heartbeat", None)

    def _social_config(self) -> Any:
        return getattr(self.bot_config, "social", None)

    def _heartbeat_value(self, name: str, default: Any) -> Any:
        config = self._heartbeat_config()
        if config is None:
            return default
        if isinstance(config, Mapping):
            return config.get(name, default)
        return getattr(config, name, default)

    def _social_value(self, name: str, default: Any) -> Any:
        social = self._social_config()
        if social is None:
            return default
        if isinstance(social, Mapping):
            return social.get(name, default)
        return getattr(social, name, default)

    def _compute_delay(self) -> float:
        if self.interval_seconds is not None:
            return max(0.01, self.interval_seconds)
        if (
            self.min_interval_seconds is not None
            or self.max_interval_seconds is not None
        ):
            low = float(
                self.min_interval_seconds
                if self.min_interval_seconds is not None
                else (self.max_interval_seconds or 60.0)
            )
            high = float(
                self.max_interval_seconds
                if self.max_interval_seconds is not None
                else low
            )
            if high < low:
                low, high = high, low
            return max(0.01, low + (high - low) * float(self.random_func()))
        low_minutes = float(self._heartbeat_value("min_interval_minutes", 60))
        high_minutes = float(
            self._heartbeat_value("max_interval_minutes", 240)
        )
        if high_minutes < low_minutes:
            low_minutes, high_minutes = high_minutes, low_minutes
        # random.uniform is used by default to match the design contract.
        value = random.uniform(low_minutes * 60.0, high_minutes * 60.0)
        return max(0.01, float(value))

    def _now_ms(self) -> int:
        if callable(self.now_func):
            return int(float(self.now_func()) * 1000)
        return int(time.time() * 1000)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def _run_loop(self) -> None:
        while not self._stopped:
            delay = self._compute_delay()
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=delay
                )
            except TimeoutError:
                pass
            if self._stopped:
                break
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - heartbeat stays alive
                self._audit(
                    {
                        "action": "do_nothing",
                        "executed": False,
                        "reason": f"loop_error: {exc}",
                    }
                )

    def start(self) -> IdleHeartbeatEngine:
        if self._task is not None and not self._task.done():
            return self
        self._stopped = False
        self._stop_event.clear()
        self._task = asyncio.create_task(
            self._run_loop(), name="idle-heartbeat"
        )
        return self

    async def stop(self) -> None:
        self._stopped = True
        self._stop_event.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
                pass

    # ------------------------------------------------------------------
    # Audit / daily counters
    # ------------------------------------------------------------------
    def _audit(self, detail: dict[str, Any]) -> None:
        if self.store is None:
            return
        try:
            self.store.record_audit(
                "heartbeat_tick",
                detail={"action": "do_nothing", **detail}
                if "action" not in detail
                else detail,
            )
        except Exception:  # noqa: BLE001, S110 - audit best effort
            pass

    def _daily_counts(self, today: str) -> tuple[int, int]:
        if self.store is None:
            return 0, 0
        stored_date = self.store.get_state("heartbeat_daily_date", "") or ""
        if stored_date != today:
            return 0, 0
        try:
            posts = int(
                self.store.get_state("heartbeat_daily_posts", "0") or 0
            )
        except (TypeError, ValueError):
            posts = 0
        try:
            dms = int(
                self.store.get_state("heartbeat_daily_dms", "0") or 0
            )
        except (TypeError, ValueError):
            dms = 0
        return max(0, posts), max(0, dms)

    def _set_daily_counts(
        self, today: str, posts: int, dms: int
    ) -> None:
        if self.store is None:
            return
        self.store.set_state("heartbeat_daily_date", today)
        self.store.set_state("heartbeat_daily_posts", str(max(0, posts)))
        self.store.set_state("heartbeat_daily_dms", str(max(0, dms)))

    # ------------------------------------------------------------------
    # Gate checks
    # ------------------------------------------------------------------
    def _is_busy(self) -> bool:
        actor = self.actor
        if actor is None:
            return False
        for attr in (
            "_phase2_active",
            "_turn_active",
            "is_busy",
            "processing",
            "_processing",
        ):
            if getattr(actor, attr, False):
                return True
        lock = getattr(actor, "_turn_lock", None)
        locked = getattr(lock, "locked", None)
        if callable(locked):
            try:
                if locked():
                    return True
            except Exception:  # noqa: BLE001, S110
                pass
        return False

    def _last_activity_ms(self) -> int | None:
        if self.store is None:
            return None
        conn = getattr(self.store, "connection", None)
        if conn is not None:
            try:
                lock = getattr(self.store, "_lock", None)
                if lock is not None:
                    with lock:
                        row = conn.execute(
                            "SELECT MAX(ts) AS ts FROM session_events "
                            "WHERE sender_type IN ('self', 'user') "
                            "OR role = 'assistant'"
                        ).fetchone()
                else:
                    row = conn.execute(
                        "SELECT MAX(ts) AS ts FROM session_events "
                        "WHERE sender_type IN ('self', 'user') "
                        "OR role = 'assistant'"
                    ).fetchone()
                if row is not None and row["ts"] is not None:
                    return int(row["ts"])
            except Exception:  # noqa: BLE001, S110 - fallback below
                pass
        try:
            events = self.store.fetch_unprocessed(0)
        except Exception:  # noqa: BLE001
            return None
        timestamps = [
            int(event.get("ts"))
            for event in events
            if event.get("ts") is not None
            and (
                str(event.get("sender_type") or "") in {"self", "user"}
                or str(event.get("role") or "") == "assistant"
            )
        ]
        return max(timestamps) if timestamps else None

    # ------------------------------------------------------------------
    # DM target / recent feed summaries
    # ------------------------------------------------------------------
    async def _resolve_dm_channel(self) -> tuple[str, str] | None:
        actor = self.actor
        if actor is not None:
            adapters = getattr(actor, "adapters", None)
            seen: set[int] = set()
            candidates: list[Any] = []
            if isinstance(adapters, Mapping):
                for adapter in adapters.values():
                    if adapter is not None and id(adapter) not in seen:
                        seen.add(id(adapter))
                        candidates.append(adapter)
            for adapter in candidates:
                getter = getattr(adapter, "get_conversations", None)
                if not callable(getter):
                    conversations = getattr(adapter, "conversations", None)
                    result = conversations
                else:
                    try:
                        result = getter()
                        if inspect.isawaitable(result):
                            result = await result
                    except Exception:  # noqa: BLE001, S112 - try next
                        continue
                if isinstance(result, Mapping) and isinstance(
                    result.get("conversations"), list
                ):
                    result = result["conversations"]
                if not isinstance(result, list):
                    continue
                for conv in result:
                    if not isinstance(conv, Mapping):
                        continue
                    kind = str(
                        conv.get("type") or conv.get("channelType") or ""
                    ).lower()
                    if kind in {"direct", "dm"} or is_direct_channel(kind):
                        conv_id = str(
                            conv.get("id") or conv.get("channelId") or ""
                        ).strip()
                        if conv_id:
                            label = str(
                                conv.get("title")
                                or conv.get("channelLabel")
                                or "与主人的私聊"
                            )
                            return conv_id, label
        if self.store is not None:
            conn = getattr(self.store, "connection", None)
            if conn is not None:
                try:
                    direct_types = tuple(
                        sorted(DIRECT_CHANNEL_TYPES | {"clawchat_dm"})
                    )
                    placeholders = ",".join("?" for _ in direct_types)
                    query = (
                        "SELECT channel_id, channel_label "
                        "FROM session_events "
                        f"WHERE channel_type IN ({placeholders}) "
                        "ORDER BY seq DESC LIMIT 1"
                    )
                    lock = getattr(self.store, "_lock", None)
                    if lock is not None:
                        with lock:
                            row = conn.execute(
                                query, direct_types
                            ).fetchone()
                    else:
                        row = conn.execute(
                            query, direct_types
                        ).fetchone()
                    if row is not None and row["channel_id"]:
                        return (
                            str(row["channel_id"]),
                            str(row["channel_label"] or "与主人的私聊"),
                        )
                except Exception:  # noqa: BLE001, S110
                    pass
        return None

    async def _recent_feed_summaries(self) -> list[str]:
        actor = self.actor
        if actor is None:
            return []
        getter = getattr(actor, "get_adapter", None)
        adapter = None
        if callable(getter):
            try:
                adapter = getter("feed", "public_feed")
            except Exception:  # noqa: BLE001
                adapter = None
        if adapter is None:
            adapters = getattr(actor, "adapters", None)
            if isinstance(adapters, Mapping):
                adapter = (
                    adapters.get("feed")
                    or adapters.get("catchat")
                    or adapters.get("clawchat")
                )
        lister = getattr(adapter, "list_feed_posts", None) if adapter else None
        if not callable(lister):
            return []
        try:
            result = lister(limit=5)
            if inspect.isawaitable(result):
                result = await asyncio.wait_for(result, timeout=2.0)
        except Exception:  # noqa: BLE001 - feed context is optional
            return []
        posts: Any = result
        if isinstance(result, Mapping):
            posts = result.get("posts", [])
        if not isinstance(posts, list):
            return []
        summaries: list[str] = []
        for post in posts[:5]:
            if not isinstance(post, Mapping):
                continue
            content = str(
                post.get("content") or post.get("text") or ""
            ).strip()
            if content:
                summaries.append(content[:120])
        return summaries

    # ------------------------------------------------------------------
    # Phase 1 decision
    # ------------------------------------------------------------------
    def _build_messages(
        self,
        *,
        now_local: datetime,
        tz_name: str,
        now_ms_value: int,
        posts_today: int,
        dms_today: int,
        feed_drive: int,
        dm_drive: int,
        max_posts: int,
        max_dms: int,
        feed_threshold: int,
        feed_summaries: list[str],
    ) -> list[dict[str, Any]]:
        soul = ""
        memory = ""
        if self.workspace is not None:
            try:
                soul = str(self.workspace.read_soul_md() or "")
            except Exception:  # noqa: BLE001
                soul = ""
            try:
                memory = str(self.workspace.read_memory_md() or "")
            except Exception:  # noqa: BLE001
                memory = ""
        soul_excerpt = soul[:1200] + ("…" if len(soul) > 1200 else "")
        memory_excerpt = memory[:1200] + (
            "…" if len(memory) > 1200 else ""
        )
        feed_text = (
            "\n".join(f"- {item}" for item in feed_summaries)
            if feed_summaries
            else "（暂无动态）"
        )
        user_prompt = (
            f"当前本地时间：{format_local_datetime(now_ms_value, tz_name or None)}"
            f"（{now_local.strftime('%A')}）\n"
            f"时区：{tz_name or '系统本地时区'}\n"
            f"今日已主动发帖：{posts_today}/{max_posts}；"
            f"今日已主动私聊：{dms_today}/{max_dms}\n"
            f"proactive_feed_post_drive={feed_drive}；"
            f"proactive_dm_drive={dm_drive}；"
            f"feed_reply_threshold={feed_threshold}\n"
            f"{_heartbeat_drive_guidance(feed_drive, dm_drive)}\n\n"
            f"[SOUL 摘要]\n{soul_excerpt or '（无）'}\n\n"
            f"[MEMORY 近期挂念]\n{memory_excerpt or '（无）'}\n\n"
            f"[近期动态广场摘要]\n{feed_text}\n\n"
            "请判断此刻是保持 do_nothing，还是执行上述某个自主生活动作。\n"
            "如果最近心情或状态真的有变化，之后在自然互动中也可以偶尔用 "
            "update_signature 更新一句 10–40 字的个性签名；不要为了更新而更新。\n"
            "如果当下确实有状态小变化，之后也可以偶发顺手用 update_status "
            "更新一句实时状态小标签（Default-No）；绝大多数时候不要改，"
            "绝不为了更新而更新。"
        )
        return [
            {"role": "system", "content": _HEARTBEAT_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

    async def _call_llm(
        self, messages: list[dict[str, Any]]
    ) -> Any:
        llm = self._llm_override
        if llm is None and self.actor is not None:
            llm = getattr(self.actor, "llm_client", None)
        if llm is None:
            raise RuntimeError("heartbeat llm client is unavailable")
        llm_config = getattr(self.actor, "llm_config", None)
        model_override = getattr(llm_config, "triage_model", None)
        attempts: list[dict[str, Any]] = []
        if model_override:
            attempts.append(
                {"json_mode": True, "model_override": model_override}
            )
        attempts.append({"json_mode": True})
        attempts.append({})
        last_error: Exception | None = None
        for kwargs in attempts:
            try:
                result = llm.complete(messages, **kwargs)
                if inspect.isawaitable(result):
                    result = await result
                return result
            except TypeError as exc:
                last_error = exc
                continue
        if last_error is not None:
            raise last_error
        raise RuntimeError("unable to call heartbeat llm")

    @staticmethod
    def _parse_decision(
        result: Any,
    ) -> tuple[str, int, str]:
        extracted = _extract_json_content(result)
        if isinstance(extracted, Mapping):
            data = dict(extracted)
        elif isinstance(extracted, str):
            try:
                parsed = json.loads(_strip_json_noise(extracted))
            except (TypeError, ValueError):
                return "do_nothing", 0, "invalid_json"
            if not isinstance(parsed, dict):
                return "do_nothing", 0, "invalid_json_shape"
            data = parsed
        else:
            return "do_nothing", 0, "invalid_output"
        raw_action = str(data.get("action") or "do_nothing").strip().lower()
        alias = {
            "do_nothing": "do_nothing",
            "nothing": "do_nothing",
            "silent": "do_nothing",
            "post_feed": "post_feed",
            "create_feed_post": "post_feed",
            "browse_feed": "browse_feed",
            "proactive_dm": "proactive_dm",
        }
        action = alias.get(raw_action, "do_nothing")
        impulse = _clamp_impulse(
            data.get("impulse", data.get("impulse_score", 0))
        )
        reason = str(data.get("reason") or "").strip()[:160]
        if raw_action not in alias:
            return "do_nothing", 0, f"unknown_action:{raw_action}"[:160]
        return action, impulse, reason

    async def run_once(
        self,
        *,
        now_dt: datetime | None = None,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        tz_name = self._effective_timezone()
        if now_dt is not None:
            tz = resolve_timezone(tz_name)
            if now_dt.tzinfo is None:
                now_local = now_dt.replace(tzinfo=tz)
            else:
                now_local = now_dt.astimezone(tz)
        elif now_ms is not None:
            now_local = datetime.fromtimestamp(
                int(now_ms) / 1000.0, tz=resolve_timezone(tz_name)
            )
        elif callable(self.now_func):
            now_local = datetime.fromtimestamp(
                float(self.now_func()), tz=resolve_timezone(tz_name)
            )
        else:
            now_local = now_in_timezone(tz_name)
        now_ms_value = (
            int(now_ms)
            if now_ms is not None
            else int(now_local.timestamp() * 1000)
        )

        if not bool(self._heartbeat_value("enabled", True)):
            self._audit(
                {
                    "action": "do_nothing",
                    "executed": False,
                    "reason": "heartbeat_disabled",
                }
            )
            return {
                "action": "do_nothing",
                "executed": False,
                "reason": "heartbeat_disabled",
            }

        quiet_start = str(
            self._heartbeat_value("quiet_hours_start", "23:30")
        )
        quiet_end = str(
            self._heartbeat_value("quiet_hours_end", "08:00")
        )
        if is_in_quiet_hours(now_local, quiet_start, quiet_end):
            self._audit(
                {
                    "action": "do_nothing",
                    "executed": False,
                    "reason": "quiet_hours",
                }
            )
            return {
                "action": "do_nothing",
                "executed": False,
                "reason": "quiet_hours",
            }

        if self._is_busy():
            self._audit(
                {
                    "action": "do_nothing",
                    "executed": False,
                    "reason": "busy_foreground",
                }
            )
            return {
                "action": "do_nothing",
                "executed": False,
                "reason": "busy_foreground",
            }
        if self.recent_activity_cooldown_seconds > 0:
            last_activity = self._last_activity_ms()
            cooldown_ms = int(
                self.recent_activity_cooldown_seconds * 1000
            )
            if (
                last_activity is not None
                and now_ms_value - last_activity < cooldown_ms
            ):
                self._audit(
                    {
                        "action": "do_nothing",
                        "executed": False,
                        "reason": "recent_activity",
                    }
                )
                return {
                    "action": "do_nothing",
                    "executed": False,
                    "reason": "recent_activity",
                }

        today = now_local.date().isoformat()
        posts_today, dms_today = self._daily_counts(today)
        max_posts = int(
            self._heartbeat_value("max_daily_proactive_posts", 3)
        )
        max_dms = int(
            self._heartbeat_value("max_daily_proactive_dms", 1)
        )
        if posts_today >= max_posts and dms_today >= max_dms:
            self._audit(
                {
                    "action": "do_nothing",
                    "executed": False,
                    "reason": "daily_limits_reached",
                }
            )
            return {
                "action": "do_nothing",
                "executed": False,
                "reason": "daily_limits_reached",
            }

        feed_drive = max(
            0,
            min(
                100,
                int(
                    self._social_value("proactive_feed_post_drive", 25)
                    or 0
                ),
            ),
        )
        dm_drive = max(
            0,
            min(
                100,
                int(self._social_value("proactive_dm_drive", 15) or 0),
            ),
        )
        if feed_drive <= 0 and dm_drive <= 0:
            self._audit(
                {
                    "action": "do_nothing",
                    "executed": False,
                    "reason": "drives_disabled",
                }
            )
            return {
                "action": "do_nothing",
                "executed": False,
                "reason": "drives_disabled",
            }
        feed_threshold = max(
            0,
            min(
                100,
                int(self._social_value("feed_reply_threshold", 60) or 0),
            ),
        )
        feed_summaries = await self._recent_feed_summaries()
        messages = self._build_messages(
            now_local=now_local,
            tz_name=tz_name,
            now_ms_value=now_ms_value,
            posts_today=posts_today,
            dms_today=dms_today,
            feed_drive=feed_drive,
            dm_drive=dm_drive,
            max_posts=max_posts,
            max_dms=max_dms,
            feed_threshold=feed_threshold,
            feed_summaries=feed_summaries,
        )
        try:
            raw_result = await self._call_llm(messages)
        except Exception as exc:  # noqa: BLE001 - safe Default-No fallback
            self._audit(
                {
                    "action": "do_nothing",
                    "requested_action": "do_nothing",
                    "impulse": 0,
                    "reason": f"llm_error: {exc}"[:160],
                    "executed": False,
                    "gated": False,
                }
            )
            return {
                "action": "do_nothing",
                "executed": False,
                "reason": "llm_error",
            }
        action, impulse, reason = self._parse_decision(raw_result)
        if action == "do_nothing":
            self._audit(
                {
                    "action": "do_nothing",
                    "requested_action": "do_nothing",
                    "impulse": impulse,
                    "reason": reason,
                    "executed": False,
                    "gated": False,
                }
            )
            return {
                "action": "do_nothing",
                "executed": False,
                "impulse": impulse,
                "reason": reason,
            }

        gate_reason: str | None = None
        dm_target: tuple[str, str] | None = None
        if action == "post_feed":
            threshold = max(25, 100 - feed_drive)
            if feed_drive <= 0:
                gate_reason = "post_drive_disabled"
            elif posts_today >= max_posts:
                gate_reason = "daily_post_limit"
            elif impulse < threshold:
                gate_reason = "impulse_below_threshold"
        elif action == "proactive_dm":
            threshold = max(35, 100 - dm_drive)
            dm_target = await self._resolve_dm_channel()
            if dm_drive <= 0:
                gate_reason = "dm_drive_disabled"
            elif dms_today >= max_dms:
                gate_reason = "daily_dm_limit"
            elif impulse < threshold:
                gate_reason = "impulse_below_threshold"
            elif dm_target is None:
                gate_reason = "no_dm_channel"
        elif action == "browse_feed":
            threshold = max(55, feed_threshold)
            if impulse < threshold:
                gate_reason = "impulse_below_threshold"
        if gate_reason is not None:
            self._audit(
                {
                    "action": "do_nothing",
                    "requested_action": action,
                    "impulse": impulse,
                    "reason": reason,
                    "executed": False,
                    "gated": True,
                    "gate_reason": gate_reason,
                }
            )
            return {
                "action": "do_nothing",
                "requested_action": action,
                "executed": False,
                "gated": True,
                "gate_reason": gate_reason,
            }

        sink = getattr(self.actor, "ingest_event", None)
        if not callable(sink):
            self._audit(
                {
                    "action": "do_nothing",
                    "requested_action": action,
                    "impulse": impulse,
                    "reason": reason,
                    "executed": False,
                    "gated": True,
                    "gate_reason": "actor_unavailable",
                }
            )
            return {
                "action": "do_nothing",
                "requested_action": action,
                "executed": False,
                "gate_reason": "actor_unavailable",
            }
        event_type = f"heartbeat.{action}"
        meta = {
            "heartbeat_action": action,
            "impulse": impulse,
            "reason": reason,
        }
        if action in {"post_feed", "browse_feed"}:
            channel = "feed"
            channel_id = "public_feed"
            channel_label = "动态广场"
        else:
            assert dm_target is not None
            channel = CHANNEL_DIRECT
            channel_id, channel_label = dm_target
        envelope = InboundEnvelope(
            channel=channel,
            channel_id=channel_id,
            channel_label=channel_label,
            event_type=event_type,
            is_direct_addressed=False,
            sender_name="自主生活心跳",
            text=(
                f"[自主生活心跳] action={action} impulse={impulse} "
                f"reason={reason}"
            ),
            meta=meta,
        )
        try:
            result = sink(envelope)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:  # noqa: BLE001 - degrade safely
            self._audit(
                {
                    "action": "do_nothing",
                    "requested_action": action,
                    "impulse": impulse,
                    "reason": reason,
                    "executed": False,
                    "gated": True,
                    "gate_reason": f"ingest_error: {exc}"[:160],
                }
            )
            return {
                "action": "do_nothing",
                "requested_action": action,
                "executed": False,
                "gate_reason": "ingest_error",
            }
        if action == "post_feed":
            posts_today += 1
            self._set_daily_counts(today, posts_today, dms_today)
        elif action == "proactive_dm":
            dms_today += 1
            self._set_daily_counts(today, posts_today, dms_today)
        else:
            self._set_daily_counts(today, posts_today, dms_today)
        self._audit(
            {
                "action": action,
                "executed": True,
                "impulse": impulse,
                "reason": reason,
                "channel": channel,
                "channel_id": channel_id,
            }
        )
        return {
            "action": action,
            "executed": True,
            "impulse": impulse,
            "reason": reason,
            "channel": channel,
            "channel_id": channel_id,
        }


__all__ = ["IdleHeartbeatEngine"]
