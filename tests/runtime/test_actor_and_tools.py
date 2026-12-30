from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from agent_runtime.actor import BotActor
from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.channels.base import ChannelAdapter, InboundEnvelope
from agent_runtime.channels.clawchat_adapter import ClawChatAdapter
from agent_runtime.config import BotConfig, SkillsPolicyConfig
from agent_runtime.llm_client import LLMResponse, LLMToolCall, LLMUsage
from agent_runtime.session_store import SessionStore
from agent_runtime.skill_manager import SkillManager
from agent_runtime.tool_registry import ToolRegistry, TurnContext


class RecordingAdapter(ChannelAdapter):
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.typing: list[tuple[str, bool]] = []
        self.state: dict[str, Any] = {
            "conversationId": "g1",
            "latestMessageId": None,
            "latestMessageAt": None,
            "botsSinceLastUser": 0,
            "inFlightSpeakers": [],
        }
        self.like_calls: list[str] = []
        self.reply_calls: list[dict[str, Any]] = []
        self.created_posts: list[dict[str, Any]] = []
        self.conversations: list[dict[str, Any]] = []
        self.state_events: list[str] = []
        self.state_checked = asyncio.Event()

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
                "id": message_id,
            }
        )
        return {
            "ok": True,
            "id": message_id,
            "message": {"id": message_id, "text": text, "conversationId": channel_id},
        }

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        self.typing.append((channel_id, is_typing))

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        self.state_events.append(f"state:{channel_id}")
        self.state_checked.set()
        return dict(self.state)

    async def get_conversations(self) -> list[dict[str, Any]]:
        return [dict(conv) for conv in self.conversations]

    async def resolve_channel_alias(self, alias: str) -> Any:
        from agent_runtime.tools.chat_tools import _match_conversation

        matched = _match_conversation(self.conversations, alias)
        if matched is None:
            return None
        return {"id": matched["id"], "type": "clawchat_group", "title": matched.get("title")}

    async def like_feed_post(self, post_id: str) -> dict[str, Any]:
        self.like_calls.append(post_id)
        return {"ok": True, "postId": post_id, "likeCount": 1, "liked": True}

    async def reply_feed_post(
        self, post_id: str, content: str, parent_reply_id: str | None = None
    ) -> dict[str, Any]:
        self.reply_calls.append(
            {"post_id": post_id, "content": content, "parent_reply_id": parent_reply_id}
        )
        return {"ok": True, "reply": {"id": f"reply-{len(self.reply_calls)}"}}

    async def create_feed_post(
        self, content: str, tags: list[str] | None = None, image_path: str | None = None
    ) -> dict[str, Any]:
        self.created_posts.append(
            {"content": content, "tags": tags, "image_path": image_path}
        )
        return {"ok": True, "post": {"id": f"post-{len(self.created_posts)}"}}

    async def list_feed_posts(self, limit: int = 20, tag: str | None = None) -> dict[str, Any]:
        return {"posts": [{"id": "post-1", "content": "咖啡", "tags": ["咖啡"]}]}

    async def read_feed_post(self, post_id: str) -> dict[str, Any]:
        return {"post": {"id": post_id, "content": "咖啡"}, "replies": []}


def _bot_config(**overrides: Any) -> BotConfig:
    payload: dict[str, Any] = {
        "id": "xiaohe",
        "display_name": "小禾",
        "account_id": "xiaohe",
        "bio": "喜欢折腾代码和咖啡",
        "group_interest_threshold": 55,
        "feed_interest_threshold": 55,
    }
    payload.update(overrides)
    return BotConfig(**payload)


def _make_actor(
    tmp_path: Path,
    llm: Any,
    *,
    bot_config: BotConfig | None = None,
    adapters: dict[str, Any] | None = None,
    read_delay_range: Any = (0.0, 0.0),
    in_flight_wait_sec: float = 0.0,
    **kwargs: Any,
) -> tuple[BotActor, RecordingAdapter, SessionStore]:
    bot = bot_config or _bot_config()
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    skill_manager = SkillManager(workspace, policy=SkillsPolicyConfig(), store=store)
    adapter = RecordingAdapter()
    adapter_map = adapters or {
        "cli": adapter,
        "clawchat_dm": adapter,
        "clawchat_group": adapter,
        "feed": adapter,
    }
    actor = BotActor(
        bot_config=bot,
        workspace=workspace,
        store=store,
        skill_manager=skill_manager,
        llm_client=llm,
        adapters=adapter_map,
        read_delay_range=read_delay_range,
        in_flight_wait_sec=in_flight_wait_sec,
        **kwargs,
    )
    return actor, adapter, store


class ScriptedLLM:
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
        if isinstance(result, LLMResponse):
            return result
        if isinstance(result, str):
            return LLMResponse(content=result, usage=LLMUsage())
        return LLMResponse(content=json.dumps(result, ensure_ascii=False), usage=LLMUsage())


