from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from agent_runtime.actor import BotActor
from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.channels.base import ChannelAdapter, CLIChannelAdapter
from agent_runtime.channels.catchat_adapter import CatChatAdapter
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
from agent_runtime.slash_commands import (
    SlashCommandEngine,
    build_slash_commands_catalog,
)
from agent_runtime.tool_registry import TOOL_SCHEMAS, ToolRegistry, TurnContext
from agent_runtime.tools.chat_tools import ChatTools


def _bot(**overrides: Any) -> BotConfig:
    payload: dict[str, Any] = {
        "id": "xiaohe",
        "display_name": "小禾",
        "account_id": "xiaohe",
        "bio": "喜欢折腾代码和咖啡",
        "timezone": "Asia/Shanghai",
        "heartbeat": HeartbeatConfig(enabled=False),
    }
    payload.update(overrides)
    return BotConfig(**payload)


class _CardAdapter(ChannelAdapter):
    def __init__(self) -> None:
        self.cards: list[dict[str, Any]] = []
        self.status_calls: list[tuple[str, str]] = []
        self.sent: list[dict[str, Any]] = []
        self.typing: list[tuple[str, bool]] = []
        self.status_emoji = ""
        self.status_text = ""
        self.status_updated_at = None

    async def start(self) -> None:
        return

    async def stop(self) -> None:
        return

    async def send_text(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        del args, kwargs
        return {"ok": True, "id": "text-1"}

    async def send_card(
        self,
        channel_id: str,
        card: dict[str, Any],
        text: str = "",
        reply_to_id: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        del kwargs
        self.cards.append(
            {
                "channel_id": channel_id,
                "card": card,
                "text": text,
                "reply_to_id": reply_to_id,
                "client_nonce": client_nonce,
                "is_autonomous": is_autonomous,
            }
        )
        return {
            "ok": True,
            "id": f"card-{len(self.cards)}",
            "message": {"id": f"card-{len(self.cards)}"},
        }

    async def update_status(
        self, emoji: str, text: str
    ) -> dict[str, Any]:
        self.status_calls.append((emoji, text))
        self.status_emoji = emoji
        self.status_text = text
        self.status_updated_at = 123 if text else None
        return {
            "ok": True,
            "statusEmoji": emoji,
            "statusText": text,
            "statusUpdatedAt": self.status_updated_at,
            "bot": {
                "statusEmoji": emoji,
                "statusText": text,
                "statusUpdatedAt": self.status_updated_at,
            },
        }

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        self.typing.append((channel_id, is_typing))

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        del channel_id
        return {
            "conversationId": "c1",
            "latestMessageId": None,
            "latestMessageAt": None,
            "botsSinceLastUser": 0,
            "inFlightSpeakers": [],
        }


class _UnsupportedStatusAdapter(CLIChannelAdapter):
    pass


async def test_send_card_validation_scrub_guard_and_self_sent(
    tmp_path: Path,
) -> None:
    bot = _bot()
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    adapter = _CardAdapter()
    try:
        ctx = TurnContext(
            channel_type="catchat_group",
            channel_id="g1",
            channel_label="群聊「测试」",
            mandatory_reply=True,
            batch_index_to_msg_id={1: "msg-1"},
        )
        tools = ChatTools(
            workspace=workspace,
            store=store,
            bot_config=bot,
            adapters={"catchat": adapter},
        )
        poll = await tools.send_card(
            "poll",
            "周末去哪吃",
            ctx,
            description="选一个吧",
            options=["拉面", {"id": "hotpot", "label": "火锅"}],
            multi_select=True,
            reply_to_index=1,
        )
        assert poll["ok"] is True
        assert poll["card_type"] == "poll"
        assert poll["summary"] == "[投票] 周末去哪吃"
        assert poll["reply_to_id"] == "msg-1"
        assert poll["card"]["multiSelect"] is True
        assert poll["card"]["options"] == [
            {"id": "opt_1", "label": "拉面"},
            {"id": "hotpot", "label": "火锅"},
        ]
        assert ctx.sent_count == 1
        assert ctx.last_sent_text == "[投票] 周末去哪吃"
        sent_card = adapter.cards[-1]
        assert sent_card["text"] == "[投票] 周末去哪吃"
        assert sent_card["reply_to_id"] == "msg-1"
        assert sent_card["client_nonce"]
        assert sent_card["is_autonomous"] is False
        self_sent = [
            event
            for event in store.fetch_unprocessed(0)
            if event.visibility == "self_sent"
        ]
        assert len(self_sent) == 1
        assert self_sent[0].content == "[投票] 周末去哪吃"
        assert self_sent[0].meta["message_type"] == "card"
        assert self_sent[0].meta["card_type"] == "poll"

        checklist = await tools.send_card(
            "checklist",
            "出发清单",
            ctx,
            items=["身份证", {"text": "充电宝", "checked": True}],
            description="别忘带",
        )
        assert checklist["ok"] is True
        assert checklist["card"]["items"] == [
            {"id": "item_1", "text": "身份证", "checked": False},
            {"id": "item_2", "text": "充电宝", "checked": True},
        ]
        assert ctx.sent_count == 2
        comparison = await tools.send_card(
            "comparison",
            "方案对比",
            ctx,
            description="通勤和价格",
            columns=[
                {
                    "name": "方案 A",
                    "badge": "性价比高",
                    "highlights": ["离地铁近", "人均 80"],
                    "pros": "不排队",
                    "cons": "环境一般",
                },
                {"name": "方案 B", "highlights": ["安静"]},
            ],
        )
        assert comparison["ok"] is True
        assert comparison["card"]["subtitle"] == "通勤和价格"
        assert comparison["card"]["columns"][0]["name"] == "方案 A"
        assert ctx.sent_count == 3

        # Invalid templates/counts never increment sent_count or call adapter.
        calls_before = len(adapter.cards)
        for kwargs in (
            {"card_type": "unknown", "title": "x"},
            {"card_type": "poll", "title": "x", "options": ["a"]},
            {
                "card_type": "poll",
                "title": "x",
                "options": ["a", "b", "c", "d", "e", "f", "g"],
            },
            {"card_type": "checklist", "title": "x", "items": ["a"]},
            {"card_type": "comparison", "title": "x", "columns": [{"name": "A"}]},
            {"card_type": "poll", "title": "", "options": ["a", "b"]},
        ):
            result = await tools.send_card(ctx=ctx, **kwargs)
            assert result["ok"] is False
        assert len(adapter.cards) == calls_before
        assert ctx.sent_count == 3

        # All text fields pass think_scrubber, including nested card fields.
        leak = await tools.send_card(
            "poll",
            "正常标题",
            ctx,
            options=["正常", "【本轮我不该发言】"],
        )
        assert leak["ok"] is False
        assert leak["error"] == "leak_suppressed"
        assert leak["field"] == "options[1].label"
        assert store.list_audit_logs(event_type="leak_suppressed")
        cleaned = await tools.send_card(
            "poll",
            "思考🤔<think>secret</think>最终标题",
            ctx,
            options=["A", "B"],
        )
        assert cleaned["ok"] is True
        assert "secret" not in cleaned["title"]
        assert cleaned["stripped_think"] is True

        # Non-mandatory group freshness checker blocks stale card sends.
        async def stale(_ctx: Any, _text: str) -> bool:
            return False

        stale_ctx = TurnContext(
            channel_type="catchat_group",
            channel_id="g1",
            channel_label="群聊",
            mandatory_reply=False,
            freshness_checker=stale,
        )
        stale_result = await tools.send_card(
            "poll", "还发吗", stale_ctx, options=["A", "B"]
        )
        assert stale_result["ok"] is False
        assert stale_result["error"] == "stale_context"

        # CLI returns a local summary receipt instead of crashing.
        cli = CLIChannelAdapter()
        cli_result = await cli.send_card(
            "terminal",
            {
                "cardType": "poll",
                "title": "终端投票",
                "options": [{"id": "o1", "label": "A"}],
            },
        )
        assert cli_result["ok"] is True
        assert cli_result["local"] is True
        assert "投票" in cli_result["text"]

        registry = ToolRegistry(
            workspace=workspace,
            store=store,
            bot_config=bot,
            llm_client=None,
            adapters={"catchat": adapter},
        )
        assert "send_card" in registry.list_names()
        assert "update_status" in registry.list_names()
        assert "Default-No" in TOOL_SCHEMAS["send_card"][0]
        assert "Default-No" in TOOL_SCHEMAS["update_status"][0]
    finally:
        store.close()


async def test_catchat_adapter_send_card_retry_breaker_and_passive_events(
    tmp_path: Path,
) -> None:
    bot = _bot(bot_token="secret-token")
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    emitted_envelopes: list[Any] = []

    def _sink(envelope: Any) -> tuple[int, bool]:
        emitted_envelopes.append(envelope)
        return len(emitted_envelopes), True

    actor = SimpleNamespace(
        store=store,
        workspace=workspace,
        bot_config=bot,
        display_name="小禾",
        ingest_event=_sink,
    )
    try:
        message_requests: list[httpx.Request] = []
        fail_first = True

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal fail_first
            message_requests.append(request)
            if request.url.path.endswith("/messages"):
                if fail_first:
                    fail_first = False
                    return httpx.Response(
                        500, json={"error": {"code": "INTERNAL"}}
                    )
                return httpx.Response(
                    201, json={"message": {"id": "card-msg-1"}}
                )
            return httpx.Response(404)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            adapter = CatChatAdapter(
                bot_config=bot,
                chat_server_url="http://gateway.test",
                actor=actor,
                http_client=client,
                retry_attempts=2,
                retry_base_delay=0.0,
            )
            card = {
                "cardType": "poll",
                "title": "周末去哪吃",
                "options": [
                    {"id": "o1", "label": "拉面"},
                    {"id": "o2", "label": "火锅"},
                ],
            }
            result = await adapter.send_card(
                "conv-1",
                card,
                text="[投票] 周末去哪吃",
                reply_to_id="m-1",
                client_nonce="nonce-card",
                is_autonomous=False,
            )
            assert result["ok"] is True
            assert result["id"] == "card-msg-1"
            assert len(message_requests) == 2
            bodies = [
                json.loads(req.content.decode("utf-8"))
                for req in message_requests
            ]
            assert bodies[0]["type"] == "card"
            assert bodies[0]["card"] == card
            assert bodies[0]["text"] == "[投票] 周末去哪吃"
            assert bodies[0]["replyToId"] == "m-1"
            assert bodies[0]["isAutonomous"] is False
            # Retry reuses the exact same idempotent nonce.
            assert bodies[0]["clientNonce"] == "nonce-card"
            assert bodies[1]["clientNonce"] == "nonce-card"

        breaker_requests = 0

        def breaker_handler(request: httpx.Request) -> httpx.Response:
            nonlocal breaker_requests
            breaker_requests += 1
            return httpx.Response(
                429,
                json={
                    "error": {
                        "code": "EMERGENCY_BREAKER",
                        "message": "熔断",
                    }
                },
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(breaker_handler)
        ) as client:
            breaker_adapter = CatChatAdapter(
                bot_config=bot,
                chat_server_url="http://gateway.test",
                actor=actor,
                http_client=client,
                retry_attempts=3,
                retry_base_delay=0.0,
            )
            blocked = await breaker_adapter.send_card(
                "conv-1", {"cardType": "poll", "title": "x"}, client_nonce="n-b"
            )
            assert blocked["ok"] is False
            assert blocked["error"] == "EMERGENCY_BREAKER"
            assert breaker_requests == 1

        # message.card.updated -> passive readable summary event.
        captured: list[Any] = []
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            sock_adapter = CatChatAdapter(
                bot_config=bot,
                chat_server_url="http://gateway.test",
                actor=actor,
                http_client=client,
                retry_attempts=0,
                retry_base_delay=0.0,
            )
            sock_adapter._on_event = lambda envelope: captured.append(envelope)
            actor.ingest_event = lambda envelope: (
                captured.append(envelope) or (len(captured), True)
            )
            sock_adapter._conversation_types["conv-1"] = "catchat_group"
            sock_adapter._conversation_labels["conv-1"] = "群聊「测试」"
            await sock_adapter._handle_raw(
                json.dumps(
                    {
                        "type": "message.card.updated",
                        "conversationId": "conv-1",
                        "messageId": "card-msg-1",
                        "actor": {
                            "type": "user",
                            "id": "u1",
                            "displayName": "王同学",
                        },
                        "card": {
                            "cardType": "poll",
                            "title": "周末去哪吃",
                            "options": [
                                {"id": "o1", "label": "拉面"},
                                {"id": "o2", "label": "火锅"},
                            ],
                            "state": {
                                "totalVoters": 2,
                                "counts": {"o1": 2, "o2": 1},
                            },
                        },
                        "updatedAt": 1700000000000,
                    },
                    ensure_ascii=False,
                )
            )
            assert len(captured) == 1
            envelope = captured[0]
            assert envelope.meta["passive_only"] is True
            assert envelope.meta["event"] == "message.card.updated"
            assert "王同学" in envelope.text
            assert "周末去哪吃" in envelope.text
            assert "拉面 2 票" in envelope.text
            assert "火锅 1 票" in envelope.text
            assert "共 2 人投票" in envelope.text
            assert envelope.was_mentioned is False
            assert envelope.is_mandatory_reply is False

            await sock_adapter._handle_raw(
                json.dumps(
                    {
                        "type": "message.card.updated",
                        "conversationId": "conv-1",
                        "messageId": "card-msg-2",
                        "actor": {
                            "type": "user",
                            "id": "u2",
                            "displayName": "阿周",
                        },
                        "card": {
                            "cardType": "checklist",
                            "title": "出发清单",
                            "items": [
                                {
                                    "id": "i1",
                                    "text": "身份证",
                                    "checked": True,
                                },
                                {
                                    "id": "i2",
                                    "text": "充电宝",
                                    "checked": False,
                                },
                            ],
                            "state": {"checkedIds": ["i1"]},
                        },
                        "updatedAt": 1700000001000,
                    },
                    ensure_ascii=False,
                )
            )
            checklist_env = captured[-1]
            assert checklist_env.meta["passive_only"] is True
            assert "身份证" in checklist_env.text
            assert "阿周" in checklist_env.text

            # statusSource == "bot" syncs memory silently with zero Zone C delta.
            deltas_before = list(store.get_zone_c_deltas())
            await sock_adapter._handle_bot_updated(
                {
                    "type": "bot.updated",
                    "statusSource": "bot",
                    "bot": {
                        "displayName": "小禾",
                        "bio": "喜欢折腾代码和咖啡",
                        "statusEmoji": "☕",
                        "statusText": "手冲咖啡中",
                        "statusUpdatedAt": 1700000002000,
                    },
                }
            )
            assert sock_adapter.status_emoji == "☕"
            assert sock_adapter.status_text == "手冲咖啡中"
            assert sock_adapter.status_updated_at == 1700000002000
            assert list(store.get_zone_c_deltas()) == deltas_before

            # Feed post/reply wasMentioned is propagated.
            await sock_adapter._handle_raw(
                json.dumps(
                    {
                        "type": "feed.post.created",
                        "post": {
                            "id": "post-1",
                            "authorType": "user",
                            "author": {
                                "id": "u1",
                                "displayName": "王同学",
                            },
                            "content": "周末一起去 @小禾",
                            "tags": [],
                        },
                        "wasMentioned": True,
                    },
                    ensure_ascii=False,
                )
            )
            post_env = captured[-1]
            assert post_env.channel_type == "feed"
            assert post_env.was_mentioned is True
            assert post_env.meta["was_mentioned"] is True
            assert post_env.meta["wasMentioned"] is True

            await sock_adapter._handle_raw(
                json.dumps(
                    {
                        "type": "feed.reply.created",
                        "post": {"id": "post-1"},
                        "reply": {
                            "id": "reply-1",
                            "authorType": "user",
                            "author": {
                                "id": "u1",
                                "displayName": "王同学",
                            },
                            "content": "补充 @小禾",
                        },
                        "wasMentioned": True,
                    },
                    ensure_ascii=False,
                )
            )
            reply_env = captured[-1]
            assert reply_env.meta["event"] == "feed.reply.created"
            assert reply_env.meta["was_mentioned"] is True
            assert reply_env.meta["reply_id"] == "reply-1"

            await sock_adapter._handle_raw(
                json.dumps(
                    {
                        "type": "feed.post.created",
                        "post": {
                            "id": "post-2",
                            "authorType": "user",
                            "author": {"id": "u1", "displayName": "王同学"},
                            "content": "普通动态",
                            "tags": [],
                        },
                        "wasMentioned": False,
                    },
                    ensure_ascii=False,
                )
            )
            normal_env = captured[-1]
            assert normal_env.was_mentioned is False
            assert normal_env.meta["was_mentioned"] is False
    finally:
        store.close()


async def test_update_status_tool_cooldown_clear_leak_and_adapter_skip(
    tmp_path: Path,
) -> None:
    bot = _bot()
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    cli = _UnsupportedStatusAdapter()
    capable = _CardAdapter()
    try:
        ctx = TurnContext(
            channel_type="cli",
            channel_id="terminal",
            channel_label="终端 CLI",
            mandatory_reply=True,
        )
        tools = ChatTools(
            workspace=workspace,
            store=store,
            bot_config=bot,
            adapters={"cli": cli, "catchat": capable},
        )
        # CLI inherits base NotImplementedError; ChatTools skips to CatChat.
        first = await tools.update_status(
            "☕🎧💻🌙extra", "手冲\n咖啡中" + "很长" * 20, ctx
        )
        assert first["ok"] is True
        assert capable.status_calls
        assert capable.status_calls[-1][1].startswith("手冲 咖啡中")
        assert "\n" not in capable.status_calls[-1][1]
        assert len(first["emoji"]) <= 4
        assert len(first["emoji"].encode("utf-8")) <= 8
        assert len(first["text"]) == 16
        assert first["text"] == capable.status_calls[-1][1]
        assert store.get_state("last_status_update_ts")
        audits = store.list_audit_logs(event_type="status_op")
        assert audits
        assert audits[-1]["detail"]["ok"] is True

        # Secondary status change within 15 minutes returns structured cooldown.
        calls_before = len(capable.status_calls)
        blocked = await tools.update_status("🌙", "深夜写代码", ctx)
        assert blocked["ok"] is False
        assert blocked["error"] == "status_cooldown"
        assert blocked["retryAfterSeconds"] > 0
        assert len(capable.status_calls) == calls_before
        audits = store.list_audit_logs(event_type="status_op")
        assert any(
            item["detail"].get("error") == "status_cooldown"
            for item in audits
        )

        # Clearing bypasses cooldown and resets status fields.
        cleared = await tools.update_status("", "", ctx)
        assert cleared["ok"] is True
        assert cleared["cleared"] is True
        assert cleared["statusEmoji"] == ""
        assert cleared["statusText"] == ""
        assert cleared["statusUpdatedAt"] is None
        assert capable.status_calls[-1] == ("", "")

        # Simulate an expired 15-minute cooldown.
        store.set_state(
            "last_status_update_ts", str(int(time.time() * 1000) - 16 * 60 * 1000)
        )
        allowed = await tools.update_status("☕", "重新开始", ctx)
        assert allowed["ok"] is True
        assert allowed["text"] == "重新开始"

        # Leak sentinel is suppressed and audited, no adapter call.
        calls_before = len(capable.status_calls)
        leak = await tools.update_status("☕", "【本轮我不该发言】", ctx)
        assert leak["ok"] is False
        assert leak["error"] == "leak_suppressed"
        assert len(capable.status_calls) == calls_before
        assert store.list_audit_logs(event_type="leak_suppressed")

        # Only an unsupported adapter yields a structured unsupported error.
        only_cli = ChatTools(
            workspace=workspace,
            store=store,
            bot_config=bot,
            adapters={"cli": cli},
        )
        unsupported = await only_cli.update_status("", "", ctx)
        assert unsupported["ok"] is False
        assert unsupported["error"] == "status_unsupported"

        # CatChatAdapter PUT payload + local memory.
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "bot": {
                        "id": "bot-1",
                        "displayName": "小禾",
                        "bio": "简介",
                        "statusEmoji": body["statusEmoji"],
                        "statusText": body["statusText"],
                        "statusUpdatedAt": (
                            1700000000000 if body["statusText"] else None
                        ),
                    }
                },
            )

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
            updated = await adapter.update_status("☕", "手冲咖啡中")
            assert updated["ok"] is True
            assert updated["statusEmoji"] == "☕"
            assert updated["statusText"] == "手冲咖啡中"
            assert adapter.status_emoji == "☕"
            assert adapter.status_text == "手冲咖啡中"
            assert requests[-1].method == "PUT"
            assert requests[-1].url.path == "/internal/bots/status"
            assert json.loads(requests[-1].content.decode("utf-8")) == {
                "statusEmoji": "☕",
                "statusText": "手冲咖啡中",
            }
            cleared_adapter = await adapter.update_status("", "")
            assert cleared_adapter["ok"] is True
            assert cleared_adapter["statusUpdatedAt"] is None
            assert adapter.status_updated_at is None
    finally:
        store.close()


