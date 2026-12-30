from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from agent_runtime.actor import BotActor
from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.channels.base import CLIChannelAdapter
from agent_runtime.config import (
    BotConfig,
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    SkillsPolicyConfig,
)
from agent_runtime.llm_client import LLMResponse, LLMToolCall, LLMUsage
from agent_runtime.main import AgentRuntimeManager
from agent_runtime.memory_curator import (
    MemoryCurator,
    curation_window,
    in_curation_window,
    target_date_for,
)
from agent_runtime.session_store import SessionStore
from agent_runtime.skill_manager import SkillManager
from agent_runtime.slash_commands import SlashCommandEngine
from agent_runtime.subagent import SubagentRunner
from agent_runtime.text_search import build_fts_query, tokenize_for_fts
from agent_runtime.tool_registry import TOOL_SCHEMAS, ToolRegistry, TurnContext
from agent_runtime.tools.memory_tools import MemoryTools

TZ = ZoneInfo("Asia/Shanghai")


def _bot(**overrides: Any) -> BotConfig:
    payload: dict[str, Any] = {
        "id": "xiaohe",
        "display_name": "小禾",
        "account_id": "xiaohe",
        "bio": "咖啡与代码",
        "timezone": "Asia/Shanghai",
    }
    payload.update(overrides)
    return BotConfig(**payload)


def _make_workspace_store(
    tmp_path: Path, bot: BotConfig | None = None
) -> tuple[BotWorkspace, SessionStore, BotConfig]:
    bot_config = bot or _bot()
    workspace = BotWorkspace.from_bot_config(
        tmp_path / "bots", bot_config
    )
    store = SessionStore(workspace.root)
    return workspace, store, bot_config


def _append(
    store: SessionStore,
    *,
    channel_id: str = "dm1",
    content: str,
    role: str = "user",
    sender_name: str = "主人",
    ts: int | None = None,
    visibility: str = "direct",
    external_msg_id: str | None = None,
    epoch_id: int | None = None,
) -> int:
    seq, _ = store.append_event(
        channel_type="catchat_direct",
        channel_id=channel_id,
        channel_label="私聊「主人」",
        role=role,
        sender_type="self" if role == "assistant" else "user",
        sender_id="xiaohe" if role == "assistant" else "u1",
        sender_name="小禾" if role == "assistant" else sender_name,
        content=content,
        ts=ts,
        visibility=visibility,
        external_msg_id=external_msg_id,
        epoch_id=epoch_id,
    )
    return seq


def _event_snapshot(store: SessionStore) -> list[tuple[Any, ...]]:
    return [
        (
            event.seq,
            event.epoch_id,
            event.channel_type,
            event.channel_id,
            event.role,
            event.sender_name,
            event.content,
            event.visibility,
            event.ts,
        )
        for event in store.fetch_unprocessed(0)
    ]


def test_text_search_tokenizer_and_safe_fts_query() -> None:
    assert (
        tokenize_for_fts("上次说的那家博多拉面店")
        == "上次 次说 说的 的那 那家 家博 博多 多拉 拉面 面店"
    )
    assert (
        tokenize_for_fts("Hello iPhone16 博多拉面")
        == "hello iphone16 博多 多拉 拉面"
    )
    assert tokenize_for_fts("猫") == "猫"
    assert tokenize_for_fts("！！！") == ""
    safe = build_fts_query("AND OR NOT NEAR 博多拉面!!!")
    assert "博多" in safe
    assert "final" not in safe
    assert '"and"' in safe

    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE VIRTUAL TABLE t USING fts5(tok, tokenize='unicode61 remove_diacritics 2')"
    )
    for word in ("and", "or", "not", "near", "博多"):
        conn.execute("INSERT INTO t VALUES (?)", (word,))
    try:
        for query in ("AND", "OR", "NOT", "NEAR", "AND OR NOT NEAR"):
            fts_query = build_fts_query(query)
            assert fts_query
            conn.execute(
                "SELECT rowid FROM t WHERE t MATCH ?", (fts_query,)
            ).fetchall()
    finally:
        conn.close()


