from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from chat_server.app import create_app
from chat_server.config import ServerConfig

TZ = "Asia/Shanghai"


def _login(client: TestClient, username: str, password: str) -> str:
    resp = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["accessToken"])


@pytest.fixture()
def env(tmp_path: Path) -> Any:
    cfg = ServerConfig(
        data_dir=tmp_path / "data",
        jwt_secret="offline-sync-test-secret-key-at-least-32",
        admin_username="admin",
        admin_password="admin-password",
        default_timezone=TZ,
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        token = _login(client, "admin", "admin-password")
        admin_headers = {"Authorization": f"Bearer {token}"}
        yield SimpleNamespace(
            client=client,
            app=app,
            config=cfg,
            admin_headers=admin_headers,
        )


def _make_user(env: Any, username: str, display_name: str) -> dict[str, Any]:
    resp = env.client.post(
        "/api/admin/users",
        headers=env.admin_headers,
        json={
            "username": username,
            "displayName": display_name,
            "password": "user-password",
        },
    )
    assert resp.status_code == 201, resp.text
    token = _login(env.client, username, "user-password")
    return {
        "id": resp.json()["user"]["id"],
        "username": username,
        "headers": {"Authorization": f"Bearer {token}"},
    }


def _make_bot(
    env: Any, account_id: str, display_name: str
) -> dict[str, Any]:
    resp = env.client.post(
        "/api/admin/bots",
        headers=env.admin_headers,
        json={"accountId": account_id, "displayName": display_name},
    )
    assert resp.status_code == 201, resp.text
    payload = resp.json()
    return {
        "id": payload["bot"]["id"],
        "accountId": account_id,
        "headers": {
            "X-Bot-Account": account_id,
            "Authorization": f"Bearer {payload['token']}",
        },
    }


def _create_conversation(
    env: Any,
    *,
    conv_type: str,
    title: str | None = None,
    user_ids: list[str] | None = None,
    bot_ids: list[str] | None = None,
    headers: dict[str, str] | None = None,
) -> str:
    resp = env.client.post(
        "/api/conversations",
        headers=headers or env.admin_headers,
        json={
            "type": conv_type,
            "title": title,
            "userIds": user_ids or [],
            "botIds": bot_ids or [],
        },
    )
    assert resp.status_code in {200, 201}, resp.text
    return str(resp.json()["conversation"]["id"])


def _send_user_message(
    env: Any,
    user: dict[str, Any],
    conv_id: str,
    text: str,
    *,
    mentioned_bot_ids: list[str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"type": "text", "text": text}
    if mentioned_bot_ids:
        payload["mentionedBotIds"] = mentioned_bot_ids
    resp = env.client.post(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        json=payload,
    )
    assert resp.status_code in {200, 201}, resp.text
    return resp.json()["message"]


def _send_bot_message(
    env: Any, bot: dict[str, Any], conv_id: str, text: str
) -> dict[str, Any]:
    resp = env.client.post(
        f"/internal/conversations/{conv_id}/messages",
        headers=bot["headers"],
        json={"type": "text", "text": text},
    )
    assert resp.status_code in {200, 201}, resp.text
    return resp.json()["message"]


def _insert_raw_message(
    env: Any,
    *,
    message_id: str,
    conv_id: str,
    sender_type: str,
    sender_id: str,
    text: str,
    created_at: int,
    mentioned_bot_ids: list[str] | None = None,
    deleted_at: int | None = None,
    deleted_by_type: str | None = None,
    deleted_by_id: str | None = None,
) -> None:
    db = env.app.state.db
    with db.conn:
        db.conn.execute(
            "INSERT INTO messages("
            "id, conversation_id, sender_type, sender_id, message_type, "
            "text, upload_id, reply_to_id, mentioned_bot_ids, card_json, "
            "client_nonce, deleted_at, deleted_by_type, deleted_by_id, "
            "created_at) VALUES (?, ?, ?, ?, 'text', ?, NULL, NULL, ?, "
            "NULL, NULL, ?, ?, ?, ?)",
            (
                message_id,
                conv_id,
                sender_type,
                sender_id,
                text,
                json.dumps(mentioned_bot_ids or []),
                deleted_at,
                deleted_by_type,
                deleted_by_id,
                created_at,
            ),
        )


def test_bot_catchup_only_direct_and_mentions_with_cursor(
    env: Any,
) -> None:
    client = env.client
    user = _make_user(env, "catch-user", "王同学")
    bot = _make_bot(env, "catch-bot", "苏禾")
    other_bot = _make_bot(env, "catch-other", "南枝")
    direct_id = _create_conversation(
        env,
        conv_type="direct",
        bot_ids=[bot["id"]],
        headers=user["headers"],
    )
    group_id = _create_conversation(
        env,
        conv_type="group",
        title="离线补收群",
        user_ids=[user["id"]],
        bot_ids=[bot["id"], other_bot["id"]],
    )
    direct_msg = _send_user_message(
        env, user, direct_id, "离线期间的私聊"
    )
    plain_group_msg = _send_user_message(
        env, user, group_id, "普通群聊不点名"
    )
    mentioned_msg = _send_user_message(
        env,
        user,
        group_id,
        "@苏禾 看这里",
        mentioned_bot_ids=[bot["id"]],
    )
    own_bot_msg = _send_bot_message(
        env, bot, group_id, "Bot 自己发的不补收"
    )
    deleted_msg = _send_user_message(
        env, user, direct_id, "这条会被撤回"
    )
    delete_resp = client.delete(
        f"/api/conversations/{direct_id}/messages/{deleted_msg['id']}",
        headers=user["headers"],
    )
    assert delete_resp.status_code == 200, delete_resp.text

    # sinceTs=0 without cursor never pulls full history.
    zero = client.get(
        "/internal/messages/catchup",
        headers=bot["headers"],
        params={"sinceTs": 0},
    )
    assert zero.status_code == 200, zero.text
    zero_body = zero.json()
    assert zero_body["messages"] == []
    assert zero_body["hasMore"] is False
    assert isinstance(zero_body["serverNow"], int)

    # Positive cursor returns only direct + explicit @ messages in order.
    first = client.get(
        "/internal/messages/catchup",
        headers=bot["headers"],
        params={"sinceTs": 1, "limit": 50},
    )
    assert first.status_code == 200, first.text
    body = first.json()
    items = body["messages"]
    returned_ids = [item["message"]["id"] for item in items]
    assert direct_msg["id"] in returned_ids
    assert mentioned_msg["id"] in returned_ids
    assert plain_group_msg["id"] not in returned_ids
    assert own_bot_msg["id"] not in returned_ids
    assert deleted_msg["id"] not in returned_ids
    ordered = sorted(
        items,
        key=lambda item: (
            int(item["message"]["createdAt"]),
            str(item["message"]["id"]),
        ),
    )
    assert returned_ids == [item["message"]["id"] for item in ordered]
    for item in items:
        message = item["message"]
        conversation = item["conversation"]
        for key in (
            "id",
            "conversationId",
            "senderType",
            "senderId",
            "senderName",
            "type",
            "text",
            "mentionedBotIds",
            "replyToId",
            "createdAt",
            "upload",
        ):
            assert key in message, key
        for key in ("id", "type", "title"):
            assert key in conversation, key
        if message["id"] == mentioned_msg["id"]:
            assert item["groupContext"]["wasMentioned"] is True
        if message["id"] == direct_msg["id"]:
            assert item["groupContext"]["wasMentioned"] is False

    last = ordered[-1]["message"]
    next_page = client.get(
        "/internal/messages/catchup",
        headers=bot["headers"],
        params={
            "sinceTs": int(last["createdAt"]),
            "sinceId": str(last["id"]),
        },
    )
    assert next_page.status_code == 200, next_page.text
    assert next_page.json()["messages"] == []

    limited = client.get(
        "/internal/messages/catchup",
        headers=bot["headers"],
        params={"sinceTs": 1, "limit": 1},
    )
    assert limited.status_code == 200, limited.text
    limited_body = limited.json()
    assert len(limited_body["messages"]) == 1
    assert limited_body["hasMore"] is True


def test_user_and_bot_deletion_sync_membership_and_cursor(
    env: Any,
) -> None:
    client = env.client
    user = _make_user(env, "del-user", "王同学")
    outsider = _make_user(env, "del-outsider", "路人")
    bot = _make_bot(env, "del-bot", "苏禾")
    other_bot = _make_bot(env, "del-other", "南枝")
    conv_id = _create_conversation(
        env,
        conv_type="group",
        title="撤回同步群",
        user_ids=[user["id"]],
        bot_ids=[bot["id"]],
    )
    first = _send_user_message(env, user, conv_id, "第一条将被撤回")
    second = _send_user_message(env, user, conv_id, "第二条保留")
    assert second["id"]
    deleted = client.delete(
        f"/api/conversations/{conv_id}/messages/{first['id']}",
        headers=user["headers"],
    )
    assert deleted.status_code == 200, deleted.text
    deleted_at = int(deleted.json()["deletedAt"])

    user_del = client.get(
        "/api/messages/deletions",
        headers=user["headers"],
        params={"sinceTs": 1},
    )
    assert user_del.status_code == 200, user_del.text
    user_items = user_del.json()["deletions"]
    assert any(
        item["messageId"] == first["id"]
        and item["conversationId"] == conv_id
        and item["deletedAt"] == deleted_at
        and item["deletedByType"] == "user"
        and item["deletedById"] == user["id"]
        for item in user_items
    )

    bot_del = client.get(
        "/internal/messages/deletions",
        headers=bot["headers"],
        params={"sinceTs": 1},
    )
    assert bot_del.status_code == 200, bot_del.text
    bot_items = bot_del.json()["deletions"]
    assert any(
        item["messageId"] == first["id"]
        and item["conversationId"] == conv_id
        and item["deletedAt"] == deleted_at
        for item in bot_items
    )

    after_cursor = client.get(
        "/api/messages/deletions",
        headers=user["headers"],
        params={"sinceTs": deleted_at, "sinceId": first["id"]},
    )
    assert after_cursor.status_code == 200, after_cursor.text
    assert after_cursor.json()["deletions"] == []

    # Non-member cannot query a specific conversation's deletions.
    forbidden = client.get(
        "/api/messages/deletions",
        headers=outsider["headers"],
        params={"sinceTs": 1, "conversationId": conv_id},
    )
    assert forbidden.status_code == 403, forbidden.text
    outsider_all = client.get(
        "/api/messages/deletions",
        headers=outsider["headers"],
        params={"sinceTs": 1},
    )
    assert outsider_all.status_code == 200
    assert all(
        item["conversationId"] != conv_id
        for item in outsider_all.json()["deletions"]
    )
    other_bot_del = client.get(
        "/internal/messages/deletions",
        headers=other_bot["headers"],
        params={"sinceTs": 1},
    )
    assert other_bot_del.status_code == 200
    assert all(
        item["conversationId"] != conv_id
        for item in other_bot_del.json()["deletions"]
    )

    # Deleted-at index exists on new and migrated DBs.
    row = env.app.state.db.conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' "
        "AND name = 'idx_messages_deleted_at'"
    ).fetchone()
    assert row is not None
