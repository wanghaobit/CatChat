from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.channels.base import CHANNEL_GROUP, ChannelAdapter
from agent_runtime.channels.catchat_adapter import CatChatAdapter
from agent_runtime.config import BotConfig, RuntimeConfig, RuntimeDefaults
from agent_runtime.ephemeral_runner import EphemeralContextRunner
from agent_runtime.llm_client import LlmConfig, LLMResponse, LLMUsage
from agent_runtime.main import AgentRuntimeManager
from agent_runtime.runtime_overrides import (
    apply_overrides_to_config,
    get_runtime_config_snapshot,
    load_runtime_overrides,
    update_global_runtime_config,
)
from agent_runtime.session_store import SessionStore
from agent_runtime.tool_registry import TurnContext
from agent_runtime.tools.world_tools import WorldTools


def _bot_config(**overrides: Any) -> BotConfig:
    payload: dict[str, Any] = {
        "id": "xiaohe",
        "display_name": "苏禾",
        "account_id": "xiaohe",
        "bot_token": "secret-token",
        "bio": "测试 Bot",
        "timezone": "Asia/Shanghai",
    }
    payload.update(overrides)
    return BotConfig(**payload)


def _workspace_store(tmp_path: Path, bot: BotConfig) -> tuple[BotWorkspace, SessionStore]:
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    return workspace, store


class _TriageReplyLLM:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self, messages: list[dict[str, Any]], **kwargs: Any
    ) -> LLMResponse:
        self.calls.append({"messages": messages, **kwargs})
        item = self.responses.pop(0) if self.responses else ""
        if isinstance(item, Exception):
            raise item
        content = (
            item
            if isinstance(item, str)
            else json.dumps(item, ensure_ascii=False)
        )
        return LLMResponse(
            content=content,
            usage=LLMUsage(prompt_tokens=11, completion_tokens=7),
        )