class _FeedAdapter(ChannelAdapter):
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.reply_calls: list[dict[str, Any]] = []
        self.like_calls: list[str] = []
        self.typing: list[tuple[str, bool]] = []

    async def start(self) -> None:
        return

    async def stop(self) -> None:
        return

    async def send_text(
        self, channel_id: str, text: str, **kwargs: Any
    ) -> dict[str, Any]:
        self.sent.append({"channel_id": channel_id, "text": text, **kwargs})
        return {"ok": True, "id": f"sent-{len(self.sent)}"}

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        self.typing.append((channel_id, is_typing))

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        del channel_id
        return {
            "conversationId": "public_feed",
            "latestMessageId": None,
            "latestMessageAt": None,
            "botsSinceLastUser": 0,
            "inFlightSpeakers": [],
        }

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
        return {
            "ok": True,
            "reply": {"id": f"reply-{len(self.reply_calls)}"},
        }

    async def like_feed_post(self, post_id: str) -> dict[str, Any]:
        self.like_calls.append(post_id)
        return {"ok": True, "postId": post_id}

    async def create_feed_post(
        self,
        content: str,
        tags: list[str] | None = None,
        image_path: str | None = None,
    ) -> dict[str, Any]:
        del tags, image_path
        return {"ok": True, "post": {"id": "post-new", "content": content}}


