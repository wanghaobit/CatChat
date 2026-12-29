from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_runtime.channels.clawchat_adapter import ClawChatAdapter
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
async def test_clawchat_adapter_retry_emergency_breaker_and_image_media(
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
        adapter = ClawChatAdapter(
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
        assert envelope.channel_type == "clawchat_group"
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
        adapter2 = ClawChatAdapter(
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
