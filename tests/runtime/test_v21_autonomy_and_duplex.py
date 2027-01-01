from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_runtime.actor import BotActor
from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.channels.base import CLIChannelAdapter, InboundEnvelope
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
from agent_runtime.job_manager import BackgroundJobManager
from agent_runtime.llm_client import LLMResponse, LLMToolCall, LLMUsage
from agent_runtime.reminder_scheduler import (
    ReminderScheduler,
    next_cron_run_ms,
)
from agent_runtime.session_store import SessionStore
from agent_runtime.skill_manager import SkillManager
from agent_runtime.timezone_utils import resolve_timezone
from agent_runtime.tool_registry import TurnContext
from agent_runtime.tools.job_tools import JobTools
from agent_runtime.tools.reminder_tools import ReminderTools


# ---------------------------------------------------------------------------
# Helpers / doubles
# ---------------------------------------------------------------------------
class RecordingAdapter:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.files: list[dict[str, Any]] = []
        self.feed_posts: list[dict[str, Any]] = []
        self.created_posts: list[dict[str, Any]] = []
        self.liked_posts: list[str] = []
        self.feed_replies: list[dict[str, Any]] = []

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
                "reply_to_id": reply_to_id,
                "image_path": image_path,
                "client_nonce": client_nonce,
                "is_autonomous": is_autonomous,
            }
        )
        return {"ok": True, "id": message_id, "message": {"id": message_id}}

    async def send_file(
        self,
        channel_id: str,
        file_path: str,
        text: str = "",
        reply_to_message_id: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool = False,
    ) -> dict[str, Any]:
        self.files.append(
            {
                "channel_id": channel_id,
                "file_path": file_path,
                "text": text,
            }
        )
        return {"ok": True, "id": f"file-{len(self.files)}"}

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        del channel_id, is_typing

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        return {"conversationId": channel_id, "inFlightSpeakers": []}

    async def list_feed_posts(
        self, limit: int = 20, tag: str | None = None
    ) -> dict[str, Any]:
        del tag
        return {"posts": self.feed_posts[:limit]}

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
        reply = {
            "post_id": post_id,
            "content": content,
            "parent_reply_id": parent_reply_id,
        }
        self.feed_replies.append(reply)
        return {"ok": True, "reply": {"id": f"reply-{len(self.feed_replies)}"}}


class FakeActor:
    def __init__(
        self,
        store: SessionStore,
        workspace: BotWorkspace,
        bot_config: BotConfig,
        *,
        llm: Any = None,
    ) -> None:
        self.store = store
        self.workspace = workspace
        self.bot_config = bot_config
        self.llm_client = llm
        self.llm_config = bot_config.resolved_llm()
        self.display_name = bot_config.display_name
        self.timezone = "Asia/Shanghai"
        self.events: list[InboundEnvelope] = []
        self.adapters: dict[str, Any] = {}
        self.current_turn_context: Any = None
        self._turn_lock: asyncio.Lock | None = None
        self._phase2_active = False
        self.reminder_scheduler: Any = None
        self.job_manager: Any = None

    def effective_timezone(self) -> str:
        return self.bot_config.timezone or self.timezone

    def ingest_event(self, envelope: Any) -> tuple[int, bool]:
        if not isinstance(envelope, InboundEnvelope):
            envelope = InboundEnvelope.model_validate(envelope)
        self.events.append(envelope)
        return len(self.events), True


class ScriptedLLM:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.prompts: list[str] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        prompt = json.dumps(messages, ensure_ascii=False)
        self.prompts.append(prompt)
        self.calls.append(
            {
                "messages": json.loads(prompt),
                "tools": tools,
                "json_mode": json_mode,
                "model_override": model_override,
            }
        )
        last_message = messages[-1] if messages else {}
        if last_message.get("role") == "tool":
            tool_name = str(last_message.get("name") or "")
            previous = messages[-2] if len(messages) >= 2 else {}
            calls = previous.get("tool_calls") or []
            previous_name = ""
            if calls and isinstance(calls[0], dict):
                previous_name = str(
                    (calls[0].get("function") or {}).get("name") or ""
                )
            if tool_name == "start_background_job" or previous_name == "start_background_job":
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-reply-start",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {"text": "已启动后台任务"}, ensure_ascii=False
                            ),
                        )
                    ],
                    usage=LLMUsage(),
                )
            if previous_name == "cancel_job":
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-reply-cancel",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {"text": "已停止后台任务"}, ensure_ascii=False
                            ),
                        )
                    ],
                    usage=LLMUsage(),
                )
            return LLMResponse(content="", usage=LLMUsage())
        content = messages[-1].get("content") if messages else ""
        if isinstance(content, list):
            content = "\n".join(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict)
            )
        text = str(content or "")
        if "定时提醒到期" in text or "定时提醒" in text and "send_reply" in text:
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="call-reminder-reply",
                        name="send_reply",
                        arguments_json=json.dumps(
                            {"text": "提醒你：该喝水啦"}, ensure_ascii=False
                        ),
                    )
                ],
                usage=LLMUsage(),
            )
        if "启动后台任务" in text or "启动长任务" in text:
            command = (
                "echo long-started && sleep 30"
                if "启动长任务" in text or "启动后台任务" in text
                else "echo done-ok"
            )
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="call-start-job",
                        name="start_background_job",
                        arguments_json=json.dumps(
                            {
                                "title": "后台任务",
                                "command": command,
                                "timeout_seconds": 60,
                            },
                            ensure_ascii=False,
                        ),
                    )
                ],
                usage=LLMUsage(),
            )
        if "启动短任务" in text:
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="call-start-short",
                        name="start_background_job",
                        arguments_json=json.dumps(
                            {
                                "title": "短任务",
                                "command": "echo done-ok",
                                "timeout_seconds": 30,
                            },
                            ensure_ascii=False,
                        ),
                    )
                ],
                usage=LLMUsage(),
            )
        if "取消后台任务" in text:
            match = re.search(r"job_id=(job_[A-Za-z0-9]+)", text)
            job_id = match.group(1) if match else ""
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="call-cancel-job",
                        name="cancel_job",
                        arguments_json=json.dumps(
                            {"job_id": job_id, "reason": "user_cancel"},
                            ensure_ascii=False,
                        ),
                    )
                ],
                usage=LLMUsage(),
            )
        if "随便聊聊" in text:
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="call-chat",
                        name="send_reply",
                        arguments_json=json.dumps(
                            {"text": "在呢"}, ensure_ascii=False
                        ),
                    )
                ],
                usage=LLMUsage(),
            )
        if "后台任务汇报" in text or "后台任务结果" in text:
            reply = (
                "后台任务完成了，输出 done-ok"
                if "done-ok" in text
                else "后台任务已完成"
            )
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="call-job-report",
                        name="send_reply",
                        arguments_json=json.dumps(
                            {"text": reply}, ensure_ascii=False
                        ),
                    )
                ],
                usage=LLMUsage(),
            )
        return LLMResponse(content="", usage=LLMUsage())