class _FeedLLM:
    def __init__(self, *, triage_payload: dict[str, Any] | None = None) -> None:
        self.triage_payload = triage_payload or {
            "interest_score": 90,
            "relevance_score": 90,
            "social_fit": "good_addition",
            "action": "speak",
            "reason": "适合回应",
        }
        self.triage_calls = 0
        self.phase2_calls: list[list[dict[str, Any]]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        del model_override
        if json_mode:
            self.triage_calls += 1
            return LLMResponse(
                content=json.dumps(self.triage_payload, ensure_ascii=False),
                usage=LLMUsage(),
            )
        if tools is not None:
            self.phase2_calls.append(messages)
            if messages and messages[-1].get("role") == "tool":
                return LLMResponse(content="", usage=LLMUsage())
            text = json.dumps(messages, ensure_ascii=False)
            if "post-mention" in text or "post-comment" in text:
                post_id = (
                    "post-mention" if "post-mention" in text else "post-comment"
                )
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="reply-call",
                            name="reply_feed_post",
                            arguments_json=json.dumps(
                                {
                                    "post_id": post_id,
                                    "content": "被点名啦，来啦",
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=LLMUsage(),
                )
            return LLMResponse(content="", usage=LLMUsage())
        return LLMResponse(content="summary", usage=LLMUsage())


def _make_feed_actor(
    tmp_path: Path,
    llm: Any,
    *,
    feed_delay: float = 0.0,
) -> tuple[BotActor, _FeedAdapter, SessionStore]:
    bot = _bot()
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    skill_manager = SkillManager(
        workspace, policy=SkillsPolicyConfig(), store=store
    )
    adapter = _FeedAdapter()
    actor = BotActor(
        bot_config=bot,
        workspace=workspace,
        store=store,
        skill_manager=skill_manager,
        llm_client=llm,
        adapters={
            "feed": adapter,
            "catchat": adapter,
            "clawchat": adapter,
        },
        read_delay_range=(0.0, 0.0),
        in_flight_wait_sec=0.0,
        feed_read_delay_range=(feed_delay, feed_delay),
    )
    return actor, adapter, store


async def test_feed_mention_bypasses_triage_with_delay_and_comment_floor(
    tmp_path: Path,
) -> None:
    llm = _FeedLLM()
    actor, adapter, store = _make_feed_actor(
        tmp_path / "post", llm, feed_delay=0.05
    )
    try:
        actor.ingest_event(
            {
                "channel_type": "feed",
                "channel_id": "public_feed",
                "channel_label": "动态广场 #post-mention",
                "external_msg_id": "feed_post:post-mention",
                "sender_type": "user",
                "sender_id": "u1",
                "sender_name": "王同学",
                "text": "周末一起玩 @小禾",
                "meta": {
                    "post_id": "post-mention",
                    "event": "feed.post.created",
                    "was_mentioned": True,
                },
            }
        )
        batch = store.fetch_unprocessed(0)
        started = time.monotonic()
        outcome = await actor._handle_group(
            ("feed", "public_feed"), batch, set(), set()
        )
        elapsed = time.monotonic() - started
        assert elapsed >= 0.04
        assert outcome["status"] == "spoke"
        assert llm.triage_calls == 0
        assert llm.phase2_calls
        prompt_text = json.dumps(
            llm.phase2_calls[0], ensure_ascii=False
        )
        assert "有人在动态广场 `@` 了你，自然回应一下" in prompt_text
        assert adapter.reply_calls == [
            {
                "post_id": "post-mention",
                "content": "被点名啦，来啦",
                "parent_reply_id": None,
            }
        ]
        assert actor.current_turn_context is not None
        assert actor.current_turn_context.mandatory_reply is True
        assert (
            actor.current_turn_context.social_context.get(
                "feed_mentioned"
            )
            is True
        )
    finally:
        store.close()

    # Mentioned comment keeps auto nested-reply behavior and natural delay.
    llm2 = _FeedLLM()
    actor2, adapter2, store2 = _make_feed_actor(
        tmp_path / "comment", llm2, feed_delay=0.05
    )
    try:
        actor2.ingest_event(
            {
                "channel_type": "feed",
                "channel_id": "public_feed",
                "channel_label": "动态广场 #post-comment",
                "external_msg_id": "feed_reply:r1",
                "sender_type": "user",
                "sender_id": "u1",
                "sender_name": "王同学",
                "text": "评论里 @小禾",
                "meta": {
                    "post_id": "post-comment",
                    "event": "feed.reply.created",
                    "reply": {
                        "id": "r1",
                        "author": {
                            "id": "u1",
                            "displayName": "王同学",
                        },
                    },
                    "reply_id": "r1",
                    "parent_reply_id": None,
                    "author_name": "王同学",
                    "author_id": "u1",
                    "author_type": "user",
                    "was_mentioned": True,
                },
            }
        )
        batch2 = store2.fetch_unprocessed(0)
        started2 = time.monotonic()
        outcome2 = await actor2._handle_group(
            ("feed", "public_feed"), batch2, set(), set()
        )
        assert time.monotonic() - started2 >= 0.04
        assert outcome2["status"] == "spoke"
        assert llm2.triage_calls == 0
        assert adapter2.reply_calls[0]["parent_reply_id"] == "r1"
        prompt2 = "\n".join(
            str(item.get("content") or "")
            for item in llm2.phase2_calls[0]
        )
        assert 'parent_reply_id="r1"' in prompt2
        assert "有人在动态广场 `@` 了你，自然回应一下" in prompt2
    finally:
        store2.close()

    # Unmentioned feed post still goes through the normal Default-No triage.
    silent_llm = _FeedLLM(
        triage_payload={
            "interest_score": 10,
            "relevance_score": 10,
            "social_fit": "silent_context",
            "action": "stay_silent",
            "reason": "不感兴趣",
        }
    )
    actor3, adapter3, store3 = _make_feed_actor(
        tmp_path / "unmentioned", silent_llm
    )
    try:
        actor3.ingest_event(
            {
                "channel_type": "feed",
                "channel_id": "public_feed",
                "channel_label": "动态广场 #post-3",
                "external_msg_id": "feed_post:post-3",
                "sender_type": "user",
                "sender_id": "u1",
                "sender_name": "王同学",
                "text": "普通动态",
                "meta": {
                    "post_id": "post-3",
                    "event": "feed.post.created",
                    "was_mentioned": False,
                },
            }
        )
        batch3 = store3.fetch_unprocessed(0)
        outcome3 = await actor3._handle_group(
            ("feed", "public_feed"), batch3, set(), set()
        )
        assert outcome3["status"] == "silent"
        assert silent_llm.triage_calls >= 1
        assert silent_llm.phase2_calls == []
        assert adapter3.reply_calls == []
    finally:
        store3.close()


async def test_skill_slash_commands_catalog_execution_and_local_endpoint(
    tmp_path: Path,
) -> None:
    bot = _bot()
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    skill_manager = SkillManager(
        workspace, policy=SkillsPolicyConfig(), store=store
    )
    try:
        store.increment_turns()
        created_alias = skill_manager.upsert_skill(
            action="create",
            slug="weekend-food",
            title="周末探店整理",
            summary="按口味与预算整理附近高分餐厅",
            tags=["美食"],
            triggers=["周末吃什么"],
            non_triggers=["普通聊天"],
            body="先问口味，再按预算给三家店。",
            user_requested=True,
            command="weekly",
        )
        assert created_alias["ok"] is True
        store.increment_turns()
        created_reserved = skill_manager.upsert_skill(
            action="create",
            slug="poor-tea",
            title="泡茶指南",
            summary="按步骤泡一杯香气充足的红茶",
            tags=["茶"],
            triggers=["想喝茶"],
            non_triggers=["咖啡"],
            body="温杯、投茶、注水、静候。",
            user_requested=True,
            command="reset",
        )
        assert created_reserved["ok"] is True
        store.increment_turns()
        created_default = skill_manager.upsert_skill(
            action="create",
            slug="cat-mood",
            title="猫咪心情解读",
            summary="根据猫咪尾巴与耳朵判断情绪状态",
            tags=["猫"],
            triggers=["猫尾巴"],
            non_triggers=["狗"],
            body="尾巴竖起表示友好。",
            user_requested=True,
        )
        assert created_default["ok"] is True

        descriptors = skill_manager.list_slash_commands()
        by_slug = {
            item["skillSlug"]: item for item in descriptors
        }
        assert by_slug["weekend-food"]["command"] == "/weekly"
        assert by_slug["poor-tea"]["command"] == "/skill:poor-tea"
        assert by_slug["cat-mood"]["command"] == "/skill:cat-mood"
        for item in descriptors:
            assert set(item) == {
                "command",
                "title",
                "description",
                "usage",
                "source",
                "adminOnly",
                "requiresConfirm",
                "skillSlug",
            }
            assert item["source"] == "skill"
            assert item["adminOnly"] is False
            assert item["requiresConfirm"] is False
            assert item["usage"].startswith(item["command"])
        assert by_slug["weekend-food"]["title"] == "周末探店整理"

        actor = SimpleNamespace(
            skill_manager=skill_manager,
            store=store,
            bot_config=bot,
            display_name="小禾",
            bot_id="xiaohe",
        )
        normal = build_slash_commands_catalog(actor, is_admin=False)
        assert [item["command"] for item in normal[:6]] == [
            "/status",
            "/model",
            "/skills",
            "/reminders",
            "/jobs",
            "/curate",
        ]
        assert "/reset" not in [item["command"] for item in normal]
        assert "/weekly" in [item["command"] for item in normal]
        admin = build_slash_commands_catalog(actor, is_admin=True)
        assert "/reset" in [item["command"] for item in admin]
        reset_descriptor = next(
            item for item in admin if item["command"] == "/reset"
        )
        assert reset_descriptor["adminOnly"] is True
        assert reset_descriptor["requiresConfirm"] is True

        engine = SlashCommandEngine(actor=actor)
        receipt = await engine.execute(
            "xiaohe", "/skill:weekend-food 附近拉面"
        )
        assert receipt["ok"] is True
        assert receipt["data"]["skillSlug"] == "weekend-food"
        assert "附近拉面" in receipt["data"]["prompt"]
        assert "先问口味" in receipt["data"]["content"]
        assert "先问口味" in receipt["data"]["prompt"]
        alias_receipt = await engine.execute(
            "xiaohe", "/weekly 预算 100"
        )
        assert alias_receipt["ok"] is True
        assert alias_receipt["data"]["skillSlug"] == "weekend-food"
        assert alias_receipt["data"]["command"] == "/weekly"
        missing = await engine.execute("xiaohe", "/skill:does-not-exist")
        assert missing["ok"] is False
        assert "不存在" in missing["message"]
        assert missing["data"]["error"] == "skill_not_found"
        assert store.list_audit_logs(event_type="skill_op")

        # Local control bus endpoint payload and isAdmin filtering.
        manager = AgentRuntimeManager(
            RuntimeConfig(
                control_host="127.0.0.1",
                control_port=18789,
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
            )
        )
        manager.actors["xiaohe"] = actor
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=manager.local_app),
            base_url="http://runtime.test",
        ) as client:
            response = await client.get(
                "/local/bots/xiaohe/slash-commands",
                params={"isAdmin": "false"},
            )
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["botId"] == "xiaohe"
            assert body["botDisplayName"] == "小禾"
            assert body["fallback"] is False
            commands = [item["command"] for item in body["commands"]]
            assert "/weekly" in commands
            assert "/skill:cat-mood" in commands
            assert "/reset" not in commands

            admin_response = await client.get(
                "/local/bots/xiaohe/slash-commands",
                params={"isAdmin": "true"},
            )
            assert admin_response.status_code == 200
            admin_commands = [
                item["command"]
                for item in admin_response.json()["commands"]
            ]
            assert "/reset" in admin_commands
            missing_bot = await client.get(
                "/local/bots/unknown/slash-commands"
            )
            assert missing_bot.status_code == 404
    finally:
        store.close()


