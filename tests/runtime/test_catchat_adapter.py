from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_runtime.channels.base import InboundEnvelope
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

class _PersistingSyncActor:
    """Minimal actor double mirroring SessionStore ingest/purge behavior."""

    def __init__(self, store: SessionStore) -> None:
        self.store = store
        self.events: list[InboundEnvelope] = []

    def effective_timezone(self) -> str:
        return "Asia/Shanghai"

    def ingest_event(self, envelope: Any) -> tuple[int, bool]:
        if not isinstance(envelope, InboundEnvelope):
            envelope = InboundEnvelope.model_validate(envelope)
        self.events.append(envelope)
        meta = dict(envelope.meta or {})
        event_name = str(
            meta.get("event")
            or meta.get("event_type")
            or envelope.event_type
            or ""
        )
        if event_name == "message.deleted" or str(
            envelope.external_msg_id or ""
        ).startswith("deleted:"):
            target_id = str(
                meta.get("message_id")
                or meta.get("target_msg_id")
                or ""
            ).strip()
            stats = self.store.purge_message(target_id)
            self.store.record_audit(
                "message_purged",
                channel_type=envelope.channel_type,
                channel_id=envelope.channel_id,
                detail={"message_id": target_id, **stats},
            )
            return (0, False)
        visibility = (
            "direct"
            if envelope.is_mandatory_reply
            or envelope.was_mentioned
            or str(envelope.channel_type).endswith("direct")
            or envelope.channel_type == "cli"
            else "observed"
        )
        seq, inserted = self.store.append_event(
            channel_type=envelope.channel_type,
            channel_id=envelope.channel_id,
            channel_label=envelope.channel_label or envelope.channel_id,
            role="user",
            sender_type=envelope.sender_type,
            sender_id=envelope.sender_id,
            sender_name=envelope.sender_name,
            content=envelope.text,
            external_msg_id=envelope.external_msg_id,
            attachments=envelope.attachments or [],
            visibility=visibility,
            was_mentioned=bool(envelope.was_mentioned),
            meta=meta,
        )
        return (int(seq), bool(inserted))


def _sync_bot() -> BotConfig:
    return BotConfig(
        id="xiaohe",
        display_name="苏禾",
        account_id="xiaohe",
        bot_token="secret-token",
        bio="测试",
    )


@pytest.mark.asyncio
async def test_catchat_first_baseline_sets_cursors_without_replaying_history(
    tmp_path: Path,
) -> None:
    store = SessionStore(tmp_path / "bot-baseline")
    store.create_epoch("ZONE-A", "ZONE-B", 0)
    store.append_event(
        channel_type="catchat_direct",
        channel_id="dm-old",
        channel_label="私聊「旧好友」",
        role="user",
        sender_type="user",
        sender_id="u-old",
        sender_name="旧好友",
        content="历史旧秘密",
        external_msg_id="old-msg",
        visibility="direct",
    )
    actor = _PersistingSyncActor(store)
    requests: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        requests.append((path, dict(request.url.params)))
        if path == "/internal/messages/catchup":
            return httpx.Response(
                200,
                json={
                    "serverNow": 1_700_000_000_000,
                    "messages": [
                        {
                            "type": "message.inbound",
                            "message": {
                                "id": "old-msg",
                                "conversationId": "dm-old",
                                "senderType": "user",
                                "senderId": "u-old",
                                "senderName": "旧好友",
                                "type": "text",
                                "text": "历史旧秘密",
                                "mentionedBotIds": [],
                                "replyToId": None,
                                "createdAt": 1_600_000_000_000,
                                "upload": None,
                            },
                            "conversation": {
                                "id": "dm-old",
                                "type": "direct",
                                "kind": "normal",
                                "title": "旧好友",
                            },
                        }
                    ],
                    "hasMore": False,
                },
            )
        if path == "/internal/messages/deletions":
            return httpx.Response(
                200,
                json={
                    "serverNow": 1_700_000_000_000,
                    "deletions": [
                        {
                            "messageId": "old-msg",
                            "conversationId": "dm-old",
                            "deletedAt": 1_610_000_000_000,
                            "deletedByType": "user",
                            "deletedById": "u-old",
                        }
                    ],
                    "hasMore": False,
                },
            )
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})

    try:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            adapter = CatChatAdapter(
                bot_config=_sync_bot(),
                chat_server_url="http://gateway.test",
                actor=actor,
                http_client=client,
            )
            result = await adapter.sync_missed_messages_and_deletions()
        assert result == {"messages": 0, "deletions": 0}
        assert actor.events == []
        # Historical message must not be replayed or purged during baseline.
        assert store.count_events() == 1
        assert not any(
            log["event_type"] == "message_purged"
            for log in store.list_audit_logs()
        )
        inbound_cursor = json.loads(
            str(store.get_kv("catchat_inbound_cursor"))
        )
        deletion_cursor = json.loads(
            str(store.get_kv("catchat_deletion_cursor"))
        )
        assert inbound_cursor == {"ts": 1_700_000_000_000, "id": ""}
        assert deletion_cursor == {"ts": 1_700_000_000_000, "id": ""}
        assert ("/internal/messages/catchup", {"sinceTs": "0"}) in requests
        assert ("/internal/messages/deletions", {"sinceTs": "0"}) in requests
    finally:
        store.close()


