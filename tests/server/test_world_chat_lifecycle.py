from __future__ import annotations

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


class _FakeBridge:
    def __init__(self) -> None:
        self.global_updates: list[dict[str, Any]] = []

    async def get_config(self) -> Any:
        return {
            "timezone": TZ,
            "global": {"timezone": TZ, "worldStateEnabled": True},
            "providers": {},
            "defaultLlm": {},
            "bots": [],
        }

    async def update_global_config(self, payload: dict[str, Any]) -> Any:
        self.global_updates.append(dict(payload))
        return {"ok": True}


def _config(tmp_path: Path) -> ServerConfig:
    return ServerConfig(
        data_dir=tmp_path / "world-chat-data",
        jwt_secret="world-chat-stage2-secret-key-at-least-32",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=True,
        world_proposal_ttl_minutes=60,
        world_user_note_cooldown_seconds=0,
        default_timezone=TZ,
    )


def _make_bot(
    client: TestClient,
    admin_headers: dict[str, str],
    account: str,
    name: str,
) -> dict[str, Any]:
    resp = client.post(
        "/api/admin/bots",
        headers=admin_headers,
        json={"accountId": account, "displayName": name},
    )
    assert resp.status_code == 201, resp.text
    payload = resp.json()
    return {
        "id": payload["bot"]["id"],
        "accountId": account,
        "displayName": name,
        "headers": {
            "X-Bot-Account": account,
            "Authorization": f"Bearer {payload['token']}",
        },
    }


def _make_user(
    client: TestClient,
    admin_headers: dict[str, str],
    username: str,
    name: str,
) -> dict[str, Any]:
    resp = client.post(
        "/api/admin/users",
        headers=admin_headers,
        json={
            "username": username,
            "displayName": name,
            "password": "user-password",
        },
    )
    assert resp.status_code == 201, resp.text
    token = _login(client, username, "user-password")
    return {
        "id": resp.json()["user"]["id"],
        "username": username,
        "displayName": name,
        "token": token,
        "headers": {"Authorization": f"Bearer {token}"},
    }


def _resolve_place(
    client: TestClient,
    bot: dict[str, Any],
    name: str,
    *,
    scope: str = "local",
    visibility: str = "open",
) -> str:
    resp = client.post(
        "/internal/world/places/resolve",
        headers=bot["headers"],
        json={
            "rawLocation": name,
            "decision": "create",
            "scope": scope,
            "visibility": visibility,
        },
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["place"]["id"])


