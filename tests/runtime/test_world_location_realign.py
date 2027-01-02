"""Tests for location-mismatch realignment fallback:
When a bot has arrived at a place, the user asks where the bot is / says they
cannot see the bot, and they are not co-located in the same physical scene,
the runtime re-fetches known open places, injects them into Zone C, and allows
the bot to move deterministically via ``update_my_presence(place_id=...)``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from agent_runtime.actor import BotActor, InboundEnvelope
from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.config import BotConfig
from agent_runtime.llm_client import LLMResponse, LLMToolCall, LLMUsage
from agent_runtime.prompt_builder import render_world_anchor
from agent_runtime.session_store import SessionStore
from agent_runtime.skill_manager import SkillManager
from agent_runtime.tool_registry import TOOL_SCHEMAS
from agent_runtime.world_fallback import (
    can_consider_place_alias_merge,
    is_bot_arrived_without_user,
    matches_location_mismatch_probe,
)


def test_matches_location_mismatch_probe_positive_and_negative() -> None:
    positives = [
        "你在哪呢？",
        "你在哪里呀",
        "你到了吗？",
        "到了吗？",
        "到了没？",
        "到哪了？",
        "怎么没看到你",
        "没看见你啊",
        "到了吗？怎么没人",
        "人呢",
        "我已经在厨房等你了，怎么没人",
        "你不在这儿吗",
        "where are you?",
        "I can't see you here",
        "Have you arrived yet?",
    ]
    for text in positives:
        assert matches_location_mismatch_probe(text) is True, f"should match: {text}"

    negatives = [
        "今天天气不错",
        "昨天你在哪吃的晚饭",
        "上次没看到你",
        "明天我们去实验室吧",
        "他去哪了呀",
        "我不在这里",
        "厨房没人洗碗",
        "晚安早点休息",
        "哈哈太好笑了",
    ]
    for text in negatives:
        assert matches_location_mismatch_probe(text) is False, f"should not match: {text}"


def test_can_consider_place_alias_merge_local_guards() -> None:
    assert (
        can_consider_place_alias_merge(
            "place:豪宅厨房", "豪宅厨房", "place:厨房", "厨房"
        )
        is True
    )
    assert (
        can_consider_place_alias_merge(
            "place:学校实验室", "学校实验室", "place:实验室", "实验室"
        )
        is True
    )
    assert (
        can_consider_place_alias_merge(
            "place:一楼厨房", "一楼厨房", "place:二楼厨房", "二楼厨房"
        )
        is False
    )
    assert (
        can_consider_place_alias_merge(
            "place:实验室门口", "实验室门口", "place:实验室", "实验室"
        )
        is False
    )
    assert (
        can_consider_place_alias_merge(
            "private:bot:room", "我的房间", "place:厨房", "厨房"
        )
        is False
    )


def test_is_bot_arrived_without_user_checks_state_and_colocation() -> None:
    arrived_alone = {
        "movementState": "present",
        "placeId": "place:主走廊厨房",
        "self": {
            "location": "主走廊厨房",
            "placeId": "place:主走廊厨房",
            "movementState": "present",
        },
        "physicalCompanions": [],
        "physicalScene": {"location": "主走廊厨房", "members": []},
        "nearbyActors": [],
        "nearbyScenes": [],
    }
    assert is_bot_arrived_without_user(arrived_alone, user_id="u1") is True

    # Already in an onsite world chat -> do not trigger.
    assert (
        is_bot_arrived_without_user(
            arrived_alone, user_id="u1", conversation_kind="world"
        )
        is False
    )

    # Still en_route -> do not trigger.
    en_route_view = {
        **arrived_alone,
        "movementState": "en_route",
        "self": {**arrived_alone["self"], "movementState": "en_route"},
    }
    assert is_bot_arrived_without_user(en_route_view, user_id="u1") is False

    # Unknown / missing location -> do not trigger.
    unknown_view = {
        "movementState": "unknown",
        "placeId": None,
        "self": {"location": "unknown", "movementState": "unknown"},
    }
    assert is_bot_arrived_without_user(unknown_view, user_id="u1") is False

    # Passive routine/home baseline (did not arrive at an explicit destination) -> do not trigger.
    routine_view = {
        **arrived_alone,
        "self": {
            **arrived_alone["self"],
            "tier": "stable",
            "confidence": "routine",
        },
    }
    assert is_bot_arrived_without_user(routine_view, user_id="u1") is False
    home_view = {
        **arrived_alone,
        "self": {
            **arrived_alone["self"],
            "tier": "stable",
            "confidence": "home",
        },
    }
    assert is_bot_arrived_without_user(home_view, user_id="u1") is False

    # User already co-located in physicalCompanions -> do not trigger.
    colocated_view = {
        **arrived_alone,
        "physicalCompanions": [
            {"actorType": "user", "actorId": "u1", "displayName": "起风了"}
        ],
    }
    assert is_bot_arrived_without_user(colocated_view, user_id="u1") is False

    # User already in nearbyActors -> do not trigger.
    nearby_view = {
        **arrived_alone,
        "nearbyActors": [
            {"actorType": "user", "actorId": "u1", "displayName": "起风了"}
        ],
    }
    assert is_bot_arrived_without_user(nearby_view, user_id="u1") is False


def test_update_my_presence_schema_exposes_place_id_and_anchor_renders_realign() -> None:
    props = TOOL_SCHEMAS["update_my_presence"][1]["properties"]
    assert "place_id" in props
    assert props["place_id"]["type"] == "string"

    world_view = {
        "movementState": "present",
        "placeId": "place:主走廊厨房",
        "self": {
            "location": "主走廊厨房",
            "activity": "在厨房等大家",
            "placeId": "place:主走廊厨房",
            "movementState": "present",
        },
    }
    anchor = render_world_anchor(
        world_view,
        realign_places=[
            {"id": "place:厨房", "name": "厨房", "aliases": ["豪宅厨房"]},
            {"id": "place:会客厅", "name": "会客厅", "aliases": []},
        ],
    )
    assert "[位置对齐兜底]" in anchor
    assert "place:厨房" in anchor
    assert "别名: 豪宅厨房" in anchor
    assert "place:会客厅" in anchor


async def _wait_until(predicate: Any, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not met before timeout")


@pytest.mark.asyncio
async def test_actor_realign_fetches_places_and_moves_via_explicit_place_id(
    tmp_path: Path,
) -> None:
    workspace = BotWorkspace(tmp_path / "ws")
    workspace.ensure_initialized()
    store = SessionStore(tmp_path / "session.sqlite")

    class _WorldAdapter:
        def __init__(self) -> None:
            self.sent: list[dict[str, Any]] = []
            self.places_calls = 0
            self.presence_updates: list[dict[str, Any]] = []
            self.world_view: dict[str, Any] = {
                "enabled": True,
                "movementState": "present",
                "placeId": "place:主走廊厨房",
                "self": {
                    "location": "主走廊厨房",
                    "activity": "在等大家",
                    "placeId": "place:主走廊厨房",
                    "movementState": "present",
                },
                "physicalCompanions": [],
                "physicalScene": None,
                "nearbyActors": [],
                "nearbyScenes": [],
            }

        async def get_world_view(self, timezone: str | None = None) -> dict[str, Any]:
            del timezone
            return dict(self.world_view)

        async def get_world_places(self) -> dict[str, Any]:
            self.places_calls += 1
            return {
                "placesVersion": 7,
                "places": [
                    {
                        "id": "place:主走廊厨房",
                        "name": "主走廊厨房",
                        "aliases": [],
                        "visibility": "open",
                        "scope": "local",
                    },
                    {
                        "id": "place:厨房",
                        "name": "厨房",
                        "aliases": ["大厅厨房"],
                        "visibility": "open",
                        "scope": "local",
                    },
                    {
                        "id": "place:市中心商业区",
                        "name": "市中心商业区",
                        "aliases": [],
                        "visibility": "open",
                        "scope": "area",
                    },
                    {
                        "id": "private:bot:room",
                        "name": "私人房间",
                        "aliases": [],
                        "visibility": "private",
                        "scope": "local",
                    },
                ],
            }

        async def update_my_presence(self, payload: dict[str, Any]) -> dict[str, Any]:
            self.presence_updates.append(dict(payload))
            return {"ok": True, "placeId": payload.get("placeId")}

        async def send_text(
            self, channel_id: str, text: str, **_: Any
        ) -> dict[str, Any]:
            self.sent.append({"channel_id": channel_id, "text": text})
            return {"ok": True, "id": f"m-{len(self.sent)}"}

    adapter = _WorldAdapter()
    captured_prompts: list[str] = []

    class _RealignLLM:
        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            **_: Any,
        ) -> LLMResponse:
            del tools
            last = messages[-1]
            content = str(last.get("content") or "")
            if last.get("role") == "user":
                captured_prompts.append(content)
                if "[位置对齐兜底]" in content and "place:厨房" in content:
                    return LLMResponse(
                        content="",
                        tool_calls=[
                            LLMToolCall(
                                id="c_realign",
                                name="update_my_presence",
                                arguments_json=json.dumps(
                                    {
                                        "movement_state": "en_route",
                                        "destination": "厨房",
                                        "place_id": "place:厨房",
                                        "eta_seconds": 5,
                                        "activity": "马上走过去找你",
                                    },
                                    ensure_ascii=False,
                                ),
                            ),
                            LLMToolCall(
                                id="c_reply_realign",
                                name="send_reply",
                                arguments_json=json.dumps(
                                    {"text": "啊我走错到旁边走廊厨房了，马上过来！"},
                                    ensure_ascii=False,
                                ),
                            ),
                        ],
                        usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                    )
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id=f"c_normal_{len(captured_prompts)}",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {"text": "好呀"}, ensure_ascii=False
                            ),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                )
            return LLMResponse(content="", tool_calls=[], usage=LLMUsage())

    cfg = BotConfig(
        id="suhe",
        account_id="suhe",
        display_name="苏禾",
        workspace_dir=workspace.root,
    )
    actor = BotActor(
        bot_config=cfg,
        workspace=workspace,
        store=store,
        skill_manager=SkillManager(workspace),
        llm_client=_RealignLLM(),
        adapters={"clawchat_dm": adapter},
        world_state_enabled=True,
    )
    try:
        await actor.start()

        # 1. Normal chat message does NOT fetch known places.
        actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="conv-dm",
                channel_label="私聊「起风了」",
                external_msg_id="m-normal",
                sender_type="user",
                sender_id="u1",
                sender_name="起风了",
                text="今晚吃什么呀",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(
            lambda: any(item["text"] == "好呀" for item in adapter.sent),
            timeout=3.0,
        )
        assert adapter.places_calls == 0
        assert "[位置对齐兜底]" not in captured_prompts[-1]

        # 2. User asks "你在哪呢？" while bot is at another place -> triggers lookup & realign!
        actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="conv-dm",
                channel_label="私聊「起风了」",
                external_msg_id="m-where",
                sender_type="user",
                sender_id="u1",
                sender_name="起风了",
                text="你在哪呢？我怎么没看到你",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(
            lambda: any("马上过来" in item["text"] for item in adapter.sent),
            timeout=3.0,
        )
        # Fetched places once for realign; update_my_presence hit L1_explicit_place_id
        # directly so it did NOT need a second get_world_places or L4 call!
        assert adapter.places_calls == 1
        assert "[位置对齐兜底]" in captured_prompts[-1]
        assert "place:厨房" in captured_prompts[-1]
        # Bot's own current place, area places, and private places must not be suggested.
        assert "- 主走廊厨房" not in captured_prompts[-1]
        assert "place:市中心商业区" not in captured_prompts[-1]
        assert "private:bot:room" not in captured_prompts[-1]
        assert len(adapter.presence_updates) == 1
        assert adapter.presence_updates[0]["placeId"] == "place:厨房"
        assert adapter.presence_updates[0]["destination"] == "厨房"
        assert adapter.presence_updates[0]["movementState"] == "en_route"

        audits = store.list_audit_logs(limit=50)
        assert any(
            row.get("event_type") == "world_location_realign_triggered"
            for row in audits
        )

        # 3. Once user IS co-located in world_view, asking "你在哪呢" does NOT re-fetch places.
        adapter.world_view["physicalCompanions"] = [
            {"actorType": "user", "actorId": "u1", "displayName": "起风了"}
        ]
        prev_sent = len(adapter.sent)
        actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="conv-dm",
                channel_label="私聊「起风了」",
                external_msg_id="m-where-colocated",
                sender_type="user",
                sender_id="u1",
                sender_name="起风了",
                text="你在哪呢",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(lambda: len(adapter.sent) > prev_sent, timeout=3.0)
        assert adapter.places_calls == 1
        assert "[位置对齐兜底]" not in captured_prompts[-1]
    finally:
        await actor.stop()
        store.close()


@pytest.mark.asyncio
async def test_realign_alias_learning_waits_for_arrival_and_confirmed_colocation(
    tmp_path: Path,
) -> None:
    """Alias learning must wait until the bot actually arrives at the target
    place AND is confirmed co-located with the asking user, passing recent
    dialogue excerpts to the ephemeral judge."""

    workspace = BotWorkspace(tmp_path / "ws")
    workspace.ensure_initialized()
    store = SessionStore(tmp_path / "session.sqlite")

    class _Adapter:
        def __init__(self) -> None:
            self.sent: list[dict[str, Any]] = []
            self.merge_calls: list[dict[str, Any]] = []
            self.world_view: dict[str, Any] = {
                "enabled": True,
                "movementState": "present",
                "placeId": "place:豪宅厨房",
                "self": {
                    "location": "豪宅厨房",
                    "activity": "在厨房等你",
                    "placeId": "place:豪宅厨房",
                    "movementState": "present",
                    "tier": "activity",
                    "confidence": "authoritative",
                },
                "physicalCompanions": [],
                "physicalScene": None,
                "nearbyActors": [],
                "nearbyScenes": [],
            }

        async def get_world_view(self, timezone: str | None = None) -> dict[str, Any]:
            del timezone
            return dict(self.world_view)

        async def get_world_places(self) -> dict[str, Any]:
            return {
                "placesVersion": 3,
                "places": [
                    {
                        "id": "place:豪宅厨房",
                        "name": "豪宅厨房",
                        "aliases": [],
                        "visibility": "open",
                        "scope": "local",
                    },
                    {
                        "id": "place:厨房",
                        "name": "厨房",
                        "aliases": [],
                        "visibility": "open",
                        "scope": "local",
                    },
                ],
            }

        async def update_my_presence(self, payload: dict[str, Any]) -> dict[str, Any]:
            if payload.get("movementState") == "en_route":
                self.world_view["movementState"] = "en_route"
                self.world_view["destinationPlaceId"] = payload.get("placeId")
                self.world_view["self"]["movementState"] = "en_route"
            return {"ok": True, "placeId": payload.get("placeId")}

        async def merge_world_place_alias(
            self, **kwargs: Any
        ) -> dict[str, Any]:
            self.merge_calls.append(dict(kwargs))
            return {"ok": True, "merged": True}

        async def send_text(
            self, channel_id: str, text: str, **_: Any
        ) -> dict[str, Any]:
            self.sent.append({"channel_id": channel_id, "text": text})
            return {"ok": True, "id": f"m-{len(self.sent)}"}

    adapter = _Adapter()
    judge_prompts: list[str] = []

    class _LLM:
        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            json_mode: bool = False,
            **_: Any,
        ) -> LLMResponse:
            del tools
            sys_text = str(messages[0].get("content") or "") if messages else ""
            user_text = str(messages[-1].get("content") or "") if messages else ""
            if "地点同义归并审核员" in sys_text:
                judge_prompts.append(user_text)
                return LLMResponse(
                    content=json.dumps(
                        {
                            "should_merge_alias": True,
                            "reason": "近期约在厨房，豪宅厨房是同一处的前缀叫法",
                        },
                        ensure_ascii=False,
                    ),
                    usage=LLMUsage(prompt_tokens=20, completion_tokens=20),
                )
            if json_mode:
                return LLMResponse(
                    content="{}",
                    usage=LLMUsage(prompt_tokens=5, completion_tokens=5),
                )
            if messages[-1].get("role") == "user":
                if "[位置对齐兜底]" in user_text:
                    return LLMResponse(
                        content="",
                        tool_calls=[
                            LLMToolCall(
                                id="c_move",
                                name="update_my_presence",
                                arguments_json=json.dumps(
                                    {
                                        "movement_state": "en_route",
                                        "destination": "厨房",
                                        "place_id": "place:厨房",
                                        "eta_seconds": 5,
                                    },
                                    ensure_ascii=False,
                                ),
                            ),
                            LLMToolCall(
                                id="c_say",
                                name="send_reply",
                                arguments_json=json.dumps(
                                    {"text": "马上走去厨房找你！"},
                                    ensure_ascii=False,
                                ),
                            ),
                        ],
                        usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                    )
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="c_greet",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {"text": "终于找到你啦！"}, ensure_ascii=False
                            ),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=10, completion_tokens=10),
                )
            return LLMResponse(content="", tool_calls=[], usage=LLMUsage())

    cfg = BotConfig(
        id="suhe",
        account_id="suhe",
        display_name="苏禾",
        workspace_dir=workspace.root,
    )
    actor = BotActor(
        bot_config=cfg,
        workspace=workspace,
        store=store,
        skill_manager=SkillManager(workspace),
        llm_client=_LLM(),
        adapters={"clawchat_dm": adapter, "clawchat_group": adapter},
        world_state_enabled=True,
    )
    try:
        await actor.start()
        # Turn 1: User asks "到了吗？" -> bot starts en_route to place:厨房.
        actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="conv-dm",
                channel_label="私聊「起风了」",
                external_msg_id="m-arrived-q",
                sender_type="user",
                sender_id="u1",
                sender_name="起风了",
                text="到了吗？我就在厨房",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(
            lambda: any("走去厨房" in item["text"] for item in adapter.sent),
            timeout=3.0,
        )
        await actor.wait_realign_alias_tasks(timeout=2.0)
        # While still en_route, MUST NOT call judge or merge yet!
        assert judge_prompts == []
        assert adapter.merge_calls == []
        assert actor._pending_realign_alias is not None

        # Turn 2: Bot arrives at place:厨房 AND user u1 is confirmed co-located!
        adapter.world_view = {
            "enabled": True,
            "movementState": "present",
            "placeId": "place:厨房",
            "self": {
                "location": "厨房",
                "activity": "在厨房聊天",
                "placeId": "place:厨房",
                "movementState": "present",
                "tier": "activity",
                "confidence": "authoritative",
            },
            "physicalCompanions": [
                {"actorType": "user", "actorId": "u1", "displayName": "起风了"}
            ],
            "physicalScene": None,
            "nearbyActors": [],
            "nearbyScenes": [],
        }
        actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_group",
                channel_id="conv-world-kitchen",
                channel_label="📍 厨房",
                conversation_kind="world",
                external_msg_id="m-arrived-world",
                sender_type="user",
                sender_id="u1",
                sender_name="起风了",
                text="总算见到你啦",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(
            lambda: any("终于找到你啦" in item["text"] for item in adapter.sent),
            timeout=3.0,
        )
        await actor.wait_realign_alias_tasks(timeout=3.0)
        assert len(judge_prompts) == 1
        assert "豪宅厨房" in judge_prompts[0]
        assert "厨房" in judge_prompts[0]
        assert "到了吗" in judge_prompts[0]
        assert adapter.merge_calls == [
            {
                "source_place_id": "place:豪宅厨房",
                "target_place_id": "place:厨房",
            }
        ]
    finally:
        await actor.stop()
        store.close()


@pytest.mark.asyncio
async def test_realign_alias_learning_skipped_when_arrival_not_colocated(
    tmp_path: Path,
) -> None:
    """If the bot arrives at the target place and the asking user is STILL not
    there, do not call the alias judge or merge the place."""

    workspace = BotWorkspace(tmp_path / "ws")
    workspace.ensure_initialized()
    store = SessionStore(tmp_path / "session.sqlite")

    class _Adapter:
        def __init__(self) -> None:
            self.sent: list[dict[str, Any]] = []
            self.merge_calls: list[dict[str, Any]] = []
            self.world_view: dict[str, Any] = {
                "enabled": True,
                "movementState": "present",
                "placeId": "place:厨房",
                "self": {
                    "location": "厨房",
                    "activity": "在厨房",
                    "placeId": "place:厨房",
                    "movementState": "present",
                    "tier": "activity",
                    "confidence": "authoritative",
                },
                "physicalCompanions": [],
                "physicalScene": None,
                "nearbyActors": [],
                "nearbyScenes": [],
            }

        async def get_world_view(self, timezone: str | None = None) -> dict[str, Any]:
            del timezone
            return dict(self.world_view)

        async def merge_world_place_alias(
            self, **kwargs: Any
        ) -> dict[str, Any]:
            self.merge_calls.append(dict(kwargs))
            return {"ok": True, "merged": True}

        async def send_text(
            self, channel_id: str, text: str, **_: Any
        ) -> dict[str, Any]:
            self.sent.append({"channel_id": channel_id, "text": text})
            return {"ok": True, "id": f"m-{len(self.sent)}"}

    adapter = _Adapter()

    class _LLM:
        async def complete(self, *_: Any, **__: Any) -> LLMResponse:
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="c1",
                        name="send_reply",
                        arguments_json=json.dumps({"text": "我到了但没人呀"}, ensure_ascii=False),
                    )
                ],
                usage=LLMUsage(),
            )

    cfg = BotConfig(
        id="suhe",
        account_id="suhe",
        display_name="苏禾",
        workspace_dir=workspace.root,
    )
    actor = BotActor(
        bot_config=cfg,
        workspace=workspace,
        store=store,
        skill_manager=SkillManager(workspace),
        llm_client=_LLM(),
        adapters={"clawchat_dm": adapter},
        world_state_enabled=True,
    )
    # Seed a pending realign from 豪宅厨房 -> 厨房 for user u1.
    actor._pending_realign_alias = {
        "source_place_id": "place:豪宅厨房",
        "source_name": "豪宅厨房",
        "target_place_id": "place:厨房",
        "target_name": "厨房",
        "user_id": "u1",
        "excerpts": ["起风了: 到了吗？"],
        "channel_type": "clawchat_dm",
        "channel_id": "conv-dm",
        "created_at_ms": 9_999_999_999_999,
    }
    try:
        await actor.start()
        actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="conv-dm",
                channel_label="私聊「起风了」",
                external_msg_id="m-still-alone",
                sender_type="user",
                sender_id="u1",
                sender_name="起风了",
                text="嗯好",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(lambda: len(adapter.sent) >= 1, timeout=3.0)
        await actor.wait_realign_alias_tasks(timeout=2.0)
        assert actor._pending_realign_alias is None
        assert adapter.merge_calls == []
    finally:
        await actor.stop()
        store.close()
