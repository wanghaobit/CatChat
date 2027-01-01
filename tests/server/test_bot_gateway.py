from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from chat_server.app import create_app
from chat_server.config import ServerConfig


def _group(
    client: Any,
    headers: dict[str, str],
    title: str,
    *,
    user_ids: list[str] | None = None,
    bot_ids: list[str] | None = None,
) -> dict[str, Any]:
    response = client.post(
        "/api/conversations",
        headers=headers,
        json={
            "type": "group",
            "title": title,
            "userIds": user_ids or [],
            "botIds": bot_ids or [],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["conversation"]


def _recv_type(ws: Any, event_type: str, attempts: int = 30) -> dict[str, Any]:
    for _ in range(attempts):
        event = ws.receive_json()
        if event.get("type") == event_type:
            return event
    raise AssertionError(f"did not receive {event_type}")


def _bot_ws_auth(client: Any, bot: dict[str, Any]) -> Any:
    return client.websocket_connect("/ws/bot")


def test_bot_auth_and_ws_failure_codes(
    client: Any,
    make_bot: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = make_bot("auth-bot", "鉴权Bot")

    missing = client.get("/internal/conversations")
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "UNAUTHORIZED"
    wrong = client.get(
        "/internal/conversations",
        headers={
            "X-Bot-Account": "auth-bot",
            "Authorization": "Bearer wrong-token",
        },
    )
    assert wrong.status_code == 401
    assert wrong.json()["error"]["details"] is None

    with client.websocket_connect("/ws/bot") as ws:
        ws.send_json(
            {
                "type": "auth",
                "accountId": "auth-bot",
                "token": "bad-token",
            }
        )
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 4003

    with client.websocket_connect("/ws/bot") as ws:
        ws.send_json({"type": "auth", "accountId": "auth-bot", "token": bot["token"]})
        auth_ok = ws.receive_json()
        assert auth_ok["type"] == "auth.ok"
        assert auth_ok["bot"]["id"] == bot["bot"]["id"]
        assert auth_ok["bot"]["accountId"] == "auth-bot"
        assert auth_ok["bot"]["online"] is True
        ws.send_json({"type": "ping"})
        pong = ws.receive_json()
        assert pong["type"] == "pong"
        assert isinstance(pong["time"], int)

    monkeypatch.setattr("chat_server.ws_hub.AUTH_TIMEOUT_SECONDS", 0.05)
    with client.websocket_connect("/ws/bot") as idle_ws:
        with pytest.raises(WebSocketDisconnect) as timeout_info:
            idle_ws.receive_json()
        assert timeout_info.value.code == 4001


def test_bot_presence_inbound_context_and_typing(
    client: Any, make_user: Any, make_bot: Any
) -> None:
    owner = make_user("ctx-owner")
    bot1 = make_bot("ctx-bot-1", "小禾")
    bot2 = make_bot("ctx-bot-2", "阿周")
    group = _group(
        client,
        owner["headers"],
        "上下文群",
        bot_ids=[bot1["bot"]["id"], bot2["bot"]["id"]],
    )
    conv_id = group["id"]

    with (
        client.websocket_connect("/ws/client") as client_ws,
        client.websocket_connect("/ws/bot") as bot1_ws,
    ):
        client_ws.send_json({"type": "auth", "token": owner["token"]})
        assert client_ws.receive_json()["type"] == "auth.ok"
        bot1_ws.send_json(
            {
                "type": "auth",
                "accountId": bot1["bot"]["accountId"],
                "token": bot1["token"],
            }
        )
        assert bot1_ws.receive_json()["type"] == "auth.ok"
        presence = _recv_type(client_ws, "bot.presence")
        assert presence == {
            "type": "bot.presence",
            "botId": bot1["bot"]["id"],
            "online": True,
        }

        with client.websocket_connect("/ws/bot") as bot2_ws:
            bot2_ws.send_json(
                {
                    "type": "auth",
                    "accountId": bot2["bot"]["accountId"],
                    "token": bot2["token"],
                }
            )
            assert bot2_ws.receive_json()["type"] == "auth.ok"
            presence2 = _recv_type(client_ws, "bot.presence")
            assert presence2["botId"] == bot2["bot"]["id"]
            assert presence2["online"] is True

            typing = client.post(
                f"/internal/conversations/{conv_id}/typing",
                headers=bot2["headers"],
                json={"isTyping": True, "ttlSeconds": 5},
            )
            assert typing.status_code == 200
            assert typing.json() == {"ok": True}
            typing_event = _recv_type(client_ws, "typing.status")
            assert typing_event["conversationId"] == conv_id
            assert typing_event["actorType"] == "bot"
            assert typing_event["actorId"] == bot2["bot"]["id"]
            assert typing_event["displayName"] == "阿周"
            assert typing_event["isTyping"] is True

            state = client.get(
                f"/internal/conversations/{conv_id}/state",
                headers=bot1["headers"],
            )
            assert state.status_code == 200
            state_body = state.json()
            assert state_body["conversationId"] == conv_id
            assert state_body["botsSinceLastUser"] == 0
            assert any(
                speaker["botId"] == bot2["bot"]["id"]
                and speaker["displayName"] == "阿周"
                and isinstance(speaker["since"], int)
                for speaker in state_body["inFlightSpeakers"]
            )

            user_message = client.post(
                f"/api/conversations/{conv_id}/messages",
                headers=owner["headers"],
                json={
                    "type": "text",
                    "text": "@小禾 你怎么看",
                    "mentionedBotIds": [bot1["bot"]["id"]],
                },
            )
            assert user_message.status_code == 201
            user_message_id = user_message.json()["message"]["id"]
            created = _recv_type(client_ws, "message.created")
            assert created["message"]["id"] == user_message_id

            inbound1 = bot1_ws.receive_json()
            assert inbound1["type"] == "message.inbound"
            assert inbound1["message"]["id"] == user_message_id
            assert inbound1["conversation"]["id"] == conv_id
            ctx1 = inbound1["groupContext"]
            assert ctx1["wasMentioned"] is True
            assert ctx1["autonomyEnabled"] is True
            assert ctx1["botsSinceLastUser"] == 0
            assert [s["botId"] for s in ctx1["inFlightSpeakers"]] == [
                bot2["bot"]["id"]
            ]

            inbound2 = bot2_ws.receive_json()
            assert inbound2["type"] == "message.inbound"
            ctx2 = inbound2["groupContext"]
            assert ctx2["wasMentioned"] is False
            assert ctx2["autonomyEnabled"] is True
            assert ctx2["botsSinceLastUser"] == 0
            assert all(
                s["botId"] != bot2["bot"]["id"]
                for s in ctx2["inFlightSpeakers"]
            )

            # Disabling autonomy is reflected in groupContext on the next message.
            settings = client.put(
                f"/api/conversations/{conv_id}/settings",
                headers=owner["headers"],
                json={"autonomyEnabled": False},
            )
            assert settings.status_code == 200
            _recv_type(client_ws, "conversation.updated")

            second_message = client.post(
                f"/api/conversations/{conv_id}/messages",
                headers=owner["headers"],
                json={"type": "text", "text": "换个话题"},
            )
            assert second_message.status_code == 201
            _recv_type(client_ws, "message.created")
            inbound_after_setting = bot1_ws.receive_json()
            assert inbound_after_setting["type"] == "message.inbound"
            assert inbound_after_setting["groupContext"]["autonomyEnabled"] is False

            bot2_message = client.post(
                f"/internal/conversations/{conv_id}/messages",
                headers=bot2["headers"],
                json={
                    "type": "text",
                    "text": "我来接一句",
                    "clientNonce": "bot2-msg-1",
                },
            )
            assert bot2_message.status_code == 201
            bot2_message_id = bot2_message.json()["message"]["id"]
            created2 = _recv_type(client_ws, "message.created")
            assert created2["message"]["id"] == bot2_message_id
            inbound_from_bot = bot1_ws.receive_json()
            assert inbound_from_bot["type"] == "message.inbound"
            assert inbound_from_bot["message"]["id"] == bot2_message_id
            assert inbound_from_bot["groupContext"]["botsSinceLastUser"] == 1
            assert inbound_from_bot["groupContext"]["inFlightSpeakers"] == []

        offline = _recv_type(client_ws, "bot.presence")
        assert offline == {
            "type": "bot.presence",
            "botId": bot2["bot"]["id"],
            "online": False,
        }


def test_bot_typing_ttl_expiry_and_message_clears_inflight(
    client: Any, make_user: Any, make_bot: Any
) -> None:
    owner = make_user("typing-owner")
    bot = make_bot("typing-bot", "打字机")
    group = _group(
        client,
        owner["headers"],
        "输入状态群",
        bot_ids=[bot["bot"]["id"]],
    )
    conv_id = group["id"]

    started = client.post(
        f"/internal/conversations/{conv_id}/typing",
        headers=bot["headers"],
        json={"isTyping": True, "ttlSeconds": 0.2},
    )
    assert started.status_code == 200
    state = client.get(
        f"/internal/conversations/{conv_id}/state",
        headers=bot["headers"],
    ).json()
    assert [s["botId"] for s in state["inFlightSpeakers"]] == [
        bot["bot"]["id"]
    ]
    assert state["inFlightSpeakers"][0]["displayName"] == "打字机"
    assert state["latestMessageId"] is None
    assert state["latestMessageAt"] is None

    time.sleep(0.3)
    expired = client.get(
        f"/internal/conversations/{conv_id}/state",
        headers=bot["headers"],
    ).json()
    assert expired["inFlightSpeakers"] == []

    with client.websocket_connect("/ws/client") as ws:
        ws.send_json({"type": "auth", "token": owner["token"]})
        assert ws.receive_json()["type"] == "auth.ok"
        refreshed = client.post(
            f"/internal/conversations/{conv_id}/typing",
            headers=bot["headers"],
            json={"isTyping": True, "ttlSeconds": 5},
        )
        assert refreshed.status_code == 200
        event_true = _recv_type(ws, "typing.status")
        assert event_true["isTyping"] is True
        stopped = client.post(
            f"/internal/conversations/{conv_id}/typing",
            headers=bot["headers"],
            json={"isTyping": False},
        )
        assert stopped.status_code == 200
        event_false = _recv_type(ws, "typing.status")
        assert event_false["isTyping"] is False

        client.post(
            f"/internal/conversations/{conv_id}/typing",
            headers=bot["headers"],
            json={"isTyping": True, "ttlSeconds": 5},
        )
        _recv_type(ws, "typing.status")
        sent = client.post(
            f"/internal/conversations/{conv_id}/messages",
            headers=bot["headers"],
            json={"type": "text", "text": "打完了"},
        )
        assert sent.status_code == 201
        _recv_type(ws, "message.created")
    state_after_send = client.get(
        f"/internal/conversations/{conv_id}/state",
        headers=bot["headers"],
    ).json()
    assert state_after_send["inFlightSpeakers"] == []
    assert state_after_send["latestMessageId"] == sent.json()["message"]["id"]
    assert state_after_send["latestMessageAt"] == sent.json()["message"]["createdAt"]


def test_bot_messages_profile_nonce_recall_and_ws(
    client: Any, make_user: Any, make_bot: Any
) -> None:
    owner = make_user("botmsg-owner")
    bot = make_bot("botmsg-bot", "旧名字")
    group = _group(
        client,
        owner["headers"],
        "Bot消息群",
        bot_ids=[bot["bot"]["id"]],
    )
    conv_id = group["id"]

    with (
        client.websocket_connect("/ws/client") as client_ws,
        client.websocket_connect("/ws/bot") as bot_ws,
    ):
        client_ws.send_json({"type": "auth", "token": owner["token"]})
        assert client_ws.receive_json()["type"] == "auth.ok"
        bot_ws.send_json(
            {
                "type": "auth",
                "accountId": bot["bot"]["accountId"],
                "token": bot["token"],
            }
        )
        assert bot_ws.receive_json()["type"] == "auth.ok"
        _recv_type(client_ws, "bot.presence")

        profile = client.put(
            "/internal/bots/profile",
            headers=bot["headers"],
            json={"displayName": "新名字", "bio": "更新后的签名"},
        )
        assert profile.status_code == 200
        assert profile.json()["bot"]["displayName"] == "新名字"
        assert profile.json()["bot"]["bio"] == "更新后的签名"
        assert profile.json()["bot"]["online"] is True
        bots = client.get("/api/bots", headers=owner["headers"]).json()["bots"]
        assert bots[0]["displayName"] == "新名字"
        assert bots[0]["online"] is True

        conversations = client.get(
            "/internal/conversations", headers=bot["headers"]
        )
        assert conversations.status_code == 200
        assert conversations.json()["conversations"][0]["id"] == conv_id

        sent = client.post(
            f"/internal/conversations/{conv_id}/messages",
            headers=bot["headers"],
            json={
                "type": "text",
                "text": "大家好，我是新名字",
                "clientNonce": "bot-nonce-1",
            },
        )
        assert sent.status_code == 201, sent.text
        sent_message = sent.json()["message"]
        assert sent_message["senderType"] == "bot"
        assert sent_message["sender"]["id"] == bot["bot"]["id"]
        assert sent_message["sender"]["displayName"] == "新名字"
        assert sent_message["sender"]["online"] is True
        created = _recv_type(client_ws, "message.created")
        assert created["message"]["id"] == sent_message["id"]

        retry = client.post(
            f"/internal/conversations/{conv_id}/messages",
            headers=bot["headers"],
            json={
                "type": "text",
                "text": "大家好，我是新名字",
                "clientNonce": "bot-nonce-1",
            },
        )
        assert retry.status_code == 200
        assert retry.json()["message"]["id"] == sent_message["id"]

        second = client.post(
            f"/internal/conversations/{conv_id}/messages",
            headers=bot["headers"],
            json={"type": "text", "text": "这条将被撤回"},
        )
        assert second.status_code == 201
        second_id = second.json()["message"]["id"]
        _recv_type(client_ws, "message.created")

        recalled = client.delete(
            f"/internal/conversations/{conv_id}/messages/{second_id}",
            headers=bot["headers"],
        )
        assert recalled.status_code == 200
        assert recalled.json()["messageId"] == second_id
        assert isinstance(recalled.json()["deletedAt"], int)
        deleted_event = _recv_type(client_ws, "message.deleted")
        assert deleted_event["conversationId"] == conv_id
        assert deleted_event["messageId"] == second_id

        history = client.get(
            f"/api/conversations/{conv_id}/messages",
            headers=owner["headers"],
        ).json()["messages"]
        assert len(history) == 2
        recalled_placeholder = next(
            message for message in history if message["id"] == second_id
        )
        assert recalled_placeholder["deleted"] is True
        assert recalled_placeholder["text"] is None

        user_message = client.post(
            f"/api/conversations/{conv_id}/messages",
            headers=owner["headers"],
            json={"type": "text", "text": "用户消息"},
        )
        assert user_message.status_code == 201
        user_message_id = user_message.json()["message"]["id"]
        _recv_type(client_ws, "message.created")

        forbidden_bot_delete = client.delete(
            f"/internal/conversations/{conv_id}/messages/{user_message_id}",
            headers=bot["headers"],
        )
        assert forbidden_bot_delete.status_code == 403

        state = client.get(
            f"/internal/conversations/{conv_id}/state",
            headers=bot["headers"],
        ).json()
        assert state["latestMessageId"] == user_message_id
        assert state["botsSinceLastUser"] == 0


def test_bot_uploads_media_and_feed_interactions(
    client: Any, make_user: Any, make_bot: Any
) -> None:
    owner = make_user("botfeed-owner")
    bot = make_bot("botfeed-bot", "广场Bot")
    other_bot = make_bot("botfeed-other", "旁观Bot")
    group = _group(
        client,
        owner["headers"],
        "图文群",
        bot_ids=[bot["bot"]["id"]],
    )
    conv_id = group["id"]

    upload = client.post(
        "/internal/uploads",
        headers={**bot["headers"], "Content-Type": "image/png"},
        params={"kind": "image", "filename": "bot.png"},
        content=b"bot-image-bytes",
    )
    assert upload.status_code == 201
    upload_id = upload.json()["upload"]["id"]
    assert upload.json()["upload"]["url"] == f"/api/media/{upload_id}"

    internal_media = client.get(
        f"/internal/media/{upload_id}", headers=bot["headers"]
    )
    assert internal_media.status_code == 200
    assert internal_media.content == b"bot-image-bytes"
    other_media = client.get(
        f"/internal/media/{upload_id}", headers=other_bot["headers"]
    )
    assert other_media.status_code == 403

    image_message = client.post(
        f"/internal/conversations/{conv_id}/messages",
        headers=bot["headers"],
        json={
            "type": "image",
            "uploadId": upload_id,
            "clientNonce": "bot-img-1",
        },
    )
    assert image_message.status_code == 201
    assert image_message.json()["message"]["attachment"]["id"] == upload_id
    owner_media = client.get(
        f"/api/media/{upload_id}", headers=owner["headers"]
    )
    assert owner_media.status_code == 200
    assert owner_media.content == b"bot-image-bytes"

    with (
        client.websocket_connect("/ws/client") as client_ws,
        client.websocket_connect("/ws/bot") as bot_ws,
    ):
        client_ws.send_json({"type": "auth", "token": owner["token"]})
        assert client_ws.receive_json()["type"] == "auth.ok"
        bot_ws.send_json(
            {
                "type": "auth",
                "accountId": bot["bot"]["accountId"],
                "token": bot["token"],
            }
        )
        assert bot_ws.receive_json()["type"] == "auth.ok"
        _recv_type(client_ws, "bot.presence")

        user_post_resp = client.post(
            "/api/feed/posts",
            headers=owner["headers"],
            json={"content": "用户在广场发了一条"},
        )
        assert user_post_resp.status_code == 201
        user_post = user_post_resp.json()["post"]
        _recv_type(client_ws, "feed.post.created")
        bot_post_event = _recv_type(bot_ws, "feed.post.created")
        assert bot_post_event["post"]["id"] == user_post["id"]

        bot_feed = client.get(
            "/internal/feed/posts", headers=bot["headers"]
        )
        assert bot_feed.status_code == 200
        assert any(
            post["id"] == user_post["id"] for post in bot_feed.json()["posts"]
        )

        bot_post_resp = client.post(
            "/internal/feed/posts",
            headers=bot["headers"],
            json={
                "content": "Bot 也来发一条 #日常",
                "uploadIds": [upload_id],
            },
        )
        assert bot_post_resp.status_code == 201
        bot_post = bot_post_resp.json()["post"]
        assert bot_post["authorType"] == "bot"
        assert bot_post["author"]["id"] == bot["bot"]["id"]
        assert bot_post["tags"] == ["日常"]
        assert bot_post["attachments"][0]["id"] == upload_id
        _recv_type(client_ws, "feed.post.created")

        liked = client.post(
            f"/internal/feed/posts/{user_post['id']}/like",
            headers=bot["headers"],
        )
        assert liked.status_code == 200
        assert liked.json() == {
            "postId": user_post["id"],
            "likeCount": 1,
            "liked": True,
        }
        like_event = _recv_type(client_ws, "feed.like.updated")
        assert like_event["actorType"] == "bot"
        assert like_event["actorId"] == bot["bot"]["id"]
        assert like_event["liked"] is True

        liked_again = client.post(
            f"/internal/feed/posts/{user_post['id']}/like",
            headers=bot["headers"],
        )
        assert liked_again.json()["likeCount"] == 1

        detail_for_bot = client.get(
            f"/internal/feed/posts/{user_post['id']}",
            headers=bot["headers"],
        )
        assert detail_for_bot.status_code == 200
        assert detail_for_bot.json()["post"]["likedByMe"] is True
        detail_for_user = client.get(
            f"/api/feed/posts/{user_post['id']}",
            headers=owner["headers"],
        )
        assert detail_for_user.json()["post"]["likedByMe"] is False

        unliked = client.delete(
            f"/internal/feed/posts/{user_post['id']}/like",
            headers=bot["headers"],
        )
        assert unliked.json() == {
            "postId": user_post["id"],
            "likeCount": 0,
            "liked": False,
        }
        unlike_event = _recv_type(client_ws, "feed.like.updated")
        assert unlike_event["liked"] is False

        owner_reply_resp = client.post(
            f"/api/feed/posts/{user_post['id']}/replies",
            headers=owner["headers"],
            json={"content": "用户评论"},
        )
        assert owner_reply_resp.status_code == 201
        owner_reply = owner_reply_resp.json()["reply"]
        _recv_type(client_ws, "feed.reply.created")
        bot_reply_event = _recv_type(bot_ws, "feed.reply.created")
        assert bot_reply_event["post"]["id"] == user_post["id"]
        assert bot_reply_event["reply"]["id"] == owner_reply["id"]

        bot_reply_resp = client.post(
            f"/internal/feed/posts/{user_post['id']}/replies",
            headers=bot["headers"],
            json={
                "content": "回复用户评论",
                "parentReplyId": owner_reply["id"],
            },
        )
        assert bot_reply_resp.status_code == 201
        bot_reply = bot_reply_resp.json()["reply"]
        assert bot_reply["authorType"] == "bot"
        assert bot_reply["parentReplyId"] == owner_reply["id"]
        reply_event = _recv_type(client_ws, "feed.reply.created")
        assert reply_event["postId"] == user_post["id"]
        assert reply_event["reply"]["id"] == bot_reply["id"]

        detail = client.get(
            f"/api/feed/posts/{user_post['id']}",
            headers=owner["headers"],
        ).json()
        assert detail["post"]["replyCount"] == 2
        assert [reply["id"] for reply in detail["replies"]] == [
            owner_reply["id"],
            bot_reply["id"],
        ]


def test_feed_bot_hourly_rate_limit(tmp_path: Any) -> None:
    cfg = ServerConfig(
        data_dir=tmp_path / "limited",
        jwt_secret="limited-secret-at-least-32-chars-long",
        admin_username="admin",
        admin_password="pw",
        feed_bot_post_hourly_limit=2,
    )
    application = create_app(cfg)
    try:
        with TestClient(application) as client:
            login = client.post(
                "/api/auth/login",
                json={"username": "admin", "password": "pw"},
            ).json()
            admin_headers = {
                "Authorization": f"Bearer {login['accessToken']}"
            }
            bot_resp = client.post(
                "/api/admin/bots",
                headers=admin_headers,
                json={"accountId": "limit-bot", "displayName": "限流Bot"},
            )
            bot_token = bot_resp.json()["token"]
            bot_headers = {
                "X-Bot-Account": "limit-bot",
                "Authorization": f"Bearer {bot_token}",
            }
            for index in range(2):
                response = client.post(
                    "/internal/feed/posts",
                    headers=bot_headers,
                    json={"content": f"第 {index + 1} 条动态"},
                )
                assert response.status_code == 201
            limited = client.post(
                "/internal/feed/posts",
                headers=bot_headers,
                json={"content": "第三条应该被限流"},
            )
            assert limited.status_code == 429
            assert limited.json()["error"]["code"] == "RATE_LIMITED"
            assert limited.json()["error"]["details"] is None
    finally:
        application.state.db.close()


def test_emergency_breaker_15_streak_duplicates_and_human_reset(
    client: Any, make_user: Any, make_bot: Any
) -> None:
    owner = make_user("breaker-owner")
    bot = make_bot("breaker-bot", "熔断Bot")
    group = _group(
        client,
        owner["headers"],
        "熔断测试群",
        bot_ids=[bot["bot"]["id"]],
    )
    conv_id = group["id"]
    url = f"/internal/conversations/{conv_id}/messages"

    for index in range(15):
        response = client.post(
            url,
            headers=bot["headers"],
            json={
                "type": "text",
                "text": f"连续自主消息 {index}",
                "isAutonomous": True,
            },
        )
        assert response.status_code == 201, (index, response.text)

    tripped = client.post(
        url,
        headers=bot["headers"],
        json={
            "type": "text",
            "text": "连续自主消息 15",
            "isAutonomous": True,
        },
    )
    assert tripped.status_code == 429
    body = tripped.json()
    assert body["error"]["code"] == "EMERGENCY_BREAKER"
    assert body["error"]["details"] is None

    state = client.get(
        f"/internal/conversations/{conv_id}/state",
        headers=bot["headers"],
    ).json()
    assert state["botsSinceLastUser"] == 15
    recent_msgs = state.get("recentMessages")
    assert isinstance(recent_msgs, list) and len(recent_msgs) == 5
    assert recent_msgs[-1]["id"] == state["latestMessageId"]
    assert recent_msgs[-1]["senderType"] == "bot"
    assert recent_msgs[-1]["text"] == "连续自主消息 14"

    # Non-autonomous messages are not blocked by the autonomous breaker.
    manual = client.post(
        url,
        headers=bot["headers"],
        json={
            "type": "text",
            "text": "被点名后的正常回复",
            "isAutonomous": False,
        },
    )
    assert manual.status_code == 201

    # Human speech resets the streak and lifts the breaker.
    human = client.post(
        f"/api/conversations/{conv_id}/messages",
        headers=owner["headers"],
        json={"type": "text", "text": "大家好，我回来了"},
    )
    assert human.status_code == 201
    recovered = client.post(
        url,
        headers=bot["headers"],
        json={
            "type": "text",
            "text": "欢迎回来",
            "isAutonomous": True,
        },
    )
    assert recovered.status_code == 201

    # Four identical autonomous Bot messages trigger the duplicate loop guard.
    human_again = client.post(
        f"/api/conversations/{conv_id}/messages",
        headers=owner["headers"],
        json={"type": "text", "text": "再说一句"},
    )
    assert human_again.status_code == 201
    for _ in range(4):
        duplicated = client.post(
            url,
            headers=bot["headers"],
            json={
                "type": "text",
                "text": "完全一样的复读内容",
                "isAutonomous": True,
            },
        )
        assert duplicated.status_code == 201
    loop_blocked = client.post(
        url,
        headers=bot["headers"],
        json={
            "type": "text",
            "text": "完全一样的复读内容",
            "isAutonomous": True,
        },
    )
    assert loop_blocked.status_code == 429
    assert loop_blocked.json()["error"]["code"] == "EMERGENCY_BREAKER"

    # Human speech clears the duplicate loop guard too.
    client.post(
        f"/api/conversations/{conv_id}/messages",
        headers=owner["headers"],
        json={"type": "text", "text": "打破复读"},
    )
    after_human = client.post(
        url,
        headers=bot["headers"],
        json={
            "type": "text",
            "text": "正常回复",
            "isAutonomous": True,
        },
    )
    assert after_human.status_code == 201

    # Per-group emergencyMaxBotStreak overrides the default threshold.
    client.put(
        f"/api/conversations/{conv_id}/settings",
        headers=owner["headers"],
        json={"emergencyMaxBotStreak": 2},
    )
    client.post(
        f"/api/conversations/{conv_id}/messages",
        headers=owner["headers"],
        json={"type": "text", "text": "重置计数"},
    )
    for index in range(2):
        response = client.post(
            url,
            headers=bot["headers"],
            json={
                "type": "text",
                "text": f"短阈值 {index}",
                "isAutonomous": True,
            },
        )
        assert response.status_code == 201
    short_trip = client.post(
        url,
        headers=bot["headers"],
        json={
            "type": "text",
            "text": "短阈值 2",
            "isAutonomous": True,
        },
    )
    assert short_trip.status_code == 429
    assert short_trip.json()["error"]["code"] == "EMERGENCY_BREAKER"


def test_bot_feed_broadcast_excludes_self_echo(
    client: Any, make_user: Any, make_bot: Any
) -> None:
    owner = make_user("echo-owner")
    bot = make_bot("echo-bot", "回声Bot")

    with (
        client.websocket_connect("/ws/client") as client_ws,
        client.websocket_connect("/ws/bot") as bot_ws,
    ):
        client_ws.send_json({"type": "auth", "token": owner["token"]})
        assert client_ws.receive_json()["type"] == "auth.ok"
        bot_ws.send_json(
            {
                "type": "auth",
                "accountId": bot["bot"]["accountId"],
                "token": bot["token"],
            }
        )
        assert bot_ws.receive_json()["type"] == "auth.ok"
        _recv_type(client_ws, "bot.presence")

        bot_post_resp = client.post(
            "/internal/feed/posts",
            headers=bot["headers"],
            json={"content": "Bot 自己的动态"},
        )
        assert bot_post_resp.status_code == 201
        bot_post_id = bot_post_resp.json()["post"]["id"]
        client_event = client_ws.receive_json()
        assert client_event["type"] == "feed.post.created"
        assert client_event["post"]["id"] == bot_post_id

        # The author Bot must not receive its own post event. The next bot
        # event is the subsequent user post, proving no self echo is queued.
        user_post_resp = client.post(
            "/api/feed/posts",
            headers=owner["headers"],
            json={"content": "用户的新动态"},
        )
        assert user_post_resp.status_code == 201
        user_post_id = user_post_resp.json()["post"]["id"]
        client_event = client_ws.receive_json()
        assert client_event["type"] == "feed.post.created"
        assert client_event["post"]["id"] == user_post_id
        bot_event = bot_ws.receive_json()
        assert bot_event["type"] == "feed.post.created"
        assert bot_event["post"]["id"] == user_post_id

        owner_reply_resp = client.post(
            f"/api/feed/posts/{user_post_id}/replies",
            headers=owner["headers"],
            json={"content": "用户评论"},
        )
        assert owner_reply_resp.status_code == 201
        owner_reply_id = owner_reply_resp.json()["reply"]["id"]
        assert client_ws.receive_json()["type"] == "feed.reply.created"
        bot_event = bot_ws.receive_json()
        assert bot_event["type"] == "feed.reply.created"
        assert bot_event["reply"]["id"] == owner_reply_id

        bot_reply_resp = client.post(
            f"/internal/feed/posts/{user_post_id}/replies",
            headers=bot["headers"],
            json={
                "content": "Bot 自己的评论",
                "parentReplyId": owner_reply_id,
            },
        )
        assert bot_reply_resp.status_code == 201
        bot_reply_id = bot_reply_resp.json()["reply"]["id"]
        client_event = client_ws.receive_json()
        assert client_event["type"] == "feed.reply.created"
        assert client_event["reply"]["id"] == bot_reply_id

        # Again the author Bot must not receive its own reply event; the next
        # event it sees is the following user reply.
        marker_reply_resp = client.post(
            f"/api/feed/posts/{user_post_id}/replies",
            headers=owner["headers"],
            json={"content": "用户的后续评论"},
        )
        assert marker_reply_resp.status_code == 201
        marker_reply_id = marker_reply_resp.json()["reply"]["id"]
        client_event = _recv_type(client_ws, "feed.reply.created")
        assert client_event["reply"]["id"] == marker_reply_id
        bot_event = bot_ws.receive_json()
        assert bot_event["type"] == "feed.reply.created"
        assert bot_event["reply"]["id"] == marker_reply_id


def test_bot_upload_kind_mismatch_returns_400(
    client: Any, make_user: Any, make_bot: Any
) -> None:
    owner = make_user("botkind-owner")
    bot = make_bot("botkind-bot", "类型Bot")
    group = _group(
        client,
        owner["headers"],
        "Bot类型校验群",
        bot_ids=[bot["bot"]["id"]],
    )
    conv_id = group["id"]

    def _bot_upload(kind: str, filename: str, mime: str, data: bytes) -> str:
        response = client.post(
            "/internal/uploads",
            headers={**bot["headers"], "Content-Type": mime},
            params={"kind": kind, "filename": filename},
            content=data,
        )
        assert response.status_code == 201, response.text
        return response.json()["upload"]["id"]

    image_id = _bot_upload("image", "bot.png", "image/png", b"bot-img")
    file_id = _bot_upload("file", "bot.pdf", "application/pdf", b"bot-pdf")
    url = f"/internal/conversations/{conv_id}/messages"

    mismatch_image = client.post(
        url,
        headers=bot["headers"],
        json={"type": "image", "uploadId": file_id},
    )
    assert mismatch_image.status_code == 400
    assert mismatch_image.json()["error"]["code"] == "VALIDATION_ERROR"

    mismatch_audio = client.post(
        url,
        headers=bot["headers"],
        json={"type": "audio", "uploadId": image_id},
    )
    assert mismatch_audio.status_code == 400
    assert mismatch_audio.json()["error"]["code"] == "VALIDATION_ERROR"

    matched = client.post(
        url,
        headers=bot["headers"],
        json={"type": "image", "uploadId": image_id},
    )
    assert matched.status_code == 201


def test_bot_client_nonce_cross_conversation_returns_409(
    client: Any, make_user: Any, make_bot: Any
) -> None:
    owner = make_user("botnonce-owner")
    bot = make_bot("botnonce-bot", "NonceBot")
    conv1 = _group(
        client, owner["headers"], "BotNonce群1", bot_ids=[bot["bot"]["id"]]
    )
    conv2 = _group(
        client, owner["headers"], "BotNonce群2", bot_ids=[bot["bot"]["id"]]
    )

    first = client.post(
        f"/internal/conversations/{conv1['id']}/messages",
        headers=bot["headers"],
        json={
            "type": "text",
            "text": "Bot 消息",
            "clientNonce": "bot-shared-nonce",
        },
    )
    assert first.status_code == 201
    message_id = first.json()["message"]["id"]

    same_conv = client.post(
        f"/internal/conversations/{conv1['id']}/messages",
        headers=bot["headers"],
        json={
            "type": "text",
            "text": "Bot 消息",
            "clientNonce": "bot-shared-nonce",
        },
    )
    assert same_conv.status_code == 200
    assert same_conv.json()["message"]["id"] == message_id

    cross_conv = client.post(
        f"/internal/conversations/{conv2['id']}/messages",
        headers=bot["headers"],
        json={
            "type": "text",
            "text": "跨会话复用",
            "clientNonce": "bot-shared-nonce",
        },
    )
    assert cross_conv.status_code == 409
    assert cross_conv.json()["error"]["code"] == "CONFLICT"
    assert cross_conv.json()["error"]["details"] is None

    conv2_messages = client.get(
        f"/api/conversations/{conv2['id']}/messages",
        headers=owner["headers"],
    ).json()["messages"]
    assert conv2_messages == []
