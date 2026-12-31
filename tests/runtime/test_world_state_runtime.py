from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from agent_runtime.actor import BotActor
from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.channels.base import (
    CHANNEL_GROUP,
    ChannelAdapter,
)
from agent_runtime.channels.catchat_adapter import CatChatAdapter
from agent_runtime.config import BotConfig, RuntimeConfig
from agent_runtime.llm_client import LLMResponse, LLMUsage
from agent_runtime.memory_curator import MemoryCurator
from agent_runtime.prompt_builder import (
    PromptBuilder,
    render_world_anchor,
)
from agent_runtime.session_store import SessionStore
from agent_runtime.skill_manager import SkillManager
from agent_runtime.tool_registry import TOOL_SCHEMAS, ToolRegistry, TurnContext
from agent_runtime.world_fallback import (
    WorldFallbackExtractor,
    matches_world_change_gate,
)

TZ = ZoneInfo("Asia/Shanghai")


def _bot(**overrides: Any) -> BotConfig:
    payload: dict[str, Any] = {
        "id": "xiaohe",
        "display_name": "小禾",
        "account_id": "xiaohe",
        "bot_token": "secret-token",
        "bio": "测试 Bot",
        "timezone": "Asia/Shanghai",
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


def _world_view(**overrides: Any) -> dict[str, Any]:
    view: dict[str, Any] = {
        "enabled": True,
        "nowMs": 1_800_000_000_000,
        "self": {
            "actorType": "bot",
            "actorId": "b-1",
            "displayName": "小禾",
            "location": "城西拉面店",
            "activity": "吃拉面",
            "personalLocation": "城西拉面店",
            "personalActivity": "吃拉面",
            "tier": "activity",
            "confidence": "authoritative",
            "homeLocation": "城南老小区单间",
            "homeActivity": "宅家写代码",
            "routineSlots": [],
            "needsHomeSetup": False,
            "lastTransitionNote": "15分钟前从家里出发",
            "updatedAt": 1_800_000_000_000,
            "expiresAt": 1_800_000_300_000,
        },
        "scene": {
            "id": "ws_1",
            "mode": "physical",
            "location": "城西拉面店",
            "activity": "吃拉面",
            "tier": "activity",
            "version": 2,
            "createdAt": 1_800_000_000_000,
            "expiresAt": 1_800_000_300_000,
            "companions": [
                {
                    "actorType": "bot",
                    "actorId": "b-2",
                    "displayName": "南枝",
                }
            ],
        },
        "pendingProposals": [
            {
                "id": "wp_abc",
                "conversationId": "conv-1",
                "proposerType": "bot",
                "proposerId": "b-2",
                "proposerName": "南枝",
                "mode": "virtual",
                "location": "线上语音房",
                "activity": "连麦开黑",
                "ttlMinutes": 90,
                "joinPolicy": "partial_ok",
                "myStatus": "pending",
                "acceptedNames": ["南枝"],
                "expiresAt": 1_800_000_600_000,
            }
        ],
    }
    for key, value in overrides.items():
        if key in {"self", "scene"} and isinstance(value, dict):
            merged = dict(view[key])
            merged.update(value)
            view[key] = merged
        else:
            view[key] = value
    return view


class _FakeWorldAdapter(ChannelAdapter):
    def __init__(self) -> None:
        self.update_calls: list[dict[str, Any]] = []
        self.propose_calls: list[dict[str, Any]] = []
        self.respond_calls: list[dict[str, Any]] = []
        self.note_calls: list[dict[str, Any]] = []
        self.status_calls: list[tuple[str, str]] = []
        self.sent: list[dict[str, Any]] = []
        self._conversation_members = {
            "conv-1": [
                {
                    "type": "bot",
                    "role": "member",
                    "profile": {
                        "id": "bot-2",
                        "accountId": "azhou",
                        "displayName": "阿周",
                    },
                },
                {
                    "type": "user",
                    "role": "owner",
                    "profile": {
                        "id": "u-1",
                        "displayName": "王同学",
                        "username": "owner",
                    },
                },
            ]
        }
        self.world_view: dict[str, Any] | None = None

    async def start(self) -> None:
        return

    async def stop(self) -> None:
        return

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
        self.sent.append(
            {
                "channel_id": channel_id,
                "text": text,
                "reply_to_id": reply_to_id,
                "is_autonomous": is_autonomous,
            }
        )
        return {
            "ok": True,
            "id": f"m-{len(self.sent)}",
            "message": {"id": f"m-{len(self.sent)}", "text": text},
        }

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        return

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        return {"latestMessageId": None, "inFlightSpeakers": []}

    async def update_status(self, emoji: str, text: str) -> dict[str, Any]:
        self.status_calls.append((emoji, text))
        return {
            "ok": True,
            "statusEmoji": emoji,
            "statusText": text,
            "statusUpdatedAt": int(time.time() * 1000),
        }

    async def get_world_view(
        self, timezone: str | None = None
    ) -> dict[str, Any] | None:
        self.world_view_timezone = timezone
        return dict(self.world_view or {})

    async def update_my_presence(self, **kwargs: Any) -> dict[str, Any]:
        self.update_calls.append(dict(kwargs))
        return {"ok": True, "ignored": False, "leftSceneId": None}

    async def propose_activity(self, **kwargs: Any) -> dict[str, Any]:
        self.propose_calls.append(dict(kwargs))
        return {
            "ok": True,
            "coalesced": False,
            "joinedExistingScene": False,
            "proposal": {"id": "wp-new", "status": "proposed"},
            "scene": None,
        }

    async def respond_proposal(
        self, proposal_id: Any = None, decision: Any = None, **kwargs: Any
    ) -> dict[str, Any]:
        self.respond_calls.append(
            {
                "proposal_id": proposal_id,
                "decision": decision,
                **kwargs,
            }
        )
        return {
            "ok": True,
            "proposal": {"id": proposal_id, "status": "committed"},
            "scene": {"id": "ws-new"},
        }

    async def note_user_presence(self, **kwargs: Any) -> dict[str, Any]:
        self.note_calls.append(dict(kwargs))
        return {"ok": True, "deduplicated": False}


class _FakeTriageLLM:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self, messages: list[dict[str, Any]], **kwargs: Any
    ) -> LLMResponse:
        self.calls.append({"messages": messages, **kwargs})
        return LLMResponse(
            content=json.dumps(self.payload, ensure_ascii=False),
            usage=LLMUsage(),
        )


