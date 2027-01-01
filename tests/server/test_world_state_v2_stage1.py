from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from chat_server.app import create_app
from chat_server.config import ServerConfig
from chat_server.db import ChatDatabase
from chat_server.errors import ApiError

TZ = "Asia/Shanghai"


def _ms(year: int, month: int, day: int, hour: int, minute: int) -> int:
    return int(
        datetime(
            year, month, day, hour, minute, tzinfo=ZoneInfo(TZ)
        ).timestamp()
        * 1000
    )


BASE_MS = _ms(2026, 1, 1, 12, 0)


def _login(client: TestClient, username: str, password: str) -> str:
    resp = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["accessToken"])


class _FakeBridge:
    def __init__(self) -> None:
        self.offline = False
        self.config_view: dict[str, Any] = {
            "timezone": TZ,
            "global": {
                "timezone": TZ,
                "worldStateEnabled": False,
                "worldFallbackEnabled": True,
                "worldEventExtractEnabled": True,
            },
            "providers": {},
            "defaultLlm": {},
            "bots": [],
        }
        self.global_updates: list[dict[str, Any]] = []

    def _check(self) -> None:
        if self.offline:
            raise ApiError(
                "RUNTIME_OFFLINE",
                "智能体运行时未在线，请先启动 agent_runtime",
                503,
            )

    async def get_config(self) -> Any:
        self._check()
        return dict(self.config_view)

    async def update_global_config(self, payload: dict[str, Any]) -> Any:
        self._check()
        self.global_updates.append(dict(payload))
        return {"ok": True}


def _config(tmp_path: Path, *, enabled: bool = True) -> ServerConfig:
    return ServerConfig(
        data_dir=tmp_path / "v2-data",
        jwt_secret="v2-stage1-secret-key-at-least-32-chars",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=enabled,
        world_proposal_ttl_minutes=20,
        world_user_note_cooldown_seconds=0,
        default_timezone=TZ,
    )


def _make_bot(client: TestClient, admin_headers: dict[str, str], account: str, name: str) -> dict[str, Any]:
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
        "token": payload["token"],
        "headers": {
            "X-Bot-Account": account,
            "Authorization": f"Bearer {payload['token']}",
        },
    }