def _make_bot(**overrides: Any) -> BotConfig:
    payload: dict[str, Any] = {
        "id": "xiaohe",
        "display_name": "小禾",
        "account_id": "xiaohe",
        "bot_token": "test-token",
        "bio": "测试生活伙伴",
        "persona_template": "tech_friend",
        "social": SocialDriveConfig(
            group_reply_threshold=58,
            feed_reply_threshold=60,
            turn_continuation_drive=25,
            proactive_feed_post_drive=25,
            proactive_dm_drive=15,
        ),
        "heartbeat": HeartbeatConfig(),
        "enable_shell": True,
    }
    payload.update(overrides)
    return BotConfig(**payload)


def _make_runtime(tmp_path: Path, **overrides: Any) -> RuntimeConfig:
    payload: dict[str, Any] = {
        "control_host": "127.0.0.1",
        "control_port": 8788,
        "chat_server_url": "http://127.0.0.1:1",
        "bots_dir": tmp_path / "bots",
        "timezone": "Asia/Shanghai",
        "defaults": RuntimeDefaults(
            llm=LlmConfig(
                base_url="https://llm.test/v1",
                api_key="sk-test-key",
                model="mock-model",
                triage_model="mock-triage",
                context_window_tokens=32000,
            ),
            skills=SkillsPolicyConfig(),
        ),
        "bots": [_make_bot()],
    }
    payload.update(overrides)
    return RuntimeConfig(**payload)


def _make_workspace(
    tmp_path: Path,
    bot: BotConfig | None = None,
) -> tuple[Path, BotWorkspace, SessionStore, BotConfig]:
    cfg_bot = bot or _make_bot()
    bots_dir = tmp_path / "bots"
    workspace = BotWorkspace.from_bot_config(bots_dir, cfg_bot)
    store = SessionStore(workspace.root)
    return bots_dir, workspace, store, cfg_bot


def _make_actor(
    tmp_path: Path,
    *,
    llm: Any = None,
    bot: BotConfig | None = None,
    runtime_config: RuntimeConfig | None = None,
    adapter: RecordingAdapter | None = None,
    enable_heartbeat: bool = False,
):
    cfg = runtime_config or _make_runtime(tmp_path)
    bot_cfg = bot or cfg.bots[0]
    workspace = BotWorkspace.from_bot_config(cfg.bots_dir, bot_cfg)
    store = SessionStore(workspace.root)
    skill_manager = SkillManager(
        workspace, policy=cfg.defaults.skills, store=store
    )
    llm_client = llm or ScriptedLLM()
    adapter_obj = adapter or RecordingAdapter()
    cli_adapter = CLIChannelAdapter()
    kwargs: dict[str, Any] = {
        "runtime_config": cfg,
        "read_delay_range": (0.0, 0.0),
        "in_flight_wait_sec": 0.0,
    }
    actor = BotActor(
        bot_config=bot_cfg,
        workspace=workspace,
        store=store,
        skill_manager=skill_manager,
        llm_client=llm_client,
        adapters={
            "cli": cli_adapter,
            "clawchat_dm": adapter_obj,
            "clawchat_group": adapter_obj,
            "feed": adapter_obj,
            "clawchat": adapter_obj,
        },
        **kwargs,
    )
    if not enable_heartbeat:
        actor.heartbeat_engine = False
    return actor, adapter_obj, store, workspace, skill_manager, cfg


async def _wait_until(predicate: Any, timeout: float = 6.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.02)


# ---------------------------------------------------------------------------
# 1. Cron parser
# ---------------------------------------------------------------------------
def test_cron_parser_fields_timezones_sunday_and_invalid_expressions() -> None:
    utc = UTC
    base = datetime(2026, 1, 15, 10, 7, tzinfo=utc)
    assert next_cron_run_ms("*/15 * * * *", base) == int(
        datetime(2026, 1, 15, 10, 15, tzinfo=utc).timestamp() * 1000
    )
    assert next_cron_run_ms("0 9,18 * * *", base) == int(
        datetime(2026, 1, 15, 18, 0, tzinfo=utc).timestamp() * 1000
    )
    assert next_cron_run_ms("5-7 * * * *", base) == int(
        datetime(2026, 1, 15, 11, 5, tzinfo=utc).timestamp() * 1000
    )  # next minute in {5,6,7} after 10:07 is 11:05
    assert next_cron_run_ms("0-30/10 * * * *", base) == int(
        datetime(2026, 1, 15, 10, 10, tzinfo=utc).timestamp() * 1000
    )
    assert next_cron_run_ms("30 8 * * 0", base) == int(
        datetime(2026, 1, 18, 8, 30, tzinfo=utc).timestamp() * 1000
    )
    assert next_cron_run_ms("30 8 * * 7", base) == int(
        datetime(2026, 1, 18, 8, 30, tzinfo=utc).timestamp() * 1000
    )
    # Cross-timezone calculation: 09:00 Asia/Shanghai == 01:00 UTC.
    shanghai = resolve_timezone("Asia/Shanghai")
    local_base = datetime(2026, 1, 15, 8, 0, tzinfo=shanghai)
    expected_utc = datetime(2026, 1, 15, 1, 0, tzinfo=utc)
    assert next_cron_run_ms("0 9 * * *", local_base) == int(
        expected_utc.timestamp() * 1000
    )
    # Month/day restricted cron.
    assert next_cron_run_ms("0 0 1 2 *", base) == int(
        datetime(2026, 2, 1, 0, 0, tzinfo=utc).timestamp() * 1000
    )
    for invalid in (
        "60 * * * *",
        "*/0 * * * *",
        "1 2 3 4",
        "abc * * * *",
        "5-1 * * * *",
        "* * * 13 *",
        "* * * * 8",
    ):
        with pytest.raises(ValueError):
            next_cron_run_ms(invalid, base)


