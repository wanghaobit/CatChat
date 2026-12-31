from __future__ import annotations

import concurrent.futures
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from chat_server.app import create_app
from chat_server.config import ServerConfig

TZ = "Asia/Shanghai"


def _ms(
    year: int,
    month: int,
    day: int,
    hour: int,
    minute: int,
    *,
    tz: str = TZ,
) -> int:
    return int(
        datetime(
            year, month, day, hour, minute, tzinfo=ZoneInfo(tz)
        ).timestamp()
        * 1000
    )


BASE_MS = _ms(2026, 1, 1, 12, 0)


def _login(client: TestClient, username: str, password: str) -> str:
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.text
    return str(response.json()["accessToken"])


@pytest.fixture()
def world_env(tmp_path: Path) -> Any:
    config = ServerConfig(
        data_dir=tmp_path / "world-data",
        jwt_secret="world-state-unit-test-secret-key-at-least-32",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=True,
        world_proposal_ttl_minutes=20,
        world_user_note_cooldown_seconds=180,
        default_timezone=TZ,
    )
    app = create_app(config)
    clock = {"now": BASE_MS}
    app.state.world.clock = lambda: clock["now"]
    with TestClient(app) as client:
        admin_token = _login(client, "admin", "admin-password")
        admin_headers = {"Authorization": f"Bearer {admin_token}"}
        env = SimpleNamespace(
            client=client,
            app=app,
            config=config,
            clock=clock,
            admin_headers=admin_headers,
        )
        yield env


def _make_bot(env: Any, account_id: str, display_name: str) -> dict[str, Any]:
    response = env.client.post(
        "/api/admin/bots",
        headers=env.admin_headers,
        json={"accountId": account_id, "displayName": display_name},
    )
    assert response.status_code == 201, response.text
    payload = response.json()
    return {
        "id": payload["bot"]["id"],
        "accountId": account_id,
        "displayName": display_name,
        "token": payload["token"],
        "headers": {
            "X-Bot-Account": account_id,
            "Authorization": f"Bearer {payload['token']}",
        },
    }


def _make_user(
    env: Any, username: str, display_name: str
) -> dict[str, Any]:
    password = "user-password"
    response = env.client.post(
        "/api/admin/users",
        headers=env.admin_headers,
        json={
            "username": username,
            "displayName": display_name,
            "password": password,
        },
    )
    assert response.status_code == 201, response.text
    token = _login(env.client, username, password)
    return {
        "id": response.json()["user"]["id"],
        "username": username,
        "displayName": display_name,
        "token": token,
        "headers": {"Authorization": f"Bearer {token}"},
    }


def _group(
    env: Any,
    title: str,
    *,
    bot_ids: list[str],
    user_ids: list[str] | None = None,
    owner_headers: dict[str, str] | None = None,
) -> str:
    response = env.client.post(
        "/api/conversations",
        headers=owner_headers or env.admin_headers,
        json={
            "type": "group",
            "title": title,
            "userIds": user_ids or [],
            "botIds": bot_ids,
        },
    )
    assert response.status_code == 201, response.text
    return str(response.json()["conversation"]["id"])


