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
    assert default_cfg.world_fallback_enabled is False
    explicit_env = RuntimeConfig.from_yaml(
        yaml_path,
        env={"CATCHAT_WORLD_FALLBACK_ENABLED": "true"},
    )
    assert explicit_env.world_fallback_enabled is True
    yaml_path.write_text(
        "runtime:\n  world_fallback_enabled: true\nbots: []\n",
        encoding="utf-8",
    )
    explicit_yaml = RuntimeConfig.from_yaml(yaml_path, env={})
    assert explicit_yaml.world_fallback_enabled is True
    assert RuntimeConfig().world_fallback_enabled is False
    monkeypatch.setenv("CATCHAT_WORLD_STATE_ENABLED", "yes")
    assert RuntimeConfig().world_state_enabled is True


def test_group_turn_directive_marks_ordinary_group_not_physical_scene() -> None:
    base = {
        "channel_type": CHANNEL_GROUP,
        "channel_label": "群聊「浩哥哥后宫」",
        "trigger": "mandatory",
        "mandatory_reply": True,
        "social_context": {},
    }
    ordinary = BotActor._render_turn_directive(
        **base,
        latest_meta={"conversation_kind": "normal"},
        world_state_enabled=True,
    )
    assert "[普通群聊]" in ordinary
    assert "scene_action" in ordinary
    assert "update_my_presence" in ordinary

    world = BotActor._render_turn_directive(
        **base,
        latest_meta={"conversation_kind": "world"},
        world_state_enabled=True,
    )
    assert "[现场临时群]" in world
    assert "[普通群聊]" not in world

    disabled = BotActor._render_turn_directive(
        **base,
        latest_meta={"conversation_kind": "normal"},
        world_state_enabled=False,
    )
    assert "[普通群聊]" not in disabled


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
            world_state_enabled=False,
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


