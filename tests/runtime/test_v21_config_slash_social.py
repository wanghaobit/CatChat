from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Self

import httpx
import pytest

from agent_runtime import runtime_overrides
from agent_runtime.actor import BotActor
from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.channels.base import CLIChannelAdapter
from agent_runtime.channels.clawchat_adapter import ClawChatAdapter
from agent_runtime.channels.cli_client import (
    STANDALONE_MODE,
    run_cli_session,
)
from agent_runtime.config import (
    BotConfig,
    HeartbeatConfig,
    LlmConfig,
    ProviderConfig,
    RuntimeConfig,
    RuntimeDefaults,
    SkillsPolicyConfig,
    SocialDriveConfig,
    load_config,
)
from agent_runtime.group_triage import GroupTriageEngine
from agent_runtime.llm_client import LLMResponse, LLMUsage
from agent_runtime.main import AgentRuntimeManager
from agent_runtime.prompt_builder import (
    PromptBuilder,
    turn_continuation_instruction,
)
from agent_runtime.runtime_overrides import (
    apply_overrides_to_config,
    build_public_config_view,
    load_runtime_overrides,
    mask_api_key,
    update_bot_runtime_config,
    update_global_runtime_config,
)
from agent_runtime.session_store import SessionStore
from agent_runtime.skill_manager import SkillManager
from agent_runtime.slash_commands import SlashCommandEngine
from agent_runtime.timezone_utils import (
    format_local_clock,
    format_local_datetime,
    is_in_quiet_hours,
    now_in_timezone,
    resolve_timezone,
    validate_timezone,
)
from agent_runtime.tool_registry import ToolRegistry, TurnContext
from agent_runtime.tools.chat_tools import ChatTools


# ---------------------------------------------------------------------------
# Test doubles / helpers
# ---------------------------------------------------------------------------
class RecordingLLM:
    def __init__(self, config: LlmConfig | None = None) -> None:
        self.config = config
        self.calls: list[dict[str, Any]] = []
        self.closed = False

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
        return LLMResponse(content="ok", usage=LLMUsage())

    async def aclose(self) -> None:
        self.closed = True


class RecordingAdapter:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.files: list[dict[str, Any]] = []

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
        message_id = f"sent-{len(self.sent) + len(self.files) + 1}"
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
        message_id = f"file-{len(self.files) + 1}"
        self.files.append(
            {
                "channel_id": channel_id,
                "file_path": file_path,
                "text": text,
                "reply_to_message_id": reply_to_message_id,
                "client_nonce": client_nonce,
                "is_autonomous": is_autonomous,
            }
        )
        return {"ok": True, "id": message_id, "message": {"id": message_id}}

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        del channel_id, is_typing

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        return {"conversationId": channel_id, "inFlightSpeakers": []}


class FakeJobManager:
    def __init__(self, jobs: list[dict[str, Any]] | None = None) -> None:
        self.jobs = [dict(job) for job in (jobs or [])]
        self.cancelled: list[tuple[str, str]] = []

    def list_jobs(self, include_finished: bool = False) -> list[dict[str, Any]]:
        if include_finished:
            return [dict(job) for job in self.jobs]
        return [
            dict(job)
            for job in self.jobs
            if str(job.get("status", "running")) == "running"
        ]

    async def cancel_job(self, job_id: str, reason: str = "") -> dict[str, Any]:
        self.cancelled.append((job_id, reason))
        for job in self.jobs:
            if str(job.get("job_id") or job.get("id")) == str(job_id):
                job["status"] = "cancelled"
        return {"ok": True}


class FakeReminderScheduler:
    def __init__(
        self, reminders: list[dict[str, Any]] | None = None
    ) -> None:
        self.reminders = [dict(item) for item in (reminders or [])]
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
        return {"ok": True}


def _make_bot(**overrides: Any) -> BotConfig:
    payload: dict[str, Any] = {
        "id": "xiaohe",
        "display_name": "小禾",
        "account_id": "xiaohe",
        "bot_token": "test-token",
        "bio": "喜欢折腾代码和咖啡",
        "persona_template": "tech_friend",
        "social": SocialDriveConfig(
            group_reply_threshold=58,
            feed_reply_threshold=62,
            turn_continuation_drive=25,
            proactive_feed_post_drive=25,
            proactive_dm_drive=15,
        ),
        "heartbeat": HeartbeatConfig(),
    }
    payload.update(overrides)
    return BotConfig(**payload)


def _default_runtime(tmp_path: Path, **overrides: Any) -> RuntimeConfig:
    payload: dict[str, Any] = {
        "control_host": "127.0.0.1",
        "control_port": 8788,
        "chat_server_url": "http://127.0.0.1:1",
        "bots_dir": tmp_path / "bots",
        "timezone": "Asia/Shanghai",
        "providers": {
            "deepseek": ProviderConfig(
                "https://deepseek.test/v1",
                "sk-global-secret-1234",
                "deepseek-chat",
            ),
            "local": ProviderConfig(
                "http://127.0.0.1:11434/v1",
                "ollama-local-key",
                "qwen2.5:14b",
            ),
        },
        "defaults": RuntimeDefaults(
            llm=LlmConfig(
                provider="deepseek",
                base_url="https://deepseek.test/v1",
                api_key="sk-global-secret-1234",
                model="deepseek-chat",
                triage_model="deepseek-triage",
                context_window_tokens=32000,
            ),
            skills=SkillsPolicyConfig(),
        ),
        "bots": [_make_bot()],
    }
    payload.update(overrides)
    return RuntimeConfig(**payload)


def _make_stack(
    tmp_path: Path,
    *,
    config: RuntimeConfig | None = None,
    start_store: bool = True,
) -> dict[str, Any]:
    runtime_config = config or _default_runtime(tmp_path)
    bot = runtime_config.bots[0]
    workspace = BotWorkspace.from_bot_config(runtime_config.bots_dir, bot)
    store = SessionStore(workspace.root)
    skill_manager = SkillManager(
        workspace, policy=runtime_config.defaults.skills, store=store
    )
    resolved = bot.resolved_llm(runtime_config)
    llm = RecordingLLM(resolved)
    adapter = RecordingAdapter()
    cli_adapter = CLIChannelAdapter()
    actor = BotActor(
        bot_config=bot,
        workspace=workspace,
        store=store,
        skill_manager=skill_manager,
        llm_client=llm,
        adapters={
            "cli": cli_adapter,
            "clawchat_dm": adapter,
            "clawchat_group": adapter,
            "clawchat": adapter,
        },
        runtime_config=runtime_config,
        read_delay_range=(0.0, 0.0),
        in_flight_wait_sec=0.0,
    )
    if start_store:
        # Ensure the store starts with a fresh epoch carrying Zone A.
        actor._ensure_initial_epoch()
    return {
        "config": runtime_config,
        "bot": bot,
        "workspace": workspace,
        "store": store,
        "skill_manager": skill_manager,
        "llm": llm,
        "adapter": adapter,
        "actor": actor,
    }


def _cleanup_stack(stack: dict[str, Any]) -> None:
    store = stack.get("store")
    if store is not None:
        store.close()


# ---------------------------------------------------------------------------
# 1. Timezone utilities
# ---------------------------------------------------------------------------
def test_timezone_utils_validation_resolution_and_formatting() -> None:
    assert validate_timezone("Asia/Shanghai") == "Asia/Shanghai"
    assert validate_timezone("") == ""
    assert validate_timezone(None) == ""
    with pytest.raises(ValueError):
        validate_timezone("Mars/Olympus")
    with pytest.raises(ValueError):
        validate_timezone("/etc/passwd")

    tz = resolve_timezone("Asia/Shanghai")
    sample = datetime(2026, 1, 15, 12, 0, tzinfo=tz)
    assert sample.utcoffset() == timedelta(hours=8)
    assert now_in_timezone("UTC").utcoffset() == timedelta(0)
    # Invalid names fall back safely to the host local timezone.
    local_offset = datetime.now().astimezone().utcoffset()
    assert resolve_timezone("Bad/Zone").utcoffset(
        datetime.now()
    ) == local_offset

    ts_ms = int(
        datetime(2026, 1, 15, 0, 0, tzinfo=UTC).timestamp() * 1000
    )
    assert format_local_clock(ts_ms, "UTC") == "00:00"
    assert format_local_clock(ts_ms, "Asia/Shanghai") == "08:00"
    assert format_local_clock(ts_ms, "America/Los_Angeles") == "16:00"
    formatted = format_local_datetime(ts_ms, "Asia/Shanghai")
    assert formatted.startswith("2026-01-15 08:00 (")
    assert formatted.endswith(")")


