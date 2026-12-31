from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_runtime import launcher
from agent_runtime.actor import BotActor
from agent_runtime.bot_workspace import BotWorkspace
from agent_runtime.config import BotConfig
from agent_runtime.group_triage import GroupTriageEngine
from agent_runtime.prompt_builder import PromptBuilder
from agent_runtime.session_store import SessionStore
from agent_runtime.tool_registry import TurnContext
from agent_runtime.tools.chat_tools import (
    ChatTools,
    _match_conversation,
    _parse_alias_intent,
)


def _bot_config() -> BotConfig:
    return BotConfig(
        id="xiaohe",
        display_name="小禾",
        account_id="xiaohe",
        bot_token="test-token",
        bio="测试伙伴",
        persona_template="tech_friend",
        group_interest_threshold=55,
        feed_interest_threshold=55,
    )


class _ConversationAdapter:
    server_bot_id = "xiaohe"

    def __init__(
        self,
        conversations: list[dict[str, Any]],
        *,
        members_cache: dict[str, Any] | None = None,
    ) -> None:
        self.conversations = conversations
        self.sent: list[dict[str, Any]] = []
        if members_cache is not None:
            self._conversation_members = members_cache

    async def get_conversations(self) -> list[dict[str, Any]]:
        return [dict(conv) for conv in self.conversations]

    async def send_text(
        self,
        channel_id: str,
        text: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        message_id = f"sent-{len(self.sent) + 1}"
        self.sent.append(
            {
                "id": message_id,
                "channel_id": channel_id,
                "text": text,
                **kwargs,
            }
        )
        return {"ok": True, "id": message_id, "message": {"id": message_id}}


def _append(
    store: SessionStore,
    *,
    channel_type: str = "clawchat_group",
    channel_id: str = "g1",
    role: str,
    content: str,
    ts: int,
    sender_type: str = "user",
    sender_id: str = "u1",
    sender_name: str = "王同学",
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


async def test_send_to_channel_direct_alias_never_matches_group_member(
    tmp_path: Path,
) -> None:
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", _bot_config())
    store = SessionStore(workspace.root)
    conversations = [
        {
            "id": "group-1",
            "type": "group",
            "title": "闲聊群",
            "members": [
                {"profile": {"id": "u1", "displayName": "用户"}},
                {"profile": {"id": "u2", "displayName": "阿周"}},
            ],
        },
        {
            "id": "dm-1",
            "type": "direct",
            "title": "",
            "members": [
                {"profile": {"id": "u1", "displayName": "用户"}},
                {"profile": {"id": "xiaohe", "displayName": "小禾"}},
            ],
        },
    ]
    adapter = _ConversationAdapter(conversations)
    tools = ChatTools(
        None,
        workspace=workspace,
        store=store,
        bot_config=_bot_config(),
        get_adapter=lambda _channel_type, _channel_id=None: adapter,
    )
    ctx = TurnContext(
        channel_type="clawchat_group",
        channel_id="group-1",
        channel_label="群聊「闲聊群」",
    )
    try:
        assert _parse_alias_intent("私聊「用户」") == ("direct", "用户")
        assert _parse_alias_intent("群聊「闲聊群」") == ("group", "闲聊群")
        assert _parse_alias_intent("dm 用户") == ("direct", "用户")
        # The group comes FIRST in the adapter list and contains member 用户,
        # yet explicit direct intent and bare member lookup must both hit dm-1.
        first = await tools.send_to_channel("私聊「用户」", "私聊消息1", ctx)
        second = await tools.send_to_channel("用户", "私聊消息2", ctx)
        assert first["ok"] is True
        assert second["ok"] is True
        assert first["channel_id"] == "dm-1"
        assert second["channel_id"] == "dm-1"
        assert first["channel_type"] == "catchat_direct"
        assert "私聊" in first["channel_label"]
        assert [item["channel_id"] for item in adapter.sent] == [
            "dm-1",
            "dm-1",
        ]
        # Member names in a group must NEVER match group conversations.
        missing = await tools.send_to_channel("阿周", "不该发到群里", ctx)
        assert missing["ok"] is False
        assert missing["error"] == "channel_not_found"
        strict_group = await tools.send_to_channel(
            "群聊「阿周」", "不该发到群里", ctx
        )
        assert strict_group["ok"] is False
        assert strict_group["error"] == "channel_not_found"
        assert len(adapter.sent) == 2
    finally:
        store.close()


async def test_send_to_channel_ambiguous_same_title_groups_refuses_blind_send(
    tmp_path: Path,
) -> None:
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", _bot_config())
    store = SessionStore(workspace.root)
    conversations = [
        {"id": "g-a", "type": "group", "title": "同名群", "members": []},
        {"id": "g-b", "type": "group", "title": "同名群", "members": []},
    ]
    adapter = _ConversationAdapter(conversations)
    tools = ChatTools(
        None,
        workspace=workspace,
        store=store,
        bot_config=_bot_config(),
        get_adapter=lambda _channel_type, _channel_id=None: adapter,
    )
    ctx = TurnContext(
        channel_type="clawchat_group",
        channel_id="g-a",
        channel_label="群聊「同名群」",
    )
    try:
        matched = _match_conversation(conversations, "同名群")
        assert matched is not None
        assert matched["ok"] is False
        assert matched["error"] == "ambiguous_channel"
        assert {item["id"] for item in matched["candidates"]} == {"g-a", "g-b"}

        result = await tools.send_to_channel("同名群", "这条不能盲发", ctx)
        assert result["ok"] is False
        assert result["error"] == "ambiguous_channel"
        assert result["message"]
        assert {item["id"] for item in result["candidates"]} == {"g-a", "g-b"}
        assert adapter.sent == []
    finally:
        store.close()


async def test_group_turn_directive_anchors_current_group_members_and_non_repeat(
    tmp_path: Path,
) -> None:
    directive = BotActor._render_turn_directive(
        channel_type="clawchat_group",
        channel_label="群聊「深夜茶馆」",
        trigger="group.message",
        mandatory_reply=False,
        social_context={},
        latest_meta={},
        group_members=["小禾", "王同学", "阿周"],
    )
    assert "当前所在会话：群聊「深夜茶馆」" in directive
    assert "本群成员：小禾、王同学、阿周" in directive
    assert "调用 send_reply 会直接发往本群" in directive
    assert "你可以自然延续在私聊或其他群的记忆" in directive
    assert "分清此刻正身处哪一个群" in directive
    assert "【发言非重复原则】" in directive
    assert "stay_silent" in directive

    # Member list is also resolved from adapter conversation cache.
    adapter = _ConversationAdapter(
        [],
        members_cache={
            "g1": [
                {"profile": {"id": "u1", "displayName": "王同学"}},
                {"profile": {"id": "u2", "displayName": "阿周"}},
            ]
        },
    )
    ctx = TurnContext(
        channel_type="clawchat_group",
        channel_id="g1",
        channel_label="群聊「深夜茶馆」",
    )
    actor = BotActor.__new__(BotActor)
    names = await actor._resolve_group_member_names(adapter, ctx, {})
    assert names == ["王同学", "阿周"]

    # PromptBuilder injects the non-repeat rule into group Zone C without
    # touching frozen Zone A.
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", _bot_config())
    store = SessionStore(workspace.root)
    try:
        store.create_epoch("FROZEN_ZONE_A", "", 0)
        seq = _append(
            store,
            role="user",
            content="大家怎么看",
            external_msg_id="group-1",
            ts=1_800_000_000_000,
        )
        event = store.get_event(seq)
        assert event is not None
        messages = PromptBuilder.build_messages(
            store,
            [event],
            turn_directive="channel=群聊「深夜茶馆」 | type=clawchat_group",
            now_ms=1_800_000_000_050,
        )
        assert messages[0]["content"] == "FROZEN_ZONE_A"
        zone_c = str(messages[-1]["content"])
        assert "<turn_directive>" in zone_c
        assert "【发言非重复原则】" in zone_c
        assert "绝不要换种说法再复述一遍" in zone_c
    finally:
        store.close()


def test_purge_message_bot_turn_clears_search_fetch_send_and_card_chains_and_fts(
    tmp_path: Path,
) -> None:
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", _bot_config())
    store = SessionStore(workspace.root)
    base = 1_800_000_000_000
    try:
        store.create_epoch("FROZEN", "", 0)
        _append(
            store,
            role="user",
            content="帮我看看晚餐",
            external_msg_id="u-req-1",
            ts=base,
        )
        _append(
            store,
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="蓝莓松饼秘密思考链",
            visibility="observed",
            ts=base + 10,
        )
        _append(
            store,
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="先搜索",
            tool_calls=[
                {
                    "id": "call-web",
                    "type": "function",
                    "function": {"name": "web_search", "arguments": "{}"},
                }
            ],
            visibility="internal_tool",
            ts=base + 20,
        )
        _append(
            store,
            role="tool",
            sender_type="system",
            sender_id="tool",
            sender_name="web_search",
            content="蓝莓松饼搜索结果",
            tool_call_id="call-web",
            tool_name="web_search",
            visibility="internal_tool",
            ts=base + 30,
        )
        _append(
            store,
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="再打开网页",
            tool_calls=[
                {
                    "id": "call-fetch",
                    "type": "function",
                    "function": {"name": "fetch_url", "arguments": "{}"},
                }
            ],
            visibility="internal_tool",
            ts=base + 40,
        )
        _append(
            store,
            role="tool",
            sender_type="system",
            sender_id="tool",
            sender_name="fetch_url",
            content="网页正文蓝莓松饼",
            tool_call_id="call-fetch",
            tool_name="fetch_url",
            visibility="internal_tool",
            ts=base + 50,
        )
        _append(
            store,
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="准备发送",
            tool_calls=[
                {
                    "id": "call-send",
                    "type": "function",
                    "function": {"name": "send_reply", "arguments": "{}"},
                }
            ],
            visibility="internal_tool",
            ts=base + 60,
        )
        _append(
            store,
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="推荐蓝莓松饼",
            external_msg_id="bot-reply-1",
            visibility="self_sent",
            meta={"reply_to_id": "u-req-1"},
            ts=base + 70,
        )
        _append(
            store,
            role="tool",
            sender_type="system",
            sender_id="tool",
            sender_name="send_reply",
            content='{"ok":true}',
            tool_call_id="call-send",
            tool_name="send_reply",
            visibility="internal_tool",
            ts=base + 80,
        )
        with store.connection:
            store.connection.execute(
                "INSERT INTO audit_logs(ts, event_type, channel_type, "
                "channel_id, detail_json) VALUES (?, 'send', NULL, NULL, ?)",
                (
                    base + 9000,
                    json.dumps({"target_id": "bot-reply-1"}),
                ),
            )
            store.connection.execute(
                "INSERT INTO audit_logs(ts, event_type, channel_type, "
                "channel_id, detail_json) VALUES (?, 'send', "
                "'clawchat_group', 'g1', ?)",
                (
                    base + 9001,
                    json.dumps({"reply_to_id": "bot-reply-1"}),
                ),
            )
        stats = store.purge_message("bot-reply-1")
        remaining = store.fetch_unprocessed(0)
        assert {event.external_msg_id for event in remaining} == {"u-req-1"}
        assert all("蓝莓松饼" not in str(event.content) for event in remaining)
        assert store.search_history("蓝莓松饼") == []
        fts_rows = store.connection.execute(
            "SELECT COUNT(*) AS n FROM session_events_fts "
            "WHERE indexed_text LIKE '%蓝莓%'"
        ).fetchone()
        assert fts_rows["n"] == 0
        assert stats["events_deleted"] >= 8
        assert stats["audits_deleted"] >= 2
        assert all(
            "bot-reply-1" not in str(log.get("detail_json") or "")
            for log in store.list_audit_logs(limit=100)
        )
    finally:
        store.close()

    workspace2 = BotWorkspace.from_bot_config(
        tmp_path / "bots-card", _bot_config()
    )
    store2 = SessionStore(workspace2.root)
    base2 = base + 20_000
    try:
        store2.create_epoch("FROZEN2", "", 0)
        _append(
            store2,
            channel_type="clawchat_dm",
            channel_id="dm-card",
            role="user",
            content="投个票",
            external_msg_id="u-card-req",
            ts=base2,
        )
        _append(
            store2,
            channel_type="clawchat_dm",
            channel_id="dm-card",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="准备卡片",
            tool_calls=[
                {
                    "id": "call-card",
                    "type": "function",
                    "function": {"name": "send_card", "arguments": "{}"},
                }
            ],
            visibility="internal_tool",
            ts=base2 + 10,
        )
        _append(
            store2,
            channel_type="clawchat_dm",
            channel_id="dm-card",
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="[投票] 周末去哪吃",
            external_msg_id="bot-card-1",
            visibility="self_sent",
            meta={"tool": "send_card", "message_type": "card"},
            ts=base2 + 20,
        )
        _append(
            store2,
            channel_type="clawchat_dm",
            channel_id="dm-card",
            role="tool",
            sender_type="system",
            sender_id="tool",
            sender_name="send_card",
            content='{"ok":true}',
            tool_call_id="call-card",
            tool_name="send_card",
            visibility="internal_tool",
            ts=base2 + 30,
        )
        store2.purge_message("bot-card-1")
        remaining2 = store2.fetch_unprocessed(0)
        assert [event.external_msg_id for event in remaining2] == [
            "u-card-req"
        ]
        assert all(
            event.tool_call_id != "call-card" for event in remaining2
        )
        assert store2.search_history("周末去哪吃") == []
    finally:
        store2.close()


def test_purge_user_message_in_group_keeps_interleaved_user_but_clears_reply_turn(
    tmp_path: Path,
) -> None:
    workspace = BotWorkspace.from_bot_config(tmp_path / "bots", _bot_config())
    store = SessionStore(workspace.root)
    base = 1_800_000_000_000
    try:
        store.create_epoch("FROZEN", "", 0)
        _append(
            store,
            role="user",
            content="用户A的问题",
            external_msg_id="msg-a",
            sender_name="用户A",
            ts=base,
        )
        _append(
            store,
            role="user",
            content="用户B的插话",
            external_msg_id="msg-b",
            sender_name="用户B",
            ts=base + 10,
        )
        _append(
            store,
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="针对A思考",
            tool_calls=[
                {
                    "id": "call-a-web",
                    "type": "function",
                    "function": {"name": "web_search", "arguments": "{}"},
                }
            ],
            visibility="internal_tool",
            ts=base + 20,
        )
        _append(
            store,
            role="tool",
            sender_type="system",
            sender_id="tool",
            sender_name="web_search",
            content="搜索结果",
            tool_call_id="call-a-web",
            tool_name="web_search",
            visibility="internal_tool",
            ts=base + 30,
        )
        _append(
            store,
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="准备回复A",
            tool_calls=[
                {
                    "id": "call-a-send",
                    "type": "function",
                    "function": {"name": "send_reply", "arguments": "{}"},
                }
            ],
            visibility="internal_tool",
            ts=base + 40,
        )
        _append(
            store,
            role="assistant",
            sender_type="self",
            sender_id="xiaohe",
            sender_name="小禾",
            content="这是回复A的内容",
            external_msg_id="bot-reply-a",
            visibility="self_sent",
            meta={"reply_to_id": "msg-a"},
            ts=base + 50,
        )
        _append(
            store,
            role="tool",
            sender_type="system",
            sender_id="tool",
            sender_name="send_reply",
            content='{"ok":true}',
            tool_call_id="call-a-send",
            tool_name="send_reply",
            visibility="internal_tool",
            ts=base + 60,
        )
        store.purge_message("msg-a")
        remaining = store.fetch_unprocessed(0)
        assert len(remaining) == 1
        assert remaining[0].external_msg_id == "msg-b"
        assert remaining[0].content == "用户B的插话"
        assert remaining[0].role == "user"
        assert store.search_history("回复A") == []
    finally:
        store.close()


def test_group_triage_prompt_and_all_agent_templates_contain_non_repeat_rules(
    tmp_path: Path,
) -> None:
    workspace = BotWorkspace(
        tmp_path / "bots" / "xiaohe",
        persona_template="tech_friend",
        display_name="小禾",
    )
    engine = GroupTriageEngine()
    messages = engine._build_messages(
        workspace=workspace,
        recent_events=[],
        batch_events=[
            {
                "sender_name": "王同学",
                "channel_label": "群聊「测试」",
                "content": "今晚吃什么",
            }
        ],
        channel_type="clawchat_group",
        social_context={},
        threshold=55,
    )
    prompt = json.dumps(messages, ensure_ascii=False)
    assert "【发言非重复性硬性原则】" in prompt
    assert "already_covered" in prompt
    assert "绝不复述" in prompt
    assert "silent" in prompt

    templates = Path(__file__).resolve().parents[2] / "agent_runtime" / "templates"
    zh_cn = (templates / "zh-CN" / "AGENT.md").read_text(encoding="utf-8")
    zh_tw = (templates / "zh-TW" / "AGENT.md").read_text(encoding="utf-8")
    english = (templates / "en" / "AGENT.md").read_text(encoding="utf-8")
    assert "发言非重复原则" in zh_cn and "复述" in zh_cn
    assert "發言非重複原則" in zh_tw and "複述" in zh_tw
    assert "no-repeat rule" in english.lower() and "repeat" in english.lower()
    for simplified in ("说话", "记忆", "网络", "签名", "这里"):
        assert simplified not in zh_tw


def test_launcher_status_and_summary_deduplicate_ngrok_and_align_indentation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("CATCHAT_NGROK_DOMAIN", "demo.ngrok-free.dev")
    monkeypatch.delenv("CATCHAT_PUBLIC_URL", raising=False)
    monkeypatch.setenv("CATCHAT_LANGUAGE", "zh-CN")
    monkeypatch.setattr(launcher, "_launcher_language", lambda _home: "zh-CN")
    monkeypatch.setattr(
        launcher,
        "_configured_lan_url",
        lambda _port, home=None: "http://192.168.1.2:8787",
    )
    monkeypatch.setattr(launcher, "_pid_matches", lambda *_a, **_k: 0)
    monkeypatch.setattr(launcher, "_check_health", lambda *_a, **_k: False)
    monkeypatch.setattr(
        launcher, "_probe_runtime_health", lambda *_a, **_k: False
    )
    monkeypatch.setattr(launcher, "_fetch_json", lambda *_a, **_k: {})
    monkeypatch.setattr(
        launcher.cli_utils,
        "home_env",
        lambda _home=None: {
            "CATCHAT_LANGUAGE": "zh-CN",
            "CATCHAT_NGROK_DOMAIN": "demo.ngrok-free.dev",
        },
    )
    assert launcher._gateway_status(home) in {0, 1}
    status_out = capsys.readouterr().out
    status_lines = status_out.splitlines()
    lan_line = next(line for line in status_lines if "局域网地址" in line)
    ngrok_line = next(line for line in status_lines if "穿透地址" in line)
    assert lan_line.startswith("  局域网地址")
    assert ngrok_line.startswith("  穿透地址")
    assert "公网穿透地址" not in status_out
    assert (
        sum("https://demo.ngrok-free.dev" in line for line in status_lines)
        == 1
    )

    paths = launcher.gateway_paths(home)
    launcher._print_gateway_summary(
        paths,
        server_pid=101,
        runtime_pid=202,
        server_port=8787,
        control_url="http://127.0.0.1:8788",
    )
    summary_out = capsys.readouterr().out
    summary_lines = summary_out.splitlines()
    summary_lan = next(line for line in summary_lines if "局域网地址" in line)
    summary_ngrok = next(line for line in summary_lines if "穿透地址" in line)
    assert summary_lan.startswith("  局域网地址")
    assert summary_ngrok.startswith("  穿透地址")
    assert "公网穿透地址" not in summary_out
    assert (
        sum("https://demo.ngrok-free.dev" in line for line in summary_lines)
        == 1
    )


@pytest.mark.asyncio
async def test_duplicate_image_guard_blocks_same_image_and_allows_updates(
    tmp_path: Path,
) -> None:
    """Duplicate image guard prevents LLM double-sending the same generated file
    to the same conversation, while allowing:
    - sending the same image to a different conversation,
    - sending after the file is overwritten with a newly generated image,
    - sending again after the dedup window expires.
    Also verifies send_to_channel targeting the current conversation increments
    ctx.sent_count so turn_sent_guard does not double-send."""

    from types import SimpleNamespace

    workspace = BotWorkspace(tmp_path / "bot_ws")
    workspace.ensure_initialized()
    img = workspace.workspace_dir / "gen.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfirst-image-bytes")

    sent_calls: list[dict[str, Any]] = []
    now_box = [1000.0]

    class _Adapter:
        async def get_conversations(self) -> list[dict[str, Any]]:
            return [
                {
                    "id": "conv-dm",
                    "type": "direct",
                    "title": "",
                    "members": [
                        {
                            "type": "user",
                            "profile": {"id": "u1", "displayName": "小王"},
                        }
                    ],
                },
                {
                    "id": "conv-group",
                    "type": "group",
                    "title": "画画群",
                    "members": [],
                },
            ]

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
            sent_calls.append(
                {
                    "channel_id": channel_id,
                    "text": text,
                    "image_path": image_path,
                }
            )
            return {"ok": True, "id": f"msg-{len(sent_calls)}"}

        async def send_image(
            self,
            channel_id: str,
            image_path: str,
            text: str = "",
            reply_to_message_id: str | None = None,
            client_nonce: str | None = None,
            is_autonomous: bool = False,
        ) -> dict[str, Any]:
            sent_calls.append(
                {
                    "channel_id": channel_id,
                    "text": text,
                    "image_path": image_path,
                }
            )
            return {"ok": True, "id": f"msg-{len(sent_calls)}"}

    adapter = _Adapter()
    store = SessionStore(tmp_path / "session.sqlite")
    try:
        tools = ChatTools(
            workspace=workspace,
            store=store,
            bot_config=SimpleNamespace(id="xiaohe", display_name="苏禾"),
            adapters={"catchat_direct": adapter, "catchat_group": adapter},
            image_dedup_window_seconds=90.0,
            clock=lambda: now_box[0],
        )
        ctx = TurnContext(
            channel_type="catchat_direct",
            channel_id="conv-dm",
            channel_label="私聊「小王」",
            mandatory_reply=True,
        )

        # 1. First send_reply with image succeeds
        r1 = await tools.send_reply("画好了你看~", ctx, image_path="gen.png")
        assert r1["ok"] is True
        assert ctx.sent_count == 1
        assert len(sent_calls) == 1

        # 2. Second send_reply with same image & different caption is blocked
        r2 = await tools.send_reply("再给你发一遍看看", ctx, image_path="gen.png")
        assert r2["ok"] is False
        assert r2["error"] == "duplicate_image_suppressed"
        assert len(sent_calls) == 1

        # 3. Cross-tool send_to_channel to the SAME conversation is also blocked
        r3 = await tools.send_to_channel(
            "私聊「小王」", "换个工具发同张图", ctx, image_path="gen.png"
        )
        assert r3["ok"] is False
        assert r3["error"] == "duplicate_image_suppressed"
        assert len(sent_calls) == 1

        # 4. Sending text-only follow-up without image_path still works
        r4 = await tools.send_reply("顺便说一下配色我调亮了一点", ctx)
        assert r4["ok"] is True
        assert len(sent_calls) == 2

        # 5. Forwarding the same image to a DIFFERENT conversation is allowed
        r5 = await tools.send_to_channel(
            "群聊「画画群」", "给群里也看看", ctx, image_path="gen.png"
        )
        assert r5["ok"] is True
        assert len(sent_calls) == 3

        # 6. Overwriting the file with newly generated bytes allows sending again
        img.write_bytes(b"\x89PNG\r\n\x1a\nregenerated-second-image-bytes-longer")
        r6 = await tools.send_reply("重画了一版", ctx, image_path="gen.png")
        assert r6["ok"] is True
        assert len(sent_calls) == 4

        # 7. After dedup window expires, sending again is allowed
        now_box[0] += 95.0
        r7 = await tools.send_reply("隔了一会儿再发一次", ctx, image_path="gen.png")
        assert r7["ok"] is True
        assert len(sent_calls) == 5

        # 8. send_to_channel targeting the CURRENT conversation increments ctx.sent_count
        ctx2 = TurnContext(
            channel_type="catchat_direct",
            channel_id="conv-dm",
            channel_label="私聊「小王」",
            mandatory_reply=True,
        )
        r8 = await tools.send_to_channel("私聊「小王」", "跨工具发本会话", ctx2)
        assert r8["ok"] is True
        assert ctx2.sent_count == 1
        assert ctx2.last_sent_text == "跨工具发本会话"
    finally:
        store.close()