async def test_heartbeat_prompt_mentions_update_status_default_no(
    tmp_path: Path,
) -> None:
    bot = _bot()
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    engine = IdleHeartbeatEngine(
        workspace=workspace,
        bot_config=bot,
        now_func=lambda: datetime(
            2026, 12, 30, 12, 0, tzinfo=ZoneInfo("Asia/Shanghai")
        ).timestamp(),
    )
    messages = engine._build_messages(
        now_local=datetime(
            2026, 12, 30, 12, 0, tzinfo=ZoneInfo("Asia/Shanghai")
        ),
        tz_name="Asia/Shanghai",
        now_ms_value=1700000000000,
        posts_today=1,
        dms_today=0,
        feed_drive=25,
        dm_drive=15,
        max_posts=3,
        max_dms=1,
        feed_threshold=60,
        feed_summaries=[],
    )
    prompt_text = "\n".join(
        str(message.get("content") or "") for message in messages
    )
    assert "update_status" in prompt_text
    assert "Default-No" in prompt_text
    assert "update_signature" in prompt_text


def test_feed_mention_directive_constant_and_default_no_schemas() -> None:
    from agent_runtime.prompt_builder import FEED_MENTION_DIRECTIVE

    assert "有人在动态广场" in FEED_MENTION_DIRECTIVE
    assert "@" in FEED_MENTION_DIRECTIVE
    assert "自然回应" in FEED_MENTION_DIRECTIVE
    assert "Default-No" in TOOL_SCHEMAS["send_card"][0]
    assert "Default-No" in TOOL_SCHEMAS["update_status"][0]


