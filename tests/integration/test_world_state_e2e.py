from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import socket
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import uvicorn

from agent_runtime import launcher
from agent_runtime.actor import BotActor
from agent_runtime.channels.base import CHANNEL_GROUP
from agent_runtime.config import (
    BotConfig,
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    SkillsPolicyConfig,
)
from agent_runtime.llm_client import LLMResponse, LLMToolCall, LLMUsage
from agent_runtime.main import AgentRuntimeManager
from agent_runtime.tool_registry import TurnContext
from chat_server.app import create_app
from chat_server.config import ServerConfig

TZ = ZoneInfo("Asia/Shanghai")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _wait_until(
    predicate: Any, timeout: float = 10.0, label: str = ""
) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        value = predicate()
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"condition not met before timeout: {label}")
        await asyncio.sleep(0.03)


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
                        "reason": "E2E silent triage",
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


class _FallbackTriageLLM:
    def __init__(
        self, payload: dict[str, Any], *, block: bool = False
    ) -> None:
        self.payload = payload
        self.calls: list[dict[str, Any]] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        if not block:
            self.release.set()

    async def complete(
        self, messages: list[dict[str, Any]], **kwargs: Any
    ) -> LLMResponse:
        place_reply = _place_resolution_reply(messages)
        if place_reply is not None:
            return place_reply
        self.calls.append({"messages": messages, **kwargs})
        self.started.set()
        await self.release.wait()
        return LLMResponse(
            content=json.dumps(self.payload, ensure_ascii=False),
            usage=LLMUsage(),
        )


def _bot_headers(account_id: str, token: str) -> dict[str, str]:
    return {
        "X-Bot-Account": account_id,
        "Authorization": f"Bearer {token}",
    }


def _ctx(
    *,
    channel_type: str,
    channel_id: str,
    label: str,
    latest_msg_id: str | None = None,
    user_id: str = "",
    user_text: str = "",
) -> TurnContext:
    events = []
    if latest_msg_id:
        events.append(
            {
                "sender_type": "user",
                "sender_id": user_id,
                "external_msg_id": latest_msg_id,
                "content": user_text,
            }
        )
    return TurnContext(
        channel_type=channel_type,
        channel_id=channel_id,
        channel_label=label,
        latest_trigger_msg_id=latest_msg_id,
        batch_events=events,
    )


def _session_events(store: Any) -> list[dict[str, Any]]:
    epoch = store.get_current_epoch()
    epoch_id = int(epoch["epoch_id"]) if epoch else 0
    return [dict(event) for event in store.list_epoch_events(epoch_id, None)]


def _session_event_meta(event: dict[str, Any]) -> dict[str, Any]:
    meta = event.get("meta")
    if isinstance(meta, dict):
        return meta
    try:
        parsed = json.loads(event.get("meta_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _has_passive_scene_event(
    store: Any, actor_name: str, needle: str
) -> bool:
    for event in _session_events(store):
        meta = event.get("meta")
        if not isinstance(meta, dict):
            try:
                meta = json.loads(event.get("meta_json") or "{}")
            except (TypeError, ValueError):
                meta = {}
        content = str(event.get("content") or "")
        if (
            meta.get("passive_only") is True
            and meta.get("world_event") == "world.scene.updated"
            and actor_name in content
            and needle in content
        ):
            return True
    return False


def _local_hhmm(ts_ms: int) -> tuple[int, int]:
    dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=TZ)
    return dt.hour, dt.minute


def _expected_routine(ts_ms: int) -> tuple[str, str]:
    hour, minute = _local_hhmm(ts_ms)
    minutes = hour * 60 + minute
    if minutes >= 23 * 60 + 30 or minutes < 7 * 60 + 30:
        return ("夜间网吧", "通宵打游戏")
    return ("科技园工位", "写代码上班")