def test_zone_a_and_zone_b_byte_identical_and_world_block_rendering(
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
        now = 1_800_000_000_000
        dual_view = {
            "enabled": True,
            "nowMs": now,
            "self": {
                "actorType": "bot",
                "actorId": "b-1",
                "displayName": "苏禾",
                "location": "城西咖啡馆",
                "activity": "喝咖啡",
                "personalLocation": "城西咖啡馆",
                "personalActivity": "喝咖啡",
                "tier": "activity",
                "confidence": "authoritative",
                "homeLocation": "城南老小区单间",
                "homeActivity": "宅家",
                "routineSlots": [],
                "needsHomeSetup": False,
                "lastTransitionNote": "15分钟前从家里出发",
                "updatedAt": now,
                "expiresAt": now + 3_600_000,
            },
            "physicalScene": {
                "id": "ws-phys",
                "mode": "physical",
                "location": "城西咖啡馆",
                "activity": "喝咖啡",
                "tier": "activity",
                "version": 2,
                "createdAt": now,
                "expiresAt": now + 3_600_000,
                "companions": [
                    {
                        "actorType": "bot",
                        "actorId": "b-2",
                        "displayName": "南枝",
                    }
                ],
            },
            "virtualScene": {
                "id": "ws-virt",
                "mode": "virtual",
                "location": "线上语音房",
                "activity": "连麦",
                "tier": "activity",
                "version": 2,
                "createdAt": now,
                "expiresAt": now + 3_600_000,
                "companions": [
                    {
                        "actorType": "bot",
                        "actorId": "b-2",
                        "displayName": "南枝",
                    },
                    {
                        "actorType": "bot",
                        "actorId": "b-3",
                        "displayName": "程飒",
                    },
                ],
            },
            "pendingProposals": [
                {
                    "id": "wp_virtual",
                    "proposerName": "程飒",
                    "mode": "virtual",
                    "location": "线上语音房",
                    "activity": "连麦打游戏",
                }
            ],
        }
        dual_view["scene"] = dual_view["physicalScene"]
        base = PromptBuilder.build_messages(
            store,
            batch,
            turn_directive="channel=群聊 | trigger=mandatory",
            now_ms=now,
            timezone="Asia/Shanghai",
            world_state_enabled=False,
        )
        enabled = PromptBuilder.build_messages(
            store,
            batch,
            turn_directive="channel=群聊 | trigger=mandatory",
            now_ms=now,
            timezone="Asia/Shanghai",
            world_view=dual_view,
            recent_notices=["南枝先离开了城西火锅店"],
            world_state_enabled=True,
        )
        # Zone A and Zone B (all messages except last Zone C) byte-identical.
        assert base[:-1] == enabled[:-1]
        assert base[0] == enabled[0]
        assert enabled[0]["content"] == zone_a
        base_text = str(base[-1]["content"])
        enabled_text = str(enabled[-1]["content"])
        assert "<world>" not in base_text
        assert "此刻个人状态" not in base_text
        assert "<world>" in enabled_text
        assert "</world>" in enabled_text
        assert (
            "你在城西咖啡馆和南枝喝咖啡；同时正和南枝、程飒线上连麦。"
            in enabled_text
        )
        assert "最近变化：15分钟前从家里出发。" in enabled_text
        assert "最近的变化：南枝先离开了城西火锅店。" in enabled_text
        assert "[待回应邀请] 程飒邀你（线上）" in enabled_text
        assert "proposal_id=wp_virtual" in enabled_text
        assert "respond_proposal" in enabled_text
        anti = (
            "以上是你的当前生活背景，仅在话题相关时自然使用，"
            "平时无需复述，也不要据此编造未发生过的经历。"
        )
        assert anti in enabled_text
        assert "要离开当前地点或现场时" in enabled_text
        # Turn directive still present in Zone C alongside the world block.
        assert "<turn_directive>" in enabled_text

        # Independent transient action sentence with return context.
        transient_view = {
            "nowMs": now,
            "self": {
                "location": "接电话",
                "activity": "接电话",
                "personalLocation": "自己家",
                "personalActivity": "休息",
                "tier": "transient",
                "needsHomeSetup": False,
                "updatedAt": now,
                "lastTransitionNote": "",
            },
            "physicalScene": {
                "id": "ws-hotpot",
                "mode": "physical",
                "location": "城西火锅店",
                "activity": "吃火锅",
                "companions": [
                    {"actorType": "bot", "actorId": "b-2", "displayName": "南枝"}
                ],
            },
            "virtualScene": None,
            "pendingProposals": [],
        }
        transient_text = render_world_anchor(
            transient_view, None, now
        )
        assert (
            "你正在接电话（暂离，稍后回到城西火锅店和南枝吃火锅）。"
            in transient_text
        )
        assert transient_text.startswith("<world>")
        assert transient_text.endswith("</world>")
        assert anti in transient_text

        # Virtual-only view preserves personal physical location, companion /
        # pending proposal rendering and home setup hint.
        virtual_scene = {
            "id": "ws-virt-only",
            "mode": "virtual",
            "location": "线上语音房",
            "activity": "连麦打游戏",
            "companions": [
                {
                    "actorType": "bot",
                    "actorId": "b-3",
                    "displayName": "程飒",
                }
            ],
        }
        virtual_view = _world_view(
            self={
                "location": "自己住处",
                "personalLocation": "自己住处",
                "activity": "连麦打游戏",
                "needsHomeSetup": True,
                "updatedAt": now,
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
        virtual_view["physicalScene"] = None
        virtual_view["virtualScene"] = virtual_scene
        virtual_view["scene"] = virtual_scene
        virtual_text = render_world_anchor(virtual_view, None, now)
        assert "你在自己住处，正和程飒线上连麦打游戏。" in virtual_text
        assert "位置：线上语音房" not in virtual_text
        assert "你尚未设定日常常驻点与作息" in virtual_text
        assert "[待回应邀请] 程飒邀你（线上）" in virtual_text
        assert "proposal_id=wp_virtual" in virtual_text
        assert "respond_proposal" in virtual_text

        # Empty/unknown view omits the entire world block.
        empty_view = {
            "enabled": True,
            "nowMs": now,
            "self": {
                "location": "unknown",
                "activity": "unknown",
                "personalLocation": "unknown",
                "personalActivity": "unknown",
                "tier": "unknown",
                "needsHomeSetup": False,
                "updatedAt": now,
                "lastTransitionNote": "",
            },
            "physicalScene": None,
            "virtualScene": None,
            "scene": None,
            "pendingProposals": [],
        }
        assert render_world_anchor(empty_view, None, now) == ""
        empty_messages = PromptBuilder.build_messages(
            store,
            batch,
            turn_directive="channel=群聊 | trigger=mandatory",
            now_ms=now,
            timezone="Asia/Shanghai",
            world_view=empty_view,
            world_state_enabled=True,
        )
        assert "<world>" not in str(empty_messages[-1]["content"])
        assert empty_messages[:-1] == base[:-1]

        # A real bot actor whose state expired sees an explicit missing-state
        # reminder instead of a silently empty world block.
        missing_self_view = {
            **empty_view,
            "self": {
                **empty_view["self"],
                "actorId": "b-suhe",
                "displayName": "苏禾",
            },
        }
        missing_text = render_world_anchor(missing_self_view, None, now)
        assert "<world>" in missing_text
        assert "[状态缺失]" in missing_text
        assert "update_my_presence" in missing_text
        assert "普通群聊不是物理现场" in missing_text

        # needsHomeSetup alone is meaningful (light hint block).
        hint_only = {
            **empty_view,
            "self": {**empty_view["self"], "needsHomeSetup": True},
        }
        hint_text = render_world_anchor(hint_only, None, now)
        assert "<world>" in hint_text
        assert "你尚未设定日常常驻点与作息" in hint_text
        assert anti in hint_text

        # lastTransitionNote fades out after 20 minutes.
        fresh_note_view = {
            **empty_view,
            "self": {
                **empty_view["self"],
                "location": "家",
                "activity": "休息",
                "updatedAt": now - 19 * 60 * 1000,
                "lastTransitionNote": "刚才去了城西拉面店，现已回来",
            },
        }
        fresh_note_text = render_world_anchor(fresh_note_view, None, now)
        assert "刚才去了城西拉面店，现已回来" in fresh_note_text
        stale_note_view = {
            **fresh_note_view,
            "self": {
                **fresh_note_view["self"],
                "updatedAt": now - 21 * 60 * 1000,
            },
        }
        stale_note_text = render_world_anchor(stale_note_view, None, now)
        assert "刚才去了城西拉面店，现已回来" not in stale_note_text
        assert "你在家休息。" in stale_note_text

        # Notices support TTL filtering and can be the sole meaningful content.
        assert (
            render_world_anchor(
                empty_view,
                [
                    {
                        "text": "旧提示",
                        "expiresAt": now - 1,
                    }
                ],
                now,
            )
            == ""
        )
        notice_only = render_world_anchor(
            empty_view,
            [
                {
                    "text": "南枝先离开了城西火锅店",
                    "expiresAt": now + 60_000,
                }
            ],
            now,
        )
        assert notice_only.startswith("<world>")
        assert "南枝先离开了城西火锅店" in notice_only
        assert anti in notice_only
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
        update_props = TOOL_SCHEMAS["update_my_presence"][1][
            "properties"
        ]
        assert "tier" not in update_props
        assert "leave_scene" not in update_props
        assert "leave_mode" not in update_props
        assert "eta_seconds" in update_props
        assert {"location", "activity", "movement_state", "destination"}.issubset(
            update_props
        )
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
                    "ts": 1_700_000_000_123,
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
            for item in store.list_audit_logs(event_type="world_op")
        )

        # Significant activity also never auto-syncs the public status label.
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
        assert adapter.status_calls == []
        assert store.list_audit_logs(event_type="status_op") == []
        # leave_mode is forwarded to the adapter/wire payload.
        ctx.world_tool_called = False
        await registry.execute(
            "update_my_presence",
            json.dumps(
                {
                    "leaveScene": True,
                    "leaveMode": "virtual",
                },
                ensure_ascii=False,
            ),
            ctx,
        )
        assert adapter.update_calls[-1]["leaveMode"] == "virtual"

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
        assert note_call["sourceMessageTs"] == 1_700_000_000_123
        assert note_call["userId"] == "u-1"
        assert note_call["ttlMinutes"] == 60
    finally:
        store.close()


async def test_catchat_adapter_world_rest_disabled_and_ws_notices(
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
            if body.get("leaveMode") == "virtual":
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "ignored": False,
                        "leftVirtualSceneId": "ws-virt",
                        "view": _world_view(),
                    },
                )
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
            body = json.loads(request.content.decode("utf-8"))
            assert body["sourceMessageTs"] == 1_700_000_000_456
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
        left = await adapter.update_my_presence(leave_mode="virtual")
        assert left["leftVirtualSceneId"] == "ws-virt"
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
            location="公司",
            activity="加班",
            userId="u-1",
            conversationId="conv-1",
            sourceMessageId="msg-456",
            sourceMessageTs=1_700_000_000_456,
        )
        assert noted["deduplicated"] is True
        adapter.invalidate_world_view_cache()

        # WS events only invalidate cache + append in-memory notices/audit.
        adapter.world_clock = lambda: 1_800_000_000_000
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
        assert actor.events == []
        assert store.count_events() == 0
        assert len(adapter.recent_world_notices) == 1
        notice1 = adapter.recent_world_notices[0]
        assert "阿周" in notice1 and "吃火锅" in notice1
        assert "阿周" in notice1["text"]
        assert notice1["event"] == "world.proposal.received"
        audits = store.list_audit_logs(event_type="world_ws_event")
        assert len(audits) == 1
        assert audits[0]["detail"]["event"] == "world.proposal.received"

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
        assert actor.events == []
        assert len(adapter.recent_world_notices) == 2
        assert "小禾先离开了城西拉面店" in adapter.recent_world_notices[-1]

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
                    "secret": "秘密",
                },
                ensure_ascii=False,
            )
        )
        # Max 2 notices retained; oldest event dropped.
        assert len(adapter.recent_world_notices) == 2
        resolved_notice = adapter.recent_world_notices[-1]
        resolved_text = str(resolved_notice)
        assert "被婉拒" in resolved_text
        assert "今天有点累" in resolved_text
        assert "秘密" not in resolved_text
        assert all("阿周邀你" not in str(item) for item in adapter.recent_world_notices)
        assert actor.events == []
        assert store.count_events() == 0

        consumed = adapter.consume_recent_world_notices()
        assert len(consumed) == 2
        assert adapter.recent_world_notices == []
        assert adapter.consume_recent_world_notices() == []

        # Notices expire after 10 minutes without touching session history.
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
        assert "已结束" in str(adapter.recent_world_notices[-1])
        adapter.world_clock = lambda: 1_800_000_000_000 + 10 * 60 * 1000 + 1
        assert adapter.recent_world_notices == []
        assert adapter.consume_recent_world_notices() == []
        assert actor.events == []
        assert store.count_events() == 0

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


