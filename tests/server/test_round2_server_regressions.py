from __future__ import annotations

from typing import Any

from starlette.websockets import WebSocketDisconnect, WebSocketState

from chat_server.group_coord import GroupCoordinator


class _FakeWebSocket:
    """Minimal WebSocket double for deterministic hub tests."""

    def __init__(self, frames: list[dict[str, Any]] | None = None) -> None:
        self.frames = list(frames or [])
        self.sent: list[dict[str, Any]] = []
        self.application_state = WebSocketState.CONNECTED

    async def accept(self) -> None:
        return

    async def receive_json(self) -> Any:
        if not self.frames:
            raise WebSocketDisconnect(code=1000)
        return self.frames.pop(0)

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        del code, reason
        self.application_state = WebSocketState.DISCONNECTED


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


def _member_ids(conversation: dict[str, Any]) -> set[str]:
    return {
        str(member["profile"]["id"]) for member in conversation["members"]
    }


def test_remove_member_direct_rejected_and_owner_protected(
    client: Any,
    app: Any,
    make_user: Any,
    make_bot: Any,
    admin_headers: dict[str, str],
) -> None:
    owner = make_user("r2-owner")
    member = make_user("r2-member")
    outsider = make_user("r2-outsider")
    bot = make_bot("r2-bot", "小禾")

    direct = client.post(
        "/api/conversations",
        headers=owner["headers"],
        json={"type": "direct", "botIds": [bot["bot"]["id"]]},
    )
    assert direct.status_code == 201
    direct_id = direct.json()["conversation"]["id"]

    remove_bot = client.delete(
        f"/api/conversations/{direct_id}/members/bot/{bot['bot']['id']}",
        headers=owner["headers"],
    )
    assert remove_bot.status_code == 400
    assert remove_bot.json()["error"]["code"] == "VALIDATION_ERROR"
    assert remove_bot.json()["error"]["message"] == "私聊不支持移除或退出成员"

    self_leave_direct = client.delete(
        f"/api/conversations/{direct_id}/members/user/{owner['user']['id']}",
        headers=owner["headers"],
    )
    assert self_leave_direct.status_code == 400
    assert (
        self_leave_direct.json()["error"]["message"]
        == "私聊不支持移除或退出成员"
    )

    group = _group(
        client,
        owner["headers"],
        "群主保护测试群",
        user_ids=[member["user"]["id"], outsider["user"]["id"]],
    )
    group_id = group["id"]

    # Promote member to group admin directly in SQLite (no public promote API).
    db = app.state.db
    with db._db_lock, db.conn:
        db.conn.execute(
            "UPDATE conversation_members SET member_role = 'admin' "
            "WHERE conversation_id = ? AND member_type = 'user' "
            "AND member_id = ?",
            (group_id, member["user"]["id"]),
        )

    denied = client.delete(
        f"/api/conversations/{group_id}/members/user/{owner['user']['id']}",
        headers=member["headers"],
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "FORBIDDEN"
    assert denied.json()["error"]["message"] == "不能移除群主"

    conversations = client.get(
        "/api/conversations", headers=owner["headers"]
    ).json()["conversations"]
    current = next(conv for conv in conversations if conv["id"] == group_id)
    assert owner["user"]["id"] in _member_ids(current)

    # Group admin can still remove a normal member.
    removed = client.delete(
        f"/api/conversations/{group_id}/members/user/{outsider['user']['id']}",
        headers=member["headers"],
    )
    assert removed.status_code == 200
    assert outsider["user"]["id"] not in _member_ids(
        removed.json()["conversation"]
    )

    # System admin is allowed to remove the group owner.
    admin_removed = client.delete(
        f"/api/conversations/{group_id}/members/user/{owner['user']['id']}",
        headers=admin_headers,
    )
    assert admin_removed.status_code == 200
    assert owner["user"]["id"] not in _member_ids(
        admin_removed.json()["conversation"]
    )

    # Owner self-leave remains allowed (it is not "removing the owner").
    owner2 = make_user("r2-owner2")
    group2 = _group(client, owner2["headers"], "群主自退测试群")
    leave = client.delete(
        f"/api/conversations/{group2['id']}/members/user/"
        f"{owner2['user']['id']}",
        headers=owner2["headers"],
    )
    assert leave.status_code == 200
    assert owner2["user"]["id"] not in _member_ids(
        leave.json()["conversation"]
    )


def test_coordinator_clear_bot_in_flight_across_conversations() -> None:
    coord = GroupCoordinator(15)
    coord.set_typing("c1", "b1", True, ttl_seconds=30, display_name="小禾")
    coord.set_typing("c1", "b2", True, ttl_seconds=30, display_name="阿周")
    coord.set_typing("c2", "b1", True, ttl_seconds=30, display_name="小禾")

    affected = coord.clear_bot_in_flight("b1")
    assert sorted(affected) == ["c1", "c2"]
    assert [
        speaker["botId"] for speaker in coord.get_in_flight_speakers("c1")
    ] == ["b2"]
    assert coord.get_in_flight_speakers("c2") == []
    assert coord.clear_bot_in_flight("nonexistent") == []


async def test_bot_ws_disconnect_clears_in_flight_and_broadcasts_typing_stop(
    client: Any,
    app: Any,
    make_user: Any,
    make_bot: Any,
) -> None:
    owner = make_user("ws-r2-owner")
    bot = make_bot("ws-r2-bot", "小禾")
    group = _group(
        client,
        owner["headers"],
        "断线清理群",
        bot_ids=[bot["bot"]["id"]],
    )
    conv_id = group["id"]
    bot_id = bot["bot"]["id"]
    hub = app.state.hub
    coord = app.state.coord
    assert hub.coord is coord

    client_ws = _FakeWebSocket()
    hub._register_client(owner["user"]["id"], client_ws)
    coord.set_typing(
        conv_id,
        bot_id,
        True,
        ttl_seconds=10,
        display_name="小禾",
    )
    assert any(
        speaker["botId"] == bot_id
        for speaker in coord.get_in_flight_speakers(conv_id)
    )

    bot_ws = _FakeWebSocket(
        [
            {
                "type": "auth",
                "accountId": bot["bot"]["accountId"],
                "token": bot["token"],
            }
        ]
    )
    # Receives auth frame, sends auth.ok/presence, then hits WebSocketDisconnect
    # on the next receive and runs the hub finally cleanup path deterministically.
    await hub.handle_bot(bot_ws)

    assert any(event.get("type") == "auth.ok" for event in bot_ws.sent)
    presence_true = [
        event
        for event in client_ws.sent
        if event.get("type") == "bot.presence"
        and event.get("online") is True
    ]
    presence_false = [
        event
        for event in client_ws.sent
        if event.get("type") == "bot.presence"
        and event.get("online") is False
    ]
    assert presence_true and presence_false
    stopped_events = [
        event
        for event in client_ws.sent
        if event.get("type") == "typing.status"
        and event.get("isTyping") is False
    ]
    assert stopped_events == [
        {
            "type": "typing.status",
            "conversationId": conv_id,
            "actorType": "bot",
            "actorId": bot_id,
            "displayName": "小禾",
            "isTyping": False,
        }
    ]
    assert coord.get_in_flight_speakers(conv_id) == []
    state_after = client.get(
        f"/internal/conversations/{conv_id}/state",
        headers=bot["headers"],
    ).json()
    assert all(
        speaker["botId"] != bot_id
        for speaker in state_after["inFlightSpeakers"]
    )
    hub._remove_client_socket(client_ws)


def test_feed_upload_validation_rejects_non_image_and_over_nine(
    client: Any,
    make_user: Any,
) -> None:
    author = make_user("feed-r2-author")
    file_upload = client.post(
        "/api/uploads",
        headers={**author["headers"], "Content-Type": "text/plain"},
        params={"kind": "file", "filename": "note.txt"},
        content=b"not-an-image",
    )
    assert file_upload.status_code == 201
    file_id = file_upload.json()["upload"]["id"]

    normal_post = client.post(
        "/api/feed/posts",
        headers=author["headers"],
        json={"content": "正常动态"},
    )
    assert normal_post.status_code == 201
    post_id = normal_post.json()["post"]["id"]

    bad_post = client.post(
        "/api/feed/posts",
        headers=author["headers"],
        json={"content": "带文件的动态", "uploadIds": [file_id]},
    )
    assert bad_post.status_code == 400
    assert bad_post.json()["error"]["code"] == "VALIDATION_ERROR"
    assert bad_post.json()["error"]["message"] == "动态附件仅支持图片"

    bad_reply = client.post(
        f"/api/feed/posts/{post_id}/replies",
        headers=author["headers"],
        json={"content": "带文件的评论", "uploadIds": [file_id]},
    )
    assert bad_reply.status_code == 400
    assert bad_reply.json()["error"]["code"] == "VALIDATION_ERROR"
    assert bad_reply.json()["error"]["message"] == "动态附件仅支持图片"

    image_ids: list[str] = []
    for index in range(10):
        upload = client.post(
            "/api/uploads",
            headers={**author["headers"], "Content-Type": "image/png"},
            params={"kind": "image", "filename": f"pic-{index}.png"},
            content=b"image-bytes",
        )
        assert upload.status_code == 201
        image_ids.append(upload.json()["upload"]["id"])

    too_many = client.post(
        "/api/feed/posts",
        headers=author["headers"],
        json={"content": "十张图片", "uploadIds": image_ids},
    )
    assert too_many.status_code == 400
    assert too_many.json()["error"]["code"] == "VALIDATION_ERROR"
    assert too_many.json()["error"]["message"] == "单条动态最多附带 9 张图片"

    nine_post = client.post(
        "/api/feed/posts",
        headers=author["headers"],
        json={"content": "九张图片", "uploadIds": image_ids[:9]},
    )
    assert nine_post.status_code == 201
    assert len(nine_post.json()["post"]["attachments"]) == 9
