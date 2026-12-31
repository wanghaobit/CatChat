from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from agent_runtime.actor import BotActor
from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.channels.base import CHANNEL_GROUP, ChannelAdapter
from agent_runtime.channels.catchat_adapter import CatChatAdapter
from agent_runtime.config import BotConfig
from agent_runtime.llm_client import LLMResponse, LLMUsage
from agent_runtime.prompt_builder import PromptBuilder
from agent_runtime.session_store import SessionStore
from agent_runtime.skill_manager import SkillManager
from agent_runtime.tool_registry import TOOL_SCHEMAS, ToolRegistry, TurnContext


def _bot(**overrides: Any) -> BotConfig:
    payload: dict[str, Any] = {
        "id": "xiaohe",
        "display_name": "苏禾",
        "account_id": "xiaohe",
        "bot_token": "secret-token",
        "bio": "测试 Bot",
        "timezone": "Asia/Shanghai",
        "heartbeat": {
            "enabled": True,
            "quiet_hours_start": "00:00",
            "quiet_hours_end": "00:00",
        },
    }
    payload.update(overrides)
    return BotConfig(**payload)


def _workspace_store(
    tmp_path: Path, bot: BotConfig | None = None
) -> tuple[BotWorkspace, SessionStore, BotConfig]:
    bot_config = bot or _bot()
    workspace = BotWorkspace.from_bot_config(
        tmp_path / "bots", bot_config
    )
    store = SessionStore(workspace.root)
    return workspace, store, bot_config


class _MainLLM:
    def __init__(self, content: str = "大家好呀") -> None:
        self.content = content
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "messages": messages,
                "tools": tools,
                "json_mode": json_mode,
                "model_override": model_override,
            }
        )
        return LLMResponse(content=self.content, usage=LLMUsage())


class _FakeAdapter(ChannelAdapter):
    def __init__(self) -> None:
        self.respond_calls: list[dict[str, Any]] = []
        self.sent: list[dict[str, Any]] = []

    async def start(self) -> None:
        return

    async def stop(self) -> None:
        return

    async def send_text(self, channel_id: str, text: str, **kwargs: Any) -> Any:
        self.sent.append({"channel_id": channel_id, "text": text})
        return {"ok": True, "id": f"m-{len(self.sent)}"}

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        return

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        return {"latestMessageId": None, "inFlightSpeakers": []}

    async def respond_proposal(
        self,
        proposal_id: Any = None,
        decision: Any = None,
        *,
        arrived: bool | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        if arrived is not None:
            kwargs["arrived"] = arrived
        self.respond_calls.append(
            {
                "proposal_id": proposal_id,
                "decision": decision,
                **kwargs,
            }
        )
        return {
            "ok": True,
            "proposal": {"id": proposal_id, "status": "proposed"},
            "scene": None,
        }


def test_respond_proposal_arrived_passthrough_schema_tool_and_adapter(
    tmp_path: Path,
) -> None:
    schema = TOOL_SCHEMAS["respond_proposal"][1]["properties"]
    assert "arrived" in schema
    assert schema["arrived"]["type"] == "boolean"
    assert schema["arrived"].get("default") is True
    description = str(schema["arrived"]["description"])
    assert "false" in description.lower()
    assert "现场" in description or "到达" in description

    workspace, store, bot = _workspace_store(tmp_path)
    adapter = _FakeAdapter()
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
            latest_trigger_msg_id="m-1",
            batch_events=[
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "m-1",
                    "content": "我答应，马上过去",
                }
            ],
        )
        result = json.loads(
            asyncio.run(
                registry.execute(
                    "respond_proposal",
                    json.dumps(
                        {
                            "proposal_id": "wp-arrive",
                            "decision": "accept",
                            "arrived": False,
                        },
                        ensure_ascii=False,
                    ),
                    ctx,
                )
            )
        )
        assert result["ok"] is True
        assert adapter.respond_calls[-1]["proposal_id"] == "wp-arrive"
        assert adapter.respond_calls[-1]["decision"] == "accept"
        assert adapter.respond_calls[-1]["arrived"] is False
        assert ctx.world_tool_called is True

        ctx.world_tool_called = False
        asyncio.run(
            registry.execute(
                "respond_proposal",
                json.dumps(
                    {"proposal_id": "wp-default", "decision": "accept"}
                ),
                ctx,
            )
        )
        assert adapter.respond_calls[-1]["arrived"] is True
    finally:
        store.close()


