from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from chat_server.app import create_app
from chat_server.auth import hash_password
from chat_server.cards import build_card_view, validate_card
from chat_server.config import ServerConfig
from chat_server.errors import ApiError
from chat_server.runtime_bridge import RuntimeBusBridge


def _recv_type(ws: Any, event_type: str, attempts: int = 60) -> dict[str, Any]:
    for _ in range(attempts):
        event = ws.receive_json()
        if event.get("type") == event_type:
            return event
    raise AssertionError(f"did not receive {event_type}")


def _recv_matching(
    ws: Any, event_type: str, predicate: Any, attempts: int = 80
) -> dict[str, Any]:
    for _ in range(attempts):
        event = ws.receive_json()
        if event.get("type") == event_type and predicate(event):
            return event
    raise AssertionError(f"did not receive matching {event_type}")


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


def _direct(
    client: Any,
    headers: dict[str, str],
    *,
    user_ids: list[str] | None = None,
    bot_ids: list[str] | None = None,
) -> dict[str, Any]:
    response = client.post(
        "/api/conversations",
        headers=headers,
        json={
            "type": "direct",
            "userIds": user_ids or [],
            "botIds": bot_ids or [],
        },
    )
    assert response.status_code in {200, 201}, response.text
    return response.json()["conversation"]


_OLD_SCHEMA = """
CREATE TABLE users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    bio TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('admin', 'user')),
    avatar_upload_id TEXT,
    timezone TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE TABLE bots (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    bio TEXT NOT NULL DEFAULT '',
    token_hash TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    avatar_upload_id TEXT,
    profile_source TEXT NOT NULL DEFAULT 'config',
    bio_source TEXT NOT NULL DEFAULT 'config',
    created_at INTEGER NOT NULL
);
CREATE TABLE conversations (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL CHECK(type IN ('direct', 'group')),
    title TEXT,
    direct_key TEXT UNIQUE,
    avatar_upload_id TEXT,
    created_by TEXT NOT NULL REFERENCES users(id),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE conversation_members (
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    member_type TEXT NOT NULL CHECK(member_type IN ('user', 'bot')),
    member_id TEXT NOT NULL,
    member_role TEXT NOT NULL DEFAULT 'member' CHECK(member_role IN ('owner', 'admin', 'member')),
    joined_at INTEGER NOT NULL,
    PRIMARY KEY (conversation_id, member_type, member_id)
);
CREATE TABLE group_settings (
    conversation_id TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
    autonomy_enabled INTEGER NOT NULL DEFAULT 1,
    emergency_max_bot_streak INTEGER NOT NULL DEFAULT 15,
    updated_at INTEGER NOT NULL
);
CREATE TABLE uploads (
    id TEXT PRIMARY KEY,
    owner_type TEXT NOT NULL CHECK(owner_type IN ('user', 'bot')),
    owner_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('image', 'file', 'audio')),
    filename TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    width INTEGER,
    height INTEGER,
    storage_name TEXT NOT NULL UNIQUE,
    created_at INTEGER NOT NULL
);
CREATE TABLE messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    sender_type TEXT NOT NULL CHECK(sender_type IN ('user', 'bot')),
    sender_id TEXT NOT NULL,
    message_type TEXT NOT NULL CHECK(message_type IN ('text', 'image', 'file', 'audio')),
    text TEXT,
    upload_id TEXT REFERENCES uploads(id),
    reply_to_id TEXT REFERENCES messages(id),
    mentioned_bot_ids TEXT NOT NULL DEFAULT '[]',
    client_nonce TEXT,
    deleted_at INTEGER,
    deleted_by_type TEXT,
    deleted_by_id TEXT,
    created_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX idx_messages_nonce
    ON messages(sender_type, sender_id, client_nonce)
    WHERE client_nonce IS NOT NULL;
CREATE INDEX idx_messages_cursor
    ON messages(conversation_id, created_at, id);
CREATE TABLE feed_posts (
    id TEXT PRIMARY KEY,
    author_type TEXT NOT NULL CHECK(author_type IN ('user', 'bot')),
    author_id TEXT NOT NULL,
    content TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '[]',
    upload_ids TEXT NOT NULL DEFAULT '[]',
    like_count INTEGER NOT NULL DEFAULT 0,
    reply_count INTEGER NOT NULL DEFAULT 0,
    last_reply_at INTEGER,
    deleted_at INTEGER,
    created_at INTEGER NOT NULL
);
CREATE TABLE feed_likes (
    post_id TEXT NOT NULL REFERENCES feed_posts(id) ON DELETE CASCADE,
    actor_type TEXT NOT NULL CHECK(actor_type IN ('user', 'bot')),
    actor_id TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (post_id, actor_type, actor_id)
);
CREATE TABLE feed_replies (
    id TEXT PRIMARY KEY,
    post_id TEXT NOT NULL REFERENCES feed_posts(id) ON DELETE CASCADE,
    author_type TEXT NOT NULL CHECK(author_type IN ('user', 'bot')),
    author_id TEXT NOT NULL,
    parent_reply_id TEXT REFERENCES feed_replies(id),
    content TEXT NOT NULL,
    upload_ids TEXT NOT NULL DEFAULT '[]',
    deleted_at INTEGER,
    created_at INTEGER NOT NULL
);
"""