# ---------------------------------------------------------------------------
# 2. ReminderScheduler + ReminderTools
# ---------------------------------------------------------------------------
async def test_reminder_once_interval_cron_run_at_cancel_and_restart(
    tmp_path: Path,
) -> None:
    _bots_dir, workspace, store, bot = _make_workspace(tmp_path)
    fake_actor = FakeActor(store, workspace, bot)
    scheduler = ReminderScheduler(
        store=store,
        actor=fake_actor,
        poll_interval=0.05,
        now_func=lambda: 1_767_225_600.0,
    )
    fake_actor.reminder_scheduler = scheduler
    try:
        # Invalid / mutually exclusive schedule modes.
        with pytest.raises(ValueError):
            scheduler.create_reminder(
                "无模式", channel="cli", channel_id="terminal"
            )
        with pytest.raises(ValueError):
            scheduler.create_reminder(
                "多模式",
                channel="cli",
                channel_id="terminal",
                delay_minutes=5,
                repeat_cron="* * * * *",
            )
        with pytest.raises(ValueError):
            scheduler.create_reminder(
                "零延迟",
                channel="cli",
                channel_id="terminal",
                delay_minutes=0,
            )
        with pytest.raises(ValueError):
            scheduler.create_reminder(
                "零间隔",
                channel="cli",
                channel_id="terminal",
                repeat_interval_minutes=0,
            )
        with pytest.raises(ValueError):
            scheduler.create_reminder(
                "过去时间",
                channel="cli",
                channel_id="terminal",
                run_at="2020-01-01T00:00",
                timezone="Asia/Shanghai",
            )

        # Delay once.
        now_s = 1_767_225_600.0
        now_ms = int(now_s * 1000)
        delay = scheduler.create_reminder(
            "喝水",
            channel="clawchat_dm",
            channel_id="conv-1",
            delay_minutes=5,
        )
        assert delay["schedule_type"] == "once"
        assert int(delay["next_run_at"]) == now_ms + 5 * 60_000
        assert delay["status"] == "active"
        assert fake_actor.events == []
        fired = await scheduler.tick(now_ms=now_ms + 5 * 60_000)
        assert fired == 1
        assert len(fake_actor.events) == 1
        envelope = fake_actor.events[0]
        assert envelope.channel == "clawchat_dm"
        assert envelope.channel_id == "conv-1"
        assert envelope.event_type == "reminder.due"
        assert envelope.is_direct_addressed is True
        assert envelope.sender_name == "系统提醒"
        assert "喝水" in envelope.text
        assert envelope.meta["reminder_id"] == delay["id"]
        assert envelope.meta["schedule_type"] == "once"
        fired_row = store.get_reminder(delay["id"])
        assert fired_row is not None and fired_row["status"] == "fired"
        assert fired_row["last_fired_at"] == now_ms + 5 * 60_000
        assert fake_actor.events == [envelope]
        assert await scheduler.tick(now_ms=now_ms + 10 * 60_000) == 0
        reminder_fired_logs = store.list_audit_logs(
            event_type="reminder_fired"
        )
        assert reminder_fired_logs
        assert any(
            log["detail"].get("reminder_id") == delay["id"]
            for log in reminder_fired_logs
        )

        # Cancelled reminder never fires.
        cancelled = scheduler.create_reminder(
            "取消我",
            channel="cli",
            channel_id="terminal",
            delay_minutes=1,
        )
        cancelled_result = scheduler.cancel_reminder(cancelled["id"])
        assert cancelled_result is not None
        assert cancelled_result["status"] == "cancelled"
        assert (
            await scheduler.tick(
                now_ms=now_ms + 2 * 60_000
            )
            == 0
        )


        # run_at local ISO time uses configured timezone.
        run_at_local = "2026-01-16T21:30"
        run_at_rem = scheduler.create_reminder(
            "晚间提醒",
            channel="clawchat_group",
            channel_id="group-1",
            run_at=run_at_local,
            timezone="Asia/Shanghai",
        )
        expected_local = datetime(
            2026, 1, 16, 21, 30, tzinfo=resolve_timezone("Asia/Shanghai")
        )
        assert int(run_at_rem["next_run_at"]) == int(
            expected_local.timestamp() * 1000
        )
        assert run_at_rem["timezone"] == "Asia/Shanghai"

        # Interval reminder persists and reschedules strictly after now.
        interval = scheduler.create_reminder(
            "周期提醒",
            channel="clawchat_dm",
            channel_id="conv-2",
            repeat_interval_minutes=1,
            timezone="Asia/Shanghai",
        )
        interval_due = int(interval["next_run_at"])
        await scheduler.tick(now_ms=interval_due + 61_000)
        after_interval = store.get_reminder(interval["id"])
        assert after_interval is not None
        assert after_interval["status"] == "active"
        assert int(after_interval["next_run_at"]) > interval_due + 61_000
        assert after_interval["last_fired_at"] == interval_due + 61_000

        # Cron reminder persists and computes next schedule.
        cron = scheduler.create_reminder(
            "Cron提醒",
            channel="feed",
            channel_id="public_feed",
            repeat_cron="*/5 * * * *",
            timezone="Asia/Shanghai",
        )
        cron_due = int(cron["next_run_at"])
        await scheduler.tick(now_ms=cron_due + 1)
        after_cron = store.get_reminder(cron["id"])
        assert after_cron is not None
        assert after_cron["status"] == "active"
        assert int(after_cron["next_run_at"]) > cron_due + 1
        assert after_cron["last_fired_at"] == cron_due + 1

        # Restart recovery: a fresh scheduler loads persisted reminders.
        store.close()
        store2 = SessionStore(workspace.root)
        fake_actor2 = FakeActor(store2, workspace, bot)
        scheduler2 = ReminderScheduler(
            store=store2, actor=fake_actor2, poll_interval=0.05
        )
        try:
            active = scheduler2.list_reminders()
            active_ids = {item["id"] for item in active}
            assert run_at_rem["id"] in active_ids
            assert interval["id"] in active_ids
            assert cron["id"] in active_ids
            assert cancelled["id"] not in active_ids
            assert delay["id"] not in active_ids
            # Start/stop loop lifecycle works.
            scheduler2.start()
            await asyncio.sleep(0.02)
            await scheduler2.stop()
        finally:
            store2.close()
    finally:
        try:
            store.close()
        except Exception:  # noqa: BLE001, S110
            pass