def _triage_speak() -> dict[str, Any]:
    return {
        "interest_score": 90,
        "relevance_score": 90,
        "social_fit": "good_addition",
        "action": "speak",
        "reason": "感兴趣且能补充",
    }


async def _wait_until(predicate: Any, timeout: float = 4.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.01)


async def test_watermark_batch_coalescing(tmp_path: Path) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    triage_prompts: list[str] = []
    phase2_prompts: list[str] = []

    # Simple async mock directly (ScriptedLLM is sync); keep phase counting explicit.
    class GateLLM:
        def __init__(self) -> None:
            self.phase2_count = 0

        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            json_mode: bool = False,
            model_override: str | None = None,
        ) -> LLMResponse:
            text = json.dumps(messages, ensure_ascii=False)
            if json_mode:
                triage_prompts.append(text)
                return LLMResponse(
                    content=json.dumps(_triage_speak(), ensure_ascii=False),
                    usage=LLMUsage(prompt_tokens=50, cached_tokens=30, completion_tokens=10),
                )
            if tools is not None:
                self.phase2_count += 1
                if self.phase2_count == 1:
                    entered.set()
                    await release.wait()
                    return LLMResponse(
                        content="首轮 CLI 回复",
                        usage=LLMUsage(prompt_tokens=100, cached_tokens=80, completion_tokens=10),
                    )
                phase2_prompts.append(text)
                return LLMResponse(
                    content="群聊追赶回复",
                    usage=LLMUsage(prompt_tokens=200, cached_tokens=180, completion_tokens=10),
                )
            return LLMResponse(content="summary", usage=LLMUsage())

    actor, adapter, store = _make_actor(tmp_path, GateLLM())
    await actor.start()
    try:
        _cli_seq, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="cli",
                channel_id="terminal",
                channel_label="终端 CLI",
                external_msg_id="cli-1",
                sender_type="user",
                sender_id="owner",
                sender_name="owner",
                text="先处理这条私聊",
                is_mandatory_reply=True,
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        # While the first turn is busy, five group messages pile up.
        seqs = []
        for index in range(1, 6):
            seq, inserted = actor.ingest_event(
                InboundEnvelope(
                    channel_type="clawchat_group",
                    channel_id="g1",
                    channel_label="群聊「测试」",
                    external_msg_id=f"g-{index}",
                    sender_type="user",
                    sender_id="u1",
                    sender_name="王同学",
                    text=f"G-MSG-{index} 群里连续补充的消息",
                )
            )
            assert inserted is True
            seqs.append(seq)
        assert store.get_last_processed_seq() < min(seqs)
        release.set()
        await _wait_until(lambda: store.get_last_processed_seq() >= max(seqs))
        await asyncio.sleep(0.05)
        assert store.get_last_processed_seq() >= max(seqs)
        assert triage_prompts, "catch-up group batch should invoke triage once"
        # CLI turn has no triage; the five group messages must coalesce.
        group_triage = [
            text
            for text in triage_prompts
            if all(f"G-MSG-{index}" in text for index in range(1, 6))
        ]
        assert len(group_triage) == 1
        assert not any("G-MSG-1" in text and "G-MSG-2" not in text for text in triage_prompts)
        assert len(phase2_prompts) == 1
        for index in range(1, 6):
            assert f"G-MSG-{index}" in phase2_prompts[0]
        assert adapter.sent[0]["text"] == "首轮 CLI 回复"
        assert store.get_last_processed_seq() >= max(seqs)
    finally:
        await actor.stop()
        store.close()