async def test_ws_world_events_refresh_notices_without_history_or_llm(
    tmp_path: Path,
) -> None:
    bot = _bot()
    workspace, store, _bot_config = _workspace_store(tmp_path, bot)
    adapter: CatChatAdapter | None = None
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
            ),
            world_state_enabled=True,
        )
        assert actor.world_fallback_enabled is False
        adapter.bind_actor(actor)
        adapter.world_clock = lambda: 1_800_000_000_000
        adapter._world_view_cache = {"stale": True}
        adapter.world_view = {"stale": True}
        before_events = store.count_events()
        await adapter._handle_raw(
            json.dumps(
                {
                    "type": "world.scene.updated",
                    "conversationId": "conv-1",
                    "sceneId": "ws-1",
                    "reason": "scene_leave",
                    "actorName": "南枝",
                    "location": "城西火锅店",
                    "message": "[场景变化] 南枝先离开城西火锅店了",
                },
                ensure_ascii=False,
            )
        )
        assert adapter._world_view_cache is None
        assert adapter.world_view is None
        assert store.count_events() == before_events
        await actor._process_pending_batches()
        assert llm.calls == []
        assert store.count_events() == before_events
        assert len(adapter.recent_world_notices) == 1
        notice = adapter.recent_world_notices[0]
        assert "南枝" in str(notice)
        assert "离开" in str(notice)
        assert "城西火锅店" in str(notice)
        audits = store.list_audit_logs(event_type="world_ws_event")
        assert any(
            item["detail"].get("event") == "world.scene.updated"
            for item in audits
        )
        first_consume = await actor._consume_world_notices(adapter)
        assert len(first_consume) == 1
        assert "南枝" in str(first_consume[0])
        assert await actor._consume_world_notices(adapter) == []
        assert adapter.recent_world_notices == []
        assert store.count_events() == before_events
    finally:
        if adapter is not None:
            await adapter.stop()
        store.close()


