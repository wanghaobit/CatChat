from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent_runtime import world_cli
from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.channels.base import (
    CHANNEL_DIRECT,
    CHANNEL_GROUP,
    ChannelAdapter,
)
from agent_runtime.config import BotConfig, RuntimeConfig
from agent_runtime.llm_client import LLMResponse, LLMUsage
from agent_runtime.prompt_builder import render_world_anchor
from agent_runtime.session_store import SessionStore
from agent_runtime.tool_registry import (
    TOOL_SCHEMAS,
    ToolRegistry,
    TurnContext,
)
from agent_runtime.world_fallback import (
    WorldFallbackExtractor,
    matches_onsite_leave_gate,
    matches_scene_action_gate,
)
from chat_server.config import ServerConfig
from chat_server.db import ChatDatabase
from chat_server.world_state import WorldStateArbitrator

TZ = "Asia/Shanghai"


def _bot_config(**overrides: Any) -> BotConfig:
    payload: dict[str, Any] = {
        "id": "xiaohe",
        "display_name": "苏禾",
        "account_id": "xiaohe",
        "bot_token": "secret-token",
        "bio": "测试 Bot",
        "timezone": TZ,
    }
    payload.update(overrides)
    return BotConfig(**payload)


def _workspace_store(
    tmp_path: Path, bot: BotConfig | None = None
) -> tuple[BotWorkspace, SessionStore, BotConfig]:
    bot_config = bot or _bot_config()
    workspace = BotWorkspace.from_bot_config(
        tmp_path / "bots", bot_config
    )
    store = SessionStore(workspace.root)
    return workspace, store, bot_config


class _TriageLLM:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self, messages: list[dict[str, Any]], **kwargs: Any
    ) -> LLMResponse:
        self.calls.append({"messages": messages, **kwargs})
        return LLMResponse(
            content=json.dumps(self.payload, ensure_ascii=False),
            usage=LLMUsage(prompt_tokens=9, completion_tokens=5),
        )


class _EventAdapter(ChannelAdapter):
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.report_calls: list[dict[str, Any]] = []
        self.end_calls: list[dict[str, Any]] = []
        self.send_created_at: int | None = None
        self.send_created_at_location: str = "message"
        self._conversation_members = {
            "conv-1": [
                {
                    "type": "user",
                    "role": "owner",
                    "profile": {
                        "id": "u-1",
                        "displayName": "王同学",
                    },
                },
                {
                    "type": "bot",
                    "role": "member",
                    "profile": {
                        "id": "b-nan",
                        "displayName": "南枝",
                        "accountId": "nanzhi",
                    },
                },
                {
                    "type": "bot",
                    "role": "member",
                    "profile": {
                        "id": "b-suhe",
                        "displayName": "苏禾",
                        "accountId": "xiaohe",
                    },
                },
            ],
            "dm-1": [
                {
                    "type": "user",
                    "role": "owner",
                    "profile": {
                        "id": "u-1",
                        "displayName": "王同学",
                    },
                },
                {
                    "type": "bot",
                    "role": "member",
                    "profile": {
                        "id": "b-suhe",
                        "displayName": "苏禾",
                    },
                },
            ],
        }
        self._conversation_kinds: dict[str, str] = {
            "conv-1": "normal",
            "dm-1": "normal",
        }
        self.world_view: dict[str, Any] | None = None

    async def start(self) -> None:
        return

    async def stop(self) -> None:
        return

    async def send_text(
        self, channel_id: str, text: str, **kwargs: Any
    ) -> Any:
        message_id = f"msg-{len(self.sent) + 1}"
        self.sent.append(
            {
                "channel_id": channel_id,
                "text": text,
                **kwargs,
            }
        )
        message: dict[str, Any] = {"id": message_id, "text": text}
        result: dict[str, Any] = {
            "ok": True,
            "id": message_id,
            "message": message,
        }
        if self.send_created_at is not None:
            if self.send_created_at_location == "top":
                result["created_at"] = self.send_created_at
            elif self.send_created_at_location == "snake":
                message["created_at"] = self.send_created_at
            else:
                message["createdAt"] = self.send_created_at
        return result

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        return

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        return {"latestMessageId": None, "inFlightSpeakers": []}

    async def report_world_event(self, **kwargs: Any) -> Any:
        self.report_calls.append(dict(kwargs))
        return {
            "ok": True,
            "ignored": False,
            "event": {"id": "we_test"},
        }

    async def end_world_event(self, **kwargs: Any) -> Any:
        self.end_calls.append(dict(kwargs))
        event_id = (
            kwargs.get("eventId")
            or kwargs.get("event_id")
            or ""
        )
        return {
            "ok": True,
            "eventId": event_id,
            "status": "ended",
        }


def test_send_reply_schema_closed_byte_stable_and_open_world_fields(
    tmp_path: Path,
) -> None:
    workspace, store, bot = _workspace_store(tmp_path)
    try:
        registry_off = ToolRegistry(
            workspace=workspace,
            store=store,
            bot_config=bot,
            enable_world_state=False,
        )
        registry_off_again = ToolRegistry(
            workspace=workspace,
            store=store,
            bot_config=bot,
            enable_world_state=False,
        )
        for registry in (registry_off, registry_off_again):
            send_schema = next(
                tool["function"]
                for tool in registry.export_tools()
                if tool["function"]["name"] == "send_reply"
            )
            assert send_schema["parameters"] == TOOL_SCHEMAS["send_reply"][1]
            assert send_schema["parameters"]["required"] == ["text"]
            for field in (
                "scene_action",
                "scene_action_targets",
                "scene_action_kind",
                "end_world_event_id",
            ):
                assert field not in send_schema["parameters"]["properties"]
        assert json.dumps(
            registry_off.export_tools(), ensure_ascii=False, sort_keys=True
        ) == json.dumps(
            registry_off_again.export_tools(),
            ensure_ascii=False,
            sort_keys=True,
        )

        registry_on = ToolRegistry(
            workspace=workspace,
            store=store,
            bot_config=bot,
            enable_world_state=True,
            adapters={"catchat": _EventAdapter()},
        )
        assert len(registry_on.list_names()) == len(
            registry_off.list_names()
        ) + 4
        send_on = next(
            tool["function"]
            for tool in registry_on.export_tools()
            if tool["function"]["name"] == "send_reply"
        )
        props = send_on["parameters"]["properties"]
        for field in (
            "scene_action",
            "scene_action_targets",
            "scene_action_kind",
            "end_world_event_id",
        ):
            assert field in props
        assert props["scene_action_kind"]["enum"] == [
            "ongoing",
            "instant",
        ]
        assert props["scene_action_kind"]["default"] == "ongoing"
        assert "update_my_presence" in props["scene_action"]["description"]
        assert "不会离开现场" in props["scene_action"]["description"]
        assert "普通群聊已硬禁用" in props["scene_action"]["description"]
        assert send_on["parameters"]["required"] == ["text"]

        # Hot toggle back off restores byte-identical closed schema.
        registry_on.set_enable_world_state(False)
        send_toggled_off = next(
            tool["function"]
            for tool in registry_on.export_tools()
            if tool["function"]["name"] == "send_reply"
        )
        assert send_toggled_off["parameters"] == TOOL_SCHEMAS["send_reply"][1]
    finally:
        store.close()