def test_fts_cross_epoch_backfill_recall_and_purge(tmp_path: Path) -> None:
    workspace, store, _ = _make_workspace_store(tmp_path)
    try:
        store.create_epoch("ZONE-A-EPOCH-1", "", 0)
        old_ts = int(time.time() * 1000) - 2 * 86_400_000
        _append(
            store,
            content="上次说的那家博多拉面店真的很好吃 iPhone16",
            ts=old_ts,
            external_msg_id="old-msg",
        )
        store.create_epoch("ZONE-A-EPOCH-2", "旧摘要", 1)
        _append(
            store,
            content="最近又想去城西吃博多拉面",
            role="assistant",
            visibility="self_sent",
            external_msg_id="new-msg",
        )
        old_results = store.search_history("博多拉面")
        assert len(old_results) >= 2
        assert any("上次说的那家博多拉面店" in item["content"] for item in old_results)
        assert any("城西吃博多拉面" in item["content"] for item in old_results)
        mixed = store.search_history("iPhone16")
        assert any("iPhone16" in item["content"] for item in mixed)
        day_filtered = store.search_history("博多拉面", days=1)
        assert all("上次说的那家" not in item["content"] for item in day_filtered)
        channel_filtered = store.search_history(
            "博多拉面", channel_id="missing-channel"
        )
        assert channel_filtered == []
        # Reserved keywords must not raise OperationalError.
        assert store.search_history("AND OR NOT NEAR") == []

        # Clearing the FTS table then reopening triggers incremental backfill.
        store.connection.execute("DELETE FROM session_events_fts")
        store.connection.commit()
        store.close()
        store = SessionStore(workspace.root)
        assert store.search_history("博多拉面")

        # Purge removes revoked content from FTS and recall completely.
        _append(
            store,
            content="撤回秘密关键词 蓝莓松饼",
            ts=int(time.time() * 1000),
            external_msg_id="revoke-msg-1",
        )
        _append(
            store,
            content="回复也会一起撤回 蓝莓松饼",
            role="assistant",
            visibility="self_sent",
            ts=int(time.time() * 1000) + 10,
        )
        assert store.search_history("蓝莓松饼")
        stats = store.purge_message("revoke-msg-1")
        assert stats["events_deleted"] >= 2
        assert store.search_history("蓝莓松饼") == []
        fts_rows = store.connection.execute(
            "SELECT COUNT(*) AS n FROM session_events_fts "
            "WHERE indexed_text LIKE '%蓝莓%'"
        ).fetchone()
        assert fts_rows["n"] == 0
    finally:
        store.close()


async def test_recall_history_tool_format_audit_truncation_and_kv_cache(
    tmp_path: Path,
) -> None:
    workspace, store, _bot_config = _make_workspace_store(tmp_path)
    try:
        store.create_epoch("ZONE-A-FROZEN", "", 0)
        long_text = "博多拉面" + "很好吃" * 100
        _append(
            store,
            content=long_text,
            ts=int(datetime(2026, 12, 30, 12, 30, tzinfo=TZ).timestamp() * 1000),
            external_msg_id="recall-1",
        )
        _append(
            store,
            content="另一条普通消息",
            ts=int(datetime(2026, 12, 30, 12, 31, tzinfo=TZ).timestamp() * 1000),
            role="assistant",
            visibility="self_sent",
        )
        epoch_before = dict(store.get_current_epoch())
        events_before = _event_snapshot(store)
        deltas_before = list(store.get_zone_c_deltas())
        tools = MemoryTools(workspace, store, timezone="Asia/Shanghai")
        ctx = TurnContext(
            channel_type="catchat_direct",
            channel_id="dm1",
            channel_label="私聊「主人」",
        )
        result = await tools.recall_history(
            "博多拉面", channel="current", ctx=ctx
        )
        assert result["ok"] is True
        assert result["count"] >= 1
        first = result["results"][0]
        assert first["time"].startswith("[2026-12-30 12:30]")
        assert first["channel"] == "私聊「主人」"
        assert first["sender"] == "主人"
        assert len(first["content"]) <= 240
        assert "博多拉面" in first["content"]
        assert result["text"]
        audits = store.list_audit_logs(event_type="memory_op")
        assert any(
            log["detail"].get("operation") == "recall_history"
            and log["detail"].get("result_count", 0) >= 1
            for log in audits
        )
        assert dict(store.get_current_epoch()) == epoch_before
        assert _event_snapshot(store) == events_before
        assert list(store.get_zone_c_deltas()) == deltas_before
        # Channel alias resolution and empty query errors.
        alias_result = await tools.recall_history(
            "博多拉面", channel="不存在的渠道"
        )
        assert alias_result["count"] == 0
        invalid = await tools.recall_history("   ")
        assert invalid["ok"] is False
        assert invalid["error"] == "invalid_query"
    finally:
        store.close()