async def test_fallback_default_off_and_explicit_true_still_works(
    tmp_path: Path,
) -> None:
    _workspace, store, _bot_config = _workspace_store(tmp_path)
    try:
        payload = {
            "has_real_state_change": True,
            "subject": "self",
            "location": "家里浴室",
            "activity": "洗澡",
            "tier": "transient",
            "ttl_minutes": 15,
            "reason": "明确说去洗澡",
        }
        default_llm = _FakeTriageLLM(payload)
        default_tools = _FakeWorldTools()
        default_actor = SimpleNamespace(
            store=store,
            triage_llm=default_llm,
            world_tools=default_tools,
            runtime_config=SimpleNamespace(world_state_enabled=True),
            llm_config=SimpleNamespace(triage_model="triage-model"),
            effective_timezone=lambda: "Asia/Shanghai",
        )
        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「测试」",
            batch_events=[
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "msg-88",
                    "content": "我去洗个澡啦，等会聊",
                }
            ],
        )
        default_extractor = WorldFallbackExtractor(
            default_actor, store=store
        )
        assert default_extractor.fallback_enabled is False
        assert (
            default_extractor.maybe_schedule(
                ctx=ctx,
                bot_text="我去洗个澡啦，等会聊",
                turn_start_ms=12345,
                user_id="u-1",
                source_message_id="msg-88",
                conversation_id="conv-1",
                channel_type=CHANNEL_GROUP,
            )
            is None
        )
        assert default_llm.calls == []
        assert default_tools.update_calls == []

        explicit_llm = _FakeTriageLLM(payload)
        explicit_tools = _FakeWorldTools()
        explicit_actor = SimpleNamespace(
            store=store,
            triage_llm=explicit_llm,
            world_tools=explicit_tools,
            runtime_config=SimpleNamespace(
                world_state_enabled=True,
                world_fallback_enabled=True,
            ),
            llm_config=SimpleNamespace(triage_model="triage-model"),
            effective_timezone=lambda: "Asia/Shanghai",
        )
        explicit_extractor = WorldFallbackExtractor(
            explicit_actor, store=store
        )
        assert explicit_extractor.fallback_enabled is True
        task = explicit_extractor.maybe_schedule(
            ctx=ctx,
            bot_text="我去洗个澡啦，等会聊",
            turn_start_ms=12345,
            user_id="u-1",
            source_message_id="msg-88",
            conversation_id="conv-1",
            channel_type=CHANNEL_GROUP,
        )
        assert task is not None
        await explicit_extractor.wait_for_pending()
        assert len(explicit_llm.calls) == 1
        assert len(explicit_tools.update_calls) == 1
        assert explicit_tools.update_calls[0]["source"] == "fallback"
    finally:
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
    from agent_runtime.world_fallback import matches_user_presence_gate

    for text in (
        "你在家干什么呢？",
        "@苏禾 你在楼梯间看到什么了？",
        "我在想晚饭吃什么",
        "我在看电影",
        "我去洗个澡啦，等会聊",
        "昨天我到公司了",
    ):
        assert matches_user_presence_gate(text) is False, text
    assert matches_user_presence_gate("我到 301 实验室了") is True
    assert matches_user_presence_gate("我在公司加班") is True
    assert matches_user_presence_gate("我正要去超市") is True
    assert matches_user_presence_gate("刚到家") is True
    for text in (
        "我在会客厅",
        "@苏禾 我在会客厅",
        "对了我在会客厅等你",
        "来会客厅找我",
        "萌，来会客厅找我吧",
        "到会客厅等我",
    ):
        assert matches_user_presence_gate(text) is True, text
    for text in ("来会客厅吧", "我在会上", "我来杯咖啡", "@苏禾 你在会客厅干嘛？"):
        assert matches_user_presence_gate(text) is False, text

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
        assert custom_llm.calls[0]["max_tokens"] == 1536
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
        adapter.recent_world_notices = [
            {"text": "南枝先离开了城西火锅店"}
        ]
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
        assert "<world>" in prompt_text
        assert "你在城西拉面店和南枝吃拉面。" in prompt_text
        assert "南枝先离开了城西火锅店" in prompt_text
        assert (
            "以上是你的当前生活背景，仅在话题相关时自然使用"
            in prompt_text
        )
        assert adapter.recent_world_notices == []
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