class _FakeWorldTools:
    def __init__(self) -> None:
        self.update_calls: list[dict[str, Any]] = []
        self.note_calls: list[dict[str, Any]] = []

    async def update_my_presence(self, **kwargs: Any) -> dict[str, Any]:
        self.update_calls.append(dict(kwargs))
        return {"ok": True, "ignored": False}

    async def note_user_presence(self, **kwargs: Any) -> dict[str, Any]:
        self.note_calls.append(dict(kwargs))
        return {"ok": True, "deduplicated": False}


def test_runtime_world_config_yaml_priority_and_env_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    yaml_path = tmp_path / "bots.yaml"
    yaml_path.write_text(
        "runtime:\n"
        "  world_state_enabled: false\n"
        "  world_fallback_enabled: false\n"
        "bots: []\n",
        encoding="utf-8",
    )
    cfg = RuntimeConfig.from_yaml(
        yaml_path,
        env={
            "CATCHAT_WORLD_STATE_ENABLED": "true",
            "CATCHAT_WORLD_FALLBACK_ENABLED": "true",
        },
    )
    assert cfg.world_state_enabled is False
    assert cfg.world_fallback_enabled is False

    yaml_path.write_text("runtime: {}\nbots: []\n", encoding="utf-8")
    cfg_env = RuntimeConfig.from_yaml(
        yaml_path,
        env={
            "CATCHAT_WORLD_STATE_ENABLED": "1",
            "CATCHAT_WORLD_FALLBACK_ENABLED": "off",
        },
    )
    assert cfg_env.world_state_enabled is True
    assert cfg_env.world_fallback_enabled is False
    default_cfg = RuntimeConfig.from_yaml(yaml_path, env={})
    assert default_cfg.world_state_enabled is False
    assert default_cfg.world_fallback_enabled is True
    monkeypatch.setenv("CATCHAT_WORLD_STATE_ENABLED", "yes")
    assert RuntimeConfig().world_state_enabled is True


def test_world_disabled_tools_and_prompt_are_byte_identical(
    tmp_path: Path,
) -> None:
    workspace, store, bot = _workspace_store(tmp_path)
    try:
        store.create_epoch("ZONE-A-FROZEN", "ZONE-B-SUMMARY", 0)
        seq, _ = store.append_event(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「测试」",
            role="user",
            sender_type="user",
            sender_id="u-1",
            sender_name="王同学",
            content="历史消息",
            external_msg_id="hist-1",
        )
        store.advance_watermark(seq)
        registry_off = ToolRegistry(
            workspace=workspace,
            store=store,
            bot_config=bot,
            enable_world_state=False,
        )
        names = registry_off.list_names()
        for name in (
            "update_my_presence",
            "propose_activity",
            "respond_proposal",
            "note_user_presence",
        ):
            assert name not in names
        assert "update_status" in names
        assert len(names) == len(registry_off.export_tools())
        schema_text = json.dumps(
            registry_off.export_tools(), ensure_ascii=False, sort_keys=True
        )
        assert "update_my_presence" not in schema_text

        batch = [
            {
                "seq": seq + 1,
                "ts": 1_800_000_000_000,
                "channel_type": CHANNEL_GROUP,
                "channel_id": "conv-1",
                "channel_label": "群聊「测试」",
                "role": "user",
                "sender_type": "user",
                "sender_id": "u-1",
                "sender_name": "王同学",
                "content": "今天天气不错",
                "attachments_json": "[]",
            }
        ]
        plain = PromptBuilder.build_messages(
            store,
            batch,
            turn_directive="channel=群聊 | trigger=mandatory",
            now_ms=1_800_000_000_000,
            timezone="Asia/Shanghai",
        )
        gated = PromptBuilder.build_messages(
            store,
            batch,
            turn_directive="channel=群聊 | trigger=mandatory",
            now_ms=1_800_000_000_000,
            timezone="Asia/Shanghai",
            world_view=_world_view(),
            world_state_enabled=False,
        )
        assert json.dumps(plain, ensure_ascii=False, sort_keys=True) == json.dumps(
            gated, ensure_ascii=False, sort_keys=True
        )
        last_text = str(plain[-1]["content"])
        assert "此刻个人状态" not in last_text
        # Disabled agent actor must neither fetch world view nor expose tools.
        adapter = _FakeWorldAdapter()
        called_view = {"count": 0}

        async def _get_view(timezone: str | None = None) -> Any:
            called_view["count"] += 1
            return _world_view()

        adapter.get_world_view = _get_view  # type: ignore[method-assign]
        llm = _MainLLM("好的")
        actor = BotActor(
            bot_config=bot,
            workspace=workspace,
            store=store,
            skill_manager=SkillManager(workspace, store=store),
            llm_client=llm,
            adapters={"catchat": adapter},
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
            runtime_config=SimpleNamespace(
                timezone="Asia/Shanghai",
                world_state_enabled=False,
                world_fallback_enabled=True,
            ),
        )
        assert "update_my_presence" not in actor.tool_registry.list_names()
        assert called_view["count"] == 0
    finally:
        store.close()