def test_timezone_utils_quiet_hours_cross_midnight_and_same_day() -> None:
    tz = UTC

    def at(hour: int, minute: int) -> datetime:
        return datetime(2026, 1, 15, hour, minute, tzinfo=tz)

    # Cross-midnight 23:30-08:00
    assert is_in_quiet_hours(at(23, 30), "23:30", "08:00") is True
    assert is_in_quiet_hours(at(23, 59), "23:30", "08:00") is True
    assert is_in_quiet_hours(at(0, 0), "23:30", "08:00") is True
    assert is_in_quiet_hours(at(7, 59), "23:30", "08:00") is True
    assert is_in_quiet_hours(at(8, 0), "23:30", "08:00") is False
    assert is_in_quiet_hours(at(23, 29), "23:30", "08:00") is False
    assert is_in_quiet_hours(at(12, 0), "23:30", "08:00") is False

    # Same-day 01:00-07:00
    assert is_in_quiet_hours(at(0, 59), "01:00", "07:00") is False
    assert is_in_quiet_hours(at(1, 0), "01:00", "07:00") is True
    assert is_in_quiet_hours(at(6, 59), "01:00", "07:00") is True
    assert is_in_quiet_hours(at(7, 0), "01:00", "07:00") is False

    # Equal bounds disable quiet hours; malformed values are safe.
    assert is_in_quiet_hours(at(12, 0), "08:00", "08:00") is False
    assert is_in_quiet_hours(at(12, 0), "bad", "08:00") is False


# ---------------------------------------------------------------------------
# 2. Config models / provider resolution / overrides
# ---------------------------------------------------------------------------
def test_config_dataclasses_and_legacy_social_compatibility(
    tmp_path: Path,
) -> None:
    clamped = SocialDriveConfig(
        group_reply_threshold=150,
        feed_reply_threshold=-5,
        turn_continuation_drive=101,
        proactive_feed_post_drive=-1,
        proactive_dm_drive=99,
    )
    assert clamped.group_reply_threshold == 100
    assert clamped.feed_reply_threshold == 0
    assert clamped.turn_continuation_drive == 100
    assert clamped.proactive_feed_post_drive == 0
    assert clamped.proactive_dm_drive == 99
    defaults = HeartbeatConfig()
    assert defaults.enabled is True
    assert defaults.min_interval_minutes == 60
    assert defaults.max_interval_minutes == 240
    assert defaults.quiet_hours_start == "23:30"
    assert defaults.quiet_hours_end == "08:00"

    yaml_path = tmp_path / "bots.yaml"
    yaml_path.write_text(
        (
            "providers:\n"
            "  deepseek:\n"
            "    base_url: \"https://pool.deepseek/v1\"\n"
            "    api_key: \"sk-pool-key\"\n"
            "    default_model: \"pool-model\"\n"
            "  local:\n"
            "    base_url: \"http://127.0.0.1:11434/v1\"\n"
            "    api_key: \"ollama-key\"\n"
            "    default_model: \"qwen-local\"\n"
            "defaults:\n"
            "  llm:\n"
            "    provider: \"deepseek\"\n"
            "bots:\n"
            "  - id: \"legacy\"\n"
            "    display_name: \"旧字段Bot\"\n"
            "    account_id: \"legacy\"\n"
            "    group_interest_threshold: 61\n"
            "    feed_interest_threshold: 66\n"
            "  - id: \"social\"\n"
            "    display_name: \"新字段Bot\"\n"
            "    account_id: \"social\"\n"
            "    social:\n"
            "      group_reply_threshold: 44\n"
            "      feed_reply_threshold: 70\n"
            "      turn_continuation_drive: 80\n"
            "      proactive_feed_post_drive: 30\n"
            "      proactive_dm_drive: 5\n"
            "    llm:\n"
            "      provider: \"local\"\n"
            "      model: \"bot-qwen\"\n"
        ),
        encoding="utf-8",
    )
    config = load_config(
        yaml_path, env={"CLAWCHAT_TIMEZONE": "Asia/Tokyo"}
    )
    assert config.timezone == "Asia/Tokyo"
    legacy, social = config.bots
    # Legacy flat thresholds are inherited into social and stay in sync.
    assert legacy.social.group_reply_threshold == 61
    assert legacy.social.feed_reply_threshold == 66
    assert legacy.group_interest_threshold == 61
    assert legacy.feed_interest_threshold == 66
    assert social.social.turn_continuation_drive == 80
    assert social.group_interest_threshold == 44
    assert social.feed_interest_threshold == 70

    legacy_resolved = legacy.resolved_llm(config)
    assert legacy_resolved.provider == "deepseek"
    assert legacy_resolved.base_url == "https://pool.deepseek/v1"
    assert legacy_resolved.api_key == "sk-pool-key"
    assert legacy_resolved.model == "pool-model"
    # Also supports the old explicit-argument form.
    old_form = legacy.resolved_llm(
        config.defaults.llm, providers=config.providers
    )
    assert old_form.base_url == "https://pool.deepseek/v1"

    social_resolved = social.resolved_llm(config)
    assert social_resolved.provider == "local"
    assert social_resolved.base_url == "http://127.0.0.1:11434/v1"
    assert social_resolved.api_key == "ollama-key"
    assert social_resolved.model == "bot-qwen"

    # YAML timezone overrides environment fallback.
    yaml_path.write_text(
        (
            "timezone: \"Europe/London\"\n"
            "providers: {}\n"
            "defaults: {llm: {model: \"global\"}}\n"
            "bots:\n"
            "  - id: \"x\"\n"
            "    display_name: \"X\"\n"
            "    account_id: \"x\"\n"
            "    llm: {model: \"bot-model\"}\n"
        ),
        encoding="utf-8",
    )
    config2 = load_config(
        yaml_path, env={"CLAWCHAT_TIMEZONE": "Asia/Tokyo"}
    )
    assert config2.timezone == "Europe/London"
    bot_only_model = config2.bots[0].resolved_llm(config2)
    assert bot_only_model.model == "bot-model"