def _make_user(client: TestClient, admin_headers: dict[str, str], username: str, name: str) -> dict[str, Any]:
    resp = client.post(
        "/api/admin/users",
        headers=admin_headers,
        json={"username": username, "displayName": name, "password": "user-password"},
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


def _ws_user(client: TestClient, token: str) -> Any:
    ws = client.websocket_connect("/ws/client")
    ws.send_json({"type": "auth", "token": token})
    first = ws.receive_json()
    assert first["type"] == "auth.ok", first
    return ws


def _recv_type(ws: Any, event_type: str, attempts: int = 30) -> dict[str, Any]:
    for _ in range(attempts):
        event = ws.receive_json()
        if event.get("type") == event_type:
            return event
    raise AssertionError(f"did not receive {event_type}")


@pytest.fixture()
def v2_env(tmp_path: Path) -> Any:
    cfg = _config(tmp_path)
    bridge = _FakeBridge()
    app = create_app(cfg)
    app.state.runtime_bridge = bridge
    clock = {"now": BASE_MS}
    app.state.world.clock = lambda: clock["now"]
    with TestClient(app) as client:
        token = _login(client, "admin", "admin-password")
        env = SimpleNamespace(
            client=client,
            app=app,
            config=cfg,
            bridge=bridge,
            clock=clock,
            admin_headers={"Authorization": f"Bearer {token}"},
        )
        yield env


def test_app_settings_persist_and_world_switch_authoritative_and_hot(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "settings-db"
    cfg = ServerConfig(
        data_dir=data_dir,
        jwt_secret="settings-test-secret-key-at-least-32-chars",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=True,
    )
    db = ChatDatabase(cfg)
    try:
        assert db.get_app_setting("missing", "fallback") == "fallback"
        db.set_app_setting("world_state_enabled", "false")
        assert db.get_app_setting("world_state_enabled") == "false"
        assert db.get_world_places_version() == 0
        assert db.bump_world_places_version() == 1
        assert db.bump_world_places_version() == 2
        assert db.get_world_places_version() == 2
    finally:
        db.close()
    reopened = ChatDatabase(cfg)
    try:
        assert reopened.get_app_setting("world_state_enabled") == "false"
        assert reopened.get_world_places_version() == 2
    finally:
        reopened.close()

    # create_app must sync persisted DB value over env/config default.
    sync_cfg = ServerConfig(
        data_dir=data_dir,
        jwt_secret="settings-test-secret-key-at-least-32-chars",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=True,
        default_timezone=TZ,
    )
    app = create_app(sync_cfg)
    assert app.state.config.world_state_enabled is False
    with TestClient(app) as client:
        assert client.get("/internal/world/config").status_code == 401

    # Clean persisted false for the hot-switch flow below.
    hot_dir = tmp_path / "hot-db"
    hot_cfg = ServerConfig(
        data_dir=hot_dir,
        jwt_secret="hot-switch-secret-key-at-least-32-chars",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=True,
        default_timezone=TZ,
    )
    bridge = _FakeBridge()
    app = create_app(hot_cfg)
    app.state.runtime_bridge = bridge
    with TestClient(app) as client:
        admin_headers = {
            "Authorization": f"Bearer {_login(client, 'admin', 'admin-password')}"
        }
        user = _make_user(client, admin_headers, "hot-user", "热用户")
        bot = _make_bot(client, admin_headers, "hot-bot", "热Bot")
        assert (
            client.get(
                "/internal/world/config", headers=bot["headers"]
            ).json()
            == {"worldStateEnabled": True}
        )
        # GET config injects server-authoritative flag into global.
        bridge.config_view["global"]["worldStateEnabled"] = False
        cfg_resp = client.get(
            "/api/admin/runtime/config", headers=admin_headers
        )
        assert cfg_resp.status_code == 200, cfg_resp.text
        assert cfg_resp.json()["global"]["worldStateEnabled"] is True
        assert "timezone" in cfg_resp.json()["global"]

        # Online bridge receives worldStateEnabled payload and gets response flag.
        ok_online = client.put(
            "/api/admin/runtime/global",
            headers=admin_headers,
            json={"worldStateEnabled": False},
        )
        assert ok_online.status_code == 200, ok_online.text
        assert ok_online.json()["worldStateEnabled"] is False
        assert ok_online.json()["runtimeSynced"] is True
        assert bridge.global_updates[-1] == {"worldStateEnabled": False}
        assert app.state.config.world_state_enabled is False
        assert db_reading_setting(hot_dir) == "false"

        # Disabled config endpoint still works, world API 404s, view returns false.
        assert (
            client.get(
                "/internal/world/config", headers=bot["headers"]
            ).json()
            == {"worldStateEnabled": False}
        )
        assert (
            client.get(
                "/internal/world/view", headers=bot["headers"]
            ).status_code
            == 404
        )
        assert (
            client.get(
                "/internal/world/places", headers=bot["headers"]
            ).status_code
            == 404
        )
        assert (
            client.get("/api/world/me", headers=user["headers"]).json()
            == {"enabled": False}
        )

        # Offline bridge: only-world toggle still succeeds and broadcasts WS.
        bridge.offline = True
        with client.websocket_connect("/ws/client") as ws:
            ws.send_json({"type": "auth", "token": user["token"]})
            assert ws.receive_json()["type"] == "auth.ok"
            offline_off = client.put(
                "/api/admin/runtime/global",
                headers=admin_headers,
                json={"worldStateEnabled": True},
            )
            assert offline_off.status_code == 200, offline_off.text
            assert offline_off.json() == {
                "ok": True,
                "worldStateEnabled": True,
                "runtimeSynced": False,
            }
            assert app.state.config.world_state_enabled is True
            event = _recv_type(ws, "world.view.updated")
            assert event["view"]["enabled"] is True
            # Non-world-only offline updates still surface 503.
            offline_tz = client.put(
                "/api/admin/runtime/global",
                headers=admin_headers,
                json={"timezone": TZ, "worldStateEnabled": False},
            )
            assert offline_tz.status_code == 503
            assert offline_tz.json()["error"]["code"] == "RUNTIME_OFFLINE"
            # DB/config still applied before bridge failure for world flag.
            assert app.state.config.world_state_enabled is False
            disabled_event = _recv_type(ws, "world.view.updated")
            assert disabled_event["view"]["enabled"] is False
        assert db_reading_setting(hot_dir) == "false"

        # New app instance loads persisted false over fresh config true.
        new_cfg = ServerConfig(
            data_dir=hot_dir,
            jwt_secret="hot-switch-secret-key-at-least-32-chars",
            admin_username="admin",
            admin_password="admin-password",
            world_state_enabled=True,
            default_timezone=TZ,
        )
        app2 = create_app(new_cfg)
        assert app2.state.config.world_state_enabled is False
        with TestClient(app2) as client2:
            assert (
                client2.get(
                    "/internal/world/config", headers=bot["headers"]
                ).json()
                == {"worldStateEnabled": False}
            )


def db_reading_setting(data_dir: Path) -> str | None:
    conn = sqlite3.connect(str(data_dir / "chat.sqlite"))
    try:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?",
            ("world_state_enabled",),
        ).fetchone()
        return str(row[0]) if row is not None else None
    finally:
        conn.close()


def test_places_list_fog_of_war_and_resolve_rules(v2_env: Any) -> None:
    env = v2_env
    bot = _make_bot(env.client, env.admin_headers, "place-bot", "阿周")

    def resolve(**payload: Any) -> Any:
        return env.client.post(
            "/internal/world/places/resolve",
            headers=bot["headers"],
            json=payload,
        )

    created = resolve(
        rawLocation="实验室",
        decision="create",
        scope="local",
        expectedPlacesVersion=0,
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["ok"] is True
    assert body["reused"] is False
    assert body["forcedCreate"] is False
    assert body["place"]["name"] == "实验室"
    assert body["place"]["scope"] == "local"
    assert body["place"]["visibility"] == "open"
    lab_id = body["place"]["id"]
    v1 = body["placesVersion"]
    assert v1 == 1

    # Idempotent create with same canonical name reuses without duplication.
    reused_create = resolve(
        rawLocation="学校实验室",
        decision="create",
        canonicalName="实验室",
        expectedPlacesVersion=v1,
    )
    assert reused_create.status_code == 200, reused_create.text
    assert reused_create.json()["reused"] is True
    assert reused_create.json()["place"]["id"] == lab_id
    assert reused_create.json()["placesVersion"] == v1

    # Legal reuse writes idempotent aliases.
    alias_resp = resolve(
        rawLocation="学校实验室",
        decision="reuse",
        placeId=lab_id,
        addAlias=True,
        expectedPlacesVersion=v1,
    )
    assert alias_resp.status_code == 200, alias_resp.text
    alias_body = alias_resp.json()
    assert alias_body["reused"] is True
    assert alias_body["forcedCreate"] is False
    assert alias_body["place"]["id"] == lab_id
    assert "学校实验室" in alias_body["place"]["aliases"]
    v_alias = alias_body["placesVersion"]
    assert v_alias > v1
    alias_again = resolve(
        rawLocation="学校实验室",
        decision="reuse",
        placeId=lab_id,
        addAlias=True,
        expectedPlacesVersion=v_alias,
    )
    assert alias_again.status_code == 200
    assert alias_again.json()["placesVersion"] == v_alias

    # Multi-ambiguous alias coexistence across two places.
    second = resolve(
        rawLocation="北校区实验室",
        decision="create",
        scope="local",
        expectedPlacesVersion=v_alias,
    )
    assert second.status_code == 200, second.text
    second_id = second.json()["place"]["id"]
    v_second = second.json()["placesVersion"]
    amb1 = resolve(
        rawLocation="咱们实验室",
        decision="reuse",
        placeId=lab_id,
        addAlias=True,
        expectedPlacesVersion=v_second,
    )
    assert amb1.status_code == 200, amb1.text
    v_amb1 = amb1.json()["placesVersion"]
    amb2 = resolve(
        rawLocation="咱们实验室",
        decision="reuse",
        placeId=second_id,
        addAlias=True,
        expectedPlacesVersion=v_amb1,
    )
    assert amb2.status_code == 200, amb2.text
    assert amb2.json()["placesVersion"] > v_amb1
    places_now = env.client.get(
        "/internal/world/places", headers=bot["headers"]
    )
    assert places_now.status_code == 200
    place_map = {p["id"]: p for p in places_now.json()["places"]}
    assert "咱们实验室" in place_map[lab_id]["aliases"]
    assert "咱们实验室" in place_map[second_id]["aliases"]

    # Numeric room conflict hard-blocks reuse into forced create.
    lab301 = resolve(
        rawLocation="301实验室",
        decision="create",
        scope="local",
    )
    assert lab301.status_code == 200
    lab301_body = lab301.json()
    lab301_id = lab301_body["place"]["id"]
    lab301_version = lab301_body["placesVersion"]
    forced = resolve(
        rawLocation="302实验室",
        decision="reuse",
        placeId=lab301_id,
        addAlias=True,
        expectedPlacesVersion=lab301_version,
    )
    assert forced.status_code == 200, forced.text
    forced_body = forced.json()
    assert forced_body["forcedCreate"] is True
    assert forced_body["reused"] is False
    assert forced_body["place"]["id"] != lab301_id
    assert forced_body["place"]["name"] == "302实验室"
    places_after = {
        p["id"]: p
        for p in env.client.get(
            "/internal/world/places", headers=bot["headers"]
        ).json()["places"]
    }
    assert "302实验室" not in places_after[lab301_id]["aliases"]

    # Concurrent version conflict returns 409 with current version/newPlaces.
    current_version = env.client.get(
        "/internal/world/places", headers=bot["headers"]
    ).json()["placesVersion"]
    cafe = resolve(
        rawLocation="咖啡馆",
        decision="create",
        scope="local",
        expectedPlacesVersion=current_version,
    )
    assert cafe.status_code == 200, cafe.text
    cafe_version = cafe.json()["placesVersion"]
    assert cafe_version == current_version + 1
    stale = resolve(
        rawLocation="书店",
        decision="create",
        scope="local",
        expectedPlacesVersion=current_version,
    )
    assert stale.status_code == 409, stale.text
    stale_body = stale.json()
    assert stale_body["error"]["code"] == "PLACES_VERSION_CONFLICT"
    details = stale_body["error"]["details"]
    assert details["placesVersion"] == cafe_version
    assert any(
        place["name"] == "咖啡馆" for place in details["newPlaces"]
    )
    # Failed stale create did not create the bookstore.
    all_places = env.client.get(
        "/internal/world/places", headers=bot["headers"]
    ).json()["places"]
    assert all(place["name"] != "书店" for place in all_places)
    assert len(all_places) == len(
        {place["id"] for place in all_places}
    )

    # Private places never appear in the open list.
    private_resp = resolve(
        rawLocation="秘密基地",
        decision="create",
        scope="local",
        visibility="private",
    )
    assert private_resp.status_code == 200
    assert private_resp.json()["place"]["visibility"] == "private"
    open_resp = env.client.get(
        "/internal/world/places", headers=bot["headers"]
    )
    open_body = open_resp.json()
    names = {p["name"] for p in open_body["places"]}
    assert "秘密基地" not in names
    assert all(p["visibility"] == "open" for p in open_body["places"])
    for place in open_body["places"]:
        assert set(place.keys()) == {
            "id",
            "name",
            "scope",
            "visibility",
            "aliases",
        }
        assert isinstance(place["aliases"], list)

    # Fog-of-War: place list contains no members/counts/activity anywhere.
    env.client.put(
        "/internal/world/me",
        headers=bot["headers"],
        json={
            "location": "学校实验室",
            "placeId": lab_id,
            "placeScope": "local",
            "activity": "做实验",
            "tier": "stable",
            "timezone": TZ,
        },
    )
    fog = env.client.get(
        "/internal/world/places", headers=bot["headers"]
    )
    fog_text = json.dumps(fog.json(), ensure_ascii=False)
    assert bot["id"] not in fog_text
    assert "阿周" not in fog_text
    for forbidden in (
        "members",
        "nearbyActors",
        "nearbyScenes",
        "sceneId",
        "actorId",
        "做实验",
    ):
        assert forbidden not in fog_text


def test_area_scope_never_greets_or_mixes_nearby_and_pre_resolved_writes(
    v2_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = v2_env
    bot_a = _make_bot(env.client, env.admin_headers, "area-a", "甲")
    bot_b = _make_bot(env.client, env.admin_headers, "area-b", "乙")
    user = _make_user(env.client, env.admin_headers, "area-user", "王同学")
    group_resp = env.client.post(
        "/api/conversations",
        headers=env.admin_headers,
        json={
            "type": "group",
            "title": "区域测试群",
            "userIds": [user["id"]],
            "botIds": [bot_a["id"], bot_b["id"]],
        },
    )
    assert group_resp.status_code == 201
    group_id = group_resp.json()["conversation"]["id"]

    bot_calls: list[tuple[str, dict[str, Any]]] = []

    async def _spy_send_bot(bot_id: str, payload: dict[str, Any]) -> None:
        bot_calls.append((str(bot_id), dict(payload)))

    monkeypatch.setattr(env.app.state.hub, "send_to_bot", _spy_send_bot)
    monkeypatch.setattr(
        env.app.state.hub,
        "is_bot_online",
        lambda bot_id: str(bot_id) in {bot_a["id"], bot_b["id"]},
    )

    area_resp = env.client.post(
        "/internal/world/places/resolve",
        headers=bot_a["headers"],
        json={"rawLocation": "学校", "decision": "create", "scope": "area"},
    )
    assert area_resp.status_code == 200, area_resp.text
    area_id = area_resp.json()["place"]["id"]
    assert area_resp.json()["place"]["scope"] == "area"

    # Pre-resolved open local place for alias/write compatibility.
    lab_resp = env.client.post(
        "/internal/world/places/resolve",
        headers=bot_a["headers"],
        json={"rawLocation": "实验室", "decision": "create", "scope": "local"},
    )
    lab_id = lab_resp.json()["place"]["id"]
    env.client.post(
        "/internal/world/places/resolve",
        headers=bot_a["headers"],
        json={
            "rawLocation": "学校实验室",
            "decision": "reuse",
            "placeId": lab_id,
            "addAlias": True,
        },
    )
    updated_alias = env.client.put(
        "/internal/world/me",
        headers=bot_a["headers"],
        json={
            "location": "学校实验室",
            "placeId": lab_id,
            "placeScope": "local",
            "activity": "做实验",
            "tier": "stable",
            "timezone": TZ,
        },
    )
    assert updated_alias.status_code == 200, updated_alias.text
    view_alias = env.client.get(
        "/internal/world/view", headers=bot_a["headers"], params={"timezone": TZ}
    ).json()
    assert view_alias["placeId"] == lab_id
    assert view_alias["self"]["placeId"] == lab_id

    # Proposal with pre-resolved placeId stores it on the physical scene.
    proposal = env.client.post(
        "/internal/world/proposals",
        headers=bot_a["headers"],
        json={
            "conversationId": group_id,
            "triggerMessageId": "m-lab",
            "targets": [{"actorType": "bot", "actorId": bot_b["id"]}],
            "mode": "physical",
            "location": "学校实验室",
            "placeId": lab_id,
            "placeScope": "local",
            "activity": "调试设备",
            "ttlMinutes": 60,
            "timezone": TZ,
        },
    )
    assert proposal.status_code == 200, proposal.text
    prop = proposal.json()
    accept = env.client.post(
        f"/internal/world/proposals/{prop['proposal']['id']}/respond",
        headers=bot_b["headers"],
        json={"decision": "accept", "timezone": TZ},
    )
    assert accept.status_code == 200, accept.text
    scene = accept.json()["scene"]
    assert scene["placeId"] == lab_id
    assert scene["location"] == "学校实验室"

    # Now move both bots into an AREA place; no nearby/greet mixing allowed.
    for bot in (bot_a, bot_b):
        resp = env.client.put(
            "/internal/world/me",
            headers=bot["headers"],
            json={
                "location": "学校",
                "placeId": area_id,
                "placeScope": "area",
                "activity": "逛校园",
                "tier": "stable",
                "timezone": TZ,
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["placeId"] == area_id
    view_area_a = env.client.get(
        "/internal/world/view", headers=bot_a["headers"], params={"timezone": TZ}
    ).json()
    view_area_b = env.client.get(
        "/internal/world/view", headers=bot_b["headers"], params={"timezone": TZ}
    ).json()
    assert view_area_a["nearbyActors"] == []
    assert view_area_a["nearbyScenes"] == []
    assert view_area_b["nearbyActors"] == []
    assert view_area_b["nearbyScenes"] == []

    bot_calls.clear()
    note = env.client.post(
        "/internal/world/user-note",
        headers=bot_a["headers"],
        json={
            "userId": user["id"],
            "conversationId": group_id,
            "location": "学校",
            "placeId": area_id,
            "placeScope": "area",
            "activity": "找同学",
            "presenceAction": "present",
            "timezone": TZ,
        },
    )
    assert note.status_code == 200, note.text
    assert note.json()["placeId"] == area_id
    assert not any(
        payload.get("type") == "world.encounter.greet_candidate"
        for _, payload in bot_calls
    )
    # Area arrival must not emit physical place arrival notices either.
    assert not any(
        payload.get("type") == "world.scene.updated"
        and payload.get("reason") == "place_arrival"
        for _, payload in bot_calls
    )
    user_view = env.client.get(
        "/api/world/me", headers=user["headers"], params={"timezone": TZ}
    ).json()
    assert user_view["enabled"] is True
    assert user_view["placeId"] == area_id
    assert user_view["nearbyActors"] == []
    assert user_view["nearbyScenes"] == []


def test_legacy_world_places_migration_adds_scope_and_alias_tables(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "legacy-places"
    data_dir.mkdir(parents=True)
    db_path = data_dir / "chat.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE world_places (
                id TEXT PRIMARY KEY,
                normalized_name TEXT NOT NULL UNIQUE,
                display_name TEXT NOT NULL,
                visibility TEXT NOT NULL DEFAULT 'open',
                owner_actor_key TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            INSERT INTO world_places(
                id, normalized_name, display_name, visibility,
                owner_actor_key, created_at, updated_at
            ) VALUES ('place:老地方', '老地方', '老地方', 'open', NULL, 1, 1);
            """
        )
        conn.commit()
    finally:
        conn.close()
    cfg = ServerConfig(
        data_dir=data_dir,
        jwt_secret="legacy-places-secret-key-at-least-32-chars",
        admin_username="admin",
        admin_password="admin-password",
    )
    db = ChatDatabase(cfg)
    try:
        cols = {
            row["name"]
            for row in db.conn.execute(
                "PRAGMA table_info(world_places)"
            ).fetchall()
        }
        assert "scope" in cols
        row = db.conn.execute(
            "SELECT scope FROM world_places WHERE id = 'place:老地方'"
        ).fetchone()
        assert row is not None and row["scope"] == "local"
        tables = {
            row["name"]
            for row in db.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert "app_settings" in tables
        assert "world_place_aliases" in tables
        indexes = {
            row["name"]
            for row in db.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }
        assert "idx_world_place_aliases_place" in indexes
    finally:
        db.close()

def test_hot_enable_broadcast_dispatches_conversation_and_world_events(
    v2_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = v2_env
    client = env.client
    admin = env.admin_headers
    user = _make_user(client, admin, "hot-events-user", "热事件用户")
    bot = _make_bot(client, admin, "hot-events-bot", "热事件Bot")
    place_resp = client.post(
        "/internal/world/places/resolve",
        headers=bot["headers"],
        json={
            "rawLocation": "热开启实验室",
            "decision": "create",
            "scope": "local",
            "visibility": "open",
        },
    )
    assert place_resp.status_code == 200, place_resp.text
    place_id = place_resp.json()["place"]["id"]
    user_present = client.put(
        "/api/world/me",
        headers=user["headers"],
        json={
            "action": "present",
            "location": "热开启实验室",
            "activity": "实验",
        },
    )
    assert user_present.status_code == 200, user_present.text
    bot_present = client.put(
        "/internal/world/me",
        headers=bot["headers"],
        json={
            "location": "热开启实验室",
            "placeId": place_id,
            "placeScope": "local",
            "activity": "实验",
            "tier": "stable",
            "ttlMinutes": 120,
            "timezone": TZ,
        },
    )
    assert bot_present.status_code == 200, bot_present.text
    # Disable first: this archives the initial chat while actors stay present.
    off = client.put(
        "/api/admin/runtime/global",
        headers=admin,
        json={"worldStateEnabled": False},
    )
    assert off.status_code == 200, off.text
    bot_calls: list[tuple[str, dict[str, Any]]] = []

    async def _spy_send_bot(bot_id: str, payload: dict[str, Any]) -> None:
        bot_calls.append((str(bot_id), dict(payload)))

    monkeypatch.setattr(env.app.state.hub, "send_to_bot", _spy_send_bot)
    # Online bridge path and real user WS: hot enable materializes world chat
    # and must dispatch conversation.created / conversation.updated events.
    with client.websocket_connect("/ws/client") as ws:
        ws.send_json({"type": "auth", "token": user["token"]})
        assert ws.receive_json()["type"] == "auth.ok"
        on = client.put(
            "/api/admin/runtime/global",
            headers=admin,
            json={"worldStateEnabled": True},
        )
        assert on.status_code == 200, on.text
        created = _recv_type(ws, "conversation.created")
        assert created["conversation"]["kind"] == "world"
        assert created["conversation"]["title"] == "📍 热开启实验室"
        assert bot["id"] in {
            member["profile"]["id"]
            for member in created["conversation"]["members"]
        }
        view_event = _recv_type(ws, "world.view.updated")
        assert view_event["view"]["enabled"] is True
    bot_conversation_events = [
        payload
        for bid, payload in bot_calls
        if bid == bot["id"]
        and payload.get("type") in {
            "conversation.created",
            "conversation.updated",
        }
    ]
    assert bot_conversation_events
    assert all(
        payload["conversation"]["kind"] == "world"
        for payload in bot_conversation_events
    )


def test_unique_alias_is_reused_without_shadowing_and_direct_create_bumps_version(
    v2_env: Any,
) -> None:
    env = v2_env
    client = env.client
    admin = env.admin_headers
    user = _make_user(client, admin, "kitchen-user", "王同学")
    bot_a = _make_bot(client, admin, "kitchen-a", "苏禾")
    bot_b = _make_bot(client, admin, "kitchen-b", "南枝")
    bot_c = _make_bot(client, admin, "kitchen-c", "程飒")

    v0 = client.get(
        "/internal/world/places", headers=bot_a["headers"]
    ).json()["placesVersion"]

    # 1) Direct write without pre-resolved placeId (e.g. legacy caller or
    # en_route destination) creates a new open place AND bumps placesVersion
    # so a concurrent L4 create receives 409 PLACES_VERSION_CONFLICT.
    res_a = client.put(
        "/internal/world/me",
        headers=bot_a["headers"],
        json={
            "sceneAction": "leave",
            "destination": "豪宅厨房",
            "timezone": TZ,
        },
    )
    assert res_a.status_code == 200, res_a.text
    assert res_a.json()["movementState"] == "en_route"
    a_dest_id = res_a.json()["destinationPlaceId"]
    assert a_dest_id == "place:豪宅厨房"

    v1 = client.get(
        "/internal/world/places", headers=bot_b["headers"]
    ).json()["placesVersion"]
    assert v1 > v0

    # Concurrent L4 create with stale v0 must be rejected with 409 + newPlaces.
    stale_create = client.post(
        "/internal/world/places/resolve",
        headers=bot_b["headers"],
        json={
            "rawLocation": "主走廊·厨房",
            "decision": "create",
            "scope": "local",
            "expectedPlacesVersion": v0,
        },
    )
    assert stale_create.status_code == 409, stale_create.text
    details = stale_create.json()["error"]["details"]
    assert details["placesVersion"] == v1
    assert any(p["id"] == a_dest_id for p in details["newPlaces"])

    # 2) Register unique alias "厨房" -> a_dest_id.
    alias_res = client.post(
        "/internal/world/places/resolve",
        headers=bot_b["headers"],
        json={
            "rawLocation": "厨房",
            "decision": "reuse",
            "placeId": a_dest_id,
            "addAlias": True,
            "expectedPlacesVersion": v1,
        },
    )
    assert alias_res.status_code == 200, alias_res.text

    # 3) Later callers sending bare "厨房" without placeId (bot en_route,
    # user /api/world/me, or resolve(decision="create")) must ALL reuse
    # a_dest_id instead of creating a shadowing place:厨房.
    res_c = client.put(
        "/internal/world/me",
        headers=bot_c["headers"],
        json={
            "sceneAction": "leave",
            "destination": "厨房",
            "timezone": TZ,
        },
    )
    assert res_c.status_code == 200, res_c.text
    assert res_c.json()["destinationPlaceId"] == a_dest_id

    res_u = client.put(
        "/api/world/me",
        headers=user["headers"],
        json={"action": "present", "location": "厨房", "activity": "倒水"},
    )
    assert res_u.status_code == 200, res_u.text
    assert res_u.json()["placeId"] == a_dest_id

    v_now = client.get(
        "/internal/world/places", headers=bot_c["headers"]
    ).json()["placesVersion"]
    create_dup = client.post(
        "/internal/world/places/resolve",
        headers=bot_c["headers"],
        json={
            "rawLocation": "厨房",
            "decision": "create",
            "scope": "local",
            "expectedPlacesVersion": v_now,
        },
    )
    assert create_dup.status_code == 200, create_dup.text
    assert create_dup.json()["reused"] is True
    assert create_dup.json()["place"]["id"] == a_dest_id

    # Verify no shadowing "place:厨房" row was created.
    places = client.get(
        "/internal/world/places", headers=bot_a["headers"]
    ).json()["places"]
    kitchen_ids = [p["id"] for p in places if "厨房" in p["name"]]
    assert kitchen_ids == [a_dest_id]

    # 4) Creating a new place with a cleaner canonicalName records rawLocation
    # as an alias automatically.
    v_before_canon = client.get(
        "/internal/world/places", headers=bot_a["headers"]
    ).json()["placesVersion"]
    canon_create = client.post(
        "/internal/world/places/resolve",
        headers=bot_a["headers"],
        json={
            "rawLocation": "一楼会客厅",
            "canonicalName": "会客厅",
            "decision": "create",
            "scope": "local",
            "addAlias": True,
            "expectedPlacesVersion": v_before_canon,
        },
    )
    assert canon_create.status_code == 200, canon_create.text
    canon_place = canon_create.json()["place"]
    assert canon_place["id"] == "place:会客厅"
    assert "一楼会客厅" in canon_place["aliases"]
