from __future__ import annotations

import asyncio
import inspect
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runtime.actor import BotActor
from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.channels.base import CLIChannelAdapter, InboundEnvelope
from agent_runtime.channels.catchat_adapter import CatChatAdapter
from agent_runtime.config import (
    DEFAULT_MAX_TOOL_ITERATIONS,
    BotConfig,
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    SkillsPolicyConfig,
)
from agent_runtime.llm_client import LLMResponse, LLMUsage
from agent_runtime.prompt_builder import (
    PromptBuilder,
    _repair_tool_call_pairing,
)
from agent_runtime.session_store import SessionStore
from agent_runtime.skill_manager import SkillManager
from agent_runtime.think_scrubber import scrub_outbound_text
from agent_runtime.tool_registry import TOOL_SCHEMAS, TurnContext
from agent_runtime.tools.chat_tools import ChatTools
from agent_runtime.tools.feed_tools import FeedTools
from agent_runtime.tools.shell import ShellTools


def _bot_config(**overrides: Any) -> BotConfig:
    payload: dict[str, Any] = {
        "id": "xiaohe",
        "display_name": "小禾",
        "account_id": "xiaohe",
        "bot_token": "test-token",
        "bio": "旧个性签名",
        "persona_template": "tech_friend",
        "enable_shell": True,
    }
    payload.update(overrides)
    return BotConfig(**payload)


class RecordingAdapter:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.images: list[dict[str, Any]] = []
        self.files: list[dict[str, Any]] = []
        self.signature_calls: list[str] = []
        self.reply_calls: list[dict[str, Any]] = []
        self.typing: list[tuple[str, bool]] = []
        self.state: dict[str, Any] = {
            "conversationId": "g1",
            "latestMessageId": None,
            "latestMessageAt": None,
            "botsSinceLastUser": 0,
            "inFlightSpeakers": [],
        }
        self.conversations: list[dict[str, Any]] = []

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
                "id": message_id,
                "channel_id": channel_id,
                "text": text,
                "reply_to_id": reply_to_id,
                "image_path": image_path,
                "client_nonce": client_nonce,
                "is_autonomous": is_autonomous,
            }
        )
        return {
            "ok": True,
            "id": message_id,
            "message": {"id": message_id, "text": text},
        }

    async def send_image(
        self,
        channel_id: str,
        image_path: str,
        text: str = "",
        reply_to_message_id: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool = False,
    ) -> dict[str, Any]:
        message_id = f"img-{len(self.images) + 1}"
        self.images.append(
            {
                "id": message_id,
                "channel_id": channel_id,
                "image_path": image_path,
                "text": text,
                "reply_to_message_id": reply_to_message_id,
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
                "id": message_id,
                "channel_id": channel_id,
                "file_path": file_path,
                "text": text,
                "reply_to_message_id": reply_to_message_id,
                "client_nonce": client_nonce,
                "is_autonomous": is_autonomous,
            }
        )
        return {"ok": True, "id": message_id, "message": {"id": message_id}}

    async def update_signature(self, signature: str) -> dict[str, Any]:
        self.signature_calls.append(signature)
        return {"ok": True, "bot": {"bio": signature}}

    async def reply_feed_post(
        self,
        post_id: str,
        content: str,
        parent_reply_id: str | None = None,
    ) -> dict[str, Any]:
        self.reply_calls.append(
            {
                "post_id": post_id,
                "content": content,
                "parent_reply_id": parent_reply_id,
            }
        )
        return {"ok": True, "reply": {"id": f"reply-{len(self.reply_calls)}"}}

    async def get_conversations(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self.conversations]

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        self.typing.append((channel_id, is_typing))

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        return dict(self.state, conversationId=channel_id)


class FunctionLLM:
    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        record = {
            "messages": messages,
            "tools": tools,
            "json_mode": json_mode,
            "model_override": model_override,
            "text": json.dumps(messages, ensure_ascii=False),
        }
        self.calls.append(record)
        result = self.handler(record)
        if inspect.isawaitable(result):
            result = await result
        if isinstance(result, LLMResponse):
            return result
        if isinstance(result, str):
            return LLMResponse(content=result, usage=LLMUsage())
        return LLMResponse(
            content=json.dumps(result, ensure_ascii=False),
            usage=LLMUsage(),
        )


def _triage_speak() -> dict[str, Any]:
    return {
        "interest_score": 90,
        "relevance_score": 90,
        "social_fit": "good_addition",
        "action": "speak",
        "reason": "感兴趣",
    }