async def test_adapter_respond_proposal_sends_arrived_flag() -> None:
    requests: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = (
            json.loads(request.content.decode("utf-8"))
            if request.content
            else {}
        )
        requests.append((request.method, request.url.path, body))
        return httpx.Response(
            200,
            json={
                "ok": True,
                "arrived": body.get("arrived", True),
                "proposal": {"id": "wp-1", "status": "proposed"},
                "scene": None,
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        adapter = CatChatAdapter(
            bot_config=_bot(),
            chat_server_url="http://gateway.test",
            http_client=client,
            retry_attempts=0,
            retry_base_delay=0.0,
        )
        result = await adapter.respond_proposal(
            "wp-1", "accept", arrived=False
        )
    assert result["ok"] is True
    assert result["arrived"] is False
    method, path, body = requests[-1]
    assert (method, path) == (
        "POST",
        "/internal/world/proposals/wp-1/respond",
    )
    assert body["decision"] == "accept"
    assert body["arrived"] is False


async def test_world_encounter_routes_to_world_group_with_quiet_and_cooldown(
    tmp_path: Path,
) -> None:
    bot = _bot()
    workspace, store, bot_config = _workspace_store(tmp_path, bot)

    class SinkActor:
        def __init__(self) -> None:
            self.store = store
            self.events: list[Any] = []

        def ingest_event(self, envelope: Any) -> tuple[int, bool]:
            self.events.append(envelope)
            return len(self.events), True

    actor = SinkActor()
    posted_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/internal/conversations":
            return httpx.Response(
                200,
                json={
                    "conversations": [
                        {
                            "id": "conv-world-1",
                            "type": "group",
                            "kind": "world",
                            "title": "📍 301实验室",
                            "worldPlaceId": "place:301实验室",
                            "members": [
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
                                        "id": "xiaohe",
                                        "displayName": "苏禾",
                                    },
                                },
                            ],
                        },
                        {
                            "id": "dm-u1",
                            "type": "direct",
                            "title": None,
                            "members": [
                                {
                                    "type": "user",
                                    "role": "owner",
                                    "profile": {"id": "u-1"},
                                }
                            ],
                        },
                        {
                            "id": "group-unrelated",
                            "type": "group",
                            "title": "无关普通大群",
                            "members": [],
                        },
                    ]
                },
            )
        if "/messages" in request.url.path:
            posted_paths.append(request.url.path)
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})

    try:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            adapter = CatChatAdapter(
                bot_config=bot,
                chat_server_url="http://gateway.test",
                actor=actor,
                http_client=client,
                retry_attempts=0,
                retry_base_delay=0.0,
            )
            adapter.world_clock = lambda: 1_800_000_000_000
            await adapter._handle_raw(
                json.dumps(
                    {
                        "type": "world.encounter.greet_candidate",
                        "placeId": "place:301实验室",
                        "placeName": "301实验室",
                        "triggerActor": {
                            "actorType": "user",
                            "actorId": "u-1",
                            "displayName": "王同学",
                        },
                        "nearbyNames": ["南枝"],
                        "userId": "u-1",
                        "worldConversationId": "conv-world-1",
                    },
                    ensure_ascii=False,
                )
            )
            assert len(actor.events) == 1
            envelope = actor.events[0]
            assert envelope.channel_type == CHANNEL_GROUP
            assert envelope.channel_id == "conv-world-1"
            assert envelope.event_type == "world.encounter.greet"
            assert envelope.is_mandatory_reply is False
            assert envelope.meta["world_conversation_id"] == "conv-world-1"
            assert envelope.meta["worldConversationId"] == "conv-world-1"
            assert envelope.meta["conversation_kind"] == "world"
            assert adapter._conversation_types["conv-world-1"] == CHANNEL_GROUP
            assert adapter._conversation_kinds["conv-world-1"] == "world"
            assert "301实验室" in adapter._conversation_labels["conv-world-1"]
            assert posted_paths == []

            # Quiet hours still suppress the world-group greeting.
            actor.events.clear()
            quiet_bot = _bot(
                heartbeat={
                    "enabled": True,
                    "quiet_hours_start": "22:00",
                    "quiet_hours_end": "08:00",
                }
            )
            quiet_time = 1_800_000_000_000
            from datetime import datetime
            from zoneinfo import ZoneInfo

            quiet_local = datetime.fromtimestamp(
                quiet_time / 1000, tz=ZoneInfo("Asia/Shanghai")
            )
            if 8 <= quiet_local.hour < 22:
                # Pick an explicit timestamp inside quiet hours if test clock
                # happens to fall in daytime.
                quiet_time = int(
                    datetime(
                        2026, 1, 1, 23, 30,
                        tzinfo=ZoneInfo("Asia/Shanghai"),
                    ).timestamp()
                    * 1000
                )
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as client:
                quiet_adapter = CatChatAdapter(
                    bot_config=quiet_bot,
                    chat_server_url="http://gateway.test",
                    actor=actor,
                    http_client=client,
                    retry_attempts=0,
                    retry_base_delay=0.0,
                )
                quiet_adapter.world_clock = lambda: quiet_time
                await quiet_adapter._handle_raw(
                    json.dumps(
                        {
                            "type": "world.encounter.greet_candidate",
                            "placeName": "301实验室",
                            "triggerActor": {
                                "actorType": "user",
                                "actorId": "u-1",
                                "displayName": "王同学",
                            },
                            "userId": "u-1",
                            "worldConversationId": "conv-world-1",
                        },
                        ensure_ascii=False,
                    )
                )
            assert actor.events == []
            skipped = store.list_audit_logs(
                event_type="world_encounter_skipped"
            )
            assert any(
                item["detail"].get("reason") == "quiet_hours"
                for item in skipped
            )
            assert posted_paths == []

        # 10-minute cooldown still applies to world-group encounter route.
        fake_adapter = _FakeAdapter()
        llm = _MainLLM("不该说话")
        actor_obj = BotActor(
            bot_config=bot_config,
            workspace=workspace,
            store=store,
            skill_manager=SkillManager(workspace, store=store),
            llm_client=llm,
            adapters={"catchat": fake_adapter},
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
            runtime_config=SimpleNamespace(
                timezone="Asia/Shanghai",
                world_state_enabled=True,
                world_fallback_enabled=False,
            ),
            world_state_enabled=True,
            world_fallback_enabled=False,
        )
        store.create_epoch("ZONE-A", "ZONE-B", 0)
        recent_seq, _ = store.append_event(
            channel_type="catchat_direct",
            channel_id="dm-u1",
            channel_label="私聊「王同学」",
            role="user",
            sender_type="user",
            sender_id="u-1",
            sender_name="王同学",
            content="刚刚私聊过",
            ts=int(time.time() * 1000),
        )
        store.advance_watermark(recent_seq)
        world_group_envelope = {
            "channel_type": CHANNEL_GROUP,
            "channel_id": "conv-world-1",
            "channel_label": "📍 301实验室",
            "external_msg_id": "world_encounter:lab:u-1:1",
            "event_type": "world.encounter.greet",
            "sender_type": "system",
            "sender_id": "world",
            "sender_name": "同地偶遇",
            "text": "[同地偶遇] 你刚好在「301实验室」碰见了王同学",
            "was_mentioned": False,
            "is_direct_addressed": False,
            "is_mandatory_reply": False,
            "meta": {
                "world_encounter_greet": True,
                "trigger": "world.encounter.greet",
                "place_name": "301实验室",
                "world_conversation_id": "conv-world-1",
                "worldConversationId": "conv-world-1",
                "conversation_kind": "world",
                "user_id": "u-1",
                "event_type": "world.encounter.greet",
                "is_mandatory_reply": False,
            },
        }
        actor_obj.ingest_event(world_group_envelope)
        await actor_obj._process_pending_batches()
        assert llm.calls == []
        assert fake_adapter.sent == []
        audits = store.list_audit_logs(event_type="world_encounter")
        assert any(
            item["detail"].get("reason") == "recent_chat"
            for item in audits
        )
        await actor_obj.stop()
    finally:
        store.close()

    # Without cooldown, world-group encounter speaks only in world group.
    workspace2, store2, bot_config2 = _workspace_store(
        tmp_path / "allowed", bot
    )
    try:
        fake_adapter2 = _FakeAdapter()
        llm2 = _MainLLM("嗨，好巧，在实验室碰到你～")
        actor2 = BotActor(
            bot_config=bot_config2,
            workspace=workspace2,
            store=store2,
            skill_manager=SkillManager(workspace2, store=store2),
            llm_client=llm2,
            adapters={"catchat": fake_adapter2},
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
            runtime_config=SimpleNamespace(
                timezone="Asia/Shanghai",
                world_state_enabled=True,
                world_fallback_enabled=False,
            ),
            world_state_enabled=True,
            world_fallback_enabled=False,
        )
        store2.create_epoch("ZONE-A", "ZONE-B", 0)
        actor2.ingest_event(
            {
                **world_group_envelope,
                "external_msg_id": "world_encounter:lab:u-1:2",
            }
        )
        await actor2._process_pending_batches()
        assert len(llm2.calls) == 1
        prompt_text = json.dumps(
            llm2.calls[0]["messages"], ensure_ascii=False
        )
        assert "现场临时群" in prompt_text
        assert "301实验室" in prompt_text
        assert fake_adapter2.sent
        assert fake_adapter2.sent[-1]["channel_id"] == "conv-world-1"
        assert all(
            sent["channel_id"] != "group-unrelated"
            for sent in fake_adapter2.sent
        )
        await actor2.stop()
    finally:
        store2.close()