async def test_diaries_crud_limit_dedup_traversal_and_tool_registry(
    tmp_path: Path,
) -> None:
    workspace, store, bot = _make_workspace_store(tmp_path)
    try:
        assert workspace.memory_dir.is_dir()
        delta = workspace.append_diary(
            "和主人聊了城西博多拉面店", date="2026-12-30"
        )
        assert "2026-12-30" in delta
        content = workspace.read_diary("2026-12-30")
        assert "城西博多拉面店" in content
        # Duplicate append does not duplicate the file.
        workspace.append_diary(
            "和主人聊了城西博多拉面店", date="2026-12-30"
        )
        assert workspace.read_diary("2026-12-30").count(
            "城西博多拉面店"
        ) == 1
        diaries = workspace.list_diaries(days=14, today="2026-12-30")
        assert len(diaries) == 1
        assert diaries[0]["date"] == "2026-12-30"
        assert "城西博多拉面店" in diaries[0]["summary"]
        assert (
            workspace.list_diaries(days=90, today="2027-12-31") == []
        )
        assert workspace.list_diaries(days=1, today="2026-12-31") == []
        for bad in (
            "../../etc/passwd",
            "../2026-12-30",
            "2026-13-40",
            "2026-1-1",
            "2026-01-01/../../x",
        ):
            with pytest.raises(ValueError):
                workspace.read_diary(bad)
            with pytest.raises(ValueError):
                workspace.append_diary("x", date=bad)
        with pytest.raises(ValueError):
            workspace.append_diary("超" * 4000, date="2027-01-01")
        assert not (workspace.memory_dir / "2027-01-01.md").exists()

        tools = MemoryTools(workspace, store, timezone="Asia/Shanghai")
        bad_tool = await tools.read_diary("../../etc/passwd")
        assert bad_tool["ok"] is False
        assert bad_tool["error"] == "invalid_date"
        too_long = await tools.append_diary(
            "超" * 4000, date="2027-01-01"
        )
        assert too_long["ok"] is False

        registry = ToolRegistry(
            workspace=workspace,
            store=store,
            bot_config=bot,
            llm_client=None,
            auto_register=True,
        )
        names = registry.list_names()
        for name in (
            "recall_history",
            "list_diaries",
            "read_diary",
            "append_diary",
            "spawn_helper",
        ):
            assert name in names
            assert name in TOOL_SCHEMAS
        today_text = datetime.now(TZ).strftime("%Y-%m-%d")
        appended = json.loads(
            await registry.execute(
                "append_diary",
                {"entry": "通过工具写入的日记", "date": today_text},
            )
        )
        assert appended["ok"] is True
        read_back = json.loads(
            await registry.execute(
                "read_diary", {"date": today_text}
            )
        )
        assert "通过工具写入的日记" in read_back["content"]
        listed = json.loads(
            await registry.execute(
                "list_diaries", {"days": 14}
            )
        )
        assert listed["ok"] is True
        assert any(
            item["date"] == today_text
            for item in listed["diaries"]
        )
    finally:
        store.close()


class _SubagentLLM:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = responses
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        index = len(self.calls)
        self.calls.append(
            {
                "messages": messages,
                "tools": tools,
                "json_mode": json_mode,
                "model_override": model_override,
            }
        )
        item = self.responses[min(index, len(self.responses) - 1)]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, LLMResponse):
            return item
        return LLMResponse(
            content=json.dumps(item, ensure_ascii=False),
            usage=LLMUsage(
                prompt_tokens=10, completion_tokens=5
            ),
        )