async def test_reminder_injects_into_real_actor_and_tools_work(
    tmp_path: Path,
) -> None:
    actor, adapter, store, _workspace, _skill_manager, _cfg = _make_actor(
        tmp_path, llm=ScriptedLLM()
    )
    try:
        await actor.start()
        tool_registry = actor.tool_registry
        names = tool_registry.list_names()
        for name in (
            "create_reminder",
            "list_reminders",
            "cancel_reminder",
        ):
            assert name in names
        now_ms = int(time.time() * 1000)
        ctx = TurnContext(
            channel_type="clawchat_dm",
            channel_id="conv-remind",
            channel_label="私聊「王同学」",
        )
        created_raw = await tool_registry.execute(
            "create_reminder",
            {
                "content": "该喝水啦",
                "delay_minutes": 5,
            },
            ctx,
        )
        created = json.loads(created_raw)
        assert created["ok"] is True
        reminder = created["reminder"]
        assert reminder["content"] == "该喝水啦"
        assert reminder["schedule_type"] == "once"
        assert reminder["timezone"] == "Asia/Shanghai"
        assert "next_run_at_local" in reminder
        # Push due time into the past then tick to fire instantly.
        scheduler: ReminderScheduler = actor.reminder_scheduler
        store.update_reminder_after_fire(
            reminder["id"],
            status="active",
            next_run_at=now_ms - 1,
            last_fired_at=None,
        )
        await scheduler.tick(now_ms=now_ms)
        await _wait_until(
            lambda: any(
                "该喝水啦" in str(item.get("text") or "")
                or "提醒你" in str(item.get("text") or "")
                for item in adapter.sent
            ),
            timeout=6.0,
        )
        assert any(
            item["channel_id"] == "conv-remind"
            and "提醒你" in item["text"]
            for item in adapter.sent
        )
        fired = store.get_reminder(reminder["id"])
        assert fired is not None and fired["status"] == "fired"
        listed_raw = await tool_registry.execute(
            "list_reminders", {"include_inactive": True}, ctx
        )
        listed = json.loads(listed_raw)
        assert listed["ok"] is True
        assert any(
            item["id"] == reminder["id"] for item in listed["reminders"]
        )
        # Direct tools class also supports list/cancel and errors.
        tools = ReminderTools(actor=actor)
        created2 = await tools.create_reminder(
            "取消测试", delay_minutes=5, ctx=ctx
        )
        assert created2["ok"] is True
        cancelled = await tools.cancel_reminder(
            created2["reminder"]["id"], ctx=ctx
        )
        assert cancelled["ok"] is True
        assert cancelled["status"] == "cancelled"
        invalid = await tools.create_reminder(
            "无模式", ctx=ctx
        )
        assert invalid["ok"] is False
        missing = await tools.cancel_reminder("nope", ctx=ctx)
        assert missing["ok"] is False
    finally:
        await actor.stop()
        store.close()


# ---------------------------------------------------------------------------
# 3. BackgroundJobManager / JobTools
# ---------------------------------------------------------------------------
async def test_job_tools_permissions_and_orphan_recovery(
    tmp_path: Path,
) -> None:
    bot = _make_bot(enable_shell=False)
    runtime_config = _make_runtime(tmp_path, bots=[bot])
    actor, adapter, store, workspace, _skill_manager, _cfg = _make_actor(
        tmp_path, llm=ScriptedLLM(), bot=bot, runtime_config=runtime_config
    )
    try:
        await actor.start()
        names = actor.tool_registry.list_names()
        assert "run_shell" not in names
        assert "start_background_job" not in names
        for name in (
            "list_jobs",
            "get_job_output",
            "cancel_job",
        ):
            assert name in names
        ctx = TurnContext(
            channel_type="cli",
            channel_id="terminal",
            channel_label="终端 CLI",
        )
        blocked = json.loads(
            await actor.tool_registry.execute(
                "start_background_job",
                {"title": "被拒绝", "command": "echo nope"},
                ctx,
            )
        )
        assert blocked["ok"] is False
        assert blocked["error"] == "unknown_tool"

        actor.tool_registry.set_enable_shell(True)
        names_enabled = actor.tool_registry.list_names()
        assert "run_shell" in names_enabled
        assert "start_background_job" in names_enabled
        started_raw = await actor.tool_registry.execute(
            "start_background_job",
            {"title": "短任务", "command": "echo hi-tool"},
            ctx,
        )
        started = json.loads(started_raw)
        assert started["ok"] is True
        job_id = started["job_id"]
        assert started["status"] == "running"
        assert started["pid"]
        await _wait_until(
            lambda: (
                store.get_background_job(job_id) is not None
                and store.get_background_job(job_id)["status"]
                == "completed"
            ),
            timeout=5.0,
        )
        job_row = store.get_background_job(job_id)
        assert job_row is not None
        assert job_row["exit_code"] == 0
        assert "hi-tool" in job_row["output_tail"]
        output = json.loads(
            await actor.tool_registry.execute(
                "get_job_output", {"job_id": job_id}, ctx
            )
        )
        assert output["ok"] is True
        assert "hi-tool" in output["output"]
        listed = json.loads(
            await actor.tool_registry.execute(
                "list_jobs", {"include_finished": True}, ctx
            )
        )
        assert listed["ok"] is True
        assert any(job["job_id"] == job_id for job in listed["jobs"])
        # Disabling shell hides start_background_job but keeps inspection/cancel.
        actor.tool_registry.set_enable_shell(False)
        names_disabled = actor.tool_registry.list_names()
        assert "start_background_job" not in names_disabled
        assert "run_shell" not in names_disabled
        for name in ("list_jobs", "get_job_output", "cancel_job"):
            assert name in names_disabled
        assert "list_jobs" in actor.tool_registry.names
        job_tools = JobTools(actor=actor)
        # _shell_enabled follows registry flag.
        denied_job = await job_tools.start_background_job(
            "拒绝", "echo nope", ctx=ctx
        )
        assert denied_job["ok"] is False
        assert denied_job["error"] == "shell_disabled"

        # Orphan running jobs are marked interrupted on manager startup.
        orphan = store.create_background_job(
            "job_orphan",
            "孤儿任务",
            "sleep 100",
            "cli",
            "terminal",
            pid=999999,
            status="running",
        )
        assert orphan["status"] == "running"
        manager2 = BackgroundJobManager(
            store=store, workspace=workspace, actor=actor
        )
        orphan_after = store.get_background_job("job_orphan")
        assert orphan_after is not None
        assert orphan_after["status"] == "interrupted"
        assert orphan_after["finished_at"] is not None
        await manager2.stop()
        del adapter
    finally:
        await actor.stop()
        store.close()