# ---------------------------------------------------------------------------
# Step A2: Runtime encounter greetings, Zone C nearby/en-route, tool upgrades
# ---------------------------------------------------------------------------
def _step_a2_session_events(store: SessionStore) -> list[dict[str, Any]]:
    epoch = store.get_current_epoch()
    epoch_id = int(epoch["epoch_id"]) if epoch else 0
    return [dict(event) for event in store.list_epoch_events(epoch_id, None)]


def _step_a2_session_event_meta(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("meta")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return {}
    try:
        parsed = json.loads(event.get("meta_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


async def test_step_a2_world_tool_parameters_passthrough(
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
        update_props = TOOL_SCHEMAS["update_my_presence"][1]["properties"]
        assert update_props["scene_action"]["enum"] == [
            "leave",
            "end_activity",
        ]
        assert update_props["visibility"]["enum"] == ["open", "private"]
        assert update_props["movement_state"]["enum"] == [
            "present",
            "en_route",
        ]
        assert "destination" in update_props
        respond_props = TOOL_SCHEMAS["respond_proposal"][1]["properties"]
        assert respond_props["decision"]["enum"] == [
            "accept",
            "decline",
            "cancel",
            "withdraw",
        ]
        note_props = TOOL_SCHEMAS["note_user_presence"][1]["properties"]
        assert note_props["presence_action"]["enum"] == [
            "present",
            "depart",
            "leave",
        ]
        assert "destination" in note_props
        propose_desc = TOOL_SCHEMAS["propose_activity"][0]
        assert "聊天记忆" in propose_desc
        assert "改天" in propose_desc and "周末" in propose_desc
        assert "create_reminder" in propose_desc
        assert "实时活动" in propose_desc

        ctx = TurnContext(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊「测试」",
            latest_trigger_msg_id="msg-1",
            batch_events=[
                {
                    "sender_type": "user",
                    "sender_id": "u-1",
                    "external_msg_id": "msg-1",
                    "ts": 1_700_000_000_000,
                    "content": "我先去实验室了",
                }
            ],
        )
        updated = json.loads(
            await registry.execute(
                "update_my_presence",
                json.dumps(
                    {
                        "sceneAction": "end_activity",
                        "visibility": "private",
                        "movementState": "en_route",
                        "destination": "301实验室",
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert updated["ok"] is True
        call = adapter.update_calls[-1]
        assert call["sceneAction"] == "end_activity"
        assert call["visibility"] == "private"
        assert call["movementState"] == "en_route"
        assert call["destination"] == "301实验室"
        audits = store.list_audit_logs(event_type="world_op")
        update_audits = [
            item
            for item in audits
            if item["detail"].get("operation") == "update_my_presence"
        ]
        assert update_audits[-1]["detail"]["sceneAction"] == "end_activity"
        assert update_audits[-1]["detail"]["movementState"] == "en_route"
        assert update_audits[-1]["detail"]["visibility"] == "private"
        assert update_audits[-1]["detail"]["destination"] == "301实验室"

        for decision in ("cancel", "withdraw"):
            responded = json.loads(
                await registry.execute(
                    "respond_proposal",
                    json.dumps(
                        {"proposal_id": "wp-a2", "decision": decision},
                        ensure_ascii=False,
                    ),
                    ctx,
                )
            )
            assert responded["ok"] is True
            assert adapter.respond_calls[-1]["decision"] == decision

        noted = json.loads(
            await registry.execute(
                "note_user_presence",
                json.dumps(
                    {
                        "presenceAction": "depart",
                        "destination": "301实验室",
                    },
                    ensure_ascii=False,
                ),
                ctx,
            )
        )
        assert noted["ok"] is True
        note_call = adapter.note_calls[-1]
        assert note_call["presenceAction"] == "depart"
        assert note_call["destination"] == "301实验室"
        assert note_call["userId"] == "u-1"
        assert note_call["conversationId"] == "conv-1"
    finally:
        store.close()


def test_step_a2_zone_c_renders_nearby_scenes_actors_and_en_route() -> None:
    now = 1_800_000_000_000
    anti = (
        "以上是你的当前生活背景，仅在话题相关时自然使用，"
        "平时无需复述，也不要据此编造未发生过的经历。"
    )
    stairs_view = {
        "enabled": True,
        "nowMs": now,
        "movementState": "present",
        "self": {
            "actorType": "bot",
            "actorId": "b-suhe",
            "displayName": "苏禾",
            "location": "楼梯间",
            "activity": "路过",
            "personalLocation": "楼梯间",
            "personalActivity": "路过",
            "tier": "activity",
            "confidence": "authoritative",
            "needsHomeSetup": False,
            "updatedAt": now,
        },
        "physicalScene": None,
        "virtualScene": None,
        "pendingProposals": [],
        "nearbyScenes": [
            {
                "id": "ws-stairs",
                "activity": "抱在一起",
                "members": [
                    {
                        "actorType": "bot",
                        "actorId": "b-nanzhi",
                        "displayName": "南枝",
                    },
                    {
                        "actorType": "bot",
                        "actorId": "b-chengsha",
                        "displayName": "程飒",
                    },
                ],
            }
        ],
        "nearbyActors": [
            {
                "actorType": "bot",
                "actorId": "b-nanzhi",
                "displayName": "南枝",
                "activity": "抱在一起",
                "sceneId": "ws-stairs",
                "sceneActivity": "抱在一起",
                "confidence": "authoritative",
            },
            {
                "actorType": "bot",
                "actorId": "b-chengsha",
                "displayName": "程飒",
                "activity": "抱在一起",
                "sceneId": "ws-stairs",
                "sceneActivity": "抱在一起",
                "confidence": "authoritative",
            },
            {
                "actorType": "user",
                "actorId": "u-1",
                "displayName": "王同学",
                "activity": "刚上楼",
                "sceneId": None,
                "sceneActivity": None,
                "confidence": "authoritative",
            },
        ],
    }
    stairs_text = render_world_anchor(stairs_view, None, now)
    assert "你在楼梯间路过。" in stairs_text
    assert "附近看到 南枝、程飒 正在这里「抱在一起」。" in stairs_text
    assert "附近还有 王同学（刚上楼） 也在这里。" in stairs_text
    assert "附近还有 南枝" not in stairs_text
    assert "附近还有 程飒" not in stairs_text
    assert anti in stairs_text

    lab_view = {
        "enabled": True,
        "nowMs": now,
        "self": {
            "actorType": "bot",
            "actorId": "b-suhe",
            "displayName": "苏禾",
            "location": "301实验室",
            "activity": "调试设备",
            "personalLocation": "301实验室",
            "personalActivity": "调试设备",
            "tier": "activity",
            "confidence": "authoritative",
            "needsHomeSetup": False,
            "updatedAt": now,
        },
        "physicalScene": None,
        "virtualScene": None,
        "pendingProposals": [],
        "nearbyScenes": [],
        "nearbyActors": [
            {
                "actorType": "bot",
                "actorId": "b-chengsha",
                "displayName": "程飒",
                "activity": "写论文",
                "sceneId": None,
                "sceneActivity": None,
                "confidence": "authoritative",
            },
            {
                "actorType": "user",
                "actorId": "u-1",
                "displayName": "用户",
                "activity": "",
                "sceneId": None,
                "sceneActivity": None,
                "confidence": "authoritative",
            },
        ],
    }
    lab_text = render_world_anchor(lab_view, None, now)
    assert "附近还有 程飒（写论文）、用户 也在这里。" in lab_text
    assert "附近看到" not in lab_text

    en_route_view = {
        "enabled": True,
        "nowMs": now,
        "movementState": "en_route",
        "destinationLocation": "301实验室",
        "self": {
            "actorType": "user",
            "actorId": "u-1",
            "displayName": "王同学",
            "location": "unknown",
            "activity": "unknown",
            "personalLocation": "unknown",
            "personalActivity": "unknown",
            "movementState": "en_route",
            "destinationLocation": "301实验室",
            "tier": "unknown",
            "confidence": "unknown",
            "needsHomeSetup": False,
            "updatedAt": now,
        },
        "physicalScene": None,
        "virtualScene": None,
        "pendingProposals": [],
        "nearbyScenes": [],
        "nearbyActors": [],
    }
    route_text = render_world_anchor(en_route_view, None, now)
    assert "你正在前往「301实验室」的路上。" in route_text
    assert "<world>" in route_text and "</world>" in route_text

    empty_view = {
        "enabled": True,
        "nowMs": now,
        "movementState": "present",
        "self": {
            "location": "unknown",
            "activity": "unknown",
            "personalLocation": "unknown",
            "personalActivity": "unknown",
            "tier": "unknown",
            "needsHomeSetup": False,
            "updatedAt": now,
        },
        "physicalScene": None,
        "virtualScene": None,
        "pendingProposals": [],
        "nearbyScenes": [],
        "nearbyActors": [],
    }
    assert render_world_anchor(empty_view, None, now) == ""


async def test_step_a2_adapter_encounter_greet_candidate_direct_only(
    tmp_path: Path,
) -> None:
    bot = _bot(
        heartbeat={
            "enabled": True,
            "quiet_hours_start": "00:00",
            "quiet_hours_end": "00:00",
        }
    )
    _workspace, store, _bot_config = _workspace_store(tmp_path, bot)

    class SinkActor:
        def __init__(self) -> None:
            self.store = store
            self.events: list[Any] = []

        def ingest_event(self, envelope: Any) -> tuple[int, bool]:
            self.events.append(envelope)
            return len(self.events), True

    actor = SinkActor()
    group_posts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/internal/conversations":
            return httpx.Response(
                200,
                json={
                    "conversations": [
                        {
                            "id": "dm-u1",
                            "type": "direct",
                            "title": None,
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
                                        "displayName": "小禾",
                                    },
                                },
                            ],
                        },
                        {
                            "id": "group-unrelated",
                            "type": "group",
                            "title": "无关大群",
                            "members": [
                                {
                                    "type": "user",
                                    "role": "owner",
                                    "profile": {"id": "u-1"},
                                }
                            ],
                        },
                    ]
                },
            )
        if request.url.path.startswith(
            "/internal/conversations/group-unrelated/messages"
        ):
            group_posts.append(request.content.decode("utf-8"))
            return httpx.Response(200, json={"ok": True})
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
            adapter._world_view_cache = {"stale": True}
            adapter.world_view = {"stale": True}
            await adapter._handle_raw(
                json.dumps(
                    {
                        "type": "world.encounter.greet_candidate",
                        "placeId": "place:301实验室",
                        "placeName": "301实验室",
                        "triggerActor": {
                            "actorType": "user",
                            "actorId": "u-1",
                            "displayName": "用户",
                        },
                        "nearbyNames": ["南枝", "程飒"],
                        "userId": "u-1",
                        "suggestedChannelType": "direct",
                    },
                    ensure_ascii=False,
                )
            )
        assert adapter._world_view_cache is None
        assert adapter.world_view is None
        assert adapter.recent_world_notices
        notice = adapter.recent_world_notices[-1]
        assert "301实验室" in str(notice)
        assert "用户" in str(notice)
        audits = store.list_audit_logs(event_type="world_ws_event")
        assert any(
            item["detail"].get("event")
            == "world.encounter.greet_candidate"
            and item["detail"].get("place_id") == "place:301实验室"
            for item in audits
        )
        assert group_posts == []
        assert len(actor.events) == 1
        envelope = actor.events[0]
        assert envelope.channel_type == "catchat_direct"
        assert envelope.channel_id == "dm-u1"
        assert envelope.event_type == "world.encounter.greet"
        assert envelope.is_mandatory_reply is False
        assert envelope.was_mentioned is False
        assert envelope.meta["world_encounter_greet"] is True
        assert envelope.meta["trigger"] == "world.encounter.greet"
        assert envelope.meta["place_name"] == "301实验室"
        assert envelope.meta["nearby_names"] == ["南枝", "程飒"]
        assert envelope.meta["user_id"] == "u-1"

        # Quiet hours: notice/audit still happen, but no actor event/LLM.
        actor.events.clear()
        quiet_bot = _bot(
            heartbeat={
                "enabled": True,
                "quiet_hours_start": "22:00",
                "quiet_hours_end": "08:00",
            }
        )
        quiet_time = int(
            datetime(2026, 1, 1, 23, 30, tzinfo=TZ).timestamp() * 1000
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
                        "placeId": "place:301实验室",
                        "placeName": "301实验室",
                        "triggerActor": {
                            "actorType": "user",
                            "actorId": "u-1",
                            "displayName": "用户",
                        },
                        "nearbyNames": ["南枝"],
                        "userId": "u-1",
                    },
                    ensure_ascii=False,
                )
            )
        assert actor.events == []
        assert quiet_adapter.recent_world_notices
        skipped = store.list_audit_logs(event_type="world_encounter_skipped")
        assert any(
            item["detail"].get("reason") == "quiet_hours"
            for item in skipped
        )

        # Only an unrelated group exists: never fall back to the group.
        actor.events.clear()

        def group_only_handler(
            request: httpx.Request,
        ) -> httpx.Response:
            if request.url.path == "/internal/conversations":
                return httpx.Response(
                    200,
                    json={
                        "conversations": [
                            {
                                "id": "group-unrelated",
                                "type": "group",
                                "title": "无关大群",
                                "members": [
                                    {
                                        "type": "user",
                                        "role": "owner",
                                        "profile": {"id": "u-1"},
                                    }
                                ],
                            }
                        ]
                    },
                )
            return httpx.Response(
                404, json={"error": {"code": "NOT_FOUND"}}
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(group_only_handler)
        ) as client:
            no_direct_adapter = CatChatAdapter(
                bot_config=bot,
                chat_server_url="http://gateway.test",
                actor=actor,
                http_client=client,
                retry_attempts=0,
                retry_base_delay=0.0,
            )
            no_direct_adapter.world_clock = lambda: 1_800_000_000_000
            await no_direct_adapter._handle_raw(
                json.dumps(
                    {
                        "type": "world.encounter.greet_candidate",
                        "placeName": "301实验室",
                        "userId": "u-1",
                        "triggerActor": {
                            "actorType": "user",
                            "actorId": "u-1",
                            "displayName": "用户",
                        },
                    },
                    ensure_ascii=False,
                )
            )
        assert actor.events == []
        assert group_posts == []
        skipped = store.list_audit_logs(event_type="world_encounter_skipped")
        assert any(
            item["detail"].get("reason") == "no_direct_conversation"
            for item in skipped
        )
    finally:
        store.close()


async def test_step_a2_actor_encounter_greet_default_no_and_private_reply(
    tmp_path: Path,
) -> None:
    bot = _bot(
        heartbeat={
            "enabled": True,
            "quiet_hours_start": "00:00",
            "quiet_hours_end": "00:00",
        }
    )
    workspace, store, _bot_config = _workspace_store(tmp_path, bot)
    store.create_epoch("ZONE-A-FROZEN", "ZONE-B-SUMMARY", 0)
    adapter = _FakeWorldAdapter()
    llm = _MainLLM("嗨，好巧，在301实验室碰到你～")
    try:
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
                world_fallback_enabled=False,
            ),
            world_state_enabled=True,
            world_fallback_enabled=False,
        )
        encounter_envelope = {
            "channel_type": "catchat_direct",
            "channel_id": "dm-u1",
            "channel_label": "私聊「王同学」",
            "external_msg_id": "world_encounter:lab:u-1:1",
            "event_type": "world.encounter.greet",
            "sender_type": "system",
            "sender_id": "world",
            "sender_name": "同地偶遇",
            "text": "[同地偶遇] 你刚好在「301实验室」碰见了用户",
            "was_mentioned": False,
            "is_direct_addressed": False,
            "is_mandatory_reply": False,
            "meta": {
                "world_encounter_greet": True,
                "trigger": "world.encounter.greet",
                "place_name": "301实验室",
                "nearby_names": ["南枝", "程飒"],
                "user_id": "u-1",
                "event_type": "world.encounter.greet",
                "is_mandatory_reply": False,
            },
        }
        actor.ingest_event(encounter_envelope)
        # Encounter opportunity is ephemeral: not stored as user history.
        stored = [
            event
            for event in _step_a2_session_events(store)
            if "[同地偶遇]" in str(event.get("content") or "")
            or _step_a2_session_event_meta(event).get("world_encounter_greet")
        ]
        assert stored == []
        await actor._process_pending_batches()
        assert len(llm.calls) == 1
        prompt_text = json.dumps(
            llm.calls[0]["messages"], ensure_ascii=False
        )
        assert "[同地偶遇]" in prompt_text
        assert "301实验室" in prompt_text
        assert "碰见" in prompt_text
        assert "stay_silent" in prompt_text
        assert "私聊" in prompt_text
        assert "was_mentioned=false" in prompt_text
        # Never fake user input: no user/system encounter event in history.
        assert all(
            "[同地偶遇]" not in str(event.get("content") or "")
            for event in _step_a2_session_events(store)
        )
        # Natural reply goes only to the direct conversation channel.
        assert adapter.sent
        assert adapter.sent[-1]["channel_id"] == "dm-u1"
        assert "301实验室" in adapter.sent[-1]["text"]

        # 10-minute cooldown: a recent direct chat with the user -> 0 LLM.
        llm.calls.clear()
        adapter.sent.clear()
        recent_ts = int(time.time() * 1000)
        recent_seq, _ = store.append_event(
            channel_type="catchat_direct",
            channel_id="dm-u1",
            channel_label="私聊「王同学」",
            role="user",
            sender_type="user",
            sender_id="u-1",
            sender_name="王同学",
            content="刚刚才聊过",
            ts=recent_ts,
        )
        store.advance_watermark(recent_seq)
        actor.ingest_event(
            {**encounter_envelope, "external_msg_id": "enc-2"}
        )
        await actor._process_pending_batches()
        assert llm.calls == []
        assert adapter.sent == []
        audits = store.list_audit_logs(event_type="world_encounter")
        assert any(
            item["detail"].get("reason") == "recent_chat"
            for item in audits
        )

        # Quiet hours -> 0 LLM even without recent messages.
        llm.calls.clear()
        adapter.sent.clear()
        now_local = datetime.now(TZ)
        from datetime import timedelta

        q_start = (now_local - timedelta(minutes=2)).strftime("%H:%M")
        q_end = (now_local + timedelta(minutes=2)).strftime("%H:%M")
        quiet_bot = _bot(
            heartbeat={
                "enabled": True,
                "quiet_hours_start": q_start,
                "quiet_hours_end": q_end,
            }
        )
        quiet_store_workspace, quiet_store, _ = _workspace_store(
            tmp_path / "quiet", quiet_bot
        )
        quiet_store.create_epoch("ZONE-A", "ZONE-B", 0)
        quiet_adapter = _FakeWorldAdapter()
        quiet_llm = _MainLLM("不该发出")
        quiet_actor = BotActor(
            bot_config=quiet_bot,
            workspace=quiet_store_workspace,
            store=quiet_store,
            skill_manager=SkillManager(
                quiet_store_workspace, store=quiet_store
            ),
            llm_client=quiet_llm,
            adapters={"catchat": quiet_adapter},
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
        quiet_actor.ingest_event({**encounter_envelope, "external_msg_id": "enc-3"})
        await quiet_actor._process_pending_batches()
        assert quiet_llm.calls == []
        assert quiet_adapter.sent == []
        quiet_audits = quiet_store.list_audit_logs(
            event_type="world_encounter"
        )
        assert any(
            item["detail"].get("reason") == "quiet_hours"
            for item in quiet_audits
        )
        quiet_store.close()
        await actor.stop()
    finally:
        store.close()


def test_render_turn_directive_honors_ctx_conversation_kind_for_world_chat() -> None:
    # Even when latest_meta has no conversation_kind (e.g. reminder/system event
    # in a world chat), passing ctx.conversation_kind="world" must render the
    # world-chat directive rather than mislabeling it as an ordinary group.
    world_directive = BotActor._render_turn_directive(
        channel_type="catchat_group",
        channel_label="群聊「📍 301实验室」",
        trigger="reminder_due",
        mandatory_reply=True,
        social_context={},
        latest_meta={},
        world_state_enabled=True,
        conversation_kind="world",
    )
    assert "[现场临时群]" in world_directive
    assert "[普通群聊]" not in world_directive

    normal_directive = BotActor._render_turn_directive(
        channel_type="catchat_group",
        channel_label="群聊「日常摸鱼群」",
        trigger="message",
        mandatory_reply=False,
        social_context={},
        latest_meta={},
        world_state_enabled=True,
        conversation_kind="normal",
    )
    assert "[普通群聊]" in normal_directive
    assert "[现场临时群]" not in normal_directive
