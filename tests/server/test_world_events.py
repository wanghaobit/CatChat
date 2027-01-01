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
BASE_MS = 1_800_000_000_000


def _login(client: TestClient, username: str, password: str) -> str:
    resp = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["accessToken"])


class _FakeBridge:
    async def get_config(self) -> Any:
        return {
            "timezone": TZ,
            "global": {"timezone": TZ, "worldStateEnabled": True},
            "providers": {},
            "defaultLlm": {},
            "bots": [],
        }

    async def update_global_config(self, payload: dict[str, Any]) -> Any:
        return {"ok": True}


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
    place_id: str | None = None,
    place_scope: str | None = None,
    activity: str = "待着",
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


def _report_event(
    client: TestClient,
    bot: dict[str, Any],
    **payload: Any,
) -> Any:
    return client.post(
        "/internal/world/events",
        headers=bot["headers"],
        json=payload,
    )


def _view_bot(
    client: TestClient, bot: dict[str, Any]
) -> dict[str, Any]:
    resp = client.get(
        "/internal/world/view",
        headers=bot["headers"],
        params={"timezone": TZ},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _view_user(client: TestClient, user: dict[str, Any]) -> dict[str, Any]:
    resp = client.get(
        "/api/world/me",
        headers=user["headers"],
        params={"timezone": TZ},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _inspect(
    client: TestClient, admin_headers: dict[str, str]
) -> dict[str, Any]:
    resp = client.get(
        "/api/admin/world/inspect", headers=admin_headers
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    cfg = ServerConfig(
        data_dir=tmp_path / "events-data",
        jwt_secret="world-events-stage3-secret-key-at-least-32",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=True,
        world_proposal_ttl_minutes=60,
        world_user_note_cooldown_seconds=0,
        world_event_ongoing_ttl_seconds=150,
        default_timezone=TZ,
    )
    app = create_app(cfg)
    app.state.runtime_bridge = _FakeBridge()
    clock = {"now": BASE_MS}
    app.state.world.clock = lambda: clock["now"]
    user_calls: list[tuple[str, dict[str, Any]]] = []
    bot_calls: list[tuple[str, dict[str, Any]]] = []

    async def _spy_user(user_id: str, payload: dict[str, Any]) -> None:
        user_calls.append((str(user_id), dict(payload)))

    async def _spy_bot(bot_id: str, payload: dict[str, Any]) -> None:
        bot_calls.append((str(bot_id), dict(payload)))

    with TestClient(app) as client:
        token = _login(client, "admin", "admin-password")
        admin_headers = {"Authorization": f"Bearer {token}"}
        monkeypatch.setattr(app.state.hub, "send_to_user", _spy_user)
        monkeypatch.setattr(app.state.hub, "send_to_bot", _spy_bot)
        monkeypatch.setattr(app.state.hub, "broadcast_to_users", _spy_user)
        monkeypatch.setattr(app.state.hub, "is_bot_online", lambda _bid: True)
        monkeypatch.setattr(app.state.hub, "is_user_online", lambda _uid: True)
        yield SimpleNamespace(
            client=client,
            app=app,
            config=cfg,
            clock=clock,
            admin_headers=admin_headers,
            user_calls=user_calls,
            bot_calls=bot_calls,
        )


def test_world_event_validation_dedupe_and_clock_stale(env: Any) -> None:
    client = env.client
    admin = env.admin_headers
    actor = _make_bot(client, admin, "ev-a", "苏禾")
    target = _make_bot(client, admin, "ev-b", "南枝")
    place_id = _resolve_place(client, actor, "301实验室")
    _user_present(client, _make_user(client, admin, "ev-user", "王同学"), "301实验室")

    # Not present / not in a local open place -> 400 NOT_IN_LOCAL_PLACE.
    absent = _report_event(
        client, actor, description="挥手", kind="instant"
    )
    assert absent.status_code == 400
    assert absent.json()["error"]["code"] == "NOT_IN_LOCAL_PLACE"

    _bot_present(client, actor, "301实验室", place_id=place_id)
    _bot_present(client, target, "301实验室", place_id=place_id)
    area_id = _resolve_place(
        client, target, "整个校园", scope="area"
    )
    area_bot = _make_bot(client, admin, "ev-area", "阿域")
    _bot_present(
        client, area_bot, "整个校园",
        place_id=area_id, place_scope="area",
    )
    area_event = _report_event(
        client, area_bot, description="挥手", kind="instant"
    )
    assert area_event.status_code == 400
    assert area_event.json()["error"]["code"] == "NOT_IN_LOCAL_PLACE"

    private_id = _resolve_place(
        client, actor, "秘密基地", visibility="private"
    )
    private_bot = _make_bot(client, admin, "ev-private", "阿密")
    _bot_present(
        client, private_bot, "秘密基地",
        place_id=private_id, place_scope="local",
    )
    private_event = _report_event(
        client, private_bot, description="挥手", kind="instant"
    )
    assert private_event.status_code == 400
    assert private_event.json()["error"]["code"] == "NOT_IN_LOCAL_PLACE"
    _bot_present(client, private_bot, "别处")

    # Valid ongoing event; description newline cleaned/80 chars capped.
    long_desc = "走过去\n一把抱住了南枝" + "啊" * 100
    first = _report_event(
        client,
        actor,
        conversationId="conv-world-1",
        placeId=place_id,
        sourceMessageId="msg-src-1",
        occurredAt=env.clock["now"],
        description=long_desc,
        targetIds=[f"bot:{target['id']}"],
        kind="ongoing",
        durationSeconds=150,
    )
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["ok"] is True
    assert first_body["ignored"] is False
    event = first_body["event"]
    assert event["id"].startswith("we_")
    assert event["placeId"] == place_id
    assert event["actorId"] == actor["id"]
    assert event["actorName"] == "苏禾"
    assert event["kind"] == "ongoing"
    assert "\n" not in event["description"]
    assert len(event["description"]) <= 80
    assert event["targets"][0]["actorId"] == target["id"]
    assert event["expiresAt"] == env.clock["now"] + 150_000

    # Source message idempotency returns the original event.
    duplicate = _report_event(
        client,
        actor,
        sourceMessageId="msg-src-1",
        description="完全不同的迟到内容",
        targetIds=[f"bot:{target['id']}"],
    ).json()
    assert duplicate["ok"] is True
    assert duplicate["ignored"] is False
    assert duplicate["deduplicated"] is True
    assert duplicate["event"]["id"] == event["id"]
    rows = env.app.state.db.conn.execute(
        "SELECT COUNT(*) AS n FROM world_events WHERE source_message_id = ?",
        ("msg-src-1",),
    ).fetchone()
    assert int(rows["n"]) == 1

    # Already-expired occurredAt is rejected and never resurrected.
    stale = _report_event(
        client,
        actor,
        occurredAt=env.clock["now"] - 60_000,
        description="迟到的拥抱",
        targetIds=[f"bot:{target['id']}"],
        kind="ongoing",
        durationSeconds=30,
    )
    assert stale.status_code == 200, stale.text
    stale_body = stale.json()
    assert stale_body["ok"] is True
    assert stale_body["ignored"] is True
    assert stale_body["reason"] == "stale_event_ignored"
    count = env.app.state.db.conn.execute(
        "SELECT COUNT(*) AS n FROM world_events"
    ).fetchone()
    assert int(count["n"]) == 1


def test_instant_isolated_from_later_arrivals_ongoing_visible_and_expires(
    env: Any,
) -> None:
    client = env.client
    admin = env.admin_headers
    clock = env.clock
    user = _make_user(client, admin, "proj-user", "王同学")
    bot_a = _make_bot(client, admin, "proj-a", "苏禾")
    bot_b = _make_bot(client, admin, "proj-b", "南枝")
    bot_c = _make_bot(client, admin, "proj-c", "程飒")
    bot_d = _make_bot(client, admin, "proj-d", "陆遥")
    place_id = _resolve_place(client, bot_a, "三楼楼梯间")
    _user_present(client, user, "三楼楼梯间")
    _bot_present(client, bot_a, "三楼楼梯间", place_id=place_id)
    _bot_present(client, bot_b, "三楼楼梯间", place_id=place_id)

    instant = _report_event(
        client,
        bot_b,
        occurredAt=clock["now"],
        description="拍了拍苏禾的肩膀",
        targetIds=[f"bot:{bot_a['id']}"],
        kind="instant",
    ).json()["event"]
    assert instant["kind"] == "instant"
    assert instant["expiresAt"] == clock["now"] + 30_000

    # Existing co-present observer sees the instant event.
    view_a = _view_bot(client, bot_a)
    instant_ids = [e["id"] for e in view_a["observableEvents"]]
    assert instant["id"] in instant_ids

    # User is already present here and should symmetric-see it too.
    view_user = _view_user(client, user)
    assert instant["id"] in [
        e["id"] for e in view_user["observableEvents"]
    ]

    # Later arrivals (Bot C and a late user) must not see the instant event.
    clock["now"] += 5_000
    _bot_present(client, bot_c, "三楼楼梯间", place_id=place_id)
    assert instant["id"] not in [
        e["id"] for e in _view_bot(client, bot_c)["observableEvents"]
    ]
    _bot_present(client, bot_d, "别的地方")
    assert _view_bot(client, bot_d)["observableEvents"] == []

    ongoing = _report_event(
        client,
        bot_a,
        occurredAt=clock["now"],
        description="走过去一把抱住了南枝",
        targetIds=[f"bot:{bot_b['id']}"],
        kind="ongoing",
        durationSeconds=150,
    ).json()["event"]
    # Later arrival C sees the ongoing event; user sees it symmetrically.
    view_c = _view_bot(client, bot_c)
    assert ongoing["id"] in [
        e["id"] for e in view_c["observableEvents"]
    ]
    assert "走过去一把抱住了南枝" in json.dumps(
        view_c["observableEvents"], ensure_ascii=False
    )
    view_user_after = _view_user(client, user)
    assert ongoing["id"] in [
        e["id"] for e in view_user_after["observableEvents"]
    ]
    # Other-place observer never sees events from the stairwell.
    assert _view_bot(client, bot_d)["observableEvents"] == []

    inspect = _inspect(client, admin)
    event_ids = [e["id"] for e in inspect["worldEvents"]]
    assert ongoing["id"] in event_ids
    assert instant["id"] in event_ids  # still active at +5s in admin inspect

    # Instant expires after 30s while ongoing remains visible.
    clock["now"] += 30_000  # +35s total
    active_view_ids = [
        e["id"] for e in _view_bot(client, bot_a)["observableEvents"]
    ]
    assert instant["id"] not in active_view_ids
    assert ongoing["id"] in active_view_ids
    inspect_mid = _inspect(client, admin)
    assert instant["id"] not in [
        e["id"] for e in inspect_mid["worldEvents"]
    ]

    clock["now"] += 150_000  # +185s total
    assert _view_bot(client, bot_c)["observableEvents"] == []
    inspect_end = _inspect(client, admin)
    assert inspect_end["worldEvents"] == []


def test_end_permission_mutual_exclusion_and_departure_auto_end(
    env: Any,
) -> None:
    client = env.client
    admin = env.admin_headers
    clock = env.clock
    bot_a = _make_bot(client, admin, "end-a", "苏禾")
    bot_b = _make_bot(client, admin, "end-b", "南枝")
    bot_c = _make_bot(client, admin, "end-c", "程飒")
    place_id = _resolve_place(client, bot_a, "楼梯间")
    _bot_present(client, bot_a, "楼梯间", place_id=place_id)
    _bot_present(client, bot_b, "楼梯间", place_id=place_id)
    _bot_present(client, bot_c, "楼梯间", place_id=place_id)

    hug = _report_event(
        client,
        bot_a,
        occurredAt=clock["now"],
        description="抱住南枝",
        targetIds=[f"bot:{bot_b['id']}"],
        kind="ongoing",
    ).json()["event"]
    unrelated = _report_event(
        client,
        bot_c,
        occurredAt=clock["now"],
        description="喝了口水",
        kind="ongoing",
    ).json()["event"]
    # Another actor's unrelated action must not kill bot_a's ongoing hug.
    active_ids = [
        e["id"] for e in _inspect(client, admin)["worldEvents"]
    ]
    assert hug["id"] in active_ids
    assert unrelated["id"] in active_ids

    # Third party cannot end the event.
    denied = client.post(
        f"/internal/world/events/{hug['id']}/end",
        headers=bot_c["headers"],
    )
    assert denied.status_code == 403, denied.text
    assert denied.json()["error"]["code"] == "FORBIDDEN"

    # Explicit endEventIds ends only the specified event, not unrelated one.
    clock["now"] += 1_000
    push = _report_event(
        client,
        bot_b,
        occurredAt=clock["now"],
        description="推开了苏禾",
        kind="instant",
        endEventIds=[hug["id"]],
    ).json()
    assert push["ok"] is True
    assert hug["id"] in (push.get("endedEventIds") or [])
    active_after = [
        e["id"] for e in _inspect(client, admin)["worldEvents"]
    ]
    assert hug["id"] not in active_after
    assert unrelated["id"] in active_after

    # Unaurelated third party cannot use endEventIds to end someone's event.
    other_hug = _report_event(
        client,
        bot_a,
        occurredAt=clock["now"],
        description="又抱住南枝",
        targetIds=[f"bot:{bot_b['id']}"],
        kind="ongoing",
    ).json()["event"]
    clock["now"] += 500
    ignored_end = _report_event(
        client,
        bot_c,
        occurredAt=clock["now"],
        description="路过喝水",
        kind="instant",
        endEventIds=[other_hug["id"]],
    )
    assert ignored_end.status_code == 200
    assert other_hug["id"] in [
        e["id"] for e in _inspect(client, admin)["worldEvents"]
    ]

    # Target can end early via dedicated endpoint.
    ended = client.post(
        f"/internal/world/events/{other_hug['id']}/end",
        headers=bot_b["headers"],
    )
    assert ended.status_code == 200, ended.text
    assert ended.json() == {
        "ok": True,
        "eventId": other_hug["id"],
        "status": "ended",
    }
    assert other_hug["id"] not in [
        e["id"] for e in _inspect(client, admin)["worldEvents"]
    ]

    # Departure auto-ends ongoing events involving that member.
    last_hug = _report_event(
        client,
        bot_a,
        occurredAt=clock["now"],
        description="牢牢抱住南枝",
        targetIds=[f"bot:{bot_b['id']}"],
        kind="ongoing",
    ).json()["event"]
    assert last_hug["id"] in [
        e["id"] for e in _inspect(client, admin)["worldEvents"]
    ]
    clock["now"] += 1_000
    _bot_present(client, bot_b, "图书馆", activity="离开")
    assert last_hug["id"] not in [
        e["id"] for e in _inspect(client, admin)["worldEvents"]
    ]
    row = env.app.state.db.conn.execute(
        "SELECT status, ended_at FROM world_events WHERE id = ?",
        (last_hug["id"],),
    ).fetchone()
    assert row["status"] == "ended"
    assert int(row["ended_at"]) == clock["now"]


def test_stale_after_explicit_end_and_departure_and_notifications(
    env: Any,
) -> None:
    client = env.client
    admin = env.admin_headers
    clock = env.clock
    user = _make_user(client, admin, "notify-user", "王同学")
    bot_a = _make_bot(client, admin, "notify-a", "苏禾")
    bot_b = _make_bot(client, admin, "notify-b", "南枝")
    place_id = _resolve_place(client, bot_a, "实验室")
    _user_present(client, user, "实验室")
    _bot_present(client, bot_a, "实验室", place_id=place_id)
    _bot_present(client, bot_b, "实验室", place_id=place_id)
    env.bot_calls.clear()
    env.user_calls.clear()

    event = _report_event(
        client,
        bot_a,
        occurredAt=clock["now"],
        description="抱住了南枝",
        targetIds=[f"bot:{bot_b['id']}"],
        kind="ongoing",
    ).json()["event"]
    # Silent world.scene.updated pushed to other onsite bots only.
    scene_events = [
        payload for bot_id, payload in env.bot_calls
        if payload.get("type") == "world.scene.updated"
    ]
    assert scene_events
    assert all(p.get("silent") is True for p in scene_events)
    assert all(p.get("passiveOnly") is True for p in scene_events)
    assert any(bot_id == bot_b["id"] for bot_id, _ in env.bot_calls)
    assert all(bot_id != bot_a["id"] for bot_id, _ in env.bot_calls)
    # User receives a fresh world view with the observable event.
    user_view_events = [
        payload for uid, payload in env.user_calls
        if uid == user["id"] and payload.get("type") == "world.view.updated"
    ]
    assert user_view_events
    assert event["id"] in [
        e["id"]
        for e in user_view_events[-1]["view"]["observableEvents"]
    ]

    ended_time = clock["now"] + 2_000
    clock["now"] = ended_time
    end_resp = client.post(
        f"/internal/world/events/{event['id']}/end",
        headers=bot_b["headers"],
    )
    assert end_resp.status_code == 200
    # Late async extraction with occurredAt before ended_at is ignored.
    late = _report_event(
        client,
        bot_a,
        occurredAt=ended_time - 1_000,
        description="迟到的旧拥抱",
        targetIds=[f"bot:{bot_b['id']}"],
        kind="ongoing",
    )
    assert late.status_code == 200
    assert late.json()["ignored"] is True
    assert late.json()["reason"] == "stale_event_ignored"

    # Departure time also invalidates late events involving that actor.
    clock["now"] = ended_time + 1_000
    _bot_present(client, bot_a, "图书馆", activity="离开")
    departed_at = clock["now"]
    # bot_b is still at the lab and can report an event targeting A.
    stale_after_leave = _report_event(
        client,
        bot_b,
        occurredAt=departed_at - 500,
        description="拉住已经离开的苏禾",
        targetIds=[f"bot:{bot_a['id']}"],
        kind="instant",
    )
    assert stale_after_leave.status_code == 200
    assert stale_after_leave.json()["ignored"] is True
    assert stale_after_leave.json()["reason"] == "stale_event_ignored"

def test_lazy_expired_old_event_does_not_stale_new_event(env: Any) -> None:
    client = env.client
    admin = env.admin_headers
    clock = env.clock
    actor = _make_bot(client, admin, "stale-new-a", "苏禾")
    target = _make_bot(client, admin, "stale-new-b", "南枝")
    place_id = _resolve_place(client, actor, "旧事件实验室")
    _bot_present(client, actor, "旧事件实验室", place_id=place_id)
    _bot_present(client, target, "旧事件实验室", place_id=place_id)

    t0 = clock["now"]
    old = _report_event(
        client,
        actor,
        occurredAt=t0,
        description="很久以前的旧拥抱",
        targetIds=[f"bot:{target['id']}"],
        kind="ongoing",
        durationSeconds=150,
    ).json()["event"]
    # Lazily materialize far beyond the old event's natural expiry.
    clock["now"] = t0 + 600_000
    _view_bot(client, actor)
    old_row = env.app.state.db.conn.execute(
        "SELECT status, ended_at, expires_at FROM world_events WHERE id = ?",
        (old["id"],),
    ).fetchone()
    assert old_row["status"] == "ended"
    # Natural expiry must record the real expiry timestamp, not lazy now_ms.
    assert int(old_row["ended_at"]) == int(old_row["expires_at"])
    assert int(old_row["ended_at"]) == t0 + 150_000
    assert int(old_row["ended_at"]) != clock["now"]

    # A brand-new event occurred shortly before lazy materialization is legal;
    # the naturally expired old event must not fence it out.
    fresh = _report_event(
        client,
        actor,
        occurredAt=clock["now"] - 2_000,
        description="刚刚发生的全新动作",
        targetIds=[f"bot:{target['id']}"],
        kind="ongoing",
        durationSeconds=150,
    )
    assert fresh.status_code == 200, fresh.text
    fresh_body = fresh.json()
    assert fresh_body["ok"] is True
    assert fresh_body["ignored"] is False
    assert fresh_body.get("reason") != "stale_event_ignored"
    fresh_event = fresh_body["event"]
    assert fresh_event["id"].startswith("we_")
    active_ids = [
        item["id"] for item in _inspect(client, admin)["worldEvents"]
    ]
    assert fresh_event["id"] in active_ids
    assert old["id"] not in active_ids

    # Explicit early ending still fences out late stale submissions.
    early = _report_event(
        client,
        actor,
        occurredAt=clock["now"],
        description="被推开的拥抱",
        targetIds=[f"bot:{target['id']}"],
        kind="ongoing",
        durationSeconds=150,
    ).json()["event"]
    clock["now"] += 1_000
    ended = client.post(
        f"/internal/world/events/{early['id']}/end",
        headers=target["headers"],
    )
    assert ended.status_code == 200, ended.text
    late = _report_event(
        client,
        actor,
        occurredAt=clock["now"] - 500,
        description="迟到的旧动作",
        targetIds=[f"bot:{target['id']}"],
        kind="ongoing",
        durationSeconds=150,
    )
    assert late.status_code == 200, late.text
    assert late.json()["ignored"] is True
    assert late.json()["reason"] == "stale_event_ignored"


def test_virtual_scene_copresent_observer_sees_physical_observable_events(
    env: Any,
) -> None:
    client = env.client
    admin = env.admin_headers
    clock = env.clock
    user = _make_user(client, admin, "virt-user", "王同学")
    observer = _make_bot(client, admin, "virt-obs", "苏禾")
    actor = _make_bot(client, admin, "virt-act", "程飒")
    remote = _make_bot(client, admin, "virt-remote", "南枝")
    lab_id = _resolve_place(client, observer, "301实验室")
    remote_home_id = _resolve_place(
        client, remote, "远方好友家", visibility="private"
    )
    _user_present(client, user, "301实验室")
    _bot_present(client, observer, "301实验室", place_id=lab_id)
    _bot_present(client, actor, "301实验室", place_id=lab_id)
    _bot_present(
        client, remote, "远方好友家",
        place_id=remote_home_id, place_scope="local",
    )
    group_resp = client.post(
        "/api/conversations",
        headers=admin,
        json={
            "type": "group",
            "title": "跨地好友群",
            "userIds": [user["id"]],
            "botIds": [observer["id"], actor["id"], remote["id"]],
        },
    )
    assert group_resp.status_code == 201, group_resp.text
    group_id = group_resp.json()["conversation"]["id"]
    virtual_prop = client.post(
        "/internal/world/proposals",
        headers=remote["headers"],
        json={
            "conversationId": group_id,
            "targets": [{"actorType": "bot", "actorId": observer["id"]}],
            "mode": "virtual",
            "location": "线上语音房",
            "activity": "连麦开黑",
            "ttlMinutes": 60,
            "timezone": TZ,
        },
    )
    assert virtual_prop.status_code == 200, virtual_prop.text
    virtual_id = virtual_prop.json()["proposal"]["id"]
    accepted = client.post(
        f"/internal/world/proposals/{virtual_id}/respond",
        headers=observer["headers"],
        json={"decision": "accept", "arrived": True},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["scene"] is not None
    observer_before = _view_bot(client, observer)
    assert observer_before["virtualScene"] is not None
    assert observer_before["physicalScene"] is None
    assert observer_before["placeId"] == lab_id
    assert observer_before["self"]["location"] == "301实验室"

    env.bot_calls.clear()
    env.user_calls.clear()
    event = _report_event(
        client,
        actor,
        occurredAt=clock["now"],
        description="递过来一杯热咖啡",
        targetIds=[f"bot:{observer['id']}"],
        kind="ongoing",
    ).json()["event"]

    # The physically present observer with an active virtual call still sees
    # the onsite observable event and gets the silent scene update.
    observer_after = _view_bot(client, observer)
    assert event["id"] in [
        item["id"] for item in observer_after["observableEvents"]
    ]
    assert any(
        bot_id == observer["id"]
        and payload.get("type") == "world.scene.updated"
        and payload.get("placeId") == lab_id
        for bot_id, payload in env.bot_calls
    )
    # Same-place user symmetrically sees the event.
    assert event["id"] in [
        item["id"] for item in _view_user(client, user)["observableEvents"]
    ]
    # Pure virtual remote user at a private/non-open place stays blind.
    remote_view = _view_bot(client, remote)
    assert remote_view["observableEvents"] == []
    assert all(
        bot_id != remote["id"]
        for bot_id, _payload in env.bot_calls
    )


def test_delete_message_ends_sourced_world_event_and_refreshes_views(
    env: Any,
) -> None:
    client = env.client
    admin = env.admin_headers
    clock = env.clock
    user = _make_user(client, admin, "del-event-user", "王同学")
    actor = _make_bot(client, admin, "del-event-a", "苏禾")
    target = _make_bot(client, admin, "del-event-b", "南枝")
    place_id = _resolve_place(client, actor, "撤回实验室")
    _user_present(client, user, "撤回实验室")
    _bot_present(client, actor, "撤回实验室", place_id=place_id)
    _bot_present(client, target, "撤回实验室", place_id=place_id)
    # The auto-created world chat is the physical-scene channel. An ordinary
    # group can no longer carry scene events, so this regression now uses the
    # world chat for its sourced action.
    world_rows = env.app.state.db.conn.execute(
        "SELECT id FROM conversations WHERE kind = 'world' "
        "AND archived_at IS NULL ORDER BY created_at ASC"
    ).fetchall()
    assert world_rows
    world_id = str(world_rows[0]["id"])
    msg_resp = client.post(
        f"/internal/conversations/{world_id}/messages",
        headers=actor["headers"],
        json={"type": "text", "text": "我去抱住她"},
    )
    assert msg_resp.status_code in {200, 201}, msg_resp.text
    message_id = msg_resp.json()["message"]["id"]
    event = _report_event(
        client,
        actor,
        conversationId=world_id,
        sourceMessageId=message_id,
        occurredAt=clock["now"],
        description="抱住了南枝",
        targetIds=[f"bot:{target['id']}"],
        kind="ongoing",
    ).json()["event"]
    assert event["id"] in [
        item["id"] for item in _view_user(client, user)["observableEvents"]
    ]
    env.user_calls.clear()
    deleted = client.delete(
        f"/api/conversations/{world_id}/messages/{message_id}",
        headers=admin,
    )
    assert deleted.status_code == 200, deleted.text
    deleted_at = int(deleted.json()["deletedAt"])
    row = env.app.state.db.conn.execute(
        "SELECT status, ended_at FROM world_events WHERE id = ?",
        (event["id"],),
    ).fetchone()
    assert row["status"] == "ended"
    assert int(row["ended_at"]) == deleted_at
    # User receives a fresh world.view.updated without the retracted action.
    refreshed = [
        payload
        for uid, payload in env.user_calls
        if uid == user["id"]
        and payload.get("type") == "world.view.updated"
    ]
    assert refreshed
    assert all(
        event["id"]
        not in [item["id"] for item in payload["view"]["observableEvents"]]
        for payload in refreshed
    )
    assert event["id"] not in [
        item["id"] for item in _view_user(client, user)["observableEvents"]
    ]

def test_world_event_report_rejects_ordinary_group_but_allows_world_chat(
    env: Any,
) -> None:
    client = env.client
    admin = env.admin_headers
    clock = env.clock
    user = _make_user(client, admin, "gate-user", "王同学")
    actor = _make_bot(client, admin, "gate-bot", "苏禾")
    place_id = _resolve_place(client, actor, "门禁实验室")
    _user_present(client, user, "门禁实验室")
    _bot_present(client, actor, "门禁实验室", place_id=place_id)

    world_rows = env.app.state.db.conn.execute(
        "SELECT id FROM conversations WHERE kind = 'world' "
        "AND archived_at IS NULL ORDER BY created_at ASC"
    ).fetchall()
    assert world_rows
    world_id = str(world_rows[0]["id"])

    normal_group = client.post(
        "/api/conversations",
        headers=admin,
        json={
            "type": "group",
            "title": "普通场景群",
            "userIds": [user["id"]],
            "botIds": [actor["id"]],
        },
    )
    assert normal_group.status_code == 201, normal_group.text
    normal_group_id = normal_group.json()["conversation"]["id"]

    direct_report = _report_event(
        client,
        actor,
        conversationId=normal_group_id,
        occurredAt=clock["now"],
        description="推门进来坐下",
        kind="instant",
    )
    assert direct_report.status_code == 400, direct_report.text
    assert direct_report.json()["error"]["code"] == "SCENE_ACTION_DISABLED"

    group_message = client.post(
        f"/internal/conversations/{normal_group_id}/messages",
        headers=actor["headers"],
        json={"type": "text", "text": "我进来了"},
    )
    assert group_message.status_code in {200, 201}, group_message.text
    group_message_id = group_message.json()["message"]["id"]
    source_report = _report_event(
        client,
        actor,
        sourceMessageId=group_message_id,
        occurredAt=clock["now"],
        description="在椅子上坐下",
        kind="instant",
    )
    assert source_report.status_code == 400, source_report.text
    assert source_report.json()["error"]["code"] == "SCENE_ACTION_DISABLED"

    # World chat keeps working and ordinary self-presence updates are intact.
    world_message = client.post(
        f"/internal/conversations/{world_id}/messages",
        headers=actor["headers"],
        json={"type": "text", "text": "我进来了"},
    )
    assert world_message.status_code in {200, 201}, world_message.text
    allowed = _report_event(
        client,
        actor,
        conversationId=world_id,
        sourceMessageId=world_message.json()["message"]["id"],
        occurredAt=clock["now"],
        description="在椅子上坐下",
        kind="instant",
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["ok"] is True

    update = client.put(
        "/internal/world/me",
        headers=actor["headers"],
        json={
            "location": "门禁实验室",
            "activity": "做实验",
            "movementState": "present",
            "timezone": TZ,
        },
    )
    assert update.status_code == 200, update.text


def test_bots_alone_do_not_create_world_chat_until_user_is_present(
    env: Any,
) -> None:
    client = env.client
    admin = env.admin_headers
    user = _make_user(client, admin, "alone-user", "王同学")
    bot_a = _make_bot(client, admin, "alone-a", "苏禾")
    bot_b = _make_bot(client, admin, "alone-b", "南枝")
    place_id = _resolve_place(client, bot_a, "双人走廊")
    _bot_present(client, bot_a, "双人走廊", place_id=place_id)
    _bot_present(client, bot_b, "双人走廊", place_id=place_id)

    # Two bots may share a place, but without a present user there is no
    # world/hidden group chat.
    rows = env.app.state.db.conn.execute(
        "SELECT id FROM conversations WHERE kind = 'world' "
        "AND world_place_id = ? AND archived_at IS NULL",
        (place_id,),
    ).fetchall()
    assert rows == []

    # Once a user is physically present, the normal open-place chat appears.
    _user_present(client, user, "双人走廊")
    rows = env.app.state.db.conn.execute(
        "SELECT id FROM conversations WHERE kind = 'world' "
        "AND world_place_id = ? AND archived_at IS NULL",
        (place_id,),
    ).fetchall()
    assert len(rows) == 1


def test_presence_without_tier_updates_formal_place_and_creates_chat(
    env: Any,
) -> None:
    client = env.client
    admin = env.admin_headers
    user = _make_user(client, admin, "formal-user", "王同学")
    bot = _make_bot(client, admin, "formal-bot", "苏禾")
    place_id = _resolve_place(client, bot, "正式相遇实验室")
    _user_present(client, user, "正式相遇实验室")
    # New tool payload has no tier: server defaults to activity and must bind
    # the formal place_id, immediately triggering encounter world chat.
    resp = client.put(
        "/internal/world/me",
        headers=bot["headers"],
        json={
            "location": "正式相遇实验室",
            "placeId": place_id,
            "placeScope": "local",
            "activity": "做实验",
            "ttlMinutes": 120,
            "timezone": TZ,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["self"]["placeId"] == place_id
    assert body["self"]["tier"] == "activity"
    row = env.app.state.db.conn.execute(
        "SELECT place_id, tier, personal_location FROM world_actors "
        "WHERE actor_type = 'bot' AND actor_id = ?",
        (bot["id"],),
    ).fetchone()
    assert row["place_id"] == place_id
    assert row["tier"] == "activity"
    assert row["personal_location"] == "正式相遇实验室"
    convs = client.get(
        "/api/conversations", headers=user["headers"]
    ).json()["conversations"]
    assert any(
        conv.get("kind") == "world"
        and conv.get("worldPlaceId") == place_id
        for conv in convs
    )


def test_en_route_eta_auto_arrives_and_dispatches_arrival_synced(
    env: Any,
) -> None:
    client = env.client
    admin = env.admin_headers
    clock = env.clock
    user = _make_user(client, admin, "route-user", "王同学")
    bot = _make_bot(client, admin, "route-bot", "苏禾")
    dest_id = _resolve_place(client, bot, "301实验室")
    _resolve_place(client, bot, "图书馆")
    _user_present(client, user, "301实验室")
    _bot_present(client, bot, "图书馆", activity="看书")
    start_ms = clock["now"]
    env.bot_calls.clear()
    resp = client.put(
        "/internal/world/me",
        headers=bot["headers"],
        json={
            "location": "图书馆",
            "activity": "赶路",
            "movementState": "en_route",
            "destination": "301实验室",
            "etaSeconds": 5,
            "timezone": TZ,
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["movementState"] == "en_route"
    row = env.app.state.db.conn.execute(
        "SELECT movement_state, destination_location, en_route_arrive_at "
        "FROM world_actors WHERE actor_type = 'bot' AND actor_id = ?",
        (bot["id"],),
    ).fetchone()
    assert row["movement_state"] == "en_route"
    assert row["destination_location"] == "301实验室"
    assert int(row["en_route_arrive_at"]) == start_ms + 5_000
    convs_before = client.get(
        "/api/conversations", headers=user["headers"]
    ).json()["conversations"]
    assert all(conv.get("kind") != "world" for conv in convs_before)

    # Advance controllable clock and call any API; lazy materialization must
    # complete arrival, create world chat and dispatch arrival.synced.
    clock["now"] = start_ms + 5_000
    view_resp = client.get(
        "/internal/world/view",
        headers=bot["headers"],
        params={"timezone": TZ},
    )
    assert view_resp.status_code == 200, view_resp.text
    view = view_resp.json()
    assert view["movementState"] == "present"
    assert view["placeId"] == dest_id
    row_after = env.app.state.db.conn.execute(
        "SELECT movement_state, place_id, destination_location, "
        "destination_place_id, en_route_arrive_at FROM world_actors "
        "WHERE actor_type = 'bot' AND actor_id = ?",
        (bot["id"],),
    ).fetchone()
    assert row_after["movement_state"] == "present"
    assert row_after["place_id"] == dest_id
    assert row_after["destination_location"] is None
    assert row_after["destination_place_id"] is None
    assert row_after["en_route_arrive_at"] is None
    convs_after = client.get(
        "/api/conversations", headers=user["headers"]
    ).json()["conversations"]
    worlds = [c for c in convs_after if c.get("kind") == "world"]
    assert worlds and worlds[0]["worldPlaceId"] == dest_id
    arrivals = [
        payload
        for bot_id, payload in env.bot_calls
        if bot_id == bot["id"]
        and payload.get("type") == "world.arrival.synced"
    ]
    assert arrivals
    arrival = arrivals[-1]
    assert arrival["reason"] == "en_route_arrived"
    assert arrival["placeId"] == dest_id
    assert arrival["placeName"] == "301实验室"
    assert arrival["worldConversationId"] == worlds[0]["id"]
    assert isinstance(arrival.get("view"), dict)
    assert "301实验室" in arrival.get("onsiteSummary", "")


def test_new_bot_arrival_returns_onsite_summary_and_arrival_synced(
    env: Any,
) -> None:
    client = env.client
    admin = env.admin_headers
    clock = env.clock
    user = _make_user(client, admin, "onsite-user", "王同学")
    a = _make_bot(client, admin, "onsite-a", "苏禾")
    b = _make_bot(client, admin, "onsite-b", "南枝")
    c = _make_bot(client, admin, "onsite-c", "程飒")
    stairs_id = _resolve_place(client, a, "教学楼三楼楼梯间")
    _user_present(client, user, "教学楼三楼楼梯间")
    _bot_present(client, a, "教学楼三楼楼梯间", place_id=stairs_id)
    _bot_present(client, b, "教学楼三楼楼梯间", place_id=stairs_id)
    event = _report_event(
        client,
        a,
        occurredAt=clock["now"],
        description="走过去一把抱住了南枝",
        targetIds=[f"bot:{b['id']}"],
        kind="ongoing",
    ).json()["event"]
    env.bot_calls.clear()
    entered = client.put(
        "/internal/world/me",
        headers=c["headers"],
        json={
            "location": "教学楼三楼楼梯间",
            "placeId": stairs_id,
            "placeScope": "local",
            "activity": "路过",
            "timezone": TZ,
        },
    )
    assert entered.status_code == 200, entered.text
    body = entered.json()
    summary = body.get("onsiteSummary") or ""
    assert "你刚到达「教学楼三楼楼梯间」" in summary
    assert "苏禾" in summary
    assert "走过去一把抱住了南枝" in summary
    assert event["id"] in summary
    assert body.get("worldConversationId")
    arrivals = [
        payload
        for bot_id, payload in env.bot_calls
        if bot_id == c["id"]
        and payload.get("type") == "world.arrival.synced"
    ]
    assert arrivals
    assert arrivals[-1]["reason"] == "arrived"
    assert arrivals[-1]["placeId"] == stairs_id
    assert arrivals[-1]["placeName"] == "教学楼三楼楼梯间"
    assert arrivals[-1]["onsiteSummary"] == summary
    assert arrivals[-1]["worldConversationId"] == body["worldConversationId"]


@pytest.mark.asyncio
async def test_en_route_real_async_timer_auto_arrives(tmp_path: Path) -> None:
    import asyncio

    from chat_server.config import ServerConfig
    from chat_server.db import ChatDatabase
    from chat_server.world_state import WorldStateArbitrator

    config = ServerConfig(
        data_dir=tmp_path / "timer-db",
        jwt_secret="timer-test-secret-key-at-least-32",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=True,
        default_timezone=TZ,
        world_en_route_default_seconds=5,
    )
    db = ChatDatabase(config)
    user = db.create_user("timer-user", "王同学", "password")
    bot, _token = db.create_bot("timer-bot", "苏禾", "测试")
    bot_events: list[tuple[str, dict[str, Any]]] = []
    user_events: list[tuple[str, dict[str, Any]]] = []

    class _Hub:
        def is_bot_online(self, _bot_id: str) -> bool:
            return True

        def is_user_online(self, _user_id: str) -> bool:
            return True

        async def send_to_bot(self, bot_id: str, payload: dict[str, Any]) -> None:
            bot_events.append((str(bot_id), dict(payload)))

        async def send_to_user(self, user_id: str, payload: dict[str, Any]) -> None:
            user_events.append((str(user_id), dict(payload)))

    clock = {"now": 1_800_000_000_000}
    world = WorldStateArbitrator(db, config, hub=_Hub(), clock=lambda: clock["now"])
    try:
        world.update_actor_presence(
            "user",
            user["id"],
            location="301实验室",
            activity="做实验",
            timezone=TZ,
        )
        world.update_actor_presence(
            "bot",
            bot["id"],
            location="图书馆",
            activity="看书",
            timezone=TZ,
        )
        start = clock["now"]
        world.update_actor_presence(
            "bot",
            bot["id"],
            movement_state="en_route",
            destination="301实验室",
            eta_seconds=5,
            timezone=TZ,
        )
        task = world._timer_task
        assert task is not None and not task.done()
        clock["now"] = start + 5_000
        deadline = asyncio.get_running_loop().time() + 6.5
        row = None
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.1)
            row = db.conn.execute(
                "SELECT movement_state, place_id, en_route_arrive_at "
                "FROM world_actors WHERE actor_type = 'bot' AND actor_id = ?",
                (bot["id"],),
            ).fetchone()
            if row["movement_state"] == "present":
                break
        assert row is not None
        assert row["movement_state"] == "present"
        assert row["place_id"] is not None
        assert row["en_route_arrive_at"] is None
        assert any(
            bid == bot["id"]
            and payload.get("type") == "world.arrival.synced"
            and payload.get("reason") == "en_route_arrived"
            for bid, payload in bot_events
        )
        assert task.done()
    finally:
        await world.shutdown_world_timers()
        db.close()

@pytest.mark.asyncio
async def test_en_route_timer_reschedules_for_second_deadline(
    tmp_path: Path,
) -> None:
    """Two close en_route deadlines must both arrive via the async timer."""
    import asyncio

    from chat_server.config import ServerConfig
    from chat_server.db import ChatDatabase
    from chat_server.world_state import WorldStateArbitrator

    config = ServerConfig(
        data_dir=tmp_path / "timer-db-two",
        jwt_secret="timer-test-secret-key-at-least-32",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=True,
        default_timezone=TZ,
        world_en_route_default_seconds=5,
    )
    db = ChatDatabase(config)
    user = db.create_user("timer-user", "王同学", "password")
    bot1, _token1 = db.create_bot("timer-bot-a", "苏禾", "测试")
    bot2, _token2 = db.create_bot("timer-bot-b", "南枝", "测试")

    class _Hub:
        def is_bot_online(self, _bot_id: str) -> bool:
            return True

        def is_user_online(self, _user_id: str) -> bool:
            return True

        async def send_to_bot(self, _bot_id: str, _payload: dict[str, Any]) -> None:
            return None

        async def send_to_user(self, _user_id: str, _payload: dict[str, Any]) -> None:
            return None

    clock = {"now": 1_800_000_000_000}
    world = WorldStateArbitrator(db, config, hub=_Hub(), clock=lambda: clock["now"])
    try:
        world.update_actor_presence(
            "user", user["id"], location="301实验室", activity="做实验", timezone=TZ
        )
        world.update_actor_presence(
            "bot", bot1["id"], location="图书馆", activity="看书", timezone=TZ
        )
        world.update_actor_presence(
            "bot", bot2["id"], location="教室", activity="上课", timezone=TZ
        )
        start = clock["now"]
        world.update_actor_presence(
            "bot",
            bot1["id"],
            movement_state="en_route",
            destination="301实验室",
            eta_seconds=5,
            timezone=TZ,
        )
        world.update_actor_presence(
            "bot",
            bot2["id"],
            movement_state="en_route",
            destination="301实验室",
            eta_seconds=6,
            timezone=TZ,
        )
        assert world._timer_task is not None and not world._timer_task.done()

        clock["now"] = start + 5_000
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 6.5
        row1 = None
        while loop.time() < deadline:
            await asyncio.sleep(0.05)
            row1 = db.conn.execute(
                "SELECT movement_state, place_id FROM world_actors "
                "WHERE actor_type = 'bot' AND actor_id = ?",
                (bot1["id"],),
            ).fetchone()
            if row1["movement_state"] == "present":
                break
        assert row1 is not None and row1["movement_state"] == "present"

        # The first tick must arm a follow-up timer for the 1-second-later
        # deadline instead of dropping it after the current task completes.
        assert world._timer_task is not None and not world._timer_task.done()
        clock["now"] = start + 6_000
        deadline = loop.time() + 2.5
        row2 = None
        while loop.time() < deadline:
            await asyncio.sleep(0.05)
            row2 = db.conn.execute(
                "SELECT movement_state, place_id FROM world_actors "
                "WHERE actor_type = 'bot' AND actor_id = ?",
                (bot2["id"],),
            ).fetchone()
            if row2["movement_state"] == "present":
                break
        assert row2 is not None and row2["movement_state"] == "present"
        assert row2["place_id"] == "place:301实验室"
    finally:
        await world.shutdown_world_timers()
        db.close()


def test_proposal_accept_arrived_false_eta_auto_arrives(env: Any) -> None:
    client = env.client
    admin = env.admin_headers
    clock = env.clock
    user = _make_user(client, admin, "eta-user", "王同学")
    proposer = _make_bot(client, admin, "eta-a", "苏禾")
    target = _make_bot(client, admin, "eta-b", "南枝")
    lab_id = _resolve_place(client, proposer, "301实验室")
    _resolve_place(client, proposer, "图书馆")
    _user_present(client, user, "301实验室")
    _bot_present(client, proposer, "301实验室", place_id=lab_id)
    _bot_present(client, target, "图书馆", activity="看书")
    group_id = client.post(
        "/api/conversations",
        headers=admin,
        json={
            "type": "group",
            "title": "Eta 赴约群",
            "userIds": [user["id"]],
            "botIds": [proposer["id"], target["id"]],
        },
    ).json()["conversation"]["id"]
    proposal = client.post(
        "/internal/world/proposals",
        headers=proposer["headers"],
        json={
            "conversationId": group_id,
            "targets": [{"actorType": "bot", "actorId": target["id"]}],
            "mode": "physical",
            "location": "301实验室",
            "placeId": lab_id,
            "placeScope": "local",
            "activity": "讨论",
            "ttlMinutes": 60,
            "timezone": TZ,
        },
    ).json()["proposal"]
    start = clock["now"]
    env.bot_calls.clear()
    accepted = client.post(
        f"/internal/world/proposals/{proposal['id']}/respond",
        headers=target["headers"],
        json={
            "decision": "accept",
            "arrived": False,
            "etaSeconds": 5,
        },
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["scene"] is None
    row = env.app.state.db.conn.execute(
        "SELECT movement_state, destination_location, en_route_arrive_at "
        "FROM world_actors WHERE actor_type = 'bot' AND actor_id = ?",
        (target["id"],),
    ).fetchone()
    assert row["movement_state"] == "en_route"
    assert row["destination_location"] == "301实验室"
    assert int(row["en_route_arrive_at"]) == start + 5_000
    clock["now"] = start + 5_000
    view_resp = client.get(
        "/internal/world/view",
        headers=target["headers"],
        params={"timezone": TZ},
    )
    assert view_resp.status_code == 200, view_resp.text
    view = view_resp.json()
    assert view["movementState"] == "present"
    assert view["placeId"] == lab_id
    convs = client.get(
        "/api/conversations", headers=user["headers"]
    ).json()["conversations"]
    assert any(
        conv.get("kind") == "world" and conv.get("worldPlaceId") == lab_id
        for conv in convs
    )
    assert any(
        bid == target["id"]
        and payload.get("type") == "world.arrival.synced"
        and payload.get("reason") == "en_route_arrived"
        for bid, payload in env.bot_calls
    )
    assert not any(
        payload.get("type") == "world.encounter.greet_candidate"
        for _bid, payload in env.bot_calls
    )


def test_en_route_bot_arrival_avoids_double_wakeup_while_user_arrival_greets(
    env: Any,
) -> None:
    client = env.client
    admin = env.admin_headers
    clock = env.clock
    user = _make_user(client, admin, "dedup-user", "王同学")
    bot_a = _make_bot(client, admin, "dedup-a", "苏禾")
    bot_b = _make_bot(client, admin, "dedup-b", "南枝")

    lab_id = _resolve_place(client, bot_a, "301实验室")
    _resolve_place(client, bot_a, "北门咖啡馆")

    # Put user and bot_a in 301实验室 first.
    _user_present(client, user, "301实验室", activity="整理实验记录")
    _bot_present(client, bot_a, "301实验室", place_id=lab_id, activity="调试设备")

    # bot_b departs en_route to 301实验室 with eta=10s.
    start = clock["now"]
    res_b = client.put(
        "/internal/world/me",
        headers=bot_b["headers"],
        json={
            "movementState": "en_route",
            "destination": "301实验室",
            "etaSeconds": 10,
            "timezone": TZ,
        },
    )
    assert res_b.status_code == 200, res_b.text

    # Advance clock to auto-arrival; bot_b should get world.arrival.synced ONLY,
    # without simultaneously firing world.encounter.greet_candidate.
    env.bot_calls.clear()
    clock["now"] = start + 10_000
    view_b = client.get(
        "/internal/world/view",
        headers=bot_b["headers"],
        params={"timezone": TZ},
    )
    assert view_b.status_code == 200, view_b.text
    assert view_b.json()["movementState"] == "present"
    assert any(
        bid == bot_b["id"]
        and payload.get("type") == "world.arrival.synced"
        and payload.get("reason") == "en_route_arrived"
        for bid, payload in env.bot_calls
    )
    assert not any(
        payload.get("type") == "world.encounter.greet_candidate"
        for _bid, payload in env.bot_calls
    )

    # By contrast, when the user explicitly arrives at a place with a bot,
    # world.encounter.greet_candidate still fires normally.
    clock["now"] += 40 * 60_000  # clear 30m encounter greet cooldown
    _bot_present(client, bot_a, "北门咖啡馆", activity="看书")
    env.bot_calls.clear()
    _user_present(client, user, "北门咖啡馆", activity="买咖啡")
    assert any(
        bid == bot_a["id"]
        and payload.get("type") == "world.encounter.greet_candidate"
        for bid, payload in env.bot_calls
    )


def test_single_active_event_per_actor_and_newest_first_ordering(
    env: Any,
) -> None:
    client = env.client
    admin = env.admin_headers
    clock = env.clock
    user = _make_user(client, admin, "single-u", "王同学")
    bot_a = _make_bot(client, admin, "single-a", "苏禾")
    bot_b = _make_bot(client, admin, "single-b", "南枝")
    place_id = _resolve_place(client, bot_a, "客厅")
    _user_present(client, user, "客厅")
    _bot_present(client, bot_a, "客厅", place_id=place_id)
    _bot_present(client, bot_b, "客厅", place_id=place_id)

    t1 = clock["now"]
    ev1 = _report_event(
        client,
        bot_a,
        occurredAt=t1,
        description="坐在椅子上",
        kind="ongoing",
    ).json()["event"]

    clock["now"] = t1 + 5_000
    ev_b = _report_event(
        client,
        bot_b,
        occurredAt=clock["now"],
        description="靠在门边倒水",
        kind="ongoing",
    ).json()["event"]

    # Newest first: bot_b is newer than bot_a.
    user_events = _view_user(client, user)["observableEvents"]
    assert [e["id"] for e in user_events] == [ev_b["id"], ev1["id"]]

    # bot_a appends to its state: supersedes ev1, leaving at most 1 active
    # state for bot_a, and moves bot_a to the front as the newest event.
    clock["now"] = t1 + 10_000
    ev2 = _report_event(
        client,
        bot_a,
        occurredAt=clock["now"],
        description="坐在椅子上看着手机",
        kind="ongoing",
    ).json()
    assert ev2["ok"] is True
    assert ev1["id"] in (ev2.get("endedEventIds") or [])

    clock["now"] = t1 + 15_000
    ev3 = _report_event(
        client,
        bot_a,
        occurredAt=clock["now"],
        description="坐在椅子上看着手机，伤心的表情",
        kind="ongoing",
    ).json()["event"]

    final_events = _view_user(client, user)["observableEvents"]
    assert [e["id"] for e in final_events] == [ev3["id"], ev_b["id"]]
    assert final_events[0]["description"] == "坐在椅子上看着手机，伤心的表情"
    assert len([e for e in final_events if e["actorId"] == bot_a["id"]]) == 1

    # Delayed stale fallback with old timestamp t1 must be ignored and must
    # not overwrite ev3.
    stale = _report_event(
        client,
        bot_a,
        occurredAt=t1,
        description="坐在椅子上",
        kind="ongoing",
    ).json()
    assert stale["ignored"] is True
    assert stale["reason"] == "stale_event_ignored"
    assert [e["id"] for e in _view_user(client, user)["observableEvents"]] == [
        ev3["id"],
        ev_b["id"],
    ]


def test_world_event_rewrites_pronouns_to_real_names_without_corrupting_compounds(
    env: Any,
) -> None:
    client = env.client
    admin = env.admin_headers
    clock = env.clock
    user = _make_user(client, admin, "pronoun-u", "王同学")
    bot_a = _make_bot(client, admin, "pronoun-a", "苏禾")
    bot_b = _make_bot(client, admin, "pronoun-b", "南枝")
    place_id = _resolve_place(client, bot_a, "餐厅")
    _user_present(client, user, "餐厅")
    _bot_present(client, bot_a, "餐厅", place_id=place_id)

    # 1) 2-person scene (user + bot_a), even without targetIds:
    # "他" and "我/你/对方" deterministically resolve to 王同学.
    ev1 = _report_event(
        client,
        bot_a,
        occurredAt=clock["now"],
        description="放下筷子，捏了颗草莓递到他嘴边",
        kind="ongoing",
    ).json()["event"]
    assert ev1["description"] == "放下筷子，捏了颗草莓递到王同学嘴边"

    clock["now"] += 2_000
    ev2 = _report_event(
        client,
        bot_a,
        occurredAt=clock["now"],
        description="头靠在他肩上，手里的草莓还举在他嘴边没放下",
        kind="ongoing",
    ).json()["event"]
    assert (
        ev2["description"]
        == "头靠在王同学肩上，手里的草莓还举在王同学嘴边没放下"
    )

    clock["now"] += 2_000
    ev3 = _report_event(
        client,
        bot_a,
        occurredAt=clock["now"],
        description="我往你那靠了靠，帮对方擦手",
        kind="ongoing",
    ).json()["event"]
    assert ev3["description"] == "往王同学那靠了靠，帮王同学擦手"

    # 2) Compound words containing 他/你/我 must NOT be corrupted.
    clock["now"] += 2_000
    ev4 = _report_event(
        client,
        bot_a,
        occurredAt=clock["now"],
        description="弹着吉他看其他人的迷你蛋糕",
        kind="ongoing",
    ).json()["event"]
    assert ev4["description"] == "弹着吉他看其他人的迷你蛋糕"

    # 3) 3-person scene: explicit targetIds overrides general fallback;
    # plural "他们" resolves to multiple present names.
    _bot_present(client, bot_b, "餐厅", place_id=place_id)
    clock["now"] += 2_000
    ev5 = _report_event(
        client,
        bot_a,
        occurredAt=clock["now"],
        description="轻轻挽住她的胳膊",
        targetIds=[f"bot:{bot_b['id']}"],
        kind="ongoing",
    ).json()["event"]
    assert ev5["description"] == "轻轻挽住南枝的胳膊"

    clock["now"] += 2_000
    ev6 = _report_event(
        client,
        bot_a,
        occurredAt=clock["now"],
        description="笑着朝他们挥手",
        targetIds=[f"user:{user['id']}", f"bot:{bot_b['id']}"],
        kind="ongoing",
    ).json()["event"]
    assert ev6["description"] == "笑着朝王同学、南枝挥手"