async def test_skill_slash_command_wakes_real_actor_and_injects_trigger(
    tmp_path: Path,
) -> None:
    bot = _bot()
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    skill_manager = SkillManager(
        workspace, policy=SkillsPolicyConfig(), store=store
    )

    class SkillWakeLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def complete(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            json_mode: bool = False,
            model_override: str | None = None,
        ) -> LLMResponse:
            del json_mode, model_override
            self.calls += 1
            if tools is None:
                return LLMResponse(content="summary", usage=LLMUsage())
            if messages and messages[-1].get("role") == "tool":
                return LLMResponse(content="", usage=LLMUsage())
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="skill-reply",
                        name="send_reply",
                        arguments_json=json.dumps(
                            {"text": "好的，这就按技能来泡茶"},
                            ensure_ascii=False,
                        ),
                    )
                ],
                usage=LLMUsage(),
            )

    try:
        created = skill_manager.upsert_skill(
            action="create",
            slug="tea-wake",
            title="泡茶指南",
            summary="按步骤泡一杯香气充足的红茶",
            tags=["茶"],
            triggers=["想喝茶"],
            non_triggers=["咖啡"],
            body="温杯、投茶、注水、静候。",
            user_requested=True,
        )
        assert created["ok"] is True
        llm = SkillWakeLLM()
        adapter = _FeedAdapter()
        actor = BotActor(
            bot_config=bot,
            workspace=workspace,
            store=store,
            skill_manager=skill_manager,
            llm_client=llm,
            adapters={
                "catchat": adapter,
                "clawchat": adapter,
                "catchat_direct": adapter,
                "cli": CLIChannelAdapter(),
            },
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
        )
        captured_envelopes: list[Any] = []
        original_ingest = actor.ingest_event

        def spy_ingest(envelope: Any) -> Any:
            captured_envelopes.append(envelope)
            return original_ingest(envelope)

        actor.ingest_event = spy_ingest  # type: ignore[method-assign]
        engine = SlashCommandEngine(actor=actor)
        receipt = await engine.execute(
            "xiaohe",
            "/skill:tea-wake 少糖",
            conv_id="conv-skill",
            conversation_type="direct",
            sender_name="王同学",
            user_id="u1",
        )
        assert receipt["ok"] is True
        assert receipt["data"]["triggered"] is True
        assert receipt["data"]["woken"] is True
        assert "已唤醒" in receipt["message"]
        assert "小禾" in receipt["message"]
        assert "按技能「泡茶指南」执行" in receipt["message"]
        assert "请稍候查看回复" in receipt["message"]

        assert captured_envelopes
        envelope = captured_envelopes[0]
        assert envelope.is_direct_addressed is True
        assert envelope.is_mandatory_reply is True
        assert envelope.was_mentioned is True
        assert envelope.channel_type == "catchat_direct"
        assert envelope.channel_id == "conv-skill"
        assert envelope.sender_name == "王同学"
        assert envelope.meta["skill_slug"] == "tea-wake"
        assert envelope.meta["slash_skill"] is True
        assert "[SKILL TRIGGER]" in envelope.text
        assert "温杯、投茶、注水、静候。" in envelope.text
        assert "少糖" in envelope.text

        events = store.fetch_unprocessed(0)
        skill_events = [
            event
            for event in events
            if event.role == "user"
            and isinstance(event.meta, dict)
            and event.meta.get("skill_slug") == "tea-wake"
        ]
        assert len(skill_events) == 1
        event = skill_events[0]
        assert event.channel_type == "catchat_direct"
        assert event.channel_id == "conv-skill"
        assert event.visibility == "direct"
        assert bool(event.was_mentioned) is True
        assert "[SKILL TRIGGER]" in event.content
        assert "少糖" in event.content
        assert event.meta["slash_skill"] is True
        assert llm.calls >= 2
        assert any(
            "好的，这就按技能来泡茶" in item["text"]
            for item in adapter.sent
        )
    finally:
        store.close()