def test_zone_a_and_zone_b_byte_identical_while_zone_c_renders_anchor(
    tmp_path: Path,
) -> None:
    workspace, store, _bot_config = _workspace_store(tmp_path)
    try:
        zone_a = PromptBuilder.build_zone_a(workspace, None)
        store.create_epoch(zone_a, "ZONE-B-SUMMARY-XYZ", 0)
        seq, _ = store.append_event(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「测试」",
            role="user",
            sender_type="user",
            sender_id="u-1",
            sender_name="王同学",
            content="历史尾部消息",
            external_msg_id="hist-1",
        )
        store.advance_watermark(seq)
        batch = [
            {
                "seq": seq + 1,
                "ts": 1_800_000_000_000,
                "channel_type": CHANNEL_GROUP,
                "channel_id": "conv-1",
                "channel_label": "群聊「测试」",
                "role": "user",
                "sender_type": "user",
                "sender_id": "u-1",
                "sender_name": "王同学",
                "content": "现在在干嘛",
                "attachments_json": "[]",
            }
        ]
        view = _world_view()
        base = PromptBuilder.build_messages(
            store,
            batch,
            turn_directive="channel=群聊 | trigger=mandatory",
            now_ms=1_800_000_000_000,
            timezone="Asia/Shanghai",
            world_state_enabled=False,
        )
        enabled = PromptBuilder.build_messages(
            store,
            batch,
            turn_directive="channel=群聊 | trigger=mandatory",
            now_ms=1_800_000_000_000,
            timezone="Asia/Shanghai",
            world_view=view,
            world_state_enabled=True,
        )
        assert base[:-1] == enabled[:-1]
        assert base[0] == enabled[0]
        assert enabled[0]["content"] == zone_a
        base_text = str(base[-1]["content"])
        enabled_text = str(enabled[-1]["content"])
        assert "此刻个人状态" not in base_text
        assert "<turn_directive>" in enabled_text
        assert "位置：城西拉面店" in enabled_text
        assert "动作：吃拉面" in enabled_text
        assert "同处：南枝" in enabled_text
        assert "近期过渡：15分钟前从家里出发" in enabled_text
        assert "仅作你的客观事实背景" in enabled_text
        assert "日常聊天不要刻意播报位置或动作" in enabled_text
        assert "日常聊天勿刻意播报" in enabled_text

        virtual_view = _world_view(
            self={
                "location": "自己住处",
                "personalLocation": "自己住处",
                "activity": "连麦打游戏",
                "needsHomeSetup": True,
            },
            scene={
                "mode": "virtual",
                "location": "线上语音房",
                "activity": "连麦打游戏",
                "companions": [
                    {"actorType": "bot", "actorId": "b-2", "displayName": "程飒"}
                ],
            },
            pendingProposals=[
                {
                    "id": "wp_virtual",
                    "proposerName": "程飒",
                    "mode": "virtual",
                    "location": "线上语音房",
                    "activity": "连麦打游戏",
                }
            ],
        )
        virtual_enabled = PromptBuilder.build_messages(
            store,
            batch,
            turn_directive="channel=私聊 | trigger=mandatory",
            now_ms=1_800_000_000_000,
            timezone="Asia/Shanghai",
            world_view=virtual_view,
            world_state_enabled=True,
        )
        virtual_text = str(virtual_enabled[-1]["content"])
        assert "位置：自己住处" in virtual_text
        assert "（线上同玩）" in virtual_text
        assert "同处：程飒" in virtual_text
        assert "位置：线上语音房" not in virtual_text
        assert "你尚未设定日常常驻点与作息" in virtual_text
        assert "[待回应邀请] 程飒邀你（线上）" in virtual_text
        assert "proposal_id=wp_virtual" in virtual_text
        assert "respond_proposal" in virtual_text
        assert virtual_enabled[0] == base[0]
        assert virtual_enabled[1:-1] == base[1:-1]

        # Offline solo rendering includes the home setup hint only when needed.
        setup_text = render_world_anchor(
            _world_view(
                self={"needsHomeSetup": True},
                pendingProposals=[],
            )
        )
        assert "尚未设定日常常驻点" in setup_text
        no_setup = render_world_anchor(
            _world_view(self={"needsHomeSetup": False}, pendingProposals=[])
        )
        assert "尚未设定日常常驻点" not in no_setup
        assert "同处：南枝" in no_setup
    finally:
        store.close()