def test_runtime_overrides_mask_update_persist_hot_apply_and_reload(
    tmp_path: Path,
) -> None:
    config = _default_runtime(tmp_path)
    view = build_public_config_view(config)
    dumped = json.dumps(view, ensure_ascii=False)
    assert "sk-global-secret-1234" not in dumped
    assert "ollama-local-key" not in dumped
    assert view["timezone"] == "Asia/Shanghai"
    assert view["providers"]["deepseek"]["apiKeyConfigured"] is True
    assert view["providers"]["deepseek"]["apiKeyMasked"] == "sk-****1234"
    assert view["defaultLlm"]["apiKeyMasked"] == "sk-****1234"
    assert view["bots"][0]["social"]["groupReplyThreshold"] == 58
    assert view["bots"][0]["heartbeat"]["enabled"] is True

    assert mask_api_key("") == ""
    assert mask_api_key("short") == "****"
    assert mask_api_key("12345678") == "****"
    assert mask_api_key("123456789") == "123****6789"

    # A bot override key is masked too and never leaks in the public view.
    config.bots[0].llm = {
        "provider": "deepseek",
        "api_key": "sk-bot-override-secret",
        "model": "bot-model",
    }
    overridden = build_public_config_view(config)
    dump2 = json.dumps(overridden, ensure_ascii=False)
    assert "sk-bot-override-secret" not in dump2
    assert overridden["bots"][0]["useCustomLlm"] is True
    assert (
        overridden["bots"][0]["llmOverride"]["apiKeyMasked"]
        == "sk-****cret"
    )
    config.bots[0].llm = {}
    config.bots[0].use_custom_llm = False

    # Persistence file is private; API keys survive reload.
    yaml_path = tmp_path / "reload.yaml"
    yaml_path.write_text(
        (
            "timezone: \"Asia/Shanghai\"\n"
            "providers:\n"
            "  deepseek:\n"
            "    base_url: \"https://deepseek.test/v1\"\n"
            "    api_key: \"sk-global-secret-1234\"\n"
            "    default_model: \"deepseek-chat\"\n"
            "  local:\n"
            "    base_url: \"http://127.0.0.1:11434/v1\"\n"
            "    api_key: \"ollama-local-key\"\n"
            "    default_model: \"qwen2.5:14b\"\n"
            "defaults:\n"
            "  llm:\n"
            "    provider: \"deepseek\"\n"
            "    base_url: \"https://deepseek.test/v1\"\n"
            "    api_key: \"sk-global-secret-1234\"\n"
            "    model: \"deepseek-chat\"\n"
            "    triage_model: \"deepseek-triage\"\n"
            "bots:\n"
            "  - id: \"xiaohe\"\n"
            "    display_name: \"小禾\"\n"
            "    account_id: \"xiaohe\"\n"
        ),
        encoding="utf-8",
    )

    async def _exercise() -> None:
        manager = AgentRuntimeManager(
            config,
            llm_factory=lambda _bot, resolved: RecordingLLM(resolved),
            adapter_factory=lambda _bot, _actor, _cfg: RecordingAdapter(),
            start_control_bus=False,
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
        )
        await manager.start()
        try:
            actor = manager.actors["xiaohe"]
            old_client = actor.llm_client
            result = await update_global_runtime_config(
                manager,
                {
                    "timezone": "America/New_York",
                    "providers": {
                        "deepseek": {
                            "baseUrl": "https://deepseek.test/v2",
                            "apiKey": "",
                            "defaultModel": "deepseek-v2",
                        }
                    },
                    "defaultLlm": {
                        "provider": "deepseek",
                        "apiKey": "",
                        "model": "global-v2",
                        "triageModel": "triage-v2",
                    },
                },
            )
            assert result["timezone"] == "America/New_York"
            assert result["defaultLlm"]["model"] == "global-v2"
            assert "sk-global-secret-1234" not in json.dumps(result)
            # Empty apiKey updates preserve existing secrets.
            assert config.providers["deepseek"].api_key == (
                "sk-global-secret-1234"
            )
            assert config.defaults.llm.api_key == "sk-global-secret-1234"
            assert config.providers["deepseek"].base_url == (
                "https://deepseek.test/v2"
            )
            assert actor.effective_timezone() == "America/New_York"
            assert actor.llm_config.model == "global-v2"
            assert actor.triage_engine.model_override == "triage-v2"
            assert actor.llm_client is not old_client
            assert old_client.closed is True
            assert manager.llm_clients["xiaohe"] is actor.llm_client

            # Explicit non-empty apiKey replaces the stored secret.
            await update_global_runtime_config(
                manager,
                {
                    "providers": {
                        "deepseek": {"apiKey": "sk-rotated-secret-9999"}
                    }
                },
            )
            assert config.providers["deepseek"].api_key == (
                "sk-rotated-secret-9999"
            )
            assert "sk-rotated-secret-9999" not in json.dumps(
                build_public_config_view(config)
            )

            bot_result = await update_bot_runtime_config(
                manager,
                "xiaohe",
                {
                    "useCustomLlm": True,
                    "llmOverride": {
                        "provider": "local",
                        "model": "bot-model-x",
                        "apiKey": "",
                        "triageModel": "bot-triage",
                    },
                    "social": {
                        "groupReplyThreshold": 77,
                        "turnContinuationDrive": 20,
                    },
                    "heartbeat": {
                        "enabled": False,
                        "quietHoursStart": "22:00",
                    },
                    "enableShell": True,
                },
            )
            assert bot_result["bots"][0]["useCustomLlm"] is True
            assert bot_result["bots"][0]["enableShell"] is True
            assert bot_result["bots"][0]["social"]["groupReplyThreshold"] == 77
            assert config.bots[0].group_interest_threshold == 77
            assert actor.llm_config.provider == "local"
            assert actor.llm_config.model == "bot-model-x"
            assert actor.llm_config.triage_model == "bot-triage"
            assert actor.triage_engine.model_override == "bot-triage"
            assert actor.tool_registry.enable_shell is True
            assert "run_shell" in actor.tool_registry.names
            assert actor.bot_config.heartbeat.enabled is False

            # Empty apiKey in a later bot update preserves existing override key.
            config.bots[0].llm["api_key"] = "sk-bot-secret-5555"
            await update_bot_runtime_config(
                manager,
                "xiaohe",
                {
                    "llmOverride": {
                        "model": "bot-model-y",
                        "apiKey": "",
                    }
                },
            )
            assert config.bots[0].llm["api_key"] == "sk-bot-secret-5555"
            assert config.bots[0].llm["model"] == "bot-model-y"
            view_after = build_public_config_view(config)
            assert "sk-bot-secret-5555" not in json.dumps(view_after)
            assert view_after["bots"][0]["resolvedLlm"]["model"] == (
                "bot-model-y"
            )

            # useCustomLlm=False clears override and follows global again.
            await update_bot_runtime_config(
                manager, "xiaohe", {"useCustomLlm": False}
            )
            assert config.bots[0].llm == {}
            assert config.bots[0].use_custom_llm is False
            assert actor.llm_config.provider == "deepseek"
            assert actor.llm_config.model == "global-v2"
            assert actor.tool_registry.enable_shell is True

            override_path = tmp_path / "bots" / "_runtime_overrides.json"
            assert override_path.is_file()
            assert (override_path.stat().st_mode & 0o777) == 0o600
            raw_file = json.loads(override_path.read_text(encoding="utf-8"))
            assert raw_file["global"]["timezone"] == "America/New_York"
            assert raw_file["bots"]["xiaohe"]["use_custom_llm"] is False
        finally:
            await manager.stop()

    asyncio.run(_exercise())

    # Fresh startup config loads and merges the persisted override layer.
    reloaded = load_config(yaml_path, env={})
    apply_overrides_to_config(reloaded, load_runtime_overrides(tmp_path / "bots"))
    assert reloaded.timezone == "America/New_York"
    assert reloaded.providers["deepseek"].base_url == (
        "https://deepseek.test/v2"
    )
    assert reloaded.providers["deepseek"].api_key == (
        "sk-rotated-secret-9999"
    )
    assert reloaded.defaults.llm.model == "global-v2"
    assert reloaded.bots[0].social.group_reply_threshold == 77
    assert reloaded.bots[0].heartbeat.enabled is False
    assert reloaded.bots[0].enable_shell is True
    assert reloaded.bots[0].resolved_llm(reloaded).model == "global-v2"


async def test_test_llm_connectivity_success_validation_and_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _default_runtime(tmp_path)
    manager = AgentRuntimeManager(
        config, start_control_bus=False
    )
    captured: list[dict[str, Any]] = []

    class FakeResponse:
        def __init__(self, status_code: int = 200, text: str = "") -> None:
            self.status_code = status_code
            self.text = text

    class FakeAsyncClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured.append({"args": args, "kwargs": kwargs})

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(
            self, url: str, *, headers: dict[str, str], json: dict[str, Any]
        ) -> FakeResponse:
            captured.append(
                {"url": url, "headers": headers, "json": json}
            )
            return FakeResponse(200, "")

    monkeypatch.setattr(
        runtime_overrides.httpx, "AsyncClient", FakeAsyncClient
    )
    success = await runtime_overrides.test_llm_connectivity(
        manager,
        {
            "provider": "local",
            "baseUrl": "http://127.0.0.1:11434/v1",
            "apiKey": "",
            "model": "qwen2.5:14b",
            "fallbackBotId": "xiaohe",
        },
    )
    assert success["ok"] is True
    assert success["message"] == "连接成功"
    assert success["model"] == "qwen2.5:14b"
    assert success["latencyMs"] >= 0
    post_call = next(item for item in captured if "url" in item)
    assert post_call["url"] == "http://127.0.0.1:11434/v1/chat/completions"
    assert post_call["json"]["max_tokens"] == 8
    assert post_call["json"]["messages"][0]["content"] == "ping"
    # Empty apiKey falls back to the provider pool's stored key.
    assert post_call["headers"]["Authorization"] == "Bearer ollama-local-key"
    assert captured[0]["kwargs"]["timeout"] == 12.0
    assert captured[0]["kwargs"]["trust_env"] is False

    # Missing key / model / baseUrl validation errors do not leak secrets.
    # Force all key sources empty to verify apiKey validation.
    no_key_manager = AgentRuntimeManager(
        RuntimeConfig(
            bots_dir=tmp_path / "empty",
            defaults=RuntimeDefaults(
                llm=LlmConfig(base_url="", api_key="")
            ),
            bots=[_make_bot()],
        ),
        start_control_bus=False,
    )
    no_key = await runtime_overrides.test_llm_connectivity(
        no_key_manager,
        {
            "provider": "unknown",
            "baseUrl": "https://example.invalid/v1",
            "model": "m",
            "apiKey": "",
        },
    )
    assert no_key["ok"] is False
    assert "apiKey" in no_key["message"]
    assert no_key_manager.actors == {}

    no_base = await runtime_overrides.test_llm_connectivity(
        no_key_manager,
        {"model": "m", "apiKey": "sk-test"},
    )
    assert no_base["ok"] is False
    assert no_base["message"] == "baseUrl 不能为空"

    # Error responses redact the raw API key.
    secret = "sk-super-secret-leak-check"

    class ErrorAsyncClient(FakeAsyncClient):
        async def post(self, *args: Any, **kwargs: Any) -> FakeResponse:
            return FakeResponse(401, f"invalid key {secret}")

    monkeypatch.setattr(
        runtime_overrides.httpx, "AsyncClient", ErrorAsyncClient
    )
    failure = await runtime_overrides.test_llm_connectivity(
        manager,
        {
            "baseUrl": "https://example.invalid/v1",
            "apiKey": secret,
            "model": "m",
        },
    )
    assert failure["ok"] is False
    assert secret not in failure["message"]
    assert "****" in failure["message"]