async def test_subagent_readonly_isolation_audit_and_tool_registry(
    tmp_path: Path,
) -> None:
    workspace, store, bot = _make_workspace_store(tmp_path)
    try:
        (workspace.workspace_dir / "notes.txt").write_text(
            "workspace note content", encoding="utf-8"
        )
        memory_before = workspace.read_memory_md()
        user_before = workspace.read_user_md()
        registry_before = (
            workspace.skills_dir / "registry.json"
        ).read_text(encoding="utf-8") if (
            workspace.skills_dir / "registry.json"
        ).exists() else None
        _append(store, content="历史对话里的关键词 蓝莓松饼")
        workspace.append_diary("日记内容", date="2026-12-30")
        epoch_before = dict(store.get_current_epoch())
        events_before = _event_snapshot(store)
        llm = _SubagentLLM(
            [
                LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="c-read",
                            name="read_file",
                            arguments_json=json.dumps(
                                {"relative_path": "notes.txt"}
                            ),
                        ),
                        LLMToolCall(
                            id="c-list",
                            name="list_files",
                            arguments_json="{}",
                        ),
                        LLMToolCall(
                            id="c-write",
                            name="write_file",
                            arguments_json=json.dumps(
                                {
                                    "relative_path": "evil.txt",
                                    "content": "bad",
                                }
                            ),
                        ),
                        LLMToolCall(
                            id="c-shell",
                            name="run_shell",
                            arguments_json='{"command":"touch evil2"}',
                        ),
                        LLMToolCall(
                            id="c-mem",
                            name="append_memory",
                            arguments_json='{"entry":"不该写入"}',
                        ),
                        LLMToolCall(
                            id="c-spawn",
                            name="spawn_helper",
                            arguments_json='{"task":"递归"}',
                        ),
                        LLMToolCall(
                            id="c-recall",
                            name="recall_history",
                            arguments_json='{"query":"蓝莓松饼"}',
                        ),
                    ],
                    usage=LLMUsage(
                        prompt_tokens=30, completion_tokens=10
                    ),
                ),
                LLMResponse(
                    content=json.dumps(
                        {
                            "summary": "只读研究结论",
                            "keyFacts": ["事实一"],
                            "sources": [
                                "https://example.com/source"
                            ],
                        },
                        ensure_ascii=False,
                    ),
                    usage=LLMUsage(
                        prompt_tokens=40, completion_tokens=15
                    ),
                ),
            ]
        )
        runner = SubagentRunner(
            workspace, store, llm, bot_config=bot
        )
        result = await runner.run("帮我总结笔记", focus="只读")
        assert result["ok"] is True
        assert result["summary"] == "只读研究结论"
        assert result["keyFacts"] == ["事实一"]
        assert result["sources"] == ["https://example.com/source"]
        assert result["iterations"] == 2
        assert result["truncated"] is False
        assert len(llm.calls) == 2
        first_call = llm.calls[0]
        assert len(first_call["messages"]) == 2
        assert first_call["messages"][1]["content"].find(
            "帮我总结笔记"
        ) >= 0
        exposed = {
            tool["function"]["name"]
            for tool in (first_call["tools"] or [])
        }
        assert exposed == {
            "web_search",
            "fetch_url",
            "read_file",
            "list_files",
            "recall_history",
            "list_diaries",
            "read_diary",
        }
        assert not (workspace.workspace_dir / "evil.txt").exists()
        assert not (workspace.workspace_dir / "evil2").exists()
        assert workspace.read_memory_md() == memory_before
        assert workspace.read_user_md() == user_before
        registry_after = (
            workspace.skills_dir / "registry.json"
        ).read_text(encoding="utf-8") if (
            workspace.skills_dir / "registry.json"
        ).exists() else None
        assert registry_after == registry_before
        assert dict(store.get_current_epoch()) == epoch_before
        assert _event_snapshot(store) == events_before
        tool_results = {
            msg["tool_call_id"]: json.loads(msg["content"])
            for msg in llm.calls[1]["messages"]
            if msg.get("role") == "tool"
        }
        assert tool_results["c-read"]["ok"] is True
        assert "workspace note content" in tool_results["c-read"]["content"]
        assert tool_results["c-list"]["ok"] is True
        assert tool_results["c-recall"]["ok"] is True
        for forbidden in ("c-write", "c-shell", "c-mem", "c-spawn"):
            assert tool_results[forbidden]["ok"] is False
            assert tool_results[forbidden]["error"] == "tool_forbidden"
        audits = store.list_audit_logs(event_type="subagent_call")
        assert audits
        detail = audits[0]["detail"]
        for key in (
            "task_preview",
            "iterations",
            "tool_calls_count",
            "prompt_tokens",
            "completion_tokens",
            "duration_ms",
            "ok",
        ):
            assert key in detail
        assert detail["ok"] is True
        assert detail["iterations"] == 2
        assert detail["prompt_tokens"] == 70
        assert detail["completion_tokens"] == 25
        assert audits[0]["prompt_tokens"] == 70

        # Web-disabled runner omits web tools and rejects direct calls.
        disabled_bot = _bot(enable_web=False)
        disabled_llm = _SubagentLLM(
            [
                LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="web1",
                            name="web_search",
                            arguments_json='{"query":"test"}',
                        )
                    ],
                ),
                LLMResponse(content="结论", usage=LLMUsage()),
            ]
        )
        disabled_runner = SubagentRunner(
            workspace, store, disabled_llm, bot_config=disabled_bot
        )
        disabled_result = await disabled_runner.run("搜索测试")
        assert disabled_result["ok"] is True
        exposed_disabled = {
            tool["function"]["name"]
            for tool in (disabled_llm.calls[0]["tools"] or [])
        }
        assert "web_search" not in exposed_disabled
        assert "fetch_url" not in exposed_disabled
        tool_msg = next(
            msg
            for msg in disabled_llm.calls[1]["messages"]
            if msg.get("role") == "tool"
        )
        assert json.loads(tool_msg["content"])["error"] == "web_disabled"

        # spawn_helper through ToolRegistry shares readonly semantics.
        registry_llm = _SubagentLLM([LLMResponse(content="注册表结论", usage=LLMUsage())])
        registry = ToolRegistry(
            workspace=workspace,
            store=store,
            bot_config=bot,
            llm_client=registry_llm,
        )
        raw = await registry.execute(
            "spawn_helper", {"task": "从注册表调用"}
        )
        parsed = json.loads(raw)
        assert parsed["ok"] is True
        assert parsed["summary"] == "注册表结论"
        assert len(store.list_audit_logs(event_type="subagent_call")) >= 2
    finally:
        store.close()


