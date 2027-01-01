from __future__ import annotations

import asyncio
import json
import os
import socket
import time
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from agent_runtime.actor import BotActor
from agent_runtime.channels.base import CHANNEL_GROUP
from agent_runtime.channels.catchat_adapter import CatChatAdapter
from agent_runtime.config import (
    BotConfig,
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    SkillsPolicyConfig,
)
from agent_runtime.llm_client import LLMResponse, LLMUsage
from agent_runtime.main import AgentRuntimeManager
from agent_runtime.tool_registry import TurnContext
from chat_server.app import create_app
from chat_server.config import ServerConfig

TZ = "Asia/Shanghai"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _wait_until(
    predicate: Any, timeout: float = 12.0, label: str = ""
) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        value = predicate()
        if inspect_awaitable(value):
            value = await value
        if value:
            return
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"condition not met before timeout: {label}")
        await asyncio.sleep(0.04)


def inspect_awaitable(value: Any) -> bool:
    import inspect

    return inspect.isawaitable(value)


async def _start_uvicorn(
    app: Any, port: int
) -> tuple[uvicorn.Server, asyncio.Task[Any]]:
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        lifespan="on",
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    await _wait_until(lambda: server.started, timeout=8.0, label="uvicorn")
    return server, task


async def _stop_uvicorn(
    server: uvicorn.Server, task: asyncio.Task[Any]
) -> None:
    server.should_exit = True
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=8.0)
    except Exception:  # noqa: BLE001
        if not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
                pass


def _bot_headers(account_id: str, token: str) -> dict[str, str]:
    return {
        "X-Bot-Account": account_id,
        "Authorization": f"Bearer {token}",
    }


def _session_events(store: Any) -> list[dict[str, Any]]:
    epoch = store.get_current_epoch()
    epoch_id = int(epoch["epoch_id"]) if epoch else 0
    return [dict(event) for event in store.list_epoch_events(epoch_id, None)]


def _ctx(
    *,
    channel_type: str,
    channel_id: str,
    label: str,
    user_id: str = "",
    user_text: str = "",
    occurred_at: int | None = None,
    conversation_kind: str | None = None,
) -> TurnContext:
    events = []
    if user_text:
        events.append(
            {
                "sender_type": "user",
                "sender_id": user_id,
                "external_msg_id": f"trigger-{time.time_ns()}",
                "content": user_text,
            }
        )
    return TurnContext(
        channel_type=channel_type,
        channel_id=channel_id,
        channel_label=label,
        conversation_kind=conversation_kind,
        mandatory_reply=True,
        batch_events=events,
        occurred_at=occurred_at,
    )


def _place_resolution_reply(
    messages: list[dict[str, Any]],
) -> LLMResponse | None:
    if not messages:
        return None
    system = str(messages[0].get("content") or "")
    if "无状态地点归并判定" not in system:
        return None
    raw_location = ""
    try:
        payload = json.loads(str(messages[-1].get("content") or ""))
        raw_location = str(payload.get("rawLocation") or "").strip()
    except (TypeError, ValueError):
        raw_location = ""
    return LLMResponse(
        content=json.dumps(
            {
                "decision": "create",
                "canonical_name": raw_location or "地点",
                "scope": "local",
                "add_alias": True,
            },
            ensure_ascii=False,
        ),
        usage=LLMUsage(),
    )


class _MainLLM:
    def __init__(self, bot_id: str) -> None:
        self.bot_id = bot_id
        self.reply_text = "好的。"
        self.calls: list[dict[str, Any]] = []
        self.place_calls = 0

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        place_reply = _place_resolution_reply(messages)
        if place_reply is not None:
            self.place_calls += 1
            return place_reply
        self.calls.append(
            {
                "messages": messages,
                "tools": tools,
                "json_mode": json_mode,
                "model_override": model_override,
                "max_tokens": max_tokens,
            }
        )
        if json_mode:
            return LLMResponse(
                content=json.dumps(
                    {
                        "interest_score": 0,
                        "relevance_score": 0,
                        "social_fit": "already_covered",
                        "action": "silent",
                        "reason": "e2e silent triage",
                    },
                    ensure_ascii=False,
                ),
                usage=LLMUsage(),
            )
        if tools is not None:
            return LLMResponse(
                content=self.reply_text, usage=LLMUsage()
            )
        return LLMResponse(content="摘要", usage=LLMUsage())