class _SleepingLLM:
    async def complete(self, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        await asyncio.sleep(5)
        return LLMResponse(content="{}", usage=LLMUsage())


class _RecordingLLM:
    def __init__(self) -> None:
        self.calls: list[Any] = []

    async def complete(
        self, messages: list[dict[str, Any]], **kwargs: Any
    ) -> LLMResponse:
        self.calls.append(messages)
        return LLMResponse(content="", usage=LLMUsage())


class _PlaceAdapter(ChannelAdapter):
    def __init__(
        self,
        *,
        places: dict[str, Any] | None = None,
        resolve_responses: list[Any] | None = None,
    ) -> None:
        self.places = places or {"placesVersion": 3, "places": []}
        self.resolve_responses = list(resolve_responses or [])
        self.places_calls = 0
        self.resolve_calls: list[dict[str, Any]] = []
        self.update_calls: list[dict[str, Any]] = []
        self.propose_calls: list[dict[str, Any]] = []
        self.note_calls: list[dict[str, Any]] = []

    async def start(self) -> None:
        return

    async def stop(self) -> None:
        return

    async def send_text(self, channel_id: str, text: str, **kwargs: Any) -> Any:
        return {"ok": True, "id": "m1"}

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        return

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        return {"latestMessageId": None, "inFlightSpeakers": []}

    async def get_world_places(self) -> Any:
        self.places_calls += 1
        return dict(self.places)

    async def resolve_world_place(self, **kwargs: Any) -> Any:
        self.resolve_calls.append(dict(kwargs))
        if self.resolve_responses:
            return self.resolve_responses.pop(0)
        return {"ok": False, "error": "unexpected"}

    async def update_my_presence(self, **kwargs: Any) -> Any:
        self.update_calls.append(dict(kwargs))
        return {"ok": True}

    async def propose_activity(self, **kwargs: Any) -> Any:
        self.propose_calls.append(dict(kwargs))
        return {"ok": True, "proposal": {"id": "wp-1"}}

    async def note_user_presence(self, **kwargs: Any) -> Any:
        self.note_calls.append(dict(kwargs))
        return {"ok": True}


class _ConfigAdapter(ChannelAdapter):
    def __init__(self, config_payload: dict[str, Any]) -> None:
        self.config_payload = config_payload

    async def start(self) -> None:
        return

    async def stop(self) -> None:
        return

    async def send_text(self, channel_id: str, text: str, **kwargs: Any) -> Any:
        return {"ok": True, "id": "m1"}

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        return

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        return {"latestMessageId": None, "inFlightSpeakers": []}

    async def get_world_config(self) -> Any:
        return dict(self.config_payload)


def _ctx() -> TurnContext:
    return TurnContext(
        channel_type=CHANNEL_GROUP,
        channel_id="conv-1",
        channel_label="群聊「测试」",
        latest_trigger_msg_id="m-1",
        batch_events=[
            {
                "sender_type": "user",
                "sender_id": "u-1",
                "external_msg_id": "m-1",
                "content": "我们去学校实验室吧",
            },
            {
                "sender_type": "bot",
                "sender_id": "b-1",
                "content": "好呀，一会儿过去",
            },
        ],
    )


def _tools(
    tmp_path: Path,
    adapter: _PlaceAdapter,
    triage_llm: Any | None,
    *,
    store: SessionStore | None = None,
) -> tuple[WorldTools, _RecordingLLM]:
    bot = _bot_config()
    workspace, built_store = _workspace_store(tmp_path, bot)
    store_obj = store or built_store
    main_llm = _RecordingLLM()
    actor = SimpleNamespace(
        id=bot.id,
        display_name=bot.display_name,
        bot_config=bot,
        workspace=workspace,
        store=store_obj,
        adapters={"catchat": adapter},
        runtime_config=SimpleNamespace(
            timezone="Asia/Shanghai",
            world_state_enabled=True,
            world_event_extract_enabled=True,
        ),
        triage_llm=triage_llm,
        llm_client=main_llm,
        llm_config=SimpleNamespace(triage_model="triage"),
        effective_timezone=lambda: "Asia/Shanghai",
    )
    tools = WorldTools(
        actor,
        workspace=workspace,
        store=store_obj,
        bot_config=bot,
        adapters={"catchat": adapter},
        runtime_config=actor.runtime_config,
    )
    return tools, main_llm


async def test_ephemeral_context_runner_zero_session_pollution_and_failures(
    tmp_path: Path,
) -> None:
    bot = _bot_config()
    _workspace, store = _workspace_store(tmp_path, bot)
    try:
        store.create_epoch("ZONE-A", "ZONE-B", 0)
        seq, _ = store.append_event(
            channel_type=CHANNEL_GROUP,
            channel_id="conv-1",
            channel_label="群聊",
            role="user",
            sender_type="user",
            sender_id="u-1",
            sender_name="王同学",
            content="历史消息",
        )
        store.advance_watermark(seq)
        before_events = store.count_events()
        fake = _TriageReplyLLM(
            [
                {
                    "decision": "create",
                    "canonical_name": "图书馆",
                    "scope": "local",
                    "add_alias": False,
                }
            ]
        )
        runner = EphemeralContextRunner(
            actor=SimpleNamespace(store=store, triage_llm=fake),
            store=store,
        )
        result = await runner.decide("sys", "user prompt", max_tokens=160)
        assert result is not None
        assert result["decision"] == "create"
        assert result["scope"] == "local"
        assert len(fake.calls) == 1
        assert fake.calls[0]["json_mode"] is True
        assert fake.calls[0]["max_tokens"] == 160
        assert store.count_events() == before_events
        audits = store.list_audit_logs(event_type="ephemeral_decision")
        assert audits
        assert audits[0].detail["purpose"] == "ephemeral"
        assert audits[0].detail["ok"] is True
        assert audits[0].prompt_tokens == 11
        assert audits[0].completion_tokens == 7

        # Invalid JSON -> None, still no session event mutation.
        invalid = EphemeralContextRunner(
            triage_llm=_TriageReplyLLM(["not-json"]), store=store
        )
        assert await invalid.decide("sys", "user") is None
        assert store.count_events() == before_events

        # Timeout -> None gracefully.
        timed = EphemeralContextRunner(
            triage_llm=_SleepingLLM(),
            store=store,
            timeout_seconds=0.02,
        )
        assert await timed.decide("sys", "user") is None
        assert store.count_events() == before_events

        # Missing triage_llm falls back to main llm_client.
        main = _TriageReplyLLM(
            ['{"decision":"reuse","place_id":"wp_1","scope":"local","add_alias":true}']
        )
        fallback = EphemeralContextRunner(
            actor=SimpleNamespace(store=store, triage_llm=None, llm_client=main),
            store=store,
        )
        parsed = await fallback.decide("sys", "user")
        assert parsed is not None and parsed["place_id"] == "wp_1"
        assert len(main.calls) == 1
        assert store.count_events() == before_events
    finally:
        store.close()


async def test_place_resolver_l1_l2_l3_have_zero_llm(tmp_path: Path) -> None:
    places = {
        "placesVersion": 7,
        "places": [
            {
                "id": "wp_lab",
                "name": "实验室",
                "scope": "local",
                "visibility": "open",
                "aliases": ["学校实验室", "咱们实验室"],
            },
            {
                "id": "wp_campus",
                "name": "学校",
                "scope": "area",
                "visibility": "open",
                "aliases": ["整个学校"],
            },
        ],
    }
    adapter = _PlaceAdapter(places=places)
    triage = _TriageReplyLLM([{"decision": "create", "scope": "area"}])
    tools, _main_llm = _tools(tmp_path, adapter, triage)
    ctx = _ctx()
    try:
        # L1 explicit place_id -> no places lookup, no LLM.
        await tools.update_my_presence(
            location="随便什么别名",
            place_id="wp_explicit",
            place_scope="local",
            activity="调试",
            ctx=ctx,
        )
        assert adapter.update_calls[-1]["placeId"] == "wp_explicit"
        assert adapter.update_calls[-1]["placeScope"] == "local"
        assert adapter.places_calls == 0
        assert triage.calls == []

        # L1 private generic -> no places lookup, no LLM.
        await tools.update_my_presence(
            location="家里", activity="休息", ctx=ctx
        )
        assert "placeId" not in adapter.update_calls[-1]
        assert adapter.places_calls == 0

        # L1 explicit private visibility -> no places lookup, no LLM.
        await tools.update_my_presence(
            location="秘密基地",
            visibility="private",
            activity="密谈",
            ctx=ctx,
        )
        assert adapter.places_calls == 0
        assert triage.calls == []

        # L2 exact standard name across all three tools -> 0 LLM.
        await tools.update_my_presence(
            location="实验室", activity="做实验", ctx=ctx
        )
        assert adapter.update_calls[-1]["placeId"] == "wp_lab"
        assert adapter.update_calls[-1]["placeScope"] == "local"
        await tools.propose_activity(
            targets=["阿周"],
            location="学校",
            activity="逛校园",
            ctx=ctx,
        )
        assert adapter.propose_calls[-1]["placeId"] == "wp_campus"
        assert adapter.propose_calls[-1]["placeScope"] == "area"
        await tools.note_user_presence(
            location="实验室", activity="做实验", ctx=ctx
        )
        assert adapter.note_calls[-1]["placeId"] == "wp_lab"
        assert adapter.note_calls[-1]["placeScope"] == "local"
        assert triage.calls == []

        # L3 unique alias -> 0 LLM.
        await tools.update_my_presence(
            location="学校实验室", activity="做实验", ctx=ctx
        )
        assert adapter.update_calls[-1]["placeId"] == "wp_lab"
        await tools.note_user_presence(
            location="学校实验室", activity="做实验", ctx=ctx
        )
        assert adapter.note_calls[-1]["placeId"] == "wp_lab"
        assert triage.calls == []
        assert len(adapter.resolve_calls) == 0
    finally:
        # close any internally created stores
        if tools.store is not None:
            tools.store.close()


async def test_place_resolver_l4_ambiguous_alias_and_409_single_retry(
    tmp_path: Path,
) -> None:
    places = {
        "placesVersion": 5,
        "places": [
            {
                "id": "wp_a",
                "name": "A实验室",
                "scope": "local",
                "visibility": "open",
                "aliases": ["咱们实验室"],
            },
            {
                "id": "wp_b",
                "name": "B实验室",
                "scope": "local",
                "visibility": "open",
                "aliases": ["咱们实验室"],
            },
        ],
    }
    # First L4 decides reuse wp_a. Use a second scenario below for 409 retry.
    adapter = _PlaceAdapter(
        places=places,
        resolve_responses=[
            {
                "ok": True,
                "placesVersion": 6,
                "place": {
                    "id": "wp_a",
                    "name": "A实验室",
                    "scope": "local",
                    "visibility": "open",
                    "aliases": ["咱们实验室"],
                },
                "reused": True,
                "forcedCreate": False,
            }
        ],
    )
    triage = _TriageReplyLLM(
        [
            {
                "decision": "reuse",
                "place_id": "wp_a",
                "scope": "local",
                "add_alias": True,
            }
        ]
    )
    tools, _main = _tools(tmp_path / "amb", adapter, triage)
    ctx = _ctx()
    try:
        await tools.update_my_presence(
            location="咱们实验室", activity="做实验", ctx=ctx
        )
        assert adapter.update_calls[-1]["placeId"] == "wp_a"
        assert adapter.update_calls[-1]["placeScope"] == "local"
        assert len(triage.calls) == 1
        assert len(adapter.resolve_calls) == 1
        resolve_call = adapter.resolve_calls[0]
        assert resolve_call["rawLocation"] == "咱们实验室"
        assert resolve_call["expectedPlacesVersion"] == 5
        # L4 prompt strictly carries only place names/aliases + excerpts.
        prompt_text = json.dumps(
            triage.calls[0]["messages"], ensure_ascii=False
        )
        assert "咱们实验室" in prompt_text
        assert "nearbyActors" not in prompt_text
        assert "members" not in prompt_text
        assert "保守选择现有地点" in prompt_text
        assert "保守选择 create" not in prompt_text
        assert triage.calls[0]["max_tokens"] == 1536
    finally:
        if tools.store is not None:
            tools.store.close()

    # 409 concurrency: decision create conflicts, retry once with newPlaces.
    conflict = {
        "ok": False,
        "error": "PLACES_VERSION_CONFLICT",
        "status": 409,
        "details": {
            "placesVersion": 8,
            "newPlaces": [
                {
                    "id": "wp_new",
                    "name": "咖啡店",
                    "scope": "local",
                    "visibility": "open",
                    "aliases": [],
                }
            ],
        },
    }
    adapter2 = _PlaceAdapter(
        places={
            "placesVersion": 7,
            "places": [
                {
                    "id": "wp_old",
                    "name": "旧食堂",
                    "scope": "local",
                    "visibility": "open",
                    "aliases": [],
                }
            ],
        },
        resolve_responses=[
            conflict,
            {
                "ok": True,
                "placesVersion": 9,
                "place": {
                    "id": "wp_new",
                    "name": "咖啡店",
                    "scope": "local",
                    "visibility": "open",
                    "aliases": [],
                },
                "reused": True,
                "forcedCreate": False,
            },
        ],
    )
    triage2 = _TriageReplyLLM(
        [
            {
                "decision": "create",
                "canonical_name": "咖啡店",
                "scope": "local",
                "add_alias": False,
            },
            {
                "decision": "reuse",
                "place_id": "wp_new",
                "scope": "local",
                "add_alias": True,
            },
        ]
    )
    tools2, _ = _tools(tmp_path / "retry", adapter2, triage2)
    try:
        await tools2.update_my_presence(
            location="咖啡店", activity="喝咖啡", ctx=ctx
        )
        assert adapter2.update_calls[-1]["placeId"] == "wp_new"
        assert adapter2.update_calls[-1]["placeScope"] == "local"
        assert len(triage2.calls) == 2
        assert len(adapter2.resolve_calls) == 2
        assert adapter2.resolve_calls[0]["expectedPlacesVersion"] == 7
        assert adapter2.resolve_calls[1]["expectedPlacesVersion"] == 8
        retry_prompt = json.dumps(
            triage2.calls[1]["messages"], ensure_ascii=False
        )
        assert "wp_new" in retry_prompt
        assert "wp_old" not in retry_prompt
        assert triage2.calls[1]["max_tokens"] == 1536
    finally:
        if tools2.store is not None:
            tools2.store.close()


async def test_place_resolver_l4_invalid_or_unavailable_falls_back_to_area(
    tmp_path: Path,
) -> None:
    places = {
        "placesVersion": 2,
        "places": [],
    }
    adapter = _PlaceAdapter(
        places=places,
        resolve_responses=[
            {
                "ok": True,
                "placesVersion": 3,
                "place": {
                    "id": "wp_area",
                    "name": "神秘地点",
                    "scope": "area",
                    "visibility": "open",
                    "aliases": [],
                },
                "reused": False,
                "forcedCreate": False,
            }
        ],
    )
    triage = _TriageReplyLLM(["not a json object"])
    tools, _ = _tools(tmp_path / "fallback", adapter, triage)
    ctx = _ctx()
    try:
        await tools.update_my_presence(
            location="神秘地点", activity="探索", ctx=ctx
        )
        assert adapter.update_calls[-1]["placeId"] == "wp_area"
        assert adapter.update_calls[-1]["placeScope"] == "area"
        assert len(triage.calls) == 1
        assert len(adapter.resolve_calls) == 1
        call = adapter.resolve_calls[0]
        assert call["decision"] == "create"
        assert call["scope"] == "area"
        assert call["rawLocation"] == "神秘地点"

        # No triage_llm at all -> also conservative area degradation.
        adapter2 = _PlaceAdapter(
            places={"placesVersion": 4, "places": []},
            resolve_responses=[
                {
                    "ok": True,
                    "place": {
                        "id": "wp_unknown_area",
                        "name": "未知集合点",
                        "scope": "area",
                        "visibility": "open",
                        "aliases": [],
                    },
                }
            ],
        )
        tools2, _ = _tools(tmp_path / "fallback2", adapter2, None)
        await tools2.update_my_presence(
            location="未知集合点", activity="等人", ctx=ctx
        )
        assert adapter2.update_calls[-1]["placeScope"] == "area"
        assert adapter2.resolve_calls[0]["scope"] == "area"
        if tools2.store is not None:
            tools2.store.close()
    finally:
        if tools.store is not None:
            tools.store.close()


async def test_hot_switch_runtime_overrides_and_startup_alignment(
    tmp_path: Path,
) -> None:
    # RuntimeConfig env/yaml support for world_event_extract_enabled.
    cfg = RuntimeConfig()
    assert cfg.world_event_extract_enabled is True
    yaml_path = tmp_path / "bots.yaml"
    yaml_path.write_text(
        "runtime:\n  world_state_enabled: false\n  worldEventExtractEnabled: false\n"
        "bots: []\n",
        encoding="utf-8",
    )
    yaml_cfg = RuntimeConfig.from_yaml(yaml_path, env={})
    assert yaml_cfg.world_event_extract_enabled is False
    env_cfg = RuntimeConfig.from_yaml(
        yaml_path,
        env={"CATCHAT_WORLD_EVENT_EXTRACT_ENABLED": "true"},
    )
    # explicit YAML false wins over env default for from_yaml
    assert env_cfg.world_event_extract_enabled is False
    env_only = tmp_path / "env.yaml"
    env_only.write_text("runtime: {}\nbots: []\n", encoding="utf-8")
    assert (
        RuntimeConfig.from_yaml(
            env_only,
            env={"CATCHAT_WORLD_EVENT_EXTRACT_ENABLED": "false"},
        ).world_event_extract_enabled
        is False
    )

    # Real manager with recording adapter to test hot updates without restart.
    bot = _bot_config(world_state_enabled=False, world_fallback_enabled=False)
    runtime_config = RuntimeConfig(
        bots_dir=tmp_path / "rt-bots",
        world_state_enabled=True,
        world_fallback_enabled=True,
        world_event_extract_enabled=True,
        defaults=RuntimeDefaults(
            llm=LlmConfig(base_url="http://127.0.0.1:1/v1", model="mock")
        ),
        bots=[bot],
    )
    manager = AgentRuntimeManager(
        runtime_config,
        llm_factory=lambda *args: _RecordingLLM(),
        adapter_factory=lambda *args: _ConfigAdapter(
            {"worldStateEnabled": True}
        ),
        start_control_bus=False,
        read_delay_range=(0.0, 0.0),
        in_flight_wait_sec=0.0,
    )
    await manager.start()
    try:
        actor = manager.actors["xiaohe"]
        assert actor.world_state_enabled is True
        assert "update_my_presence" in actor.tool_registry.list_names()
        assert actor.world_fallback_extractor.fallback_enabled is True
        assert actor.world_event_extract_enabled is True

        result = await update_global_runtime_config(
            manager,
            {
                "worldStateEnabled": False,
                "worldFallbackEnabled": False,
                "worldEventExtractEnabled": False,
            },
        )
        assert result["global"]["worldStateEnabled"] is False
        assert result["global"]["worldFallbackEnabled"] is False
        assert result["global"]["worldEventExtractEnabled"] is False
        assert manager.config.world_state_enabled is False
        assert manager.config.world_fallback_enabled is False
        assert manager.config.world_event_extract_enabled is False
        assert actor.world_state_enabled is False
        assert actor.tool_registry.enable_world_state is False
        assert "update_my_presence" not in actor.tool_registry.list_names()
        assert actor.world_fallback_enabled is False
        assert actor.world_fallback_extractor.enabled is False
        assert actor.world_fallback_extractor.fallback_enabled is False
        assert actor.world_event_extract_enabled is False
        snapshot = get_runtime_config_snapshot(manager)
        assert snapshot["global"]["worldStateEnabled"] is False
        assert snapshot["global"]["worldFallbackEnabled"] is False
        assert snapshot["global"]["worldEventExtractEnabled"] is False
        override_file = tmp_path / "rt-bots" / "_runtime_overrides.json"
        raw_overrides = json.loads(override_file.read_text(encoding="utf-8"))
        assert raw_overrides["global"]["world_state_enabled"] is False
        assert raw_overrides["global"]["world_fallback_enabled"] is False
        assert raw_overrides["global"]["world_event_extract_enabled"] is False

        # Hot re-enable restores tools and fallback immediately.
        await update_global_runtime_config(
            manager,
            {
                "worldStateEnabled": True,
                "worldFallbackEnabled": True,
                "worldEventExtractEnabled": True,
            },
        )
        assert actor.world_state_enabled is True
        assert "update_my_presence" in actor.tool_registry.list_names()
        assert actor.world_fallback_extractor.enabled is True
        assert actor.world_fallback_extractor.fallback_enabled is True
        assert actor.world_event_extract_enabled is True

        # Reload persisted override keeps latest values.
        reloaded = RuntimeConfig(
            bots_dir=tmp_path / "rt-bots",
            world_state_enabled=False,
            world_fallback_enabled=False,
            world_event_extract_enabled=False,
            bots=[bot],
        )
        apply_overrides_to_config(
            reloaded, load_runtime_overrides(tmp_path / "rt-bots")
        )
        assert reloaded.world_state_enabled is True
        assert reloaded.world_fallback_enabled is True
        assert reloaded.world_event_extract_enabled is True
    finally:
        await manager.stop()

    # Startup alignment: server says false while local config says true.
    align_bot = _bot_config(id="align", account_id="align", display_name="对齐")
    align_cfg = RuntimeConfig(
        bots_dir=tmp_path / "align-bots",
        world_state_enabled=True,
        world_fallback_enabled=True,
        bots=[align_bot],
        defaults=RuntimeDefaults(
            llm=LlmConfig(base_url="http://127.0.0.1:1/v1", model="mock")
        ),
    )
    align_manager = AgentRuntimeManager(
        align_cfg,
        llm_factory=lambda *args: _RecordingLLM(),
        adapter_factory=lambda *args: _ConfigAdapter(
            {"worldStateEnabled": False}
        ),
        start_control_bus=False,
        read_delay_range=(0.0, 0.0),
        in_flight_wait_sec=0.0,
    )
    await align_manager.start()
    try:
        aligned = align_manager.actors["align"]
        assert align_manager.config.world_state_enabled is False
        assert aligned.world_state_enabled is False
        assert "update_my_presence" not in aligned.tool_registry.list_names()
        assert aligned.world_fallback_extractor.enabled is False
    finally:
        await align_manager.stop()


async def test_catchat_adapter_world_config_places_and_resolve_methods(
    tmp_path: Path,
) -> None:
    bot = _bot_config()
    _workspace, store = _workspace_store(tmp_path, bot)
    requests: list[tuple[str, str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = (
            json.loads(request.content.decode("utf-8"))
            if request.content
            else None
        )
        requests.append((request.method, request.url.path, body))
        if request.url.path == "/internal/world/config":
            return httpx.Response(200, json={"worldStateEnabled": False})
        if request.url.path == "/internal/world/places":
            return httpx.Response(
                200,
                json={
                    "placesVersion": 4,
                    "places": [
                        {
                            "id": "wp_lab",
                            "name": "实验室",
                            "scope": "local",
                            "visibility": "open",
                            "aliases": ["学校实验室"],
                        }
                    ],
                },
            )
        if request.url.path == "/internal/world/places/resolve":
            if body and body.get("rawLocation") == "冲突":
                return httpx.Response(
                    409,
                    json={
                        "error": {
                            "code": "PLACES_VERSION_CONFLICT",
                            "message": "stale",
                            "details": {
                                "placesVersion": 5,
                                "newPlaces": [{"id": "wp_new", "name": "新地点"}],
                            },
                        }
                    },
                )
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "placesVersion": 5,
                    "place": {
                        "id": "wp_lab",
                        "name": "实验室",
                        "scope": "local",
                        "visibility": "open",
                        "aliases": ["学校实验室"],
                    },
                    "reused": True,
                    "forcedCreate": False,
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
                retry_attempts=0,
                retry_base_delay=0.0,
            )
            assert await adapter.get_world_config() == {
                "worldStateEnabled": False
            }
            places = await adapter.get_world_places()
            assert places["placesVersion"] == 4
            resolved = await adapter.resolve_world_place(
                raw_location="学校实验室",
                decision="reuse",
                place_id="wp_lab",
                expected_places_version=4,
                add_alias=True,
            )
            assert resolved["ok"] is True
            conflict = await adapter.resolve_world_place(
                {"raw_location": "冲突", "decision": "create"}
            )
            assert conflict["ok"] is False
            assert conflict["error"] == "PLACES_VERSION_CONFLICT"
            assert conflict["status"] == 409
            assert conflict["details"]["placesVersion"] == 5
            assert conflict["newPlaces"][0]["id"] == "wp_new"
        paths = [(method, path) for method, path, _ in requests]
        assert ("GET", "/internal/world/config") in paths
        assert ("GET", "/internal/world/places") in paths
        resolve_bodies = [
            body for method, path, body in requests
            if path == "/internal/world/places/resolve" and body
        ]
        assert resolve_bodies[0]["rawLocation"] == "学校实验室"
        assert resolve_bodies[0]["placeId"] == "wp_lab"
        assert resolve_bodies[0]["expectedPlacesVersion"] == 4
    finally:
        store.close()


async def test_ephemeral_runner_logs_truncated_in_reasoning_and_note_defaults_activity(
    tmp_path: Path,
) -> None:
    bot = _bot_config()
    _ws, store = _workspace_store(tmp_path / "diag", bot)
    try:
        class _ReasoningTruncatedLLM:
            def __init__(self) -> None:
                self.calls: list[dict[str, Any]] = []

            async def complete(
                self, messages: list[dict[str, Any]], **kwargs: Any
            ) -> LLMResponse:
                self.calls.append({"messages": messages, **kwargs})
                return LLMResponse(
                    content="",
                    raw_reasoning_stripped=True,
                    finish_reason="length",
                    usage=LLMUsage(prompt_tokens=20, completion_tokens=1536),
                )

        fake = _ReasoningTruncatedLLM()
        runner = EphemeralContextRunner(store=store, triage_llm=fake)
        res = await runner.decide("sys", "user", purpose="place_resolve")
        assert res is None
        assert fake.calls[0]["max_tokens"] == 1536
        audits = store.list_audit_logs(event_type="ephemeral_decision")
        assert audits
        assert audits[-1]["detail"]["error"] == "truncated_in_reasoning"

        adapter = _PlaceAdapter(places={"placesVersion": 1, "places": []})
        tools = WorldTools(adapters={"catchat": adapter}, store=store)
        ctx = TurnContext(
            channel_type="catchat_direct",
            channel_id="conv-1",
            channel_label="私聊",
            mandatory_reply=True,
            batch_events=[{"sender_type": "user", "sender_id": "u-1"}],
        )
        note_res = await tools.note_user_presence(
            location="会客厅",
            activity="",
            place_id="wp-hall",
            ctx=ctx,
        )
        assert note_res["ok"] is True
        assert adapter.note_calls[-1]["location"] == "会客厅"
        assert adapter.note_calls[-1]["activity"] == "在这里"
    finally:
        store.close()

async def test_llm_response_finish_reason_and_ephemeral_four_diagnostics(
    tmp_path: Path,
) -> None:
    import httpx

    from agent_runtime.llm_client import OpenAICompatibleClient

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "ok",
                            "reasoning_content": "hidden",
                        },
                        "finish_reason": " LENGTH ",
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            },
        )

    client = OpenAICompatibleClient(
        base_url="https://llm.example/v1/chat/completions",
        api_key="k",
        model="m",
        transport=httpx.MockTransport(handler),
    )
    try:
        response = await client.complete([{"role": "user", "content": "hi"}])
        assert response.finish_reason == "length"
        assert response.raw_reasoning_stripped is True
    finally:
        await client.aclose()

    bot = _bot_config()
    _ws, store = _workspace_store(tmp_path / "diag4", bot)
    try:
        class _FixedLLM:
            def __init__(
                self,
                *,
                content: str,
                finish_reason: str,
                reasoning: bool = False,
            ) -> None:
                self.content = content
                self.finish_reason = finish_reason
                self.reasoning = reasoning

            async def complete(
                self, messages: list[dict[str, Any]], **kwargs: Any
            ) -> LLMResponse:
                return LLMResponse(
                    content=self.content,
                    raw_reasoning_stripped=self.reasoning,
                    finish_reason=self.finish_reason,
                    usage=LLMUsage(
                        prompt_tokens=5, completion_tokens=3
                    ),
                )

        cases = [
            ("length", "", True, "truncated_in_reasoning"),
            ("length", '{"has_scene_action":', False, "truncated_json"),
            ("stop", "", False, "empty_content"),
            ("stop", "not json", False, "invalid_json"),
        ]
        for finish_reason, content, reasoning, expected in cases:
            llm = _FixedLLM(
                content=content,
                finish_reason=finish_reason,
                reasoning=reasoning,
            )
            runner = EphemeralContextRunner(
                store=store, triage_llm=llm
            )
            assert runner.timeout_seconds == 15.0
            result = await runner.decide(
                "sys", "user", purpose="diag_test"
            )
            assert result is None
            audit = store.list_audit_logs(
                event_type="ephemeral_decision"
            )[0]
            assert audit["detail"]["error"] == expected
            assert audit["detail"]["finish_reason"] == finish_reason
    finally:
        store.close()


