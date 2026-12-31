"""Regression tests for the main-branch runtime review fixes."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runtime import runtime_overrides
from agent_runtime.actor import BotActor
from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.channels.base import (
    CHANNEL_DIRECT,
    InboundEnvelope,
)
from agent_runtime.config import (
    BotConfig,
    HeartbeatConfig,
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    SkillsPolicyConfig,
    SocialDriveConfig,
)
from agent_runtime.group_triage import (
    TRIAGE_JSON_SCHEMA,
    GroupTriageEngine,
    TriageDecision,
)
from agent_runtime.heartbeat import (
    IdleHeartbeatEngine,
    _feed_post_threshold,
    _pending_counts,
    _proactive_dm_threshold,
    heartbeat_pending_action,
    settle_heartbeat_event,
)
from agent_runtime.llm_client import LLMResponse, LLMToolCall, LLMUsage
from agent_runtime.memory_curator import MemoryCurator
from agent_runtime.runtime_overrides import update_bot_runtime_config
from agent_runtime.session_store import SessionStore
from agent_runtime.skill_manager import SkillManager


async def _wait_until(
    predicate: Any, timeout: float = 3.0, label: str = ""
) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        value = predicate()
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"condition not met before timeout: {label}")
        await asyncio.sleep(0.02)


def _make_bot(**overrides: Any) -> BotConfig:
    base: dict[str, Any] = {
        "id": "xiaohe",
        "display_name": "小禾",
        "account_id": "xiaohe",
        "bot_token": "test-token",
        "bio": "测试伙伴",
        "persona_template": "tech_friend",
        "timezone": "UTC",
        "heartbeat": HeartbeatConfig(
            enabled=True,
            min_interval_minutes=60,
            max_interval_minutes=240,
            quiet_hours_start="23:30",
            quiet_hours_end="08:00",
            max_daily_proactive_posts=1,
            max_daily_proactive_dms=1,
        ),
        "social": SocialDriveConfig(
            group_reply_threshold=55,
            feed_reply_threshold=60,
            turn_continuation_drive=25,
            proactive_feed_post_drive=80,
            proactive_dm_drive=80,
        ),
        "memory_curator": {"enabled": False},
    }
    base.update(overrides)
    return BotConfig(**base)


def _make_workspace_store(
    tmp_path: Path, bot: BotConfig
) -> tuple[BotWorkspace, SessionStore, SkillManager]:
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    store.create_epoch("ZONE-A-REVIEW", "", 0)
    skills = SkillManager(workspace, policy=SkillsPolicyConfig(), store=store)
    return workspace, store, skills


def _make_actor(
    tmp_path: Path,
    *,
    bot: BotConfig | None = None,
    llm_client: Any = None,
    adapters: dict[str, Any] | None = None,
    runtime_config: RuntimeConfig | None = None,
    heartbeat_engine: Any = None,
) -> tuple[BotActor, BotWorkspace, SessionStore, RuntimeConfig, BotConfig]:
    bot_cfg = bot or _make_bot()
    cfg = runtime_config or RuntimeConfig(
        control_host="127.0.0.1",
        control_port=1,
        chat_server_url="http://127.0.0.1:1",
        bots_dir=tmp_path / "bots",
        timezone="UTC",
        defaults=RuntimeDefaults(
            llm=LlmConfig(
                base_url="http://127.0.0.1:1/v1",
                model="mock-model",
                triage_model="mock-triage",
            ),
            skills=SkillsPolicyConfig(),
        ),
        bots=[bot_cfg],
    )
    if not cfg.bots:
        cfg.bots.append(bot_cfg)
    cfg.refresh_links()
    workspace, store, skills = _make_workspace_store(tmp_path, bot_cfg)
    llm = llm_client or _DummyClient()
    actor = BotActor(
        bot_config=bot_cfg,
        workspace=workspace,
        store=store,
        skill_manager=skills,
        llm_client=llm,
        adapters=adapters or {},
        runtime_config=cfg,
        read_delay_range=(0.0, 0.0),
        in_flight_wait_sec=0.0,
        heartbeat_engine=heartbeat_engine if heartbeat_engine is not None else False,
    )
    actor.llm_config = bot_cfg.resolved_llm(cfg)
    return actor, workspace, store, cfg, bot_cfg


class _DummyClient:
    def __init__(self, name: str = "client") -> None:
        self.name = name
        self.closed = False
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
        return LLMResponse(
            content=json.dumps(
                {
                    "shouldWriteDiary": True,
                    "diaryBullets": ["测试日记"],
                    "rememberedDetails": [],
                    "memoryAdditions": [],
                    "userProfileUpdates": [],
                },
                ensure_ascii=False,
            ),
            usage=LLMUsage(),
        )

    async def aclose(self) -> None:
        self.closed = True


class _SocialAdapter:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.created_posts: list[dict[str, Any]] = []
        self.liked_posts: list[str] = []
        self.conversations = [
            {"id": "dm-owner", "type": "direct", "title": "私聊「主人」"}
        ]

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
        message_id = f"sent-{len(self.sent) + 1}"
        self.sent.append(
            {
                "channel_id": channel_id,
                "text": text,
                "client_nonce": client_nonce,
                "is_autonomous": is_autonomous,
            }
        )
        return {"ok": True, "id": message_id, "message": {"id": message_id}}

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        del channel_id, is_typing

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        return {"conversationId": channel_id, "inFlightSpeakers": []}

    async def list_feed_posts(
        self, limit: int = 20, tag: str | None = None
    ) -> dict[str, Any]:
        del tag, limit
        return {"posts": []}

    async def create_feed_post(
        self,
        content: str,
        tags: list[str] | None = None,
        image_path: str | None = None,
    ) -> dict[str, Any]:
        del image_path
        post_id = f"post-{len(self.created_posts) + 1}"
        self.created_posts.append(
            {"id": post_id, "content": content, "tags": tags}
        )
        return {"ok": True, "post": {"id": post_id, "content": content}}

    async def like_feed_post(self, post_id: str) -> dict[str, Any]:
        self.liked_posts.append(post_id)
        return {"ok": True}

    async def reply_feed_post(
        self,
        post_id: str,
        content: str,
        parent_reply_id: str | None = None,
    ) -> dict[str, Any]:
        del post_id, content, parent_reply_id
        return {"ok": True, "reply": {"id": "reply-1"}}


def _fake_manager(
    config: RuntimeConfig, actor: BotActor, factory: Any
) -> SimpleNamespace:
    return SimpleNamespace(
        config=config,
        actors={config.bots[0].id: actor},
        llm_clients={config.bots[0].id: actor.llm_client},
        llm_factory=factory,
        heartbeat_engines={},
    )


# ---------------------------------------------------------------------------
# 1. LLM replacement / dynamic MemoryCurator
# ---------------------------------------------------------------------------
async def test_social_save_keeps_llm_and_dynamic_curator_tracks_changes(
    tmp_path: Path,
) -> None:
    bot = _make_bot(
        use_custom_llm=True,
        llm={"model": "model-a", "triage_model": "triage-a"},
    )
    old_client = _DummyClient("old")
    actor, _workspace, store, config, _bot_cfg = _make_actor(
        tmp_path, bot=bot, llm_client=old_client
    )
    created: list[_DummyClient] = []

    def factory(_bot: Any, _resolved: Any) -> Any:
        client = _DummyClient(f"new-{len(created)}")
        created.append(client)
        return client

    manager = _fake_manager(config, actor, factory)
    try:
        # App saves settings and always submits useCustomLlm, but effective
        # LLM config is unchanged: no replacement/close.
        await update_bot_runtime_config(
            manager,
            "xiaohe",
            {
                "useCustomLlm": True,
                "llmOverride": {
                    "model": "model-a",
                    "triageModel": "triage-a",
                },
                "social": {"groupReplyThreshold": 71},
            },
        )
        assert actor.llm_client is old_client
        assert old_client.closed is False
        assert actor.memory_curator.llm_client is old_client
        assert created == []

        # Explicit curator test client override is preserved.
        explicit = _DummyClient("explicit")
        explicit_curator = MemoryCurator(actor=actor, llm_client=explicit)

        # Real effective model change replaces the client, closes idle old
        # client, and the curator dynamically follows the new actor client.
        await update_bot_runtime_config(
            manager,
            "xiaohe",
            {
                "useCustomLlm": True,
                "llmOverride": {"model": "model-b"},
            },
        )
        assert len(created) == 1
        new_client = created[0]
        assert actor.llm_client is new_client
        assert actor.llm_config.model == "model-b"
        assert old_client.closed is True
        assert actor.memory_curator.llm_client is new_client
        assert explicit_curator.llm_client is explicit

        # During an active turn the old client stays alive until idle.
        actor._phase2_active = True
        await update_bot_runtime_config(
            manager,
            "xiaohe",
            {
                "useCustomLlm": True,
                "llmOverride": {"model": "model-c"},
            },
        )
        third = created[-1]
        assert actor.llm_client is third
        assert new_client.closed is False
        actor._phase2_active = False
        await _wait_until(
            lambda: new_client.closed is True,
            timeout=2.0,
            label="deferred old llm close",
        )
        assert actor.memory_curator.llm_client is third
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 2. Atomic config validation/persistence; heartbeat config notify
# ---------------------------------------------------------------------------
async def test_invalid_bot_config_keeps_memory_permissions_and_disk_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot = _make_bot()
    actor, _workspace, store, config, bot_cfg = _make_actor(
        tmp_path, bot=bot
    )
    manager = _fake_manager(
        config, actor, lambda _bot, _resolved: _DummyClient("new")
    )
    override_path = tmp_path / "bots" / "_runtime_overrides.json"
    try:
        actor.tool_registry.enable_shell = False
        with pytest.raises((ValueError, TypeError)):
            await update_bot_runtime_config(
                manager,
                "xiaohe",
                {
                    "social": {"groupReplyThreshold": 77},
                    "heartbeat": {
                        "minIntervalMinutes": 90,
                        "maxIntervalMinutes": 2,
                    },
                    "enableShell": True,
                },
            )
        assert bot_cfg.social.group_reply_threshold == 55
        assert bot_cfg.heartbeat.min_interval_minutes == 60
        assert bot_cfg.heartbeat.max_interval_minutes == 240
        assert actor.bot_config is bot_cfg
        assert actor.bot_config.social.group_reply_threshold == 55
        assert actor.tool_registry.enable_shell is False
        assert override_path.exists() is False

        # Invalid timezone / social range also leave everything untouched.
        for bad_payload in (
            {"timezone": "Not/AZone", "enableShell": True},
            {
                "social": {"groupReplyThreshold": 101},
                "enableShell": True,
            },
        ):
            with pytest.raises((ValueError, TypeError)):
                await update_bot_runtime_config(
                    manager, "xiaohe", bad_payload
                )
            assert bot_cfg.social.group_reply_threshold == 55
            assert actor.tool_registry.enable_shell is False
            assert override_path.exists() is False

        # Failure while writing disk must also leave memory untouched.
        def _boom(*_args: Any, **_kwargs: Any) -> Any:
            raise OSError("disk full")

        monkeypatch.setattr(
            runtime_overrides, "_save_runtime_overrides", _boom
        )
        with pytest.raises(OSError):
            await update_bot_runtime_config(
                manager,
                "xiaohe",
                {
                    "social": {"groupReplyThreshold": 80},
                    "enableShell": True,
                },
            )
        assert bot_cfg.social.group_reply_threshold == 55
        assert actor.tool_registry.enable_shell is False
        assert override_path.exists() is False
    finally:
        store.close()


async def test_valid_hot_update_publishes_and_notifies_heartbeat_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot = _make_bot()
    actor, _workspace, store, config, bot_cfg = _make_actor(
        tmp_path, bot=bot
    )
    manager = _fake_manager(
        config, actor, lambda _bot, _resolved: _DummyClient("new")
    )
    notified: list[str] = []
    engine = SimpleNamespace(
        bot_config=bot_cfg,
        notify_config_updated=lambda: notified.append("notified"),
    )
    actor.heartbeat_engine = engine
    manager.heartbeat_engines = {bot_cfg.id: engine}
    try:
        result = await update_bot_runtime_config(
            manager,
            "xiaohe",
            {
                "social": {"groupReplyThreshold": 72},
                "heartbeat": {
                    "minIntervalMinutes": 12,
                    "maxIntervalMinutes": 18,
                    "quietHoursStart": "22:30",
                    "quietHoursEnd": "07:15",
                    "maxDailyProactivePosts": 2,
                },
                "enableShell": True,
            },
        )
        assert result["bots"][0]["social"]["groupReplyThreshold"] == 72
        assert bot_cfg.social.group_reply_threshold == 72
        assert bot_cfg.heartbeat.min_interval_minutes == 12
        assert bot_cfg.heartbeat.max_interval_minutes == 18
        assert bot_cfg.heartbeat.quiet_hours_start == "22:30"
        assert bot_cfg.heartbeat.quiet_hours_end == "07:15"
        assert bot_cfg.heartbeat.max_daily_proactive_posts == 2
        assert actor.bot_config.heartbeat.min_interval_minutes == 12
        assert actor.tool_registry.enable_shell is True
        assert engine.bot_config is bot_cfg
        assert notified == ["notified"]
        _ = monkeypatch
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 3. Queued heartbeat placeholder settlement and stay_silent release
# ---------------------------------------------------------------------------
class _HeartbeatDecisionLLM:
    def __init__(
        self, action: str, impulse: int = 95, reason: str = "真实生活灵感"
    ) -> None:
        self.action = action
        self.impulse = impulse
        self.reason = reason
        self.calls = 0

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        del messages, tools, json_mode, model_override
        self.calls += 1
        return LLMResponse(
            content=json.dumps(
                {
                    "action": self.action,
                    "impulse": self.impulse,
                    "reason": self.reason,
                },
                ensure_ascii=False,
            ),
            usage=LLMUsage(),
        )


class _HeartbeatPhaseLLM:
    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        del json_mode, model_override
        self.calls.append(
            {"messages": messages, "tools": tools, "mode": self.mode}
        )
        if tools is None:
            return LLMResponse(
                content=json.dumps(
                    {"interest_score": 0, "relevance_score": 0,
                     "social_fit": "irrelevant", "action": "silent",
                     "reason": "summary"},
                    ensure_ascii=False,
                ),
                usage=LLMUsage(),
            )
        last = messages[-1] if messages else {}
        if last.get("role") == "tool":
            return LLMResponse(content="", usage=LLMUsage())
        if self.mode == "silent":
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="hb-silent",
                        name="stay_silent",
                        arguments_json=json.dumps(
                            {"reason": "不想发"}, ensure_ascii=False
                        ),
                    )
                ],
                usage=LLMUsage(),
            )
        if self.mode == "post":
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="hb-post",
                        name="create_feed_post",
                        arguments_json=json.dumps(
                            {"content": "今天咖啡不错"}, ensure_ascii=False
                        ),
                    )
                ],
                usage=LLMUsage(),
            )
        if self.mode == "dm":
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="hb-dm",
                        name="send_reply",
                        arguments_json=json.dumps(
                            {"text": "在忙吗？"}, ensure_ascii=False
                        ),
                    )
                ],
                usage=LLMUsage(),
            )
        return LLMResponse(content="", usage=LLMUsage())


async def test_heartbeat_stay_silent_releases_quota_real_post_settles_once(
    tmp_path: Path,
) -> None:
    bot = _make_bot()
    adapter = _SocialAdapter()
    phase_silent = _HeartbeatPhaseLLM("silent")
    actor, _workspace, store, _config, _bot = _make_actor(
        tmp_path,
        bot=bot,
        llm_client=phase_silent,
        adapters={
            "feed": adapter,
            "catchat": adapter,
            CHANNEL_DIRECT: adapter,
            "clawchat_dm": adapter,
            "clawchat": adapter,
        },
        heartbeat_engine=False,
    )
    now_dt = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
    decision = _HeartbeatDecisionLLM("post_feed", impulse=95)
    engine = IdleHeartbeatEngine(
        actor=actor,
        llm_client=decision,
        recent_activity_cooldown_seconds=0.0,
        now_func=lambda: now_dt.timestamp(),
    )
    try:
        await actor.start()
        actor.heartbeat_engine = False
        # Turn 1: Phase 2 chooses stay_silent -> placeholder released,
        # no official daily quota is consumed.
        first = await engine.run_once(now_dt=now_dt)
        assert first["action"] == "post_feed"
        assert first["queued"] is True
        assert first["executed"] is False
        event_id = str(first["event_id"])
        assert heartbeat_pending_action(store, event_id) == "post_feed"
        await _wait_until(
            lambda: heartbeat_pending_action(store, event_id) is None,
            timeout=3.0,
            label="silent release placeholder",
        )
        assert adapter.created_posts == []
        assert int(store.get_state("heartbeat_daily_posts", "0") or 0) == 0
        assert _pending_counts(store, "2026-01-15") == (0, 0)

        # Turn 2: Phase 2 really posts -> placeholder settles exactly once.
        phase_post = _HeartbeatPhaseLLM("post")
        actor.llm_client = phase_post
        second = await engine.run_once(now_dt=now_dt)
        assert second["action"] == "post_feed"
        assert second["queued"] is True
        second_id = str(second["event_id"])
        await _wait_until(
            lambda: bool(adapter.created_posts)
            and heartbeat_pending_action(store, second_id) is None,
            timeout=3.0,
            label="real post settlement",
        )
        assert adapter.created_posts[-1]["content"] == "今天咖啡不错"
        assert store.get_state("heartbeat_daily_posts") == "1"
        # Idempotent: settling the same event id again does nothing.
        assert settle_heartbeat_event(store, second_id) is None
        assert store.get_state("heartbeat_daily_posts") == "1"
        # Turn 3: official cap now blocks post_feed.
        calls_before = decision.calls
        third = await engine.run_once(now_dt=now_dt)
        assert third["action"] == "do_nothing"
        assert third["executed"] is False
        assert third.get("gate_reason") == "daily_post_limit"
        assert decision.calls == calls_before + 1
        assert len(adapter.created_posts) == 1

        # Turn 4: proactive DM settles only after send_reply succeeds.
        dm_seed_seq, _inserted = store.append_event(
            channel_type=CHANNEL_DIRECT,
            channel_id="dm-owner",
            channel_label="私聊「主人」",
            role="user",
            sender_type="user",
            sender_id="owner",
            sender_name="主人",
            content="晚上好",
            ts=int(now_dt.timestamp() * 1000) - 1000,
        )
        store.advance_watermark(int(dm_seed_seq))
        dm_decision = _HeartbeatDecisionLLM("proactive_dm", impulse=95)
        engine._llm_override = dm_decision
        phase_dm = _HeartbeatPhaseLLM("dm")
        actor.llm_client = phase_dm
        dm_result = await engine.run_once(now_dt=now_dt)
        assert dm_result["action"] == "proactive_dm"
        assert dm_result["queued"] is True
        dm_id = str(dm_result["event_id"])
        await _wait_until(
            lambda: bool(adapter.sent)
            and heartbeat_pending_action(store, dm_id) is None,
            timeout=3.0,
            label="real dm settlement",
        )
        assert adapter.sent[-1]["text"] == "在忙吗？"
        assert store.get_state("heartbeat_daily_dms") == "1"
    finally:
        await actor.stop()
        store.close()


# ---------------------------------------------------------------------------
# 4. like_only target_post_id scoping
# ---------------------------------------------------------------------------
async def test_feed_like_only_requires_single_or_explicit_target(
    tmp_path: Path,
) -> None:
    bot = _make_bot()
    adapter = _SocialAdapter()
    actor, _workspace, store, _config, _bot = _make_actor(
        tmp_path, bot=bot, adapters={"feed": adapter}, heartbeat_engine=False
    )
    try:
        two_posts = [
            {"meta": {"post_id": "post-1"}},
            {"meta": {"post_id": "post-2"}},
        ]
        one_post = [{"meta": {"post_id": "post-9"}}]
        # Explicit valid target -> only that post.
        liked = await actor._handle_feed_like_only(
            two_posts, adapter, target_post_id="post-2"
        )
        assert liked == ["post-2"]
        assert adapter.liked_posts == ["post-2"]
        # Explicit invalid target -> no like.
        assert (
            await actor._handle_feed_like_only(
                two_posts, adapter, target_post_id="post-404"
            )
            == []
        )
        # Multi-post batch without target -> no likes (never spray all).
        assert await actor._handle_feed_like_only(two_posts, adapter) == []
        # Single-post batch without target -> auto infer that one post.
        assert await actor._handle_feed_like_only(one_post, adapter) == [
            "post-9"
        ]
        assert adapter.liked_posts == ["post-2", "post-9"]

        schema = TRIAGE_JSON_SCHEMA["properties"]
        assert "target_post_id" in schema
        decision = TriageDecision.model_validate(
            {
                "interest_score": 40,
                "relevance_score": 40,
                "social_fit": "good_addition",
                "action": "like_only",
                "reason": "只赞第二条",
                "target_post_id": "post-2",
            }
        )
        assert decision.target_post_id == "post-2"
        engine = GroupTriageEngine()
        prompts: list[str] = []

        class _LikeLLM:
            async def complete(
                self, messages: list[dict[str, Any]], **kwargs: Any
            ) -> LLMResponse:
                del kwargs
                prompts.append(json.dumps(messages, ensure_ascii=False))
                return LLMResponse(
                    content=json.dumps(
                        {
                            "interest_score": 40,
                            "relevance_score": 40,
                            "social_fit": "good_addition",
                            "action": "like_only",
                            "reason": "点个赞",
                            "target_post_id": "post-2",
                        },
                        ensure_ascii=False,
                    ),
                    usage=LLMUsage(),
                )

        batch_events = [
            {
                "sender_name": "甲",
                "content": "第一条动态",
                "meta": {"post_id": "post-1"},
            },
            {
                "sender_name": "乙",
                "content": "第二条动态",
                "meta": {"post_id": "post-2"},
            },
        ]
        parsed, speak = await engine.evaluate(
            workspace=None,
            recent_events=[],
            batch_events=batch_events,
            channel_type="feed",
            social_context={},
            threshold=60,
            llm=_LikeLLM(),
        )
        assert parsed.target_post_id == "post-2"
        assert speak is False
        prompt_text = "\n".join(prompts)
        assert "target_post_id" in prompt_text
        assert "post-1" in prompt_text and "post-2" in prompt_text
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 5. Smooth drive threshold curves
# ---------------------------------------------------------------------------
def test_heartbeat_drive_thresholds_are_strictly_monotonic_without_plateaus() -> None:
    drives = [70, 75, 87, 100]
    feed_values = [_feed_post_threshold(d) for d in drives]
    dm_values = [_proactive_dm_threshold(d) for d in drives]
    assert [_feed_post_threshold(d) for d in (25, 100)] == [75.0, 25.0]
    assert [_proactive_dm_threshold(d) for d in (15, 100)] == [85.0, 35.0]
    assert feed_values == pytest.approx([45.0, 125 / 3, 101 / 3, 25.0])
    assert dm_values == pytest.approx(
        [
            85.0 - 55 * 50 / 85,
            85.0 - 60 * 50 / 85,
            85.0 - 72 * 50 / 85,
            35.0,
        ]
    )
    for values in (feed_values, dm_values):
        assert all(
            values[index] > values[index + 1]
            for index in range(len(values) - 1)
        )


# ---------------------------------------------------------------------------
# 6. Independent action availability / prompt exposure
# ---------------------------------------------------------------------------
def _browse_capture_engine(
    tmp_path: Path, *, posts_used: int, dms_used: int
) -> tuple[IdleHeartbeatEngine, list[str], Any, SessionStore]:
    bot = _make_bot()
    workspace, store, _skills = _make_workspace_store(tmp_path, bot)
    store.set_state("heartbeat_daily_date", "2026-01-15")
    store.set_state("heartbeat_daily_posts", str(posts_used))
    store.set_state("heartbeat_daily_dms", str(dms_used))
    events: list[Any] = []

    class _Actor:
        def __init__(self) -> None:
            self.store = store
            self.workspace = workspace
            self.bot_config = bot
            self.events = events
            self.adapters: dict[str, Any] = {}

        def effective_timezone(self) -> str:
            return "UTC"

        def ingest_event(self, envelope: Any) -> tuple[int, bool]:
            self.events.append(envelope)
            return len(self.events), True

    prompts: list[str] = []

    class _BrowseLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def complete(
            self, messages: list[dict[str, Any]], **kwargs: Any
        ) -> LLMResponse:
            del kwargs
            self.calls += 1
            prompts.append(json.dumps(messages, ensure_ascii=False))
            return LLMResponse(
                content=json.dumps(
                    {
                        "action": "browse_feed",
                        "impulse": 95,
                        "reason": "看看大家",
                    },
                    ensure_ascii=False,
                ),
                usage=LLMUsage(),
            )

    engine = IdleHeartbeatEngine(
        actor=_Actor(),
        llm_client=_BrowseLLM(),
        recent_activity_cooldown_seconds=0.0,
    )
    return engine, prompts, events, store


async def test_action_availability_keeps_browse_and_hides_full_actions(
    tmp_path: Path,
) -> None:
    now_dt = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
    engine, prompts, events, store = _browse_capture_engine(
        tmp_path / "full", posts_used=1, dms_used=1
    )
    try:
        result = await engine.run_once(now_dt=now_dt)
        assert result["action"] == "browse_feed"
        assert result["executed"] is True
        assert len(events) == 1
        prompt = prompts[-1]
        assert "browse_feed" in prompt
        assert "post_feed" not in prompt
        assert "proactive_dm" not in prompt
    finally:
        store.close()

    # Post quota full but DM still available: only post_feed is hidden.
    engine2, prompts2, events2, store2 = _browse_capture_engine(
        tmp_path / "post-full", posts_used=1, dms_used=0
    )
    try:
        result2 = await engine2.run_once(now_dt=now_dt)
        assert result2["action"] == "browse_feed"
        assert len(events2) == 1
        prompt2 = prompts2[-1]
        assert "proactive_dm" in prompt2
        assert "post_feed" not in prompt2
    finally:
        store2.close()

    # Both drives zero still leaves browse_feed available instead of exiting.
    bot3 = _make_bot(
        social=SocialDriveConfig(
            proactive_feed_post_drive=0,
            proactive_dm_drive=0,
        )
    )
    workspace3, store3, _skills3 = _make_workspace_store(
        tmp_path / "zero-drive", bot3
    )
    events3: list[Any] = []

    class _ZeroActor:
        def __init__(self) -> None:
            self.store = store3
            self.workspace = workspace3
            self.bot_config = bot3
            self.adapters: dict[str, Any] = {}
            self.events = events3

        def effective_timezone(self) -> str:
            return "UTC"

        def ingest_event(self, envelope: Any) -> tuple[int, bool]:
            self.events.append(envelope)
            return len(self.events), True

    class _BrowseOnlyLLM:
        def __init__(self) -> None:
            self.prompts: list[str] = []

        async def complete(
            self, messages: list[dict[str, Any]], **kwargs: Any
        ) -> LLMResponse:
            del kwargs
            self.prompts.append(json.dumps(messages, ensure_ascii=False))
            return LLMResponse(
                content=json.dumps(
                    {
                        "action": "browse_feed",
                        "impulse": 90,
                        "reason": "逛逛",
                    },
                    ensure_ascii=False,
                ),
                usage=LLMUsage(),
            )

    llm3 = _BrowseOnlyLLM()
    engine3 = IdleHeartbeatEngine(
        actor=_ZeroActor(),
        llm_client=llm3,
        recent_activity_cooldown_seconds=0.0,
    )
    try:
        result3 = await engine3.run_once(now_dt=now_dt)
        assert result3["action"] == "browse_feed"
        assert result3["executed"] is True
        assert llm3.prompts
        assert "post_feed" not in llm3.prompts[-1]
        assert "proactive_dm" not in llm3.prompts[-1]
    finally:
        store3.close()


# ---------------------------------------------------------------------------
# 7. Mixed human mandatory + heartbeat batch handling
# ---------------------------------------------------------------------------
class _MixedPhaseLLM:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        del json_mode, model_override
        if tools is None:
            return LLMResponse(
                content=json.dumps(
                    {
                        "interest_score": 0,
                        "relevance_score": 0,
                        "social_fit": "irrelevant",
                        "action": "silent",
                        "reason": "summary",
                    },
                    ensure_ascii=False,
                ),
                usage=LLMUsage(),
            )
        self.prompts.append(json.dumps(messages, ensure_ascii=False))
        last = messages[-1] if messages else {}
        if last.get("role") == "tool":
            return LLMResponse(content="", usage=LLMUsage())
        return LLMResponse(
            content="",
            tool_calls=[
                LLMToolCall(
                    id="mixed-reply",
                    name="send_reply",
                    arguments_json=json.dumps(
                        {"text": "真人请求优先回复"}, ensure_ascii=False
                    ),
                )
            ],
            usage=LLMUsage(),
        )


async def test_mixed_human_and_heartbeat_batch_keeps_mandatory_in_both_orders(
    tmp_path: Path,
) -> None:
    for order in ("heartbeat-first", "human-first"):
        bot = _make_bot()
        adapter = _SocialAdapter()
        llm = _MixedPhaseLLM()
        actor, _workspace, store, _config, _bot = _make_actor(
            tmp_path / order,
            bot=bot,
            llm_client=llm,
            adapters={CHANNEL_DIRECT: adapter, "catchat": adapter, "cli": adapter},
            heartbeat_engine=False,
        )
        try:
            today = "2026-01-15"
            store.set_state(
                "heartbeat_pending_events",
                {
                    "hb_mixed": {
                        "action": "proactive_dm",
                        "date": today,
                        "ts": 1,
                    }
                },
            )
            heartbeat_env = InboundEnvelope(
                channel=CHANNEL_DIRECT,
                channel_id="dm-owner",
                channel_label="私聊「主人」",
                external_msg_id="hb-mixed-1",
                sender_name="自主生活心跳",
                event_type="heartbeat.proactive_dm",
                is_direct_addressed=False,
                text="[自主生活心跳] action=proactive_dm impulse=90",
                meta={
                    "heartbeat_action": "proactive_dm",
                    "heartbeat_event_id": "hb_mixed",
                    "heartbeat_date": today,
                    "impulse": 90,
                },
            )
            human_env = InboundEnvelope(
                channel=CHANNEL_DIRECT,
                channel_id="dm-owner",
                channel_label="私聊「主人」",
                external_msg_id="human-mixed-1",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="帮我看看今天的安排",
                is_mandatory_reply=True,
            )
            envelopes = (
                [heartbeat_env, human_env]
                if order == "heartbeat-first"
                else [human_env, heartbeat_env]
            )
            for envelope in envelopes:
                actor.ingest_event(envelope)
            await actor._process_pending_batches()
            assert adapter.sent
            assert adapter.sent[-1]["text"] == "真人请求优先回复"
            prompt_text = "\n".join(llm.prompts)
            assert "帮我看看今天的安排" in prompt_text
            assert "trigger=mandatory" in prompt_text
            assert "was_mentioned=true" in prompt_text
            assert "[自主生活心跳 proactive_dm]" not in prompt_text
            assert heartbeat_pending_action(store, "hb_mixed") is None
            assert int(store.get_state("heartbeat_daily_dms", "0") or 0) == 0
        finally:
            store.close()


# ---------------------------------------------------------------------------
# 8. Internal reason only in audit; wake loop on config change
# ---------------------------------------------------------------------------
async def test_heartbeat_reason_only_written_to_audit_not_session_content(
    tmp_path: Path,
) -> None:
    bot = _make_bot()
    adapter = _SocialAdapter()
    actor, _workspace, store, _config, _bot = _make_actor(
        tmp_path,
        bot=bot,
        llm_client=_HeartbeatPhaseLLM("silent"),
        adapters={"feed": adapter, "catchat": adapter},
        heartbeat_engine=False,
    )
    secret_reason = "内部审计理由-绝不进入正文"
    decision = _HeartbeatDecisionLLM(
        "post_feed", impulse=95, reason=secret_reason
    )
    now_dt = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
    engine = IdleHeartbeatEngine(
        actor=actor,
        llm_client=decision,
        recent_activity_cooldown_seconds=0.0,
    )
    try:
        result = await engine.run_once(now_dt=now_dt)
        assert result["queued"] is True
        events = store.fetch_unprocessed(0)
        heartbeat_events = [
            event
            for event in events
            if str(event.get("external_msg_id") or "").startswith("hb_")
        ]
        assert heartbeat_events
        event = heartbeat_events[-1]
        assert secret_reason not in str(event.get("content") or "")
        assert secret_reason not in json.dumps(
            event.get("meta"), ensure_ascii=False
        )
        # Reason is preserved only in audit logs.
        audit_text = json.dumps(
            [dict(log) for log in store.list_audit_logs("heartbeat_tick")],
            ensure_ascii=False,
        )
        assert secret_reason in audit_text
    finally:
        store.close()


async def test_heartbeat_wake_event_interrupts_long_sleep_for_reschedule(
    tmp_path: Path,
) -> None:
    bot = _make_bot()
    workspace, store, _skills = _make_workspace_store(tmp_path, bot)
    events: list[Any] = []
    now_dt = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)

    class _FakeActor:
        def __init__(self) -> None:
            self.store = store
            self.workspace = workspace
            self.bot_config = bot
            self.adapters: dict[str, Any] = {}
            self.events = events

        def effective_timezone(self) -> str:
            return "UTC"

        def ingest_event(self, envelope: Any) -> tuple[int, bool]:
            self.events.append(envelope)
            return len(self.events), True

    class _NoopLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def complete(
            self, messages: list[dict[str, Any]], **kwargs: Any
        ) -> LLMResponse:
            del kwargs, messages
            self.calls += 1
            return LLMResponse(
                content=json.dumps(
                    {
                        "action": "do_nothing",
                        "impulse": 0,
                        "reason": "安静",
                    },
                    ensure_ascii=False,
                ),
                usage=LLMUsage(),
            )

    llm = _NoopLLM()
    engine = IdleHeartbeatEngine(
        actor=_FakeActor(),
        llm_client=llm,
        interval_seconds=3600.0,
        recent_activity_cooldown_seconds=0.0,
        now_func=lambda: now_dt.timestamp(),
    )
    engine.start()
    try:
        await asyncio.sleep(0.03)
        assert llm.calls == 0
        engine.interval_seconds = 0.02
        engine.notify_config_updated()
        await _wait_until(
            lambda: llm.calls >= 1,
            timeout=1.0,
            label="wake reschedules short delay",
        )
    finally:
        await engine.stop()
        store.close()