async def test_world_state_v2_stage3_full_four_role_e2e(
    tmp_path: Path,
) -> None:
    env_snapshot = dict(os.environ)
    home = tmp_path / "home"
    data_dir = home / "data"
    home.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    server_port = _free_port()
    control_port = _free_port()
    while control_port == server_port:
        control_port = _free_port()
    server_config = ServerConfig(
        host="127.0.0.1",
        port=server_port,
        data_dir=data_dir,
        jwt_secret="world-v2-stage3-e2e-secret-key-at-least-32",
        admin_username="admin",
        admin_password="admin-pass",
        default_timezone=TZ,
        runtime_bus_url=f"http://127.0.0.1:{control_port}",
        world_state_enabled=False,
        world_proposal_ttl_minutes=60,
        world_user_note_cooldown_seconds=0,
        world_event_ongoing_ttl_seconds=150,
    )
    chat_app = create_app(server_config)
    base_ms = int(time.time() * 1000)
    clock_state = {"now": base_ms}
    chat_app.state.world.clock = lambda: clock_state["now"]
    server, server_task = await _start_uvicorn(chat_app, server_port)
    base_url = f"http://127.0.0.1:{server_port}"
    http = httpx.AsyncClient(
        base_url=base_url, timeout=20.0, trust_env=False
    )
    manager: AgentRuntimeManager | None = None
    try:
        # Seed admin, user, 4 bots and conversations while world is OFF.
        login = await http.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-pass"},
        )
        assert login.status_code == 200, login.text
        admin_headers = {
            "Authorization": f"Bearer {login.json()['accessToken']}"
        }
        user_resp = await http.post(
            "/api/admin/users",
            headers=admin_headers,
            json={
                "username": "wangh",
                "displayName": "王同学",
                "password": "user-pass",
            },
        )
        assert user_resp.status_code == 201, user_resp.text
        user_id = user_resp.json()["user"]["id"]
        user_login = await http.post(
            "/api/auth/login",
            json={"username": "wangh", "password": "user-pass"},
        )
        assert user_login.status_code == 200, user_login.text
        user_headers = {
            "Authorization": f"Bearer {user_login.json()['accessToken']}"
        }
        bot_specs = (
            ("xiaohe", "苏禾"),
            ("nanzhi", "南枝"),
            ("chengsha", "程飒"),
            ("luyao", "陆遥"),
        )
        bots: dict[str, dict[str, Any]] = {}
        for account_id, display_name in bot_specs:
            resp = await http.post(
                "/api/admin/bots",
                headers=admin_headers,
                json={
                    "accountId": account_id,
                    "displayName": display_name,
                    "bio": "E2E 角色",
                },
            )
            assert resp.status_code == 201, resp.text
            payload = resp.json()
            bots[account_id] = {
                "id": payload["bot"]["id"],
                "token": payload["token"],
                "displayName": display_name,
                "accountId": account_id,
                "headers": _bot_headers(
                    account_id, payload["token"]
                ),
            }
        group_resp = await http.post(
            "/api/conversations",
            headers=user_headers,
            json={
                "type": "group",
                "title": "v2 全链路测试群",
                "botIds": [bots[key]["id"] for key, _ in bot_specs],
            },
        )
        assert group_resp.status_code == 201, group_resp.text
        group_id = str(group_resp.json()["conversation"]["id"])
        direct_ids: dict[str, str] = {}
        for account_id, _ in bot_specs:
            direct_resp = await http.post(
                "/api/conversations",
                headers=user_headers,
                json={"type": "direct", "botIds": [bots[account_id]["id"]]},
            )
            assert direct_resp.status_code in {200, 201}, direct_resp.text
            direct_ids[account_id] = str(
                direct_resp.json()["conversation"]["id"]
            )

        # Runtime starts with world OFF and control bus online.
        runtime_config = RuntimeConfig(
            control_host="127.0.0.1",
            control_port=control_port,
            chat_server_url=base_url,
            bots_dir=tmp_path / "bots",
            timezone=TZ,
            world_state_enabled=False,
            world_fallback_enabled=False,
            world_event_extract_enabled=True,
            defaults=RuntimeDefaults(
                llm=LlmConfig(
                    base_url=f"{base_url}/v1",
                    api_key="",
                    model="e2e-mock",
                    triage_model="e2e-triage",
                ),
                skills=SkillsPolicyConfig(),
            ),
            bots=[
                BotConfig(
                    id=account_id,
                    display_name=display_name,
                    account_id=account_id,
                    bot_token=bots[account_id]["token"],
                    bio="E2E 角色",
                    timezone=TZ,
                    heartbeat={"enabled": False},
                    memory_curator={"enabled": False},
                )
                for account_id, display_name in bot_specs
            ],
        )
        llms = {
            bot.id: _MainLLM(bot.id) for bot in runtime_config.bots
        }
        manager = AgentRuntimeManager(
            runtime_config,
            llm_factory=lambda bot, _cfg: llms[bot.id],
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
            feed_read_delay_range=(0.0, 0.0),
            start_control_bus=True,
        )
        await manager.start()
        actors: dict[str, BotActor] = manager.actors
        await _wait_until(
            lambda: manager._control_server is not None
            and manager._control_server.started,
            timeout=8.0,
            label="control bus",
        )

        async def _all_online() -> bool:
            resp = await http.get("/api/bots", headers=user_headers)
            if resp.status_code != 200:
                return False
            online = {
                bot["accountId"]: bool(bot.get("online"))
                for bot in resp.json().get("bots", [])
            }
            return all(
                online.get(name) for name, _ in bot_specs
            )

        await _wait_until(_all_online, timeout=10.0, label="4 bots online")
        for adapter in manager.adapters.values():
            if isinstance(adapter, CatChatAdapter):
                await adapter.get_conversations()
        for account_id, _ in bot_specs:
            assert actors[account_id].world_state_enabled is False
            assert not actors[account_id].tool_registry.has_tool(
                "update_my_presence"
            )
        closed_schema = next(
            tool["function"]
            for tool in actors["xiaohe"].tool_registry.export_tools()
            if tool["function"]["name"] == "send_reply"
        )
        assert "scene_action" not in closed_schema["parameters"][
            "properties"
        ]

        # ------------------------------------------------------------------
        # Act 1: hot toggle false -> true without restart (SQLite authority).
        # ------------------------------------------------------------------
        toggle_on = await http.put(
            "/api/admin/runtime/global",
            headers=admin_headers,
            json={"worldStateEnabled": True},
        )
        assert toggle_on.status_code == 200, toggle_on.text
        assert chat_app.state.config.world_state_enabled is True
        assert chat_app.state.db.get_app_setting(
            "world_state_enabled"
        ) == "true"
        await _wait_until(
            lambda: bool(manager.config.world_state_enabled)
            and all(
                actor.world_state_enabled
                and actor.tool_registry.has_tool("update_my_presence")
                for actor in actors.values()
            ),
            timeout=10.0,
            label="runtime actors hot enabled",
        )
        open_schema = next(
            tool["function"]
            for tool in actors["xiaohe"].tool_registry.export_tools()
            if tool["function"]["name"] == "send_reply"
        )
        for field in (
            "scene_action",
            "scene_action_targets",
            "scene_action_kind",
            "end_world_event_id",
        ):
            assert field in open_schema["parameters"]["properties"]

        # ------------------------------------------------------------------
        # Act 2: place conflict 409 + alias reuse zero LLM / zero session.
        # ------------------------------------------------------------------
        ctx_group = _ctx(
            channel_type=CHANNEL_GROUP,
            channel_id=group_id,
            label="群聊「v2 全链路测试群」",
            user_id=user_id,
            occurred_at=clock_state["now"],
        )
        a_events_before = _session_events(actors["xiaohe"].store)
        await actors["xiaohe"].world_tools.update_my_presence(
            location="实验室",
            activity="做实验",
            tier="stable",
            ttl_minutes=120,
            ctx=ctx_group,
        )
        assert _session_events(actors["xiaohe"].store) == a_events_before
        assert llms["xiaohe"].place_calls == 1
        inspect = (
            await http.get(
                "/api/admin/world/inspect", headers=admin_headers
            )
        ).json()
        lab_place = next(
            place
            for place in inspect["places"]
            if place["displayName"] == "实验室"
        )
        lab_place_id = str(lab_place["id"])
        alias_resp = await http.post(
            "/internal/world/places/resolve",
            headers=bots["nanzhi"]["headers"],
            json={
                "rawLocation": "学校实验室",
                "decision": "reuse",
                "placeId": lab_place_id,
                "scope": "local",
                "addAlias": True,
            },
        )
        assert alias_resp.status_code == 200, alias_resp.text
        assert alias_resp.json()["reused"] is True
        inspect_alias = (
            await http.get(
                "/api/admin/world/inspect", headers=admin_headers
            )
        ).json()
        lab_after_alias = next(
            place
            for place in inspect_alias["places"]
            if place["id"] == lab_place_id
        )
        assert "学校实验室" in lab_after_alias["aliases"]
        # Stale versioned creation gets 409 conflict.
        conflict = await http.post(
            "/internal/world/places/resolve",
            headers=bots["chengsha"]["headers"],
            json={
                "rawLocation": "冲突的新地点",
                "decision": "create",
                "scope": "local",
                "expectedPlacesVersion": 0,
            },
        )
        assert conflict.status_code == 409, conflict.text
        assert (
            conflict.json()["error"]["code"]
            == "PLACES_VERSION_CONFLICT"
        )
        # C resolves through unique alias L3 with zero LLM hit.
        c_events_before = _session_events(actors["chengsha"].store)
        c_places_before = llms["chengsha"].place_calls
        await actors["chengsha"].world_tools.update_my_presence(
            location="学校实验室",
            activity="看热闹",
            tier="stable",
            ttl_minutes=120,
            ctx=ctx_group,
        )
        assert llms["chengsha"].place_calls == c_places_before
        assert _session_events(actors["chengsha"].store) == c_events_before
        c_view = (
            await http.get(
                "/internal/world/view",
                headers=bots["chengsha"]["headers"],
                params={"timezone": TZ},
            )
        ).json()
        assert c_view["placeId"] == lab_place_id
        # B joins the same place through alias; no session event pollution.
        b_events_before = _session_events(actors["nanzhi"].store)
        await actors["nanzhi"].world_tools.update_my_presence(
            location="学校实验室",
            activity="整理器材",
            tier="stable",
            ttl_minutes=120,
            ctx=ctx_group,
        )
        assert _session_events(actors["nanzhi"].store) == b_events_before
        # No user there yet -> pure bot place never creates a world chat.
        user_convs = await http.get(
            "/api/conversations", headers=user_headers
        )
        assert all(
            conv.get("kind") != "world"
            for conv in user_convs.json()["conversations"]
        )

        # ------------------------------------------------------------------
        # Act 3: arrived=False deferral, auto world chat, C late join history,
        # end_activity archive without resurrection, user leave archive,
        # pure-bot / area never create chats.
        # ------------------------------------------------------------------
        lab301_resp = await http.post(
            "/internal/world/places/resolve",
            headers=bots["xiaohe"]["headers"],
            json={
                "rawLocation": "301实验室",
                "decision": "create",
                "scope": "local",
                "visibility": "open",
            },
        )
        assert lab301_resp.status_code == 200, lab301_resp.text
        lab301_id = str(lab301_resp.json()["place"]["id"])
        user_present = await http.put(
            "/api/world/me",
            headers=user_headers,
            json={
                "action": "present",
                "location": "301实验室",
                "activity": "做实验",
            },
        )
        assert user_present.status_code == 200, user_present.text
        proposal = await actors["xiaohe"].world_tools.propose_activity(
            targets=["南枝"],
            mode="physical",
            location="301实验室",
            place_id=lab301_id,
            place_scope="local",
            activity="一起做实验",
            ttl_minutes=60,
            ctx=ctx_group,
        )
        assert proposal.get("ok") is True
        proposal_id = str(proposal["proposal"]["id"])
        accepted_on_way = await actors[
            "nanzhi"
        ].world_tools.respond_proposal(
            proposal_id=proposal_id,
            decision="accept",
            arrived=False,
            ctx=ctx_group,
        )
        assert accepted_on_way.get("ok") is True
        assert accepted_on_way.get("scene") is None
        b_on_way = (
            await http.get(
                "/internal/world/view",
                headers=bots["nanzhi"]["headers"],
                params={"timezone": TZ},
            )
        ).json()
        assert b_on_way["movementState"] == "en_route"
        assert b_on_way["destinationLocation"] == "301实验室"
        assert b_on_way["placeId"] is None
        convs_before_arrival = await http.get(
            "/api/conversations", headers=user_headers
        )
        assert all(
            conv.get("kind") != "world"
            for conv in convs_before_arrival.json()["conversations"]
        )
        # B actual arrival commits scene and auto-creates world chat.
        arrived = await http.put(
            "/internal/world/me",
            headers=bots["nanzhi"]["headers"],
            json={
                "location": "301实验室",
                "placeId": lab301_id,
                "placeScope": "local",
                "activity": "一起做实验",
                "movementState": "present",
                "tier": "stable",
                "ttlMinutes": 120,
                "timezone": TZ,
            },
        )
        assert arrived.status_code == 200, arrived.text
        await _wait_until(
            lambda: _has_world_conversation(http, user_headers),
            timeout=8.0,
            label="world chat created after arrival",
        )
        convs_after = await http.get(
            "/api/conversations", headers=user_headers
        )
        world_chats = [
            conv
            for conv in convs_after.json()["conversations"]
            if conv.get("kind") == "world"
        ]
        assert len(world_chats) == 1
        world_conv_id = str(world_chats[0]["id"])
        assert world_chats[0]["title"] == "📍 301实验室"
        prejoin_msg_resp = await http.post(
            f"/api/conversations/{world_conv_id}/messages",
            headers=user_headers,
            json={
                "type": "text",
                "text": "欢迎来到现场",
                "clientNonce": "e2e-world-prejoin",
            },
        )
        assert prejoin_msg_resp.status_code == 201, prejoin_msg_resp.text
        # Ensure C's membership joined_at is strictly after the prejoin message.
        clock_state["now"] = max(
            clock_state["now"] + 5_000,
            int(time.time() * 1000) + 5_000,
        )
        # C arrives later -> joins auto world chat; pre-join history hidden.
        c_enter_lab = await http.put(
            "/internal/world/me",
            headers=bots["chengsha"]["headers"],
            json={
                "location": "301实验室",
                "placeId": lab301_id,
                "placeScope": "local",
                "activity": "旁观",
                "tier": "stable",
                "ttlMinutes": 120,
                "timezone": TZ,
            },
        )
        assert c_enter_lab.status_code == 200, c_enter_lab.text
        async def _c_joined_world_chat() -> bool:
            for conv in await _world_convs(http, user_headers):
                for member in conv.get("members", []):
                    if (
                        member.get("profile", {}).get("id")
                        == bots["chengsha"]["id"]
                    ):
                        return True
            return False

        await _wait_until(
            _c_joined_world_chat,
            timeout=8.0,
            label="C joins world chat",
        )
        c_rows, _ = chat_app.state.db.list_messages(
            world_conv_id,
            limit=100,
            viewer_type="bot",
            viewer_id=bots["chengsha"]["id"],
        )
        assert all(
            "欢迎来到现场" not in str(row.get("text") or "")
            for row in c_rows
        )
        # A ends the physical activity -> world chat archived 'ended' and
        # same-wave refresh never resurrects it in place.
        end_scene = await actors[
            "xiaohe"
        ].world_tools.update_my_presence(
            scene_action="end_activity",
            ctx=ctx_group,
        )
        assert end_scene.get("ok") is True
        closing_after_end = await _world_convs(http, user_headers)
        assert closing_after_end
        assert closing_after_end[0]["closingReason"] == "ended"
        assert closing_after_end[0]["closingAt"] is not None
        await _settle_closing_world_chats(
            http,
            chat_app,
            clock_state,
            bots["xiaohe"]["headers"],
            user_headers,
        )
        await _wait_until(
            lambda: _no_world_conversations(http, user_headers),
            timeout=8.0,
            label="world chat ended archived",
        )
        archived_rows = await http.get(
            "/api/conversations", headers=user_headers
        )
        assert all(
            conv.get("kind") != "world"
            for conv in archived_rows.json()["conversations"]
        )
        for _ in range(2):
            await http.get(
                "/internal/world/view",
                headers=bots["xiaohe"]["headers"],
                params={"timezone": TZ},
            )
            await http.get(
                "/api/world/me",
                headers=user_headers,
                params={"timezone": TZ},
            )
        assert await _no_world_conversations(http, user_headers)
        ended_row = chat_app.state.db.get_conversation(world_conv_id)
        assert ended_row is not None
        assert ended_row["archive_reason"] == "ended"
        # New arrival after end releases suppression; then user leaving
        # archives the fresh chat with reason user_left.
        d_to_lab = await http.put(
            "/internal/world/me",
            headers=bots["luyao"]["headers"],
            json={
                "location": "301实验室",
                "placeId": lab301_id,
                "placeScope": "local",
                "activity": "路过",
                "tier": "stable",
                "ttlMinutes": 120,
                "timezone": TZ,
            },
        )
        assert d_to_lab.status_code == 200, d_to_lab.text
        await _wait_until(
            lambda: _has_world_conversation(http, user_headers),
            timeout=8.0,
            label="world chat recreated by new arrival",
        )
        new_world_id = str(
            (await _world_convs(http, user_headers))[0]["id"]
        )
        leave_user = await http.put(
            "/api/world/me",
            headers=user_headers,
            json={"action": "leave"},
        )
        assert leave_user.status_code == 200, leave_user.text
        closing_after_leave = await _world_convs(http, user_headers)
        assert closing_after_leave
        assert closing_after_leave[0]["closingReason"] == "user_left"
        await _settle_closing_world_chats(
            http,
            chat_app,
            clock_state,
            bots["xiaohe"]["headers"],
            user_headers,
        )
        await _wait_until(
            lambda: _no_world_conversations(http, user_headers),
            timeout=8.0,
            label="world chat user_left archived",
        )
        assert (
            chat_app.state.db.get_conversation(new_world_id)[
                "archive_reason"
            ]
            == "user_left"
        )
        # Pure bots remaining at open local place never auto-create a chat.
        await http.get(
            "/internal/world/view",
            headers=bots["xiaohe"]["headers"],
            params={"timezone": TZ},
        )
        assert await _no_world_conversations(http, user_headers)
        # Area scope never creates even with user + bots present.
        area_resp = await http.post(
            "/internal/world/places/resolve",
            headers=bots["xiaohe"]["headers"],
            json={
                "rawLocation": "整个校园",
                "decision": "create",
                "scope": "area",
                "visibility": "open",
            },
        )
        assert area_resp.status_code == 200
        area_id = str(area_resp.json()["place"]["id"])
        area_note = await http.post(
            "/internal/world/user-note",
            headers=bots["xiaohe"]["headers"],
            json={
                "userId": user_id,
                "conversationId": group_id,
                "location": "整个校园",
                "placeId": area_id,
                "placeScope": "area",
                "activity": "逛校园",
                "presenceAction": "present",
                "timezone": TZ,
            },
        )
        assert area_note.status_code == 200, area_note.text
        area_bot = await http.put(
            "/internal/world/me",
            headers=bots["xiaohe"]["headers"],
            json={
                "location": "整个校园",
                "placeId": area_id,
                "placeScope": "area",
                "activity": "逛校园",
                "tier": "stable",
                "ttlMinutes": 120,
                "timezone": TZ,
            },
        )
        assert area_bot.status_code == 200, area_bot.text
        assert await _no_world_conversations(http, user_headers)

        # ------------------------------------------------------------------
        # Act 4: 4-role stairwell script (A hugs B -> C sees at +30s -> B
        # ends -> late extraction rejected -> D sees nothing at +40s).
        # ------------------------------------------------------------------
        stairs_resp = await http.post(
            "/internal/world/places/resolve",
            headers=bots["xiaohe"]["headers"],
            json={
                "rawLocation": "教学楼三楼楼梯间",
                "decision": "create",
                "scope": "local",
                "visibility": "open",
            },
        )
        assert stairs_resp.status_code == 200
        stairs_id = str(stairs_resp.json()["place"]["id"])
        stairs_prop = await actors[
            "xiaohe"
        ].world_tools.propose_activity(
            targets=["南枝"],
            mode="physical",
            location="教学楼三楼楼梯间",
            place_id=stairs_id,
            place_scope="local",
            activity="待在一起",
            ttl_minutes=120,
            ctx=ctx_group,
        )
        assert stairs_prop.get("ok") is True
        stairs_accept = await actors[
            "nanzhi"
        ].world_tools.respond_proposal(
            proposal_id=str(stairs_prop["proposal"]["id"]),
            decision="accept",
            ctx=ctx_group,
        )
        assert stairs_accept.get("ok") is True
        # Earlier settlement steps pushed the synthetic world clock ahead of
        # real message timestamps. Realign before creating this world chat so
        # its memberships do not appear newer than the messages they can see.
        clock_state["now"] = int(time.time() * 1000)
        # A physical scene needs a present user to create its real world chat;
        # ordinary groups cannot carry scene_action under the new gate.
        user_to_stairs = await http.put(
            "/api/world/me",
            headers=user_headers,
            json={
                "action": "present",
                "location": "教学楼三楼楼梯间",
                "activity": "看他们",
            },
        )
        assert user_to_stairs.status_code == 200, user_to_stairs.text
        await _wait_until(
            lambda: _has_world_conversation(http, user_headers),
            timeout=8.0,
            label="world chat at stairwell",
        )
        stairs_world_id = str(
            (await _world_convs(http, user_headers))[0]["id"]
        )
        hug_time = clock_state["now"]
        ctx_a_stairs = _ctx(
            channel_type=CHANNEL_GROUP,
            channel_id=stairs_world_id,
            label="群聊「📍 教学楼三楼楼梯间」",
            user_id=user_id,
            occurred_at=hug_time,
            conversation_kind="world",
        )
        hug_result = await actors["xiaohe"].chat_tools.send_reply(
            "我好想你",
            ctx_a_stairs,
            scene_action="走过去一把抱住了南枝",
            scene_action_targets=["南枝"],
            scene_action_kind="ongoing",
        )
        assert hug_result.get("ok") is True
        event_result = hug_result.get("scene_event")
        assert isinstance(event_result, dict)
        assert event_result.get("ok") is True
        event = event_result.get("event") or {}
        event_id = str(event.get("id") or "")
        assert event_id.startswith("we_")
        assert event.get("description") == "走过去一把抱住了南枝"
        # Bug 2: occurredAt comes from the send receipt's authoritative
        # message.createdAt (not local ctx/world clock). Locate the sent
        # message and assert expiresAt is derived from its server timestamp.
        sent_msgs = (
            await http.get(
                f"/api/conversations/{stairs_world_id}/messages",
                headers=user_headers,
            )
        ).json().get("messages", [])
        sent_hug = next(
            msg
            for msg in sent_msgs
            if str(msg.get("sender", {}).get("id") or "") == bots["xiaohe"]["id"]
            and msg.get("text") == "我好想你"
        )
        assert event.get("expiresAt") == int(sent_hug["createdAt"]) + 150_000
        inspect_hug = (
            await http.get(
                "/api/admin/world/inspect", headers=admin_headers
            )
        ).json()
        assert any(
            item["id"] == event_id
            for item in inspect_hug["worldEvents"]
        )

        # 30s later C walks into the stairwell and sees via real <world>.
        clock_state["now"] += 30_000
        c_stairs = await http.put(
            "/internal/world/me",
            headers=bots["chengsha"]["headers"],
            json={
                "location": "教学楼三楼楼梯间",
                "placeId": stairs_id,
                "placeScope": "local",
                "activity": "路过",
                "tier": "stable",
                "ttlMinutes": 120,
                "timezone": TZ,
            },
        )
        assert c_stairs.status_code == 200, c_stairs.text
        c_view_stairs = (
            await http.get(
                "/internal/world/view",
                headers=bots["chengsha"]["headers"],
                params={"timezone": TZ},
            )
        ).json()
        assert any(
            item["id"] == event_id
            for item in c_view_stairs["observableEvents"]
        )
        assert "我好想你" not in json.dumps(
            c_view_stairs, ensure_ascii=False
        )
        c_prompt_send = await http.post(
            f"/api/conversations/{direct_ids['chengsha']}/messages",
            headers=user_headers,
            json={
                "type": "text",
                "text": "程飒，你在楼梯间看到什么了？",
                "clientNonce": "e2e-c-stairs-prompt",
            },
        )
        assert c_prompt_send.status_code == 201, c_prompt_send.text
        await _wait_until(
            lambda: any(
                "程飒，你在楼梯间看到什么了？"
                in json.dumps(
                    call.get("messages") or [], ensure_ascii=False
                )
                for call in llms["chengsha"].calls
                if not call.get("json_mode")
            ),
            timeout=8.0,
            label="C stairs prompt",
        )
        c_prompt_call = next(
            call
            for call in reversed(llms["chengsha"].calls)
            if not call.get("json_mode")
            and "程飒，你在楼梯间看到什么了？"
            in json.dumps(call.get("messages") or [], ensure_ascii=False)
        )
        c_prompt_text = json.dumps(
            c_prompt_call["messages"], ensure_ascii=False
        )
        assert "<world>" in c_prompt_text
        assert (
            "你看到苏禾正在这里「走过去一把抱住了南枝」"
            in c_prompt_text
        )
        assert f"[{event_id}]" in c_prompt_text
        assert "我好想你" not in c_prompt_text

        # B ends the hug early via end_world_event_id.
        ctx_b_end = _ctx(
            channel_type=CHANNEL_GROUP,
            channel_id=stairs_world_id,
            label="群聊「📍 教学楼三楼楼梯间」",
            user_id=user_id,
            occurred_at=clock_state["now"],
            conversation_kind="world",
        )
        end_result = await actors["nanzhi"].chat_tools.send_reply(
            "推开你",
            ctx_b_end,
            end_world_event_id=event_id,
        )
        assert end_result.get("ok") is True
        end_event = end_result.get("scene_event")
        assert isinstance(end_event, dict)
        assert end_event.get("ok") is True
        inspect_ended = (
            await http.get(
                "/api/admin/world/inspect", headers=admin_headers
            )
        ).json()
        assert all(
            item["id"] != event_id
            for item in inspect_ended["worldEvents"]
        )

        # Late async extraction with occurredAt before ended_at is rejected.
        late = await http.post(
            "/internal/world/events",
            headers=bots["xiaohe"]["headers"],
            json={
                "conversationId": stairs_world_id,
                "occurredAt": hug_time,
                "description": "迟到的旧拥抱",
                "targetIds": [f"bot:{bots['nanzhi']['id']}"],
                "kind": "ongoing",
                "durationSeconds": 150,
                "source": "fallback",
            },
        )
        assert late.status_code == 200, late.text
        assert late.json()["ignored"] is True
        assert late.json()["reason"] == "stale_event_ignored"
        inspect_no_resurrect = (
            await http.get(
                "/api/admin/world/inspect", headers=admin_headers
            )
        ).json()
        assert all(
            item["id"] != event_id
            and item.get("description") != "迟到的旧拥抱"
            for item in inspect_no_resurrect["worldEvents"]
        )

        # 10s later D passes by: sees A/B/C presence but not ended hug.
        clock_state["now"] += 10_000
        d_stairs = await http.put(
            "/internal/world/me",
            headers=bots["luyao"]["headers"],
            json={
                "location": "教学楼三楼楼梯间",
                "placeId": stairs_id,
                "placeScope": "local",
                "activity": "路过",
                "tier": "stable",
                "ttlMinutes": 120,
                "timezone": TZ,
            },
        )
        assert d_stairs.status_code == 200, d_stairs.text
        d_view = (
            await http.get(
                "/internal/world/view",
                headers=bots["luyao"]["headers"],
                params={"timezone": TZ},
            )
        ).json()
        assert d_view["observableEvents"] == []
        d_view_text = json.dumps(d_view, ensure_ascii=False)
        assert "苏禾" in d_view_text
        assert "南枝" in d_view_text
        assert "程飒" in d_view_text
        assert "抱" not in d_view_text
        assert "我好想你" not in d_view_text

        # Private non-co-present parentheses reply never extracts/report.
        total_events_before = int(
            chat_app.state.db.conn.execute(
                "SELECT COUNT(*) AS n FROM world_events"
            ).fetchone()["n"]
        )
        llms["xiaohe"].reply_text = "（抱抱你）"
        private_send = await http.post(
            f"/api/conversations/{direct_ids['xiaohe']}/messages",
            headers=user_headers,
            json={
                "type": "text",
                "text": "抱抱我吧",
                "clientNonce": "e2e-private-parentheses",
            },
        )
        assert private_send.status_code == 201, private_send.text
        await _wait_until(
            lambda: any(
                event.get("visibility") == "self_sent"
                and "（抱抱你）" in str(event.get("content") or "")
                for event in _session_events(actors["xiaohe"].store)
            ),
            timeout=8.0,
            label="A private parentheses reply",
        )
        await asyncio.sleep(0.4)
        total_events_after = int(
            chat_app.state.db.conn.execute(
                "SELECT COUNT(*) AS n FROM world_events"
            ).fetchone()["n"]
        )
        assert total_events_after == total_events_before
        assert all(
            "现场可观察动作提取器"
            not in json.dumps(
                call.get("messages") or [], ensure_ascii=False
            )
            for call in llms["xiaohe"].calls
        )

        # ------------------------------------------------------------------
        # Act 5: hot toggle false -> all active world chats archived,
        # intercepted sends, runtime tools unloaded, regression still green.
        # ------------------------------------------------------------------
        # Ensure one active world chat exists before switching off.
        user_back_lab = await http.put(
            "/api/world/me",
            headers=user_headers,
            json={
                "action": "present",
                "location": "301实验室",
                "activity": "收尾",
            },
        )
        assert user_back_lab.status_code == 200, user_back_lab.text
        c_back_lab = await http.put(
            "/internal/world/me",
            headers=bots["chengsha"]["headers"],
            json={
                "location": "301实验室",
                "placeId": lab301_id,
                "placeScope": "local",
                "activity": "收尾",
                "tier": "stable",
                "ttlMinutes": 120,
                "timezone": TZ,
            },
        )
        assert c_back_lab.status_code == 200, c_back_lab.text
        await _wait_until(
            lambda: _has_world_conversation(http, user_headers),
            timeout=8.0,
            label="active world chat before disable",
        )
        # The stairwell chat is now in its 15s closing window; retire it so
        # the active world chat selected below is the new lab chat.
        await _settle_closing_world_chats(
            http,
            chat_app,
            clock_state,
            bots["xiaohe"]["headers"],
            user_headers,
        )
        active_world_id = str(
            (await _world_convs(http, user_headers))[0]["id"]
        )
        toggle_off = await http.put(
            "/api/admin/runtime/global",
            headers=admin_headers,
            json={"worldStateEnabled": False},
        )
        assert toggle_off.status_code == 200, toggle_off.text
        assert chat_app.state.config.world_state_enabled is False
        assert chat_app.state.db.get_app_setting(
            "world_state_enabled"
        ) == "false"
        disabled_row = chat_app.state.db.get_conversation(
            active_world_id
        )
        assert disabled_row is not None
        assert disabled_row["archived_at"] is not None
        assert disabled_row["archive_reason"] == "disabled"
        assert await _no_world_conversations(http, user_headers)
        client_send = await http.post(
            f"/api/conversations/{active_world_id}/messages",
            headers=user_headers,
            json={"type": "text", "text": "还能发吗"},
        )
        assert client_send.status_code == 400
        assert (
            client_send.json()["error"]["code"]
            == "WORLD_CHAT_ARCHIVED"
        )
        bot_send = await http.post(
            f"/internal/conversations/{active_world_id}/messages",
            headers=bots["chengsha"]["headers"],
            json={"type": "text", "text": "还能发吗"},
        )
        assert bot_send.status_code == 400
        assert bot_send.json()["error"]["code"] == "WORLD_CHAT_ARCHIVED"
        await _wait_until(
            lambda: not manager.config.world_state_enabled
            and all(
                not actor.world_state_enabled
                and not actor.tool_registry.has_tool(
                    "update_my_presence"
                )
                for actor in actors.values()
            ),
            timeout=10.0,
            label="runtime actors hot disabled",
        )
        disabled_schema = next(
            tool["function"]
            for tool in actors["xiaohe"].tool_registry.export_tools()
            if tool["function"]["name"] == "send_reply"
        )
        assert "scene_action" not in disabled_schema["parameters"][
            "properties"
        ]
        # Normal direct chat regression still works after world unloaded.
        llms["luyao"].reply_text = "在呢。"
        normal_send = await http.post(
            f"/api/conversations/{direct_ids['luyao']}/messages",
            headers=user_headers,
            json={
                "type": "text",
                "text": "陆遥还好吗？",
                "clientNonce": "e2e-normal-regression",
            },
        )
        assert normal_send.status_code == 201, normal_send.text
        await _wait_until(
            lambda: any(
                event.get("visibility") == "self_sent"
                and "在呢。" in str(event.get("content") or "")
                for event in _session_events(actors["luyao"].store)
            ),
            timeout=8.0,
            label="normal direct regression reply",
        )
    finally:
        if manager is not None:
            try:
                await manager.stop()
            except Exception:  # noqa: BLE001, S110
                pass
        await http.aclose()
        await _stop_uvicorn(server, server_task)
        os.environ.clear()
        os.environ.update(env_snapshot)