def _make_actor(
    tmp_path: Path,
    llm: Any,
    *,
    bot_config: BotConfig | None = None,
) -> tuple[BotActor, RecordingAdapter, SessionStore, BotWorkspace, BotConfig]:
    bot = bot_config or _bot_config()
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    skill_manager = SkillManager(
        workspace, policy=SkillsPolicyConfig(), store=store
    )
    adapter = RecordingAdapter()
    adapters = {
        "cli": adapter,
        "clawchat_dm": adapter,
        "clawchat_group": adapter,
        "feed": adapter,
    }
    runtime_config = RuntimeConfig(
        control_host="127.0.0.1",
        control_port=8788,
        chat_server_url="http://127.0.0.1:1",
        bots_dir=tmp_path / "bots",
        timezone="Asia/Shanghai",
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
    actor = BotActor(
        bot_config=bot,
        workspace=workspace,
        store=store,
        skill_manager=skill_manager,
        llm_client=llm,
        adapters=adapters,
        runtime_config=runtime_config,
        read_delay_range=(0.0, 0.0),
        in_flight_wait_sec=0.0,
        feed_read_delay_range=(0.0, 0.0),
    )
    actor.heartbeat_engine = False
    return actor, adapter, store, workspace, bot


async def _wait_until(predicate: Any, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.02)


def _assert_strict_tool_pairing(messages: list[dict[str, Any]]) -> None:
    index = 0
    total = len(messages)
    while index < total:
        message = messages[index]
        role = message.get("role")
        if role == "tool":
            raise AssertionError(f"orphan tool message at {index}: {message}")
        tool_calls = message.get("tool_calls")
        if role == "assistant" and tool_calls:
            expected = [str(call.get("id")) for call in tool_calls]
            cursor = index + 1
            seen: list[str] = []
            while cursor < total and messages[cursor].get("role") == "tool":
                seen.append(str(messages[cursor].get("tool_call_id")))
                cursor += 1
            assert seen == expected, (expected, seen)
            index = cursor
            continue
        index += 1


def test_repair_tool_call_pairing_and_self_sent_skip(tmp_path: Path) -> None:
    assistant_a = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "call_a1",
                "type": "function",
                "function": {"name": "send_reply", "arguments": "{}"},
            },
            {
                "id": "call_a2",
                "type": "function",
                "function": {"name": "read_file", "arguments": "{}"},
            },
        ],
    }
    assistant_b = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "call_b1",
                "type": "function",
                "function": {"name": "send_reply", "arguments": "{}"},
            }
        ],
    }
    original = [
        {"role": "system", "content": "sys"},
        assistant_a,
        {"role": "user", "content": "插队的新消息"},
        {"role": "tool", "tool_call_id": "call_a2", "content": "A2"},
        {"role": "tool", "tool_call_id": "call_a1", "content": "A1"},
        assistant_b,
        {"role": "assistant", "content": "正常收尾"},
        {"role": "tool", "tool_call_id": "ghost_orphan", "content": "ORPHAN"},
    ]
    repaired = _repair_tool_call_pairing(original)
    _assert_strict_tool_pairing(repaired)
    again = _repair_tool_call_pairing(original)
    assert repaired == again
    assert [m["role"] for m in repaired[:2]] == ["system", "assistant"]
    assert [m["tool_call_id"] for m in repaired[2:4]] == [
        "call_a1",
        "call_a2",
    ]
    assert repaired[4] == {"role": "user", "content": "插队的新消息"}
    assert repaired[5]["role"] == "assistant"
    assert repaired[6] == {
        "role": "tool",
        "tool_call_id": "call_b1",
        "content": '{"ok":false,"error":"interrupted"}',
    }
    assert repaired[7]["content"] == "正常收尾"
    assert all(
        m.get("tool_call_id") != "ghost_orphan" for m in repaired
    )

    workspace = BotWorkspace.from_bot_config(tmp_path / "prompt-bots", _bot_config())
    store = SessionStore(workspace.root)
    try:
        store.create_epoch("TEST ZONE A", "", 0)
        base = 1_800_000_000_000
        store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-1",
            channel_label="私聊",
            role="user",
            sender_type="user",
            sender_id="u1",
            sender_name="王同学",
            content="第一问",
            external_msg_id="m-1",
            ts=base,
        )
        store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-1",
            channel_label="私聊",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="",
            tool_calls=[
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "send_reply",
                        "arguments": "{}",
                    },
                }
            ],
            visibility="internal_tool",
            ts=base + 10,
        )
        store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-1",
            channel_label="私聊",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="SELF_SENT_DUPLICATE_ECHO",
            external_msg_id="sent-1",
            visibility="self_sent",
            ts=base + 20,
        )
        store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-1",
            channel_label="私聊",
            role="tool",
            sender_type="system",
            sender_id="tool",
            sender_name="send_reply",
            content='{"ok":true}',
            tool_call_id="call_1",
            tool_name="send_reply",
            visibility="internal_tool",
            ts=base + 30,
        )
        store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-1",
            channel_label="私聊",
            role="user",
            sender_type="user",
            sender_id="u1",
            sender_name="王同学",
            content="第二问",
            external_msg_id="m-2",
            ts=base + 40,
        )
        store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-1",
            channel_label="私聊",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="",
            tool_calls=[
                {
                    "id": "call_2",
                    "type": "function",
                    "function": {
                        "name": "send_reply",
                        "arguments": "{}",
                    },
                }
            ],
            visibility="internal_tool",
            ts=base + 50,
        )
        store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-1",
            channel_label="私聊",
            role="user",
            sender_type="user",
            sender_id="u1",
            sender_name="王同学",
            content="INTERLEAVED_USER_MESSAGE",
            external_msg_id="m-3",
            ts=base + 55,
        )
        last_seq = store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-1",
            channel_label="私聊",
            role="tool",
            sender_type="system",
            sender_id="tool",
            sender_name="send_reply",
            content='{"ok":true}',
            tool_call_id="call_2",
            tool_name="send_reply",
            visibility="internal_tool",
            ts=base + 60,
        )[0]
        store.advance_watermark(last_seq)
        messages = PromptBuilder.build_messages(
            store,
            [],
            now_ms=base + 1000,
            timezone="Asia/Shanghai",
        )
        _assert_strict_tool_pairing(messages)
        rendered = json.dumps(messages, ensure_ascii=False)
        assert "SELF_SENT_DUPLICATE_ECHO" not in rendered
        assert "INTERLEAVED_USER_MESSAGE" in rendered
        interleaved_index = next(
            i
            for i, message in enumerate(messages)
            if "INTERLEAVED_USER_MESSAGE" in str(message.get("content"))
        )
        tool_2_index = next(
            i
            for i, message in enumerate(messages)
            if message.get("role") == "tool"
            and message.get("tool_call_id") == "call_2"
        )
        assert interleaved_index > tool_2_index
    finally:
        store.close()


async def test_freshness_ignores_bot_and_self_newcomers(tmp_path: Path) -> None:
    actor, adapter, store, _workspace, _bot = _make_actor(
        tmp_path, FunctionLLM(lambda _r: LLMResponse(content=""))
    )
    adapter.state["latestMessageId"] = "newer-human-id"
    newcomers: list[Any] = [
        SimpleNamespace(
            seq=10,
            channel_type="clawchat_group",
            channel_id="g1",
            role="user",
            sender_type="bot",
        ),
        SimpleNamespace(
            seq=11,
            channel_type="clawchat_group",
            channel_id="g1",
            role="assistant",
            sender_type="self",
        ),
    ]

    class FakeStore:
        def get_last_processed_seq(self) -> int:
            return 0

        def fetch_unprocessed(self, _after: int) -> list[Any]:
            return list(newcomers)

    actor.store = FakeStore()  # type: ignore[assignment]
    checker = actor._freshness_checker(
        adapter,
        "clawchat_group",
        "g1",
        [],
        "trigger-1",
    )
    ctx = TurnContext(
        channel_type="clawchat_group",
        channel_id="g1",
        channel_label="群聊",
    )
    assert await checker(ctx, "回复") is True
    newcomers.append(
        SimpleNamespace(
            seq=12,
            channel_type="clawchat_group",
            channel_id="g1",
            role="user",
            sender_type="user",
        )
    )
    assert await checker(ctx, "回复") is False
    store.close()