async def test_job_full_duplex_running_snapshot_cancel_and_completion(
    tmp_path: Path,
) -> None:
    llm = ScriptedLLM()
    actor, adapter, store, _workspace, _skill_manager, _cfg = _make_actor(
        tmp_path, llm=llm
    )
    try:
        await actor.start()
        # Start a long background job via a foreground message.
        seq, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="conv-duplex",
                channel_label="私聊「王同学」",
                external_msg_id="msg-start",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="启动长任务",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(lambda: store.get_last_processed_seq() >= seq)
        await _wait_until(
            lambda: any(
                item["text"] == "已启动后台任务" for item in adapter.sent
            )
        )
        jobs = actor.job_manager.list_jobs(include_finished=False)
        assert jobs
        job_id = jobs[0]["job_id"]
        job_pid = jobs[0].get("pid")
        assert job_pid

        # Zone A / Zone B are not polluted by running jobs; Zone C sees them.
        prompts_before_chat = len(llm.prompts)
        seq_chat, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="conv-duplex",
                channel_label="私聊「王同学」",
                external_msg_id="msg-chat",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="随便聊聊",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(lambda: store.get_last_processed_seq() >= seq_chat)
        await _wait_until(
            lambda: any(item["text"] == "在呢" for item in adapter.sent)
        )
        chat_prompt = llm.prompts[prompts_before_chat]
        assert "[RUNNING JOBS]" in chat_prompt
        assert job_id in chat_prompt
        assert "cancel_job(job_id)" in chat_prompt
        # The running job notice only appears in Zone C, not system/history.
        chat_call = llm.calls[prompts_before_chat]
        messages = chat_call["messages"]
        assert "[RUNNING JOBS]" not in str(messages[0].get("content"))
        assert all(
            "[RUNNING JOBS]" not in str(message.get("content"))
            for message in messages[1:-1]
        )

        # Cancel via foreground interruption: process killed, no callback.
        seq_cancel, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="conv-duplex",
                channel_label="私聊「王同学」",
                external_msg_id="msg-cancel",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="取消后台任务",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(lambda: store.get_last_processed_seq() >= seq_cancel)
        await _wait_until(
            lambda: any(
                item["text"] == "已停止后台任务" for item in adapter.sent
            )
        )
        await _wait_until(
            lambda: store.get_background_job(job_id)["status"] == "cancelled",
            timeout=5.0,
        )
        cancelled_row = store.get_background_job(job_id)
        assert cancelled_row is not None
        assert cancelled_row["status"] == "cancelled"
        assert cancelled_row["cancel_reason"] == "user_cancel"
        if isinstance(job_pid, int):
            await _wait_until(lambda: not _pid_alive(job_pid), timeout=5.0)
        # Give the monitor task time to exit: no job.completed event/callback.
        before_events = store.count_events()
        await asyncio.sleep(0.4)
        assert store.count_events() == before_events
        assert not any(
            item["text"] == "后台任务完成了，输出 done-ok"
            for item in adapter.sent
        )

        # Natural completion injects job.completed and wakes the actor to report.
        sent_before = len(adapter.sent)
        seq_short, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="conv-duplex",
                channel_label="私聊「王同学」",
                external_msg_id="msg-short",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="启动短任务",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(lambda: store.get_last_processed_seq() >= seq_short)
        await _wait_until(
            lambda: any(
                "后台任务完成" in item["text"] and "done-ok" in item["text"]
                for item in adapter.sent[sent_before:]
            ),
            timeout=8.0,
        )
        short_jobs = actor.job_manager.list_jobs(include_finished=True)
        short_job = next(
            (
                job
                for job in short_jobs
                if job["title"] == "短任务"
            ),
            None,
        )
        assert short_job is not None
        assert short_job["status"] == "completed"
        assert short_job["exit_code"] == 0
        assert "done-ok" in short_job["output_tail"]
        completion_logs = store.list_audit_logs(event_type="job_finished")
        assert completion_logs
        assert any(
            log["detail"].get("job_id") == short_job["job_id"]
            for log in completion_logs
        )
    finally:
        await actor.stop()
        store.close()