async def test_world_chat_archived_error_cleanup_and_normal_group_isolation(
    tmp_path: Path,
) -> None:
    bot = _bot()
    _workspace, store, _bot_config = _workspace_store(tmp_path, bot)
    requests: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = (
            json.loads(request.content.decode("utf-8"))
            if request.content
            else {}
        )
        requests.append((request.method, request.url.path))
        if request.url.path == (
            "/internal/conversations/conv-world-1/messages"
        ):
            return httpx.Response(
                400,
                json={
                    "error": {
                        "code": "WORLD_CHAT_ARCHIVED",
                        "message": "现场临时群已归档，无法继续发送消息",
                    }
                },
            )
        if request.url.path == "/internal/conversations/normal-group/messages":
            return httpx.Response(
                200,
                json={
                    "message": {
                        "id": "m-normal",
                        "text": body.get("text", ""),
                    }
                },
            )
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})

    try:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            adapter = CatChatAdapter(
                bot_config=bot,
                chat_server_url="http://gateway.test",
                http_client=client,
                retry_attempts=2,
                retry_base_delay=0.0,
            )
            adapter._conversation_types.update(
                {
                    "conv-world-1": CHANNEL_GROUP,
                    "normal-group": CHANNEL_GROUP,
                }
            )
            adapter._conversation_labels.update(
                {
                    "conv-world-1": "📍 301实验室",
                    "normal-group": "普通群聊",
                }
            )
            adapter._conversation_kinds.update(
                {
                    "conv-world-1": "world",
                    "normal-group": "normal",
                }
            )
            adapter._conversation_members.update(
                {
                    "conv-world-1": [
                        {"profile": {"id": "xiaohe"}}
                    ],
                    "normal-group": [
                        {"profile": {"id": "xiaohe"}}
                    ],
                }
            )
            archived = await adapter.send_text(
                "conv-world-1", "还能发吗"
            )
            assert archived["ok"] is False
            assert archived["error"] == "world_chat_archived"
            assert archived["status"] == 400
            assert archived["conversationId"] == "conv-world-1"
            world_requests = [
                path for _method, path in requests
                if path.endswith("/conv-world-1/messages")
            ]
            assert len(world_requests) == 1  # 400 must not be retried
            assert "conv-world-1" not in adapter._conversation_types
            assert "conv-world-1" not in adapter._conversation_labels
            assert "conv-world-1" not in adapter._conversation_kinds
            assert "conv-world-1" not in adapter._conversation_members
            # Normal group caches and sending stay isolated.
            assert adapter._conversation_types["normal-group"] == CHANNEL_GROUP
            normal = await adapter.send_text("normal-group", "普通群继续")
            assert normal["ok"] is True
            assert adapter._conversation_labels["normal-group"] == "普通群聊"

            # conversation.archived WS frame also clears local cache cleanly.
            adapter._conversation_types["conv-world-2"] = CHANNEL_GROUP
            adapter._conversation_labels["conv-world-2"] = "📍 图书馆"
            adapter._conversation_kinds["conv-world-2"] = "world"
            adapter._conversation_members["conv-world-2"] = []
            await adapter._handle_raw(
                json.dumps(
                    {
                        "type": "conversation.archived",
                        "conversationId": "conv-world-2",
                        "reason": "user_left",
                        "archivedAt": 1_800_000_000_000,
                    }
                )
            )
            assert "conv-world-2" not in adapter._conversation_types
            assert "conv-world-2" not in adapter._conversation_labels
            assert "conv-world-2" not in adapter._conversation_kinds
            assert "conv-world-2" not in adapter._conversation_members
            assert adapter._conversation_labels["normal-group"] == "普通群聊"
    finally:
        store.close()