# ---------------------------------------------------------------------------
# 3. Prompt builder social directive / running jobs / timezone
# ---------------------------------------------------------------------------
async def test_prompt_builder_social_directive_running_jobs_and_timezone(
    tmp_path: Path,
) -> None:
    stack = _make_stack(tmp_path)
    store: SessionStore = stack["store"]
    try:
        low = turn_continuation_instruction(10)
        mid = turn_continuation_instruction(50)
        high = turn_continuation_instruction(80)
        assert "不要为了延续话题" in low
        assert "自然聊天，只有真的好奇时才顺口追问" in mid
        assert "氛围融洽时可以主动抛个问题或轻松搭话" in high

        store.append_event(
            channel_type="cli",
            channel_id="terminal",
            channel_label="终端 CLI",
            role="user",
            sender_type="user",
            sender_id="owner",
            sender_name="owner",
            content="历史消息",
            ts=1_800_000_000_000,
        )
        store.advance_watermark(store.fetch_unprocessed(0)[-1].seq)
        baseline = PromptBuilder.build_messages(
            store,
            [],
            turn_directive="channel=群聊「测试」 | type=clawchat_group",
            now_ms=1_800_000_100_000,
            timezone="Asia/Shanghai",
            turn_continuation_drive=25,
        )
        jobs = [
            {
                "job_id": "job_a1b2",
                "title": "整理月度账单",
                "elapsed_seconds": 18,
                "output_tail": "Processing row 420...",
            }
        ]
        with_jobs = PromptBuilder.build_messages(
            store,
            [],
            turn_directive="channel=群聊「测试」 | type=clawchat_group",
            now_ms=1_800_000_100_000,
            timezone="Asia/Shanghai",
            running_jobs=jobs,
            turn_continuation_drive=10,
        )
        assert with_jobs[0] == baseline[0]
        assert with_jobs[:-1] == baseline[:-1]
        zone_c = with_jobs[-1]["content"]
        text = zone_c if isinstance(zone_c, str) else zone_c[0]["text"]
        assert "[RUNNING JOBS]" in text
        assert "job_a1b2" in text
        assert "整理月度账单" in text
        assert "elapsed=18s" in text
        assert "Processing row 420..." in text
        assert "cancel_job(job_id)" in text
        assert "不要为了延续话题" in text
        assert "2027-01-15 16:01" in text  # 1_800_000_100_000 ms in Asia/Shanghai
        expected_clock = format_local_clock(
            1_800_000_000_000, "Asia/Shanghai"
        )
        assert f"[{expected_clock} | 终端 CLI | owner]: 历史消息" in (
            with_jobs[1]["content"]
        )
        # Running jobs never leak into Zone A / history.
        assert "[RUNNING JOBS]" not in with_jobs[0]["content"]
        assert all(
            "[RUNNING JOBS]" not in str(message.get("content"))
            for message in with_jobs[1:-1]
        )

        # Medium/high drive inject their matching directives.
        for drive, expected in (
            (50, "只有真的好奇时才顺口追问"),
            (80, "主动抛个问题或轻松搭话"),
        ):
            built = PromptBuilder.build_messages(
                store,
                [],
                turn_directive="type=clawchat_group",
                now_ms=1_800_000_100_000,
                turn_continuation_drive=drive,
            )
            last_text = str(built[-1]["content"])
            assert expected in last_text
    finally:
        _cleanup_stack(stack)


async def test_group_triage_dynamic_thresholds_and_bot_ball_suppression(
    tmp_path: Path,
) -> None:
    stack = _make_stack(tmp_path)
    workspace = stack["workspace"]
    bot = stack["bot"]
    engine = GroupTriageEngine(bot_config=bot)
    try:
        bot.social = SocialDriveConfig(
            group_reply_threshold=71,
            feed_reply_threshold=82,
            turn_continuation_drive=25,
        )
        messages = engine._build_messages(
            workspace=workspace,
            recent_events=[],
            batch_events=[
                {
                    "sender_name": "王同学",
                    "sender_type": "user",
                    "channel_label": "群聊",
                    "content": "聊聊异步",
                }
            ],
            channel_type="clawchat_group",
            social_context={
                "bots_since_last_user": 0,
                "trigger_from_bot": False,
                "timezone": "Asia/Shanghai",
            },
        )
        prompt_text = json.dumps(messages, ensure_ascii=False)
        assert "group_reply_threshold=71" in prompt_text
        assert "feed_reply_threshold=82" in prompt_text
        assert "默认判定为 stay_silent" in prompt_text
        assert "thread_winding_down" in prompt_text
        assert "yield_to_user" in prompt_text

        bot.social = SocialDriveConfig(
            group_reply_threshold=33,
            feed_reply_threshold=44,
            turn_continuation_drive=25,
        )
        messages_updated = engine._build_messages(
            workspace=workspace,
            recent_events=[],
            batch_events=[],
            channel_type="clawchat_group",
            social_context={"bots_since_last_user": 0},
        )
        prompt_updated = json.dumps(messages_updated, ensure_ascii=False)
        assert "group_reply_threshold=33" in prompt_updated
        assert "feed_reply_threshold=44" in prompt_updated

        class SpeakLLM:
            def __init__(self) -> None:
                self.calls: list[dict[str, Any]] = []

            async def complete(
                self,
                messages: list[dict[str, Any]],
                *,
                json_mode: bool = False,
                model_override: str | None = None,
            ) -> LLMResponse:
                self.calls.append(
                    {"messages": messages, "json_mode": json_mode}
                )
                return LLMResponse(
                    content=json.dumps(
                        {
                            "interest_score": 95,
                            "relevance_score": 95,
                            "social_fit": "good_addition",
                            "action": "speak",
                            "reason": "想接话",
                        },
                        ensure_ascii=False,
                    ),
                    usage=LLMUsage(),
                )

        # Dynamic default threshold without explicit argument.
        bot.social = SocialDriveConfig(
            group_reply_threshold=70,
            feed_reply_threshold=70,
            turn_continuation_drive=25,
        )
        speak_llm = SpeakLLM()
        decision, should_speak = await engine.evaluate(
            workspace=workspace,
            recent_events=[],
            batch_events=[
                {
                    "sender_type": "bot",
                    "sender_name": "阿周",
                    "content": "大家觉得呢？",
                }
            ],
            channel_type="clawchat_group",
            social_context={
                "trigger_from_bot": True,
                "bots_since_last_user": 2,
            },
            llm=speak_llm,
        )
        assert decision.action == "silent"
        assert decision.social_fit in {
            "thread_winding_down",
            "yield_to_user",
        }
        assert should_speak is False

        # High turn_continuation_drive is allowed to speak again.
        bot.social = SocialDriveConfig(
            group_reply_threshold=70,
            feed_reply_threshold=70,
            turn_continuation_drive=80,
        )
        decision_high, speak_high = await engine.evaluate(
            workspace=workspace,
            recent_events=[],
            batch_events=[
                {
                    "sender_type": "bot",
                    "sender_name": "阿周",
                    "content": "大家觉得呢？",
                }
            ],
            channel_type="clawchat_group",
            social_context={
                "trigger_from_bot": True,
                "bots_since_last_user": 2,
            },
            threshold=50,
            llm=SpeakLLM(),
        )
        assert decision_high.action == "speak"
        assert speak_high is True
    finally:
        _cleanup_stack(stack)