async def test_presend_dedup_exact_semantic_non_containment_and_fail_open(
    tmp_path: Path,
) -> None:
    calls: list[Any] = []
    responses: list[Any] = []

    class _SeqLLM:
        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            json_mode: bool = False,
            model_override: str | None = None,
            max_tokens: int | None = None,
        ) -> LLMResponse:
            calls.append(
                {
                    "messages": messages,
                    "json_mode": json_mode,
                    "max_tokens": max_tokens,
                }
            )
            nxt = responses.pop(0) if responses else LLMResponse(content="")
            if isinstance(nxt, Exception):
                raise nxt
            return nxt

    llm = _SeqLLM()
    actor, adapter, store, _workspace, _bot = _make_actor(tmp_path, llm)
    try:
        adapter.state = {
            "latestMessageId": "m-bot-a",
            "recentMessages": [
                {
                    "id": "m-trigger",
                    "senderType": "user",
                    "senderId": "u1",
                    "senderName": "王同学",
                    "text": "今晚吃什么？",
                },
                {
                    "id": "m-bot-a",
                    "senderType": "bot",
                    "senderId": "other-bot",
                    "senderName": "苏禾",
                    "text": "今晚吃火锅！",
                },
            ],
        }
        batch = [
            SimpleNamespace(
                seq=1,
                external_msg_id="m-trigger",
                channel_type="clawchat_group",
                channel_id="g1",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                content="今晚吃什么？",
            )
        ]
        checker = actor._freshness_checker(
            adapter, "clawchat_group", "g1", batch, "m-trigger"
        )

        # 1) Exact normalized match -> blocked locally with 0 LLM calls & ctx.declined=True.
        ctx_exact = TurnContext(
            channel_type="clawchat_group",
            channel_id="g1",
            channel_label="群聊",
        )
        assert await checker(ctx_exact, "今晚吃火锅。") is False
        assert ctx_exact.declined is True
        assert calls == []

        # 2) Substring containment with opposite viewpoint MUST NOT be blocked
        # locally; goes to semantic judge which returns duplicate=false -> allowed.
        responses.append(
            LLMResponse(
                content='{"duplicate": false, "reason": "提出反驳和不同意见"}'
            )
        )
        ctx_diff = TurnContext(
            channel_type="clawchat_group",
            channel_id="g1",
            channel_label="群聊",
        )
        assert (
            await checker(ctx_diff, "今晚吃火锅？昨天不是刚吃过吗？") is True
        )
        assert ctx_diff.declined is False
        assert len(calls) == 1

        # 3) Semantic duplicate -> blocked with ctx.declined=True and audit recorded.
        responses.append(
            LLMResponse(
                content='{"duplicate": true, "reason": "同样建议吃火锅，无新视角"}'
            )
        )
        ctx_dup = TurnContext(
            channel_type="clawchat_group",
            channel_id="g1",
            channel_label="群聊",
        )
        assert await checker(ctx_dup, "要不去吃火锅吧") is False
        assert ctx_dup.declined is True
        audits = store.list_audit_logs(event_type="duplicate_reply_suppressed")
        assert any(a["detail"].get("layer") == "exact_normalized" for a in audits)
        assert any(a["detail"].get("layer") == "semantic" for a in audits)

        # 4) Semantic judge failure (invalid JSON or exception) -> fail-open (allowed).
        responses.append(LLMResponse(content="not json"))
        ctx_bad_json = TurnContext(
            channel_type="clawchat_group",
            channel_id="g1",
            channel_label="群聊",
        )
        assert await checker(ctx_bad_json, "我也想吃点辣的") is True
        assert ctx_bad_json.declined is False

        responses.append(RuntimeError("timeout"))
        ctx_err = TurnContext(
            channel_type="clawchat_group",
            channel_id="g1",
            channel_label="群聊",
        )
        assert await checker(ctx_err, "要不吃烤肉吧") is True
        assert ctx_err.declined is False
    finally:
        store.close()


async def test_group_bare_text_reply_sent_but_monologues_blocked(
    tmp_path: Path,
) -> None:
    sentinel_samples = [
        "我心里想了想还是不说了",
        "想了想还是算了",
        "先不插话了",
        "继续潜水",
        "【本轮我不该发言】",
    ]
    for sample in sentinel_samples:
        result = scrub_outbound_text(sample)
        assert result.clean_text is None, sample
    assert scrub_outbound_text("在的。").clean_text == "在的。"
    assert (
        scrub_outbound_text("我想了想，这个方案确实不错").clean_text
        is not None
    )

    def make_llm(text: str) -> FunctionLLM:
        def handle(record: dict[str, Any]) -> Any:
            if record["json_mode"]:
                return _triage_speak()
            if record["tools"] is not None:
                return text
            return "summary"

        return FunctionLLM(handle)

    actor, adapter, store, _workspace, _bot = _make_actor(
        tmp_path / "normal-group", make_llm("在的。")
    )
    await actor.start()
    try:
        seq, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_group",
                channel_id="g1",
                channel_label="群聊「测试」",
                external_msg_id="group-normal-1",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="有人在吗",
            )
        )
        await _wait_until(
            lambda: store.get_last_processed_seq() >= seq
            and any(item["text"] == "在的。" for item in adapter.sent)
        )
        assert adapter.sent[-1]["text"] == "在的。"
        assert all(ch != "g1" for ch, _ in adapter.typing)
    finally:
        await actor.stop()
        store.close()

    for idx, sample in enumerate(
        ("我心里想了想还是不说了", "【本轮我不该发言】")
    ):
        actor2, adapter2, store2, _w2, _b2 = _make_actor(
            tmp_path / f"sentinel-{idx}", make_llm(sample)
        )
        await actor2.start()
        try:
            seq, _ = actor2.ingest_event(
                InboundEnvelope(
                    channel_type="clawchat_group",
                    channel_id="g1",
                    channel_label="群聊「测试」",
                    external_msg_id=f"group-sentinel-{idx}",
                    sender_type="user",
                    sender_id="u1",
                    sender_name="王同学",
                    text="今天天气不错",
                )
            )
            await _wait_until(
                lambda s=store2, q=seq: s.get_last_processed_seq() >= q
            )
            await asyncio.sleep(0.05)
            assert adapter2.sent == []
            assert store2.list_audit_logs(event_type="leak_suppressed")
            assert any(
                log["detail"].get("decision")
                == "autonomous_bare_text_ignored"
                for log in store2.list_audit_logs(event_type="triage")
            )
        finally:
            await actor2.stop()
            store2.close()


async def test_typing_indicator_only_on_mandatory_turns(tmp_path: Path) -> None:
    def handle(record: dict[str, Any]) -> Any:
        if record["json_mode"]:
            return _triage_speak()
        return "summary" if record["tools"] is None else ""

    actor, adapter, store, _workspace, _bot = _make_actor(
        tmp_path, FunctionLLM(handle)
    )
    await actor.start()
    try:
        seq, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="dm-1",
                channel_label="私聊",
                external_msg_id="typing-dm",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="私聊你好",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(lambda: store.get_last_processed_seq() >= seq)
        assert ("dm-1", True) in adapter.typing
        assert ("dm-1", False) in adapter.typing

        adapter.typing.clear()
        seq2, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_group",
                channel_id="g1",
                channel_label="群聊",
                external_msg_id="typing-group-mention",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="@小禾 在吗",
                was_mentioned=True,
                is_mandatory_reply=True,
            )
        )
        await _wait_until(lambda: store.get_last_processed_seq() >= seq2)
        assert ("g1", True) in adapter.typing

        adapter.typing.clear()
        seq3, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_group",
                channel_id="g1",
                channel_label="群聊",
                external_msg_id="typing-group-autonomous",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="大家周末打算做什么",
            )
        )
        await _wait_until(lambda: store.get_last_processed_seq() >= seq3)
        assert ("g1", True) not in adapter.typing

        adapter.typing.clear()
        seq4, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_dm",
                channel_id="dm-heartbeat",
                channel_label="私聊",
                external_msg_id="typing-heartbeat",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="[自主生活心跳]",
                event_type="heartbeat.proactive_dm",
                is_direct_addressed=False,
                meta={"heartbeat_action": "proactive_dm"},
            )
        )
        await _wait_until(lambda: store.get_last_processed_seq() >= seq4)
        assert ("dm-heartbeat", True) not in adapter.typing
    finally:
        await actor.stop()
        store.close()