async def test_interest_relevance_and_soft_anti_collision(tmp_path: Path) -> None:
    triage_prompts: list[str] = []
    phase2_prompts: list[str] = []
    phase2_count = 0

    class AntiCollisionLLM:
        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            json_mode: bool = False,
            model_override: str | None = None,
        ) -> LLMResponse:
            nonlocal phase2_count
            text = json.dumps(messages, ensure_ascii=False)
            if json_mode:
                triage_prompts.append(text)
                if "咖啡照片" in text:
                    payload = {
                        "interest_score": 40,
                        "relevance_score": 40,
                        "social_fit": "good_addition",
                        "action": "like_only",
                        "reason": "点个赞就好",
                    }
                else:
                    payload = _triage_speak()
                return LLMResponse(
                    content=json.dumps(payload, ensure_ascii=False),
                    usage=LLMUsage(prompt_tokens=50, cached_tokens=20, completion_tokens=10),
                )
            if tools is not None:
                phase2_count += 1
                phase2_prompts.append(text)
                if phase2_count == 1:
                    return LLMResponse(
                        content="",
                        tool_calls=[
                            LLMToolCall(
                                id="call-1",
                                name="send_reply",
                                arguments_json=json.dumps({"text": "顺着接一句"}, ensure_ascii=False),
                            )
                        ],
                        usage=LLMUsage(prompt_tokens=100, cached_tokens=70, completion_tokens=10),
                    )
                return LLMResponse(
                    content="尾部总结",
                    usage=LLMUsage(prompt_tokens=100, cached_tokens=70, completion_tokens=10),
                )
            return LLMResponse(content="summary", usage=LLMUsage())

    actor, adapter, store = _make_actor(
        tmp_path, AntiCollisionLLM(), in_flight_wait_sec=1.0
    )
    adapter.state["inFlightSpeakers"] = [
        {"botId": "other-bot", "displayName": "阿周", "since": 1}
    ]
    adapter.state["latestMessageId"] = "m-original"
    adapter.conversations = [
        {"id": "g1", "type": "group", "title": "深夜茶馆", "members": []}
    ]
    await actor.start()
    try:
        _first_seq, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_group",
                channel_id="g1",
                channel_label="群聊「深夜茶馆」",
                external_msg_id="m-original",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="今天聊聊异步架构吧",
            )
        )
        await asyncio.wait_for(adapter.state_checked.wait(), timeout=2.0)
        # Actor saw another speaker typing and is waiting; triage must not run yet.
        await asyncio.sleep(0.05)
        assert triage_prompts == []
        assert store.get_last_processed_seq() == 0
        teammate_seq, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_group",
                channel_id="g1",
                channel_label="群聊「深夜茶馆」",
                external_msg_id="m-teammate",
                sender_type="bot",
                sender_id="other-bot",
                sender_name="阿周",
                text="队友刚说完的新观点",
            )
        )
        adapter.state["inFlightSpeakers"] = []
        adapter.state["latestMessageId"] = "m-teammate"
        await _wait_until(lambda: store.get_last_processed_seq() >= teammate_seq)
        await asyncio.sleep(0.05)
        combined_triage = [
            text for text in triage_prompts if "队友刚说完的新观点" in text
        ]
        assert len(combined_triage) == 1
        assert "今天聊聊异步架构吧" in combined_triage[0]
        assert phase2_prompts
        assert "队友刚说完的新观点" in phase2_prompts[0]
        assert len(adapter.sent) == 1
        assert adapter.sent[0]["text"] == "顺着接一句"
        # v2.2: autonomous group turns never pre-light the typing ghost.
        assert ("g1", True) not in adapter.typing

        # Feed like_only: direct like without entering Phase 2.
        phase2_before = phase2_count
        feed_seq, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="feed",
                channel_id="public_feed",
                channel_label="动态广场 #post-1",
                external_msg_id="feed_post:post-1",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="晒一张咖啡照片",
                meta={"post_id": "post-1", "event": "feed.post.created"},
            )
        )
        await _wait_until(lambda: store.get_last_processed_seq() >= feed_seq)
        await asyncio.sleep(0.05)
        assert adapter.like_calls == ["post-1"]
        assert phase2_count == phase2_before
        assert store.get_last_processed_seq() >= feed_seq
    finally:
        await actor.stop()
        store.close()