async def test_heartbeat_drive_slider_thresholds_and_adaptive_prompt(
    tmp_path: Path,
) -> None:
    tz = ZoneInfo("UTC")
    now_dt = datetime(2026, 1, 15, 12, 0, tzinfo=tz)

    class HeartbeatActor:
        def __init__(
            self,
            store: SessionStore,
            workspace: BotWorkspace,
            bot_config: BotConfig,
        ) -> None:
            self.store = store
            self.workspace = workspace
            self.bot_config = bot_config
            self.llm_client = None
            self.llm_config = bot_config.resolved_llm()
            self.display_name = bot_config.display_name
            self.timezone = "UTC"
            self.adapters: dict[str, Any] = {}
            self.current_turn_context = None
            self._turn_lock = None
            self._phase2_active = False
            self.reminder_scheduler = None
            self.job_manager = None
            self.events: list[Any] = []

        def effective_timezone(self) -> str:
            return self.bot_config.timezone or self.timezone

        def ingest_event(self, envelope: Any) -> tuple[int, bool]:
            self.events.append(envelope)
            return len(self.events), True

    class CaptureLLM:
        def __init__(self, action: str, impulse: int) -> None:
            self.action = action
            self.impulse = impulse
            self.prompts: list[str] = []

        async def complete(
            self,
            messages: list[dict[str, Any]],
            **kwargs: Any,
        ) -> LLMResponse:
            del kwargs
            self.prompts.append(
                json.dumps(messages, ensure_ascii=False)
            )
            return LLMResponse(
                content=json.dumps(
                    {
                        "action": self.action,
                        "impulse": self.impulse,
                        "reason": "此刻有具体小念头",
                    },
                    ensure_ascii=False,
                ),
                usage=LLMUsage(),
            )

    bot = _bot(
        timezone="UTC",
        heartbeat=HeartbeatConfig(
            enabled=True,
            quiet_hours_start="23:30",
            quiet_hours_end="08:00",
            max_daily_proactive_posts=5,
            max_daily_proactive_dms=5,
        ),
        social=SocialDriveConfig(
            feed_reply_threshold=60,
            proactive_feed_post_drive=85,
            proactive_dm_drive=65,
        ),
    )
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    store = SessionStore(workspace.root)
    try:
        store.create_epoch("ZONE-A-HEARTBEAT", "", 0)
        actor = HeartbeatActor(store, workspace, bot)
        high_llm = CaptureLLM("post_feed", 35)
        engine = IdleHeartbeatEngine(
            actor=actor,
            llm_client=high_llm,
            recent_activity_cooldown_seconds=0.0,
        )
        high_result = await engine.run_once(now_dt=now_dt)
        assert high_result["action"] == "post_feed"
        assert high_result["queued"] is True
        assert high_result["executed"] is False
        assert len(actor.events) == 1
        high_prompt = "\n".join(high_llm.prompts)
        assert "主动发帖驱动力很高" in high_prompt
        assert "平时挺爱分享日常小观察" in high_prompt
        assert "主动私聊驱动力很高" in high_prompt
        assert "找熟人聊两句" in high_prompt

        # With the default 25 drive, threshold stays 75 and impulse 60 is
        # still blocked by the strict Default-No gate.
        bot.social = SocialDriveConfig(
            feed_reply_threshold=60,
            proactive_feed_post_drive=25,
            proactive_dm_drive=15,
        )
        actor.events.clear()
        low_llm = CaptureLLM("post_feed", 60)
        low_engine = IdleHeartbeatEngine(
            actor=actor,
            llm_client=low_llm,
            recent_activity_cooldown_seconds=0.0,
        )
        low_result = await low_engine.run_once(now_dt=now_dt)
        assert low_result["action"] == "do_nothing"
        assert low_result["executed"] is False
        assert low_result.get("gated") is True
        assert low_result.get("gate_reason") == "impulse_below_threshold"
        assert actor.events == []
        low_prompt = "\n".join(low_llm.prompts)
        assert "主动发帖驱动力偏低" in low_prompt
        assert "保持克制" in low_prompt
    finally:
        store.close()
