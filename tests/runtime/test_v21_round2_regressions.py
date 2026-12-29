from __future__ import annotations

import asyncio
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runtime import launcher
from agent_runtime.actor import BotActor
from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.channels.base import InboundEnvelope
from agent_runtime.config import (
    BotConfig,
    HeartbeatConfig,
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    SkillsPolicyConfig,
    SocialDriveConfig,
)
from agent_runtime.heartbeat import IdleHeartbeatEngine
from agent_runtime.llm_client import LLMResponse, LLMToolCall, LLMUsage
from agent_runtime.main import AgentRuntimeManager
from agent_runtime.session_store import SessionStore
from agent_runtime.skill_manager import SkillManager
from agent_runtime.slash_commands import SlashCommandEngine


async def _wait_until(predicate: Any, timeout: float = 6.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.02)


class _HeartbeatFakeActor:
    def __init__(self, store: SessionStore, workspace: BotWorkspace, bot: BotConfig) -> None:
        self.store = store
        self.workspace = workspace
        self.bot_config = bot
        self.events: list[InboundEnvelope] = []
        self.adapters: dict[str, Any] = {}
        self._phase2_active = False
        self._turn_lock: Any = None
        self.current_turn_context: Any = None

    def effective_timezone(self) -> str:
        return self.bot_config.timezone or "UTC"

    def ingest_event(self, envelope: Any) -> tuple[int, bool]:
        if not isinstance(envelope, InboundEnvelope):
            envelope = InboundEnvelope.model_validate(envelope)
        self.events.append(envelope)
        return len(self.events), True


class _DecisionLLM:
    def __init__(self, impulse: int) -> None:
        self.impulse = impulse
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
                    "action": "browse_feed",
                    "impulse": self.impulse,
                    "reason": "round2 browse gate",
                },
                ensure_ascii=False,
            ),
            usage=LLMUsage(),
        )


async def test_browse_feed_gate_respects_high_feed_reply_threshold(
    tmp_path: Path,
) -> None:
    bot = BotConfig(
        id="xiaohe",
        display_name="小禾",
        account_id="xiaohe",
        bot_token="test-token",
        bio="测试伙伴",
        persona_template="tech_friend",
        timezone="UTC",
        heartbeat=HeartbeatConfig(
            enabled=True,
            quiet_hours_start="23:30",
            quiet_hours_end="08:00",
        ),
        social=SocialDriveConfig(
            feed_reply_threshold=80,
            proactive_feed_post_drive=25,
            proactive_dm_drive=15,
        ),
    )
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    actor = _HeartbeatFakeActor(store, workspace, bot)
    now = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
    try:
        low_llm = _DecisionLLM(65)
        low_engine = IdleHeartbeatEngine(
            actor=actor,
            llm_client=low_llm,
            recent_activity_cooldown_seconds=0.0,
        )
        blocked = await low_engine.run_once(now_dt=now)
        assert blocked["action"] == "do_nothing"
        assert blocked["requested_action"] == "browse_feed"
        assert blocked["executed"] is False
        assert blocked["gated"] is True
        assert blocked["gate_reason"] == "impulse_below_threshold"
        assert actor.events == []
        assert low_llm.calls == 1

        high_llm = _DecisionLLM(82)
        high_engine = IdleHeartbeatEngine(
            actor=actor,
            llm_client=high_llm,
            recent_activity_cooldown_seconds=0.0,
        )
        allowed = await high_engine.run_once(now_dt=now)
        assert allowed["action"] == "browse_feed"
        assert allowed["executed"] is True
        assert high_llm.calls == 1
        assert len(actor.events) == 1
        envelope = actor.events[0]
        assert envelope.channel == "feed"
        assert envelope.channel_id == "public_feed"
        assert envelope.event_type == "heartbeat.browse_feed"
        assert envelope.meta["impulse"] == 82
    finally:
        store.close()


class _FakeReminderScheduler:
    def __init__(self, reminders: list[dict[str, Any]]) -> None:
        self.reminders = [dict(item) for item in reminders]
        self.cancelled: list[str] = []

    def list_reminders(
        self, include_inactive: bool = False
    ) -> list[dict[str, Any]]:
        if include_inactive:
            return [dict(item) for item in self.reminders]
        return [
            dict(item)
            for item in self.reminders
            if str(item.get("status", "active")) == "active"
        ]

    async def cancel_reminder(self, reminder_id: str) -> dict[str, Any]:
        self.cancelled.append(reminder_id)
        for item in self.reminders:
            if str(item.get("id")) == str(reminder_id):
                item["status"] = "cancelled"
                return dict(item)
        return {}


