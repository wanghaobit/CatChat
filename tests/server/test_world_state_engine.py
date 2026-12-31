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
        # Compatible activity/location still joins the existing scene while
        # the scene's original wording remains locked.
        location="城东",
        activity="吃火锅",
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
    monkeypatch: pytest.MonkeyPatch,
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
    captured_sends: list[tuple[str, dict[str, Any]]] = []
    original_send = env.app.state.hub.send_to_bot

    async def _spy_send(bot_id: str, payload: dict[str, Any]) -> None:
        captured_sends.append((str(bot_id), dict(payload)))
        await original_send(bot_id, payload)

    monkeypatch.setattr(
        env.app.state.hub, "send_to_bot", _spy_send
    )
    # Accepting group 2 causes A to gracefully leave group 1 with silent notice.
    with _ws_bot(env.client, bot_b) as ws_b:
        _ws_auth(ws_b, bot_b)
        captured_sends.clear()
        accepted2 = _respond(env, bot_a, p2["proposal"]["id"], "accept")
        assert "events" not in accepted2
        leave_events = [
            payload
            for recipient, payload in captured_sends
            if recipient == bot_b["id"]
            and payload.get("type") == "world.scene.updated"
            and payload.get("actorId") == bot_a["id"]
        ]
        assert leave_events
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
    # A proposer must never see their own initiated proposal as a pending invite.
    assert pending == []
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