def _contained_place_tools(
    tmp_path: Path,
    places: list[dict[str, Any]],
    *,
    area_place: dict[str, Any] | None = None,
) -> tuple[WorldTools, _PlaceAdapter, _TriageReplyLLM, SessionStore]:
    adapter = _PlaceAdapter(
        places={"placesVersion": 4, "places": places},
        resolve_responses=(
            [
                {
                    "ok": True,
                    "placesVersion": 5,
                    "place": area_place,
                    "reused": False,
                    "forcedCreate": False,
                }
            ]
            if area_place is not None
            else []
        ),
    )
    triage = _TriageReplyLLM(["not a json object"])
    tools, _ = _tools(tmp_path / "contained", adapter, triage)
    assert tools.store is not None
    return tools, adapter, triage, tools.store


async def test_l4_failed_substring_fallback_reuses_safe_and_rejects_facets(
    tmp_path: Path,
) -> None:
    lab = {
        "id": "wp_lab",
        "name": "实验室",
        "scope": "local",
        "visibility": "open",
        "aliases": [],
    }
    lib = {
        "id": "wp_lib",
        "name": "图书馆",
        "scope": "local",
        "visibility": "open",
        "aliases": [],
    }
    safe_cases = [
        ("学校实验室", lab),
        ("学校的实验室", lab),
        ("实验室", {**lab, "name": "学校实验室"}),
    ]
    for index, (raw, place) in enumerate(safe_cases):
        tools, adapter, triage, store = _contained_place_tools(
            tmp_path / f"safe-{index}", [place]
        )
        try:
            ctx = _ctx()
            result = await tools.update_my_presence(
                location=raw, activity="做实验", ctx=ctx
            )
            assert result["ok"] is True
            assert adapter.update_calls[-1]["placeId"] == "wp_lab"
            assert adapter.update_calls[-1]["placeScope"] == "local"
            # Local fallback only: no server resolve call => no alias write.
            assert adapter.resolve_calls == []
            assert len(triage.calls) == 1
            prompt_text = json.dumps(
                triage.calls[0]["messages"], ensure_ascii=False
            )
            assert "优先复用" in prompt_text
            assert "明显是不同地点" in prompt_text
            assert "create" in prompt_text
            audits = store.list_audit_logs(event_type="world_op")
            assert any(
                item["detail"].get("placeResolutionLayer")
                == "L4_substring_fallback"
                for item in audits
            )
        finally:
            store.close()

    excluded_cases = [
        ("实验室门口", lab),
        ("实验室旁边的咖啡厅", lab),
        ("图书馆停车场", lib),
    ]
    for index, (raw, place) in enumerate(excluded_cases):
        area_place = {
            "id": f"wp_area_{index}",
            "name": raw,
            "scope": "area",
            "visibility": "open",
            "aliases": [],
        }
        tools, adapter, triage, store = _contained_place_tools(
            tmp_path / f"excluded-{index}",
            [place],
            area_place=area_place,
        )
        try:
            ctx = _ctx()
            result = await tools.update_my_presence(
                location=raw, activity="路过", ctx=ctx
            )
            assert result["ok"] is True
            assert adapter.update_calls[-1]["placeScope"] == "area"
            assert adapter.resolve_calls
            resolve_call = adapter.resolve_calls[0]
            assert resolve_call["decision"] == "create"
            assert resolve_call["scope"] == "area"
            assert resolve_call.get("placeId") in {None, ""}
            assert not any(
                call.get("decision") == "reuse"
                or call.get("addAlias") is True
                for call in adapter.resolve_calls
            )
        finally:
            store.close()