@pytest.mark.asyncio
async def test_catchat_reconnect_syncs_messages_deletions_and_dedups(
    tmp_path: Path,
) -> None:
    store = SessionStore(tmp_path / "bot-reconnect")
    store.create_epoch("ZONE-A", "ZONE-B", 0)
    store.append_event(
        channel_type="catchat_direct",
        channel_id="dm-1",
        channel_label="私聊「王同学」",
        role="user",
        sender_type="user",
        sender_id="u1",
        sender_name="王同学",
        content="离线期间撤回的秘密",
        external_msg_id="old-msg",
        visibility="direct",
    )
    store.set_kv(
        "catchat_inbound_cursor", json.dumps({"ts": 1000, "id": ""})
    )
    store.set_kv(
        "catchat_deletion_cursor", json.dumps({"ts": 1000, "id": ""})
    )
    actor = _PersistingSyncActor(store)
    private_frame = {
        "type": "message.inbound",
        "message": {
            "id": "m1",
            "conversationId": "dm-1",
            "senderType": "user",
            "senderId": "u1",
            "senderName": "王同学",
            "type": "text",
            "text": "离线私聊",
            "mentionedBotIds": [],
            "replyToId": None,
            "createdAt": 1100,
            "upload": None,
        },
        "conversation": {
            "id": "dm-1",
            "type": "direct",
            "kind": "normal",
            "title": "王同学",
        },
    }
    mention_frame = {
        "type": "message.inbound",
        "message": {
            "id": "m2",
            "conversationId": "g1",
            "senderType": "user",
            "senderId": "u1",
            "senderName": "王同学",
            "type": "text",
            "text": "@苏禾 看这里",
            "mentionedBotIds": ["srv-bot-uuid-1"],
            "replyToId": None,
            "createdAt": 1200,
            "upload": None,
        },
        "conversation": {
            "id": "g1",
            "type": "group",
            "kind": "normal",
            "title": "群聊",
        },
    }
    deletion = {
        "messageId": "old-msg",
        "conversationId": "dm-1",
        "deletedAt": 1300,
        "deletedByType": "user",
        "deletedById": "u1",
    }
    calls: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append((path, dict(request.url.params)))
        if path == "/internal/messages/catchup":
            return httpx.Response(
                200,
                json={
                    "serverNow": 2000,
                    "messages": [private_frame, mention_frame],
                    "hasMore": False,
                },
            )
        if path == "/internal/messages/deletions":
            return httpx.Response(
                200,
                json={
                    "serverNow": 2000,
                    "deletions": [deletion],
                    "hasMore": False,
                },
            )
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})

    try:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            adapter = CatChatAdapter(
                bot_config=_sync_bot(),
                chat_server_url="http://gateway.test",
                actor=actor,
                http_client=client,
            )
            adapter.server_bot_id = "srv-bot-uuid-1"
            result = await adapter.sync_missed_messages_and_deletions()
            assert result == {"messages": 2, "deletions": 1}
            assert store.count_events() == 2
            events = store.fetch_unprocessed(0)
            by_external = {
                str(event.get("external_msg_id")): event
                for event in events
            }
            assert set(by_external) == {"m1", "m2"}
            assert int(by_external["m2"].get("was_mentioned") or 0) == 1
            assert "离线期间撤回的秘密" not in [
                str(event.get("content")) for event in events
            ]
            assert any(
                log["event_type"] == "message_purged"
                and log["detail"].get("message_id") == "old-msg"
                for log in store.list_audit_logs()
            )
            inbound_cursor = json.loads(
                str(store.get_kv("catchat_inbound_cursor"))
            )
            deletion_cursor = json.loads(
                str(store.get_kv("catchat_deletion_cursor"))
            )
            assert inbound_cursor == {"ts": 1200, "id": "m2"}
            assert deletion_cursor == {"ts": 1300, "id": "old-msg"}
            assert any(
                path == "/internal/messages/catchup"
                and params.get("sinceTs") == "1000"
                for path, params in calls
            )
            assert any(
                path == "/internal/messages/deletions"
                and params.get("sinceTs") == "1000"
                for path, params in calls
            )

            # Reconnect again (or receive same WS frame): external_msg_id
            # dedup prevents duplicate session events and cursor regression.
            before_count = store.count_events()
            result_again = await adapter.sync_missed_messages_and_deletions()
            assert result_again["messages"] == 2
            assert result_again["deletions"] == 1
            assert store.count_events() == before_count
            await adapter._handle_raw(json.dumps(private_frame))
            await adapter._handle_raw(json.dumps(mention_frame))
            assert store.count_events() == before_count
            assert json.loads(
                str(store.get_kv("catchat_inbound_cursor"))
            ) == {"ts": 1200, "id": "m2"}

            # A genuinely new online message advances the cursor monotonically.
            followup = dict(private_frame)
            followup_message = dict(private_frame["message"])
            followup_message.update(
                {"id": "m3", "text": "重新上线后的新消息", "createdAt": 1500}
            )
            followup["message"] = followup_message
            await adapter._handle_raw(json.dumps(followup))
            assert store.count_events() == before_count + 1
            assert json.loads(
                str(store.get_kv("catchat_inbound_cursor"))
            ) == {"ts": 1500, "id": "m3"}
    finally:
        store.close()