# ---------------------------------------------------------------------------
# 4. Bot profile hot sync + send_file
# ---------------------------------------------------------------------------
async def test_adapter_profile_seed_bot_updated_and_send_file(
    tmp_path: Path,
) -> None:
    bot = _make_bot()
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    store.create_epoch(PromptBuilder.build_zone_a(workspace), "", 0)
    epoch_before = store.get_current_epoch()
    assert epoch_before is not None
    zone_a_before = str(epoch_before["frozen_zone_a"])

    class SinkActor:
        def __init__(self) -> None:
            self.store = store
            self.workspace = workspace
            self.bot_config = bot
            self.display_name = bot.display_name

    actor = SinkActor()
    profile_requests: list[dict[str, Any]] = []
    message_requests: list[dict[str, Any]] = []
    upload_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/internal/bots/profile":
            body = json.loads(request.content.decode("utf-8"))
            profile_requests.append(body)
            return httpx.Response(
                200,
                json={
                    "bot": {
                        "id": "server-bot-id",
                        "displayName": "管理员新名",
                        "bio": "管理员新简介",
                        "online": True,
                    }
                },
            )
        if path == "/internal/uploads":
            upload_requests.append(
                {
                    "params": dict(request.url.params),
                    "content": request.content,
                }
            )
            return httpx.Response(
                201,
                json={
                    "upload": {
                        "id": "up-file-1",
                        "kind": "file",
                        "filename": "report.csv",
                    }
                },
            )
        if path.endswith("/messages"):
            body = json.loads(request.content.decode("utf-8"))
            message_requests.append(body)
            return httpx.Response(
                201,
                json={"message": {"id": "msg-file-1", "type": "file"}},
            )
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})

    try:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            adapter = ClawChatAdapter(
                bot_config=bot,
                chat_server_url="http://gateway.test",
                actor=actor,
                http_client=client,
                retry_attempts=2,
                retry_base_delay=0.0,
            )
            await adapter._sync_profile()
            assert profile_requests
            assert profile_requests[-1]["syncMode"] == "seed"
            assert adapter.server_bot_id == "server-bot-id"
            assert adapter.display_name == "管理员新名"
            assert adapter.bio == "管理员新简介"
            assert bot.display_name == "管理员新名"
            assert bot.bio == "管理员新简介"
            assert actor.display_name == "管理员新名"

            await adapter._handle_raw(
                json.dumps(
                    {
                        "type": "bot.updated",
                        "bot": {
                            "id": "server-bot-id",
                            "displayName": "实时新名",
                            "bio": "实时新简介",
                        },
                    },
                    ensure_ascii=False,
                )
            )
            assert adapter.display_name == "实时新名"
            assert adapter.bio == "实时新简介"
            assert bot.display_name == "实时新名"
            assert bot.bio == "实时新简介"
            assert actor.display_name == "实时新名"
            deltas = store.get_zone_c_deltas()
            assert any(
                "管理员更新了你的昵称/简介" in str(delta)
                and "实时新名" in str(delta)
                and "实时新简介" in str(delta)
                for delta in deltas
            )
            epoch_after = store.get_current_epoch()
            assert epoch_after is not None
            assert epoch_after.epoch_id == (
                epoch_before.epoch_id if epoch_before is not None else 1
            )
            assert str(epoch_after["frozen_zone_a"]) == zone_a_before

            report = workspace.workspace_dir / "report.csv"
            report.write_text("a,b\n1,2\n", encoding="utf-8")
            file_result = await adapter.send_file(
                "conv-file",
                "report.csv",
                text="整理好的 CSV",
                reply_to_message_id="msg-prev",
                client_nonce="file-nonce-1",
                is_autonomous=False,
            )
            assert file_result["ok"] is True
            assert file_result["id"] == "msg-file-1"
            assert upload_requests[-1]["params"]["kind"] == "file"
            assert upload_requests[-1]["params"]["filename"] == "report.csv"
            assert message_requests[-1]["type"] == "file"
            assert message_requests[-1]["uploadId"] == "up-file-1"
            assert message_requests[-1]["text"] == "整理好的 CSV"
            assert message_requests[-1]["replyToId"] == "msg-prev"
            assert message_requests[-1]["clientNonce"] == "file-nonce-1"
    finally:
        store.close()


async def test_chat_tools_send_reply_file_path_sandbox_and_conflicts(
    tmp_path: Path,
) -> None:
    stack = _make_stack(tmp_path)
    workspace: BotWorkspace = stack["workspace"]
    store: SessionStore = stack["store"]
    actor: BotActor = stack["actor"]
    adapter: RecordingAdapter = stack["adapter"]
    workspace_dir = workspace.workspace_dir
    workspace_dir.mkdir(parents=True, exist_ok=True)
    valid_file = workspace_dir / "report.csv"
    valid_file.write_text("a,b\n1,2\n", encoding="utf-8")
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("secret", encoding="utf-8")
    escape_link = workspace_dir / "escape.txt"
    escape_link.symlink_to(outside)
    skills_file = workspace.skills_dir / "registry.json"
    try:
        ctx = TurnContext(
            channel_type="clawchat_dm",
            channel_id="conv-1",
            channel_label="私聊「王同学」",
            mandatory_reply=True,
        )
        chat_tools = ChatTools(actor, get_adapter=actor.get_adapter)
        sent = await chat_tools.send_reply(
            "报表发你", ctx, file_path="report.csv"
        )
        assert sent["ok"] is True
        assert ctx.sent_count == 1
        assert adapter.files
        assert Path(adapter.files[-1]["file_path"]) == valid_file.resolve()
        assert adapter.files[-1]["text"] == "报表发你"
        self_events = [
            event
            for event in store.fetch_unprocessed(0)
            if event.visibility == "self_sent"
        ]
        assert self_events
        assert self_events[-1].content == "报表发你"
        assert self_events[-1].meta.get("file_path") == str(
            valid_file.resolve()
        )

        # image_path + file_path conflict takes precedence.
        conflict = await chat_tools.send_reply(
            "冲突",
            TurnContext(
                channel_type="clawchat_dm",
                channel_id="conv-1",
                channel_label="私聊「王同学」",
            ),
            image_path="a.png",
            file_path="report.csv",
        )
        assert conflict == {
            "ok": False,
            "error": "conflicting_attachments",
            "message": "单条消息不能同时附带图片和文件",
        }
        assert len(adapter.files) == 1

        # Sandbox violations are rejected and audited.
        cases = [
            str(outside),
            "../outside-secret.txt",
            "skills/registry.json",
            "escape.txt",
            "missing.txt",
        ]
        for bad_path in cases:
            bad_ctx = TurnContext(
                channel_type="clawchat_dm",
                channel_id="conv-1",
                channel_label="私聊「王同学」",
                mandatory_reply=True,
            )
            rejected = await chat_tools.send_reply(
                "不应发送", bad_ctx, file_path=bad_path
            )
            assert rejected["ok"] is False
            assert rejected["error"] == "invalid_file_path"
            assert bad_ctx.sent_count == 0
        assert len(adapter.files) == 1
        error_logs = store.list_audit_logs(event_type="error")
        assert any(
            log.get("detail", {}).get("error") == "invalid_file_path"
            and log.get("detail", {}).get("tool") == "send_reply"
            for log in error_logs
        )

        # Tool registry exposes and executes file_path with the same checks.
        registry = ToolRegistry(
            actor=actor,
            bot_config=stack["bot"],
            auto_register=True,
        )
        schema = registry.export_tools()
        send_schema = next(
            tool for tool in schema if tool["function"]["name"] == "send_reply"
        )
        assert "file_path" in send_schema["function"]["parameters"]["properties"]
        raw = await registry.execute(
            "send_reply",
            {"text": "再次发送", "file_path": "report.csv"},
            TurnContext(
                channel_type="clawchat_dm",
                channel_id="conv-1",
                channel_label="私聊「王同学」",
                mandatory_reply=True,
            ),
        )
        parsed = json.loads(raw)
        assert parsed["ok"] is True
        conflict_raw = await registry.execute(
            "send_reply",
            {
                "text": "冲突",
                "image_path": "a.png",
                "file_path": "report.csv",
            },
            TurnContext(
                channel_type="clawchat_dm",
                channel_id="conv-1",
                channel_label="私聊「王同学」",
                mandatory_reply=True,
            ),
        )
        assert json.loads(conflict_raw)["error"] == "conflicting_attachments"
        blocked_raw = await registry.execute(
            "send_reply",
            {"text": "越界", "file_path": "../outside-secret.txt"},
            TurnContext(
                channel_type="clawchat_dm",
                channel_id="conv-1",
                channel_label="私聊「王同学」",
                mandatory_reply=True,
            ),
        )
        assert json.loads(blocked_raw)["error"] == "invalid_file_path"
        assert skills_file.parent.is_dir()
    finally:
        _cleanup_stack(stack)