def test_v23_old_messages_check_migration_preserves_data_and_allows_card(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "old-data"
    data_dir.mkdir()
    db_path = data_dir / "chat.sqlite"
    admin_id = "old-admin"
    conn = sqlite3.connect(db_path)
    conn.executescript(_OLD_SCHEMA)
    conn.execute(
        "INSERT INTO users (id, username, display_name, bio, password_hash, "
        "role, avatar_upload_id, timezone, created_at) "
        "VALUES (?, ?, ?, '', ?, 'admin', NULL, '', ?)",
        (
            admin_id,
            "admin",
            "旧管理员",
            hash_password("admin-password"),
            100,
        ),
    )
    conn.execute(
        "INSERT INTO conversations (id, type, title, direct_key, "
        "avatar_upload_id, created_by, created_at, updated_at) "
        "VALUES (?, 'group', ?, NULL, NULL, ?, ?, ?)",
        ("old-conv", "旧群", admin_id, 100, 100),
    )
    conn.execute(
        "INSERT INTO conversation_members (conversation_id, member_type, "
        "member_id, member_role, joined_at) VALUES (?, 'user', ?, 'owner', ?)",
        ("old-conv", admin_id, 100),
    )
    conn.execute(
        "INSERT INTO group_settings (conversation_id, autonomy_enabled, "
        "emergency_max_bot_streak, updated_at) VALUES (?, 1, 15, ?)",
        ("old-conv", 100),
    )
    conn.execute(
        "INSERT INTO messages (id, conversation_id, sender_type, sender_id, "
        "message_type, text, upload_id, reply_to_id, mentioned_bot_ids, "
        "client_nonce, deleted_at, deleted_by_type, deleted_by_id, "
        "created_at) VALUES (?, ?, 'user', ?, 'text', ?, NULL, NULL, '[]', "
        "NULL, NULL, NULL, NULL, ?)",
        ("old-msg", "old-conv", admin_id, "旧库里的历史消息", 1000),
    )
    conn.execute(
        "INSERT INTO feed_posts (id, author_type, author_id, content, tags, "
        "upload_ids, like_count, reply_count, last_reply_at, deleted_at, "
        "created_at) VALUES (?, 'user', ?, ?, '[]', '[]', 0, 0, NULL, NULL, ?)",
        ("old-post", admin_id, "旧库动态", 1000),
    )
    conn.commit()
    conn.close()

    config = ServerConfig(
        data_dir=data_dir,
        jwt_secret="old-migration-secret-key-at-least-32-chars",
        admin_username="admin",
        admin_password="admin-password",
    )
    app = create_app(config)
    with TestClient(app) as client:
        login = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-password"},
        )
        assert login.status_code == 200, login.text
        headers = {
            "Authorization": f"Bearer {login.json()['accessToken']}"
        }
        old_list = client.get(
            "/api/conversations/old-conv/messages", headers=headers
        )
        assert old_list.status_code == 200, old_list.text
        assert any(
            message["id"] == "old-msg"
            and message["text"] == "旧库里的历史消息"
            for message in old_list.json()["messages"]
        )

        card_resp = client.post(
            "/api/conversations/old-conv/messages",
            headers=headers,
            json={
                "type": "card",
                "card": {
                    "cardType": "poll",
                    "title": "升级后投票",
                    "options": ["A", "B"],
                },
            },
        )
        assert card_resp.status_code == 201, card_resp.text
        card_message = card_resp.json()["message"]
        assert card_message["type"] == "card"
        assert card_message["text"] == "[投票] 升级后投票"
        assert card_message["card"]["cardType"] == "poll"
        assert card_message["card"]["state"]["totalVoters"] == 0

        table_sql = app.state.db.conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' "
            "AND name='messages'"
        ).fetchone()["sql"]
        assert "'card'" in table_sql
        columns = {
            row["name"]
            for row in app.state.db.conn.execute(
                "PRAGMA table_info(messages)"
            ).fetchall()
        }
        assert "card_json" in columns
        bot_columns = {
            row["name"]
            for row in app.state.db.conn.execute(
                "PRAGMA table_info(bots)"
            ).fetchall()
        }
        assert {
            "status_emoji",
            "status_text",
            "status_updated_at",
        } <= bot_columns
        post_columns = {
            row["name"]
            for row in app.state.db.conn.execute(
                "PRAGMA table_info(feed_posts)"
            ).fetchall()
        }
        assert {
            "mentioned_bot_ids_json",
            "mentioned_user_ids_json",
        } <= post_columns
        tables = {
            row["name"]
            for row in app.state.db.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {"card_actions", "feed_notifications"} <= tables


def test_v23_cards_validation_summaries_and_direct_aggregation() -> None:
    poll = validate_card(
        {
            "cardType": "poll",
            "title": " 周末去哪吃 ",
            "description": "投票",
            "multiSelect": False,
            "options": ["火锅", "拉面"],
        }
    )
    assert poll["title"] == "周末去哪吃"
    assert [option["id"] for option in poll["options"]] == [
        "opt_1",
        "opt_2",
    ]
    actions = [
        {
            "actor_type": "user",
            "actor_id": "u1",
            "action_key": "opt_1",
            "value": "1",
        },
        {
            "actor_type": "user",
            "actor_id": "u2",
            "action_key": "opt_1",
            "value": "1",
        },
        {
            "actor_type": "user",
            "actor_id": "u2",
            "action_key": "opt_2",
            "value": "1",
        },
    ]
    view = build_card_view(poll, actions, "user", "u1")
    assert view["state"]["totalVoters"] == 2
    assert view["state"]["counts"] == {"opt_1": 2, "opt_2": 1}
    assert view["state"]["mySelections"] == ["opt_1"]

    checklist = validate_card(
        {
            "cardType": "checklist",
            "title": "出行清单",
            "items": ["身份证", {"id": "power", "text": "充电宝"}],
        }
    )
    check_view = build_card_view(
        checklist,
        [
            {
                "actor_type": "user",
                "actor_id": "u1",
                "action_key": "power",
                "value": "1",
            }
        ],
        "user",
        "u1",
    )
    assert check_view["state"]["checkedIds"] == ["power"]
    assert check_view["items"][1]["checked"] is True

    comparison = validate_card(
        {
            "cardType": "comparison",
            "title": "方案对比",
            "subtitle": "两家店",
            "columns": [
                {
                    "name": "A",
                    "badge": "推荐",
                    "highlights": ["近地铁"],
                    "pros": "快",
                    "cons": "贵",
                },
                {"name": "B", "highlights": []},
            ],
        }
    )
    assert build_card_view(comparison, [])["state"] == {}

    invalid_cases = [
        {"cardType": "unknown", "title": "x"},
        {"cardType": "poll", "title": "x", "options": ["only-one"]},
        {"cardType": "poll", "title": "x" * 41, "options": ["A", "B"]},
        {
            "cardType": "poll",
            "title": "x",
            "description": "d" * 101,
            "options": ["A", "B"],
        },
        {
            "cardType": "poll",
            "title": "x",
            "options": [{"id": "a", "label": "A"}, {"id": "a", "label": "B"}],
        },
        {"cardType": "checklist", "title": "x", "items": ["A"]},
        {
            "cardType": "comparison",
            "title": "x",
            "subtitle": "y",
            "columns": [{"name": "A"}],
        },
        {
            "cardType": "poll",
            "title": "x",
            "options": ["A", "B"],
            "html": "<script>",
        },
    ]
    for case in invalid_cases:
        with pytest.raises(ValueError):
            validate_card(case)


def test_v23_card_send_action_permissions_ws_and_viewer_state(
    client: TestClient,
    make_user: Any,
    make_bot: Any,
) -> None:
    owner = make_user("card-owner", display_name="群主")
    member = make_user("card-member", display_name="成员")
    outsider = make_user("card-outsider", display_name="路人")
    bot = make_bot("card-bot", "卡片Bot")
    conv = _group(
        client,
        owner["headers"],
        "卡片群",
        user_ids=[member["user"]["id"]],
        bot_ids=[bot["bot"]["id"]],
    )
    conv_id = conv["id"]
    msg_url = f"/api/conversations/{conv_id}/messages"

    with (
        client.websocket_connect("/ws/client") as owner_ws,
        client.websocket_connect("/ws/bot") as bot_ws,
    ):
        owner_ws.send_json({"type": "auth", "token": owner["token"]})
        assert owner_ws.receive_json()["type"] == "auth.ok"
        bot_ws.send_json(
            {
                "type": "auth",
                "accountId": bot["bot"]["accountId"],
                "token": bot["token"],
            }
        )
        assert bot_ws.receive_json()["type"] == "auth.ok"

        poll_resp = client.post(
            msg_url,
            headers=member["headers"],
            json={
                "type": "card",
                "card": {
                    "cardType": "poll",
                    "title": "周末去哪吃",
                    "description": "投票选一下",
                    "multiSelect": False,
                    "options": ["火锅", "拉面"],
                },
            },
        )
        assert poll_resp.status_code == 201, poll_resp.text
        poll_message = poll_resp.json()["message"]
        poll_id = poll_message["id"]
        assert poll_message["type"] == "card"
        assert poll_message["text"] == "[投票] 周末去哪吃"
        assert poll_message["card"]["options"][0]["id"] == "opt_1"
        assert poll_message["card"]["state"] == {
            "totalVoters": 0,
            "counts": {"opt_1": 0, "opt_2": 0},
            "mySelections": [],
        }
        _recv_type(owner_ws, "message.created")

        voted = client.post(
            f"/api/messages/{poll_id}/card-action",
            headers=owner["headers"],
            json={"action": "vote", "optionId": "opt_1"},
        )
        assert voted.status_code == 200, voted.text
        voted_body = voted.json()
        assert voted_body["messageId"] == poll_id
        assert voted_body["conversationId"] == conv_id
        assert voted_body["card"]["state"] == {
            "totalVoters": 1,
            "counts": {"opt_1": 1, "opt_2": 0},
            "mySelections": ["opt_1"],
        }
        client_event = _recv_type(owner_ws, "message.card.updated")
        assert client_event["messageId"] == poll_id
        assert client_event["conversationId"] == conv_id
        assert client_event["actor"]["id"] == owner["user"]["id"]
        assert client_event["card"]["state"]["counts"]["opt_1"] == 1
        bot_event = _recv_type(bot_ws, "message.card.updated")
        assert bot_event["messageId"] == poll_id
        assert bot_event["card"]["state"]["counts"]["opt_1"] == 1

        # Single-select vote replaces the previous option.
        replaced = client.post(
            f"/api/messages/{poll_id}/card-action",
            headers=owner["headers"],
            json={"action": "vote", "optionId": "opt_2"},
        )
        assert replaced.status_code == 200
        assert replaced.json()["card"]["state"] == {
            "totalVoters": 1,
            "counts": {"opt_1": 0, "opt_2": 1},
            "mySelections": ["opt_2"],
        }
        # Viewer-specific mySelections in GET messages.
        owner_messages = client.get(msg_url, headers=owner["headers"]).json()
        owner_card = next(
            item for item in owner_messages["messages"] if item["id"] == poll_id
        )["card"]
        assert owner_card["state"]["mySelections"] == ["opt_2"]
        member_messages = client.get(
            msg_url, headers=member["headers"]
        ).json()
        member_card = next(
            item
            for item in member_messages["messages"]
            if item["id"] == poll_id
        )["card"]
        assert member_card["state"]["mySelections"] == []
        assert member_card["state"]["totalVoters"] == 1

        # Clicking the selected option cancels the vote.
        cancelled = client.post(
            f"/api/messages/{poll_id}/card-action",
            headers=owner["headers"],
            json={"action": "vote", "optionId": "opt_2"},
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["card"]["state"]["totalVoters"] == 0
        _recv_type(owner_ws, "message.card.updated")
        _recv_type(owner_ws, "message.card.updated")
        _recv_type(bot_ws, "message.card.updated")
        _recv_type(bot_ws, "message.card.updated")

        multi_resp = client.post(
            msg_url,
            headers=owner["headers"],
            json={
                "type": "card",
                "card": {
                    "cardType": "poll",
                    "title": "多选",
                    "multiSelect": True,
                    "options": ["A", "B"],
                },
            },
        )
        assert multi_resp.status_code == 201
        multi_id = multi_resp.json()["message"]["id"]
        for option_id in ("opt_1", "opt_2"):
            action = client.post(
                f"/api/messages/{multi_id}/card-action",
                headers=member["headers"],
                json={"action": "vote", "optionId": option_id},
            )
            assert action.status_code == 200
        assert action.json()["card"]["state"] == {
            "totalVoters": 1,
            "counts": {"opt_1": 1, "opt_2": 1},
            "mySelections": ["opt_1", "opt_2"],
        }
        unvote = client.post(
            f"/api/messages/{multi_id}/card-action",
            headers=member["headers"],
            json={"action": "vote", "optionId": "opt_1"},
        )
        assert unvote.json()["card"]["state"]["counts"] == {
            "opt_1": 0,
            "opt_2": 1,
        }

        checklist_resp = client.post(
            msg_url,
            headers=owner["headers"],
            json={
                "type": "card",
                "card": {
                    "cardType": "checklist",
                    "title": "出行清单",
                    "items": ["身份证", "充电宝"],
                },
            },
        )
        assert checklist_resp.status_code == 201
        checklist = checklist_resp.json()["message"]
        assert checklist["text"] == "[清单] 出行清单"
        checklist_id = checklist["id"]
        item_id = checklist["card"]["items"][0]["id"]
        toggle = client.post(
            f"/api/messages/{checklist_id}/card-action",
            headers=member["headers"],
            json={"action": "toggle", "itemId": item_id},
        )
        assert toggle.status_code == 200
        assert toggle.json()["card"]["state"]["checkedIds"] == [item_id]

        comparison_resp = client.post(
            msg_url,
            headers=owner["headers"],
            json={
                "type": "card",
                "card": {
                    "cardType": "comparison",
                    "title": "对比",
                    "subtitle": "两家",
                    "columns": [{"name": "A"}, {"name": "B"}],
                },
            },
        )
        assert comparison_resp.status_code == 201
        comparison_id = comparison_resp.json()["message"]["id"]
        assert comparison_resp.json()["message"]["text"] == "[对比] 对比"
        invalid_comparison_action = client.post(
            f"/api/messages/{comparison_id}/card-action",
            headers=owner["headers"],
            json={"action": "vote", "optionId": "x"},
        )
        assert invalid_comparison_action.status_code == 400

        outsider_action = client.post(
            f"/api/messages/{poll_id}/card-action",
            headers=outsider["headers"],
            json={"action": "vote", "optionId": "opt_1"},
        )
        assert outsider_action.status_code == 403
        invalid_option = client.post(
            f"/api/messages/{poll_id}/card-action",
            headers=owner["headers"],
            json={"action": "vote", "optionId": "missing"},
        )
        assert invalid_option.status_code == 400
        invalid_item = client.post(
            f"/api/messages/{checklist_id}/card-action",
            headers=owner["headers"],
            json={"action": "toggle", "itemId": "missing"},
        )
        assert invalid_item.status_code == 400

        text_resp = client.post(
            msg_url,
            headers=owner["headers"],
            json={"type": "text", "text": "普通文本"},
        )
        assert text_resp.status_code == 201
        text_id = text_resp.json()["message"]["id"]
        non_card_action = client.post(
            f"/api/messages/{text_id}/card-action",
            headers=owner["headers"],
            json={"action": "vote", "optionId": "opt_1"},
        )
        assert non_card_action.status_code == 400

        # Bot card send also auto-generates text summary.
        bot_card = client.post(
            f"/internal/conversations/{conv_id}/messages",
            headers=bot["headers"],
            json={
                "type": "card",
                "card": {
                    "cardType": "poll",
                    "title": "Bot 发起投票",
                    "options": ["甲", "乙"],
                },
            },
        )
        assert bot_card.status_code == 201, bot_card.text
        assert bot_card.json()["message"]["text"] == "[投票] Bot 发起投票"

        # Invalid card payloads are rejected.
        invalid_type = client.post(
            msg_url,
            headers=owner["headers"],
            json={"type": "card", "card": {"cardType": "bad", "title": "x"}},
        )
        assert invalid_type.status_code == 400
        missing_card = client.post(
            msg_url,
            headers=owner["headers"],
            json={"type": "card"},
        )
        assert missing_card.status_code == 400


def test_v23_profiles_author_filter_and_bot_status_broadcast(
    client: TestClient,
    app: Any,
    admin_headers: dict[str, str],
    make_user: Any,
    make_bot: Any,
) -> None:
    viewer = make_user("profile-viewer", display_name="访客")
    target = make_user("profile-target", display_name="目标用户")
    bot = make_bot("profile-bot", "小颖", "热爱生活")
    bot_id = bot["bot"]["id"]

    direct_user = _direct(
        client, viewer["headers"], user_ids=[target["user"]["id"]]
    )
    direct_bot = _direct(
        client, viewer["headers"], bot_ids=[bot_id]
    )
    target_post = client.post(
        "/api/feed/posts",
        headers=target["headers"],
        json={"content": "目标用户的第一条动态"},
    )
    assert target_post.status_code == 201
    bot_post = client.post(
        "/internal/feed/posts",
        headers=bot["headers"],
        json={"content": "Bot 的动态"},
    )
    assert bot_post.status_code == 201
    bot_post_id = bot_post.json()["post"]["id"]
    client.post(
        "/api/feed/posts",
        headers=viewer["headers"],
        json={"content": "访客动态"},
    )

    profile_url = f"/api/profiles/user/{target['user']['id']}"
    resp = client.get(profile_url, headers=viewer["headers"])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["profile"]["type"] == "user"
    assert body["profile"]["id"] == target["user"]["id"]
    assert body["profile"]["displayName"] == "目标用户"
    assert body["stats"]["feedPostCount"] == 1
    assert body["canEditProfile"] is False
    assert body["canAdminConfigureBot"] is False
    assert body["directConversationId"] == direct_user["id"]

    own = client.get(
        f"/api/profiles/user/{viewer['user']['id']}",
        headers=viewer["headers"],
    ).json()
    assert own["canEditProfile"] is True
    assert own["canAdminConfigureBot"] is False
    assert own["directConversationId"] is None

    bot_profile_resp = client.get(
        f"/api/profiles/bot/{bot_id}", headers=viewer["headers"]
    )
    assert bot_profile_resp.status_code == 200, bot_profile_resp.text
    bot_body = bot_profile_resp.json()
    assert bot_body["profile"]["type"] == "bot"
    assert bot_body["profile"]["accountId"] == "profile-bot"
    assert bot_body["profile"]["displayName"] == "小颖"
    assert bot_body["profile"]["statusEmoji"] == ""
    assert bot_body["profile"]["statusText"] == ""
    assert bot_body["profile"]["statusUpdatedAt"] is None
    assert bot_body["profile"]["role"] is None
    assert bot_body["stats"]["feedPostCount"] == 1
    assert bot_body["canEditProfile"] is False
    assert bot_body["canAdminConfigureBot"] is False
    assert bot_body["directConversationId"] == direct_bot["id"]

    bot_by_account = client.get(
        "/api/profiles/bot/profile-bot", headers=admin_headers
    )
    assert bot_by_account.status_code == 200
    assert bot_by_account.json()["profile"]["id"] == bot_id
    assert bot_by_account.json()["canAdminConfigureBot"] is True

    invalid_type = client.get(
        "/api/profiles/group/x", headers=viewer["headers"]
    )
    assert invalid_type.status_code == 400
    missing_profile = client.get(
        "/api/profiles/user/does-not-exist", headers=viewer["headers"]
    )
    assert missing_profile.status_code == 404

    # Feed author filtering and pagination compatibility.
    by_target = client.get(
        "/api/feed/posts",
        headers=viewer["headers"],
        params={
            "authorType": "user",
            "authorId": target["user"]["id"],
            "limit": 5,
        },
    ).json()
    assert [post["id"] for post in by_target["posts"]] == [
        target_post.json()["post"]["id"]
    ]
    by_bot = client.get(
        "/api/feed/posts",
        headers=viewer["headers"],
        params={"authorType": "bot", "authorId": bot_id},
    ).json()
    assert [post["id"] for post in by_bot["posts"]] == [bot_post_id]
    assert by_bot["hasMore"] is False
    bad_filter = client.get(
        "/api/feed/posts",
        headers=viewer["headers"],
        params={"authorType": "invalid"},
    )
    assert bad_filter.status_code == 400

    # Bot status update validation, clear, profile propagation and broadcast.
    with (
        client.websocket_connect("/ws/client") as client_ws,
        client.websocket_connect("/ws/bot") as bot_ws,
    ):
        client_ws.send_json({"type": "auth", "token": viewer["token"]})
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

        unauthorized = client.put(
            "/internal/bots/status",
            headers=viewer["headers"],
            json={"statusEmoji": "☕", "statusText": "摸鱼中"},
        )
        assert unauthorized.status_code == 401
        too_long_emoji = client.put(
            "/internal/bots/status",
            headers=bot["headers"],
            json={"statusEmoji": "x" * 9, "statusText": "摸鱼中"},
        )
        assert too_long_emoji.status_code == 400
        too_long_text = client.put(
            "/internal/bots/status",
            headers=bot["headers"],
            json={"statusEmoji": "☕", "statusText": "字" * 17},
        )
        assert too_long_text.status_code == 400
        newline_text = client.put(
            "/internal/bots/status",
            headers=bot["headers"],
            json={"statusEmoji": "☕", "statusText": "手冲\n咖啡"},
        )
        assert newline_text.status_code == 400

        updated = client.put(
            "/internal/bots/status",
            headers=bot["headers"],
            json={"statusEmoji": " ☕ ", "statusText": " 手冲咖啡中 "},
        )
        assert updated.status_code == 200, updated.text
        updated_bot = updated.json()["bot"]
        assert updated_bot["statusEmoji"] == "☕"
        assert updated_bot["statusText"] == "手冲咖啡中"
        assert isinstance(updated_bot["statusUpdatedAt"], int)
        client_event = _recv_type(client_ws, "bot.updated")
        bot_event = _recv_type(bot_ws, "bot.updated")
        assert client_event["statusSource"] == "bot"
        assert bot_event["statusSource"] == "bot"
        assert client_event["bot"]["statusEmoji"] == "☕"
        assert client_event["bot"]["statusText"] == "手冲咖啡中"
        assert bot_event["bot"]["statusText"] == "手冲咖啡中"

        after_status = client.get(
            "/api/profiles/bot/profile-bot", headers=viewer["headers"]
        ).json()
        assert after_status["profile"]["statusEmoji"] == "☕"
        assert after_status["profile"]["statusText"] == "手冲咖啡中"
        assert isinstance(after_status["profile"]["statusUpdatedAt"], int)
        bots_list = client.get("/api/bots", headers=viewer["headers"]).json()
        listed = next(item for item in bots_list["bots"] if item["id"] == bot_id)
        assert listed["statusText"] == "手冲咖啡中"

        cleared = client.put(
            "/internal/bots/status",
            headers=bot["headers"],
            json={"statusEmoji": "☕", "statusText": ""},
        )
        assert cleared.status_code == 200
        cleared_bot = cleared.json()["bot"]
        assert cleared_bot["statusEmoji"] == ""
        assert cleared_bot["statusText"] == ""
        assert cleared_bot["statusUpdatedAt"] is None
        client_event = _recv_type(client_ws, "bot.updated")
        bot_event = _recv_type(bot_ws, "bot.updated")
        assert client_event["statusSource"] == "bot"
        assert client_event["bot"]["statusUpdatedAt"] is None
        assert bot_event["bot"]["statusText"] == ""

    # Cleanup app attribute reference so test lint stays happy.
    assert app.state.db is not None


def test_v23_feed_mentions_notifications_ws_pagination_and_mark_read(
    client: TestClient,
    make_user: Any,
    make_bot: Any,
) -> None:
    author = make_user("feed23-author", display_name="作者甲")
    actor = make_user("feed23-actor", display_name="互动乙")
    mentioned = make_user("feed23-mentioned", display_name="被提丙")
    bot1 = make_bot("feed23-bot1", "小禾")
    bot2 = make_bot("feed23-bot2", "阿周")
    bot1_id = bot1["bot"]["id"]
    bot2_id = bot2["bot"]["id"]

    with (
        client.websocket_connect("/ws/client") as author_ws,
        client.websocket_connect("/ws/client") as mentioned_ws,
        client.websocket_connect("/ws/bot") as bot1_ws,
        client.websocket_connect("/ws/bot") as bot2_ws,
    ):
        author_ws.send_json({"type": "auth", "token": author["token"]})
        assert author_ws.receive_json()["type"] == "auth.ok"
        mentioned_ws.send_json(
            {"type": "auth", "token": mentioned["token"]}
        )
        assert mentioned_ws.receive_json()["type"] == "auth.ok"
        bot1_ws.send_json(
            {
                "type": "auth",
                "accountId": bot1["bot"]["accountId"],
                "token": bot1["token"],
            }
        )
        assert bot1_ws.receive_json()["type"] == "auth.ok"
        bot2_ws.send_json(
            {
                "type": "auth",
                "accountId": bot2["bot"]["accountId"],
                "token": bot2["token"],
            }
        )
        assert bot2_ws.receive_json()["type"] == "auth.ok"

        plain_post = client.post(
            "/api/feed/posts",
            headers=author["headers"],
            json={"content": "普通动态"},
        )
        assert plain_post.status_code == 201
        plain_id = plain_post.json()["post"]["id"]
        _recv_type(author_ws, "feed.post.created")
        plain_bot1 = _recv_matching(
            bot1_ws,
            "feed.post.created",
            lambda event: event["post"]["id"] == plain_id,
        )
        assert plain_bot1["wasMentioned"] is False
        plain_bot2 = _recv_matching(
            bot2_ws,
            "feed.post.created",
            lambda event: event["post"]["id"] == plain_id,
        )
        assert plain_bot2["wasMentioned"] is False

        mention_post = client.post(
            "/api/feed/posts",
            headers=actor["headers"],
            json={
                "content": "来看 @小禾 @阿周 还有 @被提丙",
                "mentionedBotIds": [bot1_id, "missing-bot-id"],
                "mentionedUserIds": [
                    mentioned["user"]["id"],
                    "missing-user-id",
                ],
            },
        )
        assert mention_post.status_code == 201, mention_post.text
        mention_post_body = mention_post.json()["post"]
        assert mention_post_body["mentionedBotIds"] == [bot1_id, bot2_id]
        assert mention_post_body["mentionedUserIds"] == [
            mentioned["user"]["id"]
        ]
        notified = _recv_type(
            mentioned_ws, "feed.notification.created"
        )
        assert notified["notification"]["kind"] == "mention"
        assert notified["notification"]["actor"]["id"] == actor["user"]["id"]
        assert notified["notification"]["postId"] == mention_post_body["id"]
        assert notified["unreadCount"] == 1
        bot1_mention = _recv_matching(
            bot1_ws,
            "feed.post.created",
            lambda event: event["post"]["id"] == mention_post_body["id"],
        )
        assert bot1_mention["wasMentioned"] is True
        bot2_mention = _recv_matching(
            bot2_ws,
            "feed.post.created",
            lambda event: event["post"]["id"] == mention_post_body["id"],
        )
        assert bot2_mention["wasMentioned"] is True

        # Bot internal post mentions human + other bot.
        bot_post = client.post(
            "/internal/feed/posts",
            headers=bot1["headers"],
            json={
                "content": "Bot 点名 @被提丙",
                "mentionedBotIds": [bot2_id],
            },
        )
        assert bot_post.status_code == 201, bot_post.text
        bot_post_body = bot_post.json()["post"]
        assert bot_post_body["mentionedBotIds"] == [bot2_id]
        assert bot_post_body["mentionedUserIds"] == [
            mentioned["user"]["id"]
        ]
        bot2_event = _recv_matching(
            bot2_ws,
            "feed.post.created",
            lambda event: event["post"]["id"] == bot_post_body["id"],
        )
        assert bot2_event["wasMentioned"] is True
        notified_bot = _recv_type(
            mentioned_ws, "feed.notification.created"
        )
        assert notified_bot["notification"]["kind"] == "mention"
        assert notified_bot["notification"]["actor"]["type"] == "bot"
        assert notified_bot["notification"]["actor"]["id"] == bot1_id
        assert notified_bot["unreadCount"] == 2

        # Like actor's post authored by author -> author gets one like notif.
        like_post = client.post(
            "/api/feed/posts",
            headers=author["headers"],
            json={"content": "求点赞"},
        )
        assert like_post.status_code == 201
        like_post_id = like_post.json()["post"]["id"]
        _recv_type(author_ws, "feed.post.created")
        _recv_matching(
            bot1_ws,
            "feed.post.created",
            lambda event: event["post"]["id"] == like_post_id,
        )
        _recv_matching(
            bot2_ws,
            "feed.post.created",
            lambda event: event["post"]["id"] == like_post_id,
        )
        liked = client.post(
            f"/api/feed/posts/{like_post_id}/like",
            headers=actor["headers"],
        )
        assert liked.status_code == 200
        like_notification = _recv_type(
            author_ws, "feed.notification.created"
        )
        assert like_notification["notification"]["kind"] == "like"
        assert like_notification["notification"]["actor"]["id"] == (
            actor["user"]["id"]
        )
        assert like_notification["notification"]["postId"] == like_post_id
        assert like_notification["unreadCount"] == 1
        repeated_like = client.post(
            f"/api/feed/posts/{like_post_id}/like",
            headers=actor["headers"],
        )
        assert repeated_like.status_code == 200
        # Repeated like must not create another notification.
        after_repeat = client.get(
            "/api/feed/notifications", headers=author["headers"]
        ).json()
        assert after_repeat["unreadCount"] == 1
        assert len(after_repeat["notifications"]) == 1

        # Comment -> post author reply notification.
        reply_resp = client.post(
            f"/api/feed/posts/{like_post_id}/replies",
            headers=actor["headers"],
            json={"content": "第一条评论"},
        )
        assert reply_resp.status_code == 201
        reply = reply_resp.json()["reply"]
        reply_notification = _recv_type(
            author_ws, "feed.notification.created"
        )
        assert reply_notification["notification"]["kind"] == "reply"
        assert reply_notification["notification"]["replyId"] == reply["id"]
        assert reply_notification["notification"]["preview"] == "第一条评论"
        assert reply_notification["unreadCount"] == 2

        # Nested reply notifies both post author and parent reply author.
        nested_resp = client.post(
            f"/api/feed/posts/{like_post_id}/replies",
            headers=author["headers"],
            json={
                "content": "楼中楼回复 @被提丙",
                "parentReplyId": reply["id"],
            },
        )
        assert nested_resp.status_code == 201
        nested = nested_resp.json()["reply"]
        assert nested["mentionedUserIds"] == [mentioned["user"]["id"]]
        actor_reply_notification = _recv_type(
            mentioned_ws, "feed.notification.created"
        )
        # author is also mentioned in nested; mention notification goes to C.
        assert actor_reply_notification["notification"]["kind"] == "mention"
        assert actor_reply_notification["notification"]["replyId"] == (
            nested["id"]
        )
        # Author's own reply doesn't notify author; parent author (actor)
        # should receive a reply notification in addition to mention C.
        # Drain author_ws? No notification about own reply, but ensure it can
        # read its notification list below.

        # Bot likes user post -> human author gets like notification from bot.
        bot_like = client.post(
            f"/internal/feed/posts/{like_post_id}/like",
            headers=bot1["headers"],
        )
        assert bot_like.status_code == 200
        bot_like_notification = _recv_type(
            author_ws, "feed.notification.created"
        )
        assert bot_like_notification["notification"]["kind"] == "like"
        assert bot_like_notification["notification"]["actor"]["type"] == "bot"
        assert bot_like_notification["notification"]["actor"]["id"] == bot1_id
        assert bot_like_notification["unreadCount"] == 3

        # Dedicated notification list pagination and mark-read flows.
        all_notifications = client.get(
            "/api/feed/notifications", headers=author["headers"]
        ).json()
        assert all_notifications["unreadCount"] == 3
        assert len(all_notifications["notifications"]) == 3
        assert not all_notifications["hasMore"]
        first_page = client.get(
            "/api/feed/notifications",
            headers=author["headers"],
            params={"limit": 2},
        ).json()
        assert len(first_page["notifications"]) == 2
        assert first_page["hasMore"] is True
        cursor = first_page["notifications"][-1]
        second_page = client.get(
            "/api/feed/notifications",
            headers=author["headers"],
            params={
                "limit": 2,
                "before": cursor["createdAt"],
                "beforeId": cursor["id"],
            },
        ).json()
        assert len(second_page["notifications"]) == 1
        assert second_page["hasMore"] is False
        assert {
            item["id"] for item in first_page["notifications"]
        } | {
            item["id"] for item in second_page["notifications"]
        } == {
            item["id"] for item in all_notifications["notifications"]
        }

        unread = client.get(
            "/api/feed/notifications/unread-count",
            headers=author["headers"],
        ).json()
        assert unread == {"unreadCount": 3}
        target_id = all_notifications["notifications"][0]["id"]
        # Another user cannot mark author's notification read.
        other_mark = client.post(
            "/api/feed/notifications/mark-read",
            headers=mentioned["headers"],
            json={"ids": [target_id]},
        )
        assert other_mark.status_code == 200
        assert other_mark.json()["unreadCount"] == 3
        still_unread = client.get(
            "/api/feed/notifications/unread-count",
            headers=author["headers"],
        ).json()
        assert still_unread == {"unreadCount": 3}

        mark_one = client.post(
            "/api/feed/notifications/mark-read",
            headers=author["headers"],
            json={"ids": [target_id]},
        )
        assert mark_one.status_code == 200
        assert mark_one.json() == {"ok": True, "unreadCount": 2}
        updated_list = client.get(
            "/api/feed/notifications", headers=author["headers"]
        ).json()
        marked = next(
            item
            for item in updated_list["notifications"]
            if item["id"] == target_id
        )
        assert marked["read"] is True
        assert isinstance(marked["readAt"], int)
        mark_all = client.post(
            "/api/feed/notifications/mark-read",
            headers=author["headers"],
            json={"all": True},
        )
        assert mark_all.status_code == 200
        assert mark_all.json() == {"ok": True, "unreadCount": 0}
        final_list = client.get(
            "/api/feed/notifications", headers=author["headers"]
        ).json()
        assert all(item["read"] for item in final_list["notifications"])
        assert final_list["unreadCount"] == 0

        # The actor should receive reply notification for nested reply.
        actor_list = client.get(
            "/api/feed/notifications", headers=actor["headers"]
        ).json()
        assert any(
            item["kind"] == "reply"
            and item["postId"] == like_post_id
            and item["replyId"] == nested["id"]
            for item in actor_list["notifications"]
        )

        # Mention endpoint for reply mentions also works; ensure reply fields
        # existed in serialized response above.
        assert reply["mentionedBotIds"] == []
        assert reply["mentionedUserIds"] == []
        # Feed detail exposes mentioned IDs too.
        detail = client.get(
            f"/api/feed/posts/{mention_post_body['id']}",
            headers=author["headers"],
        ).json()
        assert detail["post"]["mentionedBotIds"] == [bot1_id, bot2_id]
        assert detail["post"]["mentionedUserIds"] == [
            mentioned["user"]["id"]
        ]


class _FakeSlashBridge:
    def __init__(
        self,
        *,
        offline: bool = False,
        commands: list[dict[str, Any]] | None = None,
    ) -> None:
        self.offline = offline
        self.calls: list[tuple[str, bool]] = []
        self.commands = commands or [
            {
                "command": "/status",
                "title": "查看状态",
                "description": "查看状态",
                "usage": "/status",
                "source": "builtin",
                "adminOnly": False,
                "requiresConfirm": False,
                "skillSlug": None,
            },
            {
                "command": "/skill:tea",
                "title": "泡茶",
                "description": "技能",
                "usage": "/skill:tea",
                "source": "skill",
                "adminOnly": False,
                "requiresConfirm": False,
                "skillSlug": "tea",
            },
            {
                "command": "/reset",
                "title": "重置",
                "description": "重置",
                "usage": "/reset",
                "source": "builtin",
                "adminOnly": True,
                "requiresConfirm": True,
                "skillSlug": None,
            },
        ]

    async def get_slash_commands(self, bot_id: str, is_admin: bool) -> Any:
        self.calls.append((bot_id, is_admin))
        if self.offline:
            raise ApiError("RUNTIME_OFFLINE", "离线", 503)
        return {
            "botId": bot_id,
            "botDisplayName": "小禾",
            "fallback": False,
            "commands": list(self.commands),
        }

    async def close(self) -> None:
        return None


def test_v23_slash_commands_proxy_fallback_and_bridge(
    client: TestClient,
    app: Any,
    admin_headers: dict[str, str],
    make_user: Any,
    make_bot: Any,
) -> None:
    owner = make_user("slash-owner")
    outsider = make_user("slash-outsider")
    bot1 = make_bot("slash-bot1", "小禾")
    bot2 = make_bot("slash-bot2", "阿周")
    bot1_id = bot1["bot"]["id"]
    bot2_id = bot2["bot"]["id"]
    account1 = bot1["bot"]["accountId"]
    account2 = bot2["bot"]["accountId"]
    direct = _direct(
        client, owner["headers"], bot_ids=[bot1_id]
    )
    group = _group(
        client,
        owner["headers"],
        "命令群",
        bot_ids=[bot1_id, bot2_id],
    )
    no_bot_group = _group(client, owner["headers"], "无Bot群")
    direct_user = _direct(
        client, owner["headers"], user_ids=[outsider["user"]["id"]]
    )

    fake = _FakeSlashBridge()
    app.state.runtime_bridge = fake

    direct_resp = client.get(
        f"/api/conversations/{direct['id']}/slash-commands",
        headers=owner["headers"],
    )
    assert direct_resp.status_code == 200, direct_resp.text
    direct_body = direct_resp.json()
    assert direct_body["botId"] == account1
    assert direct_body["botDisplayName"] == "小禾"
    assert direct_body["fallback"] is False
    commands = [item["command"] for item in direct_body["commands"]]
    assert "/status" in commands
    assert "/skill:tea" in commands
    assert "/reset" not in commands
    assert fake.calls[-1] == (account1, False)

    by_uuid = client.get(
        f"/api/conversations/{group['id']}/slash-commands",
        headers=owner["headers"],
        params={"botId": bot2_id},
    )
    assert by_uuid.status_code == 200
    assert fake.calls[-1] == (account2, False)
    by_account = client.get(
        f"/api/conversations/{group['id']}/slash-commands",
        headers=owner["headers"],
        params={"botId": account2},
    )
    assert by_account.status_code == 200
    assert fake.calls[-1] == (account2, False)
    default_group = client.get(
        f"/api/conversations/{group['id']}/slash-commands",
        headers=owner["headers"],
    )
    assert default_group.status_code == 200
    assert fake.calls[-1] == (account1, False)
    invalid_bot = client.get(
        f"/api/conversations/{group['id']}/slash-commands",
        headers=owner["headers"],
        params={"botId": "not-member-bot"},
    )
    assert invalid_bot.status_code == 400
    denied = client.get(
        f"/api/conversations/{group['id']}/slash-commands",
        headers=outsider["headers"],
    )
    assert denied.status_code == 403

    # Admin sees /reset from runtime command list.
    admin_direct = _direct(
        client, admin_headers, bot_ids=[bot1_id]
    )
    admin_resp = client.get(
        f"/api/conversations/{admin_direct['id']}/slash-commands",
        headers=admin_headers,
    )
    assert admin_resp.status_code == 200
    assert fake.calls[-1] == (account1, True)
    assert "/reset" in [
        item["command"] for item in admin_resp.json()["commands"]
    ]

    # No target bot -> graceful static fallback, no runtime call.
    no_bot = client.get(
        f"/api/conversations/{no_bot_group['id']}/slash-commands",
        headers=owner["headers"],
    )
    assert no_bot.status_code == 200
    no_bot_body = no_bot.json()
    assert no_bot_body["fallback"] is True
    no_bot_commands = [item["command"] for item in no_bot_body["commands"]]
    assert "/status" in no_bot_commands
    assert "/reset" not in no_bot_commands
    direct_user_resp = client.get(
        f"/api/conversations/{direct_user['id']}/slash-commands",
        headers=owner["headers"],
    )
    assert direct_user_resp.status_code == 200
    assert direct_user_resp.json()["fallback"] is True

    # Runtime offline -> 200 fallback with admin-filtered static commands.
    offline_bridge = _FakeSlashBridge(offline=True)
    app.state.runtime_bridge = offline_bridge
    offline_resp = client.get(
        f"/api/conversations/{direct['id']}/slash-commands",
        headers=owner["headers"],
    )
    assert offline_resp.status_code == 200
    offline_body = offline_resp.json()
    assert offline_body["fallback"] is True
    assert offline_body["botId"] == account1
    offline_commands = [
        item["command"] for item in offline_body["commands"]
    ]
    assert "/status" in offline_commands
    assert "/reset" not in offline_commands
    offline_admin = client.get(
        f"/api/conversations/{admin_direct['id']}/slash-commands",
        headers=admin_headers,
    )
    assert offline_admin.status_code == 200
    assert offline_admin.json()["fallback"] is True
    assert "/reset" in [
        item["command"] for item in offline_admin.json()["commands"]
    ]

    # Reset to non-offline for last sanity? no; restore earlier bridge so
    # lifespan cleanup closes a valid fake.
    app.state.runtime_bridge = _FakeSlashBridge()
    assert admin_headers


@pytest.mark.asyncio
async def test_v23_runtime_bridge_get_slash_commands_query() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "botId": "xiaohe",
                "botDisplayName": "小禾",
                "fallback": False,
                "commands": [{"command": "/status"}],
            },
        )

    bridge = RuntimeBusBridge("http://runtime.test/", timeout=2.0)
    await bridge._client.aclose()
    bridge._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), trust_env=False
    )
    try:
        result = await bridge.get_slash_commands("xiaohe", True)
        assert result["fallback"] is False
        assert captured[0].url.path == "/local/bots/xiaohe/slash-commands"
        assert captured[0].url.params["isAdmin"] == "true"
        await bridge.get_slash_commands("xiaohe", False)
        assert captured[1].url.params["isAdmin"] == "false"
    finally:
        await bridge.close()