async def test_send_to_channel_images_files_conflict_and_sandbox(
    tmp_path: Path,
) -> None:
    workspace = BotWorkspace.from_bot_config(
        tmp_path / "bots", _bot_config()
    )
    store = SessionStore(workspace.root)
    bot = _bot_config()
    adapter = RecordingAdapter()
    adapter.conversations = [
        {"id": "g2", "type": "group", "title": "测试群"}
    ]
    tools = ChatTools(
        None,
        workspace=workspace,
        store=store,
        bot_config=bot,
        get_adapter=lambda _channel_type, _channel_id=None: adapter,
    )
    ctx = TurnContext(
        channel_type="cli",
        channel_id="terminal",
        channel_label="终端 CLI",
        mandatory_reply=True,
    )
    try:
        (workspace.workspace_dir / "pic.png").write_bytes(b"fake-png")
        (workspace.workspace_dir / "doc.txt").write_text(
            "hello", encoding="utf-8"
        )
        (workspace.root / "outside.txt").write_text(
            "secret", encoding="utf-8"
        )
        image_result = await tools.send_to_channel(
            "测试群", "", ctx, image_path="pic.png"
        )
        assert image_result["ok"] is True
        assert len(adapter.images) == 1
        assert adapter.images[0]["image_path"].endswith("pic.png")
        assert image_result["image_path"].endswith("pic.png")
        self_sent = [
            event
            for event in store.fetch_unprocessed(0)
            if event.visibility == "self_sent"
        ]
        assert self_sent[-1].meta.get("attachment_kind") == "image"
        assert str(self_sent[-1].meta.get("image_path")).endswith("pic.png")

        file_result = await tools.send_to_channel(
            "测试群", "资料给你", ctx, file_path="doc.txt"
        )
        assert file_result["ok"] is True
        assert len(adapter.files) == 1
        assert adapter.files[0]["file_path"].endswith("doc.txt")
        assert adapter.files[0]["text"] == "资料给你"
        assert file_result["file_path"].endswith("doc.txt")
        self_sent = [
            event
            for event in store.fetch_unprocessed(0)
            if event.visibility == "self_sent"
        ]
        assert self_sent[-1].meta.get("attachment_kind") == "file"
        assert str(self_sent[-1].meta.get("file_path")).endswith("doc.txt")

        conflict = await tools.send_to_channel(
            "测试群",
            "x",
            ctx,
            image_path="pic.png",
            file_path="doc.txt",
        )
        assert conflict == {
            "ok": False,
            "error": "conflicting_attachments",
            "message": "单条消息不能同时附带图片和文件",
        }

        before_images = len(adapter.images)
        outside_image = await tools.send_to_channel(
            "测试群", "", ctx, image_path="../outside.txt"
        )
        assert outside_image["ok"] is False
        assert outside_image["error"] == "invalid_image_path"
        assert len(adapter.images) == before_images
        outside_file = await tools.send_to_channel(
            "测试群", "", ctx, file_path="../outside.txt"
        )
        assert outside_file["ok"] is False
        assert outside_file["error"] == "invalid_file_path"
        error_logs = store.list_audit_logs(event_type="error")
        assert any(
            log["detail"].get("tool") == "send_to_channel"
            and log["detail"].get("error") == "invalid_image_path"
            for log in error_logs
        )
        assert any(
            log["detail"].get("tool") == "send_to_channel"
            and log["detail"].get("error") == "invalid_file_path"
            for log in error_logs
        )
    finally:
        store.close()

    schema = TOOL_SCHEMAS["send_to_channel"][1]
    assert "image_path" in schema["properties"]
    assert "file_path" in schema["properties"]
    assert schema.get("required") == ["channel_alias"]


def _append_event(
    store: SessionStore,
    *,
    channel_type: str,
    channel_id: str,
    role: str,
    sender_type: str,
    sender_id: str,
    sender_name: str,
    content: str,
    ts: int,
    **extra: Any,
) -> int:
    seq, _ = store.append_event(
        channel_type=channel_type,
        channel_id=channel_id,
        channel_label=channel_id,
        role=role,
        sender_type=sender_type,
        sender_id=sender_id,
        sender_name=sender_name,
        content=content,
        ts=ts,
        **extra,
    )
    return int(seq)


def _insert_audit(
    store: SessionStore,
    event_type: str,
    channel_type: str,
    channel_id: str,
    ts: int,
) -> None:
    with store.connection:
        store.connection.execute(
            "INSERT INTO audit_logs(ts, event_type, channel_type, "
            "channel_id, prompt_tokens, cached_tokens, completion_tokens, "
            "detail_json) VALUES (?, ?, ?, ?, 0, 0, 0, '{}')",
            (ts, event_type, channel_type, channel_id),
        )


def _assert_remaining_events_paired(events: list[Any]) -> None:
    assistant_ids: set[str] = set()
    for event in events:
        if event.role == "assistant" and event.tool_calls:
            for call in event.tool_calls:
                if call.get("id"):
                    assistant_ids.add(str(call["id"]))
        if event.role == "tool":
            assert str(event.tool_call_id) in assistant_ids
    tool_ids = {
        str(event.tool_call_id)
        for event in events
        if event.role == "tool"
    }
    for event in events:
        if event.role == "assistant" and event.tool_calls:
            for call in event.tool_calls:
                assert str(call.get("id")) in tool_ids