def _slash_actor(scheduler: _FakeReminderScheduler) -> Any:
    bot = SimpleNamespace(
        id="xiaohe",
        account_id="xiaohe",
        display_name="小禾",
    )
    return SimpleNamespace(
        bot_id="xiaohe",
        display_id="xiaohe",
        display_name="小禾",
        bot_config=bot,
        reminder_scheduler=scheduler,
        store=None,
    )


async def test_reminder_cancel_permissions_group_cross_dm_admin_and_owner() -> None:
    reminders = [
        {
            "id": "rem-dm",
            "status": "active",
            "channel": "clawchat_dm",
            "channel_id": "dm-owner",
            "content": "喝水",
        }
    ]
    scheduler = _FakeReminderScheduler(reminders)
    engine = SlashCommandEngine(actor=_slash_actor(scheduler))

    group_denied = await engine.execute(
        "xiaohe",
        "/reminders cancel rem-dm",
        user_id="u2",
        user_role="user",
        convId="group-1",
        conversationType="group",
    )
    assert group_denied["ok"] is False
    assert group_denied["title"] == "无权限"
    assert group_denied["message"] == "仅管理员或私聊本人可取消该提醒"
    assert scheduler.cancelled == []

    cross_dm_denied = await engine.execute(
        "xiaohe",
        "/reminders cancel rem-dm",
        user_id="u2",
        user_role="user",
        convId="dm-other",
        conversationType="direct",
    )
    assert cross_dm_denied["ok"] is False
    assert cross_dm_denied["title"] == "无权限"
    assert cross_dm_denied["message"] == "仅管理员或私聊本人可取消该提醒"
    assert scheduler.cancelled == []

    owner_allowed = await engine.execute(
        "xiaohe",
        "/reminders cancel rem-dm",
        user_id="u2",
        user_role="user",
        convId="dm-owner",
        conversationType="direct",
    )
    assert owner_allowed["ok"] is True
    assert scheduler.cancelled == ["rem-dm"]

    admin_scheduler = _FakeReminderScheduler(reminders)
    admin_engine = SlashCommandEngine(actor=_slash_actor(admin_scheduler))
    admin_allowed = await admin_engine.execute(
        "xiaohe",
        "/reminders cancel rem-dm",
        user_id="admin",
        user_role="admin",
        convId="group-1",
        conversationType="group",
    )
    assert admin_allowed["ok"] is True
    assert admin_scheduler.cancelled == ["rem-dm"]


class _GroupRecordingAdapter:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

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
                "image_path": image_path,
                "client_nonce": client_nonce,
                "is_autonomous": is_autonomous,
            }
        )
        return {"ok": True, "id": "sent-1"}

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        return

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        return {
            "conversationId": channel_id,
            "latestMessageId": None,
            "latestMessageAt": None,
            "botsSinceLastUser": 0,
            "inFlightSpeakers": [],
        }


class _ExplodingTriage:
    def __init__(self) -> None:
        self.calls = 0

    async def evaluate(self, **kwargs: Any) -> Any:
        del kwargs
        self.calls += 1
        raise AssertionError("Phase 1 triage must be bypassed for special events")


class _ReplyRecordingLLM:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        del tools, json_mode, model_override
        self.prompts.append(json.dumps(messages, ensure_ascii=False))
        last = messages[-1] if messages else {}
        if last.get("role") == "tool":
            return LLMResponse(content="", usage=LLMUsage())
        return LLMResponse(
            content="",
            tool_calls=[
                LLMToolCall(
                    id="call-reply",
                    name="send_reply",
                    arguments_json=json.dumps(
                        {"text": "已收到特殊事件汇报"},
                        ensure_ascii=False,
                    ),
                )
            ],
            usage=LLMUsage(),
        )


