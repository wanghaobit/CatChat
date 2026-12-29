from __future__ import annotations

import json
import re
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

import pytest

from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.config import (
    BotConfig,
    LlmConfig,
    RuntimeConfig,
    SkillsPolicyConfig,
    expand_env_vars,
    load_config,
)
from agent_runtime.context_compressor import ContextCompressor
from agent_runtime.llm_client import LLMResponse, LLMUsage
from agent_runtime.prompt_builder import PromptBuilder
from agent_runtime.session_store import (
    SessionFileLock,
    SessionLockError,
    SessionStore,
)
from agent_runtime.skill_manager import SkillManager

REPO_ROOT = Path(__file__).resolve().parents[2]


class CompactionStubLLM:
    def __init__(self) -> None:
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
            content=(
                "## 核心事实\n- 大家最近在聊 Python 异步与咖啡。\n"
                "## 人物关系\n- 王同学是群里的老朋友。\n"
                "## 约定与待办\n- 晚上一起试新豆子。\n"
                "## 跨渠道未完话题\n- 终端里提到的测试重构。"
            ),
            tool_calls=[],
            usage=LLMUsage(
                prompt_tokens=1200, cached_tokens=300, completion_tokens=160
            ),
            raw_reasoning_stripped=False,
        )


def _make_workspace(tmp_path: Path, bot_id: str = "xiaohe") -> BotWorkspace:
    return BotWorkspace(
        tmp_path / "bots" / bot_id,
        persona_template="tech_friend",
        display_name="小禾",
        bio="喜欢折腾代码、咖啡和深夜听歌",
    )


def test_config_env_expansion_and_workspace_init(tmp_path: Path) -> None:
    yaml_path = tmp_path / "bots.yaml"
    yaml_path.write_text(
        textwrap.dedent(
            """
            runtime:
              control_host: "127.0.0.1"
              control_port: 8790
              chat_server_url: "${TEST_CHAT_URL:-http://127.0.0.1:8787}"
              bots_dir: "${TEST_BOTS_DIR}"
            defaults:
              llm:
                base_url: "${TEST_LLM_BASE:-https://api.deepseek.com/v1}"
                api_key: "${TEST_LLM_KEY}"
                model: "${TEST_LLM_MODEL:-deepseek-chat}"
                triage_model: "${TEST_TRIAGE_MODEL:-deepseek-chat}"
                context_window_tokens: 32000
                high_watermark_ratio: 0.8
                low_watermark_ratio: 0.35
                max_tool_iterations: 6
              skills:
                max_active_skills: 12
                auto_create_cooldown_turns: 10
                auto_create_cooldown_hours: 12
                similarity_block_threshold: 0.5
            bots:
              - id: "xiaohe"
                display_name: "小禾"
                account_id: "xiaohe"
                bot_token: "${TEST_BOT_TOKEN}"
                bio: "喜欢折腾代码、咖啡和深夜听歌"
                persona_template: "tech_friend"
                group_interest_threshold: 58
                feed_interest_threshold: 62
                enable_shell: true
                llm:
                  model: "deepseek-reasoner"
            """
        ),
        encoding="utf-8",
    )
    env = {
        "TEST_CHAT_URL": "",
        "TEST_BOTS_DIR": str(tmp_path / "bots"),
        "TEST_LLM_BASE": "",
        "TEST_LLM_KEY": "sk-test-secret",
        "TEST_LLM_MODEL": "",
        "TEST_TRIAGE_MODEL": "",
        "TEST_BOT_TOKEN": "token-abc",
    }

    assert expand_env_vars("${A:-fallback}", {"A": ""}) == "fallback"
    assert expand_env_vars("${A}", {"A": "value"}) == "value"
    assert expand_env_vars("${MISSING}", {}) == ""

    config = load_config(yaml_path, env=env)
    assert isinstance(config, RuntimeConfig)
    assert config.control_port == 8790
    assert config.chat_server_url == "http://127.0.0.1:8787"
    assert config.bots_dir == tmp_path / "bots"
    assert config.defaults.llm.base_url == "https://api.deepseek.com/v1"
    assert config.defaults.llm.api_key == "sk-test-secret"
    assert config.defaults.llm.model == "deepseek-chat"
    assert config.defaults.llm.context_window_tokens == 32000
    assert config.defaults.llm.max_tool_iterations == 6
    assert isinstance(config.defaults.skills, SkillsPolicyConfig)
    assert config.defaults.skills.max_active_skills == 12
    assert config.defaults.skills.auto_create_cooldown_turns == 10
    assert config.defaults.skills.auto_create_cooldown_hours == 12
    assert config.defaults.skills.similarity_block_threshold == 0.5

    assert len(config.bots) == 1
    bot = config.bots[0]
    assert isinstance(bot, BotConfig)
    assert bot.id == "xiaohe"
    assert bot.bot_token == "token-abc"
    assert bot.group_interest_threshold == 58
    assert bot.feed_interest_threshold == 62
    assert bot.enable_shell is True
    assert bot.persona_template == "tech_friend"

    resolved = bot.resolved_llm()
    assert isinstance(resolved, LlmConfig)
    assert resolved.base_url == "https://api.deepseek.com/v1"
    assert resolved.model == "deepseek-reasoner"
    assert resolved.triage_model == "deepseek-chat"
    assert resolved.context_window_tokens == 32000

    # Environment override also works when passed via monkeypatch/os.environ.
    assert (
        load_config(
            yaml_path,
            env={
                **env,
                "TEST_LLM_BASE": "${TEST_ENV_URL}",
                "TEST_ENV_URL": "https://example.invalid/v1",
            },
        ).defaults.llm.base_url
        == "https://example.invalid/v1"
    )

    workspace = _make_workspace(tmp_path)
    for name in ("AGENT.md", "SOUL.md", "MEMORY.md", "USER.md"):
        path = workspace.root / name
        assert path.exists(), name
        assert path.read_text(encoding="utf-8").strip()
    assert workspace.skills_dir.is_dir()
    assert workspace.workspace_dir.is_dir()
    assert (workspace.skills_dir / "_archive").is_dir()
    assert "小禾" in workspace.read_soul_md()
    assert "工具" in workspace.read_agent_md()

    original_memory = workspace.read_memory_md()
    delta = workspace.append_memory("王同学喜欢在深夜写代码时喝手冲咖啡")
    assert "咖啡" in delta
    assert "王同学喜欢在深夜写代码时喝手冲咖啡" in workspace.read_memory_md()
    assert (workspace.root / "MEMORY.md.bak").read_text(
        encoding="utf-8"
    ) == original_memory
    assert len(workspace.read_memory_md()) <= workspace.max_memory_chars

    # Enforce the memory length cap by dropping the oldest entries.
    for idx in range(400):
        workspace.append_memory(f"第{idx}条很长的记忆内容 " + "测试" * 40)
    assert len(workspace.read_memory_md()) <= workspace.max_memory_chars

    section_delta = workspace.update_memory_section(
        "长期记忆", "- 王同学：爱折腾后端与咖啡\n- 小周：周末一起看电影"
    )
    assert "长期记忆" in section_delta
    updated_memory = workspace.read_memory_md()
    assert "周末一起看电影" in updated_memory
    assert "王同学喜欢在深夜写代码时喝手冲咖啡" not in updated_memory

    user_delta = workspace.update_user_profile("# USER\n\n- 称呼：王同学\n- 偏好：简洁直接")
    assert "USER.md" in user_delta
    assert "王同学" in workspace.read_user_md()
    assert (workspace.root / "USER.md.bak").exists()