async def test_zero_uuid_send_tool_dedup_fallback(tmp_path: Path) -> None:
    # 1) send_reply via reply_to_index mapping + no duplicate tail text.
    phase2_calls = 0

    class ToolReplyLLM:
        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            json_mode: bool = False,
            model_override: str | None = None,
        ) -> LLMResponse:
            nonlocal phase2_calls
            if tools is None:
                return LLMResponse(content="summary", usage=LLMUsage())
            phase2_calls += 1
            if phase2_calls == 1:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-send",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {"text": "回复正文", "reply_to_index": "2"},
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=100, cached_tokens=80, completion_tokens=10),
                )
            return LLMResponse(
                content="这是不应重复发送的尾部总结",
                usage=LLMUsage(prompt_tokens=120, cached_tokens=90, completion_tokens=10),
            )

    actor, adapter, store = _make_actor(tmp_path, ToolReplyLLM())
    try:
        # send_reply schema has no conversation_id parameter.
        schema = next(
            tool["function"]
            for tool in actor.tool_registry.export_tools()
            if tool["function"]["name"] == "send_reply"
        )
        assert "conversation_id" not in schema["parameters"]["properties"]
        assert schema["parameters"]["required"] == ["text"]
        actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_group",
                channel_id="g1",
                channel_label="群聊「测试」",
                external_msg_id="m-a",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="先随便说一句",
            )
        )
        last_seq, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_group",
                channel_id="g1",
                channel_label="群聊「测试」",
                external_msg_id="m-b",
                sender_type="user",
                sender_id="u2",
                sender_name="阿周",
                text="@小禾 你怎么看",
                was_mentioned=True,
                is_mandatory_reply=True,
            )
        )
        await actor.start()
        await _wait_until(lambda: store.get_last_processed_seq() >= last_seq)
        await asyncio.sleep(0.05)
        assert len(adapter.sent) == 1
        assert adapter.sent[0]["text"] == "回复正文"
        assert adapter.sent[0]["reply_to_id"] == "m-b"
        self_sent = [
            event
            for event in store.list_epoch_events(
                store.get_current_epoch().epoch_id, None
            )
            if event.visibility == "self_sent"
        ]
        assert [event.content for event in self_sent] == ["回复正文"]
    finally:
        await actor.stop()
        store.close()

    # 2) Mandatory CLI/DM bare text fallback + scrubber clean.
    class FallbackLLM:
        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            json_mode: bool = False,
            model_override: str | None = None,
        ) -> LLMResponse:
            if tools is None:
                return LLMResponse(content="summary", usage=LLMUsage())
            return LLMResponse(
                content="<think>内部推理</think>真正的兜底正文",
                usage=LLMUsage(prompt_tokens=10, cached_tokens=5, completion_tokens=2),
            )

    actor2, adapter2, store2 = _make_actor(tmp_path / "fallback", FallbackLLM())
    try:
        seq, _ = actor2.ingest_event(
            InboundEnvelope(
                channel_type="cli",
                channel_id="terminal",
                channel_label="终端 CLI",
                external_msg_id="cli-fallback",
                sender_type="user",
                sender_id="owner",
                sender_name="owner",
                text="在吗",
                is_mandatory_reply=True,
            )
        )
        await actor2.start()
        await _wait_until(lambda: store2.get_last_processed_seq() >= seq)
        await asyncio.sleep(0.05)
        assert len(adapter2.sent) == 1
        assert adapter2.sent[0]["text"] == "真正的兜底正文"
    finally:
        await actor2.stop()
        store2.close()

    # 3) Autonomous group bare text never leaves + audit only.
    class AutonomousBareLLM:
        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            json_mode: bool = False,
            model_override: str | None = None,
        ) -> LLMResponse:
            if json_mode:
                return LLMResponse(
                    content=json.dumps(_triage_speak(), ensure_ascii=False),
                    usage=LLMUsage(prompt_tokens=10, cached_tokens=5, completion_tokens=2),
                )
            if tools is not None:
                return LLMResponse(
                    content="我心里想了想但还是不说了", usage=LLMUsage()
                )
            return LLMResponse(content="summary", usage=LLMUsage())

    actor3, adapter3, store3 = _make_actor(
        tmp_path / "autonomous", AutonomousBareLLM()
    )
    try:
        seq, _ = actor3.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_group",
                channel_id="g1",
                channel_label="群聊「测试」",
                external_msg_id="auto-1",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="大家周末干嘛",
            )
        )
        await actor3.start()
        await _wait_until(lambda: store3.get_last_processed_seq() >= seq)
        await asyncio.sleep(0.05)
        assert adapter3.sent == []
        audits = [
            log
            for log in store3.list_audit_logs(event_type="triage")
            if log.get("detail", {}).get("decision") == "autonomous_bare_text_ignored"
        ]
        assert audits
    finally:
        await actor3.stop()
        store3.close()

    # 4) stay_silent never sends and records triage audit.
    class StaySilentLLM:
        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            json_mode: bool = False,
            model_override: str | None = None,
        ) -> LLMResponse:
            if json_mode:
                return LLMResponse(
                    content=json.dumps(_triage_speak(), ensure_ascii=False),
                    usage=LLMUsage(),
                )
            if tools is not None:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-silent",
                            name="stay_silent",
                            arguments_json=json.dumps(
                                {"reason": "【本轮我不该发言】"}, ensure_ascii=False
                            ),
                        )
                    ],
                    usage=LLMUsage(),
                )
            return LLMResponse(content="summary", usage=LLMUsage())

    actor4, adapter4, store4 = _make_actor(tmp_path / "silent", StaySilentLLM())
    try:
        seq, _ = actor4.ingest_event(
            InboundEnvelope(
                channel_type="clawchat_group",
                channel_id="g1",
                channel_label="群聊「测试」",
                external_msg_id="silent-1",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="今天天气不错",
            )
        )
        await actor4.start()
        await _wait_until(lambda: store4.get_last_processed_seq() >= seq)
        await asyncio.sleep(0.05)
        assert adapter4.sent == []
        audits = store4.list_audit_logs(event_type="triage")
        assert any(
            log.get("detail", {}).get("decision") == "stay_silent" for log in audits
        )
        assert all("【本轮我不该发言】" not in (adapter4.sent or []) for _ in [0])
        events = store4.list_epoch_events(store4.get_current_epoch().epoch_id, None)
        assert not any(event.visibility == "self_sent" for event in events)
    finally:
        await actor4.stop()
        store4.close()

    # 5) Leak sentinel in send_reply is blocked + audited.
    class LeakLLM:
        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            json_mode: bool = False,
            model_override: str | None = None,
        ) -> LLMResponse:
            if tools is None:
                return LLMResponse(content="summary", usage=LLMUsage())
            if any(m.get("role") == "tool" for m in messages):
                return LLMResponse(content="", usage=LLMUsage())
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="call-leak",
                        name="send_reply",
                        arguments_json=json.dumps(
                            {"text": "【本轮我不该发言】"}, ensure_ascii=False
                        ),
                    )
                ],
                usage=LLMUsage(),
            )

    actor5, adapter5, store5 = _make_actor(tmp_path / "leak", LeakLLM())
    try:
        seq, _ = actor5.ingest_event(
            InboundEnvelope(
                channel_type="cli",
                channel_id="terminal",
                channel_label="终端 CLI",
                external_msg_id="leak-1",
                sender_type="user",
                sender_id="owner",
                sender_name="owner",
                text="说点什么",
                is_mandatory_reply=True,
            )
        )
        await actor5.start()
        await _wait_until(lambda: store5.get_last_processed_seq() >= seq)
        await asyncio.sleep(0.05)
        assert adapter5.sent == []
        assert store5.list_audit_logs(event_type="leak_suppressed")
    finally:
        await actor5.stop()
        store5.close()


