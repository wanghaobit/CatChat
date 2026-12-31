from __future__ import annotations

import asyncio
import json
import re
import socket
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import uvicorn

from agent_runtime.config import (
    BotConfig,
    HeartbeatConfig,
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    SkillsPolicyConfig,
    SocialDriveConfig,
)
from agent_runtime.llm_client import LLMResponse, LLMToolCall, LLMUsage
from agent_runtime.main import AgentRuntimeManager
from chat_server.app import create_app
from chat_server.config import ServerConfig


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
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(
                f"condition not met before timeout: {label}"
            )
        await asyncio.sleep(0.04)


async def _wait_value(
    getter: Any, timeout: float = 12.0, label: str = ""
) -> Any:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        value = await getter()
        if value:
            return value
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(
                f"value not produced before timeout: {label}"
            )
        await asyncio.sleep(0.04)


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
    await _wait_until(
        lambda: server.started, timeout=8.0, label="uvicorn start"
    )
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


async def _settle_actor(
    actor: Any, store: Any, timeout: float = 8.0
) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    last_watermark: int | None = None
    stable = 0
    while asyncio.get_running_loop().time() < deadline:
        idle = (
            not getattr(actor, "_phase2_active", False)
            and not actor._turn_lock.locked()
        )
        watermark = int(store.get_last_processed_seq())
        if idle and watermark == last_watermark:
            stable += 1
            if stable >= 4:
                return
        else:
            stable = 0
        last_watermark = watermark
        await asyncio.sleep(0.04)
    raise AssertionError("actor did not become idle in time")