async def _run_interleaved_group_event_case(
    tmp_path: Path, kind: str
) -> None:
    base = tmp_path / f"case-{kind}"
    base.mkdir(parents=True, exist_ok=True)
    bot = BotConfig(
        id="xiaohe",
        display_name="小禾",
        account_id="xiaohe",
        bot_token="test-token",
        bio="测试伙伴",
        persona_template="tech_friend",
        enable_shell=False,
    )
    workspace = BotWorkspace.from_bot_config(base / "bots", bot)
    store = SessionStore(workspace.root)
    skill_manager = SkillManager(
        workspace, policy=SkillsPolicyConfig(), store=store
    )
    runtime_config = RuntimeConfig(
        control_host="127.0.0.1",
        control_port=8788,
        chat_server_url="http://127.0.0.1:1",
        bots_dir=base / "bots",
        timezone="UTC",
        defaults=RuntimeDefaults(
            llm=LlmConfig(
                base_url="http://127.0.0.1:1/v1",
                api_key="",
                model="mock-model",
                triage_model="mock-model",
                context_window_tokens=32000,
            ),
            skills=SkillsPolicyConfig(),
        ),
        bots=[bot],
    )
    adapter = _GroupRecordingAdapter()
    triage = _ExplodingTriage()
    llm = _ReplyRecordingLLM()
    actor = BotActor(
        bot_config=bot,
        workspace=workspace,
        store=store,
        skill_manager=skill_manager,
        llm_client=llm,
        adapters={"clawchat_group": adapter},
        triage_engine=triage,
        runtime_config=runtime_config,
        read_delay_range=(0.0, 0.0),
        in_flight_wait_sec=0.0,
        feed_read_delay_range=(0.0, 0.0),
    )
    actor.heartbeat_engine = False
    await actor.start()
    try:
        if kind == "job":
            special_meta = {
                "job_id": "job-1",
                "title": "整理账单",
                "status": "completed",
                "exit_code": 0,
                "output_tail": "ok-done",
            }
            special = InboundEnvelope(
                channel_type="clawchat_group",
                channel_id="group-1",
                channel_label="测试群",
                external_msg_id="special-job",
                sender_type="user",
                sender_id="sys",
                sender_name="后台任务汇报",
                text="[后台任务汇报] 整理账单 已完成",
                event_type="job.completed",
                is_direct_addressed=False,
                meta=special_meta,
            )
        else:
            special = InboundEnvelope(
                channel_type="clawchat_group",
                channel_id="group-1",
                channel_label="测试群",
                external_msg_id="special-reminder",
                sender_type="user",
                sender_id="sys",
                sender_name="系统提醒",
                text="[定时提醒到期] 该喝水啦",
                event_type="reminder.due",
                is_direct_addressed=False,
                meta={"reminder_id": "rem-1", "schedule_type": "once"},
            )
        normal = InboundEnvelope(
            channel_type="clawchat_group",
            channel_id="group-1",
            channel_label="测试群",
            external_msg_id="normal-1",
            sender_type="user",
            sender_id="u1",
            sender_name="王同学",
            text="大家好呀",
            is_direct_addressed=False,
        )
        actor.ingest_event(special)
        normal_seq, inserted = actor.ingest_event(normal)
        assert inserted is True
        await _wait_until(
            lambda: store.get_last_processed_seq() >= normal_seq
            and bool(llm.prompts)
        )
        assert triage.calls == 0
        assert store.list_audit_logs(event_type="triage") == []
        prompt = llm.prompts[0]
        if kind == "job":
            assert "后台任务结果" in prompt
            assert "job-1" in prompt
            assert "整理账单" in prompt
            assert "ok-done" in prompt
        else:
            assert "定时提醒到期" in prompt
            assert "该喝水啦" in prompt
        assert any(
            item["text"] == "已收到特殊事件汇报" for item in adapter.sent
        )
    finally:
        await actor.stop()
        store.close()


async def test_interleaved_special_event_batch_forces_phase2_and_directive(
    tmp_path: Path,
) -> None:
    await _run_interleaved_group_event_case(tmp_path, "job")
    await _run_interleaved_group_event_case(tmp_path, "reminder")


class _DummyLLM:
    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        del messages, tools, json_mode, model_override
        return LLMResponse(content="", usage=LLMUsage())