def test_zone_c_prompts_mark_world_group_only(tmp_path: Path) -> None:
    _workspace, store, _bot_config = _workspace_store(tmp_path)
    try:
        store.create_epoch("ZONE-A", "ZONE-B", 0)
        seq, _ = store.append_event(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-world-1",
            channel_label="📍 301实验室",
            role="user",
            sender_type="user",
            sender_id="u-1",
            sender_name="王同学",
            content="我们开始做实验吧",
            meta={"conversation_kind": "world"},
        )
        world_event = store.get_event(seq)
        assert world_event is not None
        world_messages = PromptBuilder.build_messages(
            store,
            [world_event],
            turn_directive="channel=📍 301实验室 | type=catchat_group",
            timezone="Asia/Shanghai",
        )
        world_text = json.dumps(world_messages, ensure_ascii=False)
        assert "现场临时群" in world_text
        assert "面对面" in world_text or "同处" in world_text

        # Ordinary group message has no world-group Zone C annotation.
        seq2, _ = store.append_event(
            channel_type=CHANNEL_GROUP,
            channel_id="normal-group",
            channel_label="普通群聊",
            role="user",
            sender_type="user",
            sender_id="u-1",
            sender_name="王同学",
            content="普通消息",
        )
        normal_event = store.get_event(seq2)
        assert normal_event is not None
        normal_messages = PromptBuilder.build_messages(
            store,
            [normal_event],
            turn_directive="channel=普通群聊 | type=catchat_group",
            timezone="Asia/Shanghai",
        )
        normal_text = json.dumps(normal_messages, ensure_ascii=False)
        assert "现场临时群" not in normal_text
    finally:
        store.close()