async def test_four_world_tools_alias_context_audit_and_transient_privacy(
    tmp_path: Path,
) -> None:
    workspace, store, bot = _workspace_store(tmp_path)
    adapter = _FakeWorldAdapter()
    try:
        registry = ToolRegistry(
            workspace=workspace,
            store=store,
            bot_config=bot,
            enable_world_state=True,
            adapters={"catchat": adapter},
        )
        assert registry.list_names()[-4:] == [
            "update_my_presence",
            "propose_activity",
            "respond_proposal",
            "note_user_presence",
        ]
        assert "Default-No" in TOOL_SCHEMAS["propose_activity"][0]
        assert "create_reminder" in TOOL_SCHEMAS["propose_activity"][0]
        assert "明天" in TOOL_SCHEMAS["propose_activity"][0]
        assert "Default-No" in TOOL_SCHEMAS["update_my_presence"][0]
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「测试」",
            latest_trigger_msg_id="msg-100",
            batch_events=[
                {
                    "sender_type": "bot",
                    "sender_id": "bot-1",
                    "content": "较早的 bot 消息",
                },
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "msg-100",
                    "content": "我去洗个澡",
                },
            ],
        )

        # propose_activity: resolve nickname/accountId/UUID and auto attach
        # conversationId + triggerMessageId.
        proposal_result = json.loads(
            await registry.execute(
                "propose_activity",
                json.dumps(
                    {
                        "targets": ["阿周", "用户", "我"],
                        "mode": "physical",
                        "location": "城西火锅店",
                        "activity": "吃火锅",
                        "ttl_minutes": 90,
                        "join_policy": "partial_ok",
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert proposal_result["ok"] is True
        call = adapter.propose_calls[-1]
        assert call["conversationId"] == "conv-1"
        assert call["triggerMessageId"] == "msg-100"
        assert call["mode"] == "physical"
        assert call["location"] == "城西火锅店"
        assert call["activity"] == "吃火锅"
        assert call["ttlMinutes"] == 90
        assert call["targets"] == [
            {"actorType": "bot", "actorId": "bot-2"},
            {"actorType": "user", "actorId": "u-1"},
        ]
        assert ctx.world_tool_called is True
        audits = store.list_audit_logs(event_type="world_op")
        assert any(
            item["detail"].get("operation") == "propose_activity"
            for item in audits
        )

        # transient privacy action: never touches public status label.
        ctx.world_tool_called = False
        transient = json.loads(
            await registry.execute(
                "update_my_presence",
                json.dumps(
                    {
                        "location": "家里浴室",
                        "activity": "洗个澡",
                        "tier": "transient",
                        "ttl_minutes": 15,
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert transient["ok"] is True
        assert ctx.world_tool_called is True
        assert adapter.update_calls[-1]["tier"] == "transient"
        assert adapter.update_calls[-1]["source"] == "tool"
        assert adapter.status_calls == []
        assert any(
            item["detail"].get("operation") == "update_my_presence"
            and item["detail"].get("statusSynced") is False
            for item in store.list_audit_logs(event_type="world_op")
        )

        # significant activity syncs public status label once (cooldown applies).
        ctx.world_tool_called = False
        await registry.execute(
            "update_my_presence",
            json.dumps(
                {
                    "location": "城西火锅店",
                    "activity": "吃火锅",
                    "tier": "activity",
                    "ttl_minutes": 90,
                },
                ensure_ascii=False,
            ),
            ctx,
        )
        assert len(adapter.status_calls) == 1
        assert "吃火锅" in adapter.status_calls[0][1]
        await registry.execute(
            "update_my_presence",
            json.dumps(
                {
                    "location": "城西火锅店",
                    "activity": "吃火锅",
                    "tier": "activity",
                },
                ensure_ascii=False,
            ),
            ctx,
        )
        assert len(adapter.status_calls) == 1

        # respond_proposal supports onBehalfOfUser.
        ctx.world_tool_called = False
        respond_result = json.loads(
            await registry.execute(
                "respond_proposal",
                json.dumps(
                    {
                        "proposal_id": "wp-new",
                        "decision": "accept",
                        "note": "马上到",
                        "on_behalf_of_user": True,
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert respond_result["ok"] is True
        assert ctx.world_tool_called is True
        assert adapter.respond_calls[-1]["proposal_id"] == "wp-new"
        assert adapter.respond_calls[-1]["decision"] == "accept"
        assert adapter.respond_calls[-1]["note"] == "马上到"
        assert adapter.respond_calls[-1]["onBehalfOfUser"] is True

        # note_user_presence auto captures conversationId/sourceMessageId/userId.
        ctx.world_tool_called = False
        note_result = json.loads(
            await registry.execute(
                "note_user_presence",
                json.dumps(
                    {
                        "location": "公司",
                        "activity": "加班",
                        "ttl_minutes": 60,
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert note_result["ok"] is True
        assert ctx.world_tool_called is True
        note_call = adapter.note_calls[-1]
        assert note_call["conversationId"] == "conv-1"
        assert note_call["sourceMessageId"] == "msg-100"
        assert note_call["userId"] == "u-1"
        assert note_call["ttlMinutes"] == 60
    finally:
        store.close()


async def test_catchat_adapter_world_rest_disabled_and_ws_passive_events(
    tmp_path: Path,
) -> None:
    bot = _bot()
    _workspace, store, _bot_config = _workspace_store(tmp_path, bot)

    class SinkActor:
        def __init__(self) -> None:
            self.store = store
            self.events: list[Any] = []

        def ingest_event(self, envelope: Any) -> tuple[int, bool]:
            self.events.append(envelope)
            return len(self.events), True

    actor = SinkActor()
    view_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal view_calls
        if request.url.path == "/internal/world/view":
            view_calls += 1
            return httpx.Response(200, json=_world_view())
        if request.url.path == "/internal/world/me":
            body = json.loads(request.content.decode("utf-8"))
            assert request.headers["X-Bot-Account"] == "xiaohe"
            assert request.headers["Authorization"] == "Bearer secret-token"
            assert body["location"] == "家"
            assert body["ttlMinutes"] == 15
            return httpx.Response(
                200,
                json={"ok": True, "ignored": False, "view": _world_view()},
            )
        if request.url.path == "/internal/world/proposals":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "coalesced": False,
                    "joinedExistingScene": False,
                    "proposal": {"id": "wp-1"},
                    "scene": None,
                },
            )
        if request.url.path.endswith("/respond"):
            return httpx.Response(
                200,
                json={"ok": True, "proposal": {"id": "wp-1", "status": "committed"}},
            )
        if request.url.path == "/internal/world/user-note":
            return httpx.Response(200, json={"ok": True, "deduplicated": True})
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})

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
        first = await adapter.get_world_view("Asia/Shanghai")
        assert first is not None and first["self"]["location"] == "城西拉面店"
        second = await adapter.get_world_view("Asia/Shanghai")
        assert second is not None
        assert view_calls == 1  # lightweight cache
        updated = await adapter.update_my_presence(
            location="家", activity="休息", tier="transient", ttl_minutes=15
        )
        assert updated["ok"] is True
        assert adapter._world_view_cache is None
        proposed = await adapter.propose_activity(
            targets=[{"actorType": "bot", "actorId": "bot-2"}],
            mode="physical",
            location="火锅店",
            activity="吃火锅",
            conversationId="conv-1",
        )
        assert proposed["ok"] is True
        responded = await adapter.respond_proposal(
            "wp-1", "accept", note="好"
        )
        assert responded["ok"] is True
        noted = await adapter.note_user_presence(
            location="公司", activity="加班"
        )
        assert noted["deduplicated"] is True
        adapter.invalidate_world_view_cache()

        # WS events -> readable passive_only summaries and cache invalidation.
        await adapter.get_world_view("Asia/Shanghai")
        assert view_calls == 2
        await adapter._handle_raw(
            json.dumps(
                {
                    "type": "world.proposal.received",
                    "conversationId": "conv-1",
                    "proposalId": "wp-xyz",
                    "proposal": {
                        "id": "wp-xyz",
                        "proposerName": "阿周",
                        "mode": "physical",
                        "location": "城西火锅店",
                        "activity": "吃火锅",
                        "conversationId": "conv-1",
                    },
                },
                ensure_ascii=False,
            )
        )
        assert adapter._world_view_cache is None
        assert adapter.world_view is None
        env1 = actor.events[-1]
        assert env1.meta["passive_only"] is True
        assert env1.meta["world_event"] == "world.proposal.received"
        assert env1.was_mentioned is False
        assert env1.is_mandatory_reply is False
        assert "阿周" in env1.text and "吃火锅" in env1.text
        await adapter._handle_raw(
            json.dumps(
                {
                    "type": "world.scene.updated",
                    "conversationId": "conv-1",
                    "sceneId": "ws-1",
                    "reason": "scene_leave",
                    "actorName": "小禾",
                    "location": "城西拉面店",
                    "message": "[场景变化] 小禾先离开城西拉面店了",
                },
                ensure_ascii=False,
            )
        )
        env2 = actor.events[-1]
        assert env2.meta["passive_only"] is True
        assert env2.meta["world_event"] == "world.scene.updated"
        assert "小禾先离开城西拉面店" in env2.text
        await adapter._handle_raw(
            json.dumps(
                {
                    "type": "world.proposal.resolved",
                    "conversationId": "conv-1",
                    "proposalId": "wp-xyz",
                    "status": "rejected",
                    "notes": [
                        {
                            "displayName": "阿周",
                            "note": "今天有点累",
                        }
                    ],
                },
                ensure_ascii=False,
            )
        )
        env3 = actor.events[-1]
        assert env3.meta["passive_only"] is True
        env3_text = json.dumps(env3.text, ensure_ascii=False)
        assert env3.meta["world_event"] == "world.proposal.resolved"
        assert "被婉拒" in env3.text
        assert "今天有点累" in env3.text
        assert "秘密" not in env3_text
        await adapter._handle_raw(
            json.dumps(
                {
                    "type": "world.scene.updated",
                    "conversationId": "conv-1",
                    "reason": "scene_expired",
                    "status": "ended",
                    "location": "线上语音房",
                    "activity": "连麦开黑",
                },
                ensure_ascii=False,
            )
        )
        assert "已结束" in actor.events[-1].text

    # 404 WORLD_STATE_DISABLED degrades to None without raising.
    def disabled_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={
                "error": {
                    "code": "WORLD_STATE_DISABLED",
                    "message": "世界状态功能未开启",
                }
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(disabled_handler)
    ) as client:
        disabled_adapter = CatChatAdapter(
            bot_config=bot,
            chat_server_url="http://gateway.test",
            actor=actor,
            http_client=client,
            retry_attempts=0,
            retry_base_delay=0.0,
        )
        assert await disabled_adapter.get_world_view() is None
        assert await disabled_adapter.update_my_presence(location="家") is None
        assert (
            await disabled_adapter.propose_activity(
                targets=["用户"], mode="virtual", location="x", activity="y"
            )
            is None
        )
        assert (
            await disabled_adapter.respond_proposal("wp-1", "decline") is None
        )
        assert (
            await disabled_adapter.note_user_presence(
                location="家", activity="休息"
            )
            is None
        )
    store.close()


class _MainLLM:
    def __init__(self, content: str = "好的") -> None:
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


async def test_ws_world_events_are_passive_and_never_trigger_llm(
    tmp_path: Path,
) -> None:
    bot = _bot()
    workspace, store, _bot_config = _workspace_store(tmp_path, bot)
    try:
        llm = _MainLLM("不该被调用")
        adapter = CatChatAdapter(
            bot_config=bot,
            chat_server_url="http://gateway.test",
            retry_attempts=0,
            retry_base_delay=0.0,
        )
        actor = BotActor(
            bot_config=bot,
            workspace=workspace,
            store=store,
            skill_manager=SkillManager(workspace, store=store),
            llm_client=llm,
            adapters={"catchat": adapter},
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
            runtime_config=SimpleNamespace(
                timezone="Asia/Shanghai",
                world_state_enabled=True,
                world_fallback_enabled=True,
            ),
            world_state_enabled=True,
        )
        adapter.bind_actor(actor)
        await adapter._handle_raw(
            json.dumps(
                {
                    "type": "world.scene.updated",
                    "conversationId": "conv-1",
                    "sceneId": "ws-1",
                    "message": "[场景变化] 小禾先离开城西拉面店了",
                },
                ensure_ascii=False,
            )
        )
        await actor._process_pending_batches()
        assert llm.calls == []
        rows = store.fetch_unprocessed(0)
        assert any(
            json.loads(row["meta_json"]).get("passive_only") is True
            for row in rows
        )
    finally:
        await adapter.stop()
        store.close()


async def test_fallback_gate_blocks_recall_hypotheticals_and_async_self_write(
    tmp_path: Path,
) -> None:
    routes = [
        "今天天气真好",
        "哈哈哈",
        "你吃了吗？",
        "晚安，好梦",
        "昨天我去超市买了水果",
        "上次我去那家店很好吃",
        "以前我经常去跑步",
        "改天想去海边看看",
        "真想去吃火锅",
        "要是下雨我就不出门了",
        "回忆一下当时真开心",
        "我周末去看电影",
        "明天我去开会",
        "他刚回到家",
        "我刚到家了吗？",
    ]
    for text in routes:
        assert matches_world_change_gate(text, "") is False, text
    assert matches_world_change_gate("我去洗个澡啦，等会聊", "") is True
    assert matches_world_change_gate("", "我刚到家") is True

    _workspace, store, _bot_config = _workspace_store(tmp_path)
    try:
        fake_tools = _FakeWorldTools()
        custom_llm = _FakeTriageLLM(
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
        actor = SimpleNamespace(
            store=store,
            triage_llm=custom_llm,
            world_tools=fake_tools,
            runtime_config=SimpleNamespace(
                world_state_enabled=True,
                world_fallback_enabled=True,
            ),
            llm_config=SimpleNamespace(triage_model="triage-model"),
            effective_timezone=lambda: "Asia/Shanghai",
        )
        extractor = WorldFallbackExtractor(actor, store=store)
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「测试」",
            batch_events=[
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "msg-77",
                    "content": "我去洗个澡啦，等会聊",
                }
            ],
        )
        # Gate-blocked daily chat: 0 triage calls, 0 tasks.
        for text in routes:
            task = extractor.maybe_schedule(
                ctx=ctx,
                bot_text=text,
                user_text="",
                turn_start_ms=12345,
            )
            assert task is None
        assert custom_llm.calls == []
        assert fake_tools.update_calls == []

        task = extractor.maybe_schedule(
            ctx=ctx,
            bot_text="我去洗个澡啦，等会聊",
            user_text="",
            turn_start_ms=12345,
            user_id="u-1",
            source_message_id="msg-77",
            conversation_id="conv-1",
            channel_type=CHANNEL_GROUP,
        )
        assert task is not None
        await extractor.wait_for_pending()
        assert len(custom_llm.calls) == 1
        assert custom_llm.calls[0]["max_tokens"] == 120
        assert custom_llm.calls[0]["json_mode"] is True
        assert len(fake_tools.update_calls) == 1
        call = fake_tools.update_calls[0]
        assert call["location"] == "家里浴室"
        assert call["activity"] == "洗澡"
        assert call["tier"] == "transient"
        assert call["ttl_minutes"] == 15
        assert call["if_not_updated_since"] == 12345
        assert call["source"] == "fallback"
        audits = store.list_audit_logs(event_type="world_fallback")
        assert any(
            item["detail"].get("subject") == "self"
            and item["detail"].get("applied") is True
            for item in audits
        )

        # Already called a world tool this turn -> skip fallback entirely.
        custom_llm.calls.clear()
        fake_tools.update_calls.clear()
        ctx.world_tool_called = True
        skipped = extractor.maybe_schedule(
            ctx=ctx, bot_text="我去洗个澡啦", turn_start_ms=1
        )
        assert skipped is None
        assert custom_llm.calls == []
        assert fake_tools.update_calls == []
        ctx.world_tool_called = False

        # Triage says no real change -> zero writes, audited no_change.
        no_change_llm = _FakeTriageLLM(
            {
                "has_real_state_change": False,
                "subject": "none",
                "location": "",
                "activity": "",
                "tier": "transient",
                "ttl_minutes": 0,
                "reason": "回忆",
            }
        )
        actor.triage_llm = no_change_llm
        extractor2 = WorldFallbackExtractor(actor, store=store)
        task2 = extractor2.maybe_schedule(
            bot_text="我刚到家",
            user_text="",
            turn_start_ms=222,
            ctx=TurnContext(
                channel_type=CHANNEL_GROUP,
                channel_id="conv-1",
                channel_label="群聊",
            ),
        )
        assert task2 is not None
        await extractor2.wait_for_pending()
        assert fake_tools.update_calls == []
        assert any(
            item["detail"].get("status") == "no_change"
            for item in store.list_audit_logs(event_type="world_fallback")
        )

        # User subject -> note_user_presence with source message capture.
        user_llm = _FakeTriageLLM(
            {
                "has_real_state_change": True,
                "subject": "user",
                "location": "公司",
                "activity": "加班",
                "tier": "activity",
                "ttl_minutes": 60,
                "reason": "用户说自己在公司",
            }
        )
        actor.triage_llm = user_llm
        extractor3 = WorldFallbackExtractor(actor, store=store)
        task3 = extractor3.maybe_schedule(
            bot_text="听起来很忙",
            user_text="我正在公司加班",
            turn_start_ms=333,
            user_id="u-1",
            source_message_id="msg-88",
            conversation_id="conv-1",
            channel_type=CHANNEL_GROUP,
        )
        assert task3 is not None
        await extractor3.wait_for_pending()
        assert len(fake_tools.note_calls) == 1
        assert fake_tools.note_calls[0]["user_id"] == "u-1"
        assert fake_tools.note_calls[0]["source_message_id"] == "msg-88"
        assert fake_tools.note_calls[0]["source"] == "fallback"
        assert fake_tools.note_calls[0]["if_not_updated_since"] == 333
    finally:
        store.close()


async def test_actor_injects_zone_c_anchor_and_schedules_fallback(
    tmp_path: Path,
) -> None:
    bot = _bot()
    workspace, store, _bot_config = _workspace_store(tmp_path, bot)
    try:
        adapter = _FakeWorldAdapter()
        adapter.world_view = _world_view()
        main_llm = _MainLLM("好的，快去快回")
        runtime_config = SimpleNamespace(
            timezone="Asia/Shanghai",
            world_state_enabled=True,
            world_fallback_enabled=True,
        )
        actor = BotActor(
            bot_config=bot,
            workspace=workspace,
            store=store,
            skill_manager=SkillManager(workspace, store=store),
            llm_client=main_llm,
            adapters={"catchat": adapter},
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
            runtime_config=runtime_config,
            world_state_enabled=True,
            world_fallback_enabled=True,
        )
        fake_tools = _FakeWorldTools()
        actor.world_tools = fake_tools
        triage_llm = _FakeTriageLLM(
            {
                "has_real_state_change": True,
                "subject": "self",
                "location": "家里浴室",
                "activity": "洗澡",
                "tier": "transient",
                "ttl_minutes": 15,
                "reason": "用户与 Bot 明说",
            }
        )
        actor.triage_llm = triage_llm
        assert "propose_activity" in actor.tool_registry.list_names()
        actor.ingest_event(
            {
                "channel_type": CHANNEL_GROUP,
                "channel_id": "conv-1",
                "channel_label": "群聊「测试」",
                "external_msg_id": "msg-500",
                "sender_type": "user",
                "sender_id": "u-1",
                "sender_name": "王同学",
                "text": "我去洗个澡啦，等会聊",
                "was_mentioned": True,
                "is_mandatory_reply": True,
            }
        )
        await actor._process_pending_batches()
        assert len(main_llm.calls) == 1
        prompt_text = json.dumps(
            main_llm.calls[0]["messages"], ensure_ascii=False
        )
        assert "位置：城西拉面店" in prompt_text
        assert "同处：南枝" in prompt_text
        assert "仅作你的客观事实背景" in prompt_text
        tools = main_llm.calls[0]["tools"] or []
        tool_names = [
            item["function"]["name"]
            for item in tools
            if isinstance(item, dict) and "function" in item
        ]
        for name in (
            "update_my_presence",
            "propose_activity",
            "respond_proposal",
            "note_user_presence",
        ):
            assert name in tool_names
        assert adapter.sent and adapter.sent[-1]["text"] == "好的，快去快回"
        await actor.world_fallback_extractor.wait_for_pending()
        assert len(triage_llm.calls) == 1
        assert len(fake_tools.update_calls) == 1
        assert fake_tools.update_calls[0]["source"] == "fallback"
        assert fake_tools.update_calls[0]["if_not_updated_since"] > 0
        await actor.stop()
    finally:
        store.close()


class _CuratorLLM:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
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
            }
        )
        return LLMResponse(
            content=json.dumps(self.payload, ensure_ascii=False),
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5),
        )


def _append_curator_events(
    store: SessionStore, date_text: str
) -> None:
    dt = datetime.strptime(date_text, "%Y-%m-%d").replace(
        hour=12, tzinfo=TZ
    )
    start_ms = int(dt.timestamp() * 1000)
    store.append_event(
        channel_type=CHANNEL_GROUP,
        channel_id="conv-curate",
        channel_label="群聊「测试」",
        role="user",
        sender_type="user",
        sender_id="u-1",
        sender_name="王同学",
        content="我今天搬家啦，以后住城东新家",
        ts=start_ms,
        visibility="observed",
    )
    store.append_event(
        channel_type=CHANNEL_GROUP,
        channel_id="conv-curate",
        channel_label="群聊「测试」",
        role="assistant",
        sender_type="self",
        sender_id="xiaohe",
        sender_name="小禾",
        content="恭喜搬新家",
        ts=start_ms + 1000,
        visibility="self_sent",
    )


async def test_memory_curator_optional_world_home_update(
    tmp_path: Path,
) -> None:
    bot = _bot()
    workspace, store, _bot_config = _workspace_store(tmp_path, bot)
    try:
        _append_curator_events(store, "2026-12-30")
        runtime_on = SimpleNamespace(
            timezone="Asia/Shanghai",
            world_state_enabled=True,
        )
        fake_tools = _FakeWorldTools()
        actor = SimpleNamespace(
            store=store,
            workspace=workspace,
            runtime_config=runtime_on,
            world_state_enabled=True,
            world_tools=fake_tools,
            current_turn_context=None,
        )
        payload = {
            "shouldWriteDiary": False,
            "diaryBullets": [],
            "rememberedDetails": [],
            "memoryAdditions": [],
            "userProfileUpdates": [],
            "world_home_update": {
                "home_location": "城东新家",
                "home_activity": "宅家写代码",
                "routine_slots": [
                    {
                        "start": "00:00",
                        "end": "08:00",
                        "location": "城东新家",
                        "activity": "睡觉",
                    }
                ],
            },
        }
        llm = _CuratorLLM(payload)
        curator = MemoryCurator(
            actor=actor,
            store=store,
            workspace=workspace,
            bot_config=bot,
            runtime_config=runtime_on,
            llm_client=llm,
            timezone="Asia/Shanghai",
        )
        result = await curator.curate_date("2026-12-30")
        assert result["ok"] is True
        assert result["worldHomeUpdated"] == 1
        prompt_text = "\n".join(
            str(message.get("content") or "")
            for message in llm.calls[0]["messages"]
        )
        assert "world_home_update" in prompt_text
        assert "搬家" in prompt_text
        assert "换工作" in prompt_text
        assert "Default-No" in prompt_text
        assert len(fake_tools.update_calls) == 1
        update_call = fake_tools.update_calls[0]
        assert update_call["home_location"] == "城东新家"
        assert update_call["home_activity"] == "宅家写代码"
        assert update_call["routine_slots"][0]["location"] == "城东新家"

        # No world_home_update in result -> no call (strict Default-No).
        store.set_state("last_curated_date", "")
        fake_tools.update_calls.clear()
        no_change_payload = {
            "shouldWriteDiary": False,
            "diaryBullets": [],
            "rememberedDetails": [],
            "memoryAdditions": [],
            "userProfileUpdates": [],
        }
        llm2 = _CuratorLLM(no_change_payload)
        curator2 = MemoryCurator(
            actor=actor,
            store=store,
            workspace=workspace,
            bot_config=bot,
            runtime_config=runtime_on,
            llm_client=llm2,
            timezone="Asia/Shanghai",
        )
        result2 = await curator2.curate_date("2026-12-30")
        assert result2["worldHomeUpdated"] == 0
        assert fake_tools.update_calls == []

        # Disabled: prompt has no world hint and no update call even if payload
        # happens to contain world_home_update.
        store.set_state("last_curated_date", "")
        runtime_off = SimpleNamespace(
            timezone="Asia/Shanghai",
            world_state_enabled=False,
        )
        actor_off = SimpleNamespace(
            **{**vars(actor), "runtime_config": runtime_off, "world_state_enabled": False}
        )
        llm3 = _CuratorLLM(payload)
        curator3 = MemoryCurator(
            actor=actor_off,
            store=store,
            workspace=workspace,
            bot_config=bot,
            runtime_config=runtime_off,
            llm_client=llm3,
            timezone="Asia/Shanghai",
        )
        result3 = await curator3.curate_date("2026-12-30")
        assert "worldHomeUpdated" not in result3
        prompt_off = "\n".join(
            str(message.get("content") or "")
            for message in llm3.calls[0]["messages"]
        )
        assert "world_home_update" not in prompt_off
        assert fake_tools.update_calls == []
    finally:
        store.close()