# ---------------------------------------------------------------------------
# 5. Slash command engine direct
# ---------------------------------------------------------------------------
async def test_slash_engine_status_help_skills_jobs_reminders_and_compact(
    tmp_path: Path,
) -> None:
    stack = _make_stack(tmp_path)
    actor: BotActor = stack["actor"]
    store: SessionStore = stack["store"]
    skill_manager: SkillManager = stack["skill_manager"]
    engine = SlashCommandEngine(actor=actor)
    try:
        store.increment_turns()
        store.increment_turns()
        store.record_audit(
            "llm_call",
            channel_type="cli",
            channel_id="terminal",
            prompt_tokens=100,
            cached_tokens=80,
            completion_tokens=5,
            detail={"iteration": 1},
        )
        skill_manager.upsert_skill(
            action="create",
            slug="coffee-notes",
            title="手冲咖啡笔记",
            summary="记录手冲咖啡风味的一套极简方法",
            tags=["coffee"],
            triggers=["聊到手冲咖啡"],
            non_triggers=["速溶"],
            body="记录产区、处理法与风味。",
            user_requested=True,
        )
        actor.job_manager = FakeJobManager(
            [
                {
                    "job_id": "job_1",
                    "title": "整理账单",
                    "status": "running",
                    "elapsed_seconds": 12,
                    "output_tail": "row 1",
                }
            ]
        )
        actor.reminder_scheduler = FakeReminderScheduler(
            [
                {
                    "id": "rem_1",
                    "status": "active",
                    "channel": "clawchat_dm",
                    "channel_id": "dm-owner",
                    "content": "晚上提醒喝水",
                    "next_run_at": 12345,
                }
            ]
        )

        help_receipt = await engine.execute("xiaohe", "/help")
        for key in (
            "ok",
            "ephemeral",
            "command",
            "title",
            "message",
            "requiresConfirmation",
            "confirmCommand",
            "confirmToken",
            "expiresInSeconds",
            "data",
        ):
            assert key in help_receipt
        assert help_receipt["ok"] is True
        assert help_receipt["ephemeral"] is True
        for name in (
            "/help",
            "/status",
            "/model",
            "/compact",
            "/skills",
            "/jobs",
            "/reminders",
            "/reset",
        ):
            assert name in help_receipt["message"]

        status_receipt = await engine.execute(
            "xiaohe", "/status", user_id="u1", user_role="user"
        )
        assert status_receipt["ok"] is True
        status_text = status_receipt["message"]
        status_data = status_receipt["data"]
        assert "小禾" in status_text
        assert "xiaohe" in status_text
        assert "Epoch:" in status_text
        assert "累计对话轮次: 2" in status_text
        assert "KV Cache 命中率: 0.8000" in status_text
        assert "deepseek-chat" in status_text
        assert "Asia/Shanghai" in status_text
        assert "群聊=58" in status_text
        assert "运行中后台任务: 1" in status_text
        assert "活跃提醒: 1" in status_text
        assert status_data["epochId"] == 1
        assert status_data["totalTurns"] == 2
        assert status_data["runningJobs"] == 1
        assert status_data["activeReminders"] == 1
        assert status_data["timezone"] == "Asia/Shanghai"
        assert status_data["social"]["groupReplyThreshold"] == 58

        skills_list = await engine.execute("xiaohe", "/skills list")
        assert skills_list["ok"] is True
        assert "coffee-notes" in skills_list["message"]
        assert skills_list["data"]["skills"]
        skills_audit = await engine.execute("xiaohe", "/skills audit")
        assert skills_audit["ok"] is True
        assert isinstance(skills_audit["data"]["report"], dict)
        skills_show = await engine.execute(
            "xiaohe", "/skills show coffee-notes"
        )
        assert skills_show["ok"] is True
        assert "手冲咖啡" in skills_show["message"]

        jobs_list = await engine.execute("xiaohe", "/jobs")
        assert jobs_list["ok"] is True
        assert "job_1" in jobs_list["message"]
        assert "整理账单" in jobs_list["message"]
        user_denied = await engine.execute(
            "xiaohe",
            "/jobs cancel job_1",
            user_id="u2",
            user_role="user",
        )
        assert user_denied["ok"] is False
        assert "仅管理员或任务发起者" in user_denied["message"]
        owner_ok = await engine.execute(
            "xiaohe",
            "/jobs cancel job_1",
            user_id="u1",
            user_role="user",
        )
        assert owner_ok["ok"] is False  # no owner metadata -> cannot verify
        admin_cancel = await engine.execute(
            "xiaohe",
            "/jobs cancel job_1",
            user_id="admin",
            user_role="admin",
        )
        assert admin_cancel["ok"] is True
        assert actor.job_manager.cancelled
        assert actor.job_manager.cancelled[-1][0] == "job_1"

        reminders_list = await engine.execute("xiaohe", "/reminders")
        assert reminders_list["ok"] is True
        assert "rem_1" in reminders_list["message"]
        assert "晚上提醒喝水" in reminders_list["message"]
        reminder_cancel = await engine.execute(
            "xiaohe",
            "/reminders cancel rem_1",
            user_id="owner",
            user_role="user",
            convId="dm-owner",
            conversationType="direct",
        )
        assert reminder_cancel["ok"] is True
        assert actor.reminder_scheduler.cancelled == ["rem_1"]

        # Friendly zero-state when engines are not mounted.
        actor.job_manager = None
        actor.reminder_scheduler = None
        assert (await engine.execute("xiaohe", "/jobs"))["data"]["jobs"] == []
        assert (
            await engine.execute("xiaohe", "/reminders")
        )["data"]["reminders"] == []

        calls: list[str] = []
        original_execute = actor.execute_command

        async def wrapped_execute(
            command: str, args: dict[str, Any] | None = None
        ) -> dict[str, Any]:
            calls.append(command)
            if command == "compact":
                return {"ok": True, "compacted": True}
            return await original_execute(command, args or {})

        actor.execute_command = wrapped_execute  # type: ignore[method-assign]
        non_admin_compact = await engine.execute(
            "xiaohe", "/compact", user_role="user"
        )
        assert non_admin_compact["ok"] is False
        admin_compact = await engine.execute(
            "xiaohe", "/compact", user_role="admin"
        )
        assert admin_compact["ok"] is True
        assert admin_compact["data"]["compacted"] is True
        assert calls == ["compact"]
    finally:
        _cleanup_stack(stack)


async def test_slash_engine_model_query_switch_persistence_and_permissions(
    tmp_path: Path,
) -> None:
    stack = _make_stack(tmp_path)
    config: RuntimeConfig = stack["config"]
    actor: BotActor = stack["actor"]
    engine = SlashCommandEngine(actor=actor)
    try:
        query = await engine.execute("xiaohe", "/model", user_role="user")
        assert query["ok"] is True
        assert "deepseek" in query["message"]
        assert "local" in query["message"]
        assert "deepseek-chat" in query["message"]
        assert "sk-global-secret-1234" not in json.dumps(query)
        assert "ollama-local-key" not in json.dumps(query)
        assert query["data"]["availableProviders"] == ["deepseek", "local"]

        denied = await engine.execute(
            "xiaohe", "/model local/qwen2.5:14b", user_role="user"
        )
        assert denied["ok"] is False
        assert "仅管理员可切换模型" in denied["message"]
        assert actor.llm_config.provider == "deepseek"

        switched = await engine.execute(
            "xiaohe",
            "/model local/qwen2.5:14b",
            user_id="admin",
            user_role="admin",
        )
        assert switched["ok"] is True
        assert actor.llm_config.provider == "local"
        assert actor.llm_config.base_url == "http://127.0.0.1:11434/v1"
        assert actor.llm_config.api_key == "ollama-local-key"
        assert actor.llm_config.model == "qwen2.5:14b"
        assert switched["data"]["model"] == "qwen2.5:14b"
        override_path = tmp_path / "bots" / "_runtime_overrides.json"
        assert override_path.is_file()
        saved = json.loads(override_path.read_text(encoding="utf-8"))
        assert (
            saved["bots"]["xiaohe"]["llm_override"]["provider"] == "local"
        )
        assert saved["bots"]["xiaohe"]["use_custom_llm"] is True

        switched_model_only = await engine.execute(
            "xiaohe",
            "/model custom-model --triage custom-triage",
            user_id="admin",
            user_role="admin",
        )
        assert switched_model_only["ok"] is True
        assert actor.llm_config.provider == "local"
        assert actor.llm_config.model == "custom-model"
        assert actor.llm_config.triage_model == "custom-triage"
        assert actor.triage_engine.model_override == "custom-triage"
        public_view = build_public_config_view(config)
        dumped = json.dumps(public_view, ensure_ascii=False)
        assert "ollama-local-key" not in dumped
        assert public_view["bots"][0]["useCustomLlm"] is True

        # Persisted override loads into a fresh config on restart.
        reloaded = RuntimeConfig(
            bots_dir=config.bots_dir,
            timezone=config.timezone,
            providers=dict(config.providers),
            defaults=RuntimeDefaults(
                llm=LlmConfig(
                    provider="deepseek",
                    base_url="https://deepseek.test/v1",
                    api_key="sk-global-secret-1234",
                    model="deepseek-chat",
                    triage_model="deepseek-triage",
                ),
                skills=SkillsPolicyConfig(),
            ),
            bots=[_make_bot()],
        )
        apply_overrides_to_config(reloaded, load_runtime_overrides(config.bots_dir))
        resolved = reloaded.bots[0].resolved_llm(reloaded)
        assert resolved.provider == "local"
        assert resolved.model == "custom-model"
        assert resolved.triage_model == "custom-triage"

        reset_default = await engine.execute(
            "xiaohe",
            "/model default",
            user_id="admin",
            user_role="admin",
        )
        assert reset_default["ok"] is True
        assert actor.llm_config.provider == "deepseek"
        assert actor.llm_config.model == "deepseek-chat"
        assert config.bots[0].llm == {}
        assert config.bots[0].use_custom_llm is False

        # Routed command syntax with residual @mention / --bot is stripped.
        routed = await engine.execute(
            "xiaohe", "/model @小禾 --bot xiaohe", user_role="user"
        )
        assert routed["ok"] is True
        assert routed["data"]["availableProviders"] == ["deepseek", "local"]
    finally:
        _cleanup_stack(stack)