def test_session_file_lock_cross_process_and_reentry(tmp_path: Path) -> None:
    bot_dir = tmp_path / "bots" / "xiaohe"
    bot_dir.mkdir(parents=True)
    lock_path = bot_dir / "session.lock"

    lock = SessionFileLock(lock_path)
    lock.acquire()
    assert lock.locked is True
    assert lock_path.exists()

    with pytest.raises(SessionLockError):
        SessionFileLock(lock_path).acquire()

    script = textwrap.dedent(
        """
        import sys
        from agent_runtime.session_store import SessionFileLock, SessionLockError

        try:
            SessionFileLock(sys.argv[1]).acquire()
        except SessionLockError:
            print("LOCKED")
            raise SystemExit(0)
        print("ACQUIRED")
        raise SystemExit(3)
        """
    )
    proc = subprocess.run(
        [sys.executable, "-c", script, str(lock_path)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "LOCKED" in proc.stdout

    lock.release()
    assert lock.locked is False
    # Re-entrant after release and usable as a context manager.
    with SessionFileLock(lock_path) as reacquired:
        assert reacquired.locked is True
        with pytest.raises(SessionLockError):
            SessionFileLock(lock_path).acquire()
    assert reacquired.locked is False
    with SessionFileLock(lock_path):
        pass


def test_session_store_events_watermark_audit_and_cache_stats(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "bots" / "xiaohe")
    assert store.db_path.name == "session.sqlite"
    assert store.db_path.parent == tmp_path / "bots" / "xiaohe"

    epoch_id = store.create_epoch("FROZEN-ZONE-A", "", 0)
    assert epoch_id == 1
    current = store.get_current_epoch()
    assert current is not None
    assert current["epoch_id"] == 1
    assert current.epoch_id == 1
    assert current.frozen_zone_a == "FROZEN-ZONE-A"

    seq1, inserted1 = store.append_event(
        channel_type="clawchat_group",
        channel_id="conv-1",
        channel_label="群聊「深夜茶馆」",
        role="user",
        sender_type="user",
        sender_id="u-1",
        sender_name="王同学",
        content="今晚去吃火锅吗？",
        external_msg_id="msg-1",
        visibility="direct",
        meta={"bots_since_last_user": 0},
    )
    seq_dup, inserted_dup = store.append_event(
        channel_type="clawchat_group",
        channel_id="conv-1",
        channel_label="群聊「深夜茶馆」",
        role="user",
        sender_type="user",
        sender_id="u-1",
        sender_name="王同学",
        content="重复投递",
        external_msg_id="msg-1",
    )
    assert inserted1 is True
    assert inserted_dup is False
    assert seq_dup == seq1

    # Same external id in a different channel is a distinct event.
    seq_other, inserted_other = store.append_event(
        channel_type="cli",
        channel_id="terminal",
        channel_label="终端 CLI",
        role="user",
        sender_type="user",
        sender_id="owner",
        sender_name="owner",
        content="终端暗号",
        external_msg_id="msg-1",
    )
    assert inserted_other is True
    assert seq_other > seq1

    events = store.fetch_unprocessed(0)
    assert [e.seq for e in events] == [seq1, seq_other]
    assert events[0]["content"] == "今晚去吃火锅吗？"
    assert store.get_last_processed_seq() == 0
    assert store.advance_watermark(seq_other) == seq_other
    assert store.get_last_processed_seq() == seq_other
    # Watermark never moves backwards.
    store.advance_watermark(seq1)
    assert store.get_last_processed_seq() == seq_other
    assert store.fetch_unprocessed(seq_other) == []

    epoch_events = store.list_epoch_events(epoch_id, seq_other)
    assert len(epoch_events) == 2
    assert store.list_epoch_events(epoch_id, seq1) == [epoch_events[0]]

    store.add_zone_c_delta("MEMORY.md 追加：喜欢咖啡")
    assert store.get_zone_c_deltas() == ["MEMORY.md 追加：喜欢咖啡"]
    store.clear_zone_c_deltas()
    assert store.get_zone_c_deltas() == []

    assert store.increment_turns() == 1
    assert store.increment_turns() == 2
    assert store.get_state("total_turns") == "2"
    store.set_state("custom_key", "custom_value")
    assert store.get_state("custom_key") == "custom_value"
    assert store.get_state("missing", "fallback") == "fallback"

    store.record_audit(
        "llm_call",
        channel_type="clawchat_group",
        channel_id="conv-1",
        prompt_tokens=1000,
        cached_tokens=900,
        completion_tokens=80,
        detail={"epoch": 1},
    )
    store.record_audit(
        "llm_call",
        prompt_tokens=500,
        cached_tokens=400,
        completion_tokens=50,
        detail={"epoch": 1},
    )
    stats = store.get_cache_hit_stats(last_n=20)
    assert stats["samples"] == 2
    assert stats["prompt_tokens"] == 1500
    assert stats["cached_tokens"] == 1300
    assert stats["hit_rate"] == pytest.approx(1300 / 1500)
    assert stats["cache_hit_rate"] == stats["hit_rate"]

    # Recent channel events are returned chronologically (oldest -> newest).
    recent = store.get_recent_channel_events("clawchat_group", "conv-1", limit=12)
    assert [e.seq for e in recent] == [seq1]

    store.create_epoch("FROZEN-2", "summary", seq_other + 1)
    assert store.get_current_epoch().epoch_id == 2
    assert store.list_epoch_events(1, None)[0].seq == seq1
    store.close()


async def test_prefix_stability_and_step_compaction(tmp_path: Path) -> None:
    workspace = _make_workspace(tmp_path)
    store = SessionStore(workspace.root)
    policy = SkillsPolicyConfig(max_active_skills=30)
    skill_manager = SkillManager(workspace, policy=policy, store=store)

    # Seed one skill before freezing Zone A.
    initial_skill = skill_manager.upsert_skill(
        action="create",
        slug="python-async-debug",
        title="Python 异步调试套路",
        summary="排查 asyncio 事件循环阻塞与任务泄漏的固定检查步骤",
        tags=["python", "asyncio", "debug"],
        triggers=["异步任务卡住", "event loop blocked"],
        non_triggers=["普通语法问答"],
        body="先看是否在协程里调用了阻塞 IO，再用 asyncio.all_tasks() 检查泄漏任务。",
        user_requested=True,
    )
    assert initial_skill["status"] == "created"

    initial_zone_a = PromptBuilder.build_zone_a(workspace, skill_manager)
    assert "[CORE RULES]" in initial_zone_a
    assert "[AGENT]" in initial_zone_a
    assert "[SOUL]" in initial_zone_a
    assert "[MEMORY SNAPSHOT]" in initial_zone_a
    assert "[USER PROFILE]" in initial_zone_a
    assert "[SKILLS INDEX]" in initial_zone_a
    assert "python-async-debug" in initial_zone_a
    # Zone A must never contain wall-clock timestamps.
    assert str(time.gmtime().tm_year) not in initial_zone_a

    store.create_epoch(initial_zone_a, "", 0)

    context_window = 3600
    llm_config = LlmConfig(
        context_window_tokens=context_window,
        high_watermark_ratio=0.80,
        low_watermark_ratio=0.35,
    )
    high_tokens = int(context_window * llm_config.high_watermark_ratio)
    low_tokens = int(context_window * llm_config.low_watermark_ratio)
    stub_llm = CompactionStubLLM()
    compressor = ContextCompressor()

    prev_history: list[dict[str, Any]] | None = None
    compacted_at_turn: int | None = None
    old_epoch_id = store.get_current_epoch().epoch_id
    archived_count = 0

    for turn in range(1, 21):
        # Simulate a tool-call/tool-result pair every 3rd turn in the timeline.
        if turn % 3 == 0:
            assistant_seq, _ = store.append_event(
                channel_type="cli",
                channel_id="terminal",
                channel_label="终端 CLI",
                role="assistant",
                sender_type="self",
                sender_id="xiaohe",
                sender_name="小禾",
                content="",
                tool_calls=[
                    {
                        "id": f"call_{turn}",
                        "type": "function",
                        "function": {
                            "name": "read_memory",
                            "arguments": json.dumps({}, ensure_ascii=False),
                        },
                    }
                ],
                visibility="internal_tool",
            )
            tool_seq, _ = store.append_event(
                channel_type="cli",
                channel_id="terminal",
                channel_label="终端 CLI",
                role="tool",
                sender_type="system",
                sender_id="tool",
                sender_name="read_memory",
                content="MEMORY: 喜欢咖啡",
                tool_call_id=f"call_{turn}",
                tool_name="read_memory",
                visibility="internal_tool",
            )
            store.advance_watermark(tool_seq)
        else:
            user_seq, _ = store.append_event(
                channel_type="cli",
                channel_id="terminal",
                channel_label="终端 CLI",
                role="user",
                sender_type="user",
                sender_id="owner",
                sender_name="owner",
                content=(
                    f"第{turn}轮：聊聊异步架构和今晚的咖啡豆，顺便记一下想法。"
                    "今天群里还讨论了部署脚本、日志排查、线上监控、缓存命中率和周末的安排，"
                    "每件事都值得多聊几句，也想知道大家最近有没有踩过什么坑。"
                ),
                external_msg_id=f"cli-{turn}",
                visibility="direct",
            )
            store.advance_watermark(user_seq)
            assistant_seq, _ = store.append_event(
                channel_type="cli",
                channel_id="terminal",
                channel_label="终端 CLI",
                role="assistant",
                sender_type="self",
                sender_id="xiaohe",
                sender_name="小禾",
                content=(
                    f"第{turn}轮回复：异步的关键是别在事件循环里做阻塞 IO，"
                    "咖啡我投浅烘一票。部署脚本可以先加健康检查和超时重试，"
                    "日志按请求串起来看会清楚很多，缓存那块则要先把前缀稳定住再谈命中率。"
                ),
                visibility="self_sent",
            )
            store.advance_watermark(assistant_seq)

        store.record_audit(
            "llm_call",
            prompt_tokens=1000,
            cached_tokens=920 if prev_history is not None else 0,
            completion_tokens=90,
            detail={"epoch": store.get_current_epoch().epoch_id},
        )
        store.increment_turns()

        # Mid-epoch mutations: memory append + a new skill.  Neither may alter
        # the frozen Zone A or existing Zone B bytes before compaction.
        if turn == 5:
            delta = workspace.append_memory("王同学说周末想去看午夜场电影")
            store.add_zone_c_delta(delta)
            created = skill_manager.upsert_skill(
                action="create",
                slug="coffee-bean-notes",
                title="手冲咖啡豆记录法",
                summary="记录产区、烘焙度与风味变化的一套简洁手冲笔记方法",
                tags=["coffee", "notes"],
                triggers=["聊到手冲咖啡豆", "想记录风味"],
                non_triggers=["速溶咖啡推荐"],
                body="记录产区、处理法、烘焙日期，再写下酸苦甜与香气。",
                user_requested=True,
            )
            assert created["status"] == "created"

        epoch_before_build = store.get_current_epoch()
        assert epoch_before_build is not None
        expected_zone_a = (
            initial_zone_a
            if epoch_before_build.epoch_id == old_epoch_id
            else epoch_before_build.frozen_zone_a
        )
        messages = PromptBuilder.build_messages(
            store,
            [],
            turn_directive="channel=终端 CLI | trigger=direct",
            now_ms=1_800_000_000_000 + turn * 60_000,
        )
        assert messages[0]["role"] == "system"
        assert sum(1 for m in messages if m["role"] == "system") == 1
        assert messages[0]["content"] == expected_zone_a

        history = messages[:-1]
        if prev_history is not None:
            # Byte-level stability of Zone A + all previously rendered Zone B.
            encoded_prev = json.dumps(
                prev_history, ensure_ascii=False, separators=(",", ":")
            )
            encoded_now_prefix = json.dumps(
                history[: len(prev_history)],
                ensure_ascii=False,
                separators=(",", ":"),
            )
            assert encoded_now_prefix.startswith(encoded_prev)
            assert history[0]["content"] == expected_zone_a
        prev_history = history

        if turn == 5:
            # Pending deltas appear only in Zone C, never inside Zone A/B.
            assert "午夜场电影" in messages[-1]["content"]
            assert "午夜场电影" not in messages[0]["content"]

        current_epoch = store.get_current_epoch()
        assert current_epoch is not None
        if current_epoch.epoch_id == old_epoch_id:
            # Before high watermark, running maybe_compact must be a no-op.
            estimated = compressor.estimate_tokens(messages)
            if estimated < high_tokens:
                assert (
                    await compressor.maybe_compact(
                        store, workspace, skill_manager, stub_llm, llm_config
                    )
                    is False
                )
                assert stub_llm.calls == []
                continue

        if compacted_at_turn is None:
            compacted = await compressor.maybe_compact(
                store, workspace, skill_manager, stub_llm, llm_config
            )
            assert compacted is True
            compacted_at_turn = turn
            new_epoch = store.get_current_epoch()
            assert new_epoch is not None
            assert new_epoch.epoch_id == old_epoch_id + 1
            assert "python-async-debug" in new_epoch.frozen_zone_a
            assert "coffee-bean-notes" in new_epoch.frozen_zone_a
            assert "午夜场电影" in new_epoch.frozen_zone_a
            assert new_epoch.frozen_zone_a != initial_zone_a
            assert "王同学最近在聊" in (new_epoch.summary_text or "") or (
                "## 核心事实" in new_epoch.summary_text
            )
            assert store.get_zone_c_deltas() == []
            assert len(stub_llm.calls) == 1

            # Audit log for compaction exists.
            audit_rows = store.list_audit_logs(event_type="compaction")
            assert len(audit_rows) == 1
            assert audit_rows[0]["event_type"] == "compaction"

            old_events = store.list_epoch_events(old_epoch_id, None)
            kept_events = store.list_epoch_events(new_epoch.epoch_id, None)
            archived_count = len(old_events)
            assert archived_count > 0
            assert kept_events, "low watermark tail should retain recent events"
            assert new_epoch.start_seq == kept_events[0].seq

            # The kept tail must never split assistant(tool_calls)/tool pairs.
            kept_by_call = {
                e.tool_call_id: e
                for e in kept_events
                if e.role == "tool" and e.tool_call_id
            }
            for event in kept_events:
                if event.role == "assistant" and event.tool_calls_json:
                    calls = json.loads(event.tool_calls_json)
                    for call in calls:
                        call_id = call.get("id")
                        if call_id in kept_by_call:
                            # The assistant call event must precede the tool result
                            # and the tool result must follow its assistant call.
                            assert event.seq < kept_by_call[call_id].seq
                if event.role == "tool" and event.tool_call_id:
                    matching_assistants = [
                        e
                        for e in kept_events
                        if e.role == "assistant"
                        and e.tool_calls_json
                        and any(
                            c.get("id") == event.tool_call_id
                            for c in json.loads(e.tool_calls_json)
                        )
                    ]
                    assert matching_assistants, (
                        f"orphan tool event seq={event.seq} kept without call"
                    )

            # Post-compaction total estimate should be near/below low watermark.
            rebuilt = PromptBuilder.build_messages(
                store, [], turn_directive="channel=终端 CLI", now_ms=1_800_000_000_000
            )
            assert compressor.estimate_tokens(rebuilt) <= low_tokens * 1.25
            prev_history = rebuilt[:-1]
        elif current_epoch.epoch_id == old_epoch_id + 1:
            # Already compacted; keep asserting new epoch stability.
            assert current_epoch.frozen_zone_a == store.get_current_epoch().frozen_zone_a

    assert compacted_at_turn is not None, (
        "20 rounds should cross the 80% high watermark under test config"
    )

    # Cache hit rate accounting (cached_tokens / prompt_tokens).
    stats = store.get_cache_hit_stats(last_n=20)
    assert stats["samples"] == 20
    assert stats["hit_rate"] == pytest.approx(stats["cached_tokens"] / stats["prompt_tokens"])
    assert stats["hit_rate"] >= 0.85

    # A compaction audit with usage should also be reflected when recorded.
    store.record_audit(
        "llm_call",
        prompt_tokens=1000,
        cached_tokens=950,
        completion_tokens=80,
        detail={"after_compaction": True},
    )
    assert store.get_cache_hit_stats(last_n=20)["hit_rate"] >= 0.85
    store.close()


def test_prompt_builder_three_zones_and_multimodal(tmp_path: Path) -> None:
    workspace = _make_workspace(tmp_path)
    store = SessionStore(workspace.root)
    skill_manager = SkillManager(workspace, policy=SkillsPolicyConfig(), store=store)

    zone_a = PromptBuilder.build_zone_a(workspace, skill_manager)
    store.create_epoch(zone_a, "早先聊过周末去爬山。", 0)

    seq1, _ = store.append_event(
        channel_type="clawchat_group",
        channel_id="conv-1",
        channel_label="群聊「深夜茶馆」",
        role="user",
        sender_type="user",
        sender_id="u-1",
        sender_name="王同学",
        content="今天天气真不错",
        external_msg_id="m-1",
    )
    store.advance_watermark(seq1)
    store.add_zone_c_delta("MEMORY.md 追加：王同学喜欢露营")

    batch = [
        {
            "seq": seq1 + 1,
            "ts": 1_800_000_060_000,
            "channel_type": "clawchat_group",
            "channel_id": "conv-1",
            "channel_label": "群聊「深夜茶馆」",
            "role": "user",
            "sender_type": "user",
            "sender_id": "u-2",
            "sender_name": "阿周",
            "content": "看这杯咖啡拉花",
            "attachments_json": "[]",
        },
        {
            "seq": seq1 + 2,
            "ts": 1_800_000_070_000,
            "channel_type": "clawchat_group",
            "channel_id": "conv-1",
            "channel_label": "群聊「深夜茶馆」",
            "role": "user",
            "sender_type": "user",
            "sender_id": "u-1",
            "sender_name": "王同学",
            "content": "绝了",
            "attachments_json": "[]",
        },
    ]
    messages = PromptBuilder.build_messages(
        store,
        batch,
        turn_directive={"channel": "群聊「深夜茶馆」", "trigger": "autonomous"},
        attachments=["data:image/png;base64,AAAA"],
        now_ms=1_800_000_100_000,
    )
    assert messages[0]["role"] == "system"
    assert messages[0]["content"] == zone_a
    assert sum(1 for m in messages if m["role"] == "system") == 1
    # Zone B summary + event message.
    contents = [m.get("content") for m in messages[1:-1]]
    assert any(isinstance(c, str) and "早先聊过周末去爬山" in c for c in contents)
    assert any(isinstance(c, str) and "今天天气真不错" in c for c in contents)
    # Zone C last message with deltas, indexed batch, image_url and directive.
    last = messages[-1]
    assert last["role"] == "user"
    assert isinstance(last["content"], list)
    text_part = last["content"][0]
    assert text_part["type"] == "text"
    zone_c_text = text_part["text"]
    assert "王同学喜欢露营" in zone_c_text
    assert "[#1]" in zone_c_text
    assert "[#2]" in zone_c_text
    assert "看这杯咖啡拉花" in zone_c_text
    assert "<turn_directive>" in zone_c_text
    assert "channel=群聊「深夜茶馆」" in zone_c_text
    image_parts = [p for p in last["content"] if p.get("type") == "image_url"]
    assert len(image_parts) == 1
    assert image_parts[0]["image_url"]["url"].startswith("data:image/png;base64,")

    # Deterministic rendering for same inputs and fixed clock.
    again = PromptBuilder.build_messages(
        store,
        batch,
        turn_directive={"channel": "群聊「深夜茶馆」", "trigger": "autonomous"},
        attachments=["data:image/png;base64,AAAA"],
        now_ms=1_800_000_100_000,
    )
    assert json.dumps(again, ensure_ascii=False, sort_keys=True) == json.dumps(
        messages, ensure_ascii=False, sort_keys=True
    )
    store.close()


async def test_compaction_preserves_tool_pairs_at_cutoff(tmp_path: Path) -> None:
    workspace = _make_workspace(tmp_path)
    store = SessionStore(workspace.root)
    skill_manager = SkillManager(workspace, policy=SkillsPolicyConfig(), store=store)
    zone_a = PromptBuilder.build_zone_a(workspace, skill_manager)
    store.create_epoch(zone_a, "", 0)

    for idx in range(24):
        store.append_event(
            channel_type="cli",
            channel_id="terminal",
            channel_label="终端 CLI",
            role="user",
            sender_type="user",
            sender_id="owner",
            sender_name="owner",
            content=f"用户消息 {idx} " + "这是一些填充内容" * 4,
        )
        call_id = f"call-{idx}"
        store.append_event(
            channel_type="cli",
            channel_id="terminal",
            channel_label="终端 CLI",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="",
            tool_calls=[
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": "list_dir", "arguments": "{}"},
                }
            ],
            visibility="internal_tool",
        )
        store.append_event(
            channel_type="cli",
            channel_id="terminal",
            channel_label="终端 CLI",
            role="tool",
            sender_type="system",
            sender_id="tool",
            sender_name="list_dir",
            content="README.md",
            tool_call_id=call_id,
            tool_name="list_dir",
            visibility="internal_tool",
        )
        store.append_event(
            channel_type="cli",
            channel_id="terminal",
            channel_label="终端 CLI",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content=f"助手回复 {idx} " + "再补充一句说明" * 4,
            visibility="self_sent",
        )
    last_seq = store.fetch_unprocessed(0)[-1].seq
    store.advance_watermark(last_seq)

    llm_config = LlmConfig(
        context_window_tokens=4000,
        high_watermark_ratio=0.80,
        low_watermark_ratio=0.35,
    )
    stub = CompactionStubLLM()
    compressor = ContextCompressor()
    assert await compressor.maybe_compact(
        store, workspace, skill_manager, stub, llm_config
    )

    new_epoch = store.get_current_epoch()
    assert new_epoch is not None and new_epoch.epoch_id == 2
    kept = store.list_epoch_events(new_epoch.epoch_id, None)
    assert kept
    tool_events = [e for e in kept if e.role == "tool"]
    assert tool_events, "test must retain at least one complete tool pair"
    for tool_event in tool_events:
        assert any(
            e.role == "assistant"
            and e.tool_calls_json
            and any(
                c.get("id") == tool_event.tool_call_id
                for c in json.loads(e.tool_calls_json)
            )
            for e in kept
        )
    for event in kept:
        if event.role == "assistant" and event.tool_calls_json:
            call_ids = {c.get("id") for c in json.loads(event.tool_calls_json)}
            for tool_event in kept:
                if tool_event.tool_call_id in call_ids:
                    assert event.seq < tool_event.seq
    store.close()


class SequencedSummaryLLM:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = responses
        self.calls: list[list[dict[str, Any]]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        index = len(self.calls)
        self.calls.append(messages)
        item = self.responses[min(index, len(self.responses) - 1)]
        if isinstance(item, Exception):
            raise item
        return LLMResponse(
            content=str(item),
            usage=LLMUsage(prompt_tokens=100, cached_tokens=50, completion_tokens=50),
        )


def _prepare_large_epoch(tmp_path: Path) -> tuple[BotWorkspace, SessionStore, SkillManager, int]:
    workspace = _make_workspace(tmp_path)
    store = SessionStore(workspace.root)
    skill_manager = SkillManager(workspace, policy=SkillsPolicyConfig(), store=store)
    zone_a = PromptBuilder.build_zone_a(workspace, skill_manager)
    store.create_epoch(zone_a, "", 0)
    for index in range(60):
        store.append_event(
            channel_type="cli",
            channel_id="terminal",
            channel_label="终端 CLI",
            role="user",
            sender_type="user",
            sender_id="owner",
            sender_name="owner",
            content=(
                f"EVT-{index} "
                "这是一段用于测试压缩历史的填充对话内容，包含事实、约定与待办。"
                "我们继续聊聊异步架构、咖啡豆和周末安排。"
            ),
        )
    last_seq = store.fetch_unprocessed(0)[-1].seq
    store.advance_watermark(last_seq)
    return workspace, store, skill_manager, last_seq


async def test_compaction_extra_trim_merges_into_summary_without_loss(
    tmp_path: Path,
) -> None:
    workspace, store, skill_manager, _ = _prepare_large_epoch(tmp_path)
    first_summary = (
        "FIRST-SUMMARY 第一版历史摘要：记录了核心事实、人物关系与约定事项。"
        + "长期记忆摘要内容需要足够长以触发低水位二次裁剪。" * 20
    )
    second_summary = "SECOND-MERGE 合并摘要：已补归档全部额外弹出的历史消息。"
    stub = SequencedSummaryLLM([first_summary, second_summary])
    compressor = ContextCompressor()
    llm_config = LlmConfig(
        context_window_tokens=4000,
        high_watermark_ratio=0.80,
        low_watermark_ratio=0.35,
    )

    assert await compressor.maybe_compact(
        store, workspace, skill_manager, stub, llm_config
    )
    assert len(stub.calls) == 2, "extra-trimmed units must trigger a merge summary call"
    first_prompt = json.dumps(stub.calls[0], ensure_ascii=False)
    second_prompt = json.dumps(stub.calls[1], ensure_ascii=False)
    assert first_summary[:20] in second_prompt
    extra_markers = [
        f"EVT-{index}"
        for index in range(60)
        if f"EVT-{index}" not in first_prompt and f"EVT-{index}" in second_prompt
    ]
    assert extra_markers, "second summary call should cover extra trimmed events"

    new_epoch = store.get_current_epoch()
    assert new_epoch is not None
    assert new_epoch.epoch_id == 2
    assert new_epoch.summary_text == second_summary
    kept_events = store.list_epoch_events(new_epoch.epoch_id, None)
    kept_text = "\n".join(str(event.content) for event in kept_events)
    assert kept_events
    for index in range(60):
        marker = f"EVT-{index}"
        assert (
            marker in kept_text
            or marker in first_prompt
            or marker in second_prompt
        ), f"{marker} was silently lost"
    audit = store.list_audit_logs(event_type="compaction")[0]
    assert audit.detail["summary_merge_rounds"] == 1
    assert audit.detail["extra_trimmed_events"] > 0
    store.close()


async def test_compaction_extra_trim_fallback_keeps_all_history(tmp_path: Path) -> None:
    workspace, store, skill_manager, _ = _prepare_large_epoch(tmp_path)
    first_summary = (
        "FIRST-SUMMARY-FALLBACK 第一版历史摘要：记录了核心事实与约定。"
        + "足够长的摘要会触发低水位二次裁剪。" * 20
    )
    stub = SequencedSummaryLLM([first_summary, RuntimeError("summary merge failed")])
    compressor = ContextCompressor()
    llm_config = LlmConfig(
        context_window_tokens=4000,
        high_watermark_ratio=0.80,
        low_watermark_ratio=0.35,
    )

    assert await compressor.maybe_compact(
        store, workspace, skill_manager, stub, llm_config
    )
    assert len(stub.calls) == 2
    new_epoch = store.get_current_epoch()
    assert new_epoch is not None
    assert new_epoch.summary_text
    assert "FIRST-SUMMARY-FALLBACK" in new_epoch.summary_text
    # The fallback summary must mention at least one extra trimmed event.
    first_prompt = json.dumps(stub.calls[0], ensure_ascii=False)
    second_prompt = json.dumps(stub.calls[1], ensure_ascii=False)
    extra_markers = [
        f"EVT-{index}"
        for index in range(60)
        if f"EVT-{index}" not in first_prompt and f"EVT-{index}" in second_prompt
    ]
    assert extra_markers
    assert any(marker in new_epoch.summary_text for marker in extra_markers)
    audit = store.list_audit_logs(event_type="compaction")[0]
    assert audit.detail["summary_fallback"] is True
    store.close()


def test_prompt_builder_assistant_history_is_plain_text(tmp_path: Path) -> None:
    workspace = _make_workspace(tmp_path)
    store = SessionStore(workspace.root)
    skill_manager = SkillManager(workspace, policy=SkillsPolicyConfig(), store=store)
    zone_a = PromptBuilder.build_zone_a(workspace, skill_manager)
    store.create_epoch(zone_a, "", 0)

    store.append_event(
        channel_type="clawchat_group",
        channel_id="conv-1",
        channel_label="群聊「深夜茶馆」",
        role="user",
        sender_type="user",
        sender_id="u-1",
        sender_name="王同学",
        content="今晚吃什么",
        ts=1_800_000_000_000,
    )
    store.append_event(
        channel_type="clawchat_group",
        channel_id="conv-1",
        channel_label="群聊「深夜茶馆」",
        role="assistant",
        sender_type="self",
        sender_id="xiaohe",
        sender_name="小禾",
        content="火锅吧，天冷正合适。",
        ts=1_800_000_060_000,
        visibility="self_sent",
    )
    store.append_event(
        channel_type="clawchat_group",
        channel_id="conv-1",
        channel_label="群聊「深夜茶馆」",
        role="assistant",
        sender_type="self",
        sender_id="xiaohe",
        sender_name="小禾",
        content="",
        ts=1_800_000_070_000,
        tool_calls=[
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "list_dir", "arguments": "{}"},
            }
        ],
        visibility="internal_tool",
    )
    store.append_event(
        channel_type="clawchat_group",
        channel_id="conv-1",
        channel_label="群聊「深夜茶馆」",
        role="tool",
        sender_type="system",
        sender_id="tool",
        sender_name="list_dir",
        content="README.md",
        tool_call_id="call_1",
        tool_name="list_dir",
        ts=1_800_000_080_000,
        visibility="internal_tool",
    )
    last_seq = store.fetch_unprocessed(0)[-1].seq
    store.advance_watermark(last_seq)

    messages = PromptBuilder.build_messages(
        store,
        [],
        turn_directive="channel=群聊「深夜茶馆」",
        now_ms=1_800_000_100_000,
    )
    history = messages[1:-1]
    user_messages = [m for m in history if m["role"] == "user"]
    assistant_messages = [m for m in history if m["role"] == "assistant"]
    tool_messages = [m for m in history if m["role"] == "tool"]
    assert len(user_messages) == 1
    from datetime import datetime

    expected_clock = datetime.fromtimestamp(1_800_000_000).astimezone().strftime("%H:%M")
    assert user_messages[0]["content"].startswith(
        f"[{expected_clock} | 群聊「深夜茶馆」 | 王同学]: "
    )
    assert "今晚吃什么" in user_messages[0]["content"]

    assert len(assistant_messages) == 2
    assert assistant_messages[0]["content"] == "火锅吧，天冷正合适。"
    assert not assistant_messages[0]["content"].startswith("[")
    assert "深夜茶馆" not in assistant_messages[0]["content"]
    assert "小禾" not in assistant_messages[0]["content"]
    # Tool-calling assistant message with empty content must stay empty.
    assert assistant_messages[1]["content"] == ""
    assert assistant_messages[1]["tool_calls"][0]["id"] == "call_1"
    assert len(tool_messages) == 1
    assert tool_messages[0]["content"] == "README.md"
    for message in assistant_messages:
        assert not re.match(r"^\[\d{2}:\d{2}\b", str(message.get("content") or ""))
    store.close()