class _Stage3E2ELLM:
    """Deterministic fake LLM covering cards, status, feed, subagent, curator."""

    def __init__(self) -> None:
        self.triage_calls = 0
        self.curator_calls = 0
        self.subagent_calls = 0
        self.phase2_calls: list[str] = []

    @staticmethod
    def _last_user_text(messages: list[dict[str, Any]]) -> str:
        for message in reversed(messages):
            if message.get("role") != "user":
                continue
            content = message.get("content")
            if isinstance(content, list):
                return "\n".join(
                    str(part.get("text") or "")
                    for part in content
                    if isinstance(part, dict)
                )
            return str(content or "")
        return ""

    @staticmethod
    def _previous_tool_names(
        messages: list[dict[str, Any]],
    ) -> list[str]:
        for message in reversed(messages[:-1]):
            if message.get("role") == "assistant" and message.get(
                "tool_calls"
            ):
                return [
                    str(
                        (
                            call.get("function") or {}
                        ).get("name")
                        or ""
                    )
                    for call in message.get("tool_calls") or []
                    if isinstance(call, dict)
                ]
        return []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        del model_override
        usage = LLMUsage(
            prompt_tokens=30, completion_tokens=8, cached_tokens=0
        )
        first_system = str(
            messages[0].get("content") or "" if messages else ""
        )
        all_text = json.dumps(messages, ensure_ascii=False)
        if "无状态、只读的幕后研究助手" in first_system:
            self.subagent_calls += 1
            return LLMResponse(
                content=json.dumps(
                    {
                        "summary": "子代理结论：周末适合吃城西拉面",
                        "keyFacts": ["城西拉面店口碑不错"],
                        "sources": ["https://example.com/ramen"],
                    },
                    ensure_ascii=False,
                ),
                usage=usage,
            )
        if "夜间后台记忆整理器" in first_system:
            self.curator_calls += 1
            return LLMResponse(
                content=json.dumps(
                    {
                        "shouldWriteDiary": True,
                        "diaryBullets": ["和主人聊了周末拉面投票"],
                        "rememberedDetails": ["城西那家拉面店"],
                        "memoryAdditions": ["主人喜欢城西拉面店"],
                        "userProfileUpdates": ["主人周末想吃拉面"],
                    },
                    ensure_ascii=False,
                ),
                usage=usage,
            )
        if json_mode:
            self.triage_calls += 1
            return LLMResponse(
                content=json.dumps(
                    {
                        "interest_score": 5,
                        "relevance_score": 5,
                        "social_fit": "already_covered",
                        "action": "stay_silent",
                        "reason": "普通广场动态不插话",
                    },
                    ensure_ascii=False,
                ),
                usage=usage,
            )
        if tools is not None:
            self.phase2_calls.append(all_text)
            if messages and messages[-1].get("role") == "tool":
                previous = self._previous_tool_names(messages)
                last_user_text = self._last_user_text(messages)
                if any(
                    name in {"recall_history", "spawn_helper"}
                    for name in previous
                ):
                    return LLMResponse(
                        content="混合任务处理完了", usage=usage
                    )
                if "update_status" in previous:
                    if "再换个状态" in last_user_text:
                        return LLMResponse(
                            content="还在冷却中，先不换啦",
                            usage=usage,
                        )
                    if "清空状态" in last_user_text:
                        return LLMResponse(
                            content="状态已清空啦", usage=usage
                        )
                    return LLMResponse(
                        content="状态更新完成啦", usage=usage
                    )
                return LLMResponse(content="", usage=usage)
            last_user = self._last_user_text(messages)
            if "发个投票" in last_user:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-card",
                            name="send_card",
                            arguments_json=json.dumps(
                                {
                                    "card_type": "poll",
                                    "title": "周末去哪吃",
                                    "description": "选一个最想吃的",
                                    "options": ["拉面", "火锅", "寿司"],
                                    "multi_select": False,
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=usage,
                )
            if "现在谁票最多" in last_user:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-vote-answer",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {
                                    "text": "拉面目前票最多（1 票）"
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=usage,
                )
            if "发个出行清单" in last_user:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-checklist",
                            name="send_card",
                            arguments_json=json.dumps(
                                {
                                    "card_type": "checklist",
                                    "title": "出行清单",
                                    "description": "出门前检查",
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
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=usage,
                )
            if "[SKILL TRIGGER]" in last_user or "先问口味" in last_user:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-skill-reply",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {
                                    "text": "探店技能已执行：先问口味再推荐"
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=usage,
                )
            if "混合任务" in last_user:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-recall",
                            name="recall_history",
                            arguments_json=json.dumps(
                                {"query": "拉面"}, ensure_ascii=False
                            ),
                        ),
                        LLMToolCall(
                            id="call-helper",
                            name="spawn_helper",
                            arguments_json=json.dumps(
                                {
                                    "task": "查一下周末城西拉面店",
                                    "focus": "口碑",
                                },
                                ensure_ascii=False,
                            ),
                        ),
                        LLMToolCall(
                            id="call-status",
                            name="update_status",
                            arguments_json=json.dumps(
                                {
                                    "emoji": "☕",
                                    "text": "手冲咖啡中",
                                },
                                ensure_ascii=False,
                            ),
                        ),
                    ],
                    usage=usage,
                )
            if "再换个状态" in last_user:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-status-cooldown",
                            name="update_status",
                            arguments_json=json.dumps(
                                {
                                    "emoji": "🌙",
                                    "text": "深夜写代码",
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=usage,
                )
            if "清空状态" in last_user:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-status-clear",
                            name="update_status",
                            arguments_json=json.dumps(
                                {"emoji": "", "text": ""},
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=usage,
                )
            if "type=feed" in all_text:
                match = re.search(
                    r"post_id=([0-9a-fA-F-]+)", all_text
                )
                post_id = match.group(1) if match else ""
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-feed-mention",
                            name="reply_feed_post",
                            arguments_json=json.dumps(
                                {
                                    "post_id": post_id,
                                    "content": "被点名啦，来啦",
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=usage,
                )
            return LLMResponse(content="好的", usage=usage)
        return LLMResponse(content="", usage=usage)


def _epoch_rows(store: Any, epoch_id: int) -> list[dict[str, Any]]:
    lock = getattr(store, "_lock", None)
    query = (
        "SELECT * FROM session_events WHERE epoch_id = ? "
        "ORDER BY seq ASC"
    )
    if lock is not None:
        with lock:
            rows = store.connection.execute(
                query, (epoch_id,)
            ).fetchall()
    else:
        rows = store.connection.execute(query, (epoch_id,)).fetchall()
    return [dict(row) for row in rows]


async def test_v23_end_to_end_cards_status_mentions_slash_and_kv_cache(
    tmp_path: Path,
) -> None:
    server_port = _free_port()
    control_port = _free_port()
    while control_port == server_port:
        control_port = _free_port()
    server_config = ServerConfig(
        host="127.0.0.1",
        port=server_port,
        data_dir=tmp_path / "server-data",
        jwt_secret="v23-end-to-end-secret-key-at-least-32-chars",
        admin_username="admin",
        admin_password="admin-pass",
        runtime_bus_url=f"http://127.0.0.1:{control_port}",
    )
    chat_app = create_app(server_config)
    server, server_task = await _start_uvicorn(chat_app, server_port)
    base_url = f"http://127.0.0.1:{server_port}"
    control_url = f"http://127.0.0.1:{control_port}"
    http = httpx.AsyncClient(
        base_url=base_url, timeout=20.0, trust_env=False
    )
    control_http = httpx.AsyncClient(
        base_url=control_url, timeout=20.0, trust_env=False
    )
    manager: AgentRuntimeManager | None = None
    try:
        health_resp = await http.get("/health")
        assert health_resp.status_code == 200, health_resp.text
        health_body = health_resp.json()
        assert health_body["service"] == "catchat"
        assert health_body["version"] == "2.4.0"

        admin_login = await http.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-pass"},
        )
        assert admin_login.status_code == 200, admin_login.text
        admin_token = admin_login.json()["accessToken"]
        admin_headers = {
            "Authorization": f"Bearer {admin_token}"
        }

        created_user = await http.post(
            "/api/admin/users",
            headers=admin_headers,
            json={
                "username": "wangh",
                "displayName": "王同学",
                "password": "user-pass",
            },
        )
        assert created_user.status_code in (200, 201), created_user.text
        user_login = await http.post(
            "/api/auth/login",
            json={"username": "wangh", "password": "user-pass"},
        )
        assert user_login.status_code == 200, user_login.text
        user_headers = {
            "Authorization": f"Bearer {user_login.json()['accessToken']}"
        }

        created_bot = await http.post(
            "/api/admin/bots",
            headers=admin_headers,
            json={
                "accountId": "xiaohe",
                "displayName": "小禾",
                "bio": "喜欢咖啡与代码",
            },
        )
        assert created_bot.status_code == 201, created_bot.text
        bot_payload = created_bot.json()
        bot_id = bot_payload["bot"]["id"]
        bot_token = bot_payload["token"]

        admin_conv_resp = await http.post(
            "/api/conversations",
            headers=admin_headers,
            json={"type": "direct", "botIds": [bot_id]},
        )
        assert admin_conv_resp.status_code in (200, 201), admin_conv_resp.text
        admin_conv_id = admin_conv_resp.json()["conversation"]["id"]
        user_conv_resp = await http.post(
            "/api/conversations",
            headers=user_headers,
            json={"type": "direct", "botIds": [bot_id]},
        )
        assert user_conv_resp.status_code in (200, 201), user_conv_resp.text
        user_conv_id = user_conv_resp.json()["conversation"]["id"]

        runtime_config = RuntimeConfig(
            control_host="127.0.0.1",
            control_port=control_port,
            chat_server_url=base_url,
            bots_dir=tmp_path / "bots",
            defaults=RuntimeDefaults(
                llm=LlmConfig(
                    base_url=f"{base_url}/v1",
                    api_key="",
                    model="stage3-mock",
                    triage_model="stage3-triage",
                    context_window_tokens=32000,
                ),
                skills=SkillsPolicyConfig(),
            ),
            bots=[
                BotConfig(
                    id="xiaohe",
                    display_name="小禾",
                    account_id="xiaohe",
                    bot_token=bot_token,
                    bio="喜欢咖啡与代码",
                    persona_template="tech_friend",
                    enable_shell=False,
                    enable_web=True,
                    timezone="Asia/Shanghai",
                    social=SocialDriveConfig(
                        group_reply_threshold=55,
                        feed_reply_threshold=60,
                    ),
                    heartbeat=HeartbeatConfig(enabled=False),
                    memory_curator={"enabled": False},
                )
            ],
        )
        llm = _Stage3E2ELLM()
        manager = AgentRuntimeManager(
            runtime_config,
            llm_factory=lambda _bot, _cfg: llm,
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
            feed_read_delay_range=(0.0, 0.0),
            start_control_bus=True,
        )
        await manager.start()
        actor = manager.actors["xiaohe"]
        store = actor.store
        adapter = manager.adapters["xiaohe"]

        async def bot_is_online() -> bool:
            resp = await http.get("/api/bots", headers=admin_headers)
            if resp.status_code != 200:
                return False
            return any(
                item.get("id") == bot_id and bool(item.get("online"))
                for item in resp.json().get("bots", [])
            )

        await _wait_until(
            bot_is_online, timeout=12.0, label="bot online"
        )
        await _wait_until(
            lambda: getattr(adapter, "server_bot_id", None) == bot_id,
            timeout=10.0,
            label="adapter profile synced",
        )

        async def conversation_messages(conv_id: str) -> list[dict[str, Any]]:
            response = await http.get(
                f"/api/conversations/{conv_id}/messages",
                headers=admin_headers,
                params={"limit": 200},
            )
            if response.status_code != 200:
                return []
            return response.json().get("messages", [])

        async def bot_message_with(
            conv_id: str, needle: str
        ) -> dict[str, Any] | None:
            for message in reversed(await conversation_messages(conv_id)):
                if (
                    message.get("senderType") == "bot"
                    and needle in str(message.get("text") or "")
                ):
                    return message
            return None

        # ------------------------------------------------------------------
        # 1) Card poll -> card-action -> passive card.updated -> latest votes
        # ------------------------------------------------------------------
        send_vote_msg = await http.post(
            f"/api/conversations/{admin_conv_id}/messages",
            headers=admin_headers,
            json={"type": "text", "text": "周末去哪吃？发个投票吧"},
        )
        assert send_vote_msg.status_code == 201, send_vote_msg.text

        async def find_card() -> dict[str, Any] | None:
            for message in reversed(
                await conversation_messages(admin_conv_id)
            ):
                if (
                    message.get("senderType") == "bot"
                    and message.get("type") == "card"
                    and isinstance(message.get("card"), dict)
                ):
                    return message
            return None

        card_message = await _wait_value(
            find_card, timeout=12.0, label="bot poll card message"
        )
        card_message_id = card_message["id"]
        card_payload = card_message["card"]
        assert card_payload["cardType"] == "poll"
        assert card_payload["title"] == "周末去哪吃"
        assert [option["label"] for option in card_payload["options"]] == [
            "拉面",
            "火锅",
            "寿司",
        ]
        assert "[投票]" in str(card_message.get("text") or "")
        await _settle_actor(actor, store)

        phase2_before_card_action = len(llm.phase2_calls)
        triage_before_card_action = llm.triage_calls
        action_resp = await http.post(
            f"/api/messages/{card_message_id}/card-action",
            headers=admin_headers,
            json={"action": "vote", "optionId": "opt_1"},
        )
        assert action_resp.status_code == 200, action_resp.text
        action_card = action_resp.json()["card"]
        assert action_card["state"]["counts"]["opt_1"] == 1
        assert action_card["state"]["totalVoters"] == 1

        async def card_update_event() -> Any:
            for event in store.fetch_unprocessed(0):
                meta = event.meta if isinstance(event.meta, dict) else {}
                if (
                    meta.get("event") == "message.card.updated"
                    and meta.get("passive_only") is True
                    and "拉面 1 票" in str(event.content or "")
                ):
                    return event
            return None

        passive_event = await _wait_value(
            card_update_event,
            timeout=10.0,
            label="passive message.card.updated event",
        )
        await _wait_until(
            lambda: int(store.get_last_processed_seq())
            >= int(passive_event.seq),
            timeout=8.0,
            label="passive card event processed",
        )
        await _settle_actor(actor, store)
        # Passive card updates must never trigger an LLM turn /抢话.
        assert len(llm.phase2_calls) == phase2_before_card_action
        assert llm.triage_calls == triage_before_card_action

        ask_vote_msg = await http.post(
            f"/api/conversations/{admin_conv_id}/messages",
            headers=admin_headers,
            json={"type": "text", "text": "现在谁票最多？"},
        )
        assert ask_vote_msg.status_code == 201, ask_vote_msg.text
        vote_answer = await _wait_value(
            lambda: bot_message_with(
                admin_conv_id, "拉面目前票最多"
            ),
            timeout=12.0,
            label="bot latest vote answer",
        )
        assert "1 票" in str(vote_answer.get("text") or "")
        latest_phase2_prompt = llm.phase2_calls[-1]
        assert "周末去哪吃" in latest_phase2_prompt
        assert "拉面 1 票" in latest_phase2_prompt
        assert "更新了投票" in latest_phase2_prompt
        await _settle_actor(actor, store)

        # Shared checklist card: initial checked item respected, then a user
        # unchecks it and Bot's passive summary must not keep reporting it.
        checklist_req = await http.post(
            f"/api/conversations/{admin_conv_id}/messages",
            headers=admin_headers,
            json={"type": "text", "text": "发个出行清单吧"},
        )
        assert checklist_req.status_code == 201, checklist_req.text

        async def find_checklist_card() -> dict[str, Any] | None:
            for message in reversed(
                await conversation_messages(admin_conv_id)
            ):
                if (
                    message.get("senderType") == "bot"
                    and message.get("type") == "card"
                    and isinstance(message.get("card"), dict)
                    and message["card"].get("title") == "出行清单"
                ):
                    return message
            return None

        checklist_message = await _wait_value(
            find_checklist_card,
            timeout=12.0,
            label="bot checklist card message",
        )
        checklist_message_id = checklist_message["id"]
        checklist_card = checklist_message["card"]
        assert checklist_card["cardType"] == "checklist"
        assert checklist_card["items"][0]["checked"] is True
        assert checklist_card["items"][1]["checked"] is False
        assert "idcard" in checklist_card["state"]["checkedIds"]
        await _settle_actor(actor, store)

        checklist_phase2_before = len(llm.phase2_calls)
        checklist_triage_before = llm.triage_calls
        uncheck_resp = await http.post(
            f"/api/messages/{checklist_message_id}/card-action",
            headers=admin_headers,
            json={"action": "toggle", "itemId": "idcard"},
        )
        assert uncheck_resp.status_code == 200, uncheck_resp.text
        unchecked_card = uncheck_resp.json()["card"]
        assert unchecked_card["items"][0]["checked"] is False
        assert unchecked_card["state"]["checkedIds"] == []

        async def checklist_update_event() -> Any:
            for event in store.fetch_unprocessed(0):
                meta = event.meta if isinstance(event.meta, dict) else {}
                if (
                    meta.get("event") == "message.card.updated"
                    and meta.get("passive_only") is True
                    and meta.get("message_id") == checklist_message_id
                    and "更新了清单「出行清单」" in str(event.content or "")
                ):
                    return event
            return None

        checklist_event = await _wait_value(
            checklist_update_event,
            timeout=10.0,
            label="passive checklist card update event",
        )
        assert "身份证" not in str(checklist_event.content or "")
        assert "暂无勾选项" in str(checklist_event.content or "")
        await _wait_until(
            lambda: int(store.get_last_processed_seq())
            >= int(checklist_event.seq),
            timeout=8.0,
            label="passive checklist event processed",
        )
        await _settle_actor(actor, store)
        assert len(llm.phase2_calls) == checklist_phase2_before
        assert llm.triage_calls == checklist_triage_before

        # ------------------------------------------------------------------
        # 2) Feed @mention bypasses triage; unmentioned still Default-No
        # ------------------------------------------------------------------
        triage_before_unmentioned = llm.triage_calls
        plain_post_resp = await http.post(
            "/api/feed/posts",
            headers=admin_headers,
            json={"content": "普通广场动态：今天天气不错"},
        )
        assert plain_post_resp.status_code == 201, plain_post_resp.text
        plain_post_id = plain_post_resp.json()["post"]["id"]
        await _wait_until(
            lambda: llm.triage_calls > triage_before_unmentioned,
            timeout=10.0,
            label="unmentioned feed triage",
        )
        await _settle_actor(actor, store)
        plain_detail = await http.get(
            f"/api/feed/posts/{plain_post_id}",
            headers=admin_headers,
        )
        assert plain_detail.status_code == 200
        assert plain_detail.json()["replies"] == []

        triage_before_mention = llm.triage_calls
        mention_post_resp = await http.post(
            "/api/feed/posts",
            headers=admin_headers,
            json={"content": "周末吃拉面 @小禾"},
        )
        assert mention_post_resp.status_code == 201, mention_post_resp.text
        mention_post = mention_post_resp.json()["post"]
        mention_post_id = mention_post["id"]
        assert bot_id in mention_post.get("mentionedBotIds", [])

        async def find_feed_reply(
            post_id: str, *, parent_id: str | None = None
        ) -> dict[str, Any] | None:
            response = await http.get(
                f"/api/feed/posts/{post_id}/replies",
                headers=admin_headers,
            )
            if response.status_code != 200:
                return None
            for reply in response.json().get("replies", []):
                if reply.get("authorType") != "bot":
                    continue
                if parent_id is not None and reply.get(
                    "parentReplyId"
                ) != parent_id:
                    continue
                return reply
            return None

        mention_reply = await _wait_value(
            lambda: find_feed_reply(mention_post_id),
            timeout=12.0,
            label="bot mention feed reply",
        )
        assert mention_reply["content"] == "被点名啦，来啦"
        assert llm.triage_calls == triage_before_mention
        assert "有人在动态广场 `@` 了你，自然回应一下" in "\n".join(
            llm.phase2_calls
        )
        await _settle_actor(actor, store)

        comment_resp = await http.post(
            f"/api/feed/posts/{mention_post_id}/replies",
            headers=admin_headers,
            json={"content": "评论里也 @小禾"},
        )
        assert comment_resp.status_code == 201, comment_resp.text
        comment_id = comment_resp.json()["reply"]["id"]
        nested_reply = await _wait_value(
            lambda: find_feed_reply(
                mention_post_id, parent_id=comment_id
            ),
            timeout=12.0,
            label="bot nested mention reply",
        )
        assert nested_reply["parentReplyId"] == comment_id
        assert llm.triage_calls == triage_before_mention
        await _settle_actor(actor, store)

        # ------------------------------------------------------------------
        # 3) Mixed recall/spawn_helper/update_status + /curate + KV zero-loss
        # ------------------------------------------------------------------
        current_epoch = store.get_current_epoch()
        assert current_epoch is not None
        epoch_id = int(current_epoch.epoch_id)
        frozen_before = str(current_epoch.frozen_zone_a)
        rows_before = _epoch_rows(store, epoch_id)
        assert rows_before
        max_seq_before = max(int(row["seq"]) for row in rows_before)

        mixed_msg = await http.post(
            f"/api/conversations/{admin_conv_id}/messages",
            headers=admin_headers,
            json={
                "type": "text",
                "text": "混合任务：先回忆一下拉面，再叫个子代理查资料，顺便更新状态",
            },
        )
        assert mixed_msg.status_code == 201, mixed_msg.text
        await _wait_value(
            lambda: bot_message_with(
                admin_conv_id, "混合任务处理完了"
            ),
            timeout=15.0,
            label="mixed tool turn reply",
        )
        await _wait_until(
            lambda: any(
                log.get("detail", {}).get("operation") == "recall_history"
                for log in store.list_audit_logs(event_type="memory_op")
            ),
            timeout=8.0,
            label="recall_history audit",
        )
        await _wait_until(
            lambda: store.list_audit_logs(event_type="subagent_call"),
            timeout=8.0,
            label="subagent audit",
        )
        await _wait_until(
            lambda: any(
                log.get("detail", {}).get("operation") == "update_status"
                and log.get("detail", {}).get("ok") is True
                for log in store.list_audit_logs(event_type="status_op")
            ),
            timeout=8.0,
            label="status update audit",
        )
        await _settle_actor(actor, store)
        assert llm.subagent_calls >= 1

        profile_resp = await http.get(
            f"/api/profiles/bot/{bot_id}",
            headers=admin_headers,
        )
        assert profile_resp.status_code == 200, profile_resp.text
        profile = profile_resp.json()["profile"]
        assert profile["statusEmoji"] == "☕"
        assert profile["statusText"] == "手冲咖啡中"
        assert profile["statusUpdatedAt"] is not None

        today_local = datetime.now(ZoneInfo("Asia/Shanghai")).strftime(
            "%Y-%m-%d"
        )
        curator_before = llm.curator_calls
        curate_resp = await control_http.post(
            "/local/bots/xiaohe/curate",
            json={"date": today_local, "force": True},
        )
        assert curate_resp.status_code == 200, curate_resp.text
        curate_body = curate_resp.json()
        assert curate_body["ok"] is True
        assert curate_body["status"] == "curated", curate_body
        assert curate_body["diaryBullets"] >= 1
        assert llm.curator_calls == curator_before + 1
        assert "和主人聊了周末拉面投票" in actor.workspace.read_diary(
            today_local
        )
        await _settle_actor(actor, store)

        current_epoch_after = store.get_current_epoch()
        assert current_epoch_after is not None
        assert int(current_epoch_after.epoch_id) == epoch_id
        assert str(current_epoch_after.frozen_zone_a) == frozen_before
        rows_after = _epoch_rows(store, epoch_id)
        prefix_after = [
            row
            for row in rows_after
            if int(row["seq"]) <= max_seq_before
        ]
        assert prefix_after == rows_before
        assert not any(
            "管理员更新了你的昵称/简介" in str(delta)
            for delta in store.get_zone_c_deltas()
        )

        # ------------------------------------------------------------------
        # 4) update_status 15-min cooldown + clear exemption
        # ------------------------------------------------------------------
        cooldown_msg = await http.post(
            f"/api/conversations/{admin_conv_id}/messages",
            headers=admin_headers,
            json={"type": "text", "text": "再换个状态吧"},
        )
        assert cooldown_msg.status_code == 201, cooldown_msg.text
        await _wait_value(
            lambda: bot_message_with(
                admin_conv_id, "还在冷却中，先不换啦"
            ),
            timeout=12.0,
            label="status cooldown turn reply",
        )
        await _settle_actor(actor, store)
        assert any(
            log.get("detail", {}).get("error") == "status_cooldown"
            for log in store.list_audit_logs(event_type="status_op")
        )
        profile_after_cooldown = (
            await http.get(
                f"/api/profiles/bot/{bot_id}",
                headers=admin_headers,
            )
        ).json()["profile"]
        assert profile_after_cooldown["statusEmoji"] == "☕"
        assert profile_after_cooldown["statusText"] == "手冲咖啡中"

        clear_msg = await http.post(
            f"/api/conversations/{admin_conv_id}/messages",
            headers=admin_headers,
            json={"type": "text", "text": "清空状态标签"},
        )
        assert clear_msg.status_code == 201, clear_msg.text
        await _wait_value(
            lambda: bot_message_with(
                admin_conv_id, "状态已清空啦"
            ),
            timeout=12.0,
            label="status clear turn reply",
        )
        await _settle_actor(actor, store)
        profile_cleared = (
            await http.get(
                f"/api/profiles/bot/{bot_id}",
                headers=admin_headers,
            )
        ).json()["profile"]
        assert profile_cleared["statusEmoji"] == ""
        assert profile_cleared["statusText"] == ""
        assert profile_cleared["statusUpdatedAt"] is None
        assert adapter.status_emoji == ""
        assert adapter.status_text == ""

        # ------------------------------------------------------------------
        # 5) Slash command catalog proxied through real chat_server
        # ------------------------------------------------------------------
        skill_result = actor.skill_manager.upsert_skill(
            action="create",
            slug="weekend-food",
            title="周末探店整理",
            summary="按口味与预算整理附近高分餐厅",
            tags=["美食"],
            triggers=["周末吃什么"],
            non_triggers=["普通聊天"],
            body="先问口味，再按预算推荐三家店。",
            user_requested=True,
            command="weekly",
        )
        assert skill_result["ok"] is True, skill_result

        admin_catalog = await http.get(
            f"/api/conversations/{admin_conv_id}/slash-commands",
            headers=admin_headers,
        )
        assert admin_catalog.status_code == 200, admin_catalog.text
        admin_body = admin_catalog.json()
        assert admin_body["fallback"] is False
        assert admin_body["botId"] == "xiaohe"
        assert admin_body["botDisplayName"] == "小禾"
        admin_commands = [
            item["command"] for item in admin_body["commands"]
        ]
        assert "/status" in admin_commands
        assert "/skill:weekend-food" in admin_commands or "/weekly" in admin_commands
        assert "/reset" in admin_commands

        user_catalog = await http.get(
            f"/api/conversations/{user_conv_id}/slash-commands",
            headers=user_headers,
        )
        assert user_catalog.status_code == 200, user_catalog.text
        user_body = user_catalog.json()
        assert user_body["fallback"] is False
        user_commands = [
            item["command"] for item in user_body["commands"]
        ]
        assert "/status" in user_commands
        assert "/weekly" in user_commands
        assert "/reset" not in user_commands

        command_resp = await http.post(
            f"/api/conversations/{admin_conv_id}/command",
            headers=admin_headers,
            json={"command": "/skill:weekend-food 附近拉面"},
        )
        assert command_resp.status_code == 200, command_resp.text
        command_body = command_resp.json()
        assert command_body["ok"] is True
        assert command_body["data"]["skillSlug"] == "weekend-food"
        assert command_body["data"]["woken"] is True
        assert "已唤醒" in str(command_body.get("message") or "")
        assert "先问口味" in command_body["data"]["content"]
        skill_reply = await _wait_value(
            lambda: bot_message_with(
                admin_conv_id, "探店技能已执行"
            ),
            timeout=15.0,
            label="bot skill command conversation reply",
        )
        assert "先问口味再推荐" in str(skill_reply.get("text") or "")
        await _wait_until(
            lambda: any(
                isinstance(event.meta, dict)
                and event.meta.get("skill_slug") == "weekend-food"
                for event in store.fetch_unprocessed(0)
            ),
            timeout=8.0,
            label="skill trigger event injected",
        )
        await _settle_actor(actor, store)

        # Final KV cache invariant after all mixed actions.
        final_epoch = store.get_current_epoch()
        assert final_epoch is not None
        assert int(final_epoch.epoch_id) == epoch_id
        assert str(final_epoch.frozen_zone_a) == frozen_before
        final_rows = _epoch_rows(store, epoch_id)
        assert [
            row
            for row in final_rows
            if int(row["seq"]) <= max_seq_before
        ] == rows_before
    finally:
        if manager is not None:
            try:
                await manager.stop()
            except Exception:  # noqa: BLE001, S110
                pass
        try:
            await control_http.aclose()
        except Exception:  # noqa: BLE001, S110
            pass
        try:
            await http.aclose()
        except Exception:  # noqa: BLE001, S110
            pass
        await _stop_uvicorn(server, server_task)