async def test_update_my_presence_resolves_destination_even_when_scene_action_is_leave(
    tmp_path: Path,
) -> None:
    kitchen = {
        "id": "place:主走廊厨房",
        "name": "主走廊厨房",
        "scope": "local",
        "visibility": "open",
        "aliases": ["厨房"],
    }
    tools, adapter, triage, store = _contained_place_tools(
        tmp_path / "leave-dest", [kitchen]
    )
    try:
        ctx = _ctx()
        # Reproduces the exact D (17:22:39) call: scene_action="leave" +
        # destination="厨房". Must NOT bypass _resolve_write_place and must
        # match L3 unique alias directly without calling L4.
        result = await tools.update_my_presence(
            scene_action="leave",
            movement_state="en_route",
            destination="厨房",
            ctx=ctx,
        )
        assert result["ok"] is True
        assert adapter.update_calls[-1]["placeId"] == "place:主走廊厨房"
        assert adapter.update_calls[-1]["placeScope"] == "local"
        assert triage.calls == []
        audits = store.list_audit_logs(event_type="world_op")
        assert audits[-1]["detail"]["placeId"] == "place:主走廊厨房"
        assert audits[-1]["detail"]["placeResolutionLayer"] == "L3_unique_alias"

        # Also works when movement_state is omitted alongside leave+destination.
        result2 = await tools.update_my_presence(
            scene_action="leave",
            destination="厨房",
            ctx=ctx,
        )
        assert result2["ok"] is True
        assert adapter.update_calls[-1]["placeId"] == "place:主走廊厨房"

        # Pure leave without destination still skips place resolution.
        result3 = await tools.update_my_presence(
            scene_action="leave",
            ctx=ctx,
        )
        assert result3["ok"] is True
        assert adapter.update_calls[-1].get("placeId") is None
    finally:
        store.close()


