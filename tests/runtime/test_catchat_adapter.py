from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_runtime.channels.catchat_adapter import CatChatAdapter
from agent_runtime.config import BotConfig
from agent_runtime.session_store import SessionStore


class SinkActor:
    def __init__(self, store: SessionStore) -> None:
        self.store = store
        self.events: list[Any] = []

    def ingest_event(self, envelope: Any) -> tuple[int, bool]:
        self.events.append(envelope)
        return len(self.events), True


@pytest.mark.asyncio
async def test_catchat_adapter_retry_emergency_breaker_and_image_media(
    tmp_path: Path,
) -> None:
    store = SessionStore(tmp_path / "bot")
    actor = SinkActor(store)
    bot = BotConfig(
        id="xiaohe",
        display_name="小禾",
        account_id="xiaohe",
        bot_token="secret-token",
        bio="测试",
    )
    message_calls = 0
    seen_media_requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal message_calls, seen_media_requests
        path = request.url.path
        if path == "/internal/media/up-1":
            seen_media_requests += 1
            return httpx.Response(
                200,
                content=b"\x89PNG-fake-image-bytes",
                headers={"content-type": "image/png"},
            )
        if path.endswith("/messages"):
            message_calls += 1
            if message_calls == 1:
                return httpx.Response(500, json={"error": {"code": "INTERNAL_ERROR"}})
            body = json.loads(request.content.decode("utf-8"))
            assert body["clientNonce"] == "nonce-1"
            assert body["text"] == "重试成功"
            return httpx.Response(
                201, json={"message": {"id": "m-sent", "text": "重试成功"}}
            )
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = CatChatAdapter(
            bot_config=bot,
            chat_server_url="http://gateway.test",
            actor=actor,
            http_client=client,
            retry_attempts=3,
            retry_base_delay=0.0,
        )
        result = await adapter.send_text(
            "conv-1", "重试成功", client_nonce="nonce-1"
        )
        assert result["ok"] is True
        assert result["id"] == "m-sent"
        assert message_calls == 2

        # Inbound image attachment is downloaded and converted to data URI.
        frame = {
            "type": "message.inbound",
            "message": {
                "id": "msg-img",
                "conversationId": "conv-1",
                "senderType": "user",
                "sender": {"id": "u-1", "displayName": "王同学"},
                "type": "image",
                "text": "看图",
                "attachment": {
                    "id": "up-1",
                    "kind": "image",
                    "filename": "a.png",
                    "mimeType": "image/png",
                },
            },
            "conversation": {
                "id": "conv-1",
                "type": "group",
                "title": "深夜茶馆",
                "members": [],
            },
            "groupContext": {
                "wasMentioned": False,
                "autonomyEnabled": True,
                "botsSinceLastUser": 0,
                "inFlightSpeakers": [],
            },
        }
        await adapter._handle_raw(json.dumps(frame, ensure_ascii=False))
        assert seen_media_requests == 1
        assert len(actor.events) == 1
        envelope = actor.events[0]
        assert envelope.channel_type == "catchat_group"
        assert envelope.channel_label == "群聊「深夜茶馆」"
        assert envelope.attachments[0]["data_uri"].startswith(
            "data:image/png;base64,"
        )

    # 429 EMERGENCY_BREAKER must not be blindly retried, but audited.
    emergency_calls = 0

    def emergency_handler(request: httpx.Request) -> httpx.Response:
        nonlocal emergency_calls
        emergency_calls += 1
        return httpx.Response(
            429,
            json={
                "error": {
                    "code": "EMERGENCY_BREAKER",
                    "message": "连续 Bot 消息熔断",
                }
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(emergency_handler)
    ) as client:
        adapter2 = CatChatAdapter(
            bot_config=bot,
            chat_server_url="http://gateway.test",
            actor=actor,
            http_client=client,
            retry_attempts=3,
            retry_base_delay=0.0,
        )
        result2 = await adapter2.send_text(
            "conv-1", "被熔断", client_nonce="nonce-2"
        )
        assert result2["ok"] is False
        assert result2["error"] == "EMERGENCY_BREAKER"
        assert emergency_calls == 1
    audits = store.list_audit_logs(event_type="error")
    assert any(
        log.get("detail", {}).get("kind") == "EMERGENCY_BREAKER"
        for log in audits
    )
    store.close()

@pytest.mark.asyncio
async def test_world_arrival_synced_updates_cache_notice_and_wake(
    tmp_path: Path,
) -> None:
    store = SessionStore(tmp_path / "bot-arrival")
    actor = SinkActor(store)
    bot = BotConfig(
        id="xiaohe",
        display_name="苏禾",
        account_id="xiaohe",
        bot_token="secret-token",
        bio="测试",
        heartbeat={"enabled": False},
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        adapter = CatChatAdapter(
            bot_config=bot,
            chat_server_url="http://gateway.test",
            actor=actor,
            http_client=client,
        )
        adapter._conversation_labels["world-conv-1"] = "现场临时群「301实验室」"

        async def _noop_refresh(_conv_id: str) -> None:
            return None

        adapter._refresh_conversation_cache = _noop_refresh  # type: ignore[method-assign]
        view = {
            "enabled": True,
            "placeId": "place:301",
            "nowMs": 1_800_000_000_000,
            "self": {"location": "301实验室"},
            "observableEvents": [
                {
                    "id": "we_001",
                    "actorName": "苏禾",
                    "description": "抱住了南枝",
                    "expiresAt": 1_800_000_150_000,
                }
            ],
        }
        summary = "你刚到达「301实验室」。你眼前看到：苏禾正在这里「抱住了南枝」[we_001]。"
        frame = {
            "type": "world.arrival.synced",
            "reason": "en_route_arrived",
            "view": view,
            "onsiteSummary": summary,
            "worldConversationId": "world-conv-1",
            "placeId": "place:301",
            "placeName": "301实验室",
        }
        await adapter._handle_raw(json.dumps(frame))
        assert adapter.world_view == view
        assert adapter._world_view_cache == view
        assert any(
            summary in str(notice.text if hasattr(notice, "text") else notice)
            for notice in adapter.recent_world_notices
        )
        assert any(
            log["event_type"] == "world_ws_event"
            and log["detail"].get("reason") == "en_route_arrived"
            for log in store.list_audit_logs()
        )
        assert actor.events
        envelope = actor.events[-1]
        assert envelope.channel_type == "catchat_group"
        assert envelope.channel_id == "world-conv-1"
        assert envelope.is_mandatory_reply is False
        assert envelope.event_type == "world.arrival.synced"
        assert envelope.meta.get("trigger") == "world.arrival.en_route_arrived"
        assert envelope.meta.get("world_arrival_wake") is True
        assert envelope.meta.get("onsite_summary") == summary

        # conversation.closing is audited but must not clear the cache early.
        closing_frame = {
            "type": "conversation.closing",
            "conversationId": "world-conv-1",
            "reason": "user_left",
            "closeAt": 1_800_000_015_000,
            "graceSeconds": 15,
        }
        await adapter._handle_raw(json.dumps(closing_frame))
        assert adapter.world_view == view
        assert any(
            log["event_type"] == "conversation_closing"
            and log["detail"].get("conversation_id") == "world-conv-1"
            and log["detail"].get("grace_seconds") == 15
            for log in store.list_audit_logs()
        )


@pytest.mark.asyncio
async def test_note_user_presence_forwards_activity_from_keyword_fields(
    tmp_path: Path,
) -> None:
    """note_user_presence must not drop activity when called with kwargs.

    WorldTools invokes the adapter with keyword fields (including snake_case
    aliases), so activity binds to the adapter's explicit parameter rather
    than **kwargs. Regression for note requests being rejected with
    "activity 不能为空".
    """

    store = SessionStore(tmp_path / "bot")
    actor = SinkActor(store)
    bot = BotConfig(
        id="xiaohe",
        display_name="小禾",
        account_id="xiaohe",
        bot_token="secret-token",
        bio="测试",
    )
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/internal/world/user-note":
            seen["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200, json={"ok": True, "deduplicated": False}
            )
        return httpx.Response(
            404, json={"error": {"code": "NOT_FOUND"}}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        adapter = CatChatAdapter(
            bot_config=bot,
            chat_server_url="http://gateway.test",
            actor=actor,
            http_client=client,
        )
        await adapter.note_user_presence(
            userId="u-1",
            user_id="u-1",
            conversationId="conv-1",
            conversation_id="conv-1",
            location="餐厅",
            activity="吃早饭",
            presenceAction="present",
            presence_action="present",
            source="tool",
        )

    body = seen["body"]
    assert body["activity"] == "吃早饭"
    assert body["location"] == "餐厅"
    assert body["userId"] == "u-1"
    assert body["presenceAction"] == "present"
    store.close()