def test_v23_checklist_initial_checked_and_shared_toggle_across_users(
    client: TestClient,
    app: Any,
    make_user: Any,
) -> None:
    owner = make_user("checklist-owner", display_name="群主")
    member = make_user("checklist-member", display_name="成员")
    conv = _group(
        client,
        owner["headers"],
        "共享清单群",
        user_ids=[member["user"]["id"]],
    )
    conv_id = conv["id"]
    created = client.post(
        f"/api/conversations/{conv_id}/messages",
        headers=owner["headers"],
        json={
            "type": "card",
            "card": {
                "cardType": "checklist",
                "title": "出行清单",
                "items": [
                    {
                        "id": "idcard",
                        "text": "身份证",
                        "checked": True,
                    },
                    {
                        "id": "charger",
                        "text": "充电宝",
                        "checked": False,
                    },
                ],
            },
        },
    )
    assert created.status_code == 201, created.text
    message = created.json()["message"]
    message_id = message["id"]
    card = message["card"]
    assert card["items"][0]["checked"] is True
    assert card["items"][1]["checked"] is False
    assert card["state"]["checkedIds"] == ["idcard"]

    # Re-reading the message keeps the initial checked=True item checked.
    listed = client.get(
        f"/api/conversations/{conv_id}/messages",
        headers=member["headers"],
    ).json()["messages"]
    listed_card = next(
        item["card"] for item in listed if item["id"] == message_id
    )
    assert listed_card["items"][0]["checked"] is True
    assert listed_card["state"]["checkedIds"] == ["idcard"]

    def toggle(headers: dict[str, str], item_id: str) -> dict[str, Any]:
        response = client.post(
            f"/api/messages/{message_id}/card-action",
            headers=headers,
            json={"action": "toggle", "itemId": item_id},
        )
        assert response.status_code == 200, response.text
        return response.json()["card"]

    # User A unchecks the initially checked item.
    unchecked = toggle(member["headers"], "idcard")
    assert unchecked["items"][0]["checked"] is False
    assert unchecked["state"]["checkedIds"] == []
    # User B can toggle it back on, and can also undo A's checks.
    rechecked = toggle(owner["headers"], "idcard")
    assert rechecked["items"][0]["checked"] is True
    assert rechecked["state"]["checkedIds"] == ["idcard"]

    checked_charger = toggle(owner["headers"], "charger")
    assert checked_charger["items"][1]["checked"] is True
    assert checked_charger["state"]["checkedIds"] == [
        "idcard",
        "charger",
    ]
    unchecked_charger = toggle(member["headers"], "charger")
    assert unchecked_charger["items"][1]["checked"] is False
    assert unchecked_charger["state"]["checkedIds"] == ["idcard"]
    rechecked_charger = toggle(member["headers"], "charger")
    assert rechecked_charger["items"][1]["checked"] is True

    rows = app.state.db.conn.execute(
        "SELECT actor_type, actor_id, action_key, value "
        "FROM card_actions WHERE message_id = ? ORDER BY action_key",
        (message_id,),
    ).fetchall()
    assert [(row["actor_type"], row["actor_id"]) for row in rows] == [
        ("shared", "checklist"),
        ("shared", "checklist"),
    ]
    assert {row["action_key"]: row["value"] for row in rows} == {
        "charger": "1",
        "idcard": "1",
    }