def test_purge_message_user_and_bot_cleanup_audits_jobs_and_prefix(
    tmp_path: Path,
) -> None:
    bot = _bot_config()
    workspace = BotWorkspace.from_bot_config(tmp_path / "user-bots", bot)
    store = SessionStore(workspace.root)
    base = 1_800_000_000_000
    try:
        store.create_epoch("FROZEN_ZONE_A", "SUMMARY_TEXT", 0)
        epoch_before = store.get_current_epoch()
        _append_event(
            store,
            channel_type="clawchat_dm",
            channel_id="dm-1",
            role="user",
            sender_type="user",
            sender_id="u1",
            sender_name="王同学",
            content="被撤回的用户消息",
            external_msg_id="user-msg-1",
            ts=base,
        )
        _append_event(
            store,
            channel_type="clawchat_dm",
            channel_id="dm-1",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="",
            tool_calls=[
                {
                    "id": "call_send_user",
                    "type": "function",
                    "function": {"name": "send_reply", "arguments": "{}"},
                }
            ],
            visibility="internal_tool",
            ts=base + 100,
        )
        _append_event(
            store,
            channel_type="clawchat_dm",
            channel_id="dm-1",
            role="tool",
            sender_type="system",
            sender_id="tool",
            sender_name="send_reply",
            content='{"ok":true}',
            tool_call_id="call_send_user",
            tool_name="send_reply",
            visibility="internal_tool",
            ts=base + 200,
        )
        _append_event(
            store,
            channel_type="clawchat_dm",
            channel_id="dm-1",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="后续回复也要清理",
            visibility="self_sent",
            ts=base + 300,
        )
        _append_event(
            store,
            channel_type="clawchat_dm",
            channel_id="dm-1",
            role="user",
            sender_type="user",
            sender_id="u1",
            sender_name="王同学",
            content="下一条用户消息必须保留",
            external_msg_id="user-msg-keep",
            ts=base + 400,
        )
        _append_event(
            store,
            channel_type="clawchat_group",
            channel_id="group-other",
            role="user",
            sender_type="user",
            sender_id="u2",
            sender_name="其他频道",
            content="其他频道消息保留",
            external_msg_id="other-msg",
            ts=base + 150,
        )
        _append_event(
            store,
            channel_type="clawchat_dm",
            channel_id="dm-1",
            role="user",
            sender_type="user",
            sender_id="system",
            sender_name="系统",
            content="[消息已撤回]",
            external_msg_id="deleted:user-msg-1",
            ts=base + 500,
        )
        _insert_audit(store, "triage", "clawchat_dm", "dm-1", base - 500)
        _insert_audit(store, "llm_call", "clawchat_dm", "dm-1", base + 300)
        _insert_audit(store, "llm_call", "clawchat_dm", "dm-1", base + 2000)
        _insert_audit(store, "triage", "clawchat_group", "group-other", base + 100)
        store.create_background_job(
            "job-done",
            "已完成",
            "echo",
            "clawchat_dm",
            "dm-1",
            status="completed",
            started_at=base,
        )
        store.update_background_job(
            "job-done", finished_at=base + 150, exit_code=0
        )
        store.create_background_job(
            "job-running",
            "运行中",
            "sleep 10",
            "clawchat_dm",
            "dm-1",
            status="running",
            started_at=base,
        )
        store.create_background_job(
            "job-outside",
            "窗外完成",
            "echo",
            "clawchat_dm",
            "dm-1",
            status="completed",
            started_at=base + 5000,
        )
        store.create_background_job(
            "job-other-channel",
            "其他频道完成",
            "echo",
            "clawchat_group",
            "group-other",
            status="completed",
            started_at=base + 100,
        )
        stats = store.purge_message("user-msg-1")
        assert stats == {
            "events_deleted": 5,
            "audits_deleted": 2,
            "jobs_deleted": 1,
        }
        remaining = store.fetch_unprocessed(0)
        remaining_externals = {
            str(event.external_msg_id) for event in remaining
        }
        assert "user-msg-keep" in remaining_externals
        assert "other-msg" in remaining_externals
        assert "user-msg-1" not in remaining_externals
        assert "deleted:user-msg-1" not in remaining_externals
        assert all(
            event.content != "[消息已撤回]" for event in remaining
        )
        assert store.get_background_job("job-running") is not None
        assert store.get_background_job("job-outside") is not None
        assert store.get_background_job("job-other-channel") is not None
        assert store.get_background_job("job-done") is None
        remaining_audit_types = [
            log["event_type"]
            for log in store.list_audit_logs()
        ]
        assert remaining_audit_types.count("triage") == 1
        epoch_after = store.get_current_epoch()
        assert epoch_after["frozen_zone_a"] == epoch_before[
            "frozen_zone_a"
        ]
        assert epoch_after["summary_text"] == epoch_before["summary_text"]
    finally:
        store.close()

    workspace2 = BotWorkspace.from_bot_config(tmp_path / "bot-bots", bot)
    store2 = SessionStore(workspace2.root)
    try:
        store2.create_epoch("BOT_FROZEN_ZONE", "BOT_SUMMARY", 0)
        epoch_before2 = store2.get_current_epoch()
        _append_event(
            store2,
            channel_type="clawchat_dm",
            channel_id="dm-2",
            role="user",
            sender_type="user",
            sender_id="u1",
            sender_name="王同学",
            content="普通用户消息",
            external_msg_id="bot-case-user",
            ts=base,
        )
        _append_event(
            store2,
            channel_type="clawchat_dm",
            channel_id="dm-2",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="",
            tool_calls=[
                {
                    "id": "call_send_bot",
                    "type": "function",
                    "function": {"name": "send_reply", "arguments": "{}"},
                }
            ],
            visibility="internal_tool",
            ts=base + 100,
        )
        _append_event(
            store2,
            channel_type="clawchat_dm",
            channel_id="dm-2",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="Bot 已发出的消息",
            visibility="self_sent",
            meta={"sent_message_id": "bot-msg-1"},
            ts=base + 110,
        )
        _append_event(
            store2,
            channel_type="clawchat_dm",
            channel_id="dm-2",
            role="tool",
            sender_type="system",
            sender_id="tool",
            sender_name="send_reply",
            content='{"ok":true}',
            tool_call_id="call_send_bot",
            tool_name="send_reply",
            visibility="internal_tool",
            ts=base + 120,
        )
        _append_event(
            store2,
            channel_type="clawchat_dm",
            channel_id="dm-2",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="普通助手文本应保留",
            ts=base + 130,
        )
        _append_event(
            store2,
            channel_type="clawchat_dm",
            channel_id="dm-2",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="",
            tool_calls=[
                {
                    "id": "call_other_valid",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
            visibility="internal_tool",
            ts=base + 150,
        )
        _append_event(
            store2,
            channel_type="clawchat_dm",
            channel_id="dm-2",
            role="tool",
            sender_type="system",
            sender_id="tool",
            sender_name="read_file",
            content='{"ok":true}',
            tool_call_id="call_other_valid",
            tool_name="read_file",
            visibility="internal_tool",
            ts=base + 160,
        )
        _append_event(
            store2,
            channel_type="clawchat_dm",
            channel_id="dm-2",
            role="tool",
            sender_type="system",
            sender_id="tool",
            sender_name="ghost",
            content='{"ok":true}',
            tool_call_id="call_ghost_orphan",
            tool_name="ghost",
            visibility="internal_tool",
            ts=base + 140,
        )
        _insert_audit(store2, "llm_call", "clawchat_dm", "dm-2", base + 50)
        _insert_audit(store2, "llm_call", "clawchat_dm", "dm-2", base + 2000)
        store2.create_background_job(
            "job-bot-done",
            "Bot完成",
            "echo",
            "clawchat_dm",
            "dm-2",
            status="completed",
            started_at=base + 100,
        )
        store2.update_background_job(
            "job-bot-done", finished_at=base + 120, exit_code=0
        )
        store2.create_background_job(
            "job-bot-running",
            "Bot运行中",
            "sleep 10",
            "clawchat_dm",
            "dm-2",
            status="running",
            started_at=base + 100,
        )
        stats2 = store2.purge_message("bot-msg-1")
        assert stats2 == {
            "events_deleted": 4,
            "audits_deleted": 1,
            "jobs_deleted": 1,
        }
        remaining2 = store2.fetch_unprocessed(0)
        assert all(
            event.content != "Bot 已发出的消息" for event in remaining2
        )
        assert all(
            event.tool_call_id != "call_send_bot" for event in remaining2
        )
        assert all(
            event.tool_call_id != "call_ghost_orphan" for event in remaining2
        )
        assert any(
            event.content == "普通助手文本应保留" for event in remaining2
        )
        _assert_remaining_events_paired(remaining2)
        assert store2.get_background_job("job-bot-running") is not None
        assert store2.get_background_job("job-bot-done") is None
        epoch_after2 = store2.get_current_epoch()
        assert epoch_after2["frozen_zone_a"] == epoch_before2[
            "frozen_zone_a"
        ]
        assert epoch_after2["summary_text"] == epoch_before2["summary_text"]
    finally:
        store2.close()


async def test_feed_reply_auto_threads_and_directive_guidance(
    tmp_path: Path,
) -> None:
    bot = _bot_config()
    workspace = BotWorkspace.from_bot_config(tmp_path / "feed-bots", bot)
    store = SessionStore(workspace.root)
    adapter = RecordingAdapter()
    tools = FeedTools(
        None,
        get_adapter=lambda _channel_type, _channel_id=None: adapter,
        store=store,
        bot_config=bot,
        workspace=workspace,
    )
    try:
        ctx_reply = TurnContext(
            channel_type="feed",
            channel_id="public_feed",
            channel_label="动态广场 #post-1",
            social_context={
                "event": "feed.reply.created",
                "post_id": "post-1",
                "reply": {"id": "reply-root"},
                "reply_id": "reply-root",
                "author_name": "阿周",
            },
        )
        threaded = await tools.reply_feed_post(
            "post-1", "同意你的看法", ctx=ctx_reply
        )
        assert threaded["ok"] is True
        assert adapter.reply_calls[-1]["parent_reply_id"] == "reply-root"
        self_events = [
            event
            for event in store.fetch_unprocessed(0)
            if event.visibility == "self_sent"
        ]
        assert self_events[-1].meta["parent_reply_id"] == "reply-root"

        top_level = await tools.reply_feed_post(
            "post-1", "单独评论原动态", as_top_level=True, ctx=ctx_reply
        )
        assert top_level["ok"] is True
        assert adapter.reply_calls[-1]["parent_reply_id"] is None

        ctx_post = TurnContext(
            channel_type="feed",
            channel_id="public_feed",
            channel_label="动态广场 #post-1",
            social_context={
                "event": "feed.post.created",
                "post_id": "post-1",
            },
        )
        post_comment = await tools.reply_feed_post(
            "post-1", "原动态一级评论", ctx=ctx_post
        )
        assert post_comment["ok"] is True
        assert adapter.reply_calls[-1]["parent_reply_id"] is None

        ctx_other_post = TurnContext(
            channel_type="feed",
            channel_id="public_feed",
            channel_label="动态广场 #post-1",
            social_context={
                "event": "feed.reply.created",
                "post_id": "post-2",
                "reply": {"id": "reply-other"},
            },
        )
        other = await tools.reply_feed_post(
            "post-1", "跨动态不自动挂楼", ctx=ctx_other_post
        )
        assert other["ok"] is True
        assert adapter.reply_calls[-1]["parent_reply_id"] is None

        directive = BotActor._render_turn_directive(
            channel_type="feed",
            channel_label="动态广场 #post-1",
            trigger="feed.reply.created",
            mandatory_reply=False,
            social_context={},
            latest_meta={
                "event": "feed.reply.created",
                "post_id": "post-1",
                "reply": {
                    "id": "reply-root",
                    "author": {"displayName": "阿周"},
                },
                "reply_id": "reply-root",
                "author_name": "阿周",
            },
        )
        assert "reply_id=reply-root" in directive
        assert "阿周" in directive
        assert "当前看到的是" in directive
        assert 'parent_reply_id="reply-root"' in directive
        assert "as_top_level=true" in directive
    finally:
        store.close()

    assert "as_top_level" in TOOL_SCHEMAS["reply_feed_post"][1][
        "properties"
    ]


async def test_update_signature_tool_and_adapter_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    actor, adapter, store, _workspace, bot = _make_actor(
        tmp_path, FunctionLLM(lambda _r: LLMResponse(content=""))
    )
    ctx = TurnContext(
        channel_type="clawchat_dm",
        channel_id="dm-1",
        channel_label="私聊",
        mandatory_reply=True,
    )
    try:
        result_raw = await actor.tool_registry.execute(
            "update_signature",
            {"signature": "  今天也在认真生活  "},
            ctx,
        )
        result = json.loads(result_raw)
        assert result["ok"] is True
        assert result["signature"] == "今天也在认真生活"
        assert adapter.signature_calls == ["今天也在认真生活"]
        assert bot.bio == "今天也在认真生活"
        assert any(
            log["event_type"] == "signature_updated"
            for log in store.list_audit_logs()
        )

        long_result = json.loads(
            await actor.tool_registry.execute(
                "update_signature",
                {"signature": "签" * 140},
                ctx,
            )
        )
        assert long_result["ok"] is True
        assert len(long_result["signature"]) == 120
        assert len(bot.bio) == 120

        calls_before = len(adapter.signature_calls)
        leak_result = json.loads(
            await actor.tool_registry.execute(
                "update_signature",
                {"signature": "我心里想了想还是不说了"},
                ctx,
            )
        )
        assert leak_result["ok"] is False
        assert leak_result["error"] == "leak_suppressed"
        assert len(adapter.signature_calls) == calls_before
        assert any(
            log["event_type"] == "leak_suppressed"
            for log in store.list_audit_logs()
        )

        publisher = CatChatAdapter(
            bot_config=bot,
            chat_server_url="http://unused.invalid",
            actor=actor,
        )
        requests: list[tuple[str, str, dict[str, Any]]] = []

        async def fake_request(
            method: str, path: str, **kwargs: Any
        ) -> dict[str, Any]:
            requests.append((method, path, dict(kwargs)))
            signature = kwargs["json_body"]["signature"]
            return {"bot": {"bio": signature}}

        monkeypatch.setattr(publisher, "_request", fake_request)
        try:
            adapter_result = await publisher.update_signature("夜色真好")
            assert adapter_result["ok"] is True
            assert requests[0][0] == "PUT"
            assert requests[0][1] == "/internal/bots/signature"
            assert requests[0][2]["json_body"] == {"signature": "夜色真好"}
            assert bot.bio == "夜色真好"
        finally:
            await publisher.stop()
    finally:
        await actor.stop()
        store.close()


async def test_max_tool_iterations_and_shell_root_scan_guard(
    tmp_path: Path,
) -> None:
    assert DEFAULT_MAX_TOOL_ITERATIONS == 16
    assert LlmConfig().max_tool_iterations == 16
    example = (
        Path(__file__).resolve().parents[2] / "bots.yaml.example"
    ).read_text(encoding="utf-8")
    assert "max_tool_iterations: 16" in example
    signature = inspect.signature(ShellTools.run_shell)
    assert signature.parameters["timeout_sec"].default == 30
    shell_schema = TOOL_SCHEMAS["run_shell"][1]
    assert shell_schema["properties"]["timeout_sec"]["default"] == 30
    assert "禁止全盘扫描根目录 /" in TOOL_SCHEMAS["run_shell"][0]

    workspace = BotWorkspace.from_bot_config(
        tmp_path / "shell-bots", _bot_config()
    )
    shell = ShellTools(workspace)
    blocked = await shell.run_shell("find / -name secret", timeout_sec=5)
    assert blocked["ok"] is False
    assert blocked["error"] == "root_scan_forbidden"
    assert blocked["message"] == (
        "禁止全盘扫描根目录 /，请在当前工作目录 .（workspace）内查找文件"
    )
    chained = await shell.run_shell("echo hi; find / -name secret")
    assert chained["ok"] is False
    assert chained["error"] == "root_scan_forbidden"
    for command in (
        "find -L / -name secret",
        "find -H /",
        "find -P / -maxdepth 1",
        "find /* -name secret",
        "echo hi && find -L / -name secret",
    ):
        variant = await shell.run_shell(command, timeout_sec=5)
        assert variant["ok"] is False, command
        assert variant["error"] == "root_scan_forbidden", command
    local_scan = await shell.run_shell(
        "find . -maxdepth 1 -type f", timeout_sec=5
    )
    assert local_scan["ok"] is True
    local_python = await shell.run_shell(
        'find . -name "*.py"', timeout_sec=5
    )
    assert local_python["ok"] is True
    non_root_path = await shell.run_shell(
        "find /tmp -maxdepth 0", timeout_sec=5
    )
    assert non_root_path.get("error") != "root_scan_forbidden"


async def test_update_signature_cli_skips_unsupported_and_uses_catchat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    actor, _adapter, store, _workspace, bot = _make_actor(
        tmp_path, FunctionLLM(lambda _r: LLMResponse(content=""))
    )
    cli_adapter = CLIChannelAdapter()
    publisher = CatChatAdapter(
        bot_config=bot,
        chat_server_url="http://unused.invalid",
        actor=actor,
    )
    requests: list[tuple[str, str, dict[str, Any]]] = []

    async def fake_request(
        method: str, path: str, **kwargs: Any
    ) -> dict[str, Any]:
        requests.append((method, path, dict(kwargs)))
        return {
            "bot": {
                "bio": kwargs["json_body"]["signature"],
                "bioSource": "bot",
            }
        }

    monkeypatch.setattr(publisher, "_request", fake_request)
    actor.adapters.clear()
    actor.adapters.update(
        {
            "cli": cli_adapter,
            "clawchat_dm": publisher,
            "clawchat_group": publisher,
            "clawchat": publisher,
            "feed": publisher,
        }
    )
    ctx = TurnContext(
        channel_type="cli",
        channel_id="terminal",
        channel_label="终端 CLI",
        mandatory_reply=True,
    )
    try:
        result = json.loads(
            await actor.tool_registry.execute(
                "update_signature",
                {"signature": "  终端里也能改签名  "},
                ctx,
            )
        )
        assert result["ok"] is True
        assert result["signature"] == "终端里也能改签名"
        assert requests
        assert requests[0][0] == "PUT"
        assert requests[0][1] == "/internal/bots/signature"
        assert requests[0][2]["json_body"] == {
            "signature": "终端里也能改签名"
        }
        assert bot.bio == "终端里也能改签名"
    finally:
        await publisher.stop()
        await actor.stop()
        store.close()


def test_purge_message_cross_channel_and_send_to_channel_cleanup(
    tmp_path: Path,
) -> None:
    bot = _bot_config()
    workspace = BotWorkspace.from_bot_config(tmp_path / "qa-purge", bot)
    store = SessionStore(workspace.root)
    base = 1_800_000_000_000
    try:
        store.create_epoch("FROZEN", "", 0)
        _append_event(
            store,
            channel_type="clawchat_dm",
            channel_id="dm-a",
            role="user",
            sender_type="user",
            sender_id="u-a",
            sender_name="用户A",
            content="撤回A",
            external_msg_id="msg-a-revoke",
            ts=base,
        )
        # Channel B is in the middle of a long-running tool call.
        _append_event(
            store,
            channel_type="clawchat_group",
            channel_id="group-b",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="",
            tool_calls=[
                {
                    "id": "call_b_active",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
            visibility="internal_tool",
            ts=base + 50,
        )
        stats = store.purge_message("msg-a-revoke")
        assert stats["events_deleted"] == 1
        remaining = store.fetch_unprocessed(0)
        channel_b_events = [
            event for event in remaining if event.channel_id == "group-b"
        ]
        assert len(channel_b_events) == 1
        assert channel_b_events[0].role == "assistant"
        assert channel_b_events[0].tool_calls
        assert channel_b_events[0].tool_calls[0]["id"] == "call_b_active"

        base2 = base + 2000
        _append_event(
            store,
            channel_type="clawchat_group",
            channel_id="group-c",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="",
            tool_calls=[
                {
                    "id": "call_send_channel",
                    "type": "function",
                    "function": {
                        "name": "send_to_channel",
                        "arguments": "{}",
                    },
                }
            ],
            visibility="internal_tool",
            ts=base2,
        )
        _append_event(
            store,
            channel_type="clawchat_group",
            channel_id="group-c",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="发到群里的 Bot 消息",
            external_msg_id="bot-group-msg-1",
            visibility="self_sent",
            ts=base2 + 10,
        )
        _append_event(
            store,
            channel_type="clawchat_group",
            channel_id="group-c",
            role="tool",
            sender_type="system",
            sender_id="tool",
            sender_name="send_to_channel",
            content='{"ok":true}',
            tool_call_id="call_send_channel",
            tool_name="send_to_channel",
            visibility="internal_tool",
            ts=base2 + 20,
        )
        stats2 = store.purge_message("bot-group-msg-1")
        assert stats2["events_deleted"] == 3
        after = store.fetch_unprocessed(0)
        assert not any(
            event.channel_id == "group-c" for event in after
        )
        assert any(
            event.channel_id == "group-b"
            and event.tool_calls
            and event.tool_calls[0]["id"] == "call_b_active"
            for event in after
        )
    finally:
        store.close()


async def test_bot_updated_bio_source_bot_echo_is_silent(
    tmp_path: Path,
) -> None:
    actor, _adapter, store, _workspace, bot = _make_actor(
        tmp_path, FunctionLLM(lambda _r: LLMResponse(content=""))
    )
    publisher = CatChatAdapter(
        bot_config=bot,
        chat_server_url="http://unused.invalid",
        actor=actor,
    )
    try:
        await publisher._handle_bot_updated(
            {
                "bot": {
                    "id": "server-bot-id",
                    "displayName": bot.display_name,
                    "bio": "回声里的新签名",
                    "bioSource": "bot",
                }
            }
        )
        assert publisher.bio == "回声里的新签名"
        assert bot.bio == "回声里的新签名"
        deltas = [
            str(delta) for delta in store.get_zone_c_deltas()
        ]
        assert not any(
            "管理员更新了你的昵称/简介" in delta for delta in deltas
        )

        # Admin bio edits (bioSource != bot) still emit the admin delta.
        await publisher._handle_bot_updated(
            {
                "bot": {
                    "displayName": bot.display_name,
                    "bio": "管理员改的签名",
                    "bioSource": "admin",
                }
            }
        )
        deltas = [
            str(delta) for delta in store.get_zone_c_deltas()
        ]
        assert any(
            "管理员更新了你的昵称/简介" in delta for delta in deltas
        )
    finally:
        await publisher.stop()
        await actor.stop()
        store.close()


def test_build_messages_skips_interleaved_self_sent_echo(
    tmp_path: Path,
) -> None:
    workspace = BotWorkspace.from_bot_config(
        tmp_path / "qa-prompt", _bot_config()
    )
    store = SessionStore(workspace.root)
    try:
        store.create_epoch("TEST ZONE A", "", 0)
        base = 1_800_000_000_000
        store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-mix",
            channel_label="私聊",
            role="user",
            sender_type="user",
            sender_id="u1",
            sender_name="王同学",
            content="最初的问题",
            external_msg_id="mix-1",
            ts=base,
        )
        store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-mix",
            channel_label="私聊",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="",
            tool_calls=[
                {
                    "id": "call_mix",
                    "type": "function",
                    "function": {
                        "name": "send_reply",
                        "arguments": "{}",
                    },
                }
            ],
            visibility="internal_tool",
            ts=base + 10,
        )
        store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-mix",
            channel_label="私聊",
            role="user",
            sender_type="user",
            sender_id="u1",
            sender_name="王同学",
            content="插队的新消息",
            external_msg_id="mix-2",
            ts=base + 15,
        )
        store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-mix",
            channel_label="私聊",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="SELF_SENT_INTERLEAVED_ECHO",
            external_msg_id="mix-sent",
            visibility="self_sent",
            ts=base + 20,
        )
        last_seq = store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-mix",
            channel_label="私聊",
            role="tool",
            sender_type="system",
            sender_id="tool",
            sender_name="send_reply",
            content='{"ok":true}',
            tool_call_id="call_mix",
            tool_name="send_reply",
            visibility="internal_tool",
            ts=base + 30,
        )[0]
        store.advance_watermark(last_seq)
        messages = PromptBuilder.build_messages(
            store,
            [],
            now_ms=base + 1000,
            timezone="Asia/Shanghai",
        )
        _assert_strict_tool_pairing(messages)
        assert "SELF_SENT_INTERLEAVED_ECHO" not in json.dumps(
            messages, ensure_ascii=False
        )
        assistant_index = next(
            index
            for index, message in enumerate(messages)
            if message.get("role") == "assistant"
            and message.get("tool_calls")
        )
        assert messages[assistant_index + 1].get("role") == "tool"
        assert (
            messages[assistant_index + 1].get("tool_call_id")
            == "call_mix"
        )
        interleaved_index = next(
            index
            for index, message in enumerate(messages)
            if "插队的新消息" in str(message.get("content"))
        )
        assert interleaved_index > assistant_index + 1
    finally:
        store.close()