def _bot_present(
    client: TestClient,
    bot: dict[str, Any],
    location: str,
    *,
    activity: str = "待着",
    place_id: str | None = None,
    place_scope: str | None = None,
    scene_action: str | None = None,
    movement_state: str | None = None,
    destination: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "location": location,
        "activity": activity,
        "tier": "stable",
        "timezone": TZ,
    }
    if place_id:
        payload["placeId"] = place_id
    if place_scope:
        payload["placeScope"] = place_scope
    if scene_action:
        payload["sceneAction"] = scene_action
    if movement_state:
        payload["movementState"] = movement_state
    if destination:
        payload["destination"] = destination
    resp = client.put(
        "/internal/world/me", headers=bot["headers"], json=payload
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _user_present(
    client: TestClient,
    user: dict[str, Any],
    location: str,
    *,
    activity: str = "待着",
) -> dict[str, Any]:
    resp = client.put(
        "/api/world/me",
        headers=user["headers"],
        json={"action": "present", "location": location, "activity": activity},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _world_convs(
    client: TestClient, user: dict[str, Any]
) -> list[dict[str, Any]]:
    resp = client.get("/api/conversations", headers=user["headers"])
    assert resp.status_code == 200, resp.text
    return [
        conv
        for conv in resp.json()["conversations"]
        if conv.get("kind") == "world"
    ]


def _settle_due_closing(env: Any) -> list[dict[str, Any]]:
    """Advance just past closing_at and trigger deterministic settlement."""
    import asyncio

    db = env.app.state.db
    row = db.conn.execute(
        "SELECT MIN(closing_at) AS close_at FROM conversations "
        "WHERE kind = 'world' AND archived_at IS NULL "
        "AND closing_at IS NOT NULL"
    ).fetchone()
    if row is None or row["close_at"] is None:
        return []
    close_at = int(row["close_at"])
    world = env.app.state.world
    events = world.materialize_world(close_at)
    if events:
        asyncio.run(world._dispatch_world_events(events))
    return events


def _inspect(client: TestClient, admin_headers: dict[str, str]) -> dict[str, Any]:
    resp = client.get(
        "/api/admin/world/inspect", headers=admin_headers
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _post_user_message(
    client: TestClient, user: dict[str, Any], conv_id: str, text: str,
    reply_to_id: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"type": "text", "text": text}
    if reply_to_id:
        payload["replyToId"] = reply_to_id
    resp = client.post(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        json=payload,
    )
    assert resp.status_code in {200, 201}, resp.text
    return resp.json()["message"]


def _post_bot_message(
    client: TestClient, bot: dict[str, Any], conv_id: str, text: str,
    reply_to_id: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"type": "text", "text": text}
    if reply_to_id:
        payload["replyToId"] = reply_to_id
    resp = client.post(
        f"/internal/conversations/{conv_id}/messages",
        headers=bot["headers"],
        json=payload,
    )
    assert resp.status_code in {200, 201}, resp.text
    return resp.json()["message"]


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    cfg = _config(tmp_path)
    bridge = _FakeBridge()
    app = create_app(cfg)
    app.state.runtime_bridge = bridge
    user_calls: list[tuple[str, dict[str, Any]]] = []
    bot_calls: list[tuple[str, dict[str, Any]]] = []
    broadcast_user_calls: list[tuple[list[str], dict[str, Any]]] = []
    broadcast_all_calls: list[dict[str, Any]] = []

    async def _spy_user(user_id: str, payload: dict[str, Any]) -> None:
        user_calls.append((str(user_id), dict(payload)))

    async def _spy_bot(bot_id: str, payload: dict[str, Any]) -> None:
        bot_calls.append((str(bot_id), dict(payload)))

    async def _spy_broadcast_users(
        user_ids: list[str], payload: dict[str, Any]
    ) -> None:
        broadcast_user_calls.append(([str(u) for u in user_ids], dict(payload)))

    async def _spy_broadcast_all(payload: dict[str, Any]) -> None:
        broadcast_all_calls.append(dict(payload))

    with TestClient(app) as client:
        token = _login(client, "admin", "admin-password")
        admin_headers = {"Authorization": f"Bearer {token}"}
        monkeypatch.setattr(app.state.hub, "send_to_user", _spy_user)
        monkeypatch.setattr(app.state.hub, "send_to_bot", _spy_bot)
        monkeypatch.setattr(
            app.state.hub, "broadcast_to_users", _spy_broadcast_users
        )
        monkeypatch.setattr(
            app.state.hub, "broadcast_to_all_users", _spy_broadcast_all
        )
        monkeypatch.setattr(app.state.hub, "is_bot_online", lambda _bid: True)
        monkeypatch.setattr(app.state.hub, "is_user_online", lambda _uid: True)
        yield SimpleNamespace(
            client=client,
            app=app,
            config=cfg,
            bridge=bridge,
            admin_headers=admin_headers,
            user_calls=user_calls,
            bot_calls=bot_calls,
            broadcast_user_calls=broadcast_user_calls,
            broadcast_all_calls=broadcast_all_calls,
        )


def test_arrived_false_defers_until_actual_arrival_and_then_creates_group(
    env: Any,
) -> None:
    client = env.client
    user = _make_user(client, env.admin_headers, "arrive-user", "王同学")
    proposer = _make_bot(client, env.admin_headers, "arrive-a", "甲")
    target = _make_bot(client, env.admin_headers, "arrive-b", "乙")
    lab_id = _resolve_place(client, proposer, "实验室")

    group = client.post(
        "/api/conversations",
        headers=env.admin_headers,
        json={
            "type": "group",
            "title": "约实验群",
            "userIds": [user["id"]],
            "botIds": [proposer["id"], target["id"]],
        },
    ).json()["conversation"]["id"]

    # Initially nobody is in the lab; user waits there with no bots yet.
    _user_present(client, user, "宿舍")
    _bot_present(client, proposer, "宿舍")
    _bot_present(client, target, "图书馆", place_id=None)
    assert _world_convs(client, user) == []

    proposal = client.post(
        "/internal/world/proposals",
        headers=proposer["headers"],
        json={
            "conversationId": group,
            "targets": [{"actorType": "bot", "actorId": target["id"]}],
            "mode": "physical",
            "location": "实验室",
            "placeId": lab_id,
            "placeScope": "local",
            "activity": "做实验",
            "ttlMinutes": 60,
            "timezone": TZ,
        },
    )
    assert proposal.status_code == 200, proposal.text
    proposal_id = proposal.json()["proposal"]["id"]

    accept = client.post(
        f"/internal/world/proposals/{proposal_id}/respond",
        headers=target["headers"],
        json={"decision": "accept", "arrived": False},
    )
    assert accept.status_code == 200, accept.text
    body = accept.json()
    assert body["scene"] is None
    assert body["proposal"]["status"] != "committed"
    # Target is en_route, not present, not in a scene and no group was made.
    target_view = client.get(
        "/internal/world/view",
        headers=target["headers"],
        params={"timezone": TZ},
    ).json()
    assert target_view["movementState"] == "en_route"
    assert target_view["destinationLocation"] == "实验室"
    assert target_view["placeId"] is None
    assert target_view["self"]["movementState"] == "en_route"
    assert _world_convs(client, user) == []
    inspect_before = _inspect(client, env.admin_headers)
    assert inspect_before["worldChats"] == []

    # Move user into the lab while target is still on the way: only one
    # bot (none) present => still no world chat.
    _user_present(client, user, "实验室")
    assert _world_convs(client, user) == []

    # Actual arrival triggers proposal commit, physical co-presence and group.
    arrived = client.put(
        "/internal/world/me",
        headers=target["headers"],
        json={
            "location": "实验室",
            "placeId": lab_id,
            "placeScope": "local",
            "activity": "做实验",
            "movementState": "present",
            "tier": "stable",
            "timezone": TZ,
        },
    )
    assert arrived.status_code == 200, arrived.text
    inspect_after = _inspect(client, env.admin_headers)
    active_chats = inspect_after["worldChats"]
    assert len(active_chats) == 1
    chat = active_chats[0]
    assert chat["title"] == "📍 实验室"
    assert chat["worldPlaceId"] == lab_id
    member_ids = {m["actorId"] for m in chat["members"]}
    assert {user["id"], proposer["id"], target["id"]} <= member_ids
    convs = _world_convs(client, user)
    assert len(convs) == 1
    assert convs[0]["kind"] == "world"
    assert convs[0]["worldPlaceId"] == lab_id
    assert convs[0]["archivedAt"] is None

    # Encounter greet candidate now carries the active world conversation id.
    greet_events = [
        payload
        for _bid, payload in env.bot_calls
        if payload.get("type") == "world.encounter.greet_candidate"
    ]
    assert greet_events
    assert any(
        payload.get("worldConversationId") == convs[0]["id"]
        for payload in greet_events
    )


def test_world_chat_dynamic_members_and_archive_lifecycle(
    env: Any,
) -> None:
    client = env.client
    user = _make_user(client, env.admin_headers, "dyn-user", "王同学")
    b1 = _make_bot(client, env.admin_headers, "dyn-b1", "甲")
    b2 = _make_bot(client, env.admin_headers, "dyn-b2", "乙")
    b3 = _make_bot(client, env.admin_headers, "dyn-b3", "丙")
    place_id = _resolve_place(client, b1, "301实验室")

    _user_present(client, user, "301实验室")
    assert _world_convs(client, user) == []

    _bot_present(client, b1, "301实验室", place_id=place_id)
    convs = _world_convs(client, user)
    assert len(convs) == 1
    conv_id = convs[0]["id"]
    assert convs[0]["title"] == "📍 301实验室"
    assert {m["profile"]["id"] for m in convs[0]["members"]} == {
        user["id"],
        b1["id"],
    }
    created_events = [
        p for _uid, p in env.user_calls if p.get("type") == "conversation.created"
    ]
    assert created_events
    assert created_events[0]["conversation"]["id"] == conv_id
    assert created_events[0]["conversation"]["kind"] == "world"
    assert created_events[0]["conversation"]["title"] == "📍 301实验室"

    _bot_present(client, b2, "301实验室", place_id=place_id)
    convs = _world_convs(client, user)
    assert {m["profile"]["id"] for m in convs[0]["members"]} == {
        user["id"],
        b1["id"],
        b2["id"],
    }
    updated_types = [
        p for _uid, p in env.user_calls if p.get("type") == "conversation.updated"
    ]
    assert updated_types
    assert len(updated_types[-1]["conversation"]["members"]) == 3

    _bot_present(client, b3, "301实验室", place_id=place_id)
    convs = _world_convs(client, user)
    assert len(convs[0]["members"]) == 4

    # Leave one bot: removed from active members and membership interval closed.
    _bot_present(client, b1, "图书馆", activity="看书")
    convs = _world_convs(client, user)
    assert {m["profile"]["id"] for m in convs[0]["members"]} == {
        user["id"],
        b2["id"],
        b3["id"],
    }
    db = env.app.state.db
    memberships = db.get_world_chat_memberships(conv_id, "bot", b1["id"])
    assert len(memberships) == 1
    assert memberships[0]["joined_at"] is not None
    assert memberships[0]["left_at"] is not None

    # Last bots leave => 15s grace closing, then empty archive.
    _bot_present(client, b2, "图书馆", activity="看书")
    _bot_present(client, b3, "图书馆", activity="看书")
    closing_convs = _world_convs(client, user)
    assert len(closing_convs) == 1
    assert closing_convs[0]["closingAt"] is not None
    assert closing_convs[0]["closingReason"] == "empty"
    assert any(
        p.get("type") == "conversation.closing"
        and p.get("reason") == "empty"
        for _uid, p in env.user_calls
    )
    _settle_due_closing(env)
    assert _world_convs(client, user) == []
    archived_events = [
        p for _uid, p in env.user_calls
        if p.get("type") == "conversation.archived"
    ]
    assert archived_events
    assert archived_events[-1]["conversationId"] == conv_id
    assert archived_events[-1]["reason"] == "empty"
    assert isinstance(archived_events[-1]["archivedAt"], int)
    row = db.get_conversation(conv_id)
    assert row is not None
    assert row["kind"] == "world"
    assert row["archived_at"] is not None
    assert row["archive_reason"] == "empty"
    open_memberships = [
        row
        for row in db.get_world_chat_memberships(conv_id)
        if row["left_at"] is None
    ]
    assert open_memberships == []
    bot_list = client.get(
        "/internal/conversations", headers=b2["headers"]
    )
    assert bot_list.status_code == 200
    assert all(
        c["id"] != conv_id for c in bot_list.json()["conversations"]
    )


def test_full_participation_interval_history_reply_and_last_message_filtering(
    env: Any,
) -> None:
    client = env.client
    user = _make_user(client, env.admin_headers, "hist-user", "王同学")
    b1 = _make_bot(client, env.admin_headers, "hist-b1", "甲")
    b2 = _make_bot(client, env.admin_headers, "hist-b2", "乙")
    place_id = _resolve_place(client, b1, "文献室")
    _user_present(client, user, "文献室")
    _bot_present(client, b1, "文献室", place_id=place_id)
    _bot_present(client, b2, "文献室", place_id=place_id)
    conv_id = _world_convs(client, user)[0]["id"]

    msg1 = _post_user_message(client, user, conv_id, "第一段可见")
    # b1 leaves while user+b2 remain active.
    _bot_present(client, b1, "图书馆", activity="离开了")
    db = env.app.state.db
    assert db.get_latest_message(
        conv_id, viewer_type="bot", viewer_id=b1["id"]
    )["id"] == msg1["id"]

    hidden_msg = _post_bot_message(client, b2, conv_id, "b1不在场期间")
    # Also create a message after b1 re-enters, replying to hidden_msg and msg1.
    _bot_present(client, b1, "文献室", place_id=place_id)
    reply_hidden = _post_user_message(
        client, user, conv_id, "回复隐藏", reply_to_id=hidden_msg["id"]
    )
    reply_visible = _post_user_message(
        client, user, conv_id, "回复可见", reply_to_id=msg1["id"]
    )
    msg3 = _post_bot_message(client, b1, conv_id, "b1回来后的发言")

    # b1 has two membership intervals; hidden_msg (middle interval) is excluded.
    intervals = db.get_world_membership_intervals(
        conv_id, "bot", b1["id"]
    )
    assert len(intervals) == 2
    rows, _has_more = db.list_messages(
        conv_id,
        limit=100,
        viewer_type="bot",
        viewer_id=b1["id"],
    )
    ids = {row["id"] for row in rows}
    assert msg1["id"] in ids
    assert hidden_msg["id"] not in ids
    assert reply_hidden["id"] in ids
    assert reply_visible["id"] in ids
    assert msg3["id"] in ids

    # Reply preview to an out-of-interval message is stripped/redacted.
    from chat_server.serializers import message_view

    view_hidden_reply = message_view(
        db, env.app.state.hub, db.get_message(reply_hidden["id"]),
        viewer_type="bot", viewer_id=b1["id"],
    )
    assert view_hidden_reply["replyToId"] is None
    assert view_hidden_reply.get("replyTo") is None
    view_visible_reply = message_view(
        db, env.app.state.hub, db.get_message(reply_visible["id"]),
        viewer_type="bot", viewer_id=b1["id"],
    )
    assert view_visible_reply["replyToId"] == msg1["id"]
    assert view_visible_reply["replyTo"]["id"] == msg1["id"]

    # lastMessage preview uses the viewer's latest visible message.
    from chat_server.serializers import conversation_view

    conv_row = db.get_conversation(conv_id)
    assert conv_row is not None
    bot_conv_view = conversation_view(
        db, env.app.state.hub, conv_row,
        viewer_type="bot", viewer_id=b1["id"],
    )
    assert bot_conv_view["lastMessage"]["id"] == msg3["id"]
    assert bot_conv_view["kind"] == "world"
    assert bot_conv_view["worldPlaceId"] == place_id

    # Bot internal state endpoint uses the same viewer-filtered latest message.
    state = client.get(
        f"/internal/conversations/{conv_id}/state",
        headers=b1["headers"],
    )
    assert state.status_code == 200, state.text
    assert state.json()["latestMessageId"] == msg3["id"]

    # Client user history must also respect all of the caller's intervals.
    # Simulate a second user interval split for coverage of the same SQL.
    user_intervals = db.get_world_membership_intervals(
        conv_id, "user", user["id"]
    )
    assert len(user_intervals) == 1
    # user sees everything because continuous presence.
    user_msgs = client.get(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        params={"limit": 100},
    ).json()["messages"]
    assert hidden_msg["id"] in {m["id"] for m in user_msgs}

    # Manually split the user's interval around hidden_msg and verify filter.
    hidden_created = int(db.get_message(hidden_msg["id"])["created_at"])
    conn = db.conn
    with db._db_lock, conn:
        row = conn.execute(
            "SELECT id FROM world_chat_memberships WHERE conversation_id = ? "
            "AND actor_type = 'user' AND actor_id = ? ORDER BY id LIMIT 1",
            (conv_id, user["id"]),
        ).fetchone()
        first_id = int(row["id"])
        conn.execute(
            "UPDATE world_chat_memberships SET left_at = ? WHERE id = ?",
            (hidden_created - 1, first_id),
        )
        conn.execute(
            "INSERT INTO world_chat_memberships("
            "conversation_id, actor_type, actor_id, joined_at, left_at"
            ") VALUES (?, 'user', ?, ?, NULL)",
            (conv_id, user["id"], hidden_created + 1),
        )
    user_rows, _ = db.list_messages(
        conv_id, limit=100, viewer_type="user", viewer_id=user["id"]
    )
    user_ids = {row["id"] for row in user_rows}
    assert msg1["id"] in user_ids
    assert hidden_msg["id"] not in user_ids


def test_user_leave_archives_and_end_activity_suppresses_no_resurrection(
    env: Any,
) -> None:
    client = env.client
    user = _make_user(client, env.admin_headers, "leave-user", "王同学")
    b1 = _make_bot(client, env.admin_headers, "leave-b1", "甲")
    b2 = _make_bot(client, env.admin_headers, "leave-b2", "乙")
    place_id = _resolve_place(client, b1, "排练室")

    _user_present(client, user, "排练室")
    _bot_present(client, b1, "排练室", place_id=place_id)
    _bot_present(client, b2, "排练室", place_id=place_id)
    conv_id = _world_convs(client, user)[0]["id"]

    # User leaves -> archived user_left and closed membership.
    leave = client.put(
        "/api/world/me",
        headers=user["headers"],
        json={"action": "leave"},
    )
    assert leave.status_code == 200, leave.text
    closing = _world_convs(client, user)
    assert len(closing) == 1
    assert closing[0]["closingAt"] is not None
    assert closing[0]["closingReason"] == "user_left"
    assert any(
        p.get("type") == "conversation.closing"
        and p.get("reason") == "user_left"
        for _uid, p in env.user_calls
    )
    _settle_due_closing(env)
    assert _world_convs(client, user) == []
    archived = [
        p for _uid, p in env.user_calls
        if p.get("type") == "conversation.archived"
    ]
    assert archived[-1]["conversationId"] == conv_id
    assert archived[-1]["reason"] == "user_left"
    db = env.app.state.db
    assert db.get_conversation(conv_id)["archive_reason"] == "user_left"
    assert all(
        row["left_at"] is not None
        for row in db.get_world_chat_memberships(conv_id)
    )

    # Re-entering same place creates a fresh world chat.
    _user_present(client, user, "排练室")
    convs = _world_convs(client, user)
    assert len(convs) == 1
    new_conv_id = convs[0]["id"]
    assert new_conv_id != conv_id

    # Build an explicit physical scene in the same place so end_activity works.
    group = client.post(
        "/api/conversations",
        headers=env.admin_headers,
        json={
            "type": "group",
            "title": "排练群",
            "userIds": [user["id"]],
            "botIds": [b1["id"], b2["id"]],
        },
    ).json()["conversation"]["id"]
    prop = client.post(
        "/internal/world/proposals",
        headers=b1["headers"],
        json={
            "conversationId": group,
            "targets": [{"actorType": "bot", "actorId": b2["id"]}],
            "mode": "physical",
            "location": "排练室",
            "placeId": place_id,
            "placeScope": "local",
            "activity": "排练",
            "ttlMinutes": 60,
            "timezone": TZ,
        },
    ).json()["proposal"]
    accepted = client.post(
        f"/internal/world/proposals/{prop['id']}/respond",
        headers=b2["headers"],
        json={"decision": "accept", "arrived": True},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["scene"] is not None

    end = client.put(
        "/internal/world/me",
        headers=b1["headers"],
        json={
            "location": "排练室",
            "placeId": place_id,
            "placeScope": "local",
            "sceneAction": "end_activity",
            "timezone": TZ,
        },
    )
    assert end.status_code == 200, end.text
    ended_closing = _world_convs(client, user)
    assert len(ended_closing) == 1
    assert ended_closing[0]["closingReason"] == "ended"
    assert ended_closing[0]["closingAt"] is not None
    assert any(
        p.get("type") == "conversation.closing"
        and p.get("reason") == "ended"
        and p.get("conversationId") == new_conv_id
        for _uid, p in env.user_calls
    )
    _settle_due_closing(env)
    assert _world_convs(client, user) == []
    ended_events = [
        p for _uid, p in env.user_calls
        if p.get("type") == "conversation.archived"
        and p.get("reason") == "ended"
    ]
    assert ended_events
    assert ended_events[-1]["conversationId"] == new_conv_id
    assert db.get_conversation(new_conv_id)["archive_reason"] == "ended"

    # Same wave remains present: materialize / view refreshes must NOT recreate.
    for _ in range(3):
        client.get(
            "/internal/world/view",
            headers=b1["headers"],
            params={"timezone": TZ},
        )
        client.get(
            "/api/world/me", headers=user["headers"], params={"timezone": TZ}
        )
        assert _world_convs(client, user) == []
    assert _inspect(client, env.admin_headers)["worldChats"] == []

    # A genuinely new arrival at the place releases suppression and recreates.
    b3 = _make_bot(client, env.admin_headers, "leave-b3", "丙")
    _bot_present(client, b3, "排练室", place_id=place_id)
    convs = _world_convs(client, user)
    assert len(convs) == 1
    assert convs[0]["id"] not in {conv_id, new_conv_id}


def test_admin_hot_disable_archives_all_active_world_chats_and_broadcasts(
    env: Any,
) -> None:
    client = env.client
    user = _make_user(client, env.admin_headers, "disable-user", "王同学")
    bot = _make_bot(client, env.admin_headers, "disable-bot", "甲")
    place_id = _resolve_place(client, bot, "咖啡角")
    _user_present(client, user, "咖啡角")
    _bot_present(client, bot, "咖啡角", place_id=place_id)
    conv_id = _world_convs(client, user)[0]["id"]

    resp = client.put(
        "/api/admin/runtime/global",
        headers=env.admin_headers,
        json={"worldStateEnabled": False},
    )
    assert resp.status_code == 200, resp.text
    assert env.app.state.config.world_state_enabled is False
    archived_payload = next(
        payload for _users, payload in env.broadcast_user_calls
        if payload.get("type") == "conversation.archived"
    )
    assert archived_payload["conversationId"] == conv_id
    assert archived_payload["reason"] == "disabled"
    assert isinstance(archived_payload["archivedAt"], int)
    assert any(
        payload.get("type") == "world.view.updated"
        and payload.get("view", {}).get("enabled") is False
        for payload in env.broadcast_all_calls
    ) or any(
        payload.get("type") == "world.view.updated"
        and payload.get("view", {}).get("enabled") is False
        for _uid, payload in env.user_calls
    )
    row = env.app.state.db.get_conversation(conv_id)
    assert row["archived_at"] is not None
    assert row["archive_reason"] == "disabled"
    assert all(
        m["left_at"] is not None
        for m in env.app.state.db.get_world_chat_memberships(conv_id)
    )
    assert _world_convs(client, user) == []

    # Both client and bot posting to archived world chat return 400 error code.
    client_post = client.post(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        json={"type": "text", "text": "还能发吗"},
    )
    assert client_post.status_code == 400
    assert client_post.json()["error"]["code"] == "WORLD_CHAT_ARCHIVED"
    bot_post = client.post(
        f"/internal/conversations/{conv_id}/messages",
        headers=bot["headers"],
        json={"type": "text", "text": "还能发吗"},
    )
    assert bot_post.status_code == 400
    assert bot_post.json()["error"]["code"] == "WORLD_CHAT_ARCHIVED"


def test_manual_management_endpoints_and_no_user_or_area_private_chats(
    env: Any,
) -> None:
    client = env.client
    user = _make_user(client, env.admin_headers, "guard-user", "王同学")
    bot_a = _make_bot(client, env.admin_headers, "guard-a", "甲")
    bot_b = _make_bot(client, env.admin_headers, "guard-b", "乙")
    place_id = _resolve_place(client, bot_a, "活动室")
    # Pure bot co-presence never creates a world chat.
    _bot_present(client, bot_a, "活动室", place_id=place_id)
    _bot_present(client, bot_b, "活动室", place_id=place_id)
    for _ in range(2):
        client.get(
            "/internal/world/view",
            headers=bot_a["headers"],
            params={"timezone": TZ},
        )
    assert _inspect(client, env.admin_headers)["worldChats"] == []

    # Area place never creates even with user + bot present.
    area_id = _resolve_place(
        client, bot_a, "整个校园", scope="area"
    )
    _user_present(client, user, "整个校园")
    _bot_present(
        client, bot_a, "整个校园",
        place_id=area_id, place_scope="area",
    )
    # Directly ensure user is in the same area place.
    client.post(
        "/internal/world/user-note",
        headers=bot_a["headers"],
        json={
            "userId": user["id"],
            "conversationId": client.post(
                "/api/conversations",
                headers=env.admin_headers,
                json={
                    "type": "group",
                    "title": "区域群",
                    "userIds": [user["id"]],
                    "botIds": [bot_a["id"]],
                },
            ).json()["conversation"]["id"],
            "location": "整个校园",
            "placeId": area_id,
            "placeScope": "area",
            "activity": "逛校园",
            "presenceAction": "present",
            "timezone": TZ,
        },
    )
    assert _inspect(client, env.admin_headers)["worldChats"] == []

    # Private local place never creates even with user + bot present.
    private_id = _resolve_place(
        client, bot_a, "密室", scope="local", visibility="private"
    )
    private_group = client.post(
        "/api/conversations",
        headers=env.admin_headers,
        json={
            "type": "group",
            "title": "私密群",
            "userIds": [user["id"]],
            "botIds": [bot_a["id"]],
        },
    ).json()["conversation"]["id"]
    note_private = client.post(
        "/internal/world/user-note",
        headers=bot_a["headers"],
        json={
            "userId": user["id"],
            "conversationId": private_group,
            "location": "密室",
            "placeId": private_id,
            "placeScope": "local",
            "activity": "发呆",
            "presenceAction": "present",
            "timezone": TZ,
        },
    )
    assert note_private.status_code == 200, note_private.text
    # private places still resolve but no world chat can be created.
    _bot_present(
        client, bot_a, "密室",
        place_id=private_id, place_scope="local",
    )
    assert _inspect(client, env.admin_headers)["worldChats"] == []

    # Return to valid open local place; create a real active world chat.
    _user_present(client, user, "活动室")
    _bot_present(client, bot_a, "活动室", place_id=place_id)
    convs = _world_convs(client, user)
    assert len(convs) == 1
    conv_id = convs[0]["id"]

    patch = client.patch(
        f"/api/conversations/{conv_id}",
        headers=env.admin_headers,
        json={"title": "改个名"},
    )
    assert patch.status_code == 400
    assert patch.json()["error"]["code"] == "WORLD_CHAT_MANAGED_BY_ENGINE"
    add_member = client.post(
        f"/api/conversations/{conv_id}/members",
        headers=env.admin_headers,
        json={"botIds": [bot_b["id"]]},
    )
    assert add_member.status_code == 400
    assert add_member.json()["error"]["code"] == "WORLD_CHAT_MANAGED_BY_ENGINE"
    remove_member = client.delete(
        f"/api/conversations/{conv_id}/members/bot/{bot_a['id']}",
        headers=env.admin_headers,
    )
    assert remove_member.status_code == 400
    assert remove_member.json()["error"]["code"] == "WORLD_CHAT_MANAGED_BY_ENGINE"
    delete_conv = client.delete(
        f"/api/conversations/{conv_id}",
        headers=env.admin_headers,
    )
    assert delete_conv.status_code == 400
    assert delete_conv.json()["error"]["code"] == "WORLD_CHAT_MANAGED_BY_ENGINE"

def test_archived_world_chat_blocks_slash_command_and_card_action(
    env: Any,
) -> None:
    client = env.client
    user = _make_user(client, env.admin_headers, "arch-cmd-user", "王同学")
    bot = _make_bot(client, env.admin_headers, "arch-cmd-bot", "甲")
    place_id = _resolve_place(client, bot, "归档操作室")
    _user_present(client, user, "归档操作室")
    _bot_present(client, bot, "归档操作室", place_id=place_id)
    conv_id = str(_world_convs(client, user)[0]["id"])

    card_resp = client.post(
        f"/internal/conversations/{conv_id}/messages",
        headers=bot["headers"],
        json={
            "type": "card",
            "card": {
                "cardType": "poll",
                "title": "现场投票",
                "options": [
                    {"id": "a", "label": "方案A"},
                    {"id": "b", "label": "方案B"},
                ],
            },
        },
    )
    assert card_resp.status_code in {200, 201}, card_resp.text
    card_message_id = str(card_resp.json()["message"]["id"])

    leave = client.put(
        "/api/world/me",
        headers=user["headers"],
        json={"action": "leave"},
    )
    assert leave.status_code == 200, leave.text
    assert _world_convs(client, user) != []
    _settle_due_closing(env)
    assert _world_convs(client, user) == []

    command_resp = client.post(
        f"/api/conversations/{conv_id}/command",
        headers=user["headers"],
        json={"command": "/help"},
    )
    assert command_resp.status_code == 400, command_resp.text
    assert (
        command_resp.json()["error"]["code"] == "WORLD_CHAT_ARCHIVED"
    )

    action_resp = client.post(
        f"/api/messages/{card_message_id}/card-action",
        headers=user["headers"],
        json={"optionId": "a"},
    )
    assert action_resp.status_code == 400, action_resp.text
    assert (
        action_resp.json()["error"]["code"] == "WORLD_CHAT_ARCHIVED"
    )
    # Card action was not applied and archived chat stayed intact.
    assert client.get(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
    ).status_code == 200
    actions = env.app.state.db.get_card_actions(card_message_id)
    assert actions == []


def test_committed_proposal_late_accept_syncs_world_chat_members_and_views(
    env: Any,
) -> None:
    client = env.client
    user = _make_user(client, env.admin_headers, "late-user", "王同学")
    proposer = _make_bot(client, env.admin_headers, "late-a", "苏禾")
    early = _make_bot(client, env.admin_headers, "late-b", "南枝")
    late = _make_bot(client, env.admin_headers, "late-c", "程飒")
    place_id = _resolve_place(client, proposer, "迟到实验室")
    _user_present(client, user, "迟到实验室")
    _bot_present(client, proposer, "迟到实验室", place_id=place_id)
    _bot_present(client, early, "迟到实验室", place_id=place_id)
    _bot_present(client, late, "图书馆", activity="看书")

    group = client.post(
        "/api/conversations",
        headers=env.admin_headers,
        json={
            "type": "group",
            "title": "迟到赴约群",
            "userIds": [user["id"]],
            "botIds": [proposer["id"], early["id"], late["id"]],
        },
    ).json()["conversation"]["id"]
    proposal = client.post(
        "/internal/world/proposals",
        headers=proposer["headers"],
        json={
            "conversationId": group,
            "targets": [
                {"actorType": "bot", "actorId": early["id"]},
                {"actorType": "bot", "actorId": late["id"]},
            ],
            "mode": "physical",
            "location": "迟到实验室",
            "placeId": place_id,
            "placeScope": "local",
            "activity": "讨论",
            "ttlMinutes": 60,
            "timezone": TZ,
        },
    )
    assert proposal.status_code == 200, proposal.text
    proposal_id = str(proposal.json()["proposal"]["id"])
    first_accept = client.post(
        f"/internal/world/proposals/{proposal_id}/respond",
        headers=early["headers"],
        json={"decision": "accept", "arrived": True},
    )
    assert first_accept.status_code == 200, first_accept.text
    assert first_accept.json()["scene"] is not None

    convs = _world_convs(client, user)
    assert len(convs) == 1
    conv_id = str(convs[0]["id"])
    assert early["id"] in {
        member["profile"]["id"] for member in convs[0]["members"]
    }
    assert late["id"] not in {
        member["profile"]["id"] for member in convs[0]["members"]
    }
    env.user_calls.clear()

    late_accept = client.post(
        f"/internal/world/proposals/{proposal_id}/respond",
        headers=late["headers"],
        json={"decision": "accept", "arrived": True},
    )
    assert late_accept.status_code == 200, late_accept.text
    late_body = late_accept.json()
    assert late_body["scene"] is not None
    assert any(
        member["actorId"] == late["id"]
        for member in late_body["scene"]["members"]
    )

    convs_after = _world_convs(client, user)
    assert len(convs_after) == 1
    assert late["id"] in {
        member["profile"]["id"] for member in convs_after[0]["members"]
    }
    memberships = env.app.state.db.get_world_chat_memberships(
        conv_id, "bot", late["id"]
    )
    assert memberships
    assert any(row["left_at"] is None for row in memberships)

    user_events = [
        payload for uid, payload in env.user_calls if uid == user["id"]
    ]
    updated_events = [
        payload
        for payload in user_events
        if payload.get("type") == "conversation.updated"
    ]
    assert updated_events
    assert any(
        late["id"]
        in {
            member["profile"]["id"]
            for member in payload.get("conversation", {}).get(
                "members", []
            )
        }
        for payload in updated_events
    )
    assert any(
        payload.get("type") == "world.view.updated"
        for payload in user_events
    )

def test_bot_typing_on_archived_world_chat_returns_400(
    env: Any,
) -> None:
    client = env.client
    user = _make_user(client, env.admin_headers, "typing-user", "王同学")
    bot = _make_bot(client, env.admin_headers, "typing-bot", "甲")
    place_id = _resolve_place(client, bot, "打字实验室")
    _user_present(client, user, "打字实验室")
    _bot_present(client, bot, "打字实验室", place_id=place_id)
    conv_id = str(_world_convs(client, user)[0]["id"])
    leave = client.put(
        "/api/world/me",
        headers=user["headers"],
        json={"action": "leave"},
    )
    assert leave.status_code == 200, leave.text
    _settle_due_closing(env)
    env.user_calls.clear()
    env.broadcast_user_calls.clear()
    typing = client.post(
        f"/internal/conversations/{conv_id}/typing",
        headers=bot["headers"],
        json={"isTyping": True},
    )
    assert typing.status_code == 400, typing.text
    assert typing.json()["error"]["code"] == "WORLD_CHAT_ARCHIVED"
    # No ghost typing.status broadcast was emitted for the archived chat.
    assert not any(
        payload.get("type") == "typing.status"
        for _uid, payload in env.user_calls
    )
    assert not any(
        payload.get("type") == "typing.status"
        for _users, payload in env.broadcast_user_calls
    )

def test_world_chat_closing_grace_goodbye_cancel_archive_and_disabled(
    env: Any,
) -> None:
    client = env.client
    user = _make_user(client, env.admin_headers, "grace-user", "王同学")
    b1 = _make_bot(client, env.admin_headers, "grace-b1", "甲")
    b2 = _make_bot(client, env.admin_headers, "grace-b2", "乙")
    place_id = _resolve_place(client, b1, "宽限排练室")
    _user_present(client, user, "宽限排练室")
    _bot_present(client, b1, "宽限排练室", place_id=place_id)
    _bot_present(client, b2, "宽限排练室", place_id=place_id)
    conv_id = str(_world_convs(client, user)[0]["id"])
    env.user_calls.clear()
    env.bot_calls.clear()

    leave = client.put(
        "/api/world/me",
        headers=user["headers"],
        json={"action": "leave"},
    )
    assert leave.status_code == 200, leave.text
    user_closing = [
        payload
        for uid, payload in env.user_calls
        if uid == user["id"]
        and payload.get("type") == "conversation.closing"
    ]
    assert user_closing
    closing_event = user_closing[-1]
    assert closing_event["conversationId"] == conv_id
    assert closing_event["reason"] == "user_left"
    assert closing_event["graceSeconds"] == 15
    assert isinstance(closing_event["closeAt"], int)
    close_at = int(closing_event["closeAt"])
    assert close_at > 0
    bot_closing = [
        payload
        for bid, payload in env.bot_calls
        if bid == b1["id"]
        and payload.get("type") == "conversation.closing"
    ]
    assert bot_closing and bot_closing[-1]["conversationId"] == conv_id
    closing_convs = _world_convs(client, user)
    assert len(closing_convs) == 1
    assert closing_convs[0]["closingAt"] == close_at
    assert closing_convs[0]["closingReason"] == "user_left"

    # Original members can still say goodbye during the 15s grace window.
    bot_goodbye = _post_bot_message(
        client, b1, conv_id, "大家再见，我先撤啦"
    )
    user_goodbye = _post_user_message(
        client, user, conv_id, "我也先走一步"
    )
    assert bot_goodbye["id"] and user_goodbye["id"]

    # Returning to the same place with a bot within grace cancels closing.
    _user_present(client, user, "宽限排练室")
    cancelled_convs = _world_convs(client, user)
    assert len(cancelled_convs) == 1
    assert cancelled_convs[0]["closingAt"] is None
    assert cancelled_convs[0]["closingReason"] is None
    cancelled_events = [
        payload
        for uid, payload in env.user_calls
        if uid == user["id"]
        and payload.get("type") == "conversation.updated"
        and payload.get("conversation", {}).get("id") == conv_id
    ]
    assert cancelled_events
    assert cancelled_events[-1]["conversation"]["closingAt"] is None
    assert not any(
        payload.get("type") == "conversation.archived"
        and payload.get("conversationId") == conv_id
        for uid, payload in env.user_calls
        if uid == user["id"]
    )

    # Leaving again and letting the grace deadline pass archives formally.
    leave_again = client.put(
        "/api/world/me",
        headers=user["headers"],
        json={"action": "leave"},
    )
    assert leave_again.status_code == 200, leave_again.text
    row = env.app.state.db.get_conversation(conv_id)
    close_at_2 = int(row["closing_at"])
    _settle_due_closing(env)
    archived_events = [
        payload
        for uid, payload in env.user_calls
        if payload.get("type") == "conversation.archived"
        and payload.get("conversationId") == conv_id
    ]
    assert archived_events
    assert archived_events[-1]["reason"] == "user_left"
    assert archived_events[-1]["archivedAt"] == close_at_2
    archived_row = env.app.state.db.get_conversation(conv_id)
    assert archived_row["archived_at"] == close_at_2
    assert archived_row["archive_reason"] == "user_left"
    assert archived_row["closing_at"] is None
    assert all(
        membership["left_at"] is not None
        for membership in env.app.state.db.get_world_chat_memberships(
            conv_id
        )
    )
    for resp in (
        client.post(
            f"/api/conversations/{conv_id}/messages",
            headers=user["headers"],
            json={"type": "text", "text": "还能说吗"},
        ),
        client.post(
            f"/internal/conversations/{conv_id}/messages",
            headers=b1["headers"],
            json={"type": "text", "text": "还能说吗"},
        ),
    ):
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "WORLD_CHAT_ARCHIVED"

    # Admin disabling world state still archives immediately, no grace.
    _user_present(client, user, "宽限排练室")
    fresh_convs = _world_convs(client, user)
    assert len(fresh_convs) == 1
    fresh_id = str(fresh_convs[0]["id"])
    assert fresh_id != conv_id
    env.user_calls.clear()
    env.bot_calls.clear()
    disable = client.put(
        "/api/admin/runtime/global",
        headers=env.admin_headers,
        json={"worldStateEnabled": False},
    )
    assert disable.status_code == 200, disable.text
    fresh_row = env.app.state.db.get_conversation(fresh_id)
    assert fresh_row["archived_at"] is not None
    assert fresh_row["archive_reason"] == "disabled"
    assert fresh_row["closing_at"] is None
    assert not any(
        payload.get("type") == "conversation.closing"
        and payload.get("reason") == "disabled"
        for uid, payload in env.user_calls
    )
    assert any(
        payload.get("type") == "conversation.archived"
        and payload.get("conversationId") == fresh_id
        and payload.get("reason") == "disabled"
        for users, payload in env.broadcast_user_calls
    ) or any(
        payload.get("type") == "conversation.archived"
        and payload.get("conversationId") == fresh_id
        and payload.get("reason") == "disabled"
        for uid, payload in env.user_calls
    ) or any(
        payload.get("type") == "conversation.archived"
        and payload.get("conversationId") == fresh_id
        and payload.get("reason") == "disabled"
        for bid, payload in env.bot_calls
    )


def test_bot_scene_action_leave_exits_place_and_world_chat(
    env: Any,
) -> None:
    client = env.client
    user = _make_user(client, env.admin_headers, "leave-user", "王同学")
    b1 = _make_bot(client, env.admin_headers, "leave-b1", "甲")
    b2 = _make_bot(client, env.admin_headers, "leave-b2", "乙")
    place_id = _resolve_place(client, b1, "会客厅")
    _user_present(client, user, "会客厅")
    _bot_present(client, b1, "会客厅", place_id=place_id)
    _bot_present(client, b2, "会客厅", place_id=place_id)

    def _bot_member_ids(conv: dict[str, Any]) -> list[str]:
        return [
            str(m["profile"]["id"])
            for m in conv.get("members", [])
            if m.get("type") == "bot"
        ]

    convs = _world_convs(client, user)
    assert len(convs) == 1
    conv_id = str(convs[0]["id"])
    assert set(_bot_member_ids(convs[0])) == {b1["id"], b2["id"]}

    # Bot 1 calls sceneAction="leave" without naming a new destination:
    # must leave the place and be removed from the world chat.
    res1 = client.put(
        "/internal/world/me",
        headers=b1["headers"],
        json={"sceneAction": "leave", "activity": "往外走"},
    )
    assert res1.status_code == 200, res1.text
    assert res1.json().get("placeId") is None
    assert res1.json()["self"]["location"] == "unknown"
    assert res1.json()["self"]["activity"] == "unknown"
    convs_after_b1 = _world_convs(client, user)
    assert len(convs_after_b1) == 1
    assert _bot_member_ids(convs_after_b1[0]) == [b2["id"]]

    # Bot 2 also calls sceneAction="leave": last bot leaves -> enters closing.
    res2 = client.put(
        "/internal/world/me",
        headers=b2["headers"],
        json={"sceneAction": "leave"},
    )
    assert res2.status_code == 200, res2.text
    assert res2.json().get("placeId") is None
    row = env.app.state.db.get_conversation(conv_id)
    assert row is not None
    assert row["closing_at"] is not None
    assert row["closing_reason"] == "empty"

def test_multi_user_closing_deadline_not_reset_and_return_cancels(
    env: Any,
) -> None:
    client = env.client
    clock = {"now": 1_800_000_000_000}
    env.app.state.world.clock = lambda: clock["now"]
    db = env.app.state.db
    u1 = _make_user(client, env.admin_headers, "multi-u1", "王同学")
    u2 = _make_user(client, env.admin_headers, "multi-u2", "李同学")
    bot = _make_bot(client, env.admin_headers, "multi-bot", "甲")
    place_id = _resolve_place(client, bot, "多人宽限室")
    _user_present(client, u1, "多人宽限室")
    _user_present(client, u2, "多人宽限室")
    _bot_present(client, bot, "多人宽限室", place_id=place_id)
    conv_id = str(_world_convs(client, u1)[0]["id"])
    assert {m["profile"]["id"] for m in _world_convs(client, u1)[0]["members"]} >= {
        u1["id"],
        u2["id"],
        bot["id"],
    }
    env.user_calls.clear()
    env.bot_calls.clear()
    env.broadcast_user_calls.clear()
    env.broadcast_all_calls.clear()

    leave = client.put(
        "/api/world/me",
        headers=u1["headers"],
        json={"action": "leave"},
    )
    assert leave.status_code == 200, leave.text
    row = db.get_conversation(conv_id)
    assert row["closing_at"] is not None
    assert row["closing_reason"] == "user_left"
    original_close_at = int(row["closing_at"])
    assert original_close_at == clock["now"] + 15_000

    def _event_count(event_type: str, target_conv_id: str) -> int:
        count = 0
        for _uid, payload in env.user_calls:
            if payload.get("type") != event_type:
                continue
            if event_type == "conversation.closing":
                count += int(
                    payload.get("conversationId") == target_conv_id
                )
            else:
                count += int(
                    payload.get("conversation", {}).get("id")
                    == target_conv_id
                )
        for _bid, payload in env.bot_calls:
            if payload.get("type") != event_type:
                continue
            if event_type == "conversation.closing":
                count += int(
                    payload.get("conversationId") == target_conv_id
                )
            else:
                count += int(
                    payload.get("conversation", {}).get("id")
                    == target_conv_id
                )
        return count

    closing_before = _event_count("conversation.closing", conv_id)
    updated_before = _event_count("conversation.updated", conv_id)
    assert closing_before > 0

    # Repeated refreshes/settlements every 5s must keep the original deadline
    # and never re-emit conversation.closing / conversation.updated.
    for _ in range(2):
        clock["now"] += 5_000
        assert client.get(
            "/api/world/me", headers=u2["headers"]
        ).status_code == 200
        assert client.get(
            "/internal/world/view",
            headers=bot["headers"],
            params={"timezone": TZ},
        ).status_code == 200
        row = db.get_conversation(conv_id)
        assert row is not None
        assert int(row["closing_at"]) == original_close_at
        assert row["closing_reason"] == "user_left"
        assert row["archived_at"] is None
        assert _event_count("conversation.closing", conv_id) == closing_before
        assert _event_count("conversation.updated", conv_id) == updated_before

    # Passing the original deadline archives at the original timestamp.
    clock["now"] = original_close_at
    assert client.get(
        "/api/world/me", headers=u2["headers"]
    ).status_code == 200
    archived_row = db.get_conversation(conv_id)
    assert archived_row is not None
    assert archived_row["archived_at"] == original_close_at
    assert archived_row["archive_reason"] == "user_left"
    assert archived_row["closing_at"] is None
    archived_events = [
        payload
        for uid, payload in env.user_calls
        if uid == u2["id"]
        and payload.get("type") == "conversation.archived"
        and payload.get("conversationId") == conv_id
    ]
    assert archived_events
    assert archived_events[-1]["archivedAt"] == original_close_at

    # A fresh chat for remaining user+bot exists; u1 re-enters then leaves and
    # truly returns within grace -> closing must cancel normally.
    remaining_convs = _world_convs(client, u2)
    assert remaining_convs
    new_conv_id = str(remaining_convs[0]["id"])
    assert new_conv_id != conv_id
    _user_present(client, u1, "多人宽限室")
    joined_convs = _world_convs(client, u1)
    assert any(str(c["id"]) == new_conv_id for c in joined_convs)
    leave2 = client.put(
        "/api/world/me",
        headers=u1["headers"],
        json={"action": "leave"},
    )
    assert leave2.status_code == 200, leave2.text
    row2 = db.get_conversation(new_conv_id)
    assert row2["closing_at"] is not None
    assert row2["closing_reason"] == "user_left"
    close_at2 = int(row2["closing_at"])
    clock["now"] += 5_000
    assert clock["now"] < close_at2
    assert client.get(
        "/api/world/me", headers=u2["headers"]
    ).status_code == 200
    row2_after_refresh = db.get_conversation(new_conv_id)
    assert int(row2_after_refresh["closing_at"]) == close_at2

    env.user_calls.clear()
    env.bot_calls.clear()
    _user_present(client, u1, "多人宽限室")
    cancelled_row = db.get_conversation(new_conv_id)
    assert cancelled_row is not None
    assert cancelled_row["closing_at"] is None
    assert cancelled_row["closing_reason"] is None
    assert cancelled_row["archived_at"] is None
    updated_events = [
        payload
        for uid, payload in env.user_calls
        if payload.get("type") == "conversation.updated"
        and payload.get("conversation", {}).get("id") == new_conv_id
    ]
    assert updated_events
    assert not any(
        payload.get("type") == "conversation.archived"
        and payload.get("conversationId") == new_conv_id
        for _uid, payload in env.user_calls
    )


def test_actor_ttl_deadline_and_read_route_schedule_closing_timer(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = env.client
    admin = env.admin_headers
    clock = {"now": 1_800_000_000_000}
    env.app.state.world.clock = lambda: clock["now"]
    db = env.app.state.db
    world = env.app.state.world

    user = _make_user(client, admin, "timer-u", "王同学")
    bot = _make_bot(client, admin, "timer-b", "苏禾")
    place_id = _resolve_place(client, bot, "餐厅")

    # Put user and bot in 餐厅 with a 10-minute user TTL.
    res_u = client.put(
        "/api/world/me",
        headers=user["headers"],
        json={
            "action": "present",
            "location": "餐厅",
            "activity": "吃饭",
            "ttlMinutes": 10,
        },
    )
    assert res_u.status_code == 200, res_u.text
    _bot_present(client, bot, "餐厅", place_id=place_id, activity="聊天")

    convs = _world_convs(client, user)
    assert len(convs) == 1
    conv_id = str(convs[0]["id"])

    # 1) _next_world_deadline_ms must include world_actors.expires_at!
    user_actor = db.conn.execute(
        "SELECT expires_at FROM world_actors WHERE actor_type = 'user' AND actor_id = ?",
        (user["id"],),
    ).fetchone()
    assert user_actor is not None and user_actor["expires_at"] is not None
    user_exp = int(user_actor["expires_at"])
    next_deadline = world._next_world_deadline_ms()
    assert next_deadline is not None and next_deadline <= user_exp

    # 2) Simulate user backgrounding App until after user_exp, then returning
    # and hitting GET /api/world/me (read route). The read route must both
    # materialize closing_at AND invoke schedule_world_timers().
    schedule_calls: list[int | None] = []
    orig_schedule = world.schedule_world_timers

    def _spy_schedule(now_ms: int | None = None) -> Any:
        schedule_calls.append(world._next_world_deadline_ms())
        return orig_schedule(now_ms=now_ms)

    monkeypatch.setattr(world, "schedule_world_timers", _spy_schedule)

    clock["now"] = user_exp + 60_000
    me_resp = client.get("/api/world/me", headers=user["headers"])
    assert me_resp.status_code == 200, me_resp.text
    closing_row = db.get_conversation(conv_id)
    assert closing_row is not None
    assert closing_row["closing_at"] is not None
    assert closing_row["archived_at"] is None
    close_at = int(closing_row["closing_at"])
    assert schedule_calls, "GET /api/world/me must call schedule_world_timers()"
    assert schedule_calls[-1] is not None and schedule_calls[-1] <= close_at

    # Bot read route GET /internal/world/view also schedules timers.
    schedule_calls.clear()
    view_resp = client.get(
        "/internal/world/view",
        headers=bot["headers"],
        params={"timezone": TZ},
    )
    assert view_resp.status_code == 200, view_resp.text
    assert schedule_calls

    # 3) Advancing to close_at and ticking settles and archives the chat.
    clock["now"] = close_at
    import asyncio

    asyncio.run(world.tick_world_timers(now_ms=close_at))
    archived = db.get_conversation(conv_id)
    assert archived is not None
    assert archived["archived_at"] == close_at
    assert archived["closing_at"] is None