async def test_world_state_stage3_full_e2e(
    tmp_path: Path,
) -> None:
    env_snapshot = dict(os.environ)
    home = tmp_path / "home"
    data_dir = home / "data"
    home.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    server_port = _free_port()
    server_config = ServerConfig(
        host="127.0.0.1",
        port=server_port,
        data_dir=data_dir,
        jwt_secret="world-state-e2e-secret-key-at-least-32-chars",
        admin_username="admin",
        admin_password="admin-pass",
        default_timezone="Asia/Shanghai",
        world_state_enabled=True,
        world_proposal_ttl_minutes=20,
        world_user_note_cooldown_seconds=180,
    )
    chat_app = create_app(server_config)
    base_ms = int(time.time() * 1000)
    clock_state = {"now": base_ms}
    chat_app.state.world.clock = lambda: clock_state["now"]
    server, server_task = await _start_uvicorn(
        chat_app, server_port
    )
    base_url = f"http://127.0.0.1:{server_port}"
    http = httpx.AsyncClient(
        base_url=base_url, timeout=20.0, trust_env=False
    )
    manager: AgentRuntimeManager | None = None
    try:
        # ------------------------------------------------------------------
        # Seed admin, human user, 3 bots and a group conversation.
        # ------------------------------------------------------------------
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
        user_token = user_login.json()["accessToken"]
        user_headers = {
            "Authorization": f"Bearer {user_token}"
        }
        bot_specs = (
            ("xiaohe", "苏禾", "温柔细心"),
            ("nanzhi", "南枝", "安静爱听歌"),
            ("chengsha", "程飒", "爱连麦打游戏"),
        )
        bot_records: dict[str, dict[str, Any]] = {}
        for account_id, display_name, bio in bot_specs:
            resp = await http.post(
                "/api/admin/bots",
                headers=admin_headers,
                json={
                    "accountId": account_id,
                    "displayName": display_name,
                    "bio": bio,
                },
            )
            assert resp.status_code == 201, resp.text
            payload = resp.json()
            bot_records[account_id] = {
                "id": payload["bot"]["id"],
                "token": payload["token"],
                "displayName": display_name,
                "accountId": account_id,
                "headers": _bot_headers(
                    account_id, payload["token"]
                ),
            }
        xiaohe = bot_records["xiaohe"]
        nanzhi = bot_records["nanzhi"]
        chengsha = bot_records["chengsha"]
        group_resp = await http.post(
            "/api/conversations",
            headers=user_headers,
            json={
                "type": "group",
                "title": "今晚聚餐群",
                "botIds": [xiaohe["id"], nanzhi["id"], chengsha["id"]],
            },
        )
        assert group_resp.status_code == 201, group_resp.text
        group_id = group_resp.json()["conversation"]["id"]
        direct_c = await http.post(
            "/api/conversations",
            headers=user_headers,
            json={"type": "direct", "botIds": [chengsha["id"]]},
        )
        assert direct_c.status_code in (200, 201), direct_c.text
        direct_c_id = direct_c.json()["conversation"]["id"]

        # ------------------------------------------------------------------
        # Start 3 real BotActor instances with real CatChatAdapters.
        # ------------------------------------------------------------------
        runtime_config = RuntimeConfig(
            control_host="127.0.0.1",
            control_port=_free_port(),
            chat_server_url=base_url,
            bots_dir=tmp_path / "bots",
            timezone="Asia/Shanghai",
            world_state_enabled=True,
            world_fallback_enabled=True,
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
                    id="xiaohe",
                    display_name="苏禾",
                    account_id="xiaohe",
                    bot_token=xiaohe["token"],
                    bio="温柔细心",
                    timezone="Asia/Shanghai",
                    heartbeat={"enabled": False},
                    memory_curator={"enabled": False},
                ),
                BotConfig(
                    id="nanzhi",
                    display_name="南枝",
                    account_id="nanzhi",
                    bot_token=nanzhi["token"],
                    bio="安静爱听歌",
                    timezone="Asia/Shanghai",
                    heartbeat={"enabled": False},
                    memory_curator={"enabled": False},
                ),
                BotConfig(
                    id="chengsha",
                    display_name="程飒",
                    account_id="chengsha",
                    bot_token=chengsha["token"],
                    bio="爱连麦打游戏",
                    timezone="Asia/Shanghai",
                    heartbeat={"enabled": False},
                    memory_curator={"enabled": False},
                ),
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
            start_control_bus=False,
        )
        await manager.start()
        actors: dict[str, BotActor] = manager.actors

        async def _all_online() -> bool:
            resp = await http.get("/api/bots", headers=user_headers)
            if resp.status_code != 200:
                return False
            online = {
                bot["accountId"]: bool(bot.get("online"))
                for bot in resp.json().get("bots", [])
            }
            return all(
                online.get(name)
                for name in ("xiaohe", "nanzhi", "chengsha")
            )

        await _wait_until(
            _all_online, timeout=10.0, label="bots online"
        )

        # ------------------------------------------------------------------
        # 1) Home + cross-midnight routine + transient expiry after +20m.
        # ------------------------------------------------------------------
        ctx_a = _ctx(
            channel_type=CHANNEL_GROUP,
            channel_id=group_id,
            label="群聊「今晚聚餐群」",
            user_id=user_id,
        )
        setup_a = await actors["xiaohe"].world_tools.update_my_presence(
            home_location="城南老小区单间",
            home_activity="宅家休息",
            routine_slots=[
                {
                    "start": "23:30",
                    "end": "07:30",
                    "location": "夜间网吧",
                    "activity": "通宵打游戏",
                },
                {
                    "start": "07:30",
                    "end": "23:30",
                    "location": "科技园工位",
                    "activity": "写代码上班",
                },
            ],
            ctx=ctx_a,
        )
        assert setup_a.get("ok") is True
        view_a_setup = (
            await http.get(
                "/internal/world/view",
                headers=xiaohe["headers"],
                params={"timezone": "Asia/Shanghai"},
            )
        ).json()
        assert view_a_setup["self"]["homeLocation"] == "城南老小区单间"
        assert len(view_a_setup["self"]["routineSlots"]) == 2
        assert view_a_setup["self"]["needsHomeSetup"] is False

        transient_a = await actors["xiaohe"].world_tools.update_my_presence(
            location="公司洗手间",
            activity="上厕所",
            tier="transient",
            ttl_minutes=15,
            ctx=ctx_a,
        )
        assert transient_a.get("ok") is True
        view_a_transient = (
            await http.get(
                "/internal/world/view",
                headers=xiaohe["headers"],
                params={"timezone": "Asia/Shanghai"},
            )
        ).json()
        assert view_a_transient["self"]["location"] == "公司洗手间"
        assert view_a_transient["self"]["tier"] == "transient"

        clock_state["now"] = base_ms + 20 * 60 * 1000
        view_a_settled = (
            await http.get(
                "/internal/world/view",
                headers=xiaohe["headers"],
                params={"timezone": "Asia/Shanghai"},
            )
        ).json()
        expected_loc, expected_act = _expected_routine(
            clock_state["now"]
        )
        assert view_a_settled["self"]["location"] == expected_loc
        assert view_a_settled["self"]["activity"] == expected_act
        assert view_a_settled["self"]["confidence"] == "routine"
        assert view_a_settled["self"]["tier"] != "transient"
        assert "公司洗手间" in view_a_settled["self"][
            "lastTransitionNote"
        ]
        assert "现已回来" in view_a_settled["self"][
            "lastTransitionNote"
        ]
        assert view_a_settled["scene"] is None

        # Reset server clock back near real time for later fallback
        # if_not_updated_since comparisons and CLI local inspection.
        clock_state["now"] = int(time.time() * 1000)

        # ------------------------------------------------------------------
        # 2) Group message + concurrent coalescing + Fog-of-War.
        # ------------------------------------------------------------------
        invite_text = "今晚一起去城西火锅店吃火锅吧"
        send_resp = await http.post(
            f"/api/conversations/{group_id}/messages",
            headers=user_headers,
            json={
                "type": "text",
                "text": invite_text,
                "clientNonce": "e2e-invite-1",
            },
        )
        assert send_resp.status_code == 201, send_resp.text
        trigger_msg_id = str(
            send_resp.json()["message"]["id"]
        )

        async def _members_cached() -> bool:
            return all(
                bool(
                    manager.adapters[bot_id]._conversation_members.get(
                        group_id
                    )
                )
                for bot_id in ("xiaohe", "nanzhi", "chengsha")
            )

        await _wait_until(
            _members_cached, timeout=8.0, label="group members cached"
        )
        await asyncio.sleep(0.3)

        # Bot C stays alone at home desk.
        ctx_c_home = _ctx(
            channel_type=CHANNEL_GROUP,
            channel_id=group_id,
            label="群聊「今晚聚餐群」",
            latest_msg_id=trigger_msg_id,
            user_id=user_id,
            user_text=invite_text,
        )
        await actors["chengsha"].world_tools.update_my_presence(
            location="家里书桌",
            activity="看书",
            tier="stable",
            ttl_minutes=240,
            home_location="家里书桌",
            home_activity="看书",
            ctx=ctx_c_home,
        )

        ctx_a_group = _ctx(
            channel_type=CHANNEL_GROUP,
            channel_id=group_id,
            label="群聊「今晚聚餐群」",
            latest_msg_id=trigger_msg_id,
            user_id=user_id,
            user_text=invite_text,
        )
        ctx_b_group = _ctx(
            channel_type=CHANNEL_GROUP,
            channel_id=group_id,
            label="群聊「今晚聚餐群」",
            latest_msg_id=trigger_msg_id,
            user_id=user_id,
            user_text=invite_text,
        )
        first = await actors["xiaohe"].world_tools.propose_activity(
            targets=["用户"],
            mode="physical",
            location="城西火锅店",
            activity="吃火锅",
            ttl_minutes=90,
            proposer_is_user=True,
            ctx=ctx_a_group,
        )
        second = await actors["nanzhi"].world_tools.propose_activity(
            targets=["用户"],
            mode="physical",
            location="城西火锅店",
            activity="吃火锅",
            ttl_minutes=90,
            proposer_is_user=True,
            ctx=ctx_b_group,
        )
        assert first.get("ok") is True and second.get("ok") is True
        assert second.get("coalesced") is True
        assert second.get("joinedExistingScene") is True
        assert second["scene"]["id"] == first["scene"]["id"]
        inspect_after_dinner = (
            await http.get(
                "/api/admin/world/inspect",
                headers=admin_headers,
            )
        )
        assert inspect_after_dinner.status_code == 200
        dinner_snapshot = inspect_after_dinner.json()
        assert len(dinner_snapshot["scenes"]) == 1
        assert len(dinner_snapshot["proposals"]) == 1
        assert dinner_snapshot["scenes"][0]["location"] == "城西火锅店"
        assert dinner_snapshot["scenes"][0]["activity"] == "吃火锅"
        dinner_members = {
            member["actorId"]
            for member in dinner_snapshot["scenes"][0]["members"]
        }
        assert xiaohe["id"] in dinner_members
        assert nanzhi["id"] in dinner_members
        assert user_id in dinner_members
        assert chengsha["id"] not in dinner_members

        # Fog-of-War: C's view and Zone C prompt never see dinner details.
        view_c_http = await http.get(
            "/internal/world/view",
            headers=chengsha["headers"],
            params={"timezone": "Asia/Shanghai"},
        )
        assert view_c_http.status_code == 200
        view_c = view_c_http.json()
        view_c_text = json.dumps(view_c, ensure_ascii=False)
        assert "城西火锅店" not in view_c_text
        assert "苏禾" not in view_c_text
        assert "南枝" not in view_c_text
        assert view_c["scene"] is None
        assert view_c["self"]["location"] == "家里书桌"

        llms["chengsha"].reply_text = "在家看书呢。"
        before_c_calls = len(llms["chengsha"].calls)
        direct_send = await http.post(
            f"/api/conversations/{direct_c_id}/messages",
            headers=user_headers,
            json={
                "type": "text",
                "text": "你现在在家干什么呢？",
                "clientNonce": "e2e-c-zonec-1",
            },
        )
        assert direct_send.status_code == 201, direct_send.text

        async def _c_main_called() -> bool:
            return len(llms["chengsha"].calls) > before_c_calls

        await _wait_until(
            _c_main_called, timeout=8.0, label="C direct reply"
        )
        await _wait_until(
            lambda: any(
                event.get("visibility") == "self_sent"
                and "在家看书呢" in str(event.get("content") or "")
                for event in _session_events(actors["chengsha"].store)
            ),
            timeout=8.0,
            label="C reply stored",
        )
        c_zone_prompt = str(
            llms["chengsha"].calls[-1]["messages"][-1].get(
                "content", ""
            )
        )
        assert "<world>" in c_zone_prompt
        assert "你在家里书桌看书。" in c_zone_prompt
        assert (
            "以上是你的当前生活背景，仅在话题相关时自然使用"
            in c_zone_prompt
        )
        assert "城西火锅店" not in c_zone_prompt
        assert "苏禾" not in c_zone_prompt
        assert "南枝" not in c_zone_prompt

        # ------------------------------------------------------------------
        # 3) A leaves early -> B gets passive WS scene update, no chatter.
        # ------------------------------------------------------------------
        # Let any Step 2 background greeting turns settle before snapshotting
        # B's pre-leave baseline so Step 3 strictly measures the leave event.
        for _ in range(3):
            for bot_key in ("xiaohe", "nanzhi"):
                async with actors[bot_key]._turn_lock:
                    pass
            await asyncio.sleep(0.2)
        b_llm_calls_before_leave = len(llms["nanzhi"].calls)
        b_events_before_leave = _session_events(actors["nanzhi"].store)
        b_adapter = manager.adapters["nanzhi"]
        await b_adapter.get_world_view("Asia/Shanghai")
        assert b_adapter._world_view_cache is not None
        ctx_a_leave = _ctx(
            channel_type=CHANNEL_GROUP,
            channel_id=group_id,
            label="群聊「今晚聚餐群」",
            latest_msg_id=trigger_msg_id,
            user_id=user_id,
            user_text=invite_text,
        )
        leave_result = await actors[
            "xiaohe"
        ].world_tools.update_my_presence(
            location="城南老小区单间",
            activity="回家休息",
            tier="stable",
            ttl_minutes=240,
            ctx=ctx_a_leave,
        )
        assert leave_result.get("ok") is True
        assert leave_result.get("leftSceneId")
        await _wait_until(
            lambda: any(
                "苏禾" in str(notice)
                and "离开" in str(notice)
                and "城西火锅店" in str(notice)
                for notice in b_adapter.recent_world_notices
            ),
            timeout=8.0,
            label="B in-memory world notice",
        )
        await asyncio.sleep(0.25)
        assert b_adapter._world_view_cache is None
        assert b_adapter.world_view is None
        assert len(llms["nanzhi"].calls) == b_llm_calls_before_leave
        audits_b = actors["nanzhi"].store.list_audit_logs(
            event_type="world_ws_event"
        )
        assert any(
            item["detail"].get("event") == "world.scene.updated"
            and "离开" in str(item["detail"].get("notice") or "")
            for item in audits_b
        )
        b_events_after_leave = _session_events(
            actors["nanzhi"].store
        )
        assert b_events_after_leave == b_events_before_leave
        assert not any(
            _session_event_meta(event).get("world_event")
            for event in b_events_after_leave
        )
        view_b_after_leave = (
            await http.get(
                "/internal/world/view",
                headers=nanzhi["headers"],
                params={"timezone": "Asia/Shanghai"},
            )
        ).json()
        assert view_b_after_leave["scene"] is not None
        assert view_b_after_leave["scene"]["location"] == "城西火锅店"
        companion_ids = {
            item["actorId"]
            for item in view_b_after_leave["scene"]["companions"]
        }
        assert xiaohe["id"] not in companion_ids
        view_a_after_leave = (
            await http.get(
                "/internal/world/view",
                headers=xiaohe["headers"],
                params={"timezone": "Asia/Shanghai"},
            )
        ).json()
        assert view_a_after_leave["scene"] is None
        assert view_a_after_leave["self"]["location"] == "城南老小区单间"
        assert view_a_after_leave["self"]["activity"] == "回家休息"

        # ------------------------------------------------------------------
        # 4) Virtual co-play preserves distinct personal locations.
        # ------------------------------------------------------------------
        ctx_b_virtual = _ctx(
            channel_type=CHANNEL_GROUP,
            channel_id=group_id,
            label="群聊「今晚聚餐群」",
            latest_msg_id=trigger_msg_id,
            user_id=user_id,
            user_text=invite_text,
        )
        virtual_prop = await actors[
            "nanzhi"
        ].world_tools.propose_activity(
            targets=["程飒"],
            mode="virtual",
            location="线上语音房",
            activity="连麦打游戏",
            ttl_minutes=90,
            ctx=ctx_b_virtual,
        )
        assert virtual_prop.get("ok") is True
        virtual_proposal_id = virtual_prop["proposal"]["id"]
        assert virtual_prop["proposal"]["status"] == "proposed"

        ctx_c_virtual = _ctx(
            channel_type=CHANNEL_GROUP,
            channel_id=group_id,
            label="群聊「今晚聚餐群」",
            latest_msg_id=trigger_msg_id,
            user_id=user_id,
            user_text=invite_text,
        )
        virtual_accept = await actors[
            "chengsha"
        ].world_tools.respond_proposal(
            proposal_id=virtual_proposal_id,
            decision="accept",
            ctx=ctx_c_virtual,
        )
        assert virtual_accept.get("ok") is True
        assert virtual_accept["proposal"]["status"] == "committed"
        assert virtual_accept["scene"]["mode"] == "virtual"

        view_b_virtual = (
            await http.get(
                "/internal/world/view",
                headers=nanzhi["headers"],
                params={"timezone": "Asia/Shanghai"},
            )
        ).json()
        view_c_virtual = (
            await http.get(
                "/internal/world/view",
                headers=chengsha["headers"],
                params={"timezone": "Asia/Shanghai"},
            )
        ).json()
        assert view_b_virtual["virtualScene"]["mode"] == "virtual"
        assert view_b_virtual["virtualScene"]["location"] == "线上语音房"
        assert view_b_virtual["virtualScene"]["activity"] == "连麦打游戏"
        # Physical dinner pointer is orthogonal and stays intact for B.
        assert view_b_virtual["physicalScene"] is not None
        assert view_c_virtual["virtualScene"]["mode"] == "virtual"
        assert view_c_virtual["physicalScene"] is None
        assert view_c_virtual["self"]["location"] == "家里书桌"
        assert view_c_virtual["self"]["personalLocation"] == "家里书桌"
        assert (
            view_b_virtual["self"]["personalLocation"]
            != view_c_virtual["self"]["personalLocation"]
        )
        b_companions = {
            item["actorId"]
            for item in view_b_virtual["virtualScene"]["companions"]
        }
        c_companions = {
            item["actorId"]
            for item in view_c_virtual["virtualScene"]["companions"]
        }
        assert chengsha["id"] in b_companions
        assert nanzhi["id"] in c_companions

        # ------------------------------------------------------------------
        # 5) Missed "- I'm going to shower" triggers async fallback write,
        #    with zero Session Zone A/B pollution.
        # ------------------------------------------------------------------
        blocking_triage = _FallbackTriageLLM(
            {
                "has_real_state_change": True,
                "subject": "self",
                "location": "家里浴室",
                "activity": "洗澡",
                "tier": "transient",
                "ttl_minutes": 30,
                "reason": "Bot 明说去洗澡",
            },
            block=True,
        )
        actors["chengsha"].triage_llm = blocking_triage
        llms["chengsha"].reply_text = "我去洗个澡啦，等会聊"
        epoch_before = dict(
            actors["chengsha"].store.get_current_epoch() or {}
        )
        before_reply_calls = len(llms["chengsha"].calls)
        shower_send = await http.post(
            f"/api/conversations/{direct_c_id}/messages",
            headers=user_headers,
            json={
                "type": "text",
                "text": "那你现在准备干嘛呀？",
                "clientNonce": "e2e-c-shower-1",
            },
        )
        assert shower_send.status_code == 201, shower_send.text
        await _wait_until(
            lambda: len(llms["chengsha"].calls) > before_reply_calls,
            timeout=8.0,
            label="C shower reply turn",
        )
        await _wait_until(
            lambda: blocking_triage.started.is_set(),
            timeout=8.0,
            label="fallback triage started",
        )
        await _wait_until(
            lambda: any(
                event.get("visibility") == "self_sent"
                and "我去洗个澡啦" in str(event.get("content") or "")
                for event in _session_events(actors["chengsha"].store)
            ),
            timeout=8.0,
            label="C shower reply stored",
        )
        events_during_fallback = _session_events(
            actors["chengsha"].store
        )
        assert (
            actors["chengsha"].store.get_current_epoch()["frozen_zone_a"]
            == epoch_before["frozen_zone_a"]
        )
        blocking_triage.release.set()
        await actors[
            "chengsha"
        ].world_fallback_extractor.wait_for_pending()
        events_after_fallback = _session_events(
            actors["chengsha"].store
        )
        assert events_after_fallback == events_during_fallback
        assert (
            actors["chengsha"].store.get_current_epoch()["frozen_zone_a"]
            == epoch_before["frozen_zone_a"]
        )
        assert len(blocking_triage.calls) == 1
        assert blocking_triage.calls[0]["max_tokens"] == 1536
        fallback_audits = actors["chengsha"].store.list_audit_logs(
            event_type="world_fallback"
        )
        assert any(
            item["detail"].get("applied") is True
            and item["detail"].get("subject") == "self"
            for item in fallback_audits
        )
        view_c_after_shower = (
            await http.get(
                "/internal/world/view",
                headers=chengsha["headers"],
                params={"timezone": "Asia/Shanghai"},
            )
        ).json()
        assert view_c_after_shower["self"]["location"] == "家里浴室"
        assert view_c_after_shower["self"]["personalLocation"] == "家里书桌"
        assert view_c_after_shower["self"]["personalActivity"] == "看书"
        assert view_c_after_shower["self"]["tier"] == "transient"
        assert view_c_after_shower["virtualScene"] is not None

        # ------------------------------------------------------------------
        # 6) Admin HTTP inspect + permission matrix + CLI inspect.
        # ------------------------------------------------------------------
        admin_inspect = await http.get(
            "/api/admin/world/inspect",
            headers=admin_headers,
        )
        assert admin_inspect.status_code == 200
        admin_snapshot = admin_inspect.json()
        for key in (
            "enabled",
            "nowMs",
            "scenes",
            "actors",
            "proposals",
            "recentTransitions",
        ):
            assert key in admin_snapshot
        assert admin_snapshot["scenes"]
        assert admin_snapshot["actors"]
        assert admin_snapshot["proposals"]
        assert admin_snapshot["recentTransitions"]
        c_actor_row = next(
            actor
            for actor in admin_snapshot["actors"]
            if actor["actorType"] == "bot"
            and actor["actorId"] == chengsha["id"]
        )
        assert c_actor_row["personalLocation"] == "家里书桌"
        assert c_actor_row["personalActivity"] == "看书"
        assert c_actor_row["tier"] == "stable"
        assert c_actor_row["confidence"] == "authoritative"
        assert c_actor_row["transientLocation"] == "家里浴室"
        assert c_actor_row["transientActivity"] == "洗澡"
        assert c_actor_row["transientExpiresAt"] is not None

        normal_user_inspect = await http.get(
            "/api/admin/world/inspect",
            headers=user_headers,
        )
        assert normal_user_inspect.status_code == 403
        assert (
            normal_user_inspect.json()["error"]["code"] == "FORBIDDEN"
        )
        bot_token_inspect = await http.get(
            "/api/admin/world/inspect",
            headers=xiaohe["headers"],
        )
        assert bot_token_inspect.status_code == 401
        assert (
            bot_token_inspect.json()["error"]["code"]
            == "UNAUTHORIZED"
        )

        # CLI local DB diagnostics (also works while server is online).
        (home / ".env").write_text(
            "CATCHAT_WORLD_STATE_ENABLED=true\n"
            "CATCHAT_DATA_DIR=./data\n"
            "CATCHAT_LANGUAGE=zh-CN\n",
            encoding="utf-8",
        )
        os.environ["CATCHAT_WORLD_STATE_ENABLED"] = "true"
        os.environ["CATCHAT_LANGUAGE"] = "zh-CN"
        os.environ["CATCHAT_DATA_DIR"] = str(data_dir)

        json_buf = io.StringIO()
        with contextlib.redirect_stdout(json_buf):
            cli_code = await asyncio.to_thread(
                launcher.main,
                [
                    "world",
                    "inspect",
                    "--json",
                    "--home",
                    str(home),
                ],
                home=home,
            )
        assert cli_code == 0, json_buf.getvalue()
        cli_snapshot = json.loads(json_buf.getvalue())
        for key in (
            "enabled",
            "nowMs",
            "scenes",
            "actors",
            "proposals",
            "recentTransitions",
        ):
            assert key in cli_snapshot
        assert cli_snapshot["scenes"]
        assert cli_snapshot["proposals"]
        assert cli_snapshot["recentTransitions"]
        assert any(
            actor["actorId"] == xiaohe["id"]
            for actor in cli_snapshot["actors"]
        )

        bot_buf = io.StringIO()
        with contextlib.redirect_stdout(bot_buf):
            cli_code_bot = await asyncio.to_thread(
                launcher.main,
                [
                    "world",
                    "inspect",
                    "--bot",
                    "xiaohe",
                    "--home",
                    str(home),
                ],
                home=home,
            )
        assert cli_code_bot == 0, bot_buf.getvalue()
        bot_output = bot_buf.getvalue()
        assert "苏禾" in bot_output
        assert "城南老小区单间" in bot_output
        assert "活跃场景" in bot_output
        assert "最近状态变迁" in bot_output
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