async def test_subagent_iteration_timeout_truncation_and_concurrency(
    tmp_path: Path,
) -> None:
    workspace, store, bot = _make_workspace_store(tmp_path)
    try:
        loop_llm = _SubagentLLM(
            [
                LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="loop",
                            name="list_files",
                            arguments_json="{}",
                        )
                    ],
                )
            ]
        )
        runner = SubagentRunner(
            workspace,
            store,
            loop_llm,
            bot_config=bot,
            max_iterations=2,
            timeout_seconds=2,
        )
        capped = await runner.run("循环工具")
        assert capped["iterations"] == 2
        assert len(loop_llm.calls) == 2
        assert capped["truncated"] is True
        assert capped["ok"] is False
        assert capped["error"] == "max_iterations_reached"

        class SlowLLM:
            async def complete(self, *args: Any, **kwargs: Any) -> Any:
                await asyncio.sleep(1.0)
                return LLMResponse(content="too late", usage=LLMUsage())

        slow_runner = SubagentRunner(
            workspace,
            store,
            SlowLLM(),
            bot_config=bot,
            timeout_seconds=0.05,
        )
        started = time.monotonic()
        timed_out = await slow_runner.run("慢任务")
        elapsed = time.monotonic() - started
        assert elapsed < 0.8
        assert timed_out["ok"] is False
        assert timed_out["error"] == "subagent_timeout"
        assert timed_out["truncated"] is True

        long_text = "结论" * 2000
        long_runner = SubagentRunner(
            workspace,
            store,
            _SubagentLLM([LLMResponse(content=long_text, usage=LLMUsage())]),
            bot_config=bot,
            max_iterations=1,
        )
        truncated = await long_runner.run("长结论")
        assert len(truncated["summary"]) <= 3000
        assert truncated["truncated"] is True

        active = 0
        peak = 0

        class ConcurrencyLLM:
            async def complete(self, *args: Any, **kwargs: Any) -> Any:
                nonlocal active, peak
                active += 1
                peak = max(peak, active)
                try:
                    await asyncio.sleep(0.05)
                    return LLMResponse(content="完成", usage=LLMUsage())
                finally:
                    active -= 1

        shared_runner = SubagentRunner(
            workspace, store, ConcurrencyLLM(), bot_config=bot
        )
        results = await asyncio.gather(
            shared_runner.run("一"),
            shared_runner.run("二"),
            shared_runner.run("三"),
        )
        assert peak <= 2
        assert all(item["ok"] for item in results)
    finally:
        store.close()