async def test_filesystem_blocks_skills_directory(tmp_path: Path) -> None:
    class PlainLLM:
        async def complete(self, *args: Any, **kwargs: Any) -> LLMResponse:
            return LLMResponse(content="ok", usage=LLMUsage())

    actor, _adapter, store = _make_actor(tmp_path, PlainLLM())
    try:
        names = actor.tool_registry.list_names()
        assert "run_shell" not in names
        assert "start_background_job" not in names
        assert "update_signature" in names
        assert "web_search" in names
        assert "fetch_url" in names
        assert len(names) == 29
        created = json.loads(
            await actor.tool_registry.execute(
                "write_file",
                {"relative_path": "notes/hello.txt", "content": "workspace hi"},
            )
        )
        assert created["ok"] is True
        assert (actor.workspace.workspace_dir / "notes/hello.txt").read_text(
            encoding="utf-8"
        ) == "workspace hi"
        read_back = json.loads(
            await actor.tool_registry.execute(
                "read_file", {"relative_path": "notes/hello.txt"}
            )
        )
        assert read_back["content"] == "workspace hi"
        listing = json.loads(
            await actor.tool_registry.execute("list_dir", {"relative_path": "."})
        )
        assert "notes" in listing["entries"]

        skill_file = actor.workspace.skills_dir / "evil.txt"
        for tool_name, args in (
            ("write_file", {"relative_path": "../skills/evil.txt", "content": "x"}),
            ("write_file", {"relative_path": "skills/evil.txt", "content": "x"}),
            ("read_file", {"relative_path": "../skills/registry.json"}),
            ("write_file", {"relative_path": "/tmp/evil.txt", "content": "x"}),
        ):
            result = json.loads(await actor.tool_registry.execute(tool_name, args))
            assert result["ok"] is False
        assert not skill_file.exists()
        # Symlink escape must be rejected too.
        escape = actor.workspace.workspace_dir / "escape"
        escape.symlink_to(actor.workspace.skills_dir, target_is_directory=True)
        escaped = json.loads(
            await actor.tool_registry.execute(
                "write_file", {"relative_path": "escape/evil.txt", "content": "x"}
            )
        )
        assert escaped["ok"] is False
        assert not (actor.workspace.skills_dir / "evil.txt").exists()
        escape.unlink()

        # Registry catches individual tool exceptions as JSON strings.
        custom = ToolRegistry(auto_register=False)
        async def boom(args: dict[str, Any], ctx_obj: Any) -> Any:
            raise RuntimeError("kaboom")
        custom.register_tool("boom", boom)
        out = json.loads(await custom.execute("boom", "{}"))
        assert out["ok"] is False
        assert out["error"] == "tool_error"
        assert "kaboom" in out["message"]
        bad_json = json.loads(await custom.execute("boom", "{not-json"))
        assert bad_json["ok"] is False
        missing = json.loads(await custom.execute("missing", "{}"))
        assert missing["error"] == "unknown_tool"
        disabled = json.loads(await actor.tool_registry.execute("run_shell", {"command": "pwd"}))
        assert disabled["ok"] is False
        assert disabled["error"] == "unknown_tool"
    finally:
        await actor.stop()
        store.close()

    # Shell enabled: schema exposed, cwd locked, output capped and timeout works.
    class ShellLLM:
        async def complete(self, *args: Any, **kwargs: Any) -> LLMResponse:
            return LLMResponse(content="ok", usage=LLMUsage())

    shell_actor, _shell_adapter, shell_store = _make_actor(
        tmp_path / "shell",
        ShellLLM(),
        bot_config=_bot_config(id="xiaohe", enable_shell=True),
    )
    try:
        names = shell_actor.tool_registry.list_names()
        assert "run_shell" in names
        pwd = json.loads(
            await shell_actor.tool_registry.execute(
                "run_shell", {"command": "pwd", "timeout_sec": 5}
            )
        )
        assert pwd["ok"] is True
        assert str(shell_actor.workspace.workspace_dir.resolve()) in pwd["stdout"]
        big = json.loads(
            await shell_actor.tool_registry.execute(
                "run_shell",
                {
                    "command": "python3 -c \"print('A' * 20000)\"",
                    "timeout_sec": 5,
                },
            )
        )
        assert big["truncated"] is True
        assert len(big["stdout"].encode("utf-8")) <= 8192
        timeout_result = json.loads(
            await shell_actor.tool_registry.execute(
                "run_shell", {"command": "sleep 3", "timeout_sec": 1}
            )
        )
        assert timeout_result["ok"] is False
        assert timeout_result["error"] == "timeout"
    finally:
        await shell_actor.stop()
        shell_store.close()