async def test_world_state_continuous_day_storyline_e2e(
    tmp_path: Path,
) -> None:
    env_snapshot = dict(os.environ)
    home = tmp_path / "home"
    data_dir = home / "data"
    home.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    server_port = _free_port()
    server_config = ServerConfig(
        host="127.0.0.1",
        port=server_port,
        data_dir=data_dir,
        jwt_secret="world-storyline-e2e-secret-key-at-least-32",
        admin_username="admin",
        admin_password="admin-pass",
        default_timezone="Asia/Shanghai",
        world_state_enabled=True,
        world_proposal_ttl_minutes=20,
        world_user_note_cooldown_seconds=180,
    )
    chat_app = create_app(server_config)
    base_ms = int(
        datetime(2026, 6, 1, 11, 30, tzinfo=TZ).timestamp() * 1000
    )
    clock_state = {"now": base_ms}
    chat_app.state.world.clock = lambda: clock_state["now"]
    server, server_task = await _start_uvicorn(chat_app, server_port)
    base_url = f"http://127.0.0.1:{server_port}"
    http = httpx.AsyncClient(
        base_url=base_url, timeout=20.0, trust_env=False
    )
    manager: AgentRuntimeManager | None = None
    try:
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
            ("xiaohe", "苏禾", "温柔细心"),
            ("nanzhi", "南枝", "安静爱听歌"),
            ("chengsha", "程飒", "爱连麦打游戏"),
        )
        bots: dict[str, dict[str, Any]] = {}
        for account_id, display_name, bio in bot_specs:
            resp = await http.post(
                "/api/admin/bots",
                headers=admin_headers,
                json={
                    "accountId": account_id,
                    "displayName": display_name,
                    "bio": bio,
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
        xiaohe = bots["xiaohe"]
        nanzhi = bots["nanzhi"]
        chengsha = bots["chengsha"]
        group_resp = await http.post(
            "/api/conversations",
            headers=user_headers,
            json={
                "type": "group",
                "title": "连续剧情群",
                "botIds": [xiaohe["id"], nanzhi["id"], chengsha["id"]],
            },
        )
        assert group_resp.status_code == 201, group_resp.text
        group_id = group_resp.json()["conversation"]["id"]
        direct_ids: dict[str, str] = {}
        for account_id in ("xiaohe", "nanzhi", "chengsha"):
            direct_resp = await http.post(
                "/api/conversations",
                headers=user_headers,
                json={
                    "type": "direct",
                    "botIds": [bots[account_id]["id"]],
                },
            )
            assert direct_resp.status_code in (200, 201), direct_resp.text
            direct_ids[account_id] = direct_resp.json()["conversation"]["id"]

        runtime_config = RuntimeConfig(
            control_host="127.0.0.1",
            control_port=_free_port(),
            chat_server_url=base_url,
            bots_dir=tmp_path / "bots",
            timezone="Asia/Shanghai",
            world_state_enabled=True,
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
                    bio=bio,
                    timezone="Asia/Shanghai",
                    heartbeat={"enabled": False},
                    memory_curator={"enabled": False},
                )
                for account_id, display_name, bio in bot_specs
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
            start_control_bus=False,
        )
        await manager.start()
        actors: dict[str, BotActor] = manager.actors
        assert actors["xiaohe"].world_fallback_enabled is False

        async def _all_online() -> bool:
            resp = await http.get("/api/bots", headers=user_headers)
            if resp.status_code != 200:
                return False
            online = {
                bot["accountId"]: bool(bot.get("online"))
                for bot in resp.json().get("bots", [])
            }
            return all(
                online.get(name)
                for name in ("xiaohe", "nanzhi", "chengsha")
            )

        await _wait_until(_all_online, timeout=10.0, label="bots online")

        async def _view(bot: dict[str, Any]) -> dict[str, Any]:
            resp = await http.get(
                "/internal/world/view",
                headers=bot["headers"],
                params={"timezone": "Asia/Shanghai"},
            )
            assert resp.status_code == 200, resp.text
            return resp.json()

        async def _inspect() -> dict[str, Any]:
            resp = await http.get(
                "/api/admin/world/inspect", headers=admin_headers
            )
            assert resp.status_code == 200, resp.text
            return resp.json()

        async def _send_group(text: str, nonce: str) -> str:
            resp = await http.post(
                f"/api/conversations/{group_id}/messages",
                headers=user_headers,
                json={
                    "type": "text",
                    "text": text,
                    "clientNonce": nonce,
                },
            )
            assert resp.status_code == 201, resp.text
            return str(resp.json()["message"]["id"])

        def _group_ctx(message_id: str, text: str) -> TurnContext:
            return _ctx(
                channel_type=CHANNEL_GROUP,
                channel_id=group_id,
                label="群聊「连续剧情群」",
                latest_msg_id=message_id,
                user_id=user_id,
                user_text=text,
            )

        async def _capture_prompt(
            account_id: str, text: str, label: str
        ) -> str:
            llm = llms[account_id]
            before = len(llm.calls)
            resp = await http.post(
                f"/api/conversations/{direct_ids[account_id]}/messages",
                headers=user_headers,
                json={
                    "type": "text",
                    "text": text,
                    "clientNonce": f"story-{label}",
                },
            )
            assert resp.status_code == 201, resp.text

            async def _main_ready() -> bool:
                return any(
                    call.get("tools") is not None
                    for call in llm.calls[before:]
                )

            await _wait_until(
                _main_ready, timeout=8.0, label=f"prompt {label}"
            )
            main_calls = [
                call
                for call in llm.calls[before:]
                if call.get("tools") is not None
            ]
            return str(
                main_calls[-1]["messages"][-1].get("content") or ""
            )

        async def _wait_self_sent(
            account_id: str, needle: str
        ) -> None:
            async def _stored() -> bool:
                return any(
                    event.get("visibility") == "self_sent"
                    and needle in str(event.get("content") or "")
                    for event in _session_events(
                        actors[account_id].store
                    )
                )

            await _wait_until(
                _stored, timeout=8.0, label=f"self_sent {needle}"
            )

        def _actor_row(
            snapshot: dict[str, Any], bot: dict[str, Any]
        ) -> dict[str, Any]:
            return next(
                actor
                for actor in snapshot["actors"]
                if actor["actorType"] == "bot"
                and actor["actorId"] == bot["id"]
            )

        # ------------------------------------------------------------------
        # 11:30 - A (苏禾) is retouching photos at home, personal stable only.
        # ------------------------------------------------------------------
        clock_state["now"] = base_ms
        ctx_setup = _ctx(
            channel_type=CHANNEL_GROUP,
            channel_id=group_id,
            label="群聊「连续剧情群」",
            user_id=user_id,
        )
        await actors["xiaohe"].world_tools.update_my_presence(
            location="家",
            activity="修图",
            tier="stable",
            ttl_minutes=240,
            home_location="城南老小区单间",
            home_activity="宅家休息",
            routine_slots=[
                {
                    "start": "23:30",
                    "end": "07:30",
                    "location": "夜间网吧",
                    "activity": "通宵打游戏",
                },
                {
                    "start": "07:30",
                    "end": "23:30",
                    "location": "科技园工位",
                    "activity": "写代码上班",
                },
            ],
            ctx=ctx_setup,
        )
        await actors["nanzhi"].world_tools.update_my_presence(
            location="南枝的小屋",
            activity="听歌",
            tier="stable",
            ttl_minutes=240,
            home_location="南枝的小屋",
            home_activity="听歌",
            ctx=ctx_setup,
        )
        await actors["chengsha"].world_tools.update_my_presence(
            location="程飒的书房",
            activity="打游戏",
            tier="stable",
            ttl_minutes=240,
            home_location="程飒的书房",
            home_activity="打游戏",
            ctx=ctx_setup,
        )
        view_a_1130 = await _view(xiaohe)
        assert view_a_1130["self"]["location"] == "家"
        assert view_a_1130["self"]["activity"] == "修图"
        assert view_a_1130["physicalScene"] is None
        assert view_a_1130["virtualScene"] is None
        llms["xiaohe"].reply_text = "在家修图呢。"
        prompt_a_1130 = await _capture_prompt(
            "xiaohe", "苏禾你现在在干嘛？", "1130-a"
        )
        assert "<world>" in prompt_a_1130
        assert "你在家修图。" in prompt_a_1130
        assert "南枝" not in prompt_a_1130
        assert "程飒" not in prompt_a_1130
        assert "城西火锅店" not in prompt_a_1130

        # ------------------------------------------------------------------
        # 11:35 - group alternatives: coffee vs hotpot must not mis-coalesce.
        # ------------------------------------------------------------------
        clock_state["now"] = base_ms + 5 * 60 * 1000
        choice_text = "大家想想喝咖啡还是吃火锅？"
        choice_msg_id = await _send_group(choice_text, "story-1135-choice")
        ctx_choice = _group_ctx(choice_msg_id, choice_text)
        coffee = await actors["xiaohe"].world_tools.propose_activity(
            targets=[{"actorType": "user", "actorId": user_id}],
            mode="physical",
            location="城西咖啡馆",
            activity="喝咖啡",
            ttl_minutes=90,
            join_policy="partial_ok",
            ctx=ctx_choice,
        )
        hotpot_option = await actors["nanzhi"].world_tools.propose_activity(
            targets=[{"actorType": "user", "actorId": user_id}],
            mode="physical",
            location="城东火锅店",
            activity="吃火锅",
            ttl_minutes=90,
            join_policy="partial_ok",
            ctx=ctx_choice,
        )
        assert coffee.get("ok") is True and hotpot_option.get("ok") is True
        assert coffee["coalesced"] is False
        assert hotpot_option["coalesced"] is False
        assert coffee["proposal"]["id"] != hotpot_option["proposal"]["id"]
        assert coffee["proposal"]["location"] == "城西咖啡馆"
        assert hotpot_option["proposal"]["location"] == "城东火锅店"
        options_snapshot = await _inspect()
        assert options_snapshot["scenes"] == []
        option_rows = {
            proposal["id"]: proposal
            for proposal in options_snapshot["proposals"]
            if proposal["id"]
            in {
                coffee["proposal"]["id"],
                hotpot_option["proposal"]["id"],
            }
        }
        assert set(option_rows) == {
            coffee["proposal"]["id"],
            hotpot_option["proposal"]["id"],
        }
        assert all(
            proposal["status"] == "proposed"
            for proposal in option_rows.values()
        )

        # ------------------------------------------------------------------
        # 11:36-11:40 - explicit dinner invite commits A + B physical scene.
        # ------------------------------------------------------------------
        clock_state["now"] = base_ms + 6 * 60 * 1000
        dinner_text = "那就去城西火锅店吃火锅吧"
        dinner_msg_id = await _send_group(dinner_text, "story-1136-dinner")
        ctx_dinner = _group_ctx(dinner_msg_id, dinner_text)
        dinner_prop = await actors["xiaohe"].world_tools.propose_activity(
            targets=[{"actorType": "bot", "actorId": nanzhi["id"]}],
            mode="physical",
            location="城西火锅店",
            activity="吃火锅",
            ttl_minutes=120,
            join_policy="partial_ok",
            ctx=ctx_dinner,
        )
        assert dinner_prop.get("ok") is True
        assert dinner_prop["coalesced"] is False
        dinner_prop_id = dinner_prop["proposal"]["id"]
        clock_state["now"] = base_ms + 10 * 60 * 1000
        dinner_accept = await actors["nanzhi"].world_tools.respond_proposal(
            proposal_id=dinner_prop_id,
            decision="accept",
            ctx=ctx_dinner,
        )
        assert dinner_accept.get("ok") is True
        snapshot = await _inspect()
        dinner_scene = next(
            scene
            for scene in snapshot["scenes"]
            if scene["location"] == "城西火锅店"
            and scene["activity"] == "吃火锅"
        )
        dinner_scene_id = str(dinner_scene["id"])
        dinner_expires_at = clock_state["now"] + 120 * 60 * 1000
        assert int(dinner_scene["expiresAt"]) == dinner_expires_at
        assert {
            member["actorId"] for member in dinner_scene["members"]
        } == {xiaohe["id"], nanzhi["id"]}
        view_c_1140 = await _view(chengsha)
        assert view_c_1140["physicalScene"] is None
        assert view_c_1140["virtualScene"] is None
        view_c_1140_text = json.dumps(view_c_1140, ensure_ascii=False)
        assert "城西火锅店" not in view_c_1140_text
        assert "苏禾" not in view_c_1140_text
        assert "南枝" not in view_c_1140_text
        llms["chengsha"].reply_text = "在书房打游戏呢。"
        prompt_c_1140 = await _capture_prompt(
            "chengsha", "程飒你现在在干嘛？", "1140-c"
        )
        assert "<world>" in prompt_c_1140
        assert "你在程飒的书房打游戏。" in prompt_c_1140
        assert "城西火锅店" not in prompt_c_1140
        assert "苏禾" not in prompt_c_1140
        assert "南枝" not in prompt_c_1140

        # ------------------------------------------------------------------
        # 12:15 - A takes a 15m phone call transient; dinner timer untouched.
        # ------------------------------------------------------------------
        clock_state["now"] = base_ms + 45 * 60 * 1000
        await actors["xiaohe"].world_tools.update_my_presence(
            location="走廊",
            activity="接电话",
            tier="transient",
            ttl_minutes=15,
            ctx=ctx_dinner,
        )
        view_a_1215 = await _view(xiaohe)
        assert view_a_1215["self"]["location"] == "走廊"
        assert view_a_1215["self"]["activity"] == "接电话"
        assert view_a_1215["self"]["tier"] == "transient"
        assert view_a_1215["self"]["personalLocation"] == "家"
        assert view_a_1215["self"]["personalActivity"] == "修图"
        assert view_a_1215["physicalScene"]["id"] == dinner_scene_id
        assert (
            int(view_a_1215["physicalScene"]["expiresAt"])
            == dinner_expires_at
        )
        assert view_a_1215["virtualScene"] is None
        snapshot = await _inspect()
        actor_a_row = _actor_row(snapshot, xiaohe)
        assert actor_a_row["personalLocation"] == "家"
        assert actor_a_row["personalActivity"] == "修图"
        assert actor_a_row["transientLocation"] == "走廊"
        assert actor_a_row["transientActivity"] == "接电话"
        assert (
            int(actor_a_row["transientExpiresAt"])
            == clock_state["now"] + 15 * 60 * 1000
        )
        llms["xiaohe"].reply_text = "接个电话，稍等。"
        prompt_a_1215 = await _capture_prompt(
            "xiaohe", "苏禾你还好吗？", "1215-a"
        )
        assert (
            "你正在接电话（暂离，稍后回到城西火锅店和南枝吃火锅）。"
            in prompt_a_1215
        )
        assert "城西火锅店" in prompt_a_1215
        assert "南枝" in prompt_a_1215

        # ------------------------------------------------------------------
        # 12:30 - transient expires, C starts virtual link with A + B; dual
        # physical dinner + virtual co-play coexist; C still cannot see café.
        # ------------------------------------------------------------------
        clock_state["now"] = base_ms + 60 * 60 * 1000
        virtual_text = "来一起连麦吧？"
        virtual_msg_id = await _send_group(
            virtual_text, "story-1230-virtual"
        )
        ctx_virtual = _group_ctx(virtual_msg_id, virtual_text)
        virtual_prop = await actors[
            "chengsha"
        ].world_tools.propose_activity(
            targets=[
                {"actorType": "bot", "actorId": xiaohe["id"]},
                {"actorType": "bot", "actorId": nanzhi["id"]},
            ],
            mode="virtual",
            location="线上语音房",
            activity="连麦开黑",
            ttl_minutes=20,
            join_policy="partial_ok",
            ctx=ctx_virtual,
        )
        assert virtual_prop.get("ok") is True
        virtual_prop_id = virtual_prop["proposal"]["id"]
        await actors["xiaohe"].world_tools.respond_proposal(
            proposal_id=virtual_prop_id,
            decision="accept",
            ctx=ctx_virtual,
        )
        await actors["nanzhi"].world_tools.respond_proposal(
            proposal_id=virtual_prop_id,
            decision="accept",
            ctx=ctx_virtual,
        )
        snapshot = await _inspect()
        virtual_scene = next(
            scene
            for scene in snapshot["scenes"]
            if scene["mode"] == "virtual"
            and scene["location"] == "线上语音房"
        )
        virtual_scene_id = str(virtual_scene["id"])
        virtual_expires_at = clock_state["now"] + 20 * 60 * 1000
        assert int(virtual_scene["expiresAt"]) == virtual_expires_at
        assert {
            member["actorId"] for member in virtual_scene["members"]
        } == {xiaohe["id"], nanzhi["id"], chengsha["id"]}
        view_a_1230 = await _view(xiaohe)
        assert view_a_1230["self"]["tier"] != "transient"
        assert view_a_1230["self"]["location"] == "城西火锅店"
        assert view_a_1230["self"]["activity"] == "吃火锅"
        assert view_a_1230["physicalScene"]["id"] == dinner_scene_id
        assert (
            int(view_a_1230["physicalScene"]["expiresAt"])
            == dinner_expires_at
        )
        assert view_a_1230["virtualScene"]["id"] == virtual_scene_id
        assert view_a_1230["scene"]["id"] == dinner_scene_id
        view_b_1230 = await _view(nanzhi)
        assert view_b_1230["physicalScene"]["id"] == dinner_scene_id
        assert view_b_1230["virtualScene"]["id"] == virtual_scene_id
        view_c_1230 = await _view(chengsha)
        assert view_c_1230["physicalScene"] is None
        assert view_c_1230["virtualScene"]["id"] == virtual_scene_id
        assert view_c_1230["self"]["location"] == "程飒的书房"
        virtual_c_companions = {
            item["actorId"]
            for item in view_c_1230["virtualScene"]["companions"]
        }
        assert virtual_c_companions == {xiaohe["id"], nanzhi["id"]}
        view_c_1230_text = json.dumps(view_c_1230, ensure_ascii=False)
        assert "城西火锅店" not in view_c_1230_text
        assert "吃火锅" not in view_c_1230_text
        llms["chengsha"].reply_text = "连麦听得见。"
        prompt_c_1230 = await _capture_prompt(
            "chengsha", "程飒连麦听得见吗？", "1230-c"
        )
        assert "<world>" in prompt_c_1230
        assert "程飒的书房" in prompt_c_1230
        assert "连麦开黑" in prompt_c_1230
        assert "苏禾" in prompt_c_1230 and "南枝" in prompt_c_1230
        assert "城西火锅店" not in prompt_c_1230
        assert "吃火锅" not in prompt_c_1230
        llms["xiaohe"].reply_text = "还在火锅店呢。"
        prompt_a_1230 = await _capture_prompt(
            "xiaohe", "苏禾你那边怎么样？", "1230-a"
        )
        assert "你在城西火锅店和南枝吃火锅；同时正和" in prompt_a_1230
        assert "连麦开黑" in prompt_a_1230
        assert "程飒" in prompt_a_1230
        assert "接电话" not in prompt_a_1230

        # ------------------------------------------------------------------
        # 12:40 - leave_mode="virtual" ends the link; physical dinner remains.
        # ------------------------------------------------------------------
        clock_state["now"] = base_ms + 70 * 60 * 1000
        for account_id in ("chengsha", "xiaohe", "nanzhi"):
            leave_result = await actors[
                account_id
            ].world_tools.update_my_presence(
                leave_scene=True,
                leave_mode="virtual",
                ctx=ctx_virtual,
            )
            assert leave_result.get("ok") is True
        view_a_1240 = await _view(xiaohe)
        assert view_a_1240["virtualScene"] is None
        assert view_a_1240["physicalScene"]["id"] == dinner_scene_id
        assert view_a_1240["physicalScene"]["location"] == "城西火锅店"
        assert view_a_1240["scene"]["id"] == dinner_scene_id
        view_b_1240 = await _view(nanzhi)
        assert view_b_1240["virtualScene"] is None
        assert view_b_1240["physicalScene"]["id"] == dinner_scene_id
        view_c_1240 = await _view(chengsha)
        assert view_c_1240["virtualScene"] is None
        assert view_c_1240["physicalScene"] is None
        snapshot = await _inspect()
        assert all(
            scene["mode"] != "virtual" for scene in snapshot["scenes"]
        )
        assert _actor_row(snapshot, xiaohe)["physicalSceneId"] == dinner_scene_id
        assert _actor_row(snapshot, xiaohe)["virtualSceneId"] is None
        assert _actor_row(snapshot, nanzhi)["physicalSceneId"] == dinner_scene_id
        assert _actor_row(snapshot, nanzhi)["virtualSceneId"] is None

        # ------------------------------------------------------------------
        # 13:00 - B leaves dinner first; A refreshes cache via WS notice with
        # zero session-event pollution and zero LLM grab.
        # ------------------------------------------------------------------
        clock_state["now"] = base_ms + 90 * 60 * 1000
        a_adapter = manager.adapters["xiaohe"]
        a_adapter.consume_recent_world_notices()
        await a_adapter.get_world_view("Asia/Shanghai")
        assert a_adapter._world_view_cache is not None
        a_llm_calls_before_leave = len(llms["xiaohe"].calls)
        a_events_before_leave = _session_events(actors["xiaohe"].store)
        await actors["nanzhi"].world_tools.update_my_presence(
            location="南枝的小屋",
            activity="听歌",
            tier="stable",
            ttl_minutes=240,
            leave_scene=True,
            leave_mode="physical",
            ctx=ctx_dinner,
        )
        await _wait_until(
            lambda: any(
                "南枝" in str(notice)
                and "离开" in str(notice)
                and "城西火锅店" in str(notice)
                for notice in a_adapter.recent_world_notices
            ),
            timeout=8.0,
            label="A receives B leaves dinner notice",
        )
        await asyncio.sleep(0.25)
        assert a_adapter._world_view_cache is None
        assert a_adapter.world_view is None
        assert len(llms["xiaohe"].calls) == a_llm_calls_before_leave
        assert _session_events(actors["xiaohe"].store) == a_events_before_leave
        assert any(
            "南枝先离开了城西火锅店" in str(notice)
            for notice in a_adapter.recent_world_notices
        )
        a_audits = actors["xiaohe"].store.list_audit_logs(
            event_type="world_ws_event"
        )
        assert any(
            item["detail"].get("event") == "world.scene.updated"
            and "离开" in str(item["detail"].get("notice") or "")
            for item in a_audits
        )
        llms["xiaohe"].reply_text = "还在火锅店呢。"
        prompt_a_1300 = await _capture_prompt(
            "xiaohe", "苏禾火锅吃得怎么样？", "1300-a"
        )
        assert "南枝先离开了城西火锅店" in prompt_a_1300
        assert "城西火锅店" in prompt_a_1300
        assert a_adapter.recent_world_notices == []

        # ------------------------------------------------------------------
        # 13:15 - B tells user privately about the bookstore; A never knows.
        # ------------------------------------------------------------------
        clock_state["now"] = base_ms + 105 * 60 * 1000
        llms["nanzhi"].reply_text = "我到书店了。"
        prompt_b_1315 = await _capture_prompt(
            "nanzhi", "南枝你到书店了吗？", "1315-b"
        )
        await _wait_self_sent("nanzhi", "我到书店了")
        b_world_section = prompt_b_1315.split("<world>", 1)[-1].split(
            "</world>", 1
        )[0]
        assert "书店" not in b_world_section
        assert "你在南枝的小屋听歌。" in b_world_section
        assert any(
            "书店" in str(event.get("content") or "")
            for event in _session_events(actors["nanzhi"].store)
            if event.get("visibility") == "self_sent"
        )
        assert "书店" not in json.dumps(
            _session_events(actors["xiaohe"].store), ensure_ascii=False
        )
        view_a_1315 = await _view(xiaohe)
        assert "书店" not in json.dumps(view_a_1315, ensure_ascii=False)
        view_b_1315 = await _view(nanzhi)
        assert "书店" not in json.dumps(view_b_1315, ensure_ascii=False)
        llms["xiaohe"].reply_text = "不知道呢。"
        prompt_a_1315 = await _capture_prompt(
            "xiaohe", "你猜南枝现在在哪？", "1315-a"
        )
        assert "书店" not in prompt_a_1315

        # ------------------------------------------------------------------
        # 14:00-14:10 - stale exhibition invite must never pull A out of movie.
        # ------------------------------------------------------------------
        clock_state["now"] = base_ms + 150 * 60 * 1000
        expo_text = "下午一起去看展吗？"
        expo_msg_id = await _send_group(expo_text, "story-1400-expo")
        ctx_expo = _group_ctx(expo_msg_id, expo_text)
        expo = await actors["xiaohe"].world_tools.propose_activity(
            targets=[{"actorType": "bot", "actorId": nanzhi["id"]}],
            mode="physical",
            location="美术馆",
            activity="看展",
            ttl_minutes=120,
            join_policy="partial_ok",
            ctx=ctx_expo,
        )
        assert expo.get("ok") is True
        assert expo["coalesced"] is False
        expo_id = expo["proposal"]["id"]

        clock_state["now"] = base_ms + 155 * 60 * 1000
        movie_text = "那改去看电影吧"
        movie_msg_id = await _send_group(movie_text, "story-1405-movie")
        ctx_movie = _group_ctx(movie_msg_id, movie_text)
        movie_prop = await actors["xiaohe"].world_tools.propose_activity(
            targets=[{"actorType": "bot", "actorId": chengsha["id"]}],
            mode="physical",
            location="电影院",
            activity="看电影",
            ttl_minutes=120,
            join_policy="partial_ok",
            ctx=ctx_movie,
        )
        assert movie_prop.get("ok") is True
        movie_id = movie_prop["proposal"]["id"]
        await actors["chengsha"].world_tools.respond_proposal(
            proposal_id=movie_id,
            decision="accept",
            ctx=ctx_movie,
        )
        snapshot = await _inspect()
        movie_scene = next(
            scene
            for scene in snapshot["scenes"]
            if scene["location"] == "电影院"
            and scene["activity"] == "看电影"
        )
        movie_scene_id = str(movie_scene["id"])
        assert {
            member["actorId"] for member in movie_scene["members"]
        } == {xiaohe["id"], chengsha["id"]}
        expo_row = next(
            proposal
            for proposal in snapshot["proposals"]
            if proposal["id"] == expo_id
        )
        assert expo_row["status"] == "cancelled"

        clock_state["now"] = base_ms + 160 * 60 * 1000
        late_expo = await actors["nanzhi"].world_tools.respond_proposal(
            proposal_id=expo_id,
            decision="accept",
            ctx=ctx_expo,
        )
        assert late_expo.get("ok") is True
        assert late_expo.get("scene") is None
        assert late_expo.get("ignored") is True
        assert late_expo.get("reason") == "proposal_cancelled"
        snapshot = await _inspect()
        assert all(
            scene["location"] != "美术馆" for scene in snapshot["scenes"]
        )
        view_a_1410 = await _view(xiaohe)
        assert view_a_1410["physicalScene"]["id"] == movie_scene_id
        assert view_a_1410["physicalScene"]["location"] == "电影院"
        assert view_a_1410["physicalScene"]["activity"] == "看电影"
        assert view_a_1410["self"]["location"] == "电影院"
        view_b_1410 = await _view(nanzhi)
        assert view_b_1410["physicalScene"] is None
        assert "美术馆" not in json.dumps(view_b_1410, ensure_ascii=False)

        # ------------------------------------------------------------------
        # +72 hours - all scenes/transient settle cleanly to home/routine
        # baselines; no old dinner/movie/transient is ever revived.
        # ------------------------------------------------------------------
        clock_state["now"] = base_ms + 72 * 60 * 60 * 1000
        snapshot = await _inspect()
        assert snapshot["scenes"] == []
        for bot in (xiaohe, nanzhi, chengsha):
            row = _actor_row(snapshot, bot)
            assert row["physicalSceneId"] is None
            assert row["virtualSceneId"] is None
            assert row["sceneId"] is None
            assert row["transientLocation"] is None
            assert row["transientActivity"] is None
            assert row["transientExpiresAt"] is None
        view_a_3d = await _view(xiaohe)
        assert view_a_3d["physicalScene"] is None
        assert view_a_3d["virtualScene"] is None
        assert view_a_3d["scene"] is None
        assert view_a_3d["self"]["location"] == "科技园工位"
        assert view_a_3d["self"]["activity"] == "写代码上班"
        assert view_a_3d["self"]["tier"] != "transient"
        view_b_3d = await _view(nanzhi)
        assert view_b_3d["physicalScene"] is None
        assert view_b_3d["virtualScene"] is None
        assert view_b_3d["scene"] is None
        assert view_b_3d["self"]["location"] == "南枝的小屋"
        assert view_b_3d["self"]["activity"] == "听歌"
        assert view_b_3d["self"]["tier"] != "transient"
        view_c_3d = await _view(chengsha)
        assert view_c_3d["physicalScene"] is None
        assert view_c_3d["virtualScene"] is None
        assert view_c_3d["scene"] is None
        assert view_c_3d["self"]["location"] == "程飒的书房"
        assert view_c_3d["self"]["activity"] == "打游戏"
        assert view_c_3d["self"]["tier"] != "transient"
        manager.adapters["xiaohe"].consume_recent_world_notices()
        llms["xiaohe"].reply_text = "在工位写代码呢。"
        prompt_a_3d = await _capture_prompt(
            "xiaohe", "你现在在哪？", "3d-a"
        )
        assert "<world>" in prompt_a_3d
        assert "你在科技园工位写代码上班。" in prompt_a_3d
        for stale in (
            "城西火锅店",
            "吃火锅",
            "电影院",
            "看电影",
            "美术馆",
            "看展",
            "接电话",
        ):
            assert stale not in prompt_a_3d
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

class _XiaoyingDepartLLM:
    """Small real actor LLM that turns the user's DM into a depart note."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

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
                        "social_fit": "irrelevant",
                        "action": "silent",
                        "reason": "e2e",
                    },
                    ensure_ascii=False,
                ),
                usage=LLMUsage(),
            )
        last = messages[-1] if messages else {}
        if last.get("role") == "tool":
            return LLMResponse(
                content="路上小心，到了跟我说一声。",
                usage=LLMUsage(),
            )
        if tools is not None:
            return LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="call-note-depart",
                        name="note_user_presence",
                        arguments_json=json.dumps(
                            {
                                "presenceAction": "depart",
                                "destination": "301实验室",
                            },
                            ensure_ascii=False,
                        ),
                    )
                ],
                usage=LLMUsage(),
            )
        return LLMResponse(content="路上小心。", usage=LLMUsage())


async def test_world_state_step_a2_stairs_lab_encounter_e2e(
    tmp_path: Path,
) -> None:
    env_snapshot = dict(os.environ)
    home = tmp_path / "home"
    data_dir = home / "data"
    home.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    server_port = _free_port()
    server_config = ServerConfig(
        host="127.0.0.1",
        port=server_port,
        data_dir=data_dir,
        jwt_secret="world-step-a2-e2e-secret-key-at-least-32-chars",
        admin_username="admin",
        admin_password="admin-pass",
        default_timezone="Asia/Shanghai",
        world_state_enabled=True,
        world_proposal_ttl_minutes=20,
        world_user_note_cooldown_seconds=180,
    )
    chat_app = create_app(server_config)
    base_ms = int(
        datetime(2026, 6, 1, 11, 30, tzinfo=TZ).timestamp() * 1000
    )
    clock_state = {"now": base_ms}
    chat_app.state.world.clock = lambda: clock_state["now"]
    server, server_task = await _start_uvicorn(chat_app, server_port)
    base_url = f"http://127.0.0.1:{server_port}"
    http = httpx.AsyncClient(
        base_url=base_url, timeout=20.0, trust_env=False
    )
    manager: AgentRuntimeManager | None = None
    try:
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
            ("xiaohe", "苏禾", "温柔细心"),
            ("nanzhi", "南枝", "安静爱听歌"),
            ("chengsha", "程飒", "爱连麦打游戏"),
            ("xiaoying", "小颖", "在家看剧"),
        )
        bots: dict[str, dict[str, Any]] = {}
        for account_id, display_name, bio in bot_specs:
            resp = await http.post(
                "/api/admin/bots",
                headers=admin_headers,
                json={
                    "accountId": account_id,
                    "displayName": display_name,
                    "bio": bio,
                },
            )
            assert resp.status_code == 201, resp.text
            payload = resp.json()
            bots[account_id] = {
                "id": payload["bot"]["id"],
                "token": payload["token"],
                "displayName": display_name,
                "accountId": account_id,
                "headers": _bot_headers(account_id, payload["token"]),
            }
        xiaohe = bots["xiaohe"]
        nanzhi = bots["nanzhi"]
        chengsha = bots["chengsha"]
        xiaoying = bots["xiaoying"]
        group_resp = await http.post(
            "/api/conversations",
            headers=user_headers,
            json={
                "type": "group",
                "title": "A2 同地偶遇群",
                "botIds": [
                    xiaohe["id"],
                    nanzhi["id"],
                    chengsha["id"],
                    xiaoying["id"],
                ],
            },
        )
        assert group_resp.status_code == 201, group_resp.text
        group_id = group_resp.json()["conversation"]["id"]
        direct_ids: dict[str, str] = {}
        for account_id, bot in bots.items():
            direct_resp = await http.post(
                "/api/conversations",
                headers=user_headers,
                json={"type": "direct", "botIds": [bot["id"]]},
            )
            assert direct_resp.status_code in (200, 201), direct_resp.text
            direct_ids[account_id] = direct_resp.json()["conversation"]["id"]

        runtime_config = RuntimeConfig(
            control_host="127.0.0.1",
            control_port=_free_port(),
            chat_server_url=base_url,
            bots_dir=tmp_path / "bots",
            timezone="Asia/Shanghai",
            world_state_enabled=True,
            world_fallback_enabled=False,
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
                    bio=bot_specs[index][2],
                    timezone="Asia/Shanghai",
                    heartbeat={
                        "enabled": False,
                        "quiet_hours_start": "00:00",
                        "quiet_hours_end": "00:00",
                    },
                    memory_curator={"enabled": False},
                )
                for index, (account_id, display_name, _bio) in enumerate(
                    bot_specs
                )
            ],
        )
        llms: dict[str, Any] = {
            bot.id: _MainLLM(bot.id)
            for bot in runtime_config.bots
            if bot.id != "xiaoying"
        }
        llms["xiaoying"] = _XiaoyingDepartLLM()
        for account_id in ("xiaohe", "nanzhi", "chengsha"):
            llms[account_id].reply_text = "嗨，好巧，在301实验室碰到你～"
        manager = AgentRuntimeManager(
            runtime_config,
            llm_factory=lambda bot, _cfg: llms[bot.id],
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
            feed_read_delay_range=(0.0, 0.0),
            start_control_bus=False,
        )
        await manager.start()
        actors: dict[str, BotActor] = manager.actors

        async def _all_online() -> bool:
            resp = await http.get("/api/bots", headers=user_headers)
            if resp.status_code != 200:
                return False
            online = {
                bot["accountId"]: bool(bot.get("online"))
                for bot in resp.json().get("bots", [])
            }
            return all(
                online.get(name)
                for name in ("xiaohe", "nanzhi", "chengsha", "xiaoying")
            )

        await _wait_until(_all_online, timeout=10.0, label="4 bots online")

        async def _view(bot: dict[str, Any]) -> dict[str, Any]:
            resp = await http.get(
                "/internal/world/view",
                headers=bot["headers"],
                params={"timezone": "Asia/Shanghai"},
            )
            assert resp.status_code == 200, resp.text
            return resp.json()

        async def _inspect() -> dict[str, Any]:
            resp = await http.get(
                "/api/admin/world/inspect", headers=admin_headers
            )
            assert resp.status_code == 200, resp.text
            return resp.json()

        async def _direct_messages(account_id: str) -> list[dict[str, Any]]:
            resp = await http.get(
                f"/api/conversations/{direct_ids[account_id]}/messages",
                headers=user_headers,
            )
            assert resp.status_code == 200, resp.text
            return list(resp.json().get("messages") or [])

        ctx_group = _ctx(
            channel_type=CHANNEL_GROUP,
            channel_id=group_id,
            label="群聊「A2 同地偶遇群」",
            user_id=user_id,
        )

        # ------------------------------------------------------------------
        # 1) 楼梯间撞见：南枝、程飒抱在一起，苏禾不加入场景地走进来。
        # ------------------------------------------------------------------
        stairs_prop = await actors["nanzhi"].world_tools.propose_activity(
            targets=[{"actorType": "bot", "actorId": chengsha["id"]}],
            mode="physical",
            location="楼梯间",
            activity="抱在一起",
            ttl_minutes=120,
            ctx=ctx_group,
        )
        assert stairs_prop.get("ok") is True
        stairs_id = str(stairs_prop["proposal"]["id"])
        stairs_accept = await actors[
            "chengsha"
        ].world_tools.respond_proposal(
            proposal_id=stairs_id,
            decision="accept",
            ctx=ctx_group,
        )
        assert stairs_accept.get("ok") is True
        stairs_scene_id = str(stairs_accept["scene"]["id"])
        # 苏禾 enters the stairwell without joining their scene.
        stair_arrive = await actors[
            "xiaohe"
        ].world_tools.update_my_presence(
            location="楼梯间",
            activity="路过",
            tier="activity",
            ttl_minutes=60,
            ctx=ctx_group,
        )
        assert stair_arrive.get("ok") is True
        view_suhe_stairs = await _view(xiaohe)
        assert view_suhe_stairs["physicalScene"] is None
        assert view_suhe_stairs["placeId"] == "place:楼梯间"
        nearby_scenes = view_suhe_stairs.get("nearbyScenes") or []
        assert any(
            scene["id"] == stairs_scene_id
            and scene["activity"] == "抱在一起"
            and {m["actorId"] for m in scene["members"]}
            == {nanzhi["id"], chengsha["id"]}
            for scene in nearby_scenes
        )
        view_nanzhi_stairs = await _view(nanzhi)
        view_chengsha_stairs = await _view(chengsha)
        assert any(
            actor["actorId"] == xiaohe["id"]
            for actor in view_nanzhi_stairs["nearbyActors"]
        )
        assert any(
            actor["actorId"] == xiaohe["id"]
            for actor in view_chengsha_stairs["nearbyActors"]
        )
        # Both co-present bots receive the passive arrival notice.
        await _wait_until(
            lambda: any(
                "苏禾" in str(item) and "楼梯间" in str(item)
                for item in manager.adapters[
                    "nanzhi"
                ].recent_world_notices
            ),
            timeout=8.0,
            label="nanzhi stairs arrival notice",
        )
        await _wait_until(
            lambda: any(
                "苏禾" in str(item) and "楼梯间" in str(item)
                for item in manager.adapters[
                    "chengsha"
                ].recent_world_notices
            ),
            timeout=8.0,
            label="chengsha stairs arrival notice",
        )
        # Capture 苏禾's real Zone C prompt through a group mention (not DM,
        # so later lab private encounter cooldown is unaffected).
        llms["xiaohe"].reply_text = "我在楼梯间路过呢。"
        before_stairs_prompt = len(llms["xiaohe"].calls)
        mention_resp = await http.post(
            f"/api/conversations/{group_id}/messages",
            headers=user_headers,
            json={
                "type": "text",
                "text": "@苏禾 你在楼梯间看到什么了？",
                "mentionedBotIds": [xiaohe["id"]],
                "clientNonce": "a2-stairs-prompt",
            },
        )
        assert mention_resp.status_code == 201, mention_resp.text
        await _wait_until(
            lambda: len(llms["xiaohe"].calls) > before_stairs_prompt,
            timeout=8.0,
            label="苏禾 stairs prompt",
        )
        stairs_prompt_raw = llms["xiaohe"].calls[-1]["messages"]
        stairs_prompt = json.dumps(stairs_prompt_raw, ensure_ascii=False)
        assert "附近看到 南枝、程飒 正在这里「抱在一起」。" in stairs_prompt
        assert "楼梯间" in stairs_prompt
        # Restore all lab bots' greeting text for the later encounter.
        for account_id in ("xiaohe", "nanzhi", "chengsha"):
            llms[account_id].reply_text = "嗨，好巧，在301实验室碰到你～"
        await asyncio.sleep(0.35)

        # ------------------------------------------------------------------
        # 2) Move everyone into 301实验室:
        #    苏禾 & 南枝 form a debug scene; 程飒 writes alone; 小颖 at home.
        # ------------------------------------------------------------------
        await actors["nanzhi"].world_tools.update_my_presence(
            scene_action="end_activity", ctx=ctx_group
        )
        lab_setup = (
            ("xiaohe", "调试设备"),
            ("nanzhi", "调试设备"),
            ("chengsha", "写论文"),
        )
        for account_id, activity in lab_setup:
            resp = await actors[
                account_id
            ].world_tools.update_my_presence(
                location="301实验室",
                activity=activity,
                tier="stable",
                ttl_minutes=120,
                ctx=ctx_group,
            )
            assert resp.get("ok") is True
        await actors["xiaoying"].world_tools.update_my_presence(
            location="自己家",
            activity="看剧",
            tier="stable",
            ttl_minutes=120,
            ctx=ctx_group,
        )
        debug_prop = await actors["xiaohe"].world_tools.propose_activity(
            targets=[{"actorType": "bot", "actorId": nanzhi["id"]}],
            mode="physical",
            location="301实验室",
            activity="调试设备",
            ttl_minutes=120,
            ctx=ctx_group,
        )
        assert debug_prop.get("ok") is True
        debug_accept = await actors[
            "nanzhi"
        ].world_tools.respond_proposal(
            proposal_id=str(debug_prop["proposal"]["id"]),
            decision="accept",
            ctx=ctx_group,
        )
        assert debug_accept.get("ok") is True
        debug_scene_id = str(debug_accept["scene"]["id"])
        view_chengsha_lab = await _view(chengsha)
        assert any(
            scene["id"] == debug_scene_id
            and scene["activity"] == "调试设备"
            for scene in view_chengsha_lab.get("nearbyScenes") or []
        )
        await asyncio.sleep(0.3)

        # ------------------------------------------------------------------
        # 3) User tells 小颖 “我先去301实验室了”: depart records en_route only.
        # ------------------------------------------------------------------
        lab_baseline_calls = {
            account_id: len(llms[account_id].calls)
            for account_id in ("xiaohe", "nanzhi", "chengsha")
        }
        depart_send = await http.post(
            f"/api/conversations/{direct_ids['xiaoying']}/messages",
            headers=user_headers,
            json={
                "type": "text",
                "text": "我先去301实验室了",
                "clientNonce": "a2-depart",
            },
        )
        assert depart_send.status_code == 201, depart_send.text
        await _wait_until(
            lambda: any(
                call.get("messages")
                for call in llms["xiaoying"].calls
            ),
            timeout=8.0,
            label="小颖 depart turn",
        )

        async def _user_depart_recorded() -> bool:
            resp = await http.get(
                "/api/world/me", headers=user_headers
            )
            if resp.status_code != 200:
                return False
            body = resp.json()
            return (
                body.get("movementState") == "en_route"
                and body.get("destinationLocation") == "301实验室"
            )

        await _wait_until(
            _user_depart_recorded,
            timeout=8.0,
            label="user en_route depart",
        )
        user_depart_view = (
            await http.get("/api/world/me", headers=user_headers)
        ).json()
        assert user_depart_view["enabled"] is True
        assert user_depart_view["placeId"] is None
        assert user_depart_view["movementState"] == "en_route"
        assert user_depart_view["destinationLocation"] == "301实验室"
        assert user_depart_view["nearbyActors"] == []
        assert user_depart_view["nearbyScenes"] == []
        depart_text = json.dumps(user_depart_view, ensure_ascii=False)
        assert xiaohe["id"] not in depart_text
        assert nanzhi["id"] not in depart_text
        assert chengsha["id"] not in depart_text
        assert "调试设备" not in depart_text
        # No lab bot was woken by the depart note; 小颖's private view stays fogged.
        assert {
            account_id: len(llms[account_id].calls)
            for account_id in ("xiaohe", "nanzhi", "chengsha")
        } == lab_baseline_calls
        view_xiaoying = await _view(xiaoying)
        assert view_xiaoying["nearbyActors"] == []
        assert view_xiaoying["nearbyScenes"] == []
        xiaoying_text = json.dumps(view_xiaoying, ensure_ascii=False)
        assert "301实验室" not in xiaoying_text
        assert "调试设备" not in xiaoying_text
        assert xiaohe["id"] not in xiaoying_text
        assert nanzhi["id"] not in xiaoying_text
        assert chengsha["id"] not in xiaoying_text

        # ------------------------------------------------------------------
        # 4) Real arrival via PUT /api/world/me triggers lab encounter.
        # ------------------------------------------------------------------
        arrive_resp = await http.put(
            "/api/world/me",
            headers=user_headers,
            json={
                "action": "present",
                "location": "301实验室",
                "activity": "做实验",
                "ttlMinutes": 120,
            },
        )
        assert arrive_resp.status_code == 200, arrive_resp.text
        arrive_body = arrive_resp.json()
        assert "events" not in arrive_body
        assert arrive_body["ok"] is True
        assert arrive_body["self"]["location"] == "301实验室"
        assert arrive_body["placeId"] == "place:301实验室"
        arrive_nearby_ids = {
            item["actorId"] for item in arrive_body["nearbyActors"]
        }
        assert {
            xiaohe["id"],
            nanzhi["id"],
            chengsha["id"],
        } <= arrive_nearby_ids
        assert xiaoying["id"] not in arrive_nearby_ids
        assert any(
            scene["id"] == debug_scene_id
            and scene["activity"] == "调试设备"
            for scene in arrive_body["nearbyScenes"]
        )
        user_me_after = (
            await http.get("/api/world/me", headers=user_headers)
        ).json()
        assert user_me_after["enabled"] is True
        assert user_me_after["placeId"] == "place:301实验室"
        assert user_me_after["movementState"] == "present"
        me_nearby_ids = {
            item["actorId"] for item in user_me_after["nearbyActors"]
        }
        assert {
            xiaohe["id"],
            nanzhi["id"],
            chengsha["id"],
        } <= me_nearby_ids
        assert xiaoying["id"] not in me_nearby_ids
        assert user_me_after["recentPlaces"]
        assert "301实验室" in user_me_after["recentPlaces"]
        me_text = json.dumps(user_me_after, ensure_ascii=False)
        assert "小颖" not in me_text
        assert xiaoying["id"] not in me_text
        assert "自己家" not in me_text

        for account_id in ("xiaohe", "nanzhi", "chengsha"):
            view_lab = await _view(bots[account_id])
            assert any(
                actor["actorType"] == "user"
                and actor["actorId"] == user_id
                for actor in view_lab["nearbyActors"]
            ), account_id

        # User + onsite bots at an open local place auto-create one world
        # temporary group; the single selected candidate greets there.
        async def _active_world_convs() -> list[dict[str, Any]]:
            resp = await http.get(
                "/api/conversations", headers=user_headers
            )
            assert resp.status_code == 200, resp.text
            return [
                conv
                for conv in resp.json().get("conversations", [])
                if conv.get("kind") == "world"
            ]

        await _wait_until(
            lambda: _active_world_convs(),
            timeout=8.0,
            label="lab world chat created",
        )
        world_convs = await _active_world_convs()
        assert len(world_convs) == 1
        world_conv_id = str(world_convs[0]["id"])
        assert world_convs[0]["title"] == "📍 301实验室"

        async def _world_group_messages() -> list[dict[str, Any]]:
            resp = await http.get(
                f"/api/conversations/{world_conv_id}/messages",
                headers=user_headers,
            )
            assert resp.status_code == 200, resp.text
            return list(resp.json().get("messages") or [])

        async def _world_greet_sent() -> bool:
            for message in await _world_group_messages():
                sender_type = str(
                    message.get("senderType")
                    or message.get("sender_type")
                    or ""
                ).lower()
                if (
                    sender_type == "bot"
                    and "301实验室"
                    in str(message.get("text") or "")
                ):
                    return True
            return False

        await _wait_until(
            _world_greet_sent,
            timeout=8.0,
            label="world group greet sent",
        )
        chosen_messages = await _world_group_messages()
        greet_messages = [
            message
            for message in chosen_messages
            if str(message.get("senderType") or "").lower() == "bot"
            and "301实验室" in str(message.get("text") or "")
        ]
        assert len(greet_messages) == 1
        greet_sender = greet_messages[0].get("sender") or {}
        chosen = next(
            account_id
            for account_id in ("xiaohe", "nanzhi", "chengsha")
            if bots[account_id]["id"]
            == (greet_sender.get("id") if isinstance(greet_sender, dict) else None)
        )
        arrived_deltas = {
            account_id: len(llms[account_id].calls)
            - lab_baseline_calls[account_id]
            for account_id in ("xiaohe", "nanzhi", "chengsha")
        }
        assert arrived_deltas[chosen] == 1, arrived_deltas
        chosen_prompt = json.dumps(
            llms[chosen].calls[-1]["messages"], ensure_ascii=False
        )
        assert "碰见" in chosen_prompt
        assert "301实验室" in chosen_prompt
        assert "stay_silent" in chosen_prompt
        assert "现场临时群" in chosen_prompt
        # Greet landed in the onsite world temporary group, never in the
        # chosen bot's direct chat or an unrelated ordinary group.
        assert any(
            "301实验室" in str(message.get("text") or "")
            for message in chosen_messages
            if str(message.get("senderType") or "").lower() == "bot"
        )
        for account_id in ("xiaohe", "nanzhi", "chengsha"):
            for message in await _direct_messages(account_id):
                assert "301实验室碰到你" not in str(
                    message.get("text") or ""
                )
        group_messages_resp = await http.get(
            f"/api/conversations/{group_id}/messages",
            headers=user_headers,
        )
        assert group_messages_resp.status_code == 200
        group_messages = group_messages_resp.json().get("messages") or []
        assert all(
            "301实验室碰到你" not in str(message.get("text") or "")
            for message in group_messages
        )
        # Only the selected adapter accepted a greet_candidate event.
        for account_id in ("xiaohe", "nanzhi", "chengsha"):
            greet_audits = actors[account_id].store.list_audit_logs(
                event_type="world_ws_event"
            )
            has_candidate = any(
                item["detail"].get("event")
                == "world.encounter.greet_candidate"
                for item in greet_audits
            )
            assert has_candidate is (account_id == chosen)

        # ------------------------------------------------------------------
        # 5) Collective end_activity keeps both members co-present at lab.
        # ------------------------------------------------------------------
        end_resp = await actors[
            "xiaohe"
        ].world_tools.update_my_presence(
            scene_action="end_activity", ctx=ctx_group
        )
        assert end_resp.get("ok") is True
        assert end_resp.get("endedSceneId") == debug_scene_id
        snapshot_after_end = await _inspect()
        for account_id in ("xiaohe", "nanzhi"):
            row = next(
                actor
                for actor in snapshot_after_end["actors"]
                if actor["actorType"] == "bot"
                and actor["actorId"] == bots[account_id]["id"]
            )
            assert row["physicalSceneId"] is None
            assert row["placeId"] == "place:301实验室"
        view_xiaohe_end = await _view(xiaohe)
        view_nanzhi_end = await _view(nanzhi)
        assert view_xiaohe_end["physicalScene"] is None
        assert view_nanzhi_end["physicalScene"] is None
        assert any(
            actor["actorId"] == nanzhi["id"]
            for actor in view_xiaohe_end["nearbyActors"]
        )
        assert any(
            actor["actorId"] == xiaohe["id"]
            for actor in view_nanzhi_end["nearbyActors"]
        )

        # ------------------------------------------------------------------
        # 6) Withdraw (放鸽子) only removes the withdrawer; scene stays active.
        # ------------------------------------------------------------------
        coffee_prop = await actors["xiaohe"].world_tools.propose_activity(
            targets=[{"actorType": "bot", "actorId": chengsha["id"]}],
            mode="physical",
            location="301实验室",
            activity="整理器材",
            ttl_minutes=90,
            ctx=ctx_group,
        )
        assert coffee_prop.get("ok") is True
        coffee_id = str(coffee_prop["proposal"]["id"])
        coffee_accept = await actors[
            "chengsha"
        ].world_tools.respond_proposal(
            proposal_id=coffee_id,
            decision="accept",
            ctx=ctx_group,
        )
        assert coffee_accept.get("ok") is True
        coffee_scene_id = str(coffee_accept["scene"]["id"])
        coffee_expires = coffee_accept["scene"]["expiresAt"]
        withdraw_resp = await actors[
            "chengsha"
        ].world_tools.respond_proposal(
            proposal_id=coffee_id,
            decision="withdraw",
            ctx=ctx_group,
        )
        assert withdraw_resp.get("ok") is True
        assert withdraw_resp["proposal"]["status"] == "committed"
        assert withdraw_resp["scene"] is not None
        assert withdraw_resp["scene"]["id"] == coffee_scene_id
        assert withdraw_resp["scene"]["expiresAt"] == coffee_expires
        assert {
            member["actorId"]
            for member in withdraw_resp["scene"]["members"]
        } == {xiaohe["id"]}
        view_xiaohe_after_withdraw = await _view(xiaohe)
        view_chengsha_after_withdraw = await _view(chengsha)
        assert (
            view_xiaohe_after_withdraw["physicalScene"]["id"]
            == coffee_scene_id
        )
        assert (
            view_xiaohe_after_withdraw["physicalScene"]["expiresAt"]
            == coffee_expires
        )
        assert view_chengsha_after_withdraw["physicalScene"] is None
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