async def test_slash_engine_reset_four_safety_rails_and_file_integrity(
    tmp_path: Path,
) -> None:
    stack = _make_stack(tmp_path)
    workspace: BotWorkspace = stack["workspace"]
    store: SessionStore = stack["store"]
    skill_manager: SkillManager = stack["skill_manager"]
    actor: BotActor = stack["actor"]
    clock = [1_700_000_000.0]
    engine = SlashCommandEngine(actor=actor, now_func=lambda: clock[0])
    try:
        skill_manager.upsert_skill(
            action="create",
            slug="reset-safe-skill",
            title="重置安全测试技能",
            summary="用于验证重置不会改动技能目录",
            tags=["test"],
            triggers=["重置测试"],
            non_triggers=["无"],
            body="技能正文保持不变。",
            user_requested=True,
        )
        tracked_files = [
            workspace.agent_path,
            workspace.soul_path,
            workspace.memory_path,
            workspace.user_path,
            workspace.registry_path,
            workspace.skills_dir / "reset-safe-skill" / "SKILL.md",
        ]
        snapshots = {
            path: path.read_bytes()
            for path in tracked_files
            if path.exists()
        }
        assert snapshots
        assert workspace.agent_path in snapshots
        assert workspace.skills_dir / "reset-safe-skill" / "SKILL.md" in snapshots
        old_epoch = store.get_current_epoch()
        assert old_epoch is not None
        old_epoch_id = int(old_epoch.epoch_id)
        old_seq = store.append_event(
            channel_type="cli",
            channel_id="terminal",
            channel_label="终端 CLI",
            role="user",
            sender_type="user",
            sender_id="owner",
            sender_name="owner",
            content="OLD_HISTORY_SHOULD_DISAPPEAR",
        )[0]
        store.advance_watermark(old_seq)
        store.add_zone_c_delta("旧的临时增量应被清空")
        max_seq = max(event.seq for event in store.fetch_unprocessed(0))
        assert max_seq >= old_seq

        # Rail 1: only administrators may issue or confirm reset.
        denied = await engine.execute(
            "xiaohe", "/reset", user_id="u1", user_role="user"
        )
        assert denied["ok"] is False
        assert "仅管理员" in denied["message"]
        assert denied["confirmToken"] is None
        assert engine._reset_tokens == {}

        # Rail 2: no hard reset / unknown subcommand.
        hard = await engine.execute(
            "xiaohe", "/reset hard", user_id="admin", user_role="admin"
        )
        assert hard["ok"] is False
        assert "不支持硬重置" in hard["message"]
        for filename in (
            "SOUL.md",
            "AGENT.md",
            "MEMORY.md",
            "USER.md",
            "skills/",
        ):
            assert filename in hard["message"]
        assert engine._reset_tokens == {}
        assert store.get_current_epoch().epoch_id == old_epoch_id

        # Rail 3: issue a six-char, 60-second, (bot,user)-bound token.
        issued = await engine.execute(
            "xiaohe", "/reset", user_id="admin", user_role="admin"
        )
        assert issued["ok"] is True
        assert issued["ephemeral"] is True
        assert issued["requiresConfirmation"] is True
        assert issued["expiresInSeconds"] == 60
        token = issued["confirmToken"]
        assert isinstance(token, str) and re.fullmatch(r"[A-Z0-9]{6}", token)
        assert issued["confirmCommand"] == f"/reset confirm {token}"
        assert "60" in issued["message"]
        assert "SOUL" in issued["message"]
        assert store.get_current_epoch().epoch_id == old_epoch_id
        assert {
            path: path.read_bytes()
            for path in tracked_files
            if path.exists()
        } == snapshots

        # Wrong token and another user do not consume the valid token.
        wrong = await engine.execute(
            "xiaohe",
            "/reset confirm ZZZZZZ",
            user_id="admin",
            user_role="admin",
        )
        assert wrong["ok"] is False
        other_user = await engine.execute(
            "xiaohe",
            f"/reset confirm {token}",
            user_id="other-user",
            user_role="admin",
        )
        assert other_user["ok"] is False
        assert store.get_current_epoch().epoch_id == old_epoch_id
        assert token in engine._reset_tokens

        # Expired token is rejected and removed; fresh token still works.
        clock[0] += 61
        expired = await engine.execute(
            "xiaohe",
            f"/reset confirm {token}",
            user_id="admin",
            user_role="admin",
        )
        assert expired["ok"] is False
        assert "过期" in expired["message"]
        assert store.get_current_epoch().epoch_id == old_epoch_id
        assert token not in engine._reset_tokens

        issued_again = await engine.execute(
            "xiaohe", "/reset", user_id="admin", user_role="admin"
        )
        token2 = issued_again["confirmToken"]
        assert token2 and token2 != token

        # Rail 4: confirmation cancels jobs and soft-resets under serial store.
        actor.job_manager = FakeJobManager(
            [
                {
                    "job_id": "job-before-reset",
                    "title": "旧任务",
                    "status": "running",
                }
            ]
        )
        confirmed = await engine.execute(
            "xiaohe",
            f"/reset confirm {token2}",
            user_id="admin",
            user_role="admin",
            sender_name="管理员",
            conv_id="terminal",
        )
        assert confirmed["ok"] is True
        assert confirmed["requiresConfirmation"] is False
        data = confirmed["data"]
        assert data["previousEpoch"] == old_epoch_id
        assert data["newEpoch"] == old_epoch_id + 1
        assert data["clearedEventsWatermark"] == max_seq
        assert data["cancelledJobs"] == 1
        assert actor.job_manager.cancelled
        assert actor.job_manager.cancelled[-1][0] == "job-before-reset"

        new_epoch = store.get_current_epoch()
        assert new_epoch is not None
        assert int(new_epoch.epoch_id) == old_epoch_id + 1
        assert str(new_epoch.summary_text) == ""
        assert int(new_epoch.start_seq) == max_seq + 1
        assert new_epoch.ended_at is None
        expected_zone_a = PromptBuilder.build_zone_a(
            workspace, skill_manager
        )
        assert str(new_epoch.frozen_zone_a) == expected_zone_a
        old_epoch_after = store.get_epoch(old_epoch_id)
        assert old_epoch_after is not None
        assert old_epoch_after.ended_at is not None
        assert store.get_last_processed_seq() == max_seq
        assert store.get_zone_c_deltas() == []
        audit_logs = store.list_audit_logs(event_type="session_reset")
        assert audit_logs
        reset_detail = audit_logs[0].get("detail", {})
        assert reset_detail.get("reason") == "admin_slash_reset"

        # Old history stays in the old epoch and never enters the next prompt.
        messages = PromptBuilder.build_messages(
            store,
            [],
            turn_directive="type=cli",
            timezone="Asia/Shanghai",
        )
        prompt_dump = json.dumps(messages, ensure_ascii=False)
        assert "OLD_HISTORY_SHOULD_DISAPPEAR" not in prompt_dump
        assert "旧的临时增量应被清空" not in prompt_dump
        assert expected_zone_a == messages[0]["content"]

        # One-time token cannot be reused.
        reused = await engine.execute(
            "xiaohe",
            f"/reset confirm {token2}",
            user_id="admin",
            user_role="admin",
        )
        assert reused["ok"] is False
        assert store.get_current_epoch().epoch_id == old_epoch_id + 1

        # Persona/memory/user/skill files are byte-for-byte untouched.
        for path, content in snapshots.items():
            assert path.read_bytes() == content, path
        assert (workspace.skills_dir / "reset-safe-skill" / "SKILL.md").exists()
    finally:
        _cleanup_stack(stack)