async def test_job_timeout_timed_out_and_concurrency_limit(
    tmp_path: Path,
) -> None:
    _bots_dir, workspace, store, bot = _make_workspace(tmp_path)
    fake_actor = FakeActor(store, workspace, bot)
    manager = BackgroundJobManager(
        store=store,
        workspace=workspace,
        actor=fake_actor,
        max_concurrent_jobs=1,
        kill_timeout_seconds=1.0,
    )
    await manager.start()
    try:
        first = await manager.start_job(
            "超时任务",
            "echo timeout-start && sleep 5",
            channel="cli",
            channel_id="terminal",
            timeout_seconds=0.3,
        )
        assert first["ok"] is True
        second = await manager.start_job(
            "并发超限",
            "echo nope",
            channel="cli",
            channel_id="terminal",
        )
        assert second["ok"] is False
        assert second["error"] == "max_concurrent_jobs"
        job_id = first["job_id"]
        await _wait_until(
            lambda: (
                store.get_background_job(job_id) is not None
                and store.get_background_job(job_id)["status"]
                == "timed_out"
            ),
            timeout=5.0,
        )
        timed_out = store.get_background_job(job_id)
        assert timed_out is not None
        assert timed_out["status"] == "timed_out"
        assert timed_out["finished_at"] is not None
        assert "timeout-start" in timed_out["output_tail"]
        await _wait_until(lambda: len(fake_actor.events) == 1, timeout=3.0)
        envelope = fake_actor.events[0]
        assert envelope.event_type == "job.failed"
        assert envelope.channel == "cli"
        assert envelope.channel_id == "terminal"
        assert envelope.meta["job_id"] == job_id
        assert envelope.meta["status"] == "timed_out"
        assert "output_tail" in envelope.meta
        assert store.list_audit_logs(event_type="job_finished")
        # Stop cleanly cleans process groups/monitor tasks.
        await manager.stop()
        assert manager.list_jobs(include_finished=False) == []
    finally:
        await manager.stop()
        store.close()


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


# ---------------------------------------------------------------------------
# 4. IdleHeartbeatEngine
# ---------------------------------------------------------------------------
async def test_heartbeat_default_no_quiet_gates_and_zone_integrity(
    tmp_path: Path,
) -> None:
    bot = _make_bot(
        heartbeat=HeartbeatConfig(
            enabled=True,
            quiet_hours_start="23:30",
            quiet_hours_end="08:00",
            max_daily_proactive_posts=1,
            max_daily_proactive_dms=1,
        ),
        social=SocialDriveConfig(
            feed_reply_threshold=60,
            proactive_feed_post_drive=25,
            proactive_dm_drive=15,
        ),
    )
    _bots_dir, workspace, store, bot = _make_workspace(tmp_path, bot)
    store.create_epoch("FROZEN_ZONE_A_FOR_HEARTBEAT", "", 0)
    fake_actor = FakeActor(store, workspace, bot)
    llm = ScriptedLLM()
    engine = IdleHeartbeatEngine(
        actor=fake_actor,
        llm_client=llm,
        recent_activity_cooldown_seconds=0.0,
    )
    try:
        frozen_epoch = store.get_current_epoch()
        assert frozen_epoch is not None
        events_before = store.count_events()
        # Quiet hours: zero LLM calls, zero new events.
        quiet_result = await engine.run_once(
            now_dt=datetime(2026, 1, 15, 23, 45, tzinfo=UTC)
        )
        assert quiet_result["action"] == "do_nothing"
        assert quiet_result["executed"] is False
        assert llm.calls == []
        assert store.count_events() == events_before
        assert fake_actor.events == []
        quiet_audits = store.list_audit_logs(
            event_type="heartbeat_tick"
        )
        assert any(
            log["detail"].get("reason") == "quiet_hours"
            for log in quiet_audits
        )

        # Disabled heartbeat never calls LLM.
        bot.heartbeat = HeartbeatConfig(enabled=False)
        disabled = await engine.run_once(
            now_dt=datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
        )
        assert disabled["executed"] is False
        assert llm.calls == []

        # Default-No: do_nothing produces zero session events/cache change.
        bot.heartbeat = HeartbeatConfig(
            enabled=True,
            max_daily_proactive_posts=1,
            max_daily_proactive_dms=1,
        )

        class DoNothingLLM:
            def __init__(self, payload: dict[str, Any]) -> None:
                self.payload = payload
                self.calls = 0

            async def complete(self, messages: list[dict[str, Any]], **kwargs: Any) -> LLMResponse:
                del kwargs
                self.calls += 1
                assert "默认选择 `do_nothing`" in str(messages[0]["content"])
                return LLMResponse(
                    content=json.dumps(self.payload, ensure_ascii=False),
                    usage=LLMUsage(),
                )

        now_dt = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
        noop_llm = DoNothingLLM(
            {"action": "do_nothing", "impulse": 90, "reason": "今天很安静"}
        )
        engine._llm_override = noop_llm
        # Clear audit? not needed; record events count before.
        events_before = store.count_events()
        result = await engine.run_once(now_dt=now_dt)
        assert result["action"] == "do_nothing"
        assert result["executed"] is False
        assert noop_llm.calls == 1
        assert store.count_events() == events_before
        assert store.get_current_epoch()["frozen_zone_a"] == frozen_epoch[
            "frozen_zone_a"
        ]
        assert fake_actor.events == []
        heartbeat_audits = store.list_audit_logs(
            event_type="heartbeat_tick"
        )
        assert any(
            log["detail"].get("action") == "do_nothing"
            and log["detail"].get("impulse") == 90
            for log in heartbeat_audits
        )

        # Low impulse post_feed is code-gated to do_nothing.
        low_llm = DoNothingLLM(
            {"action": "post_feed", "impulse": 10, "reason": "有点想发"}
        )
        engine._llm_override = low_llm
        events_before = store.count_events()
        gated = await engine.run_once(now_dt=now_dt)
        assert gated["action"] == "do_nothing"
        assert gated["executed"] is False
        assert gated.get("gated") is True
        assert gated.get("gate_reason") == "impulse_below_threshold"
        assert store.count_events() == events_before
        assert fake_actor.events == []

        # Invalid JSON / unknown action degrades safely to do_nothing.
        class BadLLM:
            async def complete(self, messages: list[dict[str, Any]], **kwargs: Any) -> LLMResponse:
                del messages, kwargs
                return LLMResponse(content="not-json", usage=LLMUsage())

        engine._llm_override = BadLLM()
        events_before = store.count_events()
        bad = await engine.run_once(now_dt=now_dt)
        assert bad["action"] == "do_nothing"
        assert bad["executed"] is False
        assert store.count_events() == events_before
    finally:
        store.close()