def _last_user_content(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict)
            )
    return ""


async def test_actor_initial_epoch_zone_a_is_populated(tmp_path: Path) -> None:
    class CapturingLLM:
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
                }
            )
            if tools is not None:
                return LLMResponse(
                    content="你好，我在。",
                    usage=LLMUsage(prompt_tokens=100, cached_tokens=80, completion_tokens=10),
                )
            if json_mode:
                return LLMResponse(
                    content=json.dumps(_triage_speak(), ensure_ascii=False),
                    usage=LLMUsage(),
                )
            return LLMResponse(content="summary", usage=LLMUsage())

    # Fresh bot: actor init must create Epoch 1 with the complete frozen Zone A.
    llm = CapturingLLM()
    actor, adapter, store = _make_actor(tmp_path / "fresh", llm)
    try:
        epoch = store.get_current_epoch()
        assert epoch is not None
        assert int(epoch.epoch_id) == 1
        zone_a = str(epoch.frozen_zone_a)
        assert zone_a.strip()
        await actor.start()
        seq, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="cli",
                channel_id="terminal",
                channel_label="终端 CLI",
                external_msg_id="first-msg",
                sender_type="user",
                sender_id="owner",
                sender_name="owner",
                text="第一轮你好",
                is_mandatory_reply=True,
            )
        )
        await _wait_until(lambda: store.get_last_processed_seq() >= seq)
        phase2_calls = [
            call
            for call in llm.calls
            if call["tools"] is not None and call["json_mode"] is False
        ]
        assert phase2_calls
        messages = phase2_calls[0]["messages"]
        assert messages[0]["role"] == "system"
        system_prompt = str(messages[0]["content"])
        assert system_prompt.strip()
        for marker in (
            "[CORE RULES]",
            "[AGENT]",
            "[SOUL]",
            "[MEMORY SNAPSHOT]",
            "[USER PROFILE]",
            "[SKILLS INDEX]",
        ):
            assert marker in system_prompt
        assert "小禾" in system_prompt
        assert "喜欢折腾代码和咖啡" in system_prompt
        assert adapter.sent and adapter.sent[0]["text"] == "你好，我在。"
    finally:
        await actor.stop()
        store.close()

    # Legacy empty Epoch 1 (created lazily by append_event) gets backfilled.
    bot = _bot_config(bio="喜欢折腾代码和咖啡")
    workspace = BotWorkspace.from_bot_config(tmp_path / "legacy" / "bots", bot)
    legacy_store = SessionStore(workspace.root)
    try:
        legacy_store.append_event(
            channel_type="cli",
            channel_id="terminal",
            channel_label="终端 CLI",
            role="user",
            sender_type="user",
            sender_id="owner",
            sender_name="owner",
            content="旧事件",
        )
        empty_epoch = legacy_store.get_current_epoch()
        assert empty_epoch is not None
        assert empty_epoch.frozen_zone_a == ""
        legacy_llm = CapturingLLM()
        legacy_actor = BotActor(
            bot_config=bot,
            workspace=workspace,
            store=legacy_store,
            skill_manager=SkillManager(
                workspace, policy=SkillsPolicyConfig(), store=legacy_store
            ),
            llm_client=legacy_llm,
            adapters={"cli": RecordingAdapter()},
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
        )
        backfilled = legacy_store.get_current_epoch()
        assert backfilled is not None
        assert "[AGENT]" in backfilled.frozen_zone_a
        assert "[SOUL]" in backfilled.frozen_zone_a
        assert "小禾" in backfilled.frozen_zone_a
        assert legacy_store.update_epoch_zone_a_if_empty(1, "should-not-overwrite") is False
        assert legacy_actor.get_status()["epochId"] == 1
        await legacy_actor.stop()
    finally:
        legacy_store.close()