async def test_presend_dedup_preserves_numeric_semantics(
    tmp_path: Path,
) -> None:
    calls: list[Any] = []

    def handler(record: dict[str, Any]) -> dict[str, Any]:
        calls.append(record)
        return {"duplicate": False, "reason": "数值不同，不是重复"}

    actor, adapter, store, _workspace, _bot = _make_actor(
        tmp_path, FunctionLLM(handler)
    )
    try:
        # Exact layer still matches sentence punctuation variants.
        assert actor._normalize_dedup_text("今晚吃火锅！") == (
            actor._normalize_dedup_text("今晚吃火锅。")
        )
        assert actor._normalize_dedup_text("打车要15元") != (
            actor._normalize_dedup_text("打车要1.5元")
        )
        assert actor._normalize_dedup_text("-5度") != (
            actor._normalize_dedup_text("5度")
        )
        assert actor._normalize_dedup_text("10:30") != (
            actor._normalize_dedup_text("1030")
        )
        assert actor._normalize_dedup_text("3/4") != (
            actor._normalize_dedup_text("34")
        )

        batch = [
            SimpleNamespace(
                seq=1,
                external_msg_id="m-trigger",
                channel_type="clawchat_group",
                channel_id="g1",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                content="今晚吃什么？",
            )
        ]

        async def _check(other_text: str, draft: str) -> bool:
            adapter.state = {
                "latestMessageId": "m-bot-a",
                "recentMessages": [
                    {
                        "id": "m-trigger",
                        "senderType": "user",
                        "senderId": "u1",
                        "senderName": "王同学",
                        "text": "今晚吃什么？",
                    },
                    {
                        "id": "m-bot-a",
                        "senderType": "bot",
                        "senderId": "other-bot",
                        "senderName": "苏禾",
                        "text": other_text,
                    },
                ],
            }
            checker = actor._freshness_checker(
                adapter,
                "clawchat_group",
                "g1",
                batch,
                "m-trigger",
            )
            ctx = TurnContext(
                channel_type="clawchat_group",
                channel_id="g1",
                channel_label="群聊",
            )
            return await checker(ctx, draft)

        assert await _check("今晚吃火锅！", "今晚吃火锅。") is False
        assert calls == []
        assert await _check("打车要1.5元", "打车要15元") is True
        assert len(calls) == 1
        assert await _check("-5度", "5度") is True
        assert len(calls) == 2
    finally:
        store.close()