async def test_l4_conflict_retry_falls_back_to_new_place_alias_when_retry_llm_fails(
    tmp_path: Path,
) -> None:
    bot = _bot_config(id="bot-race", account_id="bot-race", display_name="南枝")
    _workspace, store = _workspace_store(tmp_path / "race", bot)
    # First L4 decides create -> server returns 409 with newPlaces containing
    # alias "厨房". Retry L4 fails (invalid JSON), so local unique-alias fallback
    # reuses place:豪宅厨房 instead of degrading to a duplicate area place.
    triage = _TriageReplyLLM(
        [
            {
                "decision": "create",
                "canonical_name": "厨房",
                "scope": "local",
                "add_alias": True,
            },
            "not valid json",
        ]
    )

    class _ConflictAdapter:
        def __init__(self) -> None:
            self.update_calls: list[dict[str, Any]] = []
            self.resolve_calls: list[dict[str, Any]] = []

        async def get_world_places(self) -> dict[str, Any]:
            return {"placesVersion": 0, "places": []}

        async def resolve_world_place(
            self, payload: dict[str, Any]
        ) -> dict[str, Any]:
            self.resolve_calls.append(dict(payload))
            return {
                "ok": False,
                "status": 409,
                "error": "PLACES_VERSION_CONFLICT",
                "details": {
                    "placesVersion": 1,
                    "newPlaces": [
                        {
                            "id": "place:豪宅厨房",
                            "name": "豪宅厨房",
                            "scope": "local",
                            "visibility": "open",
                            "aliases": ["厨房"],
                        }
                    ],
                },
            }

        async def update_my_presence(
            self, payload: dict[str, Any]
        ) -> dict[str, Any]:
            self.update_calls.append(dict(payload))
            return {"ok": True}

    adapter = _ConflictAdapter()
    actor = SimpleNamespace(
        bot_config=bot,
        bot_id=bot.id,
        display_name=bot.display_name,
        timezone="Asia/Shanghai",
        llm_client=triage,
        triage_llm_client=triage,
        adapters={"catchat": adapter},
    )
    tools = WorldTools(
        actor=actor,
        store=store,
        ephemeral_runner=EphemeralContextRunner(actor=actor, store=store),
    )
    try:
        res = await tools.update_my_presence(
            scene_action="leave",
            movement_state="en_route",
            destination="厨房",
            ctx=_ctx(),
        )
        assert res["ok"] is True
        assert adapter.update_calls[-1]["placeId"] == "place:豪宅厨房"
        assert adapter.update_calls[-1]["placeScope"] == "local"
        assert len(triage.calls) == 2
        prompt_text = json.dumps(
            triage.calls[0]["messages"], ensure_ascii=False
        )
        assert "主走廊·厨房" in prompt_text
    finally:
        store.close()