@pytest.mark.asyncio
async def test_catchat_catchup_404_degrades_silently(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "bot-404")
    store.create_epoch("ZONE-A", "ZONE-B", 0)
    actor = _PersistingSyncActor(store)
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        return httpx.Response(
            404, json={"error": {"code": "NOT_FOUND", "message": "missing"}}
        )

    try:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            adapter = CatChatAdapter(
                bot_config=_sync_bot(),
                chat_server_url="http://gateway.test",
                actor=actor,
                http_client=client,
            )
            result = await adapter.sync_missed_messages_and_deletions()
        assert result == {"messages": 0, "deletions": 0}
        assert actor.events == []
        assert store.count_events() == 0
        assert "/internal/messages/catchup" in requests
        assert "/internal/messages/deletions" in requests
        inbound_cursor = json.loads(
            str(store.get_kv("catchat_inbound_cursor"))
        )
        deletion_cursor = json.loads(
            str(store.get_kv("catchat_deletion_cursor"))
        )
        assert inbound_cursor["ts"] > 0 and inbound_cursor["id"] == ""
        assert deletion_cursor["ts"] > 0 and deletion_cursor["id"] == ""
        audits = store.list_audit_logs(event_type="error")
        assert any(
            log["detail"].get("kind") == "catchat_sync_baseline"
            and log["detail"].get("status") == 404
            for log in audits
        )
    finally:
        store.close()