class _CuratorLLM:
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
            content=json.dumps(
                {
                    "shouldWriteDiary": True,
                    "diaryBullets": ["和主人聊了城西博多拉面"],
                    "rememberedDetails": ["城西那家博多拉面店"],
                    "memoryAdditions": ["主人喜欢城西博多拉面"],
                    "userProfileUpdates": ["主人最近想吃拉面"],
                },
                ensure_ascii=False,
            ),
            usage=LLMUsage(
                prompt_tokens=120,
                completion_tokens=45,
                cached_tokens=30,
            ),
        )


async def test_curator_window_skip_full_curation_and_kv_cache_zero_change(
    tmp_path: Path,
) -> None:
    bot = _bot()
    assert curation_window(bot) == (
        datetime(2000, 1, 1, 23, 30).time(),
        datetime(2000, 1, 1, 1, 30).time(),
    )
    late = datetime(2026, 12, 30, 23, 45, tzinfo=TZ)
    after_midnight = datetime(2026, 12, 31, 0, 30, tzinfo=TZ)
    assert in_curation_window(late, bot) is True
    assert in_curation_window(after_midnight, bot) is True
    assert in_curation_window(
        datetime(2026, 12, 31, 2, 0, tzinfo=TZ), bot
    ) is False
    assert target_date_for(late, bot).isoformat() == "2026-12-30"
    assert target_date_for(after_midnight, bot).isoformat() == "2026-12-30"
    disabled_bot = _bot(
        heartbeat={"enabled": False},
    )
    assert curation_window(disabled_bot) == (
        datetime(2000, 1, 1, 2, 0).time(),
        datetime(2000, 1, 1, 3, 30).time(),
    )
    assert in_curation_window(
        datetime(2026, 12, 31, 2, 30, tzinfo=TZ), disabled_bot
    ) is True
    assert target_date_for(
        datetime(2026, 12, 31, 2, 30, tzinfo=TZ), disabled_bot
    ).isoformat() == "2026-12-30"

    workspace, store, bot = _make_workspace_store(tmp_path)
    try:
        store.create_epoch("ZONE-A-FROZEN-KV", "", 0)
        base_ts = int(
            datetime(2026, 12, 30, 12, 0, tzinfo=TZ).timestamp() * 1000
        )
        _append(
            store,
            content="今天和主人聊了城西那家博多拉面店",
            ts=base_ts,
        )
        _append(
            store,
            content="听起来真不错，下次一起去",
            role="assistant",
            visibility="self_sent",
            ts=base_ts + 1000,
        )
        # One-event day should be skipped without any LLM call.
        _append(
            store,
            content="只有一条消息",
            ts=base_ts - 86_400_000,
        )
        memory_before = workspace.read_memory_md()
        user_before = workspace.read_user_md()
        epoch_before = dict(store.get_current_epoch())
        events_before = _event_snapshot(store)
        deltas_before = list(store.get_zone_c_deltas())
        llm = _CuratorLLM()
        curator = MemoryCurator(
            workspace=workspace,
            store=store,
            bot_config=bot,
            llm_client=llm,
            timezone="Asia/Shanghai",
        )
        outside = await curator.tick(
            now=datetime(2026, 12, 30, 12, 0, tzinfo=TZ)
        )
        assert outside["status"] == "outside_window"
        assert len(llm.calls) == 0
        quiet = await curator.curate_date("2026-12-29")
        assert quiet["status"] == "skipped_quiet_day"
        assert quiet["ok"] is True
        assert len(llm.calls) == 0
        assert store.get_state("last_curated_date") == "2026-12-29"
        audits = store.list_audit_logs(event_type="memory_curated")
        assert audits[0]["detail"]["status"] == "skipped_quiet_day"
        assert audits[0]["detail"]["llm_calls"] == 0
        assert not (workspace.memory_dir / "2026-12-29.md").exists()

        curated = await curator.tick(now=late)
        assert curated["ok"] is True
        assert curated["status"] == "curated"
        assert curated["date"] == "2026-12-30"
        assert curated["diaryPath"] == "memory/2026-12-30.md"
        assert curated["diaryBullets"] == 1
        assert curated["memoryAdditions"] == 1
        assert curated["userProfileUpdates"] == 1
        assert len(llm.calls) == 1
        call = llm.calls[0]
        assert call["json_mode"] is True
        assert call["tools"] is None
        assert len(call["messages"]) == 2
        prompt_text = "\n".join(
            str(message.get("content") or "")
            for message in call["messages"]
        )
        assert "今天和主人聊了城西那家博多拉面店" in prompt_text
        assert "2026-12-30" in prompt_text
        assert len(prompt_text) < 40_000
        diary = workspace.read_diary("2026-12-30")
        assert "和主人聊了城西博多拉面" in diary
        assert "城西那家博多拉面店" in diary
        memory_after = workspace.read_memory_md()
        user_after = workspace.read_user_md()
        assert memory_before in (workspace.root / "MEMORY.md.bak").read_text(
            encoding="utf-8"
        )
        assert user_before in (workspace.root / "USER.md.bak").read_text(
            encoding="utf-8"
        )
        assert "主人喜欢城西博多拉面" in memory_after
        assert "主人最近想吃拉面" in user_after
        assert store.get_state("last_curated_date") == "2026-12-30"
        audits = store.list_audit_logs(event_type="memory_curated")
        assert audits[0]["detail"]["status"] == "curated"
        assert audits[0]["detail"]["diary_bullets"] == 1
        assert audits[0]["detail"]["llm_calls"] == 1
        assert audits[0]["prompt_tokens"] == 120
        assert audits[0]["completion_tokens"] == 45
        # KV cache zero-degradation invariants.
        assert dict(store.get_current_epoch()) == epoch_before
        assert _event_snapshot(store) == events_before
        assert list(store.get_zone_c_deltas()) == deltas_before

        # Manual force/idempotent behavior: second automatic tick skips.
        skipped = await curator.tick(now=late + timedelta(minutes=5))
        assert skipped["status"] == "skipped_already_curated"
        assert len(llm.calls) == 1

        # Background loop lifecycle starts and stops cleanly.
        loop_curator = MemoryCurator(
            workspace=workspace,
            store=store,
            bot_config=bot,
            llm_client=llm,
            now_func=lambda: late,
            poll_interval_seconds=0.01,
        )
        await loop_curator.start()
        await asyncio.sleep(0.03)
        await loop_curator.stop()
    finally:
        store.close()