async def test_send_reply_scene_action_passthrough_empty_text_and_end(
    tmp_path: Path,
) -> None:
    workspace, store, bot = _workspace_store(tmp_path)
    adapter = _EventAdapter()
    adapter._conversation_kinds["conv-1"] = "world"
    try:
        registry = ToolRegistry(
            workspace=workspace,
            store=store,
            bot_config=bot,
            enable_world_state=True,
            adapters={"catchat": adapter},
        )
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「测试」",
            conversation_kind="world",
            mandatory_reply=True,
            batch_events=[
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "m-user-1",
                    "content": "你怎么了",
                }
            ],
            occurred_at=1_800_000_000_000,
        )
        result = json.loads(
            await registry.execute(
                "send_reply",
                json.dumps(
                    {
                        "text": "我好想你",
                        "scene_action": "走过去一把抱住了南枝",
                        "scene_action_targets": ["南枝"],
                        "scene_action_kind": "ongoing",
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert result["ok"] is True
        assert adapter.sent[-1]["text"] == "我好想你"
        assert ctx.last_sent_message_id == "msg-1"
        assert ctx.scene_action_reported is True
        report = adapter.report_calls[-1]
        assert report["description"] == "走过去一把抱住了南枝"
        assert report["targetIds"] == ["bot:b-nan"]
        assert report["sourceMessageId"] == "msg-1"
        assert report["occurredAt"] == 1_800_000_000_000
        assert report["kind"] == "ongoing"
        assert report["conversationId"] == "conv-1"
        assert not adapter.end_calls

        # scene_action only (text omitted) sends parenthetical fallback text.
        ctx.scene_action_reported = False
        fallback = json.loads(
            await registry.execute(
                "send_reply",
                json.dumps(
                    {
                        "scene_action": "轻轻拍了拍南枝的肩",
                        "scene_action_targets": ["南枝"],
                        "scene_action_kind": "instant",
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert fallback["ok"] is True
        assert adapter.sent[-1]["text"] == "（轻轻拍了拍南枝的肩）"
        report = adapter.report_calls[-1]
        assert report["kind"] == "instant"
        assert report["description"] == "轻轻拍了拍南枝的肩"
        assert report["sourceMessageId"] == "msg-2"

        # Explicit end_world_event_id combined with new scene_action passes
        # endEventIds into report_world_event (no dedicated end call).
        before_end_calls = len(adapter.end_calls)
        await registry.execute(
            "send_reply",
            json.dumps(
                {
                    "text": "推开你",
                    "scene_action": "把南枝推开",
                    "scene_action_targets": ["南枝"],
                    "end_world_event_id": "we_old_1",
                },
                ensure_ascii=False,
            ),
            ctx,
        )
        report = adapter.report_calls[-1]
        assert report["endEventIds"] == ["we_old_1"]
        assert len(adapter.end_calls) == before_end_calls

        # Only end_world_event_id -> dedicated end endpoint, no new report.
        before_reports = len(adapter.report_calls)
        ended = json.loads(
            await registry.execute(
                "send_reply",
                json.dumps(
                    {
                        "text": "松开了",
                        "end_world_event_id": "we_old_2",
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert ended["ok"] is True
        assert len(adapter.report_calls) == before_reports
        end_call = adapter.end_calls[-1]
        assert (
            end_call.get("eventId") or end_call.get("event_id")
        ) == "we_old_2"
        assert ctx.scene_action_reported is True
    finally:
        store.close()


async def test_send_reply_scene_action_hard_disabled_in_ordinary_group(
    tmp_path: Path,
) -> None:
    workspace, store, bot = _workspace_store(tmp_path)
    adapter = _EventAdapter()
    try:
        registry = ToolRegistry(
            workspace=workspace,
            store=store,
            bot_config=bot,
            enable_world_state=True,
            adapters={"catchat": adapter},
        )
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「浩哥哥后宫」",
            conversation_kind="normal",
            mandatory_reply=True,
            occurred_at=1_800_000_000_000,
        )
        result = json.loads(
            await registry.execute(
                "send_reply",
                json.dumps(
                    {
                        "text": "在东宫屋里待着",
                        "scene_action": "推门进来坐下",
                        "scene_action_targets": ["南枝"],
                        "end_world_event_id": "we_old",
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        # The text still goes out, but both physical-scene fields are ignored.
        assert result["ok"] is True
        assert adapter.sent[-1]["text"] == "在东宫屋里待着"
        assert result.get("scene_action_ignored") is True
        assert "普通群聊" in result.get("warning", "")
        assert adapter.report_calls == []
        assert adapter.end_calls == []
        assert ctx.scene_action_reported is False
        assert ctx.last_scene_action == ""

        # A scene-action-only call is rejected and sends nothing.
        before_sent = len(adapter.sent)
        blocked = json.loads(
            await registry.execute(
                "send_reply",
                json.dumps(
                    {"scene_action": "转身走出门"},
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert blocked["ok"] is False
        assert blocked["error"] == "scene_action_disabled_in_ordinary_group"
        assert len(adapter.sent) == before_sent
        assert adapter.report_calls == []

        # Explicit world-chat context remains supported.
        adapter._conversation_kinds["conv-1"] = "world"
        ctx.conversation_kind = "world"
        allowed = json.loads(
            await registry.execute(
                "send_reply",
                json.dumps(
                    {
                        "text": "我进来了",
                        "scene_action": "推门进来坐下",
                        "scene_action_targets": ["南枝"],
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert allowed["ok"] is True
        assert len(adapter.report_calls) == 1
        assert adapter.report_calls[-1]["description"] == "推门进来坐下"
        assert adapter.report_calls[-1]["conversationId"] == "conv-1"
    finally:
        store.close()


async def test_scene_action_fallback_skips_ordinary_group_even_when_copresent(
    tmp_path: Path,
) -> None:
    _workspace, store, bot = _workspace_store(tmp_path)
    adapter = _EventAdapter()
    triage = _TriageLLM(
        {
            "has_scene_action": True,
            "description": "转身坐下",
            "targets": ["王同学"],
            "kind": "instant",
            "reason": "括号动作",
        }
    )
    actor = SimpleNamespace(
        bot_config=bot,
        bot_id=bot.id,
        display_name=bot.display_name,
        store=store,
        triage_llm=triage,
        adapters={"catchat": adapter},
        runtime_config=SimpleNamespace(
            timezone=TZ,
            world_state_enabled=True,
            world_fallback_enabled=False,
            world_event_extract_enabled=True,
        ),
        llm_config=SimpleNamespace(triage_model="triage"),
        effective_timezone=lambda: TZ,
    )
    try:
        store.create_epoch("ZONE-A", "ZONE-B", 0)
        extractor = WorldFallbackExtractor(actor, store=store)
        adapter._conversation_kinds["conv-1"] = "normal"
        adapter.world_view = {
            "self": {"actorId": "b-suhe", "location": "楼梯间"},
            "physicalScene": {
                "id": "ws-1",
                "mode": "physical",
                "companions": [
                    {
                        "actorType": "user",
                        "actorId": "u-1",
                        "displayName": "王同学",
                    }
                ],
            },
            "observableEvents": [],
        }
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「浩哥哥后宫」",
            conversation_kind="normal",
            batch_events=[
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "m-user-group",
                    "content": "坐下吧",
                    "meta": {"conversation_kind": "normal"},
                }
            ],
        )
        ctx.last_sent_message_id = "msg-bot-group"
        assert (
            extractor.maybe_schedule(
                ctx=ctx,
                bot_text="（转身坐下）",
                source_message_id="m-user-group",
                event_source_message_id="msg-bot-group",
                turn_start_ms=444,
                world_view=adapter.world_view,
            )
            is None
        )
        assert triage.calls == []
        assert adapter.report_calls == []

        # The same physical co-presence in a direct chat can still extract.
        adapter._conversation_kinds["dm-1"] = "normal"
        direct_ctx = TurnContext(
            channel_type=CHANNEL_DIRECT,
            channel_id="dm-1",
            channel_label="私聊「王同学」",
            conversation_kind="normal",
        )
        direct_ctx.last_sent_message_id = "msg-bot-dm"
        task = extractor.maybe_schedule(
            ctx=direct_ctx,
            bot_text="（转身坐下）",
            source_message_id="dm-user",
            event_source_message_id="msg-bot-dm",
            turn_start_ms=555,
            world_view=adapter.world_view,
        )
        assert task is not None
        await extractor.wait_for_pending()
        assert len(triage.calls) == 1
        assert adapter.report_calls[-1]["conversationId"] == "dm-1"
    finally:
        store.close()


async def test_scene_action_extraction_strict_gates_and_world_chat_path(
    tmp_path: Path,
) -> None:
    _workspace, store, bot = _workspace_store(tmp_path)
    adapter = _EventAdapter()
    triage = _TriageLLM(
        {
            "has_scene_action": True,
            "description": "摸了摸王同学的头",
            "targets": ["王同学"],
            "kind": "ongoing",
            "reason": "括号动作",
        }
    )
    actor = SimpleNamespace(
        bot_config=bot,
        bot_id=bot.id,
        display_name=bot.display_name,
        store=store,
        triage_llm=triage,
        adapters={"catchat": adapter},
        runtime_config=SimpleNamespace(
            timezone=TZ,
            world_state_enabled=True,
            world_fallback_enabled=False,
            world_event_extract_enabled=True,
        ),
        llm_config=SimpleNamespace(triage_model="triage"),
        effective_timezone=lambda: TZ,
    )
    try:
        store.create_epoch("ZONE-A", "ZONE-B", 0)
        before_events = store.count_events()
        assert matches_scene_action_gate("（抱抱你）") is True
        assert matches_scene_action_gate("（摸了摸你的头）") is True
        assert matches_scene_action_gate("你好呀") is False

        extractor = WorldFallbackExtractor(actor, store=store)
        assert extractor.fallback_enabled is False
        assert extractor.event_extract_enabled is True

        # Ordinary non-co-present private DM with parentheses -> never extract.
        private_ctx = TurnContext(
            channel_type=CHANNEL_DIRECT,
            channel_id="dm-1",
            channel_label="私聊「王同学」",
            batch_events=[
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "m-user-1",
                    "content": "好累",
                }
            ],
        )
        adapter.world_view = {
            "self": {"actorId": "b-suhe", "location": "自己家"},
            "physicalScene": None,
            "observableEvents": [],
        }
        assert (
            extractor.maybe_schedule(
                ctx=private_ctx,
                bot_text="（抱抱你）",
                source_message_id="msg-bot-private",
                turn_start_ms=111,
                world_view=adapter.world_view,
            )
            is None
        )
        assert triage.calls == []
        assert adapter.report_calls == []

        # World chat kind -> parenthetical action extracts via ephemeral runner
        # even though world_fallback_enabled is false.
        adapter._conversation_kinds["conv-1"] = "world"
        world_ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「📍 301实验室」",
            batch_events=[
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "m-user-2",
                    "content": "走过来",
                    "meta": {"conversation_kind": "world"},
                }
            ],
        )
        world_ctx.last_sent_message_id = "msg-bot-world"
        task = extractor.maybe_schedule(
            ctx=world_ctx,
            bot_text="（走到王同学身边）",
            source_message_id="user-trigger-msg",
            event_source_message_id="msg-bot-world",
            turn_start_ms=222,
            occurred_at=222,
            world_view=None,
        )
        assert task is not None
        await extractor.wait_for_pending()
        assert len(triage.calls) == 1
        assert len(adapter.report_calls) == 1
        report = adapter.report_calls[-1]
        assert report["sourceMessageId"] == "msg-bot-world"
        assert report["occurredAt"] == 222
        assert report["description"] == "摸了摸王同学的头"
        assert report["targetIds"] == ["user:u-1"]
        assert report["kind"] == "ongoing"
        assert report["conversationId"] == "conv-1"
        assert store.count_events() == before_events

        # Physical co-presence in a normal direct chat also extracts.
        adapter._conversation_kinds["dm-1"] = "normal"
        adapter.world_view = {
            "self": {"actorId": "b-suhe", "location": "楼梯间"},
            "physicalScene": {
                "id": "ws-1",
                "mode": "physical",
                "companions": [
                    {
                        "actorType": "user",
                        "actorId": "u-1",
                        "displayName": "王同学",
                    }
                ],
            },
            "observableEvents": [],
        }
        co_present_ctx = TurnContext(
            channel_type=CHANNEL_DIRECT,
            channel_id="dm-1",
            channel_label="私聊「王同学」",
            batch_events=private_ctx.batch_events,
        )
        co_present_ctx.last_sent_message_id = "msg-bot-co"
        co_task = extractor.maybe_schedule(
            ctx=co_present_ctx,
            bot_text="（摸了摸你的头）",
            source_message_id="user-trigger-msg",
            event_source_message_id="msg-bot-co",
            turn_start_ms=333,
            world_view=adapter.world_view,
        )
        assert co_task is not None
        await extractor.wait_for_pending()
        assert len(triage.calls) == 2
        assert len(adapter.report_calls) == 2
        assert adapter.report_calls[-1]["sourceMessageId"] == "msg-bot-co"

        # The same co-presence in an ordinary group never extracts a scene.
        adapter._conversation_kinds["conv-1"] = "normal"
        ordinary_group_ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「浩哥哥后宫」",
            conversation_kind="normal",
            batch_events=[
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "m-user-group",
                    "content": "你俩聊",
                    "meta": {"conversation_kind": "normal"},
                }
            ],
        )
        ordinary_group_ctx.last_sent_message_id = "msg-bot-group"
        reports_before_group = len(adapter.report_calls)
        triage_before_group = len(triage.calls)
        assert (
            extractor.maybe_schedule(
                ctx=ordinary_group_ctx,
                bot_text="（走到王同学身边）",
                source_message_id="m-user-group",
                event_source_message_id="msg-bot-group",
                turn_start_ms=345,
                world_view=adapter.world_view,
            )
            is None
        )
        assert len(triage.calls) == triage_before_group
        assert len(adapter.report_calls) == reports_before_group
        adapter._conversation_kinds["conv-1"] = "world"

        # Explicit scene_action marker suppresses bypass extraction.
        world_ctx.scene_action_reported = True
        before_triage = len(triage.calls)
        assert (
            extractor.maybe_schedule(
                ctx=world_ctx,
                bot_text="（再次抱住王同学）",
                source_message_id="msg-bot-skip",
                turn_start_ms=444,
                world_view=None,
            )
            is None
        )
        assert len(triage.calls) == before_triage
        assert store.count_events() == before_events
    finally:
        store.close()


def test_world_anchor_renders_observable_events_and_ids() -> None:
    view = {
        "enabled": True,
        "nowMs": 1_800_000_000_000,
        "self": {
            "actorType": "bot",
            "actorId": "b-c",
            "displayName": "程飒",
            "location": "三楼楼梯间",
            "activity": "路过",
            "tier": "activity",
            "confidence": "authoritative",
        },
        "physicalScene": None,
        "observableEvents": [
            {
                "id": "we_001",
                "placeId": "place:楼梯间",
                "actorType": "bot",
                "actorId": "b-a",
                "actorName": "苏禾",
                "targets": [
                    {
                        "actorType": "bot",
                        "actorId": "b-b",
                        "displayName": "南枝",
                    }
                ],
                "description": "走过去一把抱住了南枝",
                "kind": "ongoing",
                "createdAt": 1_800_000_000_000,
                "expiresAt": 1_800_000_150_000,
            },
            {
                "id": "we_002",
                "actorName": "程飒",
                "description": "递过一杯水",
                "kind": "instant",
            },
        ],
    }
    rendered = render_world_anchor(
        view, None, 1_800_000_000_000, world_state_enabled=True
    )
    assert "<world>" in rendered
    assert (
        "你看到苏禾正在这里「走过去一把抱住了南枝」[we_001]。"
        in rendered
    )
    assert "你看到程飒在这里「递过一杯水」[we_002]。" in rendered
    without_events = dict(view)
    without_events["observableEvents"] = []
    assert "observableEvents" not in render_world_anchor(
        without_events, None, 1_800_000_000_000
    )


def _seed_stage3_home(tmp_path: Path) -> dict[str, Any]:
    home = tmp_path / "home"
    data_dir = home / "data"
    home.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    config = ServerConfig(
        data_dir=data_dir,
        jwt_secret="stage3-runtime-cli-secret-key-at-least-32",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=True,
        default_timezone=TZ,
    )
    now_ms = 1_800_000_000_000
    db = ChatDatabase(config)
    try:
        owner = db.create_user("owner", "王同学", "password")
        bot_a, _ = db.create_bot("xiaohe", "苏禾", "测试")
        bot_b, _ = db.create_bot("nanzhi", "南枝", "测试")
        db.create_group(
            owner["id"],
            "现场测试群",
            [],
            [bot_a["id"], bot_b["id"]],
        )
        arb = WorldStateArbitrator(db, config, clock=lambda: now_ms)
        arb.update_user_presence_api(
            owner["id"],
            action="present",
            location="301实验室",
            activity="做实验",
            ttl_minutes=120,
            timezone=TZ,
        )
        arb.update_actor_presence(
            "bot",
            bot_a["id"],
            location="301实验室",
            place_id="place:301实验室",
            place_scope="local",
            activity="调试设备",
            tier="stable",
            ttl_minutes=120,
            timezone=TZ,
        )
        arb.update_actor_presence(
            "bot",
            bot_b["id"],
            location="301实验室",
            place_id="place:301实验室",
            place_scope="local",
            activity="递工具",
            tier="stable",
            ttl_minutes=120,
            timezone=TZ,
        )
        report = arb.report_world_event(
            bot_a["id"],
            conversation_id="",
            place_id=None,
            occurred_at=now_ms,
            description="走过去一把抱住了南枝",
            target_ids=[f"bot:{bot_b['id']}"],
            kind="ongoing",
            duration_seconds=150,
        )
        assert report["ok"] is True
        return {
            "home": home,
            "now_ms": now_ms,
            "bot_a": bot_a,
            "bot_b": bot_b,
            "event": report["event"],
        }
    finally:
        db.close()


def test_world_cli_inspect_shows_places_version_scope_aliases_chats_events(
    tmp_path: Path,
) -> None:
    seeded = _seed_stage3_home(tmp_path)
    home = seeded["home"]
    now_ms = seeded["now_ms"]
    env = {"CATCHAT_WORLD_STATE_ENABLED": "true"}

    json_lines: list[str] = []
    code = world_cli.run_world_command(
        home,
        ["inspect", "--json"],
        env=env,
        print_fn=json_lines.append,
        now_ms=now_ms + 1_000,
    )
    assert code == 0
    snapshot = json.loads("\n".join(json_lines))
    assert snapshot["placesVersion"] >= 0
    assert snapshot.get("worldChats")
    assert snapshot.get("worldEvents")
    place = next(
        p for p in snapshot["places"] if p["displayName"] == "301实验室"
    )
    assert place["scope"] == "local"
    assert isinstance(place["aliases"], list)
    event = snapshot["worldEvents"][0]
    assert event["description"] == "走过去一把抱住了南枝"
    assert event["id"] == seeded["event"]["id"]

    outputs: dict[str, str] = {}
    for lang in ("zh-CN", "zh-TW", "en"):
        lines: list[str] = []
        code = world_cli.run_world_command(
            home,
            ["inspect", "--lang", lang],
            env=env,
            print_fn=lines.append,
            now_ms=now_ms + 1_000,
        )
        assert code == 0
        outputs[lang] = "\n".join(lines)
        text = outputs[lang]
        assert "placesVersion" in text
        assert "301实验室" in text
        assert "scope" in text
        assert "aliases" in text
        assert "worldChats" in text
        assert "worldEvents" in text
        assert "走过去一把抱住了南枝" in text
        assert seeded["event"]["id"] in text
    assert "活跃现场临时群" in outputs["zh-CN"]
    assert "活躍現場臨時群" in outputs["zh-TW"]
    assert "Active onsite chats" in outputs["en"]
    assert "活跃现场事件" in outputs["zh-CN"]
    assert "活躍現場事件" in outputs["zh-TW"]
    assert "Active onsite events" in outputs["en"]

async def test_send_reply_scrubs_or_drops_leaked_scene_action(
    tmp_path: Path,
) -> None:
    workspace, store, bot = _workspace_store(tmp_path)
    adapter = _EventAdapter()
    adapter._conversation_kinds["conv-1"] = "world"
    try:
        registry = ToolRegistry(
            workspace=workspace,
            store=store,
            bot_config=bot,
            enable_world_state=True,
            adapters={"catchat": adapter},
        )
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「测试」",
            conversation_kind="world",
            mandatory_reply=True,
            occurred_at=1_800_000_000_000,
        )
        cleaned = json.loads(
            await registry.execute(
                "send_reply",
                json.dumps(
                    {
                        "text": "你好",
                        "scene_action": "<think>秘密推理</think>轻轻抱住了南枝",
                        "scene_action_targets": ["南枝"],
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert cleaned["ok"] is True
        assert adapter.sent[-1]["text"] == "你好"
        report = adapter.report_calls[-1]
        assert report["description"] == "轻轻抱住了南枝"
        assert "秘密推理" not in json.dumps(report, ensure_ascii=False)
        assert "<think>" not in json.dumps(report, ensure_ascii=False)

        # Scrubbed scene_action is also used for empty-text fallback bubble.
        seen = len(adapter.report_calls)
        fallback = json.loads(
            await registry.execute(
                "send_reply",
                json.dumps(
                    {
                        "text": "",
                        "scene_action": "<think>内心</think>拍了拍南枝",
                        "scene_action_targets": ["南枝"],
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert fallback["ok"] is True
        assert adapter.sent[-1]["text"] == "（拍了拍南枝）"
        assert adapter.report_calls[-1]["description"] == "拍了拍南枝"
        assert len(adapter.report_calls) == seen + 1

        # Sentinel / leaked scene_action with text is dropped and audited,
        # never forwarded to report_world_event; the safe text bubble remains.
        before_reports = len(adapter.report_calls)
        before_audits = len(
            store.list_audit_logs(event_type="leak_suppressed")
        )
        leaked = json.loads(
            await registry.execute(
                "send_reply",
                json.dumps(
                    {
                        "text": "我在听",
                        "scene_action": "NO_REPLY",
                        "scene_action_targets": ["南枝"],
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert leaked["ok"] is True
        assert adapter.sent[-1]["text"] == "我在听"
        assert len(adapter.report_calls) == before_reports
        audits = store.list_audit_logs(event_type="leak_suppressed")
        assert len(audits) == before_audits + 1
        assert audits[-1]["detail"].get("field") == "scene_action"
        assert ctx.scene_action_reported is True

        # Empty text plus blocked scene_action must not strip/send secret or
        # report any scene event.
        before_sent = len(adapter.sent)
        blocked_only = json.loads(
            await registry.execute(
                "send_reply",
                json.dumps(
                    {
                        "scene_action": "NO_REPLY",
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert blocked_only["ok"] is False
        assert len(adapter.sent) == before_sent
        assert len(adapter.report_calls) == before_reports
    finally:
        store.close()


async def test_send_reply_uses_receipt_created_at_for_occurred_at(
    tmp_path: Path,
) -> None:
    workspace, store, bot = _workspace_store(tmp_path)
    adapter = _EventAdapter()
    adapter._conversation_kinds["conv-1"] = "world"
    try:
        registry = ToolRegistry(
            workspace=workspace,
            store=store,
            bot_config=bot,
            enable_world_state=True,
            adapters={"catchat": adapter},
        )
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「测试」",
            conversation_kind="world",
            mandatory_reply=True,
            occurred_at=111,
        )
        adapter.send_created_at = 1_700_000_123_456
        adapter.send_created_at_location = "message"
        await registry.execute(
            "send_reply",
            json.dumps(
                {
                    "text": "抱住你",
                    "scene_action": "抱住了南枝",
                    "scene_action_targets": ["南枝"],
                },
                ensure_ascii=False,
            ),
            ctx,
        )
        assert ctx.last_sent_created_at == 1_700_000_123_456
        assert ctx.last_sent_message_id == "msg-1"
        assert adapter.report_calls[-1]["occurredAt"] == 1_700_000_123_456

        # Top-level snake_case created_at + different message id works too.
        adapter.send_created_at = 1_700_000_999_000
        adapter.send_created_at_location = "top"
        await registry.execute(
            "send_reply",
            json.dumps(
                {
                    "text": "再抱一下",
                    "scene_action": "又抱住了南枝",
                    "scene_action_targets": ["南枝"],
                },
                ensure_ascii=False,
            ),
            ctx,
        )
        assert ctx.last_sent_message_id == "msg-2"
        assert ctx.last_sent_created_at == 1_700_000_999_000
        assert adapter.report_calls[-1]["occurredAt"] == 1_700_000_999_000

        # Missing receipt timestamp falls back to ctx/_world_event time.
        adapter.send_created_at = None
        ctx.occurred_at = 222
        await registry.execute(
            "send_reply",
            json.dumps(
                {
                    "text": "最后一次",
                    "scene_action": "松开了南枝",
                    "scene_action_targets": ["南枝"],
                },
                ensure_ascii=False,
            ),
            ctx,
        )
        assert ctx.last_sent_created_at is None
        assert adapter.report_calls[-1]["occurredAt"] == 222
    finally:
        store.close()


async def test_scene_action_reported_does_not_block_presence_fallback(
    tmp_path: Path,
) -> None:
    _workspace, store, bot = _workspace_store(tmp_path)
    adapter = _EventAdapter()
    triage = _TriageLLM(
        {
            "has_real_state_change": True,
            "subject": "self",
            "location": "家里浴室",
            "activity": "洗澡",
            "tier": "transient",
            "ttl_minutes": 15,
            "reason": "明确说去洗澡",
        }
    )

    class _Tools:
        def __init__(self) -> None:
            self.update_calls: list[dict[str, Any]] = []

        async def update_my_presence(self, **kwargs: Any) -> Any:
            self.update_calls.append(kwargs)
            return {"ok": True}

    tools = _Tools()
    actor = SimpleNamespace(
        bot_config=bot,
        bot_id=bot.id,
        display_name=bot.display_name,
        store=store,
        triage_llm=triage,
        world_tools=tools,
        adapters={"catchat": adapter},
        runtime_config=SimpleNamespace(
            timezone=TZ,
            world_state_enabled=True,
            world_fallback_enabled=True,
            world_event_extract_enabled=True,
        ),
        llm_config=SimpleNamespace(triage_model="triage"),
        effective_timezone=lambda: TZ,
    )
    try:
        store.create_epoch("ZONE-A", "ZONE-B", 0)
        extractor = WorldFallbackExtractor(actor, store=store)
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「测试」",
            scene_action_reported=True,
            batch_events=[
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "m-user-1",
                    "content": "快去洗澡吧",
                }
            ],
        )
        task = extractor.maybe_schedule(
            ctx=ctx,
            bot_text="我去洗个澡啦，等会聊",
            user_text="快去洗澡吧",
            source_message_id="m-user-1",
            turn_start_ms=444,
            occurred_at=444,
        )
        assert task is not None
        await extractor.wait_for_pending()
        assert len(tools.update_calls) == 1
        assert tools.update_calls[0]["source"] == "fallback"
        assert adapter.report_calls == []
    finally:
        store.close()


async def test_event_extraction_never_uses_user_message_id_as_source(
    tmp_path: Path,
) -> None:
    _workspace, store, bot = _workspace_store(tmp_path)
    adapter = _EventAdapter()
    triage = _TriageLLM(
        {
            "has_scene_action": True,
            "description": "摸了摸王同学的头",
            "targets": ["王同学"],
            "kind": "ongoing",
        }
    )
    actor = SimpleNamespace(
        bot_config=bot,
        bot_id=bot.id,
        display_name=bot.display_name,
        store=store,
        triage_llm=triage,
        adapters={"catchat": adapter},
        runtime_config=SimpleNamespace(
            timezone=TZ,
            world_state_enabled=True,
            world_fallback_enabled=False,
            world_event_extract_enabled=True,
        ),
        llm_config=SimpleNamespace(triage_model="triage"),
        effective_timezone=lambda: TZ,
    )
    try:
        store.create_epoch("ZONE-A", "ZONE-B", 0)
        adapter._conversation_kinds["conv-1"] = "world"
        extractor = WorldFallbackExtractor(actor, store=store)
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「📍 301实验室」",
            batch_events=[
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "user-msg-42",
                    "content": "摸摸头",
                    "meta": {"conversation_kind": "world"},
                }
            ],
            last_sent_message_id="bot-msg-A",
        )
        task = extractor.maybe_schedule(
            ctx=ctx,
            bot_text="（摸了摸你的头）",
            source_message_id="user-msg-42",
            turn_start_ms=555,
            occurred_at=555,
        )
        assert task is not None
        await extractor.wait_for_pending()
        first_report = adapter.report_calls[-1]
        assert first_report["sourceMessageId"] == "bot-msg-A"
        assert first_report["sourceMessageId"] != "user-msg-42"

        # No bot message id -> omit sourceMessageId entirely, never use the
        # user message id (two bots replying to same user message won't collide).
        ctx.last_sent_message_id = None
        second_task = extractor.maybe_schedule(
            ctx=ctx,
            bot_text="（又摸了摸你的头）",
            source_message_id="user-msg-42",
            turn_start_ms=556,
            occurred_at=556,
        )
        assert second_task is not None
        await extractor.wait_for_pending()
        second_report = adapter.report_calls[-1]
        assert "sourceMessageId" not in second_report
        assert "source_message_id" not in second_report
        assert second_report["occurredAt"] == 556

        # Explicit event_source_message_id always wins over user message id.
        third_task = extractor.maybe_schedule(
            ctx=ctx,
            bot_text="（继续摸了摸你的头）",
            source_message_id="user-msg-42",
            event_source_message_id="bot-msg-explicit",
            turn_start_ms=557,
            occurred_at=557,
        )
        assert third_task is not None
        await extractor.wait_for_pending()
        assert (
            adapter.report_calls[-1]["sourceMessageId"]
            == "bot-msg-explicit"
        )
    finally:
        store.close()

class _PresenceAdapter(_EventAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.update_calls: list[dict[str, Any]] = []
        self.presence_response: dict[str, Any] = {
            "ok": True,
            "view": {
                "enabled": True,
                "placeId": "place:301",
                "nowMs": 1_800_000_000_000,
                "self": {
                    "location": "301实验室",
                    "placeId": "place:301",
                },
                "observableEvents": [],
            },
            "onsiteSummary": "你刚到达「301实验室」。",
            "worldConversationId": "conv-world-1",
        }

    async def get_world_places(self) -> Any:
        return {
            "placesVersion": 1,
            "places": [
                {
                    "id": "place:301",
                    "name": "301实验室",
                    "standardName": "301实验室",
                    "scope": "local",
                    "visibility": "open",
                    "aliases": [],
                }
            ],
        }

    async def update_my_presence(
        self, payload: Any = None, **kwargs: Any
    ) -> Any:
        fields: dict[str, Any] = {}
        if isinstance(payload, Mapping):
            fields.update(payload)
        fields.update(kwargs)
        self.update_calls.append(fields)
        return dict(self.presence_response)


class _CaptureNoteTools:
    def __init__(self) -> None:
        self.note_calls: list[dict[str, Any]] = []
        self.update_calls: list[dict[str, Any]] = []

    async def note_user_presence(self, **kwargs: Any) -> Any:
        self.note_calls.append(kwargs)
        return {
            "ok": True,
            "deduplicated": False,
            "ignored": False,
            "placeId": "place:301",
            "movementState": "present",
        }

    async def update_my_presence(self, **kwargs: Any) -> Any:
        self.update_calls.append(kwargs)
        return {"ok": True}


async def test_update_my_presence_schema_and_onsite_summary_cache(
    tmp_path: Path,
) -> None:
    workspace, store, bot = _workspace_store(tmp_path)
    adapter = _PresenceAdapter()
    try:
        props = TOOL_SCHEMAS["update_my_presence"][1]["properties"]
        assert "tier" not in props
        assert "leave_scene" not in props
        assert "leave_mode" not in props
        for key in (
            "location",
            "activity",
            "movement_state",
            "destination",
            "eta_seconds",
            "ttl_minutes",
            "scene_action",
            "visibility",
            "home_location",
            "home_activity",
            "routine_slots",
        ):
            assert key in props
        note_desc = TOOL_SCHEMAS["note_user_presence"][0]
        assert "Default-No" not in note_desc
        assert "务必" in note_desc
        assert "note_user_presence" in note_desc or "此工具" in note_desc
        assert "来X找我" in note_desc
        assert "到X等我" in note_desc
        update_desc = TOOL_SCHEMAS["update_my_presence"][0]
        assert "要离开当前地点或现场时" in update_desc
        assert "en_route" in update_desc
        registry = ToolRegistry(
            workspace=workspace,
            store=store,
            bot_config=bot,
            enable_world_state=True,
            adapters={"catchat": adapter},
        )
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「测试」",
            conversation_kind="normal",
        )
        result = json.loads(
            await registry.execute(
                "update_my_presence",
                json.dumps(
                    {
                        "location": "301实验室",
                        "activity": "做实验",
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert result["ok"] is True
        assert result["onsite_summary"].startswith("你刚到达「301实验室」")
        assert adapter.update_calls
        call = adapter.update_calls[-1]
        assert call.get("location") == "301实验室"
        assert call.get("tier") is None
        expected_view = adapter.presence_response["view"]
        assert adapter.world_view == expected_view
        assert adapter._world_view_cache == expected_view
    finally:
        store.close()


async def test_user_presence_fallback_writes_without_session_events(
    tmp_path: Path,
) -> None:
    _workspace, store, bot = _workspace_store(tmp_path)
    tools = _CaptureNoteTools()
    triage = _TriageLLM(
        {
            "has_user_presence": True,
            "presence_action": "present",
            "location": "301 实验室",
            "activity": "做实验",
            "reason": "用户明说我到 301 实验室了",
        }
    )
    actor = SimpleNamespace(
        bot_config=bot,
        bot_id=bot.id,
        display_name=bot.display_name,
        store=store,
        triage_llm=triage,
        world_tools=tools,
        adapters={},
        runtime_config=SimpleNamespace(
            world_state_enabled=True,
            world_fallback_enabled=False,
            world_user_presence_fallback_enabled=True,
        ),
        llm_config=SimpleNamespace(triage_model="triage"),
        effective_timezone=lambda: TZ,
    )
    try:
        store.create_epoch("ZONE-A", "ZONE-B", 0)
        before_events = store.count_events()
        extractor = WorldFallbackExtractor(actor, store=store)
        assert extractor.fallback_enabled is False
        assert extractor.user_presence_fallback_enabled is True
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「测试」",
            batch_events=[
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "msg-301",
                    "content": "我到 301 实验室了",
                }
            ],
        )
        task = extractor.maybe_schedule(
            ctx=ctx,
            bot_text="好的，我等你",
            user_text="我到 301 实验室了",
            turn_start_ms=1_800_000_000_000,
            user_id="u-1",
            source_message_id="msg-301",
            conversation_id="conv-1",
            channel_type=CHANNEL_GROUP,
        )
        assert task is not None
        await extractor.wait_for_pending()
        assert len(tools.note_calls) == 1
        call = tools.note_calls[0]
        assert call["location"] == "301 实验室"
        assert call["activity"] == "做实验"
        assert call["user_id"] == "u-1"
        assert call["source"] == "fallback"
        assert call["presence_action"] == "present"
        assert store.count_events() == before_events
        audits = store.list_audit_logs(event_type="world_fallback")
        assert any(
            item["detail"].get("action") == "user_presence_fallback"
            and item["detail"].get("applied") is True
            for item in audits
        )
        assert any(
            item["detail"].get("purpose")
            == "world_user_presence_fallback"
            for item in store.list_audit_logs(event_type="ephemeral_decision")
        )

        # If the Bot already called note_user_presence, no fallback is queued.
        notified_ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「测试」",
            batch_events=list(ctx.batch_events),
            note_user_presence_called=True,
        )
        skipped = extractor.maybe_schedule(
            ctx=notified_ctx,
            bot_text="好的，我等你",
            user_text="我到 301 实验室了",
            turn_start_ms=1_800_000_000_001,
            user_id="u-1",
            source_message_id="msg-301",
            conversation_id="conv-1",
            channel_type=CHANNEL_GROUP,
        )
        assert skipped is None
        await extractor.wait_for_pending()
        assert len(tools.note_calls) == 1
    finally:
        store.close()

def test_onsite_leave_gate_and_config_default_enable() -> None:
    positives = [
        "我先走了",
        "先撤了",
        "我先回去了",
        "那我先出去",
        "起身走出门",
        "推门离开",
        "转身离开",
        "离开这里",
        "我先回宿舍",
        "回办公室",
        "回家啦",
        "我去外面转转",
        "往外走",
    ]
    for text in positives:
        assert matches_onsite_leave_gate(text) is True, text
    negatives = [
        "别走",
        "不要走",
        "等会再走",
        "刚才走了",
        "昨天走了",
        "他走了",
        "你先走",
        "还没走",
        "走吧？不，等下再走",
    ]
    for text in negatives:
        assert matches_onsite_leave_gate(text) is False, text
    assert matches_onsite_leave_gate("好的", "起身走出门") is True
    assert matches_onsite_leave_gate("（摸了摸你的头）") is False
    cfg = RuntimeConfig()
    assert cfg.world_onsite_leave_fallback_enabled is True


async def test_send_reply_records_cleaned_last_scene_action(
    tmp_path: Path,
) -> None:
    workspace, store, bot = _workspace_store(tmp_path)
    adapter = _PresenceAdapter()
    adapter._conversation_kinds["conv-1"] = "world"
    try:
        registry = ToolRegistry(
            workspace=workspace,
            store=store,
            bot_config=bot,
            enable_world_state=True,
            adapters={"catchat": adapter},
        )
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「现场临时群」",
            conversation_kind="world",
        )
        result = json.loads(
            await registry.execute(
                "send_reply",
                json.dumps(
                    {
                        "text": "那我先走了",
                        "scene_action": "起身走出门",
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert result["ok"] is True
        assert ctx.scene_action_reported is True
        assert ctx.last_scene_action == "起身走出门"
    finally:
        store.close()


def _onsite_actor(
    store: SessionStore,
    bot: Any,
    adapter: _PresenceAdapter,
    triage: _TriageLLM,
) -> Any:
    return SimpleNamespace(
        bot_config=bot,
        bot_id=bot.id,
        display_name=bot.display_name,
        store=store,
        triage_llm=triage,
        adapters={"catchat": adapter},
        runtime_config=SimpleNamespace(
            timezone=TZ,
            world_state_enabled=True,
            world_fallback_enabled=False,
            world_event_extract_enabled=True,
            world_user_presence_fallback_enabled=False,
            world_onsite_leave_fallback_enabled=True,
        ),
        llm_config=SimpleNamespace(triage_model="triage"),
        effective_timezone=lambda: TZ,
    )


async def test_onsite_leave_merged_into_scene_extraction_single_llm(
    tmp_path: Path,
) -> None:
    _workspace, store, bot = _workspace_store(tmp_path)
    adapter = _PresenceAdapter()
    adapter.presence_response = {"ok": True, "ignored": False}
    adapter._conversation_kinds["conv-1"] = "world"
    triage = _TriageLLM(
        {
            "has_scene_action": True,
            "description": "起身走出门",
            "targets": [],
            "kind": "instant",
            "is_leaving": True,
            "leave_destination": "宿舍",
            "reason": "起身离开现场回宿舍",
        }
    )
    actor = _onsite_actor(store, bot, adapter, triage)
    try:
        store.create_epoch("ZONE-A", "ZONE-B", 0)
        before_events = store.count_events()
        extractor = WorldFallbackExtractor(actor, store=store)
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「📍 301实验室」",
            batch_events=[
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "user-msg-1",
                    "content": "好的",
                    "meta": {"conversation_kind": "world"},
                }
            ],
        )
        task = extractor.maybe_schedule(
            ctx=ctx,
            bot_text="（起身走出门）",
            user_text="好的",
            turn_start_ms=901,
            occurred_at=901,
            conversation_id="conv-1",
            channel_type=CHANNEL_GROUP,
        )
        assert task is not None
        await extractor.wait_for_pending()
        assert len(triage.calls) == 1
        prompt = json.dumps(
            triage.calls[0]["messages"], ensure_ascii=False
        )
        assert "is_leaving" in prompt
        assert "leave_destination" in prompt
        assert len(adapter.report_calls) == 1
        assert len(adapter.update_calls) == 1
        leave_call = adapter.update_calls[-1]
        assert (
            leave_call.get("movementState")
            or leave_call.get("movement_state")
        ) == "en_route"
        assert leave_call.get("destination") == "宿舍"
        assert (
            leave_call.get("ifNotUpdatedSince")
            or leave_call.get("if_not_updated_since")
        ) == 901
        assert leave_call.get("source") == "fallback"
        assert store.count_events() == before_events
        audits = store.list_audit_logs(event_type="world_fallback")
        assert any(
            item["detail"].get("action") == "onsite_leave_fallback"
            and item["detail"].get("applied") is True
            for item in audits
        )
    finally:
        store.close()


async def test_onsite_leave_standalone_covers_reported_scene_action_and_stale(
    tmp_path: Path,
) -> None:
    _workspace, store, bot = _workspace_store(tmp_path)
    adapter = _PresenceAdapter()
    adapter.presence_response = {"ok": True, "ignored": False}
    adapter._conversation_kinds["conv-1"] = "world"
    triage = _TriageLLM(
        {
            "is_leaving": True,
            "leave_destination": "",
            "reason": "说了先走",
        }
    )
    actor = _onsite_actor(store, bot, adapter, triage)
    try:
        store.create_epoch("ZONE-A", "ZONE-B", 0)
        extractor = WorldFallbackExtractor(actor, store=store)
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「📍 301实验室」",
            scene_action_reported=True,
            last_scene_action="起身走出门",
            batch_events=[
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "user-msg-2",
                    "content": "好的",
                    "meta": {"conversation_kind": "world"},
                }
            ],
        )
        task = extractor.maybe_schedule(
            ctx=ctx,
            bot_text="好的，那我先走了",
            user_text="好的",
            turn_start_ms=777,
            conversation_id="conv-1",
            channel_type=CHANNEL_GROUP,
        )
        assert task is not None
        await extractor.wait_for_pending()
        assert len(triage.calls) == 1
        assert triage.calls[0]["max_tokens"] == 1536
        assert adapter.report_calls == []
        assert len(adapter.update_calls) == 1
        call = adapter.update_calls[-1]
        assert (
            call.get("sceneAction") or call.get("scene_action")
        ) == "leave"
        assert (
            call.get("ifNotUpdatedSince")
            or call.get("if_not_updated_since")
        ) == 777
        assert call.get("source") == "fallback"

        # Stale fallback: adapter/server ignores because actor moved; the
        # fallback must still pass the optimistic lock and not crash.
        adapter.update_calls.clear()
        adapter.presence_response = {
            "ok": True,
            "ignored": True,
            "reason": "stale_fallback_ignored",
        }
        triage2 = _TriageLLM(
            {
                "is_leaving": True,
                "leave_destination": "办公室",
                "reason": "回办公室",
            }
        )
        actor2 = _onsite_actor(store, bot, adapter, triage2)
        extractor2 = WorldFallbackExtractor(actor2, store=store)
        stale_ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「📍 301实验室」",
            scene_action_reported=True,
            last_scene_action="",
            batch_events=list(ctx.batch_events),
        )
        stale_task = extractor2.maybe_schedule(
            ctx=stale_ctx,
            bot_text="我先回办公室了",
            user_text="好的",
            turn_start_ms=500,
            conversation_id="conv-1",
            channel_type=CHANNEL_GROUP,
        )
        assert stale_task is not None
        await extractor2.wait_for_pending()
        assert len(triage2.calls) == 1
        assert adapter.update_calls
        stale_call = adapter.update_calls[-1]
        assert (
            stale_call.get("movementState")
            or stale_call.get("movement_state")
        ) == "en_route"
        assert stale_call.get("destination") == "办公室"
        assert (
            stale_call.get("ifNotUpdatedSince")
            or stale_call.get("if_not_updated_since")
        ) == 500
        assert any(
            item["detail"].get("action") == "onsite_leave_fallback"
            and item["detail"].get("ignored") is True
            for item in store.list_audit_logs(
                event_type="world_fallback"
            )
        )
        assert store.count_events() == 0
    finally:
        store.close()


async def test_onsite_leave_never_triggers_in_normal_conversation(
    tmp_path: Path,
) -> None:
    _workspace, store, bot = _workspace_store(tmp_path)
    adapter = _PresenceAdapter()
    adapter._conversation_kinds["conv-1"] = "normal"
    triage = _TriageLLM(
        {"is_leaving": True, "leave_destination": "", "reason": "x"}
    )
    actor = _onsite_actor(store, bot, adapter, triage)
    try:
        store.create_epoch("ZONE-A", "ZONE-B", 0)
        extractor = WorldFallbackExtractor(actor, store=store)
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="普通群聊",
            batch_events=[
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "user-msg-3",
                    "content": "好的",
                    "meta": {"conversation_kind": "normal"},
                }
            ],
        )
        task = extractor.maybe_schedule(
            ctx=ctx,
            bot_text="那我先走了",
            user_text="好的",
            turn_start_ms=800,
            conversation_id="conv-1",
            channel_type=CHANNEL_GROUP,
        )
        assert task is None
        assert triage.calls == []
        assert adapter.update_calls == []
    finally:
        store.close()


def test_world_anchor_and_scene_action_prompts_enforce_objective_single_appendable_state() -> None:
    anchor = render_world_anchor(
        {
            "self": {
                "actorType": "bot",
                "actorId": "bot-a",
                "location": "客厅",
                "activity": "休息",
                "movementState": "present",
            },
            "observableEvents": [
                {
                    "id": "we_self",
                    "actorType": "bot",
                    "actorId": "bot-a",
                    "actorName": "苏禾",
                    "description": "坐在椅子上",
                    "kind": "ongoing",
                },
                {
                    "id": "we_other",
                    "actorType": "bot",
                    "actorId": "bot-b",
                    "actorName": "南枝",
                    "description": "抱着王同学",
                    "kind": "ongoing",
                },
            ],
        }
    )
    assert "你的当前现场状态：「坐在椅子上」[we_self]" in anchor
    assert "你看到南枝正在这里「抱着王同学」[we_other]。" in anchor

    messages = WorldFallbackExtractor._build_scene_action_messages(
        "（低头刷着手机，眼圈红红的）",
        "你怎么了？",
        channel_label="群聊「📍 客厅」",
        current_self_action="坐在椅子上",
        participant_names=["王同学", "南枝"],
    )
    system_prompt = messages[0]["content"]
    user_prompt = messages[1]["content"]
    assert "严禁出现任何代词" in system_prompt
    assert "他" in system_prompt and "对方" in system_prompt
    assert "单状态可追加" in system_prompt
    assert "Bot 当前已有现场状态：坐在椅子上" in user_prompt
    assert "在场人物名字：王同学、南枝" in user_prompt

    from agent_runtime.tool_registry import send_reply_parameters

    schema = send_reply_parameters(world_state_enabled=True)
    desc = schema["properties"]["scene_action"]["description"]
    assert "严禁使用任何代词" in desc
    assert "他/她" in desc
    assert "单人单状态、可追加" in desc