async def test_freshness_ignores_own_server_bot_id_when_local_id_differs(
    tmp_path: Path,
) -> None:
    calls: list[Any] = []

    def handler(record: dict[str, Any]) -> dict[str, Any]:
        calls.append(record)
        return {"duplicate": True, "reason": "would block if misclassified"}

    actor, adapter, store, _workspace, _bot = _make_actor(
        tmp_path,
        FunctionLLM(handler),
        bot_config=_bot_config(id="suhe"),
    )
    try:
        assert actor.bot_id == "suhe"
        adapter.server_bot_id = "srv-bot-uuid-1"
        adapter.state = {
            "latestMessageId": "m-own-2",
            "recentMessages": [
                {
                    "id": "m-trigger",
                    "senderType": "user",
                    "senderId": "u1",
                    "senderName": "王同学",
                    "text": "晚上吃什么？",
                },
                {
                    "id": "m-own-1",
                    "senderType": "bot",
                    "senderId": "srv-bot-uuid-1",
                    "senderName": "苏禾",
                    "text": "我想吃面。",
                },
                {
                    "id": "m-own-self",
                    "senderType": "self",
                    "senderId": "any-self-id",
                    "senderName": "苏禾",
                    "text": "我也想吃面。",
                },
            ],
        }
        batch = [
            SimpleNamespace(
                seq=1,
                external_msg_id="m-trigger",
                channel_type="clawchat_group",
                channel_id="g1",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                content="晚上吃什么？",
            )
        ]
        checker = actor._freshness_checker(
            adapter, "clawchat_group", "g1", batch, "m-trigger"
        )
        ctx = TurnContext(
            channel_type="clawchat_group",
            channel_id="g1",
            channel_label="群聊",
        )
        assert await checker(ctx, "我想吃面。") is True
        assert ctx.declined is False
        assert calls == []
    finally:
        store.close()


