from __future__ import annotations

import json
import sqlite3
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


def _recv_type(ws: Any, event_type: str, attempts: int = 20) -> dict[str, Any]:
    for _ in range(attempts):
        event = ws.receive_json()
        if event.get("type") == event_type:
            return event
    raise AssertionError(f"did not receive {event_type}")


def test_health_login_profile_and_admin_permissions(
    client: Any,
    config: Any,
    admin_headers: dict[str, str],
    make_user: Any,
    make_bot: Any,
) -> None:
    health = client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["ok"] is True
    assert body["service"] == "clawchat"
    assert body["version"] == "2.2.0"
    assert isinstance(body["time"], int)

    bad_login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "wrong"}
    )
    assert bad_login.status_code == 401
    assert bad_login.json()["error"]["code"] == "UNAUTHORIZED"
    assert bad_login.json()["error"]["details"] is None

    me = client.get("/api/me", headers=admin_headers)
    assert me.status_code == 200
    assert me.json()["user"]["role"] == "admin"
    assert me.json()["user"]["username"] == config.admin_username

    no_auth = client.get("/api/me")
    assert no_auth.status_code == 401
    assert no_auth.json()["error"]["code"] == "UNAUTHORIZED"

    updated = client.put(
        "/api/me",
        headers=admin_headers,
        json={"displayName": "总管理员", "bio": "热爱社区"},
    )
    assert updated.status_code == 200
    assert updated.json()["user"]["displayName"] == "总管理员"
    assert updated.json()["user"]["bio"] == "热爱社区"

    alice = make_user("alice", "alice-password", "爱丽丝")
    assert alice["user"]["role"] == "user"
    users = client.get("/api/users", headers=alice["headers"]).json()["users"]
    assert {item["username"] for item in users} == {"admin", "alice"}

    duplicate = client.post(
        "/api/admin/users",
        headers=admin_headers,
        json={
            "username": "alice",
            "displayName": "重复",
            "password": "whatever",
        },
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "CONFLICT"

    forbidden_create = client.post(
        "/api/admin/users",
        headers=alice["headers"],
        json={
            "username": "bob",
            "displayName": "Bob",
            "password": "pw",
        },
    )
    assert forbidden_create.status_code == 403
    assert forbidden_create.json()["error"]["code"] == "FORBIDDEN"

    forbidden_bot = client.post(
        "/api/admin/bots",
        headers=alice["headers"],
        json={"accountId": "nope", "displayName": "No"},
    )
    assert forbidden_bot.status_code == 403

    bot = make_bot("xiaohe", "小禾", "爱听歌")
    bots = client.get("/api/bots", headers=alice["headers"]).json()["bots"]
    assert len(bots) == 1
    assert bots[0]["id"] == bot["bot"]["id"]
    assert bots[0]["accountId"] == "xiaohe"
    assert bots[0]["online"] is False
    duplicate_bot = client.post(
        "/api/admin/bots",
        headers=admin_headers,
        json={"accountId": "xiaohe", "displayName": "重复"},
    )
    assert duplicate_bot.status_code == 409


def test_direct_reuse_and_group_membership_isolation(
    client: Any,
    make_user: Any,
    make_bot: Any,
) -> None:
    owner = make_user("owner")
    member = make_user("member")
    outsider = make_user("outsider")
    bot = make_bot("helper", "小助手")

    direct = client.post(
        "/api/conversations",
        headers=owner["headers"],
        json={"type": "direct", "botIds": [bot["bot"]["id"]]},
    )
    assert direct.status_code == 201
    conv = direct.json()["conversation"]
    assert conv["type"] == "direct"
    assert {m["profile"]["id"] for m in conv["members"]} == {
        owner["user"]["id"],
        bot["bot"]["id"],
    }
    roles = {m["type"]: m["role"] for m in conv["members"]}
    assert roles["user"] == "owner"
    assert roles["bot"] == "member"

    reused = client.post(
        "/api/conversations",
        headers=owner["headers"],
        json={"type": "direct", "botIds": [bot["bot"]["id"]]},
    )
    assert reused.status_code == 200
    assert reused.json()["conversation"]["id"] == conv["id"]

    other_direct = client.post(
        "/api/conversations",
        headers=member["headers"],
        json={"type": "direct", "botIds": [bot["bot"]["id"]]},
    )
    assert other_direct.status_code == 201
    assert other_direct.json()["conversation"]["id"] != conv["id"]

    group = _group(
        client,
        owner["headers"],
        "深夜茶馆",
        user_ids=[member["user"]["id"]],
        bot_ids=[bot["bot"]["id"]],
    )
    group_id = group["id"]
    assert group["title"] == "深夜茶馆"
    assert group["settings"] == {
        "autonomyEnabled": True,
        "emergencyMaxBotStreak": 15,
    }
    assert len(group["members"]) == 3

    # Non-owner member cannot rename or add members or change settings.
    forbidden_patch = client.patch(
        f"/api/conversations/{group_id}",
        headers=member["headers"],
        json={"title": "篡改"},
    )
    assert forbidden_patch.status_code == 403
    forbidden_add = client.post(
        f"/api/conversations/{group_id}/members",
        headers=member["headers"],
        json={"userIds": [outsider["user"]["id"]]},
    )
    assert forbidden_add.status_code == 403
    forbidden_settings = client.put(
        f"/api/conversations/{group_id}/settings",
        headers=member["headers"],
        json={"autonomyEnabled": False},
    )
    assert forbidden_settings.status_code == 403

    patched = client.patch(
        f"/api/conversations/{group_id}",
        headers=owner["headers"],
        json={"title": "改名为夜聊"},
    )
    assert patched.status_code == 200
    assert patched.json()["conversation"]["title"] == "改名为夜聊"

    added = client.post(
        f"/api/conversations/{group_id}/members",
        headers=owner["headers"],
        json={"userIds": [outsider["user"]["id"]]},
    )
    assert added.status_code == 200
    assert len(added.json()["conversation"]["members"]) == 4

    non_member_messages = client.get(
        f"/api/conversations/{group_id}/messages",
        headers=outsider["headers"],
    )
    # outsider was just added; create another user who is definitely outside.
    stranger = make_user("stranger")
    denied = client.get(
        f"/api/conversations/{group_id}/messages",
        headers=stranger["headers"],
    )
    assert non_member_messages.status_code == 200
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "NOT_A_MEMBER"
    denied_settings = client.get(
        f"/api/conversations/{group_id}/settings",
        headers=stranger["headers"],
    )
    assert denied_settings.status_code == 403

    settings = client.get(
        f"/api/conversations/{group_id}/settings",
        headers=member["headers"],
    )
    assert settings.status_code == 200
    assert settings.json()["settings"]["autonomyEnabled"] is True
    updated_settings = client.put(
        f"/api/conversations/{group_id}/settings",
        headers=owner["headers"],
        json={"autonomyEnabled": False, "emergencyMaxBotStreak": 7},
    )
    assert updated_settings.status_code == 200
    assert updated_settings.json()["settings"] == {
        "autonomyEnabled": False,
        "emergencyMaxBotStreak": 7,
    }

    removed = client.delete(
        f"/api/conversations/{group_id}/members/user/{outsider['user']['id']}",
        headers=owner["headers"],
    )
    assert removed.status_code == 200
    assert len(removed.json()["conversation"]["members"]) == 3

    self_leave = client.delete(
        f"/api/conversations/{group_id}/members/user/{member['user']['id']}",
        headers=member["headers"],
    )
    assert self_leave.status_code == 200
    assert len(self_leave.json()["conversation"]["members"]) == 2
    after_leave = client.get(
        f"/api/conversations/{group_id}/messages",
        headers=member["headers"],
    )
    assert after_leave.status_code == 403


def test_messages_nonce_cursor_search_recall_and_ws(
    client: Any,
    admin_headers: dict[str, str],
    make_user: Any,
    make_bot: Any,
) -> None:
    owner = make_user("ms-owner")
    member = make_user("ms-member")
    outsider = make_user("ms-outsider")
    bot = make_bot("ms-bot", "小灯")
    group = _group(
        client,
        owner["headers"],
        "消息测试群",
        user_ids=[member["user"]["id"]],
        bot_ids=[bot["bot"]["id"]],
    )
    conv_id = group["id"]
    url = f"/api/conversations/{conv_id}/messages"

    with client.websocket_connect("/ws/client") as ws:
        ws.send_json({"type": "auth", "token": owner["token"]})
        assert ws.receive_json() == {
            "type": "auth.ok",
            "userId": owner["user"]["id"],
        }
        ws.send_json({"type": "ping"})
        pong = ws.receive_json()
        assert pong["type"] == "pong"
        assert isinstance(pong["time"], int)

        first = client.post(
            url,
            headers=owner["headers"],
            json={
                "type": "text",
                "text": "今晚去吃火锅吗？",
                "clientNonce": "nonce-1",
                "mentionedBotIds": [bot["bot"]["id"]],
            },
        )
        assert first.status_code == 201, first.text
        first_msg = first.json()["message"]
        assert first_msg["senderType"] == "user"
        assert first_msg["sender"]["id"] == owner["user"]["id"]
        assert first_msg["mentionedBotIds"] == [bot["bot"]["id"]]
        assert first_msg["deleted"] is False
        created_event = ws.receive_json()
        assert created_event["type"] == "message.created"
        assert created_event["message"]["id"] == first_msg["id"]

        # Idempotent retry returns 200, the same message and no extra broadcast.
        retry = client.post(
            url,
            headers=owner["headers"],
            json={
                "type": "text",
                "text": "今晚去吃火锅吗？",
                "clientNonce": "nonce-1",
            },
        )
        assert retry.status_code == 200
        assert retry.json()["message"]["id"] == first_msg["id"]

        second = client.post(
            url,
            headers=owner["headers"],
            json={"type": "text", "text": "needle in history"},
        )
        assert second.status_code == 201
        second_msg = second.json()["message"]
        assert ws.receive_json()["message"]["id"] == second_msg["id"]

        third = client.post(
            url,
            headers=member["headers"],
            json={
                "type": "text",
                "text": "好的马上到",
                "replyToId": first_msg["id"],
            },
        )
        assert third.status_code == 201
        third_msg = third.json()["message"]
        assert third_msg["replyToId"] == first_msg["id"]
        assert ws.receive_json()["message"]["id"] == third_msg["id"]

        all_messages = client.get(url, headers=owner["headers"]).json()
        assert [m["id"] for m in all_messages["messages"]] == [
            first_msg["id"],
            second_msg["id"],
            third_msg["id"],
        ]
        assert all_messages["hasMore"] is False

        after = client.get(
            url,
            headers=owner["headers"],
            params={
                "after": first_msg["createdAt"],
                "afterId": first_msg["id"],
            },
        ).json()
        assert [m["id"] for m in after["messages"]] == [
            second_msg["id"],
            third_msg["id"],
        ]

        before = client.get(
            url,
            headers=owner["headers"],
            params={"before": third_msg["createdAt"]},
        ).json()
        assert [m["id"] for m in before["messages"]] == [
            first_msg["id"],
            second_msg["id"],
        ]

        search = client.get(
            url,
            headers=owner["headers"],
            params={"q": "needle"},
        ).json()
        assert [m["id"] for m in search["messages"]] == [second_msg["id"]]

        outsider_list = client.get(url, headers=outsider["headers"])
        assert outsider_list.status_code == 403

        forbidden_delete = client.delete(
            f"{url}/{first_msg['id']}", headers=member["headers"]
        )
        assert forbidden_delete.status_code == 403

        recalled = client.delete(
            f"{url}/{first_msg['id']}", headers=owner["headers"]
        )
        assert recalled.status_code == 200
        recalled_body = recalled.json()
        assert recalled_body["messageId"] == first_msg["id"]
        assert isinstance(recalled_body["deletedAt"], int)
        deleted_event = _recv_type(ws, "message.deleted")
        assert deleted_event["conversationId"] == conv_id
        assert deleted_event["messageId"] == first_msg["id"]
        assert deleted_event["deletedAt"] == recalled_body["deletedAt"]

        after_delete = client.get(url, headers=owner["headers"]).json()
        placeholder = next(
            m for m in after_delete["messages"] if m["id"] == first_msg["id"]
        )
        assert placeholder["deleted"] is True
        assert placeholder["text"] is None
        assert placeholder["deletedAt"] == recalled_body["deletedAt"]

        # A global admin may retract another member's message.
        admin_delete = client.delete(
            f"{url}/{third_msg['id']}", headers=admin_headers
        )
        assert admin_delete.status_code == 200


def test_ws_auth_failure_and_timeout_codes(
    client: Any,
    make_user: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = make_user("ws-user")
    with client.websocket_connect("/ws/client") as ws:
        ws.send_json({"type": "auth", "token": "not-a-jwt"})
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_json()
        assert exc_info.value.code == 4003

    with client.websocket_connect("/ws/client") as ws:
        ws.send_json({"type": "auth", "token": user["token"]})
        assert ws.receive_json()["type"] == "auth.ok"

        monkeypatch.setattr("chat_server.ws_hub.AUTH_TIMEOUT_SECONDS", 0.05)
        with client.websocket_connect("/ws/client") as idle_ws:
            with pytest.raises(WebSocketDisconnect) as timeout_info:
                idle_ws.receive_json()
            assert timeout_info.value.code == 4001


def test_uploads_media_permissions_avatar_and_limits(
    client: Any,
    admin_headers: dict[str, str],
    make_user: Any,
    make_bot: Any,
) -> None:
    owner = make_user("up-owner")
    member = make_user("up-member")
    outsider = make_user("up-outsider")
    bot = make_bot("up-bot", "图图")

    upload_resp = client.post(
        "/api/uploads",
        headers={**owner["headers"], "Content-Type": "image/png"},
        params={"kind": "image", "filename": "photo.png"},
        content=b"\x89PNG-fake-image-bytes",
    )
    assert upload_resp.status_code == 201, upload_resp.text
    upload = upload_resp.json()["upload"]
    assert upload["kind"] == "image"
    assert upload["filename"] == "photo.png"
    assert upload["mimeType"] == "image/png"
    assert upload["sizeBytes"] == len(b"\x89PNG-fake-image-bytes")
    assert upload["url"] == f"/api/media/{upload['id']}"

    owner_media = client.get(upload["url"], headers=owner["headers"])
    assert owner_media.status_code == 200
    assert owner_media.content == b"\x89PNG-fake-image-bytes"
    assert owner_media.headers["content-type"].startswith("image/png")
    assert owner_media.headers["cache-control"] == "private, max-age=3600"

    outsider_media = client.get(upload["url"], headers=outsider["headers"])
    assert outsider_media.status_code in {403, 404}

    no_auth = client.get(upload["url"])
    assert no_auth.status_code == 401

    group = _group(
        client,
        owner["headers"],
        "图片群",
        user_ids=[member["user"]["id"]],
        bot_ids=[bot["bot"]["id"]],
    )
    msg = client.post(
        f"/api/conversations/{group['id']}/messages",
        headers=owner["headers"],
        json={
            "type": "image",
            "uploadId": upload["id"],
            "clientNonce": "img-1",
        },
    )
    assert msg.status_code == 201
    assert msg.json()["message"]["attachment"]["id"] == upload["id"]

    member_media = client.get(upload["url"], headers=member["headers"])
    assert member_media.status_code == 200
    assert member_media.content == b"\x89PNG-fake-image-bytes"
    outsider_after_message = client.get(
        upload["url"], headers=outsider["headers"]
    )
    assert outsider_after_message.status_code in {403, 404}

    multipart_upload = client.post(
        "/api/uploads",
        headers=owner["headers"],
        params={"kind": "image", "filename": "multi.jpg"},
        files={"file": ("multi.jpg", b"jpeg-bytes", "image/jpeg")},
    )
    assert multipart_upload.status_code == 201, multipart_upload.text
    assert multipart_upload.json()["upload"]["filename"] == "multi.jpg"
    assert multipart_upload.json()["upload"]["mimeType"] == "image/jpeg"

    # Avatar: all authenticated users may fetch /api/avatars/{id}.
    set_avatar = client.put(
        "/api/me",
        headers=owner["headers"],
        json={"avatarUploadId": upload["id"]},
    )
    assert set_avatar.status_code == 200
    assert (
        set_avatar.json()["user"]["avatarUrl"]
        == f"/api/avatars/{upload['id']}"
    )
    avatar = client.get(
        f"/api/avatars/{upload['id']}", headers=outsider["headers"]
    )
    assert avatar.status_code == 200
    assert avatar.content == b"\x89PNG-fake-image-bytes"

    admin_upload = client.post(
        "/api/uploads",
        headers={**admin_headers, "Content-Type": "image/jpeg"},
        params={"kind": "image", "filename": "bot.jpg"},
        content=b"bot-avatar",
    )
    assert admin_upload.status_code == 201
    admin_upload_id = admin_upload.json()["upload"]["id"]
    bot_avatar = client.put(
        f"/api/bots/{bot['bot']['id']}/avatar",
        headers=admin_headers,
        json={"avatarUploadId": admin_upload_id},
    )
    assert bot_avatar.status_code == 200
    assert (
        bot_avatar.json()["bot"]["avatarUrl"]
        == f"/api/avatars/{admin_upload_id}"
    )
    outsider_bot_avatar = client.put(
        f"/api/bots/{bot['bot']['id']}/avatar",
        headers=outsider["headers"],
        json={"avatarUploadId": upload["id"]},
    )
    assert outsider_bot_avatar.status_code == 403

    too_large = client.post(
        "/api/uploads",
        headers={**owner["headers"], "Content-Type": "application/octet-stream"},
        params={"kind": "file", "filename": "big.bin"},
        content=b"x" * (1024 * 1024 + 1),
    )
    assert too_large.status_code == 413
    assert too_large.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


def test_admin_cli_commands(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from chat_server import admin_cli

    monkeypatch.setenv("CLAWCHAT_DATA_DIR", str(tmp_path / "cli-data"))
    assert (
        admin_cli.main(
            [
                "create-bot",
                "--account-id",
                "cli-bot",
                "--display-name",
                "CLI Bot",
            ]
        )
        == 0
    )
    created_bot = json.loads(capsys.readouterr().out)
    assert created_bot["bot"]["accountId"] == "cli-bot"
    token = created_bot["token"]
    assert token
    bot_id = created_bot["bot"]["id"]

    assert admin_cli.main(["list-bots"]) == 0
    bots_out = json.loads(capsys.readouterr().out)
    assert [bot["accountId"] for bot in bots_out["bots"]] == ["cli-bot"]

    assert (
        admin_cli.main(
            [
                "create-user",
                "--username",
                "cli-user",
                "--password",
                "pw",
                "--display-name",
                "CLI User",
            ]
        )
        == 0
    )
    created_user = json.loads(capsys.readouterr().out)
    assert created_user["user"]["username"] == "cli-user"

    assert admin_cli.main(["reset-bot-token", "--bot-id", bot_id]) == 0
    reset_out = json.loads(capsys.readouterr().out)
    assert reset_out["token"] != token
    assert reset_out["botId"] == bot_id

    assert admin_cli.main(["list-users"]) == 0
    users_out = json.loads(capsys.readouterr().out)
    usernames = {user["username"] for user in users_out["users"]}
    assert {"admin", "cli-user"} <= usernames


def test_avatar_endpoint_rejects_private_media_and_allows_bound_avatars(
    client: Any, make_user: Any
) -> None:
    owner = make_user("av-owner")
    member = make_user("av-member")
    outsider = make_user("av-outsider")
    group = _group(
        client,
        owner["headers"],
        "头像隐私群",
        user_ids=[member["user"]["id"]],
    )

    upload = client.post(
        "/api/uploads",
        headers={**owner["headers"], "Content-Type": "image/png"},
        params={"kind": "image", "filename": "private.png"},
        content=b"private-group-image",
    ).json()["upload"]
    upload_id = upload["id"]
    sent = client.post(
        f"/api/conversations/{group['id']}/messages",
        headers=owner["headers"],
        json={
            "type": "image",
            "uploadId": upload_id,
            "clientNonce": "private-avatar-1",
        },
    )
    assert sent.status_code == 201

    # The owner and group members can access via /api/media, but only the
    # owner (or a bound avatar) may access through /api/avatars.
    assert (
        client.get(f"/api/media/{upload_id}", headers=member["headers"]).status_code
        == 200
    )
    assert (
        client.get(
            f"/api/avatars/{upload_id}", headers=owner["headers"]
        ).status_code
        == 200
    )
    member_avatar = client.get(
        f"/api/avatars/{upload_id}", headers=member["headers"]
    )
    assert member_avatar.status_code in {403, 404}
    outsider_media = client.get(
        f"/api/media/{upload_id}", headers=outsider["headers"]
    )
    assert outsider_media.status_code in {403, 404}
    outsider_avatar = client.get(
        f"/api/avatars/{upload_id}", headers=outsider["headers"]
    )
    assert outsider_avatar.status_code in {403, 404}

    # After binding as a user avatar, every logged-in user may fetch it.
    bound = client.put(
        "/api/me",
        headers=owner["headers"],
        json={"avatarUploadId": upload_id},
    )
    assert bound.status_code == 200
    public_avatar = client.get(
        f"/api/avatars/{upload_id}", headers=outsider["headers"]
    )
    assert public_avatar.status_code == 200
    assert public_avatar.content == b"private-group-image"

    # Conversation avatars are also recognized as bound avatar uploads.
    conv_upload = client.post(
        "/api/uploads",
        headers={**owner["headers"], "Content-Type": "image/png"},
        params={"kind": "image", "filename": "group-avatar.png"},
        content=b"group-avatar-image",
    ).json()["upload"]
    patched = client.patch(
        f"/api/conversations/{group['id']}",
        headers=owner["headers"],
        json={"avatarUploadId": conv_upload["id"]},
    )
    assert patched.status_code == 200
    conv_avatar = client.get(
        f"/api/avatars/{conv_upload['id']}", headers=outsider["headers"]
    )
    assert conv_avatar.status_code == 200
    assert conv_avatar.content == b"group-avatar-image"


def test_upload_kind_validation_for_avatars_and_messages(
    client: Any,
    admin_headers: dict[str, str],
    make_user: Any,
    make_bot: Any,
) -> None:
    owner = make_user("kind-owner")
    bot = make_bot("kind-bot", "类型Bot")
    group = _group(
        client,
        owner["headers"],
        "类型校验群",
        bot_ids=[bot["bot"]["id"]],
    )

    def _upload(
        kind: str, filename: str, mime: str, data: bytes
    ) -> dict[str, Any]:
        response = client.post(
            "/api/uploads",
            headers={**owner["headers"], "Content-Type": mime},
            params={"kind": kind, "filename": filename},
            content=data,
        )
        assert response.status_code == 201, response.text
        return response.json()["upload"]

    image = _upload("image", "pic.png", "image/png", b"img")
    file_upload = _upload("file", "doc.pdf", "application/pdf", b"pdf")
    audio = _upload("audio", "voice.mp3", "audio/mpeg", b"mp3")

    bad_user_avatar = client.put(
        "/api/me",
        headers=owner["headers"],
        json={"avatarUploadId": file_upload["id"]},
    )
    assert bad_user_avatar.status_code == 400
    assert bad_user_avatar.json()["error"]["code"] == "VALIDATION_ERROR"

    bad_bot_avatar = client.put(
        f"/api/bots/{bot['bot']['id']}/avatar",
        headers=admin_headers,
        json={"avatarUploadId": file_upload["id"]},
    )
    assert bad_bot_avatar.status_code == 400
    assert bad_bot_avatar.json()["error"]["code"] == "VALIDATION_ERROR"

    bad_conv_avatar = client.patch(
        f"/api/conversations/{group['id']}",
        headers=owner["headers"],
        json={"avatarUploadId": file_upload["id"]},
    )
    assert bad_conv_avatar.status_code == 400
    assert bad_conv_avatar.json()["error"]["code"] == "VALIDATION_ERROR"

    messages_url = f"/api/conversations/{group['id']}/messages"
    mismatches = [
        {"type": "image", "uploadId": file_upload["id"]},
        {"type": "audio", "uploadId": image["id"]},
        {"type": "file", "uploadId": audio["id"]},
    ]
    for body in mismatches:
        response = client.post(
            messages_url, headers=owner["headers"], json=body
        )
        assert response.status_code == 400, response.text
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"

    for body in (
        {"type": "image", "uploadId": image["id"]},
        {"type": "file", "uploadId": file_upload["id"]},
        {"type": "audio", "uploadId": audio["id"]},
    ):
        response = client.post(
            messages_url, headers=owner["headers"], json=body
        )
        assert response.status_code == 201, response.text

    # Non-image uploads cannot be served through the avatar endpoint.
    file_as_avatar = client.get(
        f"/api/avatars/{file_upload['id']}", headers=owner["headers"]
    )
    assert file_as_avatar.status_code in {403, 404}


def test_client_nonce_cross_conversation_returns_409(
    client: Any, make_user: Any, make_bot: Any
) -> None:
    owner = make_user("nonce-owner")
    bot = make_bot("nonce-bot", "NonceBot")
    conv1 = _group(
        client, owner["headers"], "Nonce群1", bot_ids=[bot["bot"]["id"]]
    )
    conv2 = _group(
        client, owner["headers"], "Nonce群2", bot_ids=[bot["bot"]["id"]]
    )

    first = client.post(
        f"/api/conversations/{conv1['id']}/messages",
        headers=owner["headers"],
        json={"type": "text", "text": "第一条", "clientNonce": "shared-nonce"},
    )
    assert first.status_code == 201
    message_id = first.json()["message"]["id"]

    same_conv = client.post(
        f"/api/conversations/{conv1['id']}/messages",
        headers=owner["headers"],
        json={"type": "text", "text": "第一条", "clientNonce": "shared-nonce"},
    )
    assert same_conv.status_code == 200
    assert same_conv.json()["message"]["id"] == message_id

    cross_conv = client.post(
        f"/api/conversations/{conv2['id']}/messages",
        headers=owner["headers"],
        json={"type": "text", "text": "跨会话复用", "clientNonce": "shared-nonce"},
    )
    assert cross_conv.status_code == 409
    assert cross_conv.json()["error"]["code"] == "CONFLICT"
    assert cross_conv.json()["error"]["details"] is None

    conv2_messages = client.get(
        f"/api/conversations/{conv2['id']}/messages",
        headers=owner["headers"],
    ).json()["messages"]
    assert conv2_messages == []


def test_user_online_status_reflects_websocket_presence(
    client: Any, make_user: Any
) -> None:
    alice = make_user("online-alice")
    bob = make_user("online-bob")
    assert alice["user"]["online"] is False

    me_before = client.get("/api/me", headers=alice["headers"]).json()["user"]
    assert me_before["online"] is False
    users_before = client.get(
        "/api/users", headers=bob["headers"]
    ).json()["users"]
    alice_before = next(
        user for user in users_before if user["id"] == alice["user"]["id"]
    )
    assert alice_before["online"] is False

    group = _group(
        client,
        alice["headers"],
        "在线状态群",
        user_ids=[bob["user"]["id"]],
    )
    conv_id = group["id"]
    initial_members = {
        member["profile"]["id"]: member["profile"]["online"]
        for member in group["members"]
        if member["type"] == "user"
    }
    assert initial_members[alice["user"]["id"]] is False
    assert initial_members[bob["user"]["id"]] is False

    with client.websocket_connect("/ws/client") as ws:
        ws.send_json({"type": "auth", "token": alice["token"]})
        assert ws.receive_json()["type"] == "auth.ok"

        me_online = client.get(
            "/api/me", headers=alice["headers"]
        ).json()["user"]
        assert me_online["online"] is True

        users_online = client.get(
            "/api/users", headers=bob["headers"]
        ).json()["users"]
        alice_online = next(
            user
            for user in users_online
            if user["id"] == alice["user"]["id"]
        )
        assert alice_online["online"] is True

        conversations = client.get(
            "/api/conversations", headers=alice["headers"]
        ).json()["conversations"]
        conversation = next(c for c in conversations if c["id"] == conv_id)
        member_states = {
            member["profile"]["id"]: member["profile"]["online"]
            for member in conversation["members"]
            if member["type"] == "user"
        }
        assert member_states[alice["user"]["id"]] is True
        assert member_states[bob["user"]["id"]] is False

        message = client.post(
            f"/api/conversations/{conv_id}/messages",
            headers=alice["headers"],
            json={"type": "text", "text": "我在线发的消息"},
        )
        assert message.status_code == 201
        assert message.json()["message"]["sender"]["online"] is True

    me_offline = client.get(
        "/api/me", headers=alice["headers"]
    ).json()["user"]
    assert me_offline["online"] is False
    users_offline = client.get(
        "/api/users", headers=bob["headers"]
    ).json()["users"]
    alice_offline = next(
        user
        for user in users_offline
        if user["id"] == alice["user"]["id"]
    )
    assert alice_offline["online"] is False
    history = client.get(
        f"/api/conversations/{conv_id}/messages",
        headers=bob["headers"],
    ).json()["messages"]
    assert history[-1]["sender"]["online"] is False


def test_app_shutdown_closes_database(tmp_path: Any) -> None:
    cfg = ServerConfig(
        data_dir=tmp_path / "shutdown-data",
        jwt_secret="shutdown-secret-at-least-32-chars-long",
        admin_username="admin",
        admin_password="pw",
    )
    application = create_app(cfg)
    with TestClient(application) as test_client:
        assert test_client.get("/health").status_code == 200
    with pytest.raises(sqlite3.ProgrammingError):
        application.state.db.conn.execute("SELECT 1")