def test_v23_recalled_card_clears_card_state_and_rejects_actions(
    client: TestClient,
    app: Any,
    make_user: Any,
) -> None:
    owner = make_user("recall-card-owner", display_name="群主")
    member = make_user("recall-card-member", display_name="成员")
    conv = _group(
        client,
        owner["headers"],
        "撤回卡片群",
        user_ids=[member["user"]["id"]],
    )
    conv_id = conv["id"]
    created = client.post(
        f"/api/conversations/{conv_id}/messages",
        headers=owner["headers"],
        json={
            "type": "card",
            "card": {
                "cardType": "poll",
                "title": "撤回测试",
                "options": ["甲", "乙"],
            },
        },
    )
    assert created.status_code == 201, created.text
    message_id = created.json()["message"]["id"]
    vote = client.post(
        f"/api/messages/{message_id}/card-action",
        headers=member["headers"],
        json={"action": "vote", "optionId": "opt_1"},
    )
    assert vote.status_code == 200, vote.text
    assert len(app.state.db.get_card_actions(message_id)) == 1

    recalled = client.delete(
        f"/api/conversations/{conv_id}/messages/{message_id}",
        headers=owner["headers"],
    )
    assert recalled.status_code == 200, recalled.text
    row = app.state.db.get_message(message_id)
    assert row is not None
    assert row["deleted_at"] is not None
    assert row["card_json"] is None
    assert app.state.db.get_card_actions(message_id) == []

    listed = client.get(
        f"/api/conversations/{conv_id}/messages",
        headers=member["headers"],
    ).json()["messages"]
    recalled_view = next(
        item for item in listed if item["id"] == message_id
    )
    assert recalled_view["deleted"] is True
    assert recalled_view["card"] is None

    action = client.post(
        f"/api/messages/{message_id}/card-action",
        headers=member["headers"],
        json={"action": "vote", "optionId": "opt_1"},
    )
    assert action.status_code == 400
    assert action.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "已撤回的消息无法操作" in action.json()["error"]["message"]