async def test_actor_increments_turns_for_skill_write_quota(
    tmp_path: Path,
) -> None:
    class SkillWriteLLM:
        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            json_mode: bool = False,
            model_override: str | None = None,
        ) -> LLMResponse:
            if tools is None:
                return LLMResponse(content="summary", usage=LLMUsage())
            last_content = _last_user_content(messages)
            last_role = messages[-1].get("role") if messages else None
            if last_role == "tool":
                return LLMResponse(content="本轮完成", usage=LLMUsage())
            if "第1轮创建技能" in last_content:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-create-1",
                            name="upsert_skill",
                            arguments_json=json.dumps(
                                {
                                    "action": "create",
                                    "slug": "actor-skill",
                                    "title": "Actor 技能写入流程",
                                    "summary": "通过 Actor 创建技能并验证轮次写入配额的固定流程",
                                    "tags": ["actor", "skill"],
                                    "triggers": ["验证技能写入配额"],
                                    "non_triggers": ["普通聊天"],
                                    "body": "第一版正文内容",
                                    "user_requested": True,
                                },
                                ensure_ascii=False,
                            ),
                        ),
                        LLMToolCall(
                            id="call-create-2",
                            name="upsert_skill",
                            arguments_json=json.dumps(
                                {
                                    "action": "create",
                                    "slug": "second-skill",
                                    "title": "同轮第二个技能",
                                    "summary": "同一轮内第二次技能写入应被单轮写限流直接拦截",
                                    "tags": ["second", "skill"],
                                    "triggers": ["验证单轮写限流"],
                                    "non_triggers": ["普通聊天"],
                                    "body": "正文",
                                    "user_requested": True,
                                },
                                ensure_ascii=False,
                            ),
                        ),
                    ],
                    usage=LLMUsage(prompt_tokens=100, cached_tokens=80, completion_tokens=10),
                )
            if "第2轮更新技能" in last_content:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-update-1",
                            name="upsert_skill",
                            arguments_json=json.dumps(
                                {
                                    "action": "update",
                                    "slug": "actor-skill",
                                    "title": "Actor 技能写入流程",
                                    "summary": "通过 Actor 创建技能并验证轮次写入配额的固定流程",
                                    "tags": ["actor", "skill"],
                                    "triggers": ["验证技能写入配额"],
                                    "non_triggers": ["普通聊天"],
                                    "body": "第二版正文内容",
                                    "user_requested": True,
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=100, cached_tokens=80, completion_tokens=10),
                )
            return LLMResponse(content="", usage=LLMUsage())

    actor, _adapter, store = _make_actor(tmp_path, SkillWriteLLM())
    await actor.start()
    try:
        first = await actor.run_cli_turn("第1轮创建技能", "owner")
        assert "本轮完成" in first["reply"]
        assert store.get_state("total_turns") == "1"
        events = store.fetch_unprocessed(0)
        tool_results = [
            json.loads(event.content)
            for event in events
            if event.role == "tool" and event.tool_name == "upsert_skill"
        ]
        assert len(tool_results) == 2
        assert tool_results[0]["status"] == "created"
        assert tool_results[0]["version"] == 1
        assert tool_results[1]["status"] == "rejected"
        assert tool_results[1]["reason"] == "rate_limited"
        assert [skill["slug"] for skill in actor.skill_manager.list_skills()] == [
            "actor-skill"
        ]

        second = await actor.run_cli_turn("第2轮更新技能", "owner")
        assert "本轮完成" in second["reply"]
        assert store.get_state("total_turns") == "2"
        events = store.fetch_unprocessed(0)
        update_results = [
            json.loads(event.content)
            for event in events
            if event.role == "tool" and event.tool_name == "upsert_skill"
        ]
        assert len(update_results) == 3
        assert update_results[-1]["status"] == "updated"
        assert update_results[-1]["version"] == 2
        skills = actor.skill_manager.list_skills()
        assert len(skills) == 1
        assert skills[0]["version"] == 2
    finally:
        await actor.stop()
        store.close()