class _DummyAdapter:
    async def start(self) -> None:
        return

    async def stop(self) -> None:
        return

    async def send_text(
        self,
        channel_id: str,
        text: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        del text, kwargs
        return {"ok": True, "id": channel_id}

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        del channel_id, is_typing

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        return {"conversationId": channel_id, "inFlightSpeakers": []}


async def test_runtime_config_update_endpoints_reject_invalid_boundaries(
    tmp_path: Path,
) -> None:
    for kwargs in (
        {"min_interval_minutes": 0},
        {"min_interval_minutes": 120, "max_interval_minutes": 60},
        {"max_daily_proactive_posts": -1},
        {"max_daily_proactive_dms": -1},
        {"quiet_hours_start": "99:99"},
    ):
        with pytest.raises(ValueError):
            HeartbeatConfig(**kwargs)

    bot = BotConfig(
        id="xiaohe",
        display_name="小禾",
        account_id="xiaohe",
        bot_token="test-token",
        bio="测试伙伴",
        persona_template="tech_friend",
        timezone="UTC",
    )
    config = RuntimeConfig(
        control_host="127.0.0.1",
        control_port=8788,
        chat_server_url="http://127.0.0.1:1",
        bots_dir=tmp_path / "bots",
        timezone="UTC",
        defaults=RuntimeDefaults(
            llm=LlmConfig(
                base_url="http://127.0.0.1:1/v1",
                api_key="",
                model="mock-model",
                triage_model="mock-model",
                context_window_tokens=32000,
            ),
            skills=SkillsPolicyConfig(),
        ),
        bots=[bot],
    )
    manager = AgentRuntimeManager(
        config,
        llm_factory=lambda *_args: _DummyLLM(),
        adapter_factory=lambda *_args: _DummyAdapter(),
        start_control_bus=False,
        read_delay_range=(0.0, 0.0),
        in_flight_wait_sec=0.0,
    )
    await manager.start()
    transport = httpx.ASGITransport(app=manager.local_app)
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://local.test"
        ) as client:
            invalid_bot_payloads = [
                {"heartbeat": {"quietHoursStart": "99:99"}},
                {"heartbeat": {"quietHoursEnd": "8:00"}},
                {"heartbeat": {"minIntervalMinutes": 0}},
                {
                    "heartbeat": {
                        "minIntervalMinutes": 120,
                        "maxIntervalMinutes": 60,
                    }
                },
                {"heartbeat": {"maxDailyProactivePosts": -1}},
                {"heartbeat": {"maxDailyProactiveDms": -1}},
                {
                    "useCustomLlm": True,
                    "llmOverride": {"contextWindowTokens": 100},
                },
            ]
            for payload in invalid_bot_payloads:
                response = await client.put(
                    "/local/config/bots/xiaohe", json=payload
                )
                assert response.status_code == 400, (
                    payload,
                    response.text,
                )
                assert response.json()["error"]["code"] == "VALIDATION_ERROR"

            for payload in (
                {"defaultLlm": {"contextWindowTokens": 100}},
                {"defaultLlm": {"contextWindowTokens": 4095}},
            ):
                response = await client.put(
                    "/local/config/global", json=payload
                )
                assert response.status_code == 400, (
                    payload,
                    response.text,
                )
                assert response.json()["error"]["code"] == "VALIDATION_ERROR"

            assert config.bots[0].heartbeat.min_interval_minutes == 60
            assert config.bots[0].heartbeat.max_daily_proactive_posts == 3
            assert config.defaults.llm.context_window_tokens == 32000
    finally:
        await manager.stop()


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )


def _is_detached_head(repo: Path) -> bool:
    result = subprocess.run(
        ["git", "-C", str(repo), "symbolic-ref", "-q", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    return result.returncode != 0


def test_catchat_update_aborts_on_detached_head(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bare = tmp_path / "remote.git"
    subprocess.run(
        ["git", "init", "--bare", "-b", "main", str(bare)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    seed = tmp_path / "seed"
    seed.mkdir()
    subprocess.run(
        ["git", "init", "-b", "main", str(seed)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    _git(seed, "config", "user.email", "round2@example.com")
    _git(seed, "config", "user.name", "Round2")
    (seed / "app.txt").write_text("version-1\n", encoding="utf-8")
    _git(seed, "add", "app.txt")
    _git(seed, "commit", "-m", "initial version 1")
    _git(seed, "remote", "add", "origin", str(bare))
    _git(seed, "push", "-u", "origin", "main")
    home = tmp_path / "home"
    subprocess.run(
        ["git", "clone", str(bare), str(home)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    _git(home, "config", "user.email", "round2@example.com")
    _git(home, "config", "user.name", "Round2")
    (seed / "app.txt").write_text("version-2\n", encoding="utf-8")
    _git(seed, "add", "app.txt")
    _git(seed, "commit", "-m", "feat: version 2")
    _git(seed, "push", "origin", "main")

    _git(home, "checkout", "--detach", "HEAD")
    old_hash = _git(home, "rev-parse", "--short", "HEAD").stdout.strip()
    assert _is_detached_head(home)

    for key in (
        "CLAWCHAT_HOME",
        "CLAWCHAT_DATA_DIR",
        "CLAWCHAT_BOTS_CONFIG",
        "CLAWCHAT_UPDATE_REMOTE",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CATCHAT_SKIP_DEP_SYNC", "1")
    monkeypatch.setenv("CATCHAT_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setattr(launcher, "_gateway_is_running", lambda _home: False)
    monkeypatch.setattr(launcher, "_gateway_restart", lambda *_a, **_k: 0)

    result = launcher.main(["update", "--no-restart"], home=home)
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert result != 0
    assert "detached HEAD" in combined
    assert "git checkout main" in combined
    assert _git(home, "rev-parse", "--short", "HEAD").stdout.strip() == old_hash
    assert _is_detached_head(home)
    assert (home / "app.txt").read_text(encoding="utf-8") == "version-1\n"

    # --check remains read-only and allowed even on detached HEAD.
    check_result = launcher.main(["update", "--check"], home=home)
    check_out = capsys.readouterr()
    assert check_result == 0
    assert "feat: version 2" in check_out.out
    assert _git(home, "rev-parse", "--short", "HEAD").stdout.strip() == old_hash
    assert _is_detached_head(home)
    assert (home / "app.txt").read_text(encoding="utf-8") == "version-1\n"