def _view(env: Any, bot: dict[str, Any], **params: Any) -> dict[str, Any]:
    response = env.client.get(
        "/internal/world/view",
        headers=bot["headers"],
        params=params or {"timezone": TZ},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _update(
    env: Any, bot: dict[str, Any], **payload: Any
) -> dict[str, Any]:
    payload.setdefault("timezone", TZ)
    response = env.client.put(
        "/internal/world/me",
        headers=bot["headers"],
        json=payload,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _propose(
    env: Any,
    bot: dict[str, Any],
    conv_id: str,
    *,
    targets: list[dict[str, Any]] | None,
    location: str,
    activity: str,
    trigger: str = "msg-1",
    mode: str = "physical",
    ttl: int | None = 90,
    join_policy: str = "partial_ok",
    proposer_is_user: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "conversationId": conv_id,
        "triggerMessageId": trigger,
        "targets": targets or [],
        "mode": mode,
        "location": location,
        "activity": activity,
        "joinPolicy": join_policy,
        "proposerIsUser": proposer_is_user,
        "timezone": TZ,
    }
    if ttl is not None:
        payload["ttlMinutes"] = ttl
    response = env.client.post(
        "/internal/world/proposals",
        headers=bot["headers"],
        json=payload,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _respond(
    env: Any,
    bot: dict[str, Any],
    proposal_id: str,
    decision: str,
    *,
    note: str = "",
    on_behalf_of_user: bool = False,
    user_id: str | None = None,
) -> dict[str, Any]:
    response = env.client.post(
        f"/internal/world/proposals/{proposal_id}/respond",
        headers=bot["headers"],
        json={
            "decision": decision,
            "note": note,
            "onBehalfOfUser": on_behalf_of_user,
            "userId": user_id,
            "timezone": TZ,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _ws_bot(client: TestClient, bot: dict[str, Any]) -> Any:
    return client.websocket_connect("/ws/bot")


def _ws_auth(ws: Any, bot: dict[str, Any]) -> None:
    ws.send_json(
        {
            "type": "auth",
            "accountId": bot["accountId"],
            "token": bot["token"],
        }
    )
    first = ws.receive_json()
    assert first["type"] == "auth.ok", first


def _recv_type(ws: Any, event_type: str, attempts: int = 30) -> dict[str, Any]:
    for _ in range(attempts):
        event = ws.receive_json()
        if event.get("type") == event_type:
            return event
    raise AssertionError(f"did not receive {event_type}")


# ---------------------------------------------------------------------------
# 1) Config switch + disabled 404
# ---------------------------------------------------------------------------
def test_world_config_env_parsing_and_clamping(
    tmp_path: Path,
) -> None:
    config = ServerConfig.from_env(
        {
            "CATCHAT_DATA_DIR": str(tmp_path),
            "CATCHAT_WORLD_STATE_ENABLED": "YES",
            "CATCHAT_WORLD_PROPOSAL_TTL_MINUTES": "999",
            "CATCHAT_WORLD_USER_NOTE_COOLDOWN_SECONDS": "-10",
        }
    )
    assert config.world_state_enabled is True
    assert config.world_proposal_ttl_minutes == 120
    assert config.world_user_note_cooldown_seconds == 0

    low = ServerConfig.from_env(
        {
            "CATCHAT_DATA_DIR": str(tmp_path),
            "CATCHAT_WORLD_STATE_ENABLED": "0",
            "CATCHAT_WORLD_PROPOSAL_TTL_MINUTES": "0",
            "CATCHAT_WORLD_USER_NOTE_COOLDOWN_SECONDS": "45",
        }
    )
    assert low.world_state_enabled is False
    assert low.world_proposal_ttl_minutes == 1
    assert low.world_user_note_cooldown_seconds == 45


def test_world_disabled_routes_return_404_for_all_clients(
    tmp_path: Path,
) -> None:
    config = ServerConfig(
        data_dir=tmp_path / "disabled",
        jwt_secret="disabled-world-secret-key-at-least-32-chars",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=False,
    )
    app = create_app(config)
    with TestClient(app) as client:
        token = _login(client, "admin", "admin-password")
        admin_headers = {"Authorization": f"Bearer {token}"}
        bot_resp = client.post(
            "/api/admin/bots",
            headers=admin_headers,
            json={"accountId": "xiaohe", "displayName": "小禾"},
        )
        assert bot_resp.status_code == 201
        bot = bot_resp.json()
        bot_headers = {
            "X-Bot-Account": "xiaohe",
            "Authorization": f"Bearer {bot['token']}",
        }
        calls = [
            ("GET", "/internal/world/view", bot_headers, None),
            (
                "PUT",
                "/internal/world/me",
                bot_headers,
                {"location": "家", "activity": "休息"},
            ),
            (
                "POST",
                "/internal/world/proposals",
                bot_headers,
                {
                    "conversationId": "c",
                    "location": "x",
                    "activity": "y",
                    "targets": [],
                },
            ),
            (
                "POST",
                "/internal/world/proposals/wp-1/respond",
                bot_headers,
                {"decision": "accept"},
            ),
            (
                "POST",
                "/internal/world/user-note",
                bot_headers,
                {"userId": "u", "location": "x", "activity": "y"},
            ),
            ("GET", "/api/admin/world/inspect", admin_headers, None),
        ]
        for method, path, headers, body in calls:
            response = client.request(
                method, path, headers=headers, json=body
            )
            assert response.status_code == 404, (path, response.text)
            assert response.json()["error"]["code"] == "WORLD_STATE_DISABLED"
            # Even unauthenticated calls are gated by the switch first.
            anon = client.request(method, path, json=body)
            assert anon.status_code == 404, (path, anon.text)
            assert anon.json()["error"]["code"] == "WORLD_STATE_DISABLED"


# ---------------------------------------------------------------------------
# 2) Fog of War zero leakage
# ---------------------------------------------------------------------------
def test_fog_of_war_never_leaks_non_co_present_actor_or_decliner_location(
    world_env: Any,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bot_a = _make_bot(env, "bot-a", "小禾")
    bot_b = _make_bot(env, "bot-b", "阿周")
    conv_id = _group(
        env,
        "未知群",
        bot_ids=[bot_a["id"], bot_b["id"]],
        user_ids=[user["id"]],
    )
    _update(
        env,
        bot_a,
        location="城西拉面店",
        activity="吃拉面",
        tier="stable",
        homeLocation="城西拉面店",
        homeActivity="吃拉面",
    )
    _update(
        env,
        bot_b,
        location="秘密地下室",
        activity="独自秘密实验",
        tier="stable",
        homeLocation="秘密地下室",
        homeActivity="独自秘密实验",
    )
    view_a = _view(env, bot_a)
    serialized = json.dumps(view_a, ensure_ascii=False)
    assert "秘密地下室" not in serialized
    assert "独自秘密实验" not in serialized
    assert "城西拉面店" in serialized
    assert view_a["scene"] is None
    view_b = _view(env, bot_b)
    serialized_b = json.dumps(view_b, ensure_ascii=False)
    assert "城西拉面店" not in serialized_b
    assert "吃拉面" not in serialized_b

    # B declines A's invitation; the resolved event to A must only expose the
    # voluntary note, never B's real location/activity or scene id.
    proposal = _propose(
        env,
        bot_a,
        conv_id,
        targets=[{"actorType": "bot", "actorId": "bot-b"}],
        location="城南火锅店",
        activity="吃火锅",
        trigger="decline-fog",
    )
    proposal_id = proposal["proposal"]["id"]
    with _ws_bot(env.client, bot_a) as ws_a:
        _ws_auth(ws_a, bot_a)
        result = _respond(
            env,
            bot_b,
            proposal_id,
            "decline",
            note="今天有点累，改天吧",
        )
        assert result["proposal"]["status"] == "rejected"
        event = _recv_type(ws_a, "world.proposal.resolved")
        event_text = json.dumps(event, ensure_ascii=False)
        assert "秘密地下室" not in event_text
        assert "独自秘密实验" not in event_text
        assert "今天有点累，改天吧" in event_text
        assert event["status"] == "rejected"
    # Decliner's own state is completely untouched.
    view_b_after = _view(env, bot_b)
    assert view_b_after["self"]["location"] == "秘密地下室"
    assert view_b_after["self"]["activity"] == "独自秘密实验"


# ---------------------------------------------------------------------------
# 3) Lazy clock materialization / TTL levelling / cross-midnight routine
# ---------------------------------------------------------------------------
def test_transient_expires_after_20_minutes_and_returns_prev_stable(
    world_env: Any,
) -> None:
    env = world_env
    bot = _make_bot(env, "transient-bot", "小禾")
    _update(
        env,
        bot,
        location="城南老小区单间",
        activity="宅家写代码",
        tier="stable",
        ttlMinutes=240,
        homeLocation="城南老小区单间",
        homeActivity="宅家写代码",
    )
    _update(
        env,
        bot,
        location="家里浴室",
        activity="洗个澡",
        tier="transient",
        ttlMinutes=15,
    )
    before = _view(env, bot)
    assert before["self"]["location"] == "家里浴室"
    assert before["self"]["tier"] == "transient"
    env.clock["now"] += 20 * 60 * 1000
    after = _view(env, bot)
    assert after["self"]["location"] == "城南老小区单间"
    assert after["self"]["activity"] == "宅家写代码"
    assert after["self"]["tier"] != "transient"
    assert after["self"]["confidence"] in {"routine", "authoritative"}


def test_transient_returns_explicit_prev_stable_even_when_routine_differs(
    world_env: Any,
) -> None:
    env = world_env
    bot = _make_bot(env, "explicit-stable-bot", "小禾")
    _update(
        env,
        bot,
        homeLocation="家",
        homeActivity="宅家",
        routineSlots=[
            {
                "start": "00:00",
                "end": "24:00",
                "location": "公司",
                "activity": "上班",
            }
        ],
    )
    _update(
        env,
        bot,
        location="咖啡馆",
        activity="写东西",
        tier="stable",
        ttlMinutes=240,
    )
    _update(
        env,
        bot,
        location="洗手间",
        activity="补个妆",
        tier="transient",
        ttlMinutes=15,
    )
    env.clock["now"] += 20 * 60 * 1000
    view = _view(env, bot)
    assert view["self"]["location"] == "咖啡馆"
    assert view["self"]["activity"] == "写东西"
    assert view["self"]["confidence"] == "authoritative"


def test_resolve_routine_baseline_pure_cross_midnight_and_home_fallback() -> None:
    from chat_server.world_state import resolve_routine_baseline

    actor = {
        "routine_json": json.dumps(
            [
                {
                    "start": "23:30",
                    "end": "07:30",
                    "location": "夜间网吧",
                    "activity": "通宵打游戏",
                }
            ],
            ensure_ascii=False,
        ),
        "home_location": "家",
        "home_activity": "",
    }
    assert resolve_routine_baseline(
        actor, _ms(2026, 1, 2, 2, 30), TZ
    ) == ("夜间网吧", "通宵打游戏", "routine")
    assert resolve_routine_baseline(
        actor, _ms(2026, 1, 2, 12, 0), TZ
    ) == ("家", "在家待着", "routine")
    assert resolve_routine_baseline({}, BASE_MS, TZ) == (
        "unknown",
        "unknown",
        "unknown",
    )


def test_scene_expiry_over_5h_and_3d_returns_cross_midnight_routine_slot(
    world_env: Any,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bot_n = _make_bot(env, "night-owl", "夜猫子")
    bot_m = _make_bot(env, "friend-b", "阿周")
    conv_id = _group(
        env,
        "夜猫群",
        bot_ids=[bot_n["id"], bot_m["id"]],
        user_ids=[user["id"]],
    )
    env.clock["now"] = _ms(2026, 1, 1, 22, 30)
    _update(
        env,
        bot_m,
        homeLocation="阿周的家",
        homeActivity="休息",
    )
    _update(
        env,
        bot_n,
        homeLocation="家",
        homeActivity="宅家",
        routineSlots=[
            {
                "start": "22:00",
                "end": "23:30",
                "location": "客厅",
                "activity": "追剧",
            },
            {
                "start": "23:30",
                "end": "07:30",
                "location": "夜间网吧",
                "activity": "通宵打游戏",
            },
            {
                "start": "07:30",
                "end": "22:00",
                "location": "科技园工位",
                "activity": "写代码上班",
            },
        ],
    )
    # Explicit activity scene starts at 22:30 with 90m TTL; even though the
    # 22:00-23:30 routine slot says otherwise, the unexpired explicit state wins.
    proposal = _propose(
        env,
        bot_n,
        conv_id,
        targets=[{"actorType": "bot", "actorId": "friend-b"}],
        location="城西拉面店",
        activity="吃拉面",
        trigger="ramen-1",
        ttl=90,
    )
    pid = proposal["proposal"]["id"]
    _respond(env, bot_m, pid, "accept")
    active_view = _view(env, bot_n)
    assert active_view["self"]["location"] == "城西拉面店"
    assert active_view["self"]["activity"] == "吃拉面"
    assert active_view["scene"] is not None
    env.clock["now"] += 20 * 60 * 1000  # 22:50, still inside explicit TTL
    still_view = _view(env, bot_n)
    assert still_view["self"]["location"] == "城西拉面店"
    assert still_view["self"]["activity"] == "吃拉面"
    assert still_view["scene"] is not None

    # +5h => next day 03:30, inside cross-midnight routine slot.
    env.clock["now"] += 5 * 60 * 60 * 1000
    settled = _view(env, bot_n)
    assert settled["scene"] is None
    assert settled["self"]["location"] == "夜间网吧"
    assert settled["self"]["activity"] == "通宵打游戏"
    assert settled["self"]["confidence"] == "routine"
    assert "城西拉面店" in settled["self"]["lastTransitionNote"]
    assert "现已回来" in settled["self"]["lastTransitionNote"]
    # Other participant also smoothly settled.
    settled_m = _view(env, bot_m)
    assert settled_m["scene"] is None
    assert settled_m["self"]["location"] == "阿周的家"
    assert settled_m["self"]["activity"] == "休息"

    # Explicit activity followed by a 3-day jump also settles to baseline.
    _update(
        env,
        bot_n,
        location="海边栈道",
        activity="看日出",
        tier="activity",
        ttlMinutes=90,
    )
    env.clock["now"] += 3 * 24 * 60 * 60 * 1000
    after_days = _view(env, bot_n)
    assert after_days["self"]["location"] == "夜间网吧"
    assert after_days["self"]["activity"] == "通宵打游戏"
    assert "海边栈道" in after_days["self"]["lastTransitionNote"]
    assert "现已回来" in after_days["self"]["lastTransitionNote"]


# ---------------------------------------------------------------------------
# 4) physical vs virtual modes
# ---------------------------------------------------------------------------
def test_physical_and_virtual_scene_projection_semantics(
    world_env: Any,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bot_a = _make_bot(env, "phys-a", "线下甲")
    bot_b = _make_bot(env, "phys-b", "线下乙")
    bot_c = _make_bot(env, "virt-c", "线上丙")
    bot_d = _make_bot(env, "virt-d", "线上丁")
    conv_phys = _group(
        env,
        "线下群",
        bot_ids=[bot_a["id"], bot_b["id"]],
        user_ids=[user["id"]],
    )
    conv_virt = _group(
        env,
        "线上群",
        bot_ids=[bot_c["id"], bot_d["id"]],
        user_ids=[user["id"]],
    )
    _update(
        env,
        bot_a,
        location="甲的家",
        activity="宅家",
        tier="stable",
        homeLocation="甲的家",
        homeActivity="宅家",
    )
    _update(
        env,
        bot_b,
        location="乙的家",
        activity="休息",
        tier="stable",
        homeLocation="乙的家",
        homeActivity="休息",
    )
    phys = _propose(
        env,
        bot_a,
        conv_phys,
        targets=[{"actorType": "bot", "actorId": "phys-b"}],
        location="城西火锅店",
        activity="吃火锅",
        trigger="phys-1",
    )
    _respond(env, bot_b, phys["proposal"]["id"], "accept")
    view_a = _view(env, bot_a)
    view_b = _view(env, bot_b)
    assert view_a["scene"]["mode"] == "physical"
    assert view_a["self"]["location"] == "城西火锅店"
    assert view_b["self"]["location"] == "城西火锅店"
    assert view_a["self"]["activity"] == "吃火锅"
    assert any(
        c["actorId"] == bot_b["id"]
        for c in view_a["scene"]["companions"]
    )
    assert any(
        c["actorId"] == bot_a["id"]
        for c in view_b["scene"]["companions"]
    )

    _update(
        env,
        bot_c,
        location="丙自己的公寓",
        activity="宅家",
        tier="stable",
        homeLocation="丙自己的公寓",
        homeActivity="宅家",
    )
    _update(
        env,
        bot_d,
        location="丁自己的宿舍",
        activity="休息",
        tier="stable",
        homeLocation="丁自己的宿舍",
        homeActivity="休息",
    )
    virt = _propose(
        env,
        bot_c,
        conv_virt,
        targets=[{"actorType": "bot", "actorId": "virt-d"}],
        location="线上语音房",
        activity="连麦打游戏",
        mode="virtual",
        trigger="virt-1",
    )
    _respond(env, bot_d, virt["proposal"]["id"], "accept")
    vc = _view(env, bot_c)
    vd = _view(env, bot_d)
    assert vc["scene"]["mode"] == "virtual"
    assert vc["scene"]["location"] == "线上语音房"
    assert vc["self"]["location"] == "丙自己的公寓"
    assert vd["self"]["location"] == "丁自己的宿舍"
    assert vc["self"]["personalLocation"] == "丙自己的公寓"
    assert vd["self"]["personalLocation"] == "丁自己的宿舍"
    assert vc["self"]["activity"] == "连麦打游戏"
    assert vd["self"]["activity"] == "连麦打游戏"
    assert any(
        c["actorId"] == bot_d["id"]
        for c in vc["scene"]["companions"]
    )
    assert any(
        c["actorId"] == bot_c["id"]
        for c in vd["scene"]["companions"]
    )
    # Virtual companions expose names only, never their physical locations.
    vc_text = json.dumps(vc, ensure_ascii=False)
    assert "丁自己的宿舍" not in vc_text
    vd_text = json.dumps(vd, ensure_ascii=False)
    assert "丙自己的公寓" not in vd_text


# ---------------------------------------------------------------------------
# 5) Multi-Bot coalescing, rejection isolation, cross-group leave
# ---------------------------------------------------------------------------
def test_three_bots_same_trigger_coalesce_into_one_scene_without_overwrite(
    world_env: Any,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bots = [
        _make_bot(env, "coal-a", "甲"),
        _make_bot(env, "coal-b", "乙"),
        _make_bot(env, "coal-c", "丙"),
    ]
    conv_id = _group(
        env,
        "并发群",
        bot_ids=[b["id"] for b in bots],
        user_ids=[user["id"]],
    )
    first = _propose(
        env,
        bots[0],
        conv_id,
        targets=[
            {"actorType": "bot", "actorId": "coal-b"},
            {"actorType": "bot", "actorId": "coal-c"},
        ],
        location="城东火锅店",
        activity="吃火锅",
        trigger="same-trigger",
        ttl=90,
    )
    assert first["coalesced"] is False
    second = _propose(
        env,
        bots[1],
        conv_id,
        targets=[
            {"actorType": "bot", "actorId": "coal-a"},
            {"actorType": "bot", "actorId": "coal-c"},
        ],
        location="城东火锅店",
        activity="吃火锅",
        trigger="same-trigger",
        ttl=90,
    )
    assert second["coalesced"] is True
    assert second["proposal"]["id"] == first["proposal"]["id"]
    assert second["scene"] is not None
    third = _propose(
        env,
        bots[2],
        conv_id,
        targets=[
            {"actorType": "bot", "actorId": "coal-a"},
            {"actorType": "bot", "actorId": "coal-b"},
        ],
        # Deliberately different text: existing scene text must stay locked.
        location="城北烧烤摊",
        activity="吃烧烤",
        trigger="same-trigger",
        ttl=90,
    )
    assert third["coalesced"] is True
    assert third["joinedExistingScene"] is True
    assert third["scene"]["id"] == second["scene"]["id"]
    assert third["scene"]["location"] == "城东火锅店"
    assert third["scene"]["activity"] == "吃火锅"
    inspect = env.client.get(
        "/api/admin/world/inspect", headers=env.admin_headers
    )
    assert inspect.status_code == 200
    snapshot = inspect.json()
    assert len(snapshot["scenes"]) == 1
    assert len(snapshot["proposals"]) == 1
    assert len(snapshot["scenes"][0]["members"]) == 3
    assert snapshot["scenes"][0]["location"] == "城东火锅店"
    assert snapshot["scenes"][0]["activity"] == "吃火锅"


def test_rejected_proposal_never_blocks_immediate_new_activity_and_groups_isolated(
    world_env: Any,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bot_a = _make_bot(env, "iso-a", "甲")
    bot_b = _make_bot(env, "iso-b", "乙")
    bot_c = _make_bot(env, "iso-c", "丙")
    conv1 = _group(
        env,
        "群1",
        bot_ids=[bot_a["id"], bot_b["id"]],
        user_ids=[user["id"]],
    )
    conv2 = _group(
        env,
        "群2",
        bot_ids=[bot_a["id"], bot_c["id"]],
        user_ids=[user["id"]],
    )
    rejected = _propose(
        env,
        bot_a,
        conv1,
        targets=[{"actorType": "bot", "actorId": "iso-b"}],
        location="城西火锅店",
        activity="吃火锅",
        trigger="reject-trigger",
    )
    _respond(
        env,
        bot_b,
        rejected["proposal"]["id"],
        "decline",
        note="不想吃火锅",
    )
    fresh = _propose(
        env,
        bot_a,
        conv1,
        targets=[{"actorType": "bot", "actorId": "iso-b"}],
        location="城北烧烤",
        activity="吃烧烤",
        trigger="reject-trigger",
    )
    assert fresh["coalesced"] is False
    assert fresh["proposal"]["id"] != rejected["proposal"]["id"]
    assert fresh["proposal"]["status"] == "proposed"

    # Different groups never coalesce or veto each other even with identical
    # trigger/location/activity and overlapping actor A.
    p1 = _propose(
        env,
        bot_b,
        conv1,
        targets=[{"actorType": "bot", "actorId": "iso-a"}],
        location="同一家店",
        activity="喝咖啡",
        trigger="cross-group",
    )
    p2 = _propose(
        env,
        bot_c,
        conv2,
        targets=[{"actorType": "bot", "actorId": "iso-a"}],
        location="同一家店",
        activity="喝咖啡",
        trigger="cross-group",
    )
    assert p1["coalesced"] is False
    assert p2["coalesced"] is False
    assert p1["proposal"]["id"] != p2["proposal"]["id"]
    accepted1 = _respond(env, bot_a, p1["proposal"]["id"], "accept")
    scene1_id = accepted1["scene"]["id"]
    # Accepting group 2 causes A to gracefully leave group 1 with silent notice.
    with _ws_bot(env.client, bot_b) as ws_b:
        _ws_auth(ws_b, bot_b)
        accepted2 = _respond(env, bot_a, p2["proposal"]["id"], "accept")
        leave_events = [
            event
            for event in accepted2["events"]
            if event.get("type") == "world.scene.updated"
            and event.get("actorId") == bot_a["id"]
        ]
        assert leave_events
        assert bot_b["id"] in leave_events[0]["botIds"]
        assert "同一家店" in leave_events[0]["message"]
        ws_event = _recv_type(ws_b, "world.scene.updated")
        assert "先离开" in ws_event["message"]
        assert ws_event["passive_only"] is True
    view_a = _view(env, bot_a)
    assert view_a["scene"]["id"] == accepted2["scene"]["id"]
    view_b = _view(env, bot_b)
    assert view_b["scene"]["id"] == scene1_id
    assert view_b["scene"]["companions"] == []
    assert view_b["self"]["location"] == "同一家店"


# ---------------------------------------------------------------------------
# 6) User bidirectional proposals + user-note First-Writer-Wins
# ---------------------------------------------------------------------------
def test_user_proposer_one_step_commit_and_late_join(
    world_env: Any,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bot_a = _make_bot(env, "user-prop-a", "小禾")
    bot_b = _make_bot(env, "user-prop-b", "阿周")
    conv_id = _group(
        env,
        "约饭群",
        bot_ids=[bot_a["id"], bot_b["id"]],
        user_ids=[user["id"]],
        owner_headers=user["headers"],
    )
    created = _propose(
        env,
        bot_a,
        conv_id,
        targets=[
            {"actorType": "bot", "actorId": "user-prop-a"},
            {"actorType": "bot", "actorId": "user-prop-b"},
        ],
        location="城南烤肉店",
        activity="吃烤肉",
        trigger="user-invite",
        proposer_is_user=True,
        join_policy="partial_ok",
    )
    assert created["coalesced"] is False
    assert created["proposal"]["status"] == "committed"
    assert created["scene"] is not None
    member_ids = {
        (m["actorType"], m["actorId"])
        for m in created["scene"]["members"]
    }
    assert ("user", user["id"]) in member_ids
    assert ("bot", bot_a["id"]) in member_ids
    assert ("bot", bot_b["id"]) not in member_ids
    # Invited bot B may still join the committed scene later.
    late = _respond(
        env, bot_b, created["proposal"]["id"], "accept"
    )
    assert late["scene"] is not None
    assert len(late["scene"]["members"]) == 3
    assert any(
        m["actorId"] == bot_b["id"]
        for m in late["scene"]["members"]
    )


def test_bot_invites_user_then_commits_on_behalf_of_user(
    world_env: Any,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bot_a = _make_bot(env, "user-target-a", "小禾")
    conv_id = _group(
        env,
        "咖啡群",
        bot_ids=[bot_a["id"]],
        user_ids=[user["id"]],
        owner_headers=user["headers"],
    )
    proposed = _propose(
        env,
        bot_a,
        conv_id,
        targets=[{"actorType": "user", "actorId": "current"}],
        location="街角咖啡馆",
        activity="喝咖啡",
        trigger="invite-user",
    )
    assert proposed["proposal"]["status"] == "proposed"
    assert proposed["scene"] is None
    pid = proposed["proposal"]["id"]
    view = _view(env, bot_a)
    pending = view["pendingProposals"]
    assert pending and pending[0]["id"] == pid
    assert pending[0]["targets"] == [f"user:{user['id']}"]
    assert "current" not in json.dumps(pending)
    accepted = _respond(
        env,
        bot_a,
        pid,
        "accept",
        note="好呀，我马上到",
        on_behalf_of_user=True,
    )
    assert accepted["proposal"]["status"] == "committed"
    assert accepted["scene"] is not None
    members = {
        (m["actorType"], m["actorId"])
        for m in accepted["scene"]["members"]
    }
    assert ("user", user["id"]) in members
    assert ("bot", bot_a["id"]) in members


def test_four_bots_concurrent_user_note_first_writer_wins_and_cooldown(
    world_env: Any,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bots = [
        _make_bot(env, f"note-bot-{idx}", f"Bot{idx}")
        for idx in range(4)
    ]
    conv_id = _group(
        env,
        "近况群",
        bot_ids=[b["id"] for b in bots],
        user_ids=[user["id"]],
        owner_headers=user["headers"],
    )

    def call_note(bot: dict[str, Any]) -> dict[str, Any]:
        response = env.client.post(
            "/internal/world/user-note",
            headers=bot["headers"],
            json={
                "userId": "current",
                "conversationId": conv_id,
                "location": "公司",
                "activity": "加班写方案",
                "ttlMinutes": 120,
                "sourceMessageId": "msg-205",
                "timezone": TZ,
            },
        )
        assert response.status_code == 200, response.text
        return response.json()

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(call_note, bots))
    dedup_flags = [bool(item.get("deduplicated")) for item in results]
    assert dedup_flags.count(False) == 1
    assert dedup_flags.count(True) == 3
    inspect = env.client.get(
        "/api/admin/world/inspect", headers=env.admin_headers
    ).json()
    user_actor = next(
        actor
        for actor in inspect["actors"]
        if actor["actorType"] == "user"
        and actor["actorId"] == user["id"]
    )
    assert user_actor["personalLocation"] == "公司"
    assert user_actor["personalActivity"] == "加班写方案"
    assert user_actor["confidence"] == "inferred"

    # Same source id is idempotent even after cooldown.
    env.clock["now"] += 500_000
    again = call_note(bots[0])
    assert again["deduplicated"] is True
    # Without a source message, cooldown deduplicates until 180s pass.
    no_source_before = env.client.post(
        "/internal/world/user-note",
        headers=bots[1]["headers"],
        json={
            "userId": user["id"],
            "conversationId": conv_id,
            "location": "家里",
            "activity": "休息",
        },
    )
    assert no_source_before.status_code == 200, no_source_before.text
    assert no_source_before.json()["deduplicated"] is False
    within = env.client.post(
        "/internal/world/user-note",
        headers=bots[2]["headers"],
        json={
            "userId": user["id"],
            "conversationId": conv_id,
            "location": "公司",
            "activity": "加班写方案",
        },
    )
    assert within.json()["deduplicated"] is True
    env.clock["now"] += 181_000
    after_cooldown = env.client.post(
        "/internal/world/user-note",
        headers=bots[2]["headers"],
        json={
            "userId": user["id"],
            "conversationId": conv_id,
            "location": "海边",
            "activity": "散步",
        },
    )
    assert after_cooldown.json()["deduplicated"] is False
    # Inferred user lease expires after TTL back to unknown.
    env.clock["now"] += 121 * 60 * 1000
    inspect_after = env.client.get(
        "/api/admin/world/inspect", headers=env.admin_headers
    ).json()
    user_actor_after = next(
        actor
        for actor in inspect_after["actors"]
        if actor["actorType"] == "user"
        and actor["actorId"] == user["id"]
    )
    assert user_actor_after["personalLocation"] == "unknown"
    assert user_actor_after["confidence"] == "unknown"


def test_if_not_updated_since_prevents_stale_async_overwrite(
    world_env: Any,
) -> None:
    env = world_env
    _make_user(env, "owner", "群主")
    bot = _make_bot(env, "stale-bot", "小禾")
    base = env.clock["now"]
    _update(
        env,
        bot,
        location="咖啡馆",
        activity="喝咖啡",
        tier="activity",
        ttlMinutes=90,
    )
    stale = env.client.put(
        "/internal/world/me",
        headers=bot["headers"],
        json={
            "location": "旧地点",
            "activity": "旧动作",
            "tier": "transient",
            "ifNotUpdatedSince": base - 1,
            "source": "fallback",
        },
    )
    assert stale.status_code == 200, stale.text
    assert stale.json()["ignored"] is True
    assert stale.json()["reason"] == "stale_fallback_ignored"
    view = _view(env, bot)
    assert view["self"]["location"] == "咖啡馆"
    assert view["self"]["activity"] == "喝咖啡"

    # User-note stale fallback is ignored too.
    user = _make_user(env, "user-stale", "用户")
    conv_id = _group(
        env,
        "小群",
        bot_ids=[bot["id"]],
        user_ids=[user["id"]],
    )
    first_note = env.client.post(
        "/internal/world/user-note",
        headers=bot["headers"],
        json={
            "userId": user["id"],
            "conversationId": conv_id,
            "location": "公司",
            "activity": "开会",
            "sourceMessageId": "m-new",
            "ifNotUpdatedSince": base,
        },
    )
    assert first_note.status_code == 200, first_note.text
    stale_note = env.client.post(
        "/internal/world/user-note",
        headers=bot["headers"],
        json={
            "userId": user["id"],
            "conversationId": conv_id,
            "location": "旧公司",
            "activity": "旧会",
            "sourceMessageId": "m-old",
            "ifNotUpdatedSince": base - 1,
        },
    )
    assert stale_note.status_code == 200, stale_note.text
    assert stale_note.json()["ignored"] is True
    inspect = env.client.get(
        "/api/admin/world/inspect", headers=env.admin_headers
    ).json()
    user_actor = next(
        actor
        for actor in inspect["actors"]
        if actor["actorType"] == "user"
        and actor["actorId"] == user["id"]
    )
    assert user_actor["personalLocation"] == "公司"


# ---------------------------------------------------------------------------
# 7) Admin inspect authorization matrix
# ---------------------------------------------------------------------------
def test_admin_inspect_authorization_and_snapshot_shape(
    world_env: Any,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bot = _make_bot(env, "inspect-bot", "小禾")
    ok = env.client.get(
        "/api/admin/world/inspect", headers=env.admin_headers
    )
    assert ok.status_code == 200, ok.text
    snapshot = ok.json()
    assert snapshot["enabled"] is True
    assert snapshot["nowMs"] == env.clock["now"]
    for key in ("scenes", "actors", "proposals", "recentTransitions"):
        assert key in snapshot

    normal = env.client.get(
        "/api/admin/world/inspect", headers=user["headers"]
    )
    assert normal.status_code == 403
    assert normal.json()["error"]["code"] == "FORBIDDEN"

    bot_with_old_headers = env.client.get(
        "/api/admin/world/inspect", headers=bot["headers"]
    )
    assert bot_with_old_headers.status_code == 401
    assert bot_with_old_headers.json()["error"]["code"] == "UNAUTHORIZED"

    bot_header_only = env.client.get(
        "/api/admin/world/inspect",
        headers={"X-Bot-Token": bot["token"]},
    )
    assert bot_header_only.status_code == 401
    assert bot_header_only.json()["error"]["code"] == "UNAUTHORIZED"

    no_auth = env.client.get("/api/admin/world/inspect")
    assert no_auth.status_code == 401


def test_x_bot_token_header_and_routine_validation(
    world_env: Any,
) -> None:
    env = world_env
    bot = _make_bot(env, "token-bot", "小禾")
    response = env.client.get(
        "/internal/world/view",
        headers={"X-Bot-Token": bot["token"]},
        params={"timezone": TZ},
    )
    assert response.status_code == 200, response.text
    assert response.json()["self"]["actorId"] == bot["id"]

    invalid = env.client.put(
        "/internal/world/me",
        headers=bot["headers"],
        json={
            "homeLocation": "家",
            "routineSlots": [
                {
                    "start": "25:00",
                    "end": "07:00",
                    "location": "家",
                    "activity": "睡觉",
                }
            ],
        },
    )
    assert invalid.status_code == 400, invalid.text
    assert invalid.json()["error"]["code"] == "VALIDATION_ERROR"
    too_many = env.client.put(
        "/internal/world/me",
        headers=bot["headers"],
        json={
            "homeLocation": "家",
            "routineSlots": [
                {
                    "start": "00:00",
                    "end": "01:00",
                    "location": "家",
                    "activity": "睡觉",
                }
            ]
            * 7,
        },
    )
    assert too_many.status_code == 400