async def test_message_deleted_purges_context_and_never_triggers_reply(
    tmp_path: Path,
) -> None:
    class CountingLLM:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def complete(self, *args: Any, **kwargs: Any) -> LLMResponse:
            self.calls.append({"args": args, "kwargs": kwargs})
            return LLMResponse(content="不应该被调用", usage=LLMUsage())

    llm = CountingLLM()
    actor, adapter, store = _make_actor(tmp_path, llm)
    publisher = ClawChatAdapter(
        bot_config=actor.bot_config,
        chat_server_url="http://unused.invalid",
        actor=actor,
    )
    try:
        store.create_epoch("TEST ZONE A", "", 0)
        now_ms = 1_800_000_000_000
        store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-1",
            channel_label="私聊「王同学」",
            role="user",
            sender_type="user",
            sender_id="u1",
            sender_name="王同学",
            content="这条消息后来撤回了",
            external_msg_id="msg-del-1",
            ts=now_ms,
        )
        store.append_event(
            channel_type="clawchat_dm",
            channel_id="dm-1",
            channel_label="私聊「王同学」",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="准备回复的内容",
            ts=now_ms + 20,
        )
        publisher._conversation_types["dm-1"] = "clawchat_dm"
        publisher._conversation_labels["dm-1"] = "私聊「王同学」"
        await publisher._handle_message_deleted(
            {"conversationId": "dm-1", "messageId": "msg-del-1"}
        )
        events = store.fetch_unprocessed(0)
        assert events == []
        assert not any(
            event.content == "[消息已撤回]" for event in events
        )
        purged_logs = store.list_audit_logs(event_type="message_purged")
        assert purged_logs
        detail = purged_logs[-1]["detail"]
        assert detail["message_id"] == "msg-del-1"
        assert detail["events_deleted"] >= 2
        assert llm.calls == []
        assert adapter.sent == []
        assert not any(
            log.get("detail", {}).get("decision") == "autonomous_bare_text_ignored"
            for log in store.list_audit_logs(event_type="triage")
        )
    finally:
        await publisher.stop()
        await actor.stop()
        store.close()


async def test_feed_tools_update_turn_sent_count(tmp_path: Path) -> None:
    class FeedReplyLLM:
        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            json_mode: bool = False,
            model_override: str | None = None,
        ) -> LLMResponse:
            if json_mode:
                return LLMResponse(
                    content=json.dumps(_triage_speak(), ensure_ascii=False),
                    usage=LLMUsage(),
                )
            if tools is not None:
                if messages and messages[-1].get("role") == "tool":
                    return LLMResponse(content="", usage=LLMUsage())
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-feed-reply",
                            name="reply_feed_post",
                            arguments_json=json.dumps(
                                {"post_id": "post-1", "content": "这杯拉花真不错"},
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=LLMUsage(prompt_tokens=100, cached_tokens=70, completion_tokens=10),
                )
            return LLMResponse(content="summary", usage=LLMUsage())

    actor, adapter, store = _make_actor(tmp_path, FeedReplyLLM())
    try:
        seq, _ = actor.ingest_event(
            InboundEnvelope(
                channel_type="feed",
                channel_id="public_feed",
                channel_label="动态广场 #post-1",
                external_msg_id="feed_post:post-1",
                sender_type="user",
                sender_id="u1",
                sender_name="王同学",
                text="今天手冲拉花成功了",
                meta={"post_id": "post-1", "event": "feed.post.created"},
            )
        )
        batch = store.fetch_unprocessed(0)
        outcome = await actor._handle_group(
            ("feed", "public_feed"), batch, set(), set()
        )
        ctx = actor.current_turn_context
        assert ctx is not None
        assert outcome["status"] == "spoke"
        assert outcome["sent_count"] == 1
        assert ctx.sent_count == 1
        assert ctx.last_sent_text == "这杯拉花真不错"
        assert len(adapter.reply_calls) == 1
        assert adapter.reply_calls[0]["post_id"] == "post-1"
        audits = store.list_audit_logs(event_type="triage")
        assert not any(
            log.get("detail", {}).get("decision")
            == "autonomous_bare_text_ignored"
            for log in audits
        )
        assert store.get_last_processed_seq() < seq  # watermark advances in loop
        assert store.get_current_epoch() is not None
        assert store.get_current_epoch().frozen_zone_a.strip()

        like_ctx = TurnContext(
            channel_type="feed",
            channel_id="public_feed",
            channel_label="动态广场",
            mandatory_reply=False,
        )
        like_result = json.loads(
            await actor.tool_registry.execute(
                "like_feed_post", {"post_id": "post-2"}, like_ctx
            )
        )
        assert like_result["ok"] is True
        assert like_ctx.sent_count == 1
        assert like_ctx.last_sent_text == "[liked:post-2]"

        post_ctx = TurnContext(
            channel_type="feed",
            channel_id="public_feed",
            channel_label="动态广场",
            mandatory_reply=False,
        )
        post_result = json.loads(
            await actor.tool_registry.execute(
                "create_feed_post",
                {"content": "新动态正文"},
                post_ctx,
            )
        )
        assert post_result["ok"] is True
        assert post_ctx.sent_count == 1
        assert post_ctx.last_sent_text == "新动态正文"
    finally:
        await actor.stop()
        store.close()
