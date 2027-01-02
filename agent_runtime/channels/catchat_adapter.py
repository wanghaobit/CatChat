"""WebSocket + REST adapter for the standard CatChat Bot Gateway."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
import json
import mimetypes
import time
import uuid
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, Self
from urllib.parse import urlsplit

import httpx

from ..config import BotConfig, RuntimeConfig
from ..timezone_utils import is_in_quiet_hours, resolve_timezone
from ..tools.filesystem import FilesystemTools, resolve_workspace_file
from .base import (
    CHANNEL_DIRECT,
    CHANNEL_GROUP,
    ChannelAdapter,
    InboundEnvelope,
    is_direct_channel,
    is_group_channel,
)


def _is_loopback_url(base_url: str) -> bool:
    try:
        host = (urlsplit(base_url).hostname or "").strip().lower()
    except ValueError:
        return False
    return host in {"127.0.0.1", "localhost", "::1"} or host.startswith("127.")


_UNSET = object()

_WORLD_FIELD_ALIASES: dict[str, str] = {
    "ttl_minutes": "ttlMinutes",
    "leave_scene": "leaveScene",
    "leave_mode": "leaveMode",
    "scene_action": "sceneAction",
    "movement_state": "movementState",
    "presence_action": "presenceAction",
    "destination": "destination",
    "home_location": "homeLocation",
    "home_activity": "homeActivity",
    "routine_slots": "routineSlots",
    "if_not_updated_since": "ifNotUpdatedSince",
    "conversation_id": "conversationId",
    "trigger_message_id": "triggerMessageId",
    "join_policy": "joinPolicy",
    "proposer_is_user": "proposerIsUser",
    "on_behalf_of_user": "onBehalfOfUser",
    "user_id": "userId",
    "source_message_id": "sourceMessageId",
    "source_message_ts": "sourceMessageTs",
    "proposal_id": "proposalId",
    "place_id": "placeId",
    "source_place_id": "sourcePlaceId",
    "target_place_id": "targetPlaceId",
    "place_scope": "placeScope",
    "raw_location": "rawLocation",
    "canonical_name": "canonicalName",
    "add_alias": "addAlias",
    "expected_places_version": "expectedPlacesVersion",
    "actor_type": "actorType",
    "actor_id": "actorId",
    "occurred_at": "occurredAt",
    "duration_seconds": "durationSeconds",
    "target_ids": "targetIds",
    "end_event_ids": "endEventIds",
    "event_id": "eventId",
    "scene_action_targets": "sceneActionTargets",
    "scene_action_kind": "sceneActionKind",
    "end_world_event_id": "endWorldEventId",
}


def _camelize_world_fields(
    payload: Any = None, kwargs: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    raw: dict[str, Any] = {}
    if isinstance(payload, Mapping):
        raw.update(payload)
    elif payload is not None:
        raw["payload"] = payload
    if kwargs:
        raw.update(kwargs)
    result: dict[str, Any] = {}
    for key, value in raw.items():
        if key == "payload":
            continue
        mapped = _WORLD_FIELD_ALIASES.get(str(key), str(key))
        if value is None:
            continue
        result[mapped] = value
    return result


_NOTICE_MISSING = object()


class WorldNotice(str):
    """String-compatible in-memory world notice with lightweight metadata."""

    text: str
    ts: int
    expires_at: int
    event: str

    def __new__(
        cls,
        text: str,
        *,
        ts: int = 0,
        expires_at: int = 0,
        event: str = "",
    ) -> Self:
        obj = super().__new__(cls, str(text))
        obj.text = str(text)
        obj.ts = int(ts)
        obj.expires_at = int(expires_at)
        obj.event = str(event)
        return obj

    def get(self, key: str, default: Any = None) -> Any:
        mapping = {
            "text": self.text,
            "message": self.text,
            "content": self.text,
            "summary": self.text,
            "notice": self.text,
            "event": self.event,
            "event_type": self.event,
            "world_event": self.event,
            "ts": self.ts,
            "created_at": self.ts,
            "createdAt": self.ts,
            "expires_at": self.expires_at,
            "expiresAt": self.expires_at,
        }
        return mapping.get(str(key), default)

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, str):
            value = self.get(key, _NOTICE_MISSING)
            if value is not _NOTICE_MISSING:
                return value
            raise KeyError(key)
        return super().__getitem__(key)


def _strip_notice_prefix(text: str) -> str:
    value = str(text or "").strip()
    if value.startswith("[") and "]" in value:
        head, _, tail = value.partition("]")
        if len(head) <= 20 and tail.strip():
            return tail.strip()
    return value


def _world_event_notice(
    event_type: str, frame: Mapping[str, Any]
) -> str:
    if event_type == "world.arrival.synced":
        summary = str(
            frame.get("onsiteSummary")
            or frame.get("onsite_summary")
            or ""
        ).strip()
        if summary:
            return summary
        place_name = str(
            frame.get("placeName")
            or frame.get("place_name")
            or frame.get("location")
            or "现场"
        ).strip() or "现场"
        return f"你已到达「{place_name}」"
    if event_type == "world.encounter.greet_candidate":
        place_name = str(
            frame.get("placeName")
            or frame.get("place_name")
            or frame.get("location")
            or "附近"
        ).strip()
        trigger = frame.get("triggerActor")
        trigger_data = trigger if isinstance(trigger, Mapping) else {}
        trigger_name = str(
            trigger_data.get("displayName")
            or trigger_data.get("display_name")
            or trigger_data.get("name")
            or frame.get("triggerName")
            or "用户"
        ).strip()
        return f"你在「{place_name}」碰见了{trigger_name}"
    if event_type == "world.scene.updated":
        proposal = frame.get("proposal")
        proposal_data = proposal if isinstance(proposal, Mapping) else {}
        reason = str(frame.get("reason") or "").strip()
        actor_name = str(
            frame.get("actorName") or frame.get("actor_name") or ""
        ).strip()
        location = str(frame.get("location") or "").strip()
        activity = str(frame.get("activity") or "").strip()
        status = str(frame.get("status") or "active").strip()
        if (
            reason in {"scene_leave", "presence_update"}
            or "离开" in reason
        ) and actor_name and location:
            return f"{actor_name}先离开了{location}"
        if reason == "coalesced_join" and actor_name and location:
            return f"{actor_name}也来到了{location}"
        if reason == "scene_expired" or status == "ended":
            if location and activity:
                return f"{location}的{activity}已结束"
            if location:
                return f"{location}的同处活动已结束"
        raw_message = str(frame.get("message") or "").strip()
        if raw_message:
            return _strip_notice_prefix(raw_message)
        summary = _strip_notice_prefix(
            _world_event_summary(event_type, frame)
        )
        if summary:
            return summary
        _ = proposal_data
    summary = _strip_notice_prefix(
        _world_event_summary(event_type, frame)
    )
    if summary:
        return summary
    return "世界状态有更新"


def _world_event_summary(
    event_type: str, frame: Mapping[str, Any]
) -> str:
    if event_type == "world.proposal.received":
        proposal = frame.get("proposal")
        data = proposal if isinstance(proposal, Mapping) else frame
        proposer = str(
            data.get("proposerName")
            or data.get("proposer_name")
            or frame.get("proposerName")
            or "伙伴"
        ).strip() or "伙伴"
        mode = str(data.get("mode") or frame.get("mode") or "physical")
        mode_label = "线上" if mode == "virtual" else "线下"
        location = str(data.get("location") or "").strip() or "某处"
        activity = str(data.get("activity") or "").strip() or "一起活动"
        proposal_id = str(
            frame.get("proposalId")
            or data.get("id")
            or data.get("proposalId")
            or ""
        ).strip()
        suffix = f"（proposal_id={proposal_id}）" if proposal_id else ""
        return (
            f"[世界邀请] {proposer}邀你（{mode_label}）去"
            f"「{location}」{activity}{suffix}"
        )
    if event_type == "world.scene.updated":
        raw_message = str(frame.get("message") or "").strip()
        if raw_message:
            return raw_message
        reason = str(frame.get("reason") or "").strip()
        actor_name = str(
            frame.get("actorName") or frame.get("actor_name") or ""
        ).strip()
        location = str(frame.get("location") or "").strip()
        activity = str(frame.get("activity") or "").strip()
        status = str(frame.get("status") or "active").strip()
        if reason == "scene_expired" or status == "ended":
            if location and activity:
                return f"[场景变化] {location}的{activity}活动已结束"
            return f"[场景变化] {location or activity or '同处场景'}已结束"
        if actor_name:
            if reason in {"scene_leave", "presence_update"} or "离开" in reason:
                return f"[场景变化] {actor_name}先离开{location}了"
            return (
                f"[场景变化] {actor_name}也来到{location}了"
                if location
                else f"[场景变化] {actor_name}加入了同处场景"
            )
        if location or activity:
            return f"[场景变化] {location}｜{activity}".strip("｜")
        return "[场景变化] 同处场景有更新"
    if event_type == "world.proposal.resolved":
        status = str(frame.get("status") or "").strip().lower()
        label = {
            "rejected": "被婉拒",
            "expired": "已超时过期",
            "cancelled": "已取消",
            "committed": "已达成",
        }.get(status, status or "已结束")
        notes_parts: list[str] = []
        raw_notes = frame.get("notes")
        raw_note = frame.get("note")
        if isinstance(raw_notes, list):
            for item in raw_notes:
                if isinstance(item, Mapping):
                    name = str(
                        item.get("displayName")
                        or item.get("display_name")
                        or item.get("actorId")
                        or "伙伴"
                    ).strip() or "伙伴"
                    note = str(item.get("note") or "").strip()
                    if note:
                        notes_parts.append(f"{name}：{note}")
                elif isinstance(item, str) and item.strip():
                    notes_parts.append(item.strip())
        elif isinstance(raw_note, str) and raw_note.strip():
            notes_parts.append(raw_note.strip())
        proposal_id = str(
            frame.get("proposalId")
            or frame.get("proposal_id")
            or ""
        ).strip()
        suffix = f"（proposal_id={proposal_id}）" if proposal_id else ""
        note_text = f"：{'；'.join(notes_parts)}" if notes_parts else ""
        return f"[提案结果] 你发起的提案{label}{note_text}{suffix}"
    return "[世界状态] 同处状态有更新"


def _summarize_card_update(
    card: Mapping[str, Any], actor: Mapping[str, Any]
) -> str:
    actor_name = str(
        actor.get("displayName")
        or actor.get("display_name")
        or actor.get("name")
        or actor.get("id")
        or "成员"
    ).strip() or "成员"
    card_type = str(
        card.get("cardType") or card.get("card_type") or ""
    ).strip().lower()
    title = str(card.get("title") or "未命名卡片").strip()
    raw_state = card.get("state")
    state = raw_state if isinstance(raw_state, Mapping) else {}
    if card_type == "poll":
        raw_counts = state.get("counts")
        counts = raw_counts if isinstance(raw_counts, Mapping) else {}
        option_parts: list[str] = []
        for option in card.get("options") or []:
            if not isinstance(option, Mapping):
                continue
            option_id = str(option.get("id") or "").strip()
            label = str(
                option.get("label")
                or option.get("text")
                or option_id
            ).strip()
            try:
                count = int(counts.get(option_id, 0) or 0)
            except (TypeError, ValueError):
                count = 0
            option_parts.append(f"{label} {count} 票")
        detail = "、".join(option_parts) if option_parts else "暂无得票数据"
        try:
            total = int(state.get("totalVoters", 0) or 0)
        except (TypeError, ValueError):
            total = 0
        return (
            f"{actor_name} 更新了投票「{title}」：{detail}"
            f"（共 {total} 人投票）"
        )
    if card_type == "checklist":
        checked_ids_raw = state.get("checkedIds")
        has_checked_ids = isinstance(checked_ids_raw, list)
        checked_ids = {
            str(item)
            for item in (
                checked_ids_raw
                if has_checked_ids
                else []
            )
        }
        checked_labels: list[str] = []
        for item in card.get("items") or []:
            if not isinstance(item, Mapping):
                continue
            item_id = str(item.get("id") or "").strip()
            item_checked = (
                item_id in checked_ids
                if has_checked_ids
                else item.get("checked") is True
            )
            if item_checked:
                label = str(
                    item.get("text")
                    or item.get("label")
                    or item_id
                ).strip()
                if label and label not in checked_labels:
                    checked_labels.append(label)
        detail = (
            "、".join(checked_labels)
            if checked_labels
            else "暂无勾选项"
        )
        return (
            f"{actor_name} 更新了清单「{title}」：最新勾选 {detail}"
            f"（共 {len(checked_labels)} 项）"
        )
    return f"{actor_name} 更新了卡片「{title}」"


class AdapterError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "adapter_error",
        status_code: int | None = None,
        payload: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.payload = payload


class CatChatAdapter(ChannelAdapter):
    """Connects one bot to ``chat_server`` via ``/ws/bot`` and ``/internal/*``."""

    def __init__(
        self,
        bot_config: BotConfig | Any | None = None,
        *,
        runtime_config: RuntimeConfig | Any | None = None,
        config: RuntimeConfig | Any | None = None,
        chat_server_url: str | None = None,
        server_url: str | None = None,
        account_id: str | None = None,
        bot_token: str | None = None,
        actor: Any | None = None,
        on_event: Any | None = None,
        http_client: httpx.AsyncClient | None = None,
        retry_attempts: int = 3,
        retry_base_delay: float = 0.25,
        heartbeat_interval: float = 25.0,
        connect_timeout: float = 3.0,
    ) -> None:
        if bot_config is None:
            raise ValueError("CatChatAdapter requires bot_config")
        runtime = runtime_config or config
        self.bot_config = bot_config
        self.runtime_config = runtime
        self.base_url = str(
            chat_server_url
            or server_url
            or getattr(runtime, "chat_server_url", None)
            or "http://127.0.0.1:8787"
        ).rstrip("/")
        self.account_id = str(
            account_id
            or getattr(bot_config, "account_id", None)
            or getattr(bot_config, "id", "")
        )
        self.bot_token = str(
            bot_token or getattr(bot_config, "bot_token", "") or ""
        )
        self.display_name = str(
            getattr(bot_config, "display_name", None)
            or getattr(bot_config, "id", None)
            or self.account_id
        )
        self.bio = str(getattr(bot_config, "bio", "") or "")
        self.actor = actor
        self._on_event = on_event
        self.server_bot_id: str | None = None
        self.retry_attempts = max(0, int(retry_attempts))
        self.retry_base_delay = max(0.0, float(retry_base_delay))
        self.heartbeat_interval = max(1.0, float(heartbeat_interval))
        self.connect_timeout = max(0.0, float(connect_timeout))
        self.is_loopback = _is_loopback_url(self.base_url)
        self._owns_client = http_client is None
        if http_client is not None:
            self._client = http_client
        elif self.is_loopback:
            # Never let macOS HTTP_PROXY / ALL_PROXY intercept local traffic.
            self._client = httpx.AsyncClient(timeout=30.0, trust_env=False)
        else:
            self._client = httpx.AsyncClient(timeout=30.0)
        self._connected = asyncio.Event()
        self._ws_task: asyncio.Task[Any] | None = None
        self._ws: Any | None = None
        self._stop_flag = False
        self._started = False
        self._conversation_types: dict[str, str] = {}
        self._conversation_labels: dict[str, str] = {}
        self._conversation_members: dict[str, list[dict[str, Any]]] = {}
        self._conversation_kinds: dict[str, str] = {}
        self._archived_world_chats: set[str] = set()
        self._world_view_cache: dict[str, Any] | None = None
        self._world_view_cache_timezone: str | None = None
        self.world_view: dict[str, Any] | None = None
        self._recent_world_notices: list[Any] = []
        self._world_notice_ttl_ms = 10 * 60 * 1000
        self._memory_kv: dict[str, str] = {}
        self.world_clock: Any | None = None
        self.status_emoji = str(
            getattr(bot_config, "status_emoji", "") or ""
        )
        self.status_text = str(
            getattr(bot_config, "status_text", "") or ""
        )
        self.status_updated_at = getattr(
            bot_config, "status_updated_at", None
        )

    # ------------------------------------------------------------------
    # Binding / helpers
    # ------------------------------------------------------------------
    def bind_actor(self, actor: Any) -> CatChatAdapter:
        self.actor = actor
        return self

    def _audit(
        self,
        event_type: str,
        detail: dict[str, Any],
        *,
        channel_type: str | None = None,
        channel_id: str | None = None,
    ) -> None:
        store = getattr(self.actor, "store", None) if self.actor is not None else None
        if store is None:
            return
        try:
            store.record_audit(
                event_type,
                channel_type=channel_type,
                channel_id=channel_id,
                detail=detail,
            )
        except Exception:  # noqa: BLE001, S110 - audit failure must not break transport
            pass

    def _auth_headers(self) -> dict[str, str]:
        headers = {"X-Bot-Account": self.account_id}
        if self.bot_token:
            headers["Authorization"] = f"Bearer {self.bot_token}"
        return headers

    def _ws_url(self) -> str:
        base = self.base_url
        if base.startswith("https://"):
            base = "wss://" + base[len("https://") :]
        elif base.startswith("http://"):
            base = "ws://" + base[len("http://") :]
        return base + "/ws/bot"

    async def _sleep_backoff(self, attempt: int) -> None:
        if self.retry_base_delay <= 0:
            return
        await asyncio.sleep(self.retry_base_delay * (2 ** attempt))

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> None:
        if self._started and self._ws_task is not None and not self._ws_task.done():
            return
        self._stop_flag = False
        self._started = True
        self._connected.clear()
        await self._sync_profile()
        self._ws_task = asyncio.create_task(
            self._ws_loop(), name=f"catchat-ws-{self.account_id}"
        )
        if self.connect_timeout > 0:
            try:
                await asyncio.wait_for(
                    self._connected.wait(), timeout=self.connect_timeout
                )
            except TimeoutError:
                pass

    async def stop(self) -> None:
        self._stop_flag = True
        self._started = False
        self._connected.clear()
        task = self._ws_task
        self._ws_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
                pass
        ws = self._ws
        self._ws = None
        if ws is not None:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001, S110
                pass
        if self._owns_client:
            try:
                await self._client.aclose()
            except Exception:  # noqa: BLE001, S110
                pass

    def _apply_profile(
        self,
        display_name: Any = None,
        bio: Any = None,
        *,
        record_delta: bool = True,
    ) -> None:
        old_name = self.display_name
        old_bio = self.bio
        new_name = (
            str(display_name).strip()
            if display_name is not None and str(display_name).strip()
            else old_name
        )
        new_bio = (
            str(bio)
            if bio is not None
            else old_bio
        )
        self.display_name = new_name
        self.bio = new_bio
        bot_config = self.bot_config
        if bot_config is not None:
            try:
                bot_config.display_name = new_name
                bot_config.bio = new_bio
            except Exception:  # noqa: BLE001, S110 - minimal test doubles
                pass
        if self.actor is not None:
            try:
                self.actor.display_name = new_name
                if getattr(self.actor, "bot_config", None) is not None:
                    self.actor.bot_config.display_name = new_name
                    self.actor.bot_config.bio = new_bio
            except Exception:  # noqa: BLE001, S110 - minimal test doubles
                pass
        if record_delta and (new_name != old_name or new_bio != old_bio):
            store = (
                getattr(self.actor, "store", None)
                if self.actor is not None
                else None
            )
            adder = getattr(store, "add_zone_c_delta", None)
            if callable(adder):
                changes: list[str] = []
                if new_name != old_name:
                    changes.append(f"昵称改为「{new_name}」")
                if new_bio != old_bio:
                    changes.append(f"简介改为「{new_bio}」")
                try:
                    adder(
                        "管理员更新了你的昵称/简介：" + "，".join(changes)
                    )
                except Exception:  # noqa: BLE001, S110 - delta is advisory
                    pass

    async def _sync_profile(self) -> None:
        try:
            data = await self._request(
                "PUT",
                "/internal/bots/profile",
                json_body={
                    "displayName": self.display_name,
                    "bio": self.bio,
                    "syncMode": "seed",
                },
                retries=0,
            )
            if isinstance(data, Mapping):
                bot = data.get("bot")
                if isinstance(bot, Mapping) and bot.get("id"):
                    self.server_bot_id = str(bot["id"])
                if isinstance(bot, Mapping):
                    self._apply_profile(
                        bot.get("displayName"),
                        bot.get("bio"),
                        record_delta=False,
                    )
        except Exception as exc:  # noqa: BLE001 - profile sync is best effort
            self._audit(
                "error",
                {"kind": "profile_sync", "error": str(exc)},
            )

    # ------------------------------------------------------------------
    # WebSocket loop
    # ------------------------------------------------------------------
    def _ws_connect_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "additional_headers": self._auth_headers(),
            "open_timeout": 10,
            "ping_interval": None,
            "max_size": 8 * 1024 * 1024,
        }
        if self.is_loopback:
            try:
                import websockets

                parameters = inspect.signature(websockets.connect).parameters
            except (ImportError, TypeError, ValueError):
                parameters = {}
            if "proxy" in parameters:
                kwargs["proxy"] = None
        return kwargs

    async def _ws_loop(self) -> None:
        delay = 0.5
        while not self._stop_flag:
            ping_task: asyncio.Task[Any] | None = None
            try:
                import websockets

                async with websockets.connect(
                    self._ws_url(),
                    **self._ws_connect_kwargs(),
                ) as ws:
                    self._ws = ws
                    await ws.send(
                        json.dumps(
                            {
                                "type": "auth",
                                "accountId": self.account_id,
                                "token": self.bot_token,
                            }
                        )
                    )
                    raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                    auth_frame = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
                    if (
                        not isinstance(auth_frame, Mapping)
                        or auth_frame.get("type") != "auth.ok"
                    ):
                        raise AdapterError(
                            "bot websocket authentication failed",
                            code="ws_auth_failed",
                        )
                    bot = auth_frame.get("bot")
                    if isinstance(bot, Mapping) and bot.get("id"):
                        self.server_bot_id = str(bot["id"])
                    delay = 0.5
                    try:
                        await self.sync_missed_messages_and_deletions()
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001 - sync is best effort
                        self._audit(
                            "error",
                            {"kind": "catchat_sync", "error": str(exc)},
                        )
                    self._connected.set()
                    ping_task = asyncio.create_task(self._ping_loop(ws))
                    while not self._stop_flag:
                        raw = await ws.recv()
                        await self._handle_raw(raw)
                    break
            except asyncio.CancelledError:
                if self._stop_flag:
                    break
                raise
            except Exception as exc:  # noqa: BLE001 - reconnect loop
                self._connected.clear()
                self._ws = None
                if self._stop_flag:
                    break
                self._audit(
                    "error",
                    {"kind": "ws_reconnect", "error": str(exc)},
                )
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30.0)
            finally:
                self._connected.clear()
                self._ws = None
                if ping_task is not None and not ping_task.done():
                    ping_task.cancel()
                    try:
                        await ping_task
                    except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
                        pass

    async def _ping_loop(self, ws: Any) -> None:
        try:
            while not self._stop_flag:
                await asyncio.sleep(self.heartbeat_interval)
                if self._stop_flag:
                    break
                await ws.send(json.dumps({"type": "ping"}))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - connection closed, reader loop handles it
            return

    async def _handle_raw(self, raw: Any) -> None:
        try:
            text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
            frame = json.loads(text)
        except (ValueError, UnicodeDecodeError):
            return
        if not isinstance(frame, Mapping):
            return
        frame_type = frame.get("type")
        try:
            if frame_type == "message.inbound":
                await self._handle_message_inbound(frame)
            elif frame_type == "message.deleted":
                await self._handle_message_deleted(frame)
            elif frame_type == "message.card.updated":
                await self._handle_card_updated(frame)
            elif frame_type == "feed.post.created":
                await self._handle_feed_post_created(frame)
            elif frame_type == "feed.reply.created":
                await self._handle_feed_reply_created(frame)
            elif frame_type == "bot.updated":
                await self._handle_bot_updated(frame)
            elif frame_type in {
                "conversation.created",
                "conversation.updated",
            }:
                await self._handle_conversation_updated(frame)
            elif frame_type == "conversation.archived":
                self._handle_conversation_archived_frame(frame)
            elif frame_type == "conversation.closing":
                self._handle_conversation_closing_frame(frame)
            elif frame_type in {
                "world.proposal.received",
                "world.scene.updated",
                "world.proposal.resolved",
                "world.encounter.greet_candidate",
                "world.arrival.synced",
            }:
                await self._handle_world_event(frame)
        except Exception as exc:  # noqa: BLE001 - malformed frame must not kill ws
            self._audit(
                "error",
                {"kind": "ws_frame", "frame_type": str(frame_type), "error": str(exc)},
            )

    def _apply_status(
        self,
        emoji: Any = _UNSET,
        text: Any = _UNSET,
        updated_at: Any = _UNSET,
    ) -> None:
        old_emoji = self.status_emoji
        old_text = self.status_text
        old_updated = self.status_updated_at
        if emoji is not _UNSET:
            self.status_emoji = str(emoji or "")
        if text is not _UNSET:
            self.status_text = str(text or "")
        if updated_at is not _UNSET:
            self.status_updated_at = updated_at
        if (
            self.status_emoji == old_emoji
            and self.status_text == old_text
            and self.status_updated_at == old_updated
        ):
            return
        for target in (
            self.bot_config,
            self.actor,
            getattr(self.actor, "bot_config", None)
            if self.actor is not None
            else None,
        ):
            if target is None:
                continue
            try:
                target.status_emoji = self.status_emoji
                target.status_text = self.status_text
                target.status_updated_at = self.status_updated_at
            except Exception:  # noqa: BLE001, S110 - minimal test doubles
                pass

    async def _handle_card_updated(
        self, frame: Mapping[str, Any]
    ) -> None:
        conv_id = str(
            frame.get("conversationId")
            or frame.get("conversation_id")
            or ""
        )
        message_id = str(
            frame.get("messageId") or frame.get("message_id") or ""
        )
        raw_card = frame.get("card")
        if not conv_id or not message_id or not isinstance(
            raw_card, Mapping
        ):
            return
        card = dict(raw_card)
        raw_actor = frame.get("actor")
        actor = dict(raw_actor) if isinstance(raw_actor, Mapping) else {}
        actor_id = str(
            actor.get("id")
            or actor.get("actorId")
            or actor.get("actor_id")
            or ""
        )
        actor_name = str(
            actor.get("displayName")
            or actor.get("display_name")
            or actor.get("name")
            or actor_id
            or "成员"
        )
        actor_type = str(actor.get("type") or "user").lower()
        updated_at = frame.get("updatedAt", frame.get("updated_at"))
        summary = _summarize_card_update(card, actor)
        channel_type = self._conversation_types.get(
            conv_id, CHANNEL_GROUP
        )
        if not conv_id in self._conversation_types:
            raw_conv_type = str(
                frame.get("conversationType")
                or frame.get("conversation_type")
                or ""
            ).lower()
            if raw_conv_type == "direct":
                channel_type = CHANNEL_DIRECT
            elif raw_conv_type == "group":
                channel_type = CHANNEL_GROUP
        channel_label = self._conversation_labels.get(
            conv_id, f"会话 {conv_id}"
        )
        digest = hashlib.sha1(
            summary.encode("utf-8")
        ).hexdigest()[:10]
        external_id = (
            f"card_update:{message_id}:{updated_at}:{actor_id}:{digest}"
        )
        envelope = InboundEnvelope(
            channel_type=channel_type,  # type: ignore[arg-type]
            channel_id=conv_id,
            channel_label=channel_label,
            external_msg_id=external_id,
            sender_type=(
                "bot" if actor_type == "bot" else "user"
            ),
            sender_id=actor_id or "system",
            sender_name=actor_name,
            text=summary,
            was_mentioned=False,
            is_mandatory_reply=False,
            meta={
                "event": "message.card.updated",
                "passive_only": True,
                "conversation_id": conv_id,
                "message_id": message_id,
                "actor": actor,
                "actor_id": actor_id,
                "actor_name": actor_name,
                "card": card,
                "card_type": str(
                    card.get("cardType")
                    or card.get("card_type")
                    or ""
                ),
                "card_title": str(card.get("title") or ""),
                "card_state": (
                    dict(card.get("state"))
                    if isinstance(card.get("state"), Mapping)
                    else {}
                ),
                "message_type": "card",
                "updated_at": updated_at,
                "was_mentioned": False,
            },
        )
        await self._emit(envelope)

    async def _handle_bot_updated(self, frame: Mapping[str, Any]) -> None:
        bot = frame.get("bot")
        if not isinstance(bot, Mapping):
            bot = frame
        display_name = bot.get("displayName", bot.get("display_name"))
        bio = bot.get("bio")
        bio_source = str(
            bot.get("bioSource")
            or bot.get("bio_source")
            or "config"
        ).strip().lower()
        status_source = str(
            frame.get("statusSource")
            or frame.get("status_source")
            or bot.get("statusSource")
            or bot.get("status_source")
            or ""
        ).strip().lower()
        old_name = self.display_name
        new_name = (
            str(display_name).strip()
            if display_name is not None and str(display_name).strip()
            else old_name
        )
        old_bio = self.bio
        new_bio = str(bio) if bio is not None else old_bio
        display_changed = new_name != old_name
        bio_changed = new_bio != old_bio
        # Bot self-managed signature/status echo (or identical profile values)
        # must sync memory silently without polluting Zone C with an admin
        # edit delta.
        silent_sync = (not display_changed) and (
            bio_source == "bot"
            or not bio_changed
            or status_source == "bot"
        )
        self._apply_profile(
            display_name,
            bio,
            record_delta=not silent_sync,
        )
        if any(
            key in bot
            for key in (
                "statusEmoji",
                "statusText",
                "statusUpdatedAt",
                "status_emoji",
                "status_text",
                "status_updated_at",
            )
        ):
            emoji_value = (
                bot.get("statusEmoji")
                if "statusEmoji" in bot
                else bot.get("status_emoji", _UNSET)
            )
            text_value = (
                bot.get("statusText")
                if "statusText" in bot
                else bot.get("status_text", _UNSET)
            )
            updated_value = (
                bot.get("statusUpdatedAt")
                if "statusUpdatedAt" in bot
                else bot.get("status_updated_at", _UNSET)
            )
            self._apply_status(
                emoji_value, text_value, updated_value
            )

    def invalidate_world_view_cache(self) -> None:
        self._world_view_cache = None
        self._world_view_cache_timezone = None
        self.world_view = None

    def set_world_view_cache(
        self,
        view: Mapping[str, Any] | None,
        timezone: str | None = None,
    ) -> None:
        if not isinstance(view, Mapping):
            return
        cache = dict(view)
        self._world_view_cache = cache
        if timezone is not None:
            self._world_view_cache_timezone = str(timezone).strip() or None
        self.world_view = cache

    invalidate_world_view = invalidate_world_view_cache

    @property
    def recent_world_notices(self) -> list[Any]:
        self._prune_world_notices()
        return self._recent_world_notices

    @recent_world_notices.setter
    def recent_world_notices(self, value: Any) -> None:
        self._recent_world_notices = list(value or [])

    def _world_notice_now_ms(self) -> int:
        clock = self.world_clock
        if clock is None:
            clock = getattr(self, "clock", None)
        if callable(clock):
            try:
                return int(clock())
            except Exception:  # noqa: BLE001, S110
                pass
        elif isinstance(clock, (int, float)):
            return int(clock)
        return int(time.time() * 1000)

    @staticmethod
    def _notice_expiry_ms(notice: Any) -> int | None:
        raw: Any = None
        if isinstance(notice, Mapping):
            raw = notice.get("expires_at", notice.get("expiresAt"))
            if raw is None and notice.get("ts") is not None:
                try:
                    return int(notice["ts"]) + 10 * 60 * 1000
                except (TypeError, ValueError):
                    return None
        elif hasattr(notice, "expires_at"):
            raw = getattr(notice, "expires_at", None)
        if raw is None:
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    def _prune_world_notices(self, now_ms: int | None = None) -> None:
        now = self._world_notice_now_ms() if now_ms is None else int(now_ms)
        kept = [
            notice
            for notice in self._recent_world_notices
            if (
                self._notice_expiry_ms(notice) is None
                or int(self._notice_expiry_ms(notice) or 0) > now
            )
        ]
        self._recent_world_notices[:] = kept

    def _append_world_notice(
        self,
        text: str,
        *,
        event_type: str,
        now_ms: int | None = None,
    ) -> WorldNotice:
        now = self._world_notice_now_ms() if now_ms is None else int(now_ms)
        self._prune_world_notices(now)
        notice = WorldNotice(
            text,
            ts=now,
            expires_at=now + int(self._world_notice_ttl_ms),
            event=event_type,
        )
        self._recent_world_notices.append(notice)
        if len(self._recent_world_notices) > 2:
            del self._recent_world_notices[:-2]
        return notice

    def consume_recent_world_notices(
        self, now_ms: int | None = None
    ) -> list[WorldNotice]:
        """Return unexpired notices once, then clear the in-memory queue."""

        now = self._world_notice_now_ms() if now_ms is None else int(now_ms)
        self._prune_world_notices(now)
        notices = list(self._recent_world_notices)
        self._recent_world_notices.clear()
        return notices

    consume_world_notices = consume_recent_world_notices
    drain_recent_world_notices = consume_recent_world_notices

    async def _handle_world_event(self, frame: Mapping[str, Any]) -> None:
        event_type = str(frame.get("type") or "").strip()
        if event_type not in {
            "world.proposal.received",
            "world.scene.updated",
            "world.proposal.resolved",
            "world.encounter.greet_candidate",
            "world.arrival.synced",
        }:
            return
        # Any world mutation invalidates the lightweight in-memory view cache.
        self.invalidate_world_view_cache()
        if event_type == "world.arrival.synced":
            arrival_view = frame.get("view")
            if isinstance(arrival_view, Mapping):
                self.set_world_view_cache(arrival_view)
        proposal = frame.get("proposal")
        proposal_data = proposal if isinstance(proposal, Mapping) else {}
        conv_id = str(
            frame.get("conversationId")
            or frame.get("conversation_id")
            or frame.get("worldConversationId")
            or frame.get("world_conversation_id")
            or proposal_data.get("conversationId")
            or proposal_data.get("conversation_id")
            or "world"
        )
        channel_type = self._conversation_types.get(conv_id)
        if channel_type is None:
            raw_type = str(
                frame.get("conversationType")
                or frame.get("conversation_type")
                or ""
            ).lower()
            channel_type = (
                CHANNEL_DIRECT if raw_type in {"direct", "dm"} else CHANNEL_GROUP
            )
        if event_type == "world.arrival.synced" and channel_type is None:
            channel_type = CHANNEL_GROUP
        notice_text = _world_event_notice(event_type, frame)
        proposal_id = str(
            frame.get("proposalId")
            or frame.get("proposal_id")
            or proposal_data.get("id")
            or ""
        )
        scene_id = str(
            frame.get("sceneId")
            or frame.get("scene_id")
            or proposal_data.get("committedSceneId")
            or ""
        )
        status = str(frame.get("status") or proposal_data.get("status") or "")
        notice = self._append_world_notice(
            notice_text, event_type=event_type
        )
        self._audit(
            "world_ws_event",
            {
                "event": event_type,
                "world_event": event_type,
                "notice": notice_text,
                "conversation_id": conv_id,
                "proposal_id": proposal_id or None,
                "scene_id": scene_id or None,
                "status": status or None,
                "reason": frame.get("reason"),
                "place_id": frame.get("placeId") or frame.get("place_id"),
                "user_id": frame.get("userId") or frame.get("user_id"),
                "onsite_summary": frame.get("onsiteSummary")
                or frame.get("onsite_summary"),
                "world_conversation_id": (
                    frame.get("worldConversationId")
                    or frame.get("world_conversation_id")
                ),
                "notice_ts": notice.ts,
                "notice_expires_at": notice.expires_at,
            },
            channel_type=channel_type,
            channel_id=conv_id,
        )
        if event_type == "world.encounter.greet_candidate":
            await self._handle_world_encounter_greet_candidate(frame)
        elif (
            event_type == "world.arrival.synced"
            and str(frame.get("reason") or "") == "en_route_arrived"
        ):
            await self._handle_world_arrival_wake(frame)

    def _world_encounter_quiet_now(self) -> tuple[bool, int]:
        now_ms = self._world_notice_now_ms()
        heartbeat = getattr(self.bot_config, "heartbeat", None)
        if heartbeat is None or not bool(
            getattr(heartbeat, "enabled", True)
        ):
            return False, now_ms
        start = str(
            getattr(heartbeat, "quiet_hours_start", "23:30") or "23:30"
        )
        end = str(
            getattr(heartbeat, "quiet_hours_end", "08:00") or "08:00"
        )
        if start == end:
            return False, now_ms
        tz_name = str(
            getattr(self.bot_config, "timezone", "")
            or getattr(self.runtime_config, "timezone", "")
            or ""
        ).strip()
        try:
            local_dt = datetime.fromtimestamp(
                now_ms / 1000.0, tz=resolve_timezone(tz_name or None)
            )
        except (OverflowError, OSError, TypeError, ValueError):
            return False, now_ms
        return is_in_quiet_hours(local_dt, start, end), now_ms

    @staticmethod
    def _conversation_member_identity(
        member: Mapping[str, Any],
    ) -> tuple[str, str]:
        profile = member.get("profile")
        profile_data = profile if isinstance(profile, Mapping) else {}
        member_type = str(
            member.get("type")
            or member.get("actorType")
            or member.get("actor_type")
            or profile_data.get("type")
            or profile_data.get("actorType")
            or ""
        ).strip().lower()
        member_id = str(
            member.get("actorId")
            or member.get("actor_id")
            or member.get("id")
            or (member.get("userId") if member_type == "user" else "")
            or profile_data.get("id")
            or profile_data.get("actorId")
            or profile_data.get("userId")
            or ""
        ).strip()
        return member_type, member_id

    def _register_direct_conversation(
        self, conv: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        conv_id = str(conv.get("id") or conv.get("conversationId") or "").strip()
        if not conv_id:
            return None
        conv_type = str(conv.get("type") or "direct").strip().lower()
        if conv_type not in {"direct", "dm", CHANNEL_DIRECT}:
            return None
        members = conv.get("members")
        member_list = (
            [dict(item) for item in members if isinstance(item, Mapping)]
            if isinstance(members, list)
            else []
        )
        channel_type = CHANNEL_DIRECT
        label = self._conversation_label(
            conv, channel_type, self.server_bot_id
        )
        self._conversation_types[conv_id] = channel_type
        self._conversation_labels[conv_id] = label
        self._conversation_kinds[conv_id] = str(
            conv.get("kind") or "normal"
        )
        if member_list:
            self._conversation_members[conv_id] = member_list
        return {
            "id": conv_id,
            "type": channel_type,
            "label": label,
            "kind": self._conversation_kinds[conv_id],
            "members": member_list,
        }

    def _clear_conversation_cache(self, conv_id: str) -> None:
        key = str(conv_id or "").strip()
        if not key:
            return
        self._conversation_types.pop(key, None)
        self._conversation_labels.pop(key, None)
        self._conversation_members.pop(key, None)
        self._conversation_kinds.pop(key, None)
        self._archived_world_chats.add(key)

    def _register_conversation_metadata(
        self, conv: Mapping[str, Any]
    ) -> None:
        conv_id = str(conv.get("id") or "").strip()
        if not conv_id:
            return
        raw_type = str(conv.get("type") or "group").strip().lower()
        channel_type = (
            CHANNEL_DIRECT if raw_type in {"direct", "dm"} else CHANNEL_GROUP
        )
        self._conversation_types[conv_id] = channel_type
        self._conversation_labels[conv_id] = self._conversation_label(
            conv, channel_type, self.server_bot_id
        )
        self._conversation_kinds[conv_id] = str(
            conv.get("kind") or "normal"
        )
        raw_members = conv.get("members")
        if isinstance(raw_members, list):
            self._conversation_members[conv_id] = [
                dict(member)
                for member in raw_members
                if isinstance(member, Mapping)
            ]
        self._archived_world_chats.discard(conv_id)

    async def _refresh_conversation_cache(self, conv_id: str) -> None:
        target = str(conv_id or "").strip()
        if not target:
            return
        try:
            conversations = await self.get_conversations()
        except Exception:  # noqa: BLE001 - cache refresh is best effort
            conversations = []
        for conv in conversations:
            if isinstance(conv, Mapping) and str(conv.get("id") or "") == target:
                self._register_conversation_metadata(conv)
                return
        self._conversation_types.setdefault(target, CHANNEL_GROUP)
        self._conversation_labels.setdefault(target, f"现场临时群 {target}")
        self._conversation_kinds.setdefault(target, "world")

    async def _handle_conversation_updated(
        self, frame: Mapping[str, Any]
    ) -> None:
        conv = frame.get("conversation")
        if not isinstance(conv, Mapping):
            return
        conv_id = str(conv.get("id") or "").strip()
        if not conv_id:
            return
        kind = str(conv.get("kind") or "normal")
        if kind == "world" and conv.get("archivedAt") is not None:
            self._clear_conversation_cache(conv_id)
            return
        self._register_conversation_metadata(conv)

    def _handle_conversation_archived_frame(
        self, frame: Mapping[str, Any]
    ) -> None:
        conv_id = str(
            frame.get("conversationId")
            or frame.get("conversation_id")
            or ""
        ).strip()
        if not conv_id:
            return
        self._clear_conversation_cache(conv_id)
        self._audit(
            "conversation_archived",
            {
                "conversation_id": conv_id,
                "reason": frame.get("reason"),
                "archived_at": frame.get("archivedAt")
                or frame.get("archived_at"),
            },
            channel_type=CHANNEL_GROUP,
            channel_id=conv_id,
        )

    def _handle_conversation_closing_frame(
        self, frame: Mapping[str, Any]
    ) -> None:
        conv_id = str(
            frame.get("conversationId")
            or frame.get("conversation_id")
            or ""
        ).strip()
        if not conv_id:
            return
        # Grace-period notice: keep caches intact until conversation.archived.
        self._audit(
            "conversation_closing",
            {
                "conversation_id": conv_id,
                "reason": frame.get("reason"),
                "close_at": frame.get("closeAt")
                or frame.get("close_at"),
                "grace_seconds": frame.get("graceSeconds")
                or frame.get("grace_seconds"),
            },
            channel_type=CHANNEL_GROUP,
            channel_id=conv_id,
        )

    async def _resolve_direct_conversation_for_user(
        self, user_id: str
    ) -> dict[str, Any] | None:
        target = str(user_id or "").strip()
        if not target:
            return None
        conversations = await self.get_conversations()
        candidates: list[dict[str, Any]] = list(conversations)
        # Also inspect cached direct metadata from prior message/event frames.
        for conv_id, members in self._conversation_members.items():
            if conv_id in {str(c.get("id") or "") for c in candidates}:
                continue
            if self._conversation_types.get(conv_id) != CHANNEL_DIRECT:
                continue
            candidates.append(
                {
                    "id": conv_id,
                    "type": "direct",
                    "members": members,
                }
            )
        for conv in candidates:
            if not isinstance(conv, Mapping):
                continue
            resolved = self._register_direct_conversation(conv)
            if resolved is None:
                continue
            members = resolved.get("members") or []
            for member in members:
                if not isinstance(member, Mapping):
                    continue
                member_type, member_id = self._conversation_member_identity(
                    member
                )
                if member_type == "user" and member_id == target:
                    return resolved
        # Best effort: try to open a direct conversation through the public
        # API. If the gateway does not permit it, silently skip rather than
        # falling back to an unrelated group channel.
        try:
            data = await self._request(
                "POST",
                "/api/conversations",
                json_body={"type": "direct", "userIds": [target]},
                retries=0,
            )
        except Exception:  # noqa: BLE001 - direct channel is optional
            return None
        conversation = (
            data.get("conversation")
            if isinstance(data, Mapping)
            else None
        )
        if not isinstance(conversation, Mapping):
            return None
        resolved = self._register_direct_conversation(conversation)
        if resolved is None:
            return None
        for member in resolved.get("members") or []:
            if not isinstance(member, Mapping):
                continue
            member_type, member_id = self._conversation_member_identity(
                member
            )
            if member_type == "user" and member_id == target:
                return resolved
        return None

    async def _handle_world_encounter_greet_candidate(
        self, frame: Mapping[str, Any]
    ) -> None:
        trigger_raw = frame.get("triggerActor")
        trigger_actor = (
            dict(trigger_raw) if isinstance(trigger_raw, Mapping) else {}
        )
        if isinstance(trigger_raw, str) and trigger_raw.strip():
            trigger_actor.setdefault("displayName", trigger_raw.strip())
        trigger_type = str(
            trigger_actor.get("actorType")
            or trigger_actor.get("actor_type")
            or trigger_actor.get("type")
            or ""
        ).strip().lower()
        trigger_id = str(
            trigger_actor.get("actorId")
            or trigger_actor.get("actor_id")
            or trigger_actor.get("id")
            or ""
        ).strip()
        trigger_name = str(
            trigger_actor.get("displayName")
            or trigger_actor.get("display_name")
            or trigger_actor.get("name")
            or frame.get("triggerName")
            or frame.get("actorName")
            or "用户"
        ).strip() or "用户"
        user_id = str(
            frame.get("userId")
            or frame.get("user_id")
            or (trigger_id if trigger_type == "user" else "")
            or ""
        ).strip()
        place_name = str(
            frame.get("placeName")
            or frame.get("place_name")
            or frame.get("location")
            or "附近"
        ).strip() or "附近"
        place_id = str(
            frame.get("placeId") or frame.get("place_id") or ""
        ).strip()
        raw_nearby = frame.get("nearbyNames")
        if raw_nearby is None:
            raw_nearby = frame.get("nearby_names")
        if isinstance(raw_nearby, str) and raw_nearby.strip():
            nearby_names = [
                part.strip()
                for part in raw_nearby.replace("，", "、")
                .replace(",", "、")
                .split("、")
                if part.strip()
            ]
        elif isinstance(raw_nearby, (list, tuple)):
            nearby_names = [
                str(item) for item in raw_nearby if str(item or "").strip()
            ]
        else:
            nearby_names = []
        if not user_id:
            self._audit(
                "world_encounter_skipped",
                {"reason": "missing_user_id", "place_name": place_name},
            )
            return
        world_conv_id = str(
            frame.get("worldConversationId")
            or frame.get("world_conversation_id")
            or ""
        ).strip()
        if world_conv_id:
            await self._refresh_conversation_cache(world_conv_id)
            channel_id = world_conv_id
            channel_type = CHANNEL_GROUP
            channel_label = str(
                self._conversation_labels.get(world_conv_id)
                or f"现场临时群「{place_name}」"
            )
        else:
            direct = await self._resolve_direct_conversation_for_user(user_id)
            if direct is None:
                self._audit(
                    "world_encounter_skipped",
                    {
                        "reason": "no_direct_conversation",
                        "place_name": place_name,
                        "user_id": user_id,
                    },
                )
                return
            channel_id = str(direct.get("id") or "")
            channel_type = str(direct.get("type") or CHANNEL_DIRECT)
            channel_label = str(
                direct.get("label") or f"私聊「{trigger_name}」"
            )
        quiet, now_ms = self._world_encounter_quiet_now()
        if quiet:
            self._audit(
                "world_encounter_skipped",
                {
                    "reason": "quiet_hours",
                    "place_name": place_name,
                    "user_id": user_id,
                },
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return
        envelope = InboundEnvelope(
            channel_type=channel_type,  # type: ignore[arg-type]
            channel_id=channel_id,
            channel_label=channel_label,
            external_msg_id=(
                f"world_encounter:{place_id or place_name}:{user_id}:{now_ms}"
            ),
            event_type="world.encounter.greet",
            sender_type="system",
            sender_id="world",
            sender_name="同地偶遇",
            text=f"[同地偶遇] 你刚好在「{place_name}」碰见了{trigger_name}",
            was_mentioned=False,
            is_direct_addressed=False,
            is_mandatory_reply=False,
            meta={
                "world_encounter_greet": True,
                "trigger": "world.encounter.greet",
                "place_name": place_name,
                "placeName": place_name,
                "nearby_names": nearby_names,
                "nearbyNames": nearby_names,
                "place_id": place_id or None,
                "placeId": place_id or None,
                "user_id": user_id,
                "userId": user_id,
                "trigger_actor": trigger_actor,
                "triggerActor": trigger_actor,
                "world_conversation_id": world_conv_id or None,
                "worldConversationId": world_conv_id or None,
                "conversation_kind": "world" if world_conv_id else None,
                "event_type": "world.encounter.greet",
                "is_mandatory_reply": False,
            },
        )
        await self._emit(envelope)

    async def _handle_world_arrival_wake(
        self, frame: Mapping[str, Any]
    ) -> None:
        place_name = str(
            frame.get("placeName")
            or frame.get("place_name")
            or "现场"
        ).strip() or "现场"
        place_id = str(
            frame.get("placeId") or frame.get("place_id") or ""
        ).strip()
        summary = str(
            frame.get("onsiteSummary")
            or frame.get("onsite_summary")
            or ""
        ).strip()
        notice_text = summary or f"你已到达「{place_name}」"
        world_conv_id = str(
            frame.get("worldConversationId")
            or frame.get("world_conversation_id")
            or ""
        ).strip()
        quiet, now_ms = self._world_encounter_quiet_now()
        if quiet:
            self._audit(
                "world_arrival_wake_skipped",
                {
                    "reason": "quiet_hours",
                    "place_name": place_name,
                    "place_id": place_id or None,
                    "world_conversation_id": world_conv_id or None,
                },
            )
            return
        user_id = str(
            frame.get("userId")
            or frame.get("user_id")
            or ""
        ).strip()
        if not user_id:
            view = frame.get("view")
            view_data = view if isinstance(view, Mapping) else {}
            for key in (
                "nearbyActors",
                "nearby_actors",
                "physicalCompanions",
                "physical_companions",
            ):
                raw_items = view_data.get(key)
                if not isinstance(raw_items, list):
                    continue
                for item in raw_items:
                    if not isinstance(item, Mapping):
                        continue
                    actor_type = str(
                        item.get("actorType")
                        or item.get("actor_type")
                        or item.get("type")
                        or ""
                    ).strip().lower()
                    if actor_type and actor_type != "user":
                        continue
                    candidate = str(
                        item.get("actorId")
                        or item.get("actor_id")
                        or item.get("userId")
                        or item.get("user_id")
                        or item.get("id")
                        or ""
                    ).strip()
                    if (
                        candidate
                        and actor_type == "user"
                    ):
                        user_id = candidate
                        break
                if user_id:
                    break
            if not user_id:
                raw_users = frame.get("coLocatedUserIds")
                if isinstance(raw_users, list) and raw_users:
                    user_id = str(raw_users[0] or "").strip()
        if world_conv_id:
            try:
                await self._refresh_conversation_cache(world_conv_id)
            except Exception as exc:  # noqa: BLE001 - cache refresh best effort
                self._audit(
                    "error",
                    {
                        "kind": "refresh_conversation",
                        "conversation_id": world_conv_id,
                        "error": str(exc),
                    },
                )
            channel_id = world_conv_id
            channel_type = CHANNEL_GROUP
            channel_label = str(
                self._conversation_labels.get(world_conv_id)
                or f"现场临时群「{place_name}」"
            )
        else:
            if not user_id:
                self._audit(
                    "world_arrival_wake_skipped",
                    {
                        "reason": "no_route",
                        "place_name": place_name,
                        "place_id": place_id or None,
                    },
                )
                return
            direct = await self._resolve_direct_conversation_for_user(
                user_id
            )
            if direct is None:
                self._audit(
                    "world_arrival_wake_skipped",
                    {
                        "reason": "no_direct_conversation",
                        "place_name": place_name,
                        "user_id": user_id,
                    },
                )
                return
            channel_id = str(direct.get("id") or "")
            channel_type = str(
                direct.get("type") or CHANNEL_DIRECT
            )
            channel_label = str(
                direct.get("label") or f"私聊「{place_name}」"
            )
        envelope = InboundEnvelope(
            channel_type=channel_type,  # type: ignore[arg-type]
            channel_id=channel_id,
            channel_label=channel_label,
            external_msg_id=(
                f"world_arrival:{place_id or place_name}:{now_ms}"
            ),
            event_type="world.arrival.synced",
            sender_type="system",
            sender_id="world",
            sender_name="到场同步",
            text=f"[赶路到场] {notice_text}",
            was_mentioned=False,
            is_direct_addressed=False,
            is_mandatory_reply=False,
            meta={
                "world_arrival_wake": True,
                "trigger": "world.arrival.en_route_arrived",
                "reason": "en_route_arrived",
                "event_type": "world.arrival.synced",
                "place_name": place_name,
                "placeName": place_name,
                "place_id": place_id or None,
                "placeId": place_id or None,
                "onsite_summary": summary,
                "onsiteSummary": summary,
                "world_conversation_id": world_conv_id or None,
                "worldConversationId": world_conv_id or None,
                "conversation_kind": "world" if world_conv_id else None,
                "user_id": user_id or None,
                "userId": user_id or None,
                "is_mandatory_reply": False,
            },
        )
        await self._emit(envelope)

    async def _handle_world_proposal_received(
        self, frame: Mapping[str, Any]
    ) -> None:
        await self._handle_world_event(
            {"type": "world.proposal.received", **dict(frame)}
        )

    async def _handle_world_scene_updated(
        self, frame: Mapping[str, Any]
    ) -> None:
        await self._handle_world_event(
            {"type": "world.scene.updated", **dict(frame)}
        )

    async def _handle_world_proposal_resolved(
        self, frame: Mapping[str, Any]
    ) -> None:
        await self._handle_world_event(
            {"type": "world.proposal.resolved", **dict(frame)}
        )

    # ------------------------------------------------------------------
    # Persistent catchup cursors / offline sync (#02/#03)
    # ------------------------------------------------------------------
    _INBOUND_CURSOR_KEY = "catchat_inbound_cursor"
    _DELETION_CURSOR_KEY = "catchat_deletion_cursor"

    @staticmethod
    def _cursor_timestamp(value: Any) -> int | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return None
        return parsed if parsed > 0 else None

    def _kv_get(self, key: str) -> str | None:
        store = (
            getattr(self.actor, "store", None)
            if self.actor is not None
            else None
        )
        if store is not None:
            getter = getattr(store, "get_kv", None)
            if callable(getter):
                try:
                    value = getter(key)
                    return None if value is None else str(value)
                except Exception as exc:  # noqa: BLE001
                    self._audit(
                        "error",
                        {"kind": "runtime_kv_get", "key": key, "error": str(exc)},
                    )
            getter = getattr(store, "get_state", None)
            if callable(getter):
                try:
                    value = getter(key)
                    return None if value is None else str(value)
                except Exception:  # noqa: BLE001, S110
                    pass
        return self._memory_kv.get(key)

    def _kv_set(self, key: str, value: Any) -> None:
        stored = value if isinstance(value, str) else str(value)
        store = (
            getattr(self.actor, "store", None)
            if self.actor is not None
            else None
        )
        if store is not None:
            setter = getattr(store, "set_kv", None)
            if callable(setter):
                try:
                    setter(key, stored)
                    return
                except Exception as exc:  # noqa: BLE001
                    self._audit(
                        "error",
                        {"kind": "runtime_kv_set", "key": key, "error": str(exc)},
                    )
            setter = getattr(store, "set_state", None)
            if callable(setter):
                try:
                    setter(key, stored)
                    return
                except Exception:  # noqa: BLE001, S110
                    pass
        self._memory_kv[str(key)] = stored

    def _read_cursor(self, key: str) -> dict[str, Any] | None:
        raw = self._kv_get(key)
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if not isinstance(parsed, Mapping):
            return None
        ts = self._cursor_timestamp(parsed.get("ts"))
        if ts is None:
            return None
        return {"ts": ts, "id": str(parsed.get("id") or "")}

    def _write_cursor(self, key: str, ts: Any, cursor_id: Any) -> bool:
        parsed_ts = self._cursor_timestamp(ts)
        if parsed_ts is None:
            return False
        parsed_id = str(cursor_id or "")
        existing = self._read_cursor(key)
        if existing is not None:
            if parsed_ts < int(existing["ts"]):
                return False
            if (
                parsed_ts == int(existing["ts"])
                and parsed_id <= str(existing["id"])
            ):
                return False
        payload = json.dumps(
            {"ts": parsed_ts, "id": parsed_id}, ensure_ascii=False
        )
        self._kv_set(key, payload)
        return True

    def _advance_inbound_cursor_from_message(
        self, message: Mapping[str, Any]
    ) -> None:
        message_id = str(message.get("id") or "").strip()
        ts = self._cursor_timestamp(
            message.get("createdAt", message.get("created_at"))
        )
        if not message_id or ts is None:
            return
        self._write_cursor(self._INBOUND_CURSOR_KEY, ts, message_id)

    def _advance_deletion_cursor_from_frame(
        self, frame: Mapping[str, Any]
    ) -> None:
        message_id = str(
            frame.get("messageId") or frame.get("message_id") or ""
        ).strip()
        ts = self._cursor_timestamp(
            frame.get("deletedAt", frame.get("deleted_at"))
        )
        if not message_id or ts is None:
            return
        self._write_cursor(self._DELETION_CURSOR_KEY, ts, message_id)

    async def _fetch_sync_server_now(self, path: str) -> int | None:
        try:
            payload = await self._request(
                "GET", path, params={"sinceTs": 0}, retries=0
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - old gateway / network degrade
            self._audit(
                "error",
                {
                    "kind": "catchat_sync_baseline",
                    "endpoint": path,
                    "status": getattr(exc, "status_code", None),
                    "error": str(exc),
                },
            )
            return None
        if not isinstance(payload, Mapping):
            return None
        return self._cursor_timestamp(
            payload.get("serverNow", payload.get("server_now"))
        )

    async def _sync_inbound_catchup(self) -> int:
        cursor = self._read_cursor(self._INBOUND_CURSOR_KEY)
        if cursor is None:
            server_now = await self._fetch_sync_server_now(
                "/internal/messages/catchup"
            )
            if server_now is None:
                server_now = int(time.time() * 1000)
            self._write_cursor(
                self._INBOUND_CURSOR_KEY, server_now, ""
            )
            return 0
        delivered = 0
        for _page in range(5):
            try:
                payload = await self._request(
                    "GET",
                    "/internal/messages/catchup",
                    params={
                        "sinceTs": int(cursor["ts"]),
                        "sinceId": str(cursor["id"]),
                        "limit": 50,
                    },
                    retries=0,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - old gateway / network degrade
                self._audit(
                    "error",
                    {
                        "kind": "message_catchup",
                        "status": getattr(exc, "status_code", None),
                        "error": str(exc),
                    },
                )
                break
            items = (
                payload.get("messages")
                if isinstance(payload, Mapping)
                else None
            )
            if not isinstance(items, list) or not items:
                break
            advanced = False
            stop = False
            for item in items:
                if not isinstance(item, Mapping):
                    continue
                message = item.get("message")
                if not isinstance(message, Mapping):
                    continue
                try:
                    await self._handle_message_inbound(item)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    self._audit(
                        "error",
                        {
                            "kind": "message_catchup_item",
                            "message_id": str(message.get("id") or ""),
                            "error": str(exc),
                        },
                    )
                    stop = True
                    break
                delivered += 1
                before = self._read_cursor(self._INBOUND_CURSOR_KEY)
                self._advance_inbound_cursor_from_message(message)
                after = self._read_cursor(self._INBOUND_CURSOR_KEY)
                if after is not None and after != before:
                    advanced = True
            updated_cursor = self._read_cursor(self._INBOUND_CURSOR_KEY)
            if updated_cursor is not None:
                cursor = updated_cursor
            if stop:
                break
            if not bool(
                payload.get("hasMore")
                if isinstance(payload, Mapping)
                else False
            ):
                break
            if not advanced:
                break
        return delivered

    async def _sync_deletion_catchup(self) -> int:
        cursor = self._read_cursor(self._DELETION_CURSOR_KEY)
        if cursor is None:
            server_now = await self._fetch_sync_server_now(
                "/internal/messages/deletions"
            )
            if server_now is None:
                server_now = int(time.time() * 1000)
            self._write_cursor(
                self._DELETION_CURSOR_KEY, server_now, ""
            )
            return 0
        delivered = 0
        for _page in range(5):
            try:
                payload = await self._request(
                    "GET",
                    "/internal/messages/deletions",
                    params={
                        "sinceTs": int(cursor["ts"]),
                        "sinceId": str(cursor["id"]),
                    },
                    retries=0,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - old gateway / network degrade
                self._audit(
                    "error",
                    {
                        "kind": "deletion_catchup",
                        "status": getattr(exc, "status_code", None),
                        "error": str(exc),
                    },
                )
                break
            items = (
                payload.get("deletions")
                if isinstance(payload, Mapping)
                else None
            )
            if not isinstance(items, list) or not items:
                break
            advanced = False
            stop = False
            for item in items:
                if not isinstance(item, Mapping):
                    continue
                conv_id = str(
                    item.get("conversationId")
                    or item.get("conversation_id")
                    or ""
                ).strip()
                message_id = str(
                    item.get("messageId")
                    or item.get("message_id")
                    or ""
                ).strip()
                if not conv_id or not message_id:
                    continue
                deleted_at = self._cursor_timestamp(
                    item.get("deletedAt", item.get("deleted_at"))
                )
                frame = {
                    "type": "message.deleted",
                    "conversationId": conv_id,
                    "messageId": message_id,
                    "deletedAt": deleted_at or 0,
                    "deletedByType": item.get("deletedByType")
                    or item.get("deleted_by_type"),
                    "deletedById": item.get("deletedById")
                    or item.get("deleted_by_id"),
                }
                try:
                    await self._handle_message_deleted(frame)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    self._audit(
                        "error",
                        {
                            "kind": "deletion_catchup_item",
                            "message_id": message_id,
                            "error": str(exc),
                        },
                    )
                    stop = True
                    break
                delivered += 1
                before = self._read_cursor(self._DELETION_CURSOR_KEY)
                if deleted_at is not None:
                    self._write_cursor(
                        self._DELETION_CURSOR_KEY,
                        deleted_at,
                        message_id,
                    )
                after = self._read_cursor(self._DELETION_CURSOR_KEY)
                if after is not None and after != before:
                    advanced = True
            updated_cursor = self._read_cursor(self._DELETION_CURSOR_KEY)
            if updated_cursor is not None:
                cursor = updated_cursor
            if stop:
                break
            if not bool(
                payload.get("hasMore")
                if isinstance(payload, Mapping)
                else False
            ):
                break
            if not advanced:
                break
        return delivered

    async def sync_missed_messages_and_deletions(
        self,
    ) -> dict[str, int]:
        """Best-effort reconnect catchup for missed messages and deletions."""

        message_count = 0
        deletion_count = 0
        try:
            message_count = await self._sync_inbound_catchup()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - never break caller loop
            self._audit(
                "error",
                {"kind": "catchat_sync", "error": str(exc)},
            )
        try:
            deletion_count = await self._sync_deletion_catchup()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - never break caller loop
            self._audit(
                "error",
                {"kind": "catchat_sync", "error": str(exc)},
            )
        return {
            "messages": int(message_count),
            "deletions": int(deletion_count),
        }

    async def _emit(self, envelope: InboundEnvelope) -> None:
        sink = None
        if self.actor is not None and hasattr(self.actor, "ingest_event"):
            sink = self.actor.ingest_event
        elif callable(self._on_event):
            sink = self._on_event
        if sink is None:
            return
        try:
            result = sink(envelope)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:  # noqa: BLE001
            self._audit(
                "error",
                {"kind": "ingest", "error": str(exc)},
                channel_type=envelope.channel_type,
                channel_id=envelope.channel_id,
            )

    # ------------------------------------------------------------------
    # Frame conversion
    # ------------------------------------------------------------------
    async def _download_media_data_uri(
        self, upload_id: str, mime_type: str | None = None
    ) -> str | None:
        try:
            response = await self._request(
                "GET", f"/internal/media/{upload_id}", expect_json=False, retries=1
            )
            content = response.content if hasattr(response, "content") else b""
            if not content:
                return None
            mime = mime_type or (
                response.headers.get("content-type") if hasattr(response, "headers") else None
            )
            mime = str(mime or "image/png").split(";")[0].strip() or "image/png"
            encoded = base64.b64encode(content).decode("ascii")
            return f"data:{mime};base64,{encoded}"
        except Exception:  # noqa: BLE001 - media best effort
            return None

    async def _prepare_attachments(self, raw_attachments: Any) -> list[dict[str, Any]]:
        if raw_attachments is None:
            return []
        items = raw_attachments if isinstance(raw_attachments, list) else [raw_attachments]
        prepared: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            attachment = dict(item)
            kind = str(attachment.get("kind") or "")
            mime = str(attachment.get("mimeType") or attachment.get("mime_type") or "")
            upload_id = attachment.get("id") or attachment.get("uploadId")
            if upload_id and (kind == "image" or mime.startswith("image/")):
                data_uri = await self._download_media_data_uri(
                    str(upload_id), mime or None
                )
                if data_uri:
                    attachment["data_uri"] = data_uri
            prepared.append(attachment)
        return prepared

    @staticmethod
    def _conversation_label(
        conversation: Mapping[str, Any],
        channel_type: str,
        self_bot_id: str | None,
    ) -> str:
        title = conversation.get("title")
        if is_group_channel(channel_type):
            return f"群聊「{title}」" if title else "群聊"
        members = conversation.get("members")
        if isinstance(members, list):
            for member in members:
                if not isinstance(member, Mapping):
                    continue
                profile = member.get("profile")
                if isinstance(profile, Mapping):
                    member_id = profile.get("id")
                    name = profile.get("displayName")
                else:
                    member_id = member.get("id")
                    name = member.get("displayName") or member.get("name")
                if self_bot_id and str(member_id) == str(self_bot_id):
                    continue
                if name:
                    return f"私聊「{name}」"
        if title:
            return f"私聊「{title}」"
        return "私聊"

    async def _handle_message_inbound(self, frame: Mapping[str, Any]) -> None:
        message = frame.get("message")
        conversation = frame.get("conversation")
        group_context = frame.get("groupContext")
        if not isinstance(message, Mapping):
            return
        if not isinstance(conversation, Mapping):
            conversation = {}
        if not isinstance(group_context, Mapping):
            group_context = {}
        sender = message.get("sender")
        if not isinstance(sender, Mapping):
            sender = {}
        sender_type = str(message.get("senderType") or sender.get("type") or "user")
        if sender_type not in {"user", "bot"}:
            sender_type = "user"
        sender_id = str(
            sender.get("id")
            or message.get("senderId")
            or message.get("sender_id")
            or ""
        )
        if (
            sender_type == "bot"
            and self.server_bot_id
            and sender_id == self.server_bot_id
        ):
            return
        conv_id = str(
            conversation.get("id")
            or message.get("conversationId")
            or message.get("conversation_id")
            or ""
        )
        conv_type_raw = str(conversation.get("type") or "direct").lower()
        channel_type = (
            CHANNEL_GROUP if conv_type_raw == "group" else CHANNEL_DIRECT
        )
        channel_label = self._conversation_label(
            conversation, channel_type, self.server_bot_id
        )
        self._conversation_types[conv_id] = channel_type
        self._conversation_labels[conv_id] = channel_label
        conversation_kind = str(
            conversation.get("kind")
            or frame.get("conversationKind")
            or frame.get("conversation_kind")
            or "normal"
        )
        self._conversation_kinds[conv_id] = conversation_kind
        raw_members = conversation.get("members")
        if conv_id and isinstance(raw_members, list):
            self._conversation_members[conv_id] = [
                dict(member)
                for member in raw_members
                if isinstance(member, Mapping)
            ]
        attachment = message.get("attachment")
        attachments = (
            await self._prepare_attachments([attachment])
            if isinstance(attachment, Mapping)
            else []
        )
        raw_mentioned = message.get(
            "mentionedBotIds", message.get("mentioned_bot_ids", [])
        )
        mentioned_ids = (
            [str(item) for item in raw_mentioned]
            if isinstance(raw_mentioned, (list, tuple, set))
            else []
        )
        was_mentioned = bool(group_context.get("wasMentioned"))
        if not was_mentioned:
            own_ids = {
                str(value)
                for value in (
                    self.server_bot_id,
                    getattr(self.bot_config, "id", None),
                )
                if value
            }
            if own_ids.intersection(mentioned_ids):
                was_mentioned = True
        meta: dict[str, Any] = {
            "conversation_id": conv_id,
            "conversation_type": conv_type_raw,
            "conversation_kind": conversation_kind,
            "world_place_id": conversation.get("worldPlaceId")
            or conversation.get("world_place_id"),
            "conversation_title": conversation.get("title"),
            "autonomyEnabled": group_context.get("autonomyEnabled", True),
            "bots_since_last_user": group_context.get("botsSinceLastUser", 0),
            "in_flight_speakers": group_context.get("inFlightSpeakers", []),
            "wasMentioned": was_mentioned,
            "mentioned_bot_ids": mentioned_ids,
            "reply_to_id": message.get("replyToId"),
            "message_type": message.get("type", "text"),
        }
        envelope = InboundEnvelope(
            channel_type=channel_type,
            channel_id=conv_id,
            channel_label=channel_label,
            external_msg_id=(
                str(message["id"]) if message.get("id") is not None else None
            ),
            sender_type=sender_type,  # type: ignore[arg-type]
            sender_id=sender_id,
            sender_name=str(
                sender.get("displayName")
                or sender.get("name")
                or sender_id
                or "未知成员"
            ),
            text=str(message.get("text") or ""),
            attachments=attachments,
            was_mentioned=was_mentioned,
            is_mandatory_reply=(
                is_direct_channel(channel_type) or was_mentioned
            ),
            meta=meta,
        )
        await self._emit(envelope)
        self._advance_inbound_cursor_from_message(message)

    async def _handle_message_deleted(self, frame: Mapping[str, Any]) -> None:
        conv_id = str(frame.get("conversationId") or frame.get("conversation_id") or "")
        message_id = str(frame.get("messageId") or frame.get("message_id") or "")
        if not conv_id or not message_id:
            return
        channel_type = self._conversation_types.get(conv_id, CHANNEL_GROUP)
        label = self._conversation_labels.get(conv_id, f"会话 {conv_id}")
        envelope = InboundEnvelope(
            channel_type=channel_type,  # type: ignore[arg-type]
            channel_id=conv_id,
            channel_label=label,
            external_msg_id=f"deleted:{message_id}",
            sender_type="user",
            sender_id="system",
            sender_name="系统",
            text="[消息已撤回]",
            was_mentioned=False,
            is_mandatory_reply=False,
            meta={
                "event": "message.deleted",
                "conversation_id": conv_id,
                "message_id": message_id,
                "passive_only": True,
            },
        )
        await self._emit(envelope)
        self._advance_deletion_cursor_from_frame(frame)

    async def _handle_feed_post_created(self, frame: Mapping[str, Any]) -> None:
        post = frame.get("post")
        if not isinstance(post, Mapping):
            return
        author = post.get("author")
        if not isinstance(author, Mapping):
            author = {}
        author_type = str(post.get("authorType") or author.get("type") or "user")
        if author_type not in {"user", "bot"}:
            author_type = "user"
        author_id = str(author.get("id") or post.get("authorId") or "")
        if (
            author_type == "bot"
            and self.server_bot_id
            and author_id == self.server_bot_id
        ):
            return
        post_id = str(post.get("id") or "")
        was_mentioned = bool(
            frame.get(
                "wasMentioned", frame.get("was_mentioned", False)
            )
        )
        attachments = await self._prepare_attachments(post.get("attachments"))
        envelope = InboundEnvelope(
            channel_type="feed",
            channel_id="public_feed",
            channel_label=f"动态广场 #{post_id}" if post_id else "动态广场",
            external_msg_id=f"feed_post:{post_id}",
            sender_type=author_type,  # type: ignore[arg-type]
            sender_id=author_id,
            sender_name=str(
                author.get("displayName") or author.get("name") or author_id or "动态作者"
            ),
            text=str(post.get("content") or ""),
            attachments=attachments,
            was_mentioned=was_mentioned,
            is_mandatory_reply=False,
            meta={
                "event": "feed.post.created",
                "post_id": post_id,
                "post": dict(post),
                "author_id": author_id,
                "author_type": author_type,
                "tags": post.get("tags", []),
                "was_mentioned": was_mentioned,
                "wasMentioned": was_mentioned,
            },
        )
        await self._emit(envelope)

    async def _handle_feed_reply_created(self, frame: Mapping[str, Any]) -> None:
        reply = frame.get("reply")
        if not isinstance(reply, Mapping):
            return
        post = frame.get("post")
        if not isinstance(post, Mapping):
            post = {}
        author = reply.get("author")
        if not isinstance(author, Mapping):
            author = {}
        author_type = str(reply.get("authorType") or author.get("type") or "user")
        if author_type not in {"user", "bot"}:
            author_type = "user"
        author_id = str(author.get("id") or reply.get("authorId") or "")
        if (
            author_type == "bot"
            and self.server_bot_id
            and author_id == self.server_bot_id
        ):
            return
        post_id = str(
            frame.get("postId") or post.get("id") or reply.get("postId") or ""
        )
        reply_id = str(reply.get("id") or "")
        was_mentioned = bool(
            frame.get(
                "wasMentioned", frame.get("was_mentioned", False)
            )
        )
        attachments = await self._prepare_attachments(reply.get("attachments"))
        envelope = InboundEnvelope(
            channel_type="feed",
            channel_id="public_feed",
            channel_label=f"动态广场 #{post_id}" if post_id else "动态广场",
            external_msg_id=f"feed_reply:{reply_id}",
            sender_type=author_type,  # type: ignore[arg-type]
            sender_id=author_id,
            sender_name=str(
                author.get("displayName") or author.get("name") or author_id or "评论者"
            ),
            text=str(reply.get("content") or ""),
            attachments=attachments,
            was_mentioned=was_mentioned,
            is_mandatory_reply=False,
            meta={
                "event": "feed.reply.created",
                "post_id": post_id,
                "post": dict(post),
                "reply": dict(reply),
                "reply_id": reply_id,
                "parent_reply_id": reply.get("parentReplyId"),
                "author_id": author_id,
                "author_type": author_type,
                "author_name": str(
                    author.get("displayName")
                    or author.get("name")
                    or author_id
                    or "评论者"
                ),
                "was_mentioned": was_mentioned,
                "wasMentioned": was_mentioned,
            },
        )
        await self._emit(envelope)

    # ------------------------------------------------------------------
    # REST transport
    # ------------------------------------------------------------------
    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        content: bytes | None = None,
        content_type: str | None = None,
        expect_json: bool = True,
        retries: int | None = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        headers = self._auth_headers()
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        elif content is not None:
            headers["Content-Type"] = content_type or "application/octet-stream"
        attempts = (
            self.retry_attempts if retries is None else max(0, int(retries))
        )
        last_error: Exception | None = None
        for attempt in range(attempts + 1):
            try:
                response = await self._client.request(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json=json_body,
                    content=content,
                )
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < attempts:
                    await self._sleep_backoff(attempt)
                    continue
                raise AdapterError(
                    f"network error talking to chat_server: {exc}",
                    code="network_error",
                ) from exc

            status = response.status_code
            if 200 <= status < 300:
                if not expect_json:
                    return response
                if not response.content:
                    return {}
                try:
                    return response.json()
                except ValueError:
                    return {}
            try:
                payload = response.json()
            except ValueError:
                payload = {"raw": response.text[:1000]}
            error_obj = (
                payload.get("error")
                if isinstance(payload, Mapping) and isinstance(payload.get("error"), Mapping)
                else {}
            )
            code = str(
                error_obj.get("code")
                or ("EMERGENCY_BREAKER" if status == 429 and "EMERGENCY" in response.text else "http_error")
            )
            message = str(error_obj.get("message") or response.text[:500])
            if status == 429 and code == "EMERGENCY_BREAKER":
                self._audit(
                    "error",
                    {
                        "kind": "EMERGENCY_BREAKER",
                        "method": method,
                        "path": path,
                        "status": status,
                        "message": message,
                    },
                )
                raise AdapterError(
                    message or "EMERGENCY_BREAKER",
                    code="EMERGENCY_BREAKER",
                    status_code=status,
                    payload=payload,
                )
            retryable = status == 429 or status >= 500
            if retryable and attempt < attempts:
                last_error = AdapterError(
                    message, code=code, status_code=status, payload=payload
                )
                await self._sleep_backoff(attempt)
                continue
            raise AdapterError(
                message or f"HTTP {status}",
                code=code,
                status_code=status,
                payload=payload,
            )
        if last_error is not None:
            raise last_error
        raise AdapterError("request failed", code="request_failed")

    def _resolve_upload_path(self, image_path: str) -> Path:
        workspace = (
            getattr(self.actor, "workspace", None)
            if self.actor is not None
            else None
        )
        if workspace is not None:
            try:
                raw_path = Path(image_path)
                if raw_path.is_absolute():
                    root = FilesystemTools(workspace).root.resolve()
                    candidate = raw_path.resolve()
                    if not candidate.is_relative_to(root):
                        raise PermissionError(
                            "image path is outside the bot workspace"
                        )
                    if not candidate.exists():
                        raise FileNotFoundError(f"file not found: {image_path}")
                    if not candidate.is_file():
                        raise IsADirectoryError(
                            f"not a regular file: {image_path}"
                        )
                    return candidate
                return resolve_workspace_file(workspace, image_path)
            except Exception as exc:
                raise AdapterError(
                    f"invalid image path: {exc}", code="invalid_image_path"
                ) from exc
        path = Path(image_path)
        if not path.is_file():
            raise AdapterError(
                f"file not found: {image_path}", code="file_not_found"
            )
        return path

    async def _upload_file(self, image_path: str, *, kind: str = "image") -> dict[str, Any]:
        path = self._resolve_upload_path(image_path)
        data = path.read_bytes()
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        response = await self._request(
            "POST",
            "/internal/uploads",
            params={"kind": kind, "filename": path.name},
            content=data,
            content_type=mime,
        )
        upload = response.get("upload") if isinstance(response, Mapping) else None
        if not isinstance(upload, Mapping) or not upload.get("id"):
            raise AdapterError("upload response missing attachment id", code="upload_failed")
        return dict(upload)

    # ------------------------------------------------------------------
    # ChannelAdapter API
    # ------------------------------------------------------------------
    async def send_text(
        self,
        channel_id: str,
        text: str,
        *,
        reply_to_id: str | None = None,
        image_path: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool | None = None,
    ) -> dict[str, Any]:
        nonce = client_nonce or uuid.uuid4().hex
        try:
            upload_id: str | None = None
            if image_path:
                upload = await self._upload_file(image_path, kind="image")
                upload_id = str(upload["id"])
            payload: dict[str, Any] = {
                "type": "image" if upload_id else "text",
                "clientNonce": nonce,
            }
            if upload_id:
                payload["uploadId"] = upload_id
                if text:
                    payload["text"] = text
            else:
                payload["text"] = text
            if reply_to_id:
                payload["replyToId"] = reply_to_id
            if is_autonomous is not None:
                payload["isAutonomous"] = bool(is_autonomous)
            data = await self._request(
                "POST",
                f"/internal/conversations/{channel_id}/messages",
                json_body=payload,
            )
            message = data.get("message") if isinstance(data, Mapping) else None
            message_id = message.get("id") if isinstance(message, Mapping) else None
            return {
                "ok": True,
                "id": message_id,
                "message": message if isinstance(message, Mapping) else {},
            }
        except AdapterError as exc:
            if exc.code == "WORLD_CHAT_ARCHIVED":
                self._clear_conversation_cache(channel_id)
                return {
                    "ok": False,
                    "error": "world_chat_archived",
                    "message": "现场临时群已归档，无法继续发送消息",
                    "status": exc.status_code,
                    "conversationId": channel_id,
                }
            if exc.code != "EMERGENCY_BREAKER":
                self._audit(
                    "error",
                    {
                        "kind": "send_failed",
                        "channel_id": channel_id,
                        "code": exc.code,
                        "message": str(exc),
                    },
                )
            return {
                "ok": False,
                "error": exc.code,
                "message": str(exc),
                "status": exc.status_code,
            }
        except Exception as exc:  # noqa: BLE001
            self._audit(
                "error",
                {
                    "kind": "send_failed",
                    "channel_id": channel_id,
                    "error": str(exc),
                },
            )
            return {
                "ok": False,
                "error": "send_failed",
                "message": str(exc),
            }

    async def send_image(
        self,
        channel_id: str,
        image_path: str,
        text: str = "",
        reply_to_message_id: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool = False,
    ) -> dict[str, Any]:
        return await self.send_text(
            channel_id,
            text,
            reply_to_id=reply_to_message_id,
            image_path=image_path,
            client_nonce=client_nonce,
            is_autonomous=is_autonomous,
        )

    async def send_card(
        self,
        channel_id: str,
        card: dict[str, Any],
        text: str = "",
        reply_to_id: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool = False,
    ) -> dict[str, Any]:
        nonce = client_nonce or uuid.uuid4().hex
        payload: dict[str, Any] = {
            "type": "card",
            "card": dict(card) if isinstance(card, Mapping) else card,
            "clientNonce": nonce,
        }
        if text:
            payload["text"] = text
        if reply_to_id:
            payload["replyToId"] = reply_to_id
        payload["isAutonomous"] = bool(is_autonomous)
        try:
            data = await self._request(
                "POST",
                f"/internal/conversations/{channel_id}/messages",
                json_body=payload,
            )
            message = (
                data.get("message")
                if isinstance(data, Mapping)
                else None
            )
            message_id = (
                message.get("id")
                if isinstance(message, Mapping)
                else None
            )
            return {
                "ok": True,
                "id": message_id,
                "message": (
                    dict(message)
                    if isinstance(message, Mapping)
                    else {}
                ),
                "client_nonce": nonce,
            }
        except AdapterError as exc:
            if exc.code == "WORLD_CHAT_ARCHIVED":
                self._clear_conversation_cache(channel_id)
                return {
                    "ok": False,
                    "error": "world_chat_archived",
                    "message": "现场临时群已归档，无法继续发送消息",
                    "status": exc.status_code,
                    "conversationId": channel_id,
                }
            if exc.code != "EMERGENCY_BREAKER":
                self._audit(
                    "error",
                    {
                        "kind": "send_card_failed",
                        "channel_id": channel_id,
                        "code": exc.code,
                        "message": str(exc),
                    },
                )
            return {
                "ok": False,
                "error": exc.code,
                "message": str(exc),
                "status": exc.status_code,
            }
        except Exception as exc:  # noqa: BLE001
            self._audit(
                "error",
                {
                    "kind": "send_card_failed",
                    "channel_id": channel_id,
                    "error": str(exc),
                },
            )
            return {
                "ok": False,
                "error": "send_failed",
                "message": str(exc),
            }

    async def update_status(
        self, emoji: str, text: str
    ) -> dict[str, Any]:
        emoji_text = str(emoji or "").strip()
        status_text = str(text or "").strip()
        try:
            data = await self._request(
                "PUT",
                "/internal/bots/status",
                json_body={
                    "statusEmoji": emoji_text,
                    "statusText": status_text,
                },
                retries=1,
            )
            bot = data.get("bot") if isinstance(data, Mapping) else None
            if isinstance(bot, Mapping):
                self._apply_status(
                    bot.get("statusEmoji", emoji_text),
                    bot.get("statusText", status_text),
                    (
                        bot.get("statusUpdatedAt")
                        if "statusUpdatedAt" in bot
                        else (None if not status_text else _UNSET)
                    ),
                )
                return {
                    "ok": True,
                    "statusEmoji": self.status_emoji,
                    "statusText": self.status_text,
                    "statusUpdatedAt": self.status_updated_at,
                    "bot": dict(bot),
                }
            self._apply_status(emoji_text, status_text, None)
            return {
                "ok": True,
                "statusEmoji": self.status_emoji,
                "statusText": self.status_text,
                "statusUpdatedAt": self.status_updated_at,
                "bot": {},
            }
        except AdapterError as exc:
            return {
                "ok": False,
                "error": exc.code,
                "message": str(exc),
                "status": exc.status_code,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "error": "status_update_failed",
                "message": str(exc),
            }

    async def update_signature(self, signature: str) -> dict[str, Any]:
        text = str(signature or "").strip()
        try:
            data = await self._request(
                "PUT",
                "/internal/bots/signature",
                json_body={"signature": text},
                retries=1,
            )
            bot = data.get("bot") if isinstance(data, Mapping) else None
            bio = text
            if isinstance(bot, Mapping) and bot.get("bio") is not None:
                bio = str(bot.get("bio"))
            self._apply_profile(bio=bio, record_delta=False)
            return {
                "ok": True,
                "bio": bio,
                "bot": dict(bot) if isinstance(bot, Mapping) else {},
            }
        except AdapterError as exc:
            return {
                "ok": False,
                "error": exc.code,
                "message": str(exc),
                "status": exc.status_code,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "error": "signature_update_failed",
                "message": str(exc),
            }

    async def send_file(
        self,
        channel_id: str,
        file_path: str,
        text: str = "",
        reply_to_message_id: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool = False,
    ) -> dict[str, Any]:
        nonce = client_nonce or uuid.uuid4().hex
        try:
            upload = await self._upload_file(file_path, kind="file")
            payload: dict[str, Any] = {
                "type": "file",
                "clientNonce": nonce,
                "uploadId": str(upload["id"]),
            }
            if text:
                payload["text"] = text
            if reply_to_message_id:
                payload["replyToId"] = reply_to_message_id
            payload["isAutonomous"] = bool(is_autonomous)
            data = await self._request(
                "POST",
                f"/internal/conversations/{channel_id}/messages",
                json_body=payload,
            )
            message = data.get("message") if isinstance(data, Mapping) else None
            message_id = (
                message.get("id") if isinstance(message, Mapping) else None
            )
            return {
                "ok": True,
                "id": message_id,
                "message": message if isinstance(message, Mapping) else {},
            }
        except AdapterError as exc:
            if exc.code == "WORLD_CHAT_ARCHIVED":
                self._clear_conversation_cache(channel_id)
                return {
                    "ok": False,
                    "error": "world_chat_archived",
                    "message": "现场临时群已归档，无法继续发送消息",
                    "status": exc.status_code,
                    "conversationId": channel_id,
                }
            if exc.code != "EMERGENCY_BREAKER":
                self._audit(
                    "error",
                    {
                        "kind": "send_file_failed",
                        "channel_id": channel_id,
                        "code": exc.code,
                        "message": str(exc),
                    },
                )
            return {
                "ok": False,
                "error": exc.code,
                "message": str(exc),
                "status": exc.status_code,
            }
        except Exception as exc:  # noqa: BLE001
            self._audit(
                "error",
                {
                    "kind": "send_file_failed",
                    "channel_id": channel_id,
                    "error": str(exc),
                },
            )
            return {
                "ok": False,
                "error": "send_failed",
                "message": str(exc),
            }

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        try:
            await self._request(
                "POST",
                f"/internal/conversations/{channel_id}/typing",
                json_body={"isTyping": bool(is_typing)},
                retries=0,
            )
        except Exception:  # noqa: BLE001 - typing is advisory
            return

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        try:
            data = await self._request(
                "GET",
                f"/internal/conversations/{channel_id}/state",
                retries=1,
            )
            return dict(data) if isinstance(data, Mapping) else {}
        except Exception:  # noqa: BLE001
            return {
                "conversationId": channel_id,
                "latestMessageId": None,
                "latestMessageAt": None,
                "botsSinceLastUser": 0,
                "inFlightSpeakers": [],
            }

    async def get_conversations(self) -> list[dict[str, Any]]:
        try:
            data = await self._request("GET", "/internal/conversations", retries=1)
        except Exception:  # noqa: BLE001
            return []
        conversations = data.get("conversations") if isinstance(data, Mapping) else None
        if not isinstance(conversations, list):
            return []
        result: list[dict[str, Any]] = []
        for conv in conversations:
            if isinstance(conv, Mapping):
                result.append(dict(conv))
                conv_id = str(conv.get("id") or "")
                if conv_id:
                    conv_type = str(conv.get("type") or "direct").lower()
                    self._conversation_types[conv_id] = (
                        CHANNEL_GROUP
                        if conv_type == "group"
                        else CHANNEL_DIRECT
                    )
                    self._conversation_labels[conv_id] = self._conversation_label(
                        conv,
                        self._conversation_types[conv_id],
                        self.server_bot_id,
                    )
                    self._conversation_kinds[conv_id] = str(
                        conv.get("kind") or "normal"
                    )
                    members = conv.get("members")
                    if isinstance(members, list):
                        self._conversation_members[conv_id] = [
                            dict(member)
                            for member in members
                            if isinstance(member, Mapping)
                        ]
        return result

    async def resolve_channel_alias(self, alias: str) -> dict[str, Any] | None:
        conversations = await self.get_conversations()
        if not conversations:
            return None
        from ..tools.chat_tools import (
            _channel_type_from_conv,
            _conv_label,
            _match_conversation,
        )

        matched = _match_conversation(
            conversations, alias, self.server_bot_id
        )
        if matched is None:
            return None
        if isinstance(matched, Mapping) and matched.get("ok") is False:
            return dict(matched)
        mapped_type = _channel_type_from_conv(matched) or CHANNEL_GROUP
        title = matched.get("title")
        if is_group_channel(mapped_type):
            label = (
                f"群聊「{title}」"
                if title
                else _conv_label(matched, alias, self.server_bot_id)
            )
        else:
            label = _conv_label(matched, alias, self.server_bot_id)
        return {
            "id": str(matched.get("id") or ""),
            "type": mapped_type,
            "title": title,
            "label": label,
        }

    # ------------------------------------------------------------------
    # World state REST methods (Stage 2)
    # ------------------------------------------------------------------
    async def _world_request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        try:
            return await self._request(
                method,
                path,
                json_body=json_body,
                params=params,
                retries=0,
            )
        except AdapterError as exc:
            if exc.code == "WORLD_STATE_DISABLED":
                self._audit(
                    "world_disabled",
                    {"path": path, "code": exc.code, "status": exc.status_code},
                )
                return None
            details: Any = None
            payload = getattr(exc, "payload", None)
            if isinstance(payload, Mapping):
                error_obj = payload.get("error")
                if isinstance(error_obj, Mapping):
                    details = error_obj.get("details")
            result: dict[str, Any] = {
                "ok": False,
                "error": exc.code,
                "message": str(exc),
                "status": exc.status_code,
                "details": details,
            }
            if isinstance(details, Mapping):
                if "placesVersion" in details:
                    result["placesVersion"] = details.get("placesVersion")
                if "newPlaces" in details:
                    result["newPlaces"] = details.get("newPlaces")
            return result
        except Exception as exc:  # noqa: BLE001 - world API is best effort
            self._audit(
                "error",
                {"kind": "world_request", "path": path, "error": str(exc)},
            )
            return {
                "ok": False,
                "error": "world_request_failed",
                "message": str(exc),
            }

    async def get_world_config(self) -> Any:
        return await self._world_request("GET", "/internal/world/config")

    async def get_world_places(self) -> Any:
        return await self._world_request("GET", "/internal/world/places")

    async def resolve_world_place(
        self,
        payload: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        fields = _camelize_world_fields(payload, kwargs)
        return await self._world_request(
            "POST", "/internal/world/places/resolve", json_body=fields
        )

    async def merge_world_place_alias(
        self,
        payload: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        fields = _camelize_world_fields(payload, kwargs)
        return await self._world_request(
            "POST", "/internal/world/places/merge-alias", json_body=fields
        )

    async def get_world_view(
        self, timezone: str | None = None
    ) -> Any:
        tz = str(timezone).strip() if timezone else None
        if (
            self._world_view_cache is not None
            and self._world_view_cache_timezone == tz
        ):
            return dict(self._world_view_cache)
        params = {"timezone": tz} if tz else None
        result = await self._world_request(
            "GET", "/internal/world/view", params=params
        )
        if result is None:
            self.invalidate_world_view_cache()
            return None
        if isinstance(result, Mapping):
            if result.get("ok") is False:
                return result
            cache = dict(result)
            self._world_view_cache = cache
            self._world_view_cache_timezone = tz
            self.world_view = cache
            return dict(cache)
        return result

    async def update_my_presence(
        self,
        payload: Any = None,
        *,
        leave_mode: str | None = None,
        scene_action: str | None = None,
        visibility: str | None = None,
        movement_state: str | None = None,
        destination: str | None = None,
        **kwargs: Any,
    ) -> Any:
        fields = _camelize_world_fields(payload, kwargs)
        if leave_mode is not None:
            fields["leaveMode"] = str(leave_mode)
        if scene_action is not None:
            fields["sceneAction"] = str(scene_action)
        if visibility is not None:
            fields["visibility"] = str(visibility)
        if movement_state is not None:
            fields["movementState"] = str(movement_state)
        if destination is not None:
            fields["destination"] = str(destination)
        if isinstance(payload, str) and "location" not in fields:
            fields["location"] = payload
        elif isinstance(payload, Mapping) and "location" in payload:
            pass
        result = await self._world_request(
            "PUT", "/internal/world/me", json_body=fields
        )
        self.invalidate_world_view_cache()
        return result

    async def propose_activity(
        self, payload: Any = None, **kwargs: Any
    ) -> Any:
        fields: dict[str, Any] = {}
        if isinstance(payload, Mapping):
            fields.update(payload)
        elif isinstance(payload, (list, tuple)):
            fields["targets"] = list(payload)
        elif payload is not None:
            fields["targets"] = [payload]
        fields.update(kwargs)
        body = _camelize_world_fields(fields)
        result = await self._world_request(
            "POST", "/internal/world/proposals", json_body=body
        )
        self.invalidate_world_view_cache()
        return result

    async def respond_proposal(
        self,
        proposal_id: Any = None,
        decision: Any = None,
        *,
        arrived: bool | None = None,
        **kwargs: Any,
    ) -> Any:
        if arrived is not None:
            kwargs["arrived"] = bool(arrived)
        fields: dict[str, Any] = {}
        if isinstance(proposal_id, Mapping):
            fields.update(proposal_id)
        else:
            if proposal_id is not None:
                fields["proposalId"] = proposal_id
            if decision is not None:
                fields["decision"] = decision
        if decision is not None and "decision" not in fields:
            fields["decision"] = decision
        fields.update(kwargs)
        normalized = _camelize_world_fields(fields)
        target_id = str(
            normalized.get("proposalId")
            or normalized.get("proposal_id")
            or normalized.get("id")
            or ""
        ).strip()
        normalized.pop("proposalId", None)
        normalized.pop("proposal_id", None)
        normalized.pop("id", None)
        if "decision" not in normalized:
            normalized["decision"] = str(decision or "")
        if not target_id:
            return {
                "ok": False,
                "error": "validation_error",
                "message": "proposalId 不能为空",
            }
        result = await self._world_request(
            "POST",
            f"/internal/world/proposals/{target_id}/respond",
            json_body=normalized,
        )
        self.invalidate_world_view_cache()
        return result

    async def note_user_presence(
        self,
        payload: Any = None,
        activity: Any = None,
        *,
        presence_action: str | None = None,
        destination: str | None = None,
        **kwargs: Any,
    ) -> Any:
        fields: dict[str, Any] = {}
        if isinstance(payload, Mapping):
            fields.update(payload)
        elif isinstance(payload, str):
            fields["location"] = payload
        elif payload is not None:
            fields["payload"] = payload
        fields.update(kwargs)
        if activity is not None:
            fields["activity"] = str(activity)
        if presence_action is not None:
            fields["presenceAction"] = str(presence_action)
        if destination is not None:
            fields["destination"] = str(destination)
        body = _camelize_world_fields(fields)
        result = await self._world_request(
            "POST", "/internal/world/user-note", json_body=body
        )
        self.invalidate_world_view_cache()
        return result

    async def report_world_event(
        self,
        payload: Any = None,
        **kwargs: Any,
    ) -> Any:
        fields = _camelize_world_fields(payload, kwargs)
        result = await self._world_request(
            "POST", "/internal/world/events", json_body=fields
        )
        self.invalidate_world_view_cache()
        return result

    async def end_world_event(
        self,
        event_id: Any = None,
        **kwargs: Any,
    ) -> Any:
        if isinstance(event_id, Mapping):
            target = str(
                event_id.get("eventId")
                or event_id.get("event_id")
                or event_id.get("id")
                or ""
            ).strip()
        else:
            target = str(event_id or "").strip()
        if not target:
            target = str(
                kwargs.get("eventId") or kwargs.get("event_id") or ""
            ).strip()
        if not target:
            return {
                "ok": False,
                "error": "validation_error",
                "message": "eventId 不能为空",
            }
        result = await self._world_request(
            "POST", f"/internal/world/events/{target}/end"
        )
        self.invalidate_world_view_cache()
        return result

    # ------------------------------------------------------------------
    # Feed REST methods
    # ------------------------------------------------------------------
    async def list_feed_posts(
        self, limit: int = 20, tag: str | None = None
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": int(limit)}
        if tag:
            params["tag"] = tag
        data = await self._request(
            "GET", "/internal/feed/posts", params=params
        )
        return dict(data) if isinstance(data, Mapping) else {"posts": []}

    async def read_feed_post(self, post_id: str) -> dict[str, Any]:
        data = await self._request("GET", f"/internal/feed/posts/{post_id}")
        return dict(data) if isinstance(data, Mapping) else {}

    async def create_feed_post(
        self,
        content: str,
        tags: list[str] | None = None,
        image_path: str | None = None,
        image_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        paths: list[str] = []
        seen: set[str] = set()
        raw_paths: list[str] = []
        if image_path:
            raw_paths.append(str(image_path))
        if image_paths:
            raw_paths.extend(str(item) for item in image_paths)
        for raw in raw_paths:
            text = raw.strip()
            if text and text not in seen:
                seen.add(text)
                paths.append(text)
        upload_ids: list[str] = []
        for path in paths:
            upload = await self._upload_file(path, kind="image")
            upload_ids.append(str(upload["id"]))
        payload: dict[str, Any] = {
            "content": content,
            "tags": list(tags or []),
            "uploadIds": upload_ids,
        }
        data = await self._request(
            "POST", "/internal/feed/posts", json_body=payload
        )
        return dict(data) if isinstance(data, Mapping) else {}

    async def reply_feed_post(
        self,
        post_id: str,
        content: str,
        parent_reply_id: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"content": content}
        if parent_reply_id:
            payload["parentReplyId"] = parent_reply_id
        data = await self._request(
            "POST",
            f"/internal/feed/posts/{post_id}/replies",
            json_body=payload,
        )
        return dict(data) if isinstance(data, Mapping) else {}

    async def like_feed_post(self, post_id: str) -> dict[str, Any]:
        data = await self._request(
            "POST", f"/internal/feed/posts/{post_id}/like"
        )
        return dict(data) if isinstance(data, Mapping) else {}


__all__ = ["AdapterError", "CatChatAdapter"]