async def _world_convs(
    http: httpx.AsyncClient, user_headers: dict[str, str]
) -> list[dict[str, Any]]:
    resp = await http.get("/api/conversations", headers=user_headers)
    if resp.status_code != 200:
        return []
    return [
        conv
        for conv in resp.json().get("conversations", [])
        if conv.get("kind") == "world"
    ]


async def _has_world_conversation(
    http: httpx.AsyncClient, user_headers: dict[str, str]
) -> bool:
    return bool(await _world_convs(http, user_headers))


async def _settle_closing_world_chats(
    http: httpx.AsyncClient,
    chat_app: Any,
    clock_state: dict[str, int],
    bot_headers: dict[str, str],
    user_headers: dict[str, str],
) -> None:
    row = chat_app.state.db.conn.execute(
        "SELECT MIN(closing_at) AS close_at FROM conversations "
        "WHERE kind = 'world' AND archived_at IS NULL "
        "AND closing_at IS NOT NULL"
    ).fetchone()
    if row is not None and row["close_at"] is not None:
        clock_state["now"] = max(
            int(clock_state["now"]), int(row["close_at"]) + 1_000
        )
        await http.get(
            "/internal/world/view",
            headers=bot_headers,
            params={"timezone": TZ},
        )
        await http.get(
            "/api/world/me",
            headers=user_headers,
            params={"timezone": TZ},
        )


async def _no_world_conversations(
    http: httpx.AsyncClient, user_headers: dict[str, str]
) -> bool:
    return not await _world_convs(http, user_headers)