# ---------------------------------------------------------------------------
# 6. Local control bus endpoints + startup override loading
# ---------------------------------------------------------------------------
async def test_local_bus_slash_and_runtime_config_endpoints(
    tmp_path: Path,
) -> None:
    config = _default_runtime(tmp_path)
    manager = AgentRuntimeManager(
        config,
        llm_factory=lambda _bot, resolved: RecordingLLM(resolved),
        adapter_factory=lambda _bot, _actor, _cfg: RecordingAdapter(),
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
            cfg_resp = await client.get("/local/config")
            assert cfg_resp.status_code == 200
            cfg_body = cfg_resp.json()
            assert cfg_body["timezone"] == "Asia/Shanghai"
            assert "sk-global-secret-1234" not in json.dumps(cfg_body)
            assert (
                cfg_body["providers"]["deepseek"]["apiKeyMasked"]
                == "sk-****1234"
            )

            slash_resp = await client.post(
                "/local/bots/xiaohe/slash",
                json={
                    "command": "/status",
                    "conversationId": "conv-1",
                    "conversationType": "group",
                    "userId": "u1",
                    "userRole": "admin",
                    "senderName": "管理员",
                },
            )
            assert slash_resp.status_code == 200
            slash_body = slash_resp.json()
            assert slash_body["ok"] is True
            assert slash_body["ephemeral"] is True
            assert slash_body["botAccountId"] == "xiaohe"
            assert slash_body["data"]["epochId"] == 1
            assert "Asia/Shanghai" in slash_body["message"]

            missing_bot = await client.post(
                "/local/bots/no-such-bot/slash",
                json={"command": "/status"},
            )
            assert missing_bot.status_code == 404
            assert missing_bot.json()["error"]["code"] == "NOT_FOUND"

            # Non-admin reset returns a receipt rather than throwing.
            denied_reset = await client.post(
                "/local/bots/xiaohe/slash",
                json={
                    "command": "/reset",
                    "convId": "conv-1",
                    "conversationType": "group",
                    "userId": "u1",
                    "userRole": "user",
                    "senderName": "普通用户",
                },
            )
            assert denied_reset.status_code == 200
            assert denied_reset.json()["ok"] is False
            assert "仅管理员" in denied_reset.json()["message"]

            # Global config update via local bus.
            global_resp = await client.put(
                "/local/config/global",
                json={
                    "timezone": "Asia/Tokyo",
                    "providers": {
                        "deepseek": {"apiKey": "sk-bus-rotated-7788"}
                    },
                    "defaultLlm": {
                        "provider": "deepseek",
                        "model": "bus-model",
                        "triageModel": "bus-triage",
                    },
                },
            )
            assert global_resp.status_code == 200
            global_body = global_resp.json()
            assert global_body["timezone"] == "Asia/Tokyo"
            assert global_body["defaultLlm"]["model"] == "bus-model"
            assert "sk-bus-rotated-7788" not in json.dumps(global_body)
            assert config.timezone == "Asia/Tokyo"
            assert manager.actors["xiaohe"].llm_config.model == "bus-model"
            assert (
                manager.actors["xiaohe"].triage_engine.model_override
                == "bus-triage"
            )

            invalid_tz = await client.put(
                "/local/config/global",
                json={"timezone": "Not/AZone"},
            )
            assert invalid_tz.status_code == 400
            assert invalid_tz.json()["error"]["code"] == "VALIDATION_ERROR"

            bot_resp = await client.put(
                "/local/config/bots/xiaohe",
                json={
                    "useCustomLlm": True,
                    "llmOverride": {
                        "provider": "local",
                        "model": "bus-bot-model",
                        "apiKey": "",
                    },
                    "social": {"turnContinuationDrive": 66},
                    "enableShell": True,
                },
            )
            assert bot_resp.status_code == 200
            assert bot_resp.json()["bots"][0]["enableShell"] is True
            assert config.bots[0].social.turn_continuation_drive == 66
            actor = manager.actors["xiaohe"]
            assert actor.llm_config.model == "bus-bot-model"
            assert actor.llm_config.provider == "local"
            assert actor.tool_registry.enable_shell is True

            missing_config_bot = await client.put(
                "/local/config/bots/nope", json={"enableShell": False}
            )
            assert missing_config_bot.status_code == 404

            query_model = await client.post(
                "/local/bots/xiaohe/slash",
                json={
                    "command": "/model",
                    "conversationId": "conv-1",
                    "conversationType": "direct",
                    "userId": "u1",
                    "userRole": "user",
                    "senderName": "用户",
                },
            )
            assert query_model.status_code == 200
            assert query_model.json()["ok"] is True
            assert "bus-bot-model" in query_model.json()["message"]
            assert "sk-bus-rotated-7788" not in (
                query_model.json()["message"]
            )

            # Connectivity test endpoint (mocked transport).
            original_async_client = runtime_overrides.httpx.AsyncClient

            class FakeClient:
                def __init__(self, *args: Any, **kwargs: Any) -> None:
                    del args, kwargs

                async def __aenter__(self) -> Self:
                    return self

                async def __aexit__(self, *args: object) -> None:
                    return None

                async def post(
                    self,
                    url: str,
                    *,
                    headers: dict[str, str],
                    json: dict[str, Any],
                ) -> Any:
                    del url, headers, json

                    class _Response:
                        status_code = 200
                        text = ""

                    return _Response()

            runtime_overrides.httpx.AsyncClient = FakeClient  # type: ignore[assignment]
            try:
                test_resp = await client.post(
                    "/local/config/llm/test",
                    json={"model": "bus-model", "apiKey": "sk-test-key"},
                )
            finally:
                runtime_overrides.httpx.AsyncClient = (
                    original_async_client
                )
            assert test_resp.status_code == 200
            assert test_resp.json()["ok"] is True
            assert test_resp.json()["message"] == "连接成功"

            overrides_path = tmp_path / "bots" / "_runtime_overrides.json"
            assert overrides_path.is_file()
            persisted = json.loads(overrides_path.read_text(encoding="utf-8"))
            assert persisted["global"]["timezone"] == "Asia/Tokyo"
            assert persisted["bots"]["xiaohe"]["enable_shell"] is True
    finally:
        await manager.stop()

    # New manager loads the persisted override layer on initialization.
    yaml_path = tmp_path / "restart.yaml"
    yaml_path.write_text(
        (
            "timezone: \"Asia/Shanghai\"\n"
            "providers:\n"
            "  deepseek:\n"
            "    base_url: \"https://deepseek.test/v1\"\n"
            "    api_key: \"base-key\"\n"
            "    default_model: \"deepseek-chat\"\n"
            "  local:\n"
            "    base_url: \"http://127.0.0.1:11434/v1\"\n"
            "    api_key: \"ollama-local-key\"\n"
            "    default_model: \"qwen2.5:14b\"\n"
            "defaults:\n"
            "  llm:\n"
            "    provider: \"deepseek\"\n"
            "    base_url: \"https://deepseek.test/v1\"\n"
            "    api_key: \"base-key\"\n"
            "    model: \"deepseek-chat\"\n"
            "    triage_model: \"deepseek-triage\"\n"
            "bots:\n"
            "  - id: \"xiaohe\"\n"
            "    display_name: \"小禾\"\n"
            "    account_id: \"xiaohe\"\n"
        ),
        encoding="utf-8",
    )
    startup_config = load_config(yaml_path, env={})
    startup_config.bots_dir = tmp_path / "bots"
    restarted = AgentRuntimeManager(
        startup_config,
        llm_factory=lambda _bot, resolved: RecordingLLM(resolved),
        adapter_factory=lambda _bot, _actor, _cfg: RecordingAdapter(),
        start_control_bus=False,
        read_delay_range=(0.0, 0.0),
        in_flight_wait_sec=0.0,
    )
    assert restarted.config.timezone == "Asia/Tokyo"
    assert restarted.config.bots[0].enable_shell is True
    assert restarted.config.bots[0].use_custom_llm is True
    assert restarted.config.bots[0].llm["provider"] == "local"
    assert restarted.config.bots[0].llm["model"] == "bus-bot-model"
    resolved = restarted.config.bots[0].resolved_llm(restarted.config)
    assert resolved.provider == "local"
    assert resolved.base_url == "http://127.0.0.1:11434/v1"
    assert resolved.api_key == "ollama-local-key"


# ---------------------------------------------------------------------------
# 7. CLI integration for new slash commands
# ---------------------------------------------------------------------------
async def test_cli_standalone_new_slash_commands(tmp_path: Path) -> None:
    config = _default_runtime(tmp_path)
    outputs: list[str] = []
    result = await run_cli_session(
        "xiaohe",
        config,
        mode=STANDALONE_MODE,
        inputs=[
            "/model",
            "/jobs",
            "/reminders",
            "/reset hard",
            "/help",
            "/exit",
        ],
        print_func=outputs.append,
        llm_client=RecordingLLM(config.bots[0].resolved_llm(config)),
        read_delay_range=(0.0, 0.0),
        in_flight_wait_sec=0.0,
    )
    assert result["mode"] == STANDALONE_MODE
    joined = "\n".join(outputs)
    assert "deepseek" in joined
    assert "当前模型" in joined
    assert "当前暂无运行中后台任务" in joined
    assert "当前暂无活跃提醒" in joined
    assert "不支持硬重置" in joined
    assert "/reset" in joined
    assert "SOUL.md" in joined
    assert "sk-global-secret-1234" not in joined