async def test_heartbeat_post_feed_daily_cap_and_proactive_dm_fallback(
    tmp_path: Path,
) -> None:
    bot = _make_bot(
        heartbeat=HeartbeatConfig(
            enabled=True,
            max_daily_proactive_posts=1,
            max_daily_proactive_dms=1,
        ),
        social=SocialDriveConfig(
            feed_reply_threshold=60,
            proactive_feed_post_drive=80,
            proactive_dm_drive=80,
        ),
    )
    _bots_dir, workspace, store, bot = _make_workspace(tmp_path, bot)
    fake_actor = FakeActor(store, workspace, bot)

    class ActionLLM:
        def __init__(self, action: str, impulse: int = 95) -> None:
            self.action = action
            self.impulse = impulse
            self.calls = 0

        async def complete(self, messages: list[dict[str, Any]], **kwargs: Any) -> LLMResponse:
            del messages, kwargs
            self.calls += 1
            return LLMResponse(
                content=json.dumps(
                    {
                        "action": self.action,
                        "impulse": self.impulse,
                        "reason": "真实生活灵感",
                    },
                    ensure_ascii=False,
                ),
                usage=LLMUsage(),
            )

    now_dt = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
    try:
        # post_feed allowed, then daily cap blocks the second run.
        post_llm = ActionLLM("post_feed")
        engine = IdleHeartbeatEngine(
            actor=fake_actor,
            llm_client=post_llm,
            recent_activity_cooldown_seconds=0.0,
        )
        first = await engine.run_once(now_dt=now_dt)
        assert first["action"] == "post_feed"
        assert first["queued"] is True
        assert first["executed"] is False
        assert len(fake_actor.events) == 1
        envelope = fake_actor.events[0]
        assert envelope.channel == "feed"
        assert envelope.channel_id == "public_feed"
        assert envelope.event_type == "heartbeat.post_feed"
        assert envelope.is_direct_addressed is False
        assert envelope.meta["heartbeat_action"] == "post_feed"
        assert envelope.meta["impulse"] == 95
        assert store.get_state("heartbeat_daily_posts") in (None, "0")
        second = await engine.run_once(now_dt=now_dt)
        assert second["action"] == "do_nothing"
        assert second["executed"] is False
        assert second.get("gate_reason") == "daily_post_limit"
        assert len(fake_actor.events) == 1
        audits = store.list_audit_logs(event_type="heartbeat_tick")
        assert any(
            log["detail"].get("gate_reason") == "daily_post_limit"
            for log in audits
        )
        # Next local day resets daily counts.
        next_day = await engine.run_once(
            now_dt=now_dt + timedelta(days=1)
        )
        assert next_day["action"] == "post_feed"
        assert next_day["queued"] is True
        assert next_day["executed"] is False
        assert len(fake_actor.events) == 2
        assert store.get_state("heartbeat_daily_posts") in (None, "0")

        # proactive_dm with no private conversation degrades safely.
        fake_actor.events.clear()
        dm_llm = ActionLLM("proactive_dm")
        engine._llm_override = dm_llm
        dm_none = await engine.run_once(now_dt=now_dt)
        assert dm_none["action"] == "do_nothing"
        assert dm_none["executed"] is False
        assert dm_none.get("gate_reason") == "no_dm_channel"
        assert fake_actor.events == []

        # Once a private chat exists, high impulse triggers proactive_dm.
        store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-owner",
            channel_label="私聊「主人」",
            role="user",
            sender_type="user",
            sender_id="owner",
            sender_name="主人",
            content="晚上好",
            ts=int(now_dt.timestamp() * 1000) - 1000,
        )
        dm_ok = await engine.run_once(now_dt=now_dt)
        assert dm_ok["action"] == "proactive_dm"
        assert dm_ok["queued"] is True
        assert dm_ok["executed"] is False
        assert len(fake_actor.events) == 1
        dm_envelope = fake_actor.events[0]
        assert dm_envelope.channel == "catchat_direct"
        assert dm_envelope.channel_id == "dm-owner"
        assert dm_envelope.event_type == "heartbeat.proactive_dm"
        assert dm_envelope.meta["heartbeat_action"] == "proactive_dm"
        assert store.get_state("heartbeat_daily_dms") in (None, "0")
        dm_cap = await engine.run_once(now_dt=now_dt)
        assert dm_cap["action"] == "do_nothing"
        assert dm_cap["executed"] is False
        assert dm_cap.get("gate_reason") == "daily_dm_limit"

        # browse_feed threshold / impulse gate (threshold=max(55, 60)=60).
        browse_llm = ActionLLM("browse_feed", impulse=62)
        engine._llm_override = browse_llm
        bot.social = SocialDriveConfig(
            feed_reply_threshold=60,
            proactive_feed_post_drive=80,
            proactive_dm_drive=80,
        )
        browse = await engine.run_once(now_dt=now_dt + timedelta(days=2))
        assert browse["action"] == "browse_feed"
        assert browse["executed"] is True
        assert fake_actor.events[-1].event_type == "heartbeat.browse_feed"
    finally:
        store.close()