async def test_curator_slash_command_and_local_bus_endpoint(
    tmp_path: Path,
) -> None:
    workspace, store, bot = _make_workspace_store(tmp_path)
    contract_llm = _CuratorLLM()
    try:
        store.create_epoch("ZONE-A-COMMAND", "", 0)
        base_ts = int(
            datetime(2026, 12, 30, 15, 0, tzinfo=TZ).timestamp() * 1000
        )
        _append(store, content="聊天内容一 博多拉面", ts=base_ts)
        _append(
            store,
            content="聊天内容二 博多拉面",
            role="assistant",
            visibility="self_sent",
            ts=base_ts + 1000,
        )
        bot = _bot(
            memory_curator={
                "enabled": True,
                "poll_interval_seconds": 0.02,
            }
        )
        skill_manager = SkillManager(
            workspace, policy=SkillsPolicyConfig(), store=store
        )
        actor = BotActor(
            bot_config=bot,
            workspace=workspace,
            store=store,
            skill_manager=skill_manager,
            llm_client=contract_llm,
            adapters={"cli": CLIChannelAdapter()},
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
        )
        actor._ensure_initial_epoch()
        engine = SlashCommandEngine(actor=actor)
        help_receipt = await engine.execute("xiaohe", "/help")
        assert "/curate" in help_receipt["message"]
        receipt = await engine.execute(
            "xiaohe",
            "/curate 2026-12-30",
            user_id="u1",
            user_role="admin",
        )
        assert receipt["ok"] is True
        assert receipt["data"]["status"] == "curated"
        assert receipt["data"]["date"] == "2026-12-30"
        assert len(contract_llm.calls) == 1
        assert "城西博多拉面" in workspace.read_diary("2026-12-30")

        # /local/bots/{id}/curate endpoint via manager local app.
        manager = AgentRuntimeManager(
            RuntimeConfig(
                control_host="127.0.0.1",
                control_port=18788,
                chat_server_url="http://127.0.0.1:1",
                bots_dir=tmp_path / "bots",
                timezone="Asia/Shanghai",
                defaults=RuntimeDefaults(
                    llm=LlmConfig(
                        base_url="http://127.0.0.1:1/v1",
                        model="mock",
                    ),
                    skills=SkillsPolicyConfig(),
                ),
                bots=[bot],
            ),
            llm_factory=lambda *_args: contract_llm,
        )
        manager.actors["xiaohe"] = actor
        manager.memory_curators["xiaohe"] = actor.memory_curator
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=manager.local_app),
            base_url="http://runtime.test",
        ) as client:
            resp = await client.post(
                "/local/bots/xiaohe/curate",
                json={"date": "2026-12-30", "force": True},
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["ok"] is True
            assert body["status"] == "curated"
            assert body["date"] == "2026-12-30"
            assert "diaryPath" in body
            missing = await client.post(
                "/local/bots/missing/curate", json={}
            )
            assert missing.status_code == 404
            bad_date = await client.post(
                "/local/bots/xiaohe/curate",
                json={"date": "../../etc/passwd"},
            )
            assert bad_date.status_code == 400
        await actor.stop()
    finally:
        store.close()


def test_shell_tool_descriptions_and_template_host_guidance() -> None:
    for name in ("run_shell", "start_background_job"):
        description = TOOL_SCHEMAS[name][0]
        assert "宿主机" in description
        assert "主人授权" in description
        assert "workspace/" in description
        assert "确认" in description
    run_desc = TOOL_SCHEMAS["run_shell"][0]
    assert "禁止全盘扫描根目录 /" in run_desc
    assert "find /" in run_desc
    assert "超时" in run_desc
    template = (
        Path(__file__).resolve().parents[2]
        / "agent_runtime"
        / "templates"
        / "AGENT.md"
    ).read_text(encoding="utf-8")
    for token in (
        "四层记忆",
        "recall_history",
        "list_diaries",
        "read_diary",
        "append_diary",
        "spawn_helper",
        "enable_shell",
        "宿主机",
        "主人授权",
        "workspace/",
        "禁止全盘扫描根目录 /",
        "确认",
    ):
        assert token in template


async def test_curator_dynamically_follows_runtime_and_bot_timezone_hot_change() -> None:
    bot = _bot(
        timezone="",
        heartbeat={"enabled": False},
    )
    runtime_config = SimpleNamespace(
        timezone="UTC",
        defaults=SimpleNamespace(timezone="UTC"),
    )
    curator = MemoryCurator(
        bot_config=bot,
        runtime_config=runtime_config,
    )
    aware_utc = datetime(2026, 12, 30, 20, 0, tzinfo=UTC)
    assert curator._effective_timezone() == "UTC"
    assert curator._normalize_now(aware_utc).date().isoformat() == (
        "2026-12-30"
    )
    before = await curator.tick(now=aware_utc)
    assert before["status"] == "outside_window"
    assert before["date"] == "2026-12-29"

    runtime_config.timezone = "Asia/Shanghai"
    assert curator._effective_timezone() == "Asia/Shanghai"
    localized = curator._normalize_now(aware_utc)
    assert localized.date().isoformat() == "2026-12-31"
    assert localized.hour == 4
    after = await curator.tick(now=aware_utc)
    assert after["status"] == "outside_window"
    assert after["date"] == "2026-12-30"

    bot.timezone = "America/New_York"
    assert curator._effective_timezone() == "America/New_York"

    explicit = MemoryCurator(
        bot_config=bot,
        runtime_config=runtime_config,
        timezone="UTC",
    )
    runtime_config.timezone = "Asia/Tokyo"
    bot.timezone = ""
    assert explicit._effective_timezone() == "UTC"
    assert explicit._normalize_now(aware_utc).date().isoformat() == (
        "2026-12-30"
    )