def test_v23_soft_delete_feed_post_and_reply_clears_notifications(
    client: TestClient,
    app: Any,
    make_user: Any,
) -> None:
    author = make_user("notify-author", display_name="作者")
    actor = make_user("notify-actor", display_name="互动者")

    def notification_state(
        headers: dict[str, str],
    ) -> tuple[list[dict[str, Any]], int]:
        body = client.get(
            "/api/feed/notifications", headers=headers
        ).json()
        return body["notifications"], body["unreadCount"]

    post_a = client.post(
        "/api/feed/posts",
        headers=author["headers"],
        json={"content": "待删除动态"},
    )
    assert post_a.status_code == 201, post_a.text
    post_a_id = post_a.json()["post"]["id"]
    liked = client.post(
        f"/api/feed/posts/{post_a_id}/like",
        headers=actor["headers"],
    )
    assert liked.status_code == 200, liked.text
    replied = client.post(
        f"/api/feed/posts/{post_a_id}/replies",
        headers=actor["headers"],
        json={"content": "待删除动态下的评论"},
    )
    assert replied.status_code == 201, replied.text
    notifications, unread = notification_state(author["headers"])
    assert len(notifications) == 2
    assert unread == 2

    deleted_post = client.delete(
        f"/api/feed/posts/{post_a_id}",
        headers=author["headers"],
    )
    assert deleted_post.status_code == 200, deleted_post.text
    notifications, unread = notification_state(author["headers"])
    assert notifications == []
    assert unread == 0
    remaining_post_rows = app.state.db.conn.execute(
        "SELECT COUNT(*) AS n FROM feed_notifications WHERE post_id = ?",
        (post_a_id,),
    ).fetchone()["n"]
    assert remaining_post_rows == 0

    post_b = client.post(
        "/api/feed/posts",
        headers=author["headers"],
        json={"content": "待删除评论所在动态"},
    )
    assert post_b.status_code == 201, post_b.text
    post_b_id = post_b.json()["post"]["id"]
    reply_resp = client.post(
        f"/api/feed/posts/{post_b_id}/replies",
        headers=actor["headers"],
        json={"content": "待删除的评论"},
    )
    assert reply_resp.status_code == 201, reply_resp.text
    reply_id = reply_resp.json()["reply"]["id"]
    notifications, unread = notification_state(author["headers"])
    assert len(notifications) == 1
    assert unread == 1

    deleted_reply = client.delete(
        f"/api/feed/replies/{reply_id}",
        headers=actor["headers"],
    )
    assert deleted_reply.status_code == 200, deleted_reply.text
    notifications, unread = notification_state(author["headers"])
    assert notifications == []
    assert unread == 0
    remaining_reply_rows = app.state.db.conn.execute(
        "SELECT COUNT(*) AS n FROM feed_notifications WHERE reply_id = ?",
        (reply_id,),
    ).fetchone()["n"]
    assert remaining_reply_rows == 0