async def test_heartbeat_post_feed_real_actor_posts_and_respects_cap(
    tmp_path: Path,
) -> None:
    bot = _make_bot(
        heartbeat=HeartbeatConfig(
            enabled=True,
            max_daily_proactive_posts=1,
            max_daily_proactive_dms=1,
        ),
        social=SocialDriveConfig(
            feed_reply_threshold=60,
            proactive_feed_post_drive=80,
            proactive_dm_drive=80,
        ),
    )
    runtime_config = _make_runtime(tmp_path, bots=[bot])
    llm = ScriptedLLM()
    adapter = RecordingAdapter()
    actor, adapter, store, _workspace, _skill_manager, _cfg = _make_actor(
        tmp_path,
        llm=llm,
        bot=bot,
        runtime_config=runtime_config,
        adapter=adapter,
    )

    class PostLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            json_mode: bool = False,
            model_override: str | None = None,
        ) -> LLMResponse:
            del model_override
            self.calls += 1
            if tools is None:
                return LLMResponse(
                    content=json.dumps(
                        {
                            "action": "post_feed",
                            "impulse": 95,
                            "reason": "今天咖啡真不错",
                        },
                        ensure_ascii=False,
                    ),
                    usage=LLMUsage(),
                )
            last = messages[-1] if messages else {}
            if last.get("role") == "tool":
                return LLMResponse(content="", usage=LLMUsage())
            if "[自主生活心跳]" in json.dumps(messages, ensure_ascii=False):
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-hb-post",
                            name="create_feed_post",
                            arguments_json=json.dumps(
                                {"content": "今天的咖啡真不错"},
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=LLMUsage(),
                )
            del json_mode
            return LLMResponse(content="", usage=LLMUsage())

    try:
        await actor.start()
        actor.heartbeat_engine = False  # avoid background ticks; drive manually
        post_llm = PostLLM()
        actor.llm_client = post_llm
        engine = IdleHeartbeatEngine(
            actor=actor,
            llm_client=post_llm,
            recent_activity_cooldown_seconds=0.0,
        )
        now_dt = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
        result = await engine.run_once(now_dt=now_dt)
        assert result["action"] == "post_feed"
        assert result["queued"] is True
        await _wait_until(
            lambda: bool(adapter.created_posts), timeout=6.0
        )
        await _wait_until(
            lambda: store.get_state("heartbeat_daily_posts") == "1",
            timeout=3.0,
        )
        assert adapter.created_posts[-1]["content"] == "今天的咖啡真不错"
        assert not adapter.sent
        # A second heartbeat on same day is blocked by daily limit and
        # creates no new feed post.
        calls_before = post_llm.calls
        second = await engine.run_once(now_dt=now_dt)
        assert second["executed"] is False
        assert second.get("gate_reason") == "daily_post_limit"
        assert post_llm.calls == calls_before + 1  # heartbeat LLM only
        await asyncio.sleep(0.2)
        assert len(adapter.created_posts) == 1
        assert actor.heartbeat_engine is False
        assert adapter.created_posts
    finally:
        await actor.stop()
        store.close()

async def test_reminder_tick_retries_failed_injection_and_dedups_event(
    tmp_path: Path,
) -> None:
    _bots_dir, _workspace, store, _bot = _make_workspace(tmp_path)

    class _FlakyPersistingActor:
        def __init__(self) -> None:
            self.fail_ids: set[str] = set()
            self.envelopes: list[InboundEnvelope] = []

        def effective_timezone(self) -> str:
            return "Asia/Shanghai"

        def ingest_event(self, envelope: Any) -> tuple[int, bool]:
            if not isinstance(envelope, InboundEnvelope):
                envelope = InboundEnvelope.model_validate(envelope)
            self.envelopes.append(envelope)
            reminder_id = str(envelope.meta.get("reminder_id") or "")
            if reminder_id in self.fail_ids:
                self.fail_ids.discard(reminder_id)
                raise RuntimeError("transient ingest failure")
            seq, inserted = store.append_event(
                channel_type=envelope.channel_type,
                channel_id=envelope.channel_id,
                channel_label=envelope.channel_label or envelope.channel_id,
                role="user",
                sender_type="system",
                sender_id="reminder",
                sender_name=envelope.sender_name,
                content=envelope.text,
                external_msg_id=envelope.external_msg_id,
                meta=dict(envelope.meta),
            )
            return int(seq), bool(inserted)

    actor = _FlakyPersistingActor()
    now_s = 1_767_225_600.0
    scheduler = ReminderScheduler(
        store=store,
        actor=actor,
        poll_interval=0.05,
        now_func=lambda: now_s,
    )
    try:
        first = scheduler.create_reminder(
            "第一次提醒",
            channel="cli",
            channel_id="terminal",
            delay_minutes=1,
        )
        second = scheduler.create_reminder(
            "第二次提醒",
            channel="cli",
            channel_id="terminal",
            delay_minutes=1,
        )
        due_ms = int(first["next_run_at"])
        assert int(second["next_run_at"]) == due_ms
        actor.fail_ids.add(first["id"])
        before_events = store.count_events()

        fired = await scheduler.tick(now_ms=due_ms)
        assert fired == 1
        first_row = store.get_reminder(first["id"])
        second_row = store.get_reminder(second["id"])
        assert first_row is not None and first_row["status"] == "active"
        assert int(first_row["next_run_at"]) == due_ms
        assert first_row["last_fired_at"] is None
        assert second_row is not None and second_row["status"] == "fired"
        assert int(second_row["last_fired_at"]) == due_ms
        assert store.count_events() == before_events + 1
        error_logs = store.list_audit_logs(event_type="reminder_op")
        assert any(
            log["detail"].get("operation") == "inject_error"
            and log["detail"].get("reminder_id") == first["id"]
            for log in error_logs
        )
        assert not any(
            log["detail"].get("reminder_id") == first["id"]
            for log in store.list_audit_logs(event_type="reminder_fired")
        )

        fired_retry = await scheduler.tick(now_ms=due_ms)
        assert fired_retry == 1
        first_row = store.get_reminder(first["id"])
        assert first_row is not None and first_row["status"] == "fired"
        assert int(first_row["last_fired_at"]) == due_ms
        assert store.count_events() == before_events + 2
        first_envelopes = [
            envelope
            for envelope in actor.envelopes
            if envelope.meta.get("reminder_id") == first["id"]
        ]
        assert len(first_envelopes) == 2
        expected_external_id = f"reminder:{first['id']}:{due_ms}"
        assert all(
            envelope.external_msg_id == expected_external_id
            for envelope in first_envelopes
        )
        assert all(
            int(envelope.meta.get("next_run_at") or 0) == due_ms
            for envelope in first_envelopes
        )

        # Re-injecting the same reminder occurrence must not duplicate events.
        await scheduler._inject_due(
            {
                **dict(first),
                "next_run_at": due_ms,
            }
        )
        assert store.count_events() == before_events + 2
    finally:
        store.close()