# ---------------------------------------------------------------------------
# Stage 3 deep-correction round 1: dual scenes, transient layer, ordering,
# coalescing precision, late invitees, user-note ordering, and REST boundary.
# ---------------------------------------------------------------------------
def test_dual_physical_virtual_scenes_coexist_and_virtual_fog(
    world_env: Any,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bot_a = _make_bot(env, "dual-a", "苏禾")
    bot_b = _make_bot(env, "dual-b", "南枝")
    bot_c = _make_bot(env, "dual-c", "程飒")
    conv_id = _group(
        env,
        "双场景群",
        bot_ids=[bot_a["id"], bot_b["id"], bot_c["id"]],
        user_ids=[user["id"]],
        owner_headers=user["headers"],
    )
    _update(
        env,
        bot_c,
        location="程飒的家",
        activity="整理房间",
        tier="stable",
        ttlMinutes=240,
        homeLocation="程飒的家",
        homeActivity="整理房间",
    )

    cafe = _propose(
        env,
        bot_a,
        conv_id,
        targets=[{"actorType": "bot", "actorId": "dual-b"}],
        location="街角咖啡馆",
        activity="喝咖啡",
        trigger="cafe-1",
    )
    cafe_accept = _respond(env, bot_b, cafe["proposal"]["id"], "accept")
    cafe_scene_id = cafe_accept["scene"]["id"]
    virtual = _propose(
        env,
        bot_a,
        conv_id,
        targets=[
            {"actorType": "bot", "actorId": "dual-b"},
            {"actorType": "bot", "actorId": "dual-c"},
        ],
        location="线上语音房",
        activity="连麦开黑",
        mode="virtual",
        trigger="virtual-1",
    )
    virtual_b_accept = _respond(
        env, bot_b, virtual["proposal"]["id"], "accept"
    )
    virtual_scene_id = virtual_b_accept["scene"]["id"]
    # C was not at the physical café; C sees the still-pending virtual invite.
    view_c_pending = _view(env, bot_c)
    assert view_c_pending["pendingProposals"]
    assert view_c_pending["pendingProposals"][0]["id"] == (
        virtual["proposal"]["id"]
    )
    _respond(env, bot_c, virtual["proposal"]["id"], "accept")

    view_a = _view(env, bot_a)
    assert view_a["physicalScene"] is not None
    assert view_a["physicalScene"]["id"] == cafe_scene_id
    assert view_a["physicalScene"]["location"] == "街角咖啡馆"
    assert view_a["physicalScene"]["activity"] == "喝咖啡"
    assert view_a["virtualScene"] is not None
    assert view_a["virtualScene"]["id"] == virtual_scene_id
    assert view_a["virtualScene"]["location"] == "线上语音房"
    assert view_a["virtualScene"]["activity"] == "连麦开黑"
    assert view_a["scene"]["id"] == view_a["physicalScene"]["id"]
    assert {
        item["actorId"] for item in view_a["physicalScene"]["companions"]
    } == {bot_b["id"]}
    assert {
        item["actorId"] for item in view_a["virtualScene"]["companions"]
    } == {bot_b["id"], bot_c["id"]}
    assert view_a["self"]["location"] == "街角咖啡馆"

    view_c = _view(env, bot_c)
    assert view_c["physicalScene"] is None
    assert view_c["virtualScene"] is not None
    assert view_c["virtualScene"]["id"] == virtual_scene_id
    assert view_c["scene"]["id"] == view_c["virtualScene"]["id"]
    assert {
        item["actorId"] for item in view_c["virtualScene"]["companions"]
    } == {bot_a["id"], bot_b["id"]}
    assert view_c["self"]["location"] == "程飒的家"
    assert view_c["self"]["personalLocation"] == "程飒的家"
    fog_text = json.dumps(view_c, ensure_ascii=False)
    assert "街角咖啡馆" not in fog_text
    assert "喝咖啡" not in fog_text

    # Hanging up the virtual link touches only virtual_scene_id; the offline
    # café co-presence stays intact.
    left = _update(
        env,
        bot_a,
        leave_scene=True,
        leave_mode="virtual",
    )
    assert left.get("ignored") is False
    assert left["virtualScene"] is None
    assert left["physicalScene"] is not None
    assert left["physicalScene"]["location"] == "街角咖啡馆"
    assert left["scene"]["id"] == cafe_scene_id
    assert left["leftVirtualSceneId"] == virtual_scene_id
    assert left["leftPhysicalSceneId"] is None
    view_b = _view(env, bot_b)
    assert view_b["physicalScene"]["id"] == cafe_scene_id
    assert view_b["virtualScene"]["id"] == virtual_scene_id
    assert {
        item["actorId"] for item in view_b["virtualScene"]["companions"]
    } == {bot_c["id"]}
    view_c_after = _view(env, bot_c)
    assert view_c_after["physicalScene"] is None
    assert view_c_after["virtualScene"] is not None
    assert "街角咖啡馆" not in json.dumps(view_c_after, ensure_ascii=False)

    inspect = env.client.get(
        "/api/admin/world/inspect", headers=env.admin_headers
    ).json()
    actor_a = next(
        actor
        for actor in inspect["actors"]
        if actor["actorId"] == bot_a["id"]
    )
    actor_b = next(
        actor
        for actor in inspect["actors"]
        if actor["actorId"] == bot_b["id"]
    )
    assert actor_a["physicalSceneId"] == cafe_scene_id
    assert actor_a["virtualSceneId"] is None
    assert actor_b["physicalSceneId"] == cafe_scene_id
    assert actor_b["virtualSceneId"] == virtual_scene_id


def test_transient_layer_does_not_mutate_lower_state_or_revive_expired_dinner(
    world_env: Any,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bot_a = _make_bot(env, "trans-a", "苏禾")
    bot_b = _make_bot(env, "trans-b", "南枝")
    conv_id = _group(
        env,
        "火锅群",
        bot_ids=[bot_a["id"], bot_b["id"]],
        user_ids=[user["id"]],
        owner_headers=user["headers"],
    )
    base = env.clock["now"]
    _update(
        env,
        bot_a,
        location="公司工位",
        activity="写代码",
        tier="activity",
        ttlMinutes=60,
        homeLocation="城南老小区单间",
        homeActivity="宅家休息",
    )
    dinner = _propose(
        env,
        bot_a,
        conv_id,
        targets=[{"actorType": "bot", "actorId": "trans-b"}],
        location="城西火锅店",
        activity="吃火锅",
        trigger="hotpot-1",
        ttl=90,
    )
    dinner_accept = _respond(
        env, bot_b, dinner["proposal"]["id"], "accept"
    )
    scene_id = dinner_accept["scene"]["id"]

    # Transient action on top of the active physical dinner scene.
    transient = _update(
        env,
        bot_a,
        location="走廊",
        activity="接电话",
        tier="transient",
        ttlMinutes=15,
    )
    assert transient["self"]["location"] == "走廊"
    assert transient["self"]["activity"] == "接电话"
    assert transient["self"]["tier"] == "transient"
    assert transient["self"]["personalLocation"] == "公司工位"
    assert transient["self"]["personalActivity"] == "写代码"
    assert transient["physicalScene"]["id"] == scene_id
    assert transient["physicalScene"]["location"] == "城西火锅店"
    assert transient["scene"]["id"] == scene_id

    inspect_during = env.client.get(
        "/api/admin/world/inspect", headers=env.admin_headers
    ).json()
    actor_a = next(
        actor
        for actor in inspect_during["actors"]
        if actor["actorId"] == bot_a["id"]
    )
    assert actor_a["personalLocation"] == "公司工位"
    assert actor_a["personalActivity"] == "写代码"
    assert actor_a["tier"] == "activity"
    assert actor_a["confidence"] == "authoritative"
    assert actor_a["expiresAt"] == base + 60 * 60 * 1000
    assert actor_a["transientLocation"] == "走廊"
    assert actor_a["transientActivity"] == "接电话"
    assert actor_a["transientExpiresAt"] == base + 15 * 60 * 1000

    # Transient expires while dinner is still active -> dinner naturally resumes.
    env.clock["now"] = base + 20 * 60 * 1000
    resumed = _view(env, bot_a)
    assert resumed["self"]["location"] == "城西火锅店"
    assert resumed["self"]["activity"] == "吃火锅"
    assert resumed["self"]["tier"] == "activity"
    assert resumed["self"]["personalLocation"] == "公司工位"
    assert resumed["physicalScene"]["id"] == scene_id
    assert resumed["scene"]["id"] == scene_id

    # Near dinner expiry start a second transient; both dinner (90m) and
    # transient expire together -> fall back to routine/home, never revive dinner.
    env.clock["now"] = base + 80 * 60 * 1000
    _update(
        env,
        bot_a,
        location="门口",
        activity="接电话",
        tier="transient",
        ttlMinutes=20,
    )
    view_both = _view(env, bot_a)
    assert view_both["self"]["location"] == "门口"
    assert view_both["physicalScene"]["id"] == scene_id

    env.clock["now"] = base + 105 * 60 * 1000
    fallen = _view(env, bot_a)
    assert fallen["physicalScene"] is None
    assert fallen["virtualScene"] is None
    assert fallen["scene"] is None
    assert fallen["self"]["location"] == "城南老小区单间"
    assert fallen["self"]["activity"] == "宅家休息"
    assert fallen["self"]["tier"] != "transient"
    inspect_after = env.client.get(
        "/api/admin/world/inspect", headers=env.admin_headers
    ).json()
    actor_after = next(
        actor
        for actor in inspect_after["actors"]
        if actor["actorId"] == bot_a["id"]
    )
    assert actor_after["physicalSceneId"] is None
    assert actor_after["transientLocation"] is None
    assert actor_after["transientActivity"] is None
    assert actor_after["transientExpiresAt"] is None


def test_old_invite_late_accept_never_pulls_proposer_from_new_scene(
    world_env: Any,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bot_a = _make_bot(env, "old-a", "苏禾")
    bot_b = _make_bot(env, "old-b", "南枝")
    bot_c = _make_bot(env, "old-c", "程飒")
    conv_id = _group(
        env,
        "约饭群",
        bot_ids=[bot_a["id"], bot_b["id"], bot_c["id"]],
        user_ids=[user["id"]],
        owner_headers=user["headers"],
    )
    env.clock["now"] = _ms(2026, 1, 1, 18, 0)
    dinner = _propose(
        env,
        bot_a,
        conv_id,
        targets=[{"actorType": "bot", "actorId": "old-b"}],
        location="老饭馆",
        activity="吃晚饭",
        trigger="dinner-old",
        ttl=90,
    )
    dinner_id = dinner["proposal"]["id"]

    env.clock["now"] = _ms(2026, 1, 1, 18, 5)
    movie = _propose(
        env,
        bot_a,
        conv_id,
        targets=[{"actorType": "bot", "actorId": "old-c"}],
        location="电影院",
        activity="看电影",
        trigger="movie-new",
        ttl=90,
    )
    assert movie["proposal"]["status"] == "proposed"
    movie_accept = _respond(
        env, bot_c, movie["proposal"]["id"], "accept"
    )
    movie_scene_id = movie_accept["scene"]["id"]
    assert movie_accept["scene"]["location"] == "电影院"

    inspect_old = env.client.get(
        "/api/admin/world/inspect", headers=env.admin_headers
    ).json()
    old_proposal = next(
        p for p in inspect_old["proposals"] if p["id"] == dinner_id
    )
    assert old_proposal["status"] == "cancelled"
    assert all(
        scene.get("location") != "老饭馆"
        for scene in inspect_old["scenes"]
    )

    env.clock["now"] = _ms(2026, 1, 1, 18, 10)
    late = _respond(env, bot_b, dinner_id, "accept")
    assert late["ok"] is True
    assert late.get("ignored") is True
    assert late.get("reason") == "proposal_cancelled"
    assert late["scene"] is None
    view_a = _view(env, bot_a)
    assert view_a["physicalScene"]["id"] == movie_scene_id
    assert view_a["physicalScene"]["location"] == "电影院"
    assert view_a["self"]["location"] == "电影院"

    # Force the old proposal back to proposed (simulating stale legacy data)
    # and verify the _commit_proposal_tx stale-proposer safeguard as well.
    with env.app.state.db._db_lock:
        conn = env.app.state.db.conn
        with conn:
            conn.execute(
                "UPDATE world_proposals SET status = 'proposed', "
                "resolved_at = NULL WHERE id = ?",
                (dinner_id,),
            )
    env.clock["now"] = _ms(2026, 1, 1, 18, 11)
    safeguarded = _respond(env, bot_b, dinner_id, "accept")
    assert safeguarded["ok"] is True
    assert safeguarded["scene"] is None
    assert safeguarded["proposal"]["status"] in {"cancelled", "expired"}
    view_a = _view(env, bot_a)
    assert view_a["physicalScene"]["id"] == movie_scene_id
    assert view_a["physicalScene"]["location"] == "电影院"
    view_b = _view(env, bot_b)
    assert view_b["physicalScene"] is None

    # Submitting a new same-mode activity withdraws old accept records from
    # other yet-uncommitted proposals of that mode.
    env.clock["now"] = _ms(2026, 1, 1, 18, 15)
    badminton = _propose(
        env,
        bot_c,
        conv_id,
        targets=[
            {"actorType": "bot", "actorId": "old-a"},
            {"actorType": "bot", "actorId": "old-b"},
        ],
        location="体育馆",
        activity="打羽毛球",
        trigger="badminton-all",
        join_policy="all_required",
    )
    badminton_id = badminton["proposal"]["id"]
    _respond(env, bot_a, badminton_id, "accept")
    inspect_before = env.client.get(
        "/api/admin/world/inspect", headers=env.admin_headers
    ).json()
    before_row = next(
        p for p in inspect_before["proposals"] if p["id"] == badminton_id
    )
    assert before_row["responses"].get(f"bot:{bot_a['id']}", {}).get(
        "decision"
    ) == "accept"
    env.clock["now"] = _ms(2026, 1, 1, 18, 16)
    _propose(
        env,
        bot_a,
        conv_id,
        targets=[{"actorType": "bot", "actorId": "old-b"}],
        location="咖啡馆",
        activity="喝咖啡",
        trigger="coffee-new",
        ttl=90,
    )
    inspect_after = env.client.get(
        "/api/admin/world/inspect", headers=env.admin_headers
    ).json()
    after_row = next(
        p for p in inspect_after["proposals"] if p["id"] == badminton_id
    )
    assert f"bot:{bot_a['id']}" not in after_row["responses"]
    assert after_row["status"] == "proposed"


def test_committed_partial_proposal_visible_to_unresponded_late_invitee(
    world_env: Any,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bot_a = _make_bot(env, "late-a", "甲")
    bot_b = _make_bot(env, "late-b", "乙")
    bot_c = _make_bot(env, "late-c", "丙")
    conv_id = _group(
        env,
        "晚到群",
        bot_ids=[bot_a["id"], bot_b["id"], bot_c["id"]],
        user_ids=[user["id"]],
        owner_headers=user["headers"],
    )
    proposed = _propose(
        env,
        bot_a,
        conv_id,
        targets=[
            {"actorType": "bot", "actorId": "late-b"},
            {"actorType": "bot", "actorId": "late-c"},
        ],
        location="城市公园",
        activity="散步",
        trigger="park-late",
        join_policy="partial_ok",
    )
    pid = proposed["proposal"]["id"]
    accepted = _respond(env, bot_b, pid, "accept")
    assert accepted["proposal"]["status"] == "committed"
    scene_id = accepted["scene"]["id"]

    # Proposer never appears in their own "awaiting my response" list.
    view_a = _view(env, bot_a)
    assert all(item["id"] != pid for item in view_a["pendingProposals"])

    # C is an unresponded target; committed+active proposal still shows pending.
    view_c = _view(env, bot_c)
    pending_c = [
        item for item in view_c["pendingProposals"] if item["id"] == pid
    ]
    assert len(pending_c) == 1
    assert pending_c[0]["myStatus"] == "pending"
    assert pending_c[0]["status"] == "committed"
    assert "甲" in pending_c[0]["acceptedNames"]
    assert "乙" in pending_c[0]["acceptedNames"]
    assert view_c["physicalScene"] is None

    late = _respond(env, bot_c, pid, "accept")
    assert late["scene"]["id"] == scene_id
    view_c_after = _view(env, bot_c)
    assert view_c_after["physicalScene"]["id"] == scene_id
    assert {
        item["actorId"]
        for item in view_c_after["physicalScene"]["companions"]
    } == {bot_a["id"], bot_b["id"]}
    assert all(item["id"] != pid for item in view_c_after["pendingProposals"])


def test_coalescing_requires_consistent_activity_and_location(
    world_env: Any,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bots = [
        _make_bot(env, f"merge-{idx}", name)
        for idx, name in enumerate(["甲", "乙", "丙", "丁"])
    ]
    conv_id = _group(
        env,
        "归并防误并群",
        bot_ids=[b["id"] for b in bots],
        user_ids=[user["id"]],
        owner_headers=user["headers"],
    )
    bot_a, bot_b, bot_c, bot_d = bots

    # Same trigger alternatives: coffee vs hotpot must not merge.
    p1 = _propose(
        env,
        bot_a,
        conv_id,
        targets=[{"actorType": "bot", "actorId": "merge-1"}],
        location="咖啡店",
        activity="喝咖啡",
        trigger="same-trigger-alt",
    )
    p2 = _propose(
        env,
        bot_b,
        conv_id,
        targets=[{"actorType": "bot", "actorId": "merge-0"}],
        location="咖啡店",
        activity="吃火锅",
        trigger="same-trigger-alt",
    )
    assert p1["coalesced"] is False
    assert p2["coalesced"] is False
    assert p1["proposal"]["id"] != p2["proposal"]["id"]

    # Same location, different activity (movie vs shoe shopping) no merge.
    p3 = _propose(
        env,
        bot_c,
        conv_id,
        targets=[{"actorType": "bot", "actorId": "merge-3"}],
        location="商场",
        activity="看电影",
        trigger="mall-movie",
    )
    p4 = _propose(
        env,
        bot_d,
        conv_id,
        targets=[{"actorType": "bot", "actorId": "merge-2"}],
        location="商场",
        activity="买鞋",
        trigger="mall-shoes",
    )
    assert p3["coalesced"] is False
    assert p4["coalesced"] is False
    assert p3["proposal"]["id"] != p4["proposal"]["id"]

    # Same activity, conflicting districts (west vs east hotpot) no merge.
    west = _propose(
        env,
        bot_a,
        conv_id,
        targets=[{"actorType": "bot", "actorId": "merge-1"}],
        location="城西火锅店",
        activity="吃火锅",
        trigger="hotpot-west",
    )
    east = _propose(
        env,
        bot_b,
        conv_id,
        targets=[{"actorType": "bot", "actorId": "merge-0"}],
        location="城东火锅店",
        activity="吃火锅",
        trigger="hotpot-east",
    )
    assert west["coalesced"] is False
    assert east["coalesced"] is False
    assert west["proposal"]["id"] != east["proposal"]["id"]

    # Three bots responding with the same explicit activity/location still
    # coalesce cleanly into one proposal and one scene.
    positive_conv = _group(
        env,
        "归并正向群",
        bot_ids=[b["id"] for b in bots],
        user_ids=[user["id"]],
        owner_headers=user["headers"],
    )
    first = _propose(
        env,
        bot_a,
        positive_conv,
        targets=[
            {"actorType": "bot", "actorId": "merge-1"},
            {"actorType": "bot", "actorId": "merge-2"},
        ],
        location="城西火锅店",
        activity="吃火锅",
        trigger="hotpot-positive",
        ttl=90,
    )
    assert first["coalesced"] is False
    second = _propose(
        env,
        bot_b,
        positive_conv,
        targets=[
            {"actorType": "bot", "actorId": "merge-0"},
            {"actorType": "bot", "actorId": "merge-2"},
        ],
        location="城西火锅店",
        activity="吃火锅",
        trigger="hotpot-positive",
        ttl=90,
    )
    assert second["coalesced"] is True
    assert second["proposal"]["id"] == first["proposal"]["id"]
    assert second["scene"] is not None
    third = _propose(
        env,
        bot_c,
        positive_conv,
        targets=[
            {"actorType": "bot", "actorId": "merge-0"},
            {"actorType": "bot", "actorId": "merge-1"},
        ],
        location="城西火锅店",
        activity="吃火锅",
        trigger="hotpot-positive",
        ttl=90,
    )
    assert third["coalesced"] is True
    assert third["joinedExistingScene"] is True
    assert third["scene"]["id"] == second["scene"]["id"]
    assert third["scene"]["location"] == "城西火锅店"
    assert third["scene"]["activity"] == "吃火锅"
    snapshot = env.client.get(
        "/api/admin/world/inspect", headers=env.admin_headers
    ).json()
    matching_scenes = [
        scene
        for scene in snapshot["scenes"]
        if scene["location"] == "城西火锅店"
        and scene["activity"] == "吃火锅"
    ]
    assert len(matching_scenes) == 1
    assert len(matching_scenes[0]["members"]) == 3


def test_user_note_ordering_and_fast_change_bypasses_cooldown(
    world_env: Any,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bot = _make_bot(env, "note-order", "小禾")
    conv_id = _group(
        env,
        "近况排序群",
        bot_ids=[bot["id"]],
        user_ids=[user["id"]],
        owner_headers=user["headers"],
    )
    msg1 = env.client.post(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        json={
            "type": "text",
            "text": "我在公司加班",
            "clientNonce": "note-order-a",
        },
    )
    assert msg1.status_code == 201, msg1.text
    msg2 = env.client.post(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        json={
            "type": "text",
            "text": "我刚下楼出门了",
            "clientNonce": "note-order-b",
        },
    )
    assert msg2.status_code == 201, msg2.text
    msg_a_id = str(msg1.json()["message"]["id"])
    msg_b_id = str(msg2.json()["message"]["id"])
    with env.app.state.db._db_lock:
        conn = env.app.state.db.conn
        with conn:
            conn.execute(
                "UPDATE messages SET created_at = ? WHERE id = ?",
                (5000, msg_a_id),
            )
            conn.execute(
                "UPDATE messages SET created_at = ? WHERE id = ?",
                (6000, msg_b_id),
            )

    def note(source_id: str, location: str, activity: str) -> dict[str, Any]:
        response = env.client.post(
            "/internal/world/user-note",
            headers=bot["headers"],
            json={
                "userId": user["id"],
                "conversationId": conv_id,
                "location": location,
                "activity": activity,
                "ttlMinutes": 120,
                "sourceMessageId": source_id,
                "timezone": TZ,
            },
        )
        assert response.status_code == 200, response.text
        return response.json()

    first = note(msg_a_id, "公司", "加班写方案")
    assert first["deduplicated"] is False
    # Newer message B arrives within the 180s cooldown window: must update now.
    second = note(msg_b_id, "楼下", "刚下楼出门了")
    assert second["deduplicated"] is False
    inspect = env.client.get(
        "/api/admin/world/inspect", headers=env.admin_headers
    ).json()
    actor_before = next(
        actor
        for actor in inspect["actors"]
        if actor["actorType"] == "user"
        and actor["actorId"] == user["id"]
    )
    assert actor_before["personalLocation"] == "楼下"
    assert actor_before["personalActivity"] == "刚下楼出门了"
    assert actor_before["sourceConversationId"] == conv_id
    assert actor_before["lastSourceMessageTs"] == 6000
    assert actor_before["lastSourceMessageId"] == msg_b_id

    # Late older message A (5000 < 6000) is ignored and never rolls state back.
    late = note(msg_a_id, "公司", "加班写方案")
    assert late == {
        "ok": True,
        "deduplicated": True,
        "reason": "older_source_message",
    }
    inspect_after = env.client.get(
        "/api/admin/world/inspect", headers=env.admin_headers
    ).json()
    actor_after = next(
        actor
        for actor in inspect_after["actors"]
        if actor["actorType"] == "user"
        and actor["actorId"] == user["id"]
    )
    assert actor_after["personalLocation"] == "楼下"
    assert actor_after["personalActivity"] == "刚下楼出门了"
    assert actor_after["lastSourceMessageId"] == msg_b_id
    assert actor_after["lastSourceMessageTs"] == 6000

    # Optional explicit sourceMessageTs works when messageId is not in messages.
    explicit = env.client.post(
        "/internal/world/user-note",
        headers=bot["headers"],
        json={
            "userId": user["id"],
            "conversationId": conv_id,
            "location": "咖啡馆",
            "activity": "见朋友",
            "sourceMessageId": "external-msg-c",
            "sourceMessageTs": 7000,
            "timezone": TZ,
        },
    )
    assert explicit.status_code == 200, explicit.text
    assert explicit.json()["deduplicated"] is False
    older_explicit = env.client.post(
        "/internal/world/user-note",
        headers=bot["headers"],
        json={
            "userId": user["id"],
            "conversationId": conv_id,
            "location": "旧地点",
            "activity": "旧动作",
            "sourceMessageId": "external-msg-b",
            "sourceMessageTs": 6500,
            "timezone": TZ,
        },
    )
    assert older_explicit.status_code == 200
    assert older_explicit.json()["reason"] == "older_source_message"


def test_rest_responses_strip_events_and_dispatch_ws_via_hub(
    world_env: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = world_env
    user = _make_user(env, "owner", "群主")
    bot_a = _make_bot(env, "rest-a", "苏禾")
    bot_b = _make_bot(env, "rest-b", "南枝")
    conv_id = _group(
        env,
        "REST边界群",
        bot_ids=[bot_a["id"], bot_b["id"]],
        user_ids=[user["id"]],
        owner_headers=user["headers"],
    )
    captured: list[tuple[str, dict[str, Any]]] = []

    async def _spy_send(bot_id: str, payload: dict[str, Any]) -> None:
        captured.append((str(bot_id), dict(payload)))

    monkeypatch.setattr(env.app.state.hub, "send_to_bot", _spy_send)

    proposal_response = env.client.post(
        "/internal/world/proposals",
        headers=bot_a["headers"],
        json={
            "conversationId": conv_id,
            "triggerMessageId": "rest-msg-1",
            "targets": [{"actorType": "bot", "actorId": "rest-b"}],
            "mode": "physical",
            "location": "街边小店",
            "activity": "喝咖啡",
            "ttlMinutes": 90,
            "joinPolicy": "partial_ok",
            "timezone": TZ,
        },
    )
    assert proposal_response.status_code == 200, proposal_response.text
    proposal_body = proposal_response.json()
    assert "events" not in proposal_body
    pid = proposal_body["proposal"]["id"]
    received = [
        (recipient, payload)
        for recipient, payload in captured
        if recipient == bot_b["id"]
        and payload.get("type") == "world.proposal.received"
    ]
    assert received
    assert "botIds" not in received[0][1]
    assert received[0][1]["proposalId"] == pid

    captured.clear()
    respond_response = env.client.post(
        f"/internal/world/proposals/{pid}/respond",
        headers=bot_b["headers"],
        json={"decision": "accept", "timezone": TZ},
    )
    assert respond_response.status_code == 200, respond_response.text
    respond_body = respond_response.json()
    assert "events" not in respond_body
    assert respond_body["scene"] is not None
    scene_id = respond_body["scene"]["id"]
    scene_events = [
        (recipient, payload)
        for recipient, payload in captured
        if payload.get("type") == "world.scene.updated"
        and payload.get("sceneId") == scene_id
    ]
    assert {recipient for recipient, _ in scene_events} == {
        bot_a["id"],
        bot_b["id"],
    }
    assert all("botIds" not in payload for _, payload in scene_events)

    captured.clear()
    leave_response = env.client.put(
        "/internal/world/me",
        headers=bot_a["headers"],
        json={
            "location": "回家",
            "activity": "休息",
            "tier": "stable",
            "ttlMinutes": 120,
            "timezone": TZ,
        },
    )
    assert leave_response.status_code == 200, leave_response.text
    leave_body = leave_response.json()
    assert "events" not in leave_body
    assert leave_body["leftSceneId"] == scene_id
    leave_events = [
        (recipient, payload)
        for recipient, payload in captured
        if payload.get("type") == "world.scene.updated"
        and payload.get("sceneId") == scene_id
        and payload.get("actorId") == bot_a["id"]
    ]
    assert leave_events
    assert leave_events[0][0] == bot_b["id"]
    assert "先离开" in leave_events[0][1]["message"]


def test_world_actor_schema_migration_backfills_dual_pointers(
    tmp_path: Path,
) -> None:
    import sqlite3

    from chat_server.db import ChatDatabase

    data_dir = tmp_path / "legacy-world-data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "chat.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(
            """
            CREATE TABLE world_scenes (
                id TEXT PRIMARY KEY,
                mode TEXT NOT NULL DEFAULT 'physical',
                location TEXT NOT NULL,
                activity TEXT NOT NULL,
                tier TEXT NOT NULL DEFAULT 'activity',
                status TEXT NOT NULL DEFAULT 'active',
                conversation_id TEXT,
                trigger_message_id TEXT,
                created_by_type TEXT NOT NULL DEFAULT 'system',
                created_by_id TEXT NOT NULL DEFAULT 'system',
                version INTEGER NOT NULL DEFAULT 1,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                expires_at INTEGER
            );
            CREATE TABLE world_actors (
                actor_type TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                scene_id TEXT,
                personal_location TEXT NOT NULL DEFAULT 'unknown',
                personal_activity TEXT NOT NULL DEFAULT 'unknown',
                tier TEXT NOT NULL DEFAULT 'unknown',
                confidence TEXT NOT NULL DEFAULT 'unknown',
                home_location TEXT NOT NULL DEFAULT '',
                home_activity TEXT NOT NULL DEFAULT '',
                routine_json TEXT NOT NULL DEFAULT '[]',
                prev_stable_location TEXT,
                prev_stable_activity TEXT,
                last_transition_note TEXT NOT NULL DEFAULT '',
                last_source_message_id TEXT,
                updated_at INTEGER NOT NULL,
                expires_at INTEGER,
                PRIMARY KEY (actor_type, actor_id)
            );
            INSERT INTO world_scenes(
                id, mode, location, activity, tier, status,
                created_by_type, created_by_id, created_at, updated_at
            ) VALUES
                ('scene-physical', 'physical', '咖啡馆', '喝咖啡',
                 'activity', 'active', 'bot', 'b1', 1, 1),
                ('scene-virtual', 'virtual', '线上语音房', '开黑',
                 'activity', 'active', 'bot', 'b2', 1, 1);
            INSERT INTO world_actors(
                actor_type, actor_id, scene_id, personal_location,
                personal_activity, tier, confidence, updated_at
            ) VALUES
                ('bot', 'b1', 'scene-physical', '未知旧位置',
                 '未知旧动作', 'activity', 'authoritative', 1),
                ('bot', 'b2', 'scene-virtual', '自己的家',
                 '休息', 'stable', 'authoritative', 1);
            """
        )
        conn.commit()
    finally:
        conn.close()
    config = ServerConfig(
        data_dir=data_dir,
        jwt_secret="migration-test-secret-key-at-least-32-chars",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=True,
    )
    db = ChatDatabase(config)
    try:
        columns = {
            str(row["name"])
            for row in db.conn.execute(
                "PRAGMA table_info(world_actors)"
            ).fetchall()
        }
        for column in (
            "physical_scene_id",
            "virtual_scene_id",
            "transient_location",
            "transient_activity",
            "transient_expires_at",
            "source_conversation_id",
            "last_source_message_ts",
        ):
            assert column in columns
        indexes = {
            str(row["name"])
            for row in db.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }
        assert "idx_world_actors_physical_scene" in indexes
        assert "idx_world_actors_virtual_scene" in indexes
        rows = {
            str(row["actor_id"]): dict(row)
            for row in db.conn.execute(
                "SELECT * FROM world_actors"
            ).fetchall()
        }
        assert rows["b1"]["physical_scene_id"] == "scene-physical"
        assert rows["b1"]["virtual_scene_id"] is None
        assert rows["b1"]["scene_id"] == "scene-physical"
        assert rows["b2"]["virtual_scene_id"] == "scene-virtual"
        assert rows["b2"]["physical_scene_id"] is None
        assert rows["b2"]["scene_id"] == "scene-virtual"
    finally:
        db.close()