async def test_shell_timeout_and_cancel_kill_process_group_and_stream_bounds(
    tmp_path: Path,
) -> None:
    shell = ShellTools(tmp_path / "shell-safety")

    # Timeout kills shell + child process group quickly and prevents late marker.
    timeout_marker = tmp_path / "timeout-marker.txt"
    timeout_script = tmp_path / "timeout_child.py"
    timeout_child_code = (
        "import pathlib, time; time.sleep(1.5); "
        f"pathlib.Path({str(timeout_marker)!r}).write_text('late')"
    )
    timeout_script.write_text(
        "import subprocess, sys, time\n"
        f"child = {json.dumps(timeout_child_code)}\n"
        "subprocess.Popen([sys.executable, '-c', child])\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    started = time.monotonic()
    timed_out = await shell.run_shell(
        f"{sys.executable} {timeout_script}", timeout_sec=0.5
    )
    elapsed = time.monotonic() - started
    assert timed_out["ok"] is False
    assert timed_out["error"] == "timeout"
    assert elapsed < 4.0
    await asyncio.sleep(1.7)
    assert not timeout_marker.exists()

    # Cancellation re-raises CancelledError after terminating process group.
    cancel_marker = tmp_path / "cancel-marker.txt"
    cancel_script = tmp_path / "cancel_child.py"
    cancel_script.write_text(
        "import pathlib, time\n"
        "time.sleep(1.5)\n"
        f"pathlib.Path(r'{cancel_marker}').write_text('late')\n",
        encoding="utf-8",
    )
    task = asyncio.create_task(
        shell.run_shell(
            f"{sys.executable} {cancel_script}", timeout_sec=30
        )
    )
    await asyncio.sleep(0.25)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(1.6)
    assert not cancel_marker.exists()

    # Streaming output is bounded per stream while still draining both pipes.
    bounded = ShellTools(
        tmp_path / "shell-bounds", max_output_bytes=1024
    )
    big = await bounded.run_shell(
        (
            f"{sys.executable} -c "
            "\"import sys; sys.stdout.write('A' * 200000); "
            "sys.stderr.write('B' * 200000)\""
        ),
        timeout_sec=10,
    )
    assert big["ok"] is True
    assert big["truncated"] is True
    assert len(big["stdout"].encode("utf-8")) <= 1024
    assert len(big["stderr"].encode("utf-8")) <= 1024
    assert set(big["stdout"]) <= {"A"}
    assert set(big["stderr"]) <= {"B"}
