from __future__ import annotations

import asyncio
import json
import re
import socket
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from websockets.asyncio.client import connect as ws_connect

from agent_runtime.config import (
    BotConfig,
    HeartbeatConfig,
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    SkillsPolicyConfig,
    SocialDriveConfig,
    WebToolsConfig,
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
            raise AssertionError(
                f"condition not met before timeout: {label}"
            )
        await asyncio.sleep(0.03)


async def _wait_value(
    getter: Any, timeout: float = 10.0, label: str = ""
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
    actor: Any, store: Any, timeout: float = 6.0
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
        await asyncio.sleep(0.05)
    raise AssertionError("actor did not become idle in time")


async def _recv_matching(
    ws: Any, predicate: Any, timeout: float = 8.0, label: str = ""
) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise AssertionError(f"websocket frame not received: {label}")
        raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        frame = json.loads(text)
        if isinstance(frame, dict) and predicate(frame):
            return frame


class _ReleaseSmokeLLM:
    def __init__(self) -> None:
        self.calls = 0
        self.feed_post_id = ""

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        del model_override
        self.calls += 1
        all_text = json.dumps(messages, ensure_ascii=False)
        usage = LLMUsage(
            prompt_tokens=20,
            cached_tokens=0,
            completion_tokens=5,
        )
        if json_mode:
            if "冒烟评论" in all_text:
                payload = {
                    "interest_score": 95,
                    "relevance_score": 95,
                    "social_fit": "good_addition",
                    "action": "speak",
                    "reason": "想回复这条评论",
                }
            else:
                payload = {
                    "interest_score": 5,
                    "relevance_score": 5,
                    "social_fit": "already_covered",
                    "action": "silent",
                    "reason": "不插话",
                }
            return LLMResponse(
                content=json.dumps(payload, ensure_ascii=False),
                usage=usage,
            )
        if tools is not None:
            if messages and messages[-1].get("role") == "tool":
                return LLMResponse(content="", usage=usage)
            if "type=feed" in all_text and "冒烟评论" in all_text:
                match = re.search(r"post_id=([0-9a-fA-F-]+)", all_text)
                post_id = (
                    match.group(1)
                    if match
                    else self.feed_post_id
                )
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-release-feed-reply",
                            name="reply_feed_post",
                            arguments_json=json.dumps(
                                {
                                    "post_id": post_id,
                                    "content": "谢谢你的评论，楼中楼回复",
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=usage,
                )
            if "冒烟撤回测试" in all_text:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-release-dm-reply",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {"text": "冒烟回复：收到啦"},
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=usage,
                )
            return LLMResponse(content="", usage=usage)
        return LLMResponse(content="", usage=usage)


def _epochs_snapshot(store: Any) -> list[dict[str, Any]]:
    rows = store.connection.execute(
        "SELECT * FROM compaction_epochs ORDER BY epoch_id ASC"
    ).fetchall()
    return [dict(row) for row in rows]


async def test_v22_release_smoke(tmp_path: Path) -> None:
    server_port = _free_port()
    control_port = _free_port()
    while control_port == server_port:
        control_port = _free_port()
    server_config = ServerConfig(
        host="127.0.0.1",
        port=server_port,
        data_dir=tmp_path / "server-data",
        jwt_secret="v22-release-smoke-secret-key-at-least-32",
        admin_username="admin",
        admin_password="admin-pass",
        runtime_bus_url=f"http://127.0.0.1:{control_port}",
    )
    chat_app = create_app(server_config)
    server, server_task = await _start_uvicorn(chat_app, server_port)
    base_url = f"http://127.0.0.1:{server_port}"
    http = httpx.AsyncClient(
        base_url=base_url, timeout=20.0, trust_env=False
    )
    manager: AgentRuntimeManager | None = None
    client_ws: Any = None
    try:
        # 1) /health version.
        health = await http.get("/health")
        assert health.status_code == 200
        assert health.json()["version"] == "2.3.0"

        admin_login = await http.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-pass"},
        )
        assert admin_login.status_code == 200, admin_login.text
        admin_token = admin_login.json()["accessToken"]
        admin_headers = {
            "Authorization": f"Bearer {admin_token}"
        }

        old_bio = "发布冒烟旧签名"
        created_bot = await http.post(
            "/api/admin/bots",
            headers=admin_headers,
            json={
                "accountId": "xiaohe",
                "displayName": "小禾",
                "bio": old_bio,
            },
        )
        assert created_bot.status_code == 201, created_bot.text
        bot_payload = created_bot.json()
        bot_id = bot_payload["bot"]["id"]
        bot_token = bot_payload["token"]
        bot_headers = {
            "X-Bot-Account": "xiaohe",
            "Authorization": f"Bearer {bot_token}",
        }

        runtime_config = RuntimeConfig(
            control_host="127.0.0.1",
            control_port=control_port,
            chat_server_url=base_url,
            bots_dir=tmp_path / "bots",
            defaults=RuntimeDefaults(
                llm=LlmConfig(
                    base_url=f"{base_url}/v1",
                    api_key="",
                    model="release-smoke-mock",
                    triage_model="release-smoke-triage",
                    context_window_tokens=32000,
                ),
                skills=SkillsPolicyConfig(),
                web=WebToolsConfig(provider="duckduckgo"),
            ),
            bots=[
                BotConfig(
                    id="xiaohe",
                    display_name="小禾",
                    account_id="xiaohe",
                    bot_token=bot_token,
                    bio=old_bio,
                    persona_template="tech_friend",
                    enable_shell=False,
                    enable_web=True,
                    social=SocialDriveConfig(
                        group_reply_threshold=50,
                        feed_reply_threshold=50,
                    ),
                    heartbeat=HeartbeatConfig(enabled=False),
                )
            ],
        )
        llm = _ReleaseSmokeLLM()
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
            response = await http.get(
                "/api/bots", headers=admin_headers
            )
            if response.status_code != 200:
                return False
            return any(
                item.get("id") == bot_id and item.get("online")
                for item in response.json().get("bots", [])
            )

        await _wait_until(
            bot_is_online, timeout=10.0, label="bot online"
        )
        await _wait_until(
            lambda: getattr(adapter, "server_bot_id", None) == bot_id,
            timeout=8.0,
            label="adapter profile synced",
        )

        # 2) Bot self-managed signature: DB + broadcast + silent WS echo.
        client_ws = await ws_connect(
            f"ws://127.0.0.1:{server_port}/ws/client"
        )
        await client_ws.send(
            json.dumps({"type": "auth", "token": admin_token})
        )
        auth_frame = json.loads(
            await asyncio.wait_for(client_ws.recv(), timeout=3.0)
        )
        assert auth_frame.get("type") == "auth.ok"

        new_signature = "今天也在认真生活 v2.2"
        signature_resp = await http.put(
            "/internal/bots/signature",
            headers=bot_headers,
            json={"signature": new_signature},
        )
        assert signature_resp.status_code == 200, signature_resp.text
        signature_bot = signature_resp.json()["bot"]
        assert signature_bot["bio"] == new_signature
        assert signature_bot["bioSource"] == "bot"
        bot_row = chat_app.state.db.get_bot(bot_id)
        assert bot_row is not None
        assert bot_row["bio"] == new_signature
        assert bot_row["bio_source"] == "bot"
        updated_frame = await _recv_matching(
            client_ws,
            lambda frame: (
                frame.get("type") == "bot.updated"
                and frame.get("bot", {}).get("id") == bot_id
                and frame.get("bot", {}).get("bio") == new_signature
            ),
            label="bot.updated signature broadcast",
        )
        assert updated_frame["bot"]["bioSource"] == "bot"
        await client_ws.close()
        client_ws = None
        await _wait_until(
            lambda: (
                adapter.bio == new_signature
                and actor.bot_config.bio == new_signature
            ),
            timeout=8.0,
            label="silent signature echo sync",
        )
        await _settle_actor(actor, store)
        assert not any(
            "管理员更新了" in str(delta)
            for delta in store.get_zone_c_deltas()
        )

        # 3) enableWeb hot toggle + persistence.
        assert actor.tool_registry.enable_web is True
        assert "web_search" in actor.tool_registry.names
        assert "fetch_url" in actor.tool_registry.names
        disable_web = await http.put(
            "/api/admin/runtime/bots/xiaohe",
            headers=admin_headers,
            json={"enableWeb": False},
        )
        assert disable_web.status_code == 200, disable_web.text
        assert actor.tool_registry.enable_web is False
        assert "web_search" not in actor.tool_registry.names
        assert "fetch_url" not in actor.tool_registry.names
        override_path = (
            runtime_config.bots_dir / "_runtime_overrides.json"
        )
        assert override_path.is_file()
        persisted_off = json.loads(
            override_path.read_text(encoding="utf-8")
        )
        assert persisted_off["bots"]["xiaohe"]["enable_web"] is False
        enable_web = await http.put(
            "/api/admin/runtime/bots/xiaohe",
            headers=admin_headers,
            json={"enableWeb": True},
        )
        assert enable_web.status_code == 200, enable_web.text
        assert actor.tool_registry.enable_web is True
        assert "web_search" in actor.tool_registry.names
        assert "fetch_url" in actor.tool_registry.names
        persisted_on = json.loads(
            override_path.read_text(encoding="utf-8")
        )
        assert persisted_on["bots"]["xiaohe"]["enable_web"] is True

        # 4) Feed comment auto-threaded reply.
        post_resp = await http.post(
            "/api/feed/posts",
            headers=admin_headers,
            json={"content": "冒烟动态：周末咖啡"},
        )
        assert post_resp.status_code == 201, post_resp.text
        post_id = post_resp.json()["post"]["id"]
        llm.feed_post_id = post_id
        comment_resp = await http.post(
            f"/api/feed/posts/{post_id}/replies",
            headers=admin_headers,
            json={"content": "冒烟评论：这杯咖啡看起来不错"},
        )
        assert comment_resp.status_code == 201, comment_resp.text
        trigger_reply_id = comment_resp.json()["reply"]["id"]

        async def find_bot_feed_reply() -> dict[str, Any] | None:
            response = await http.get(
                f"/api/feed/posts/{post_id}/replies",
                headers=admin_headers,
            )
            if response.status_code != 200:
                return None
            for reply in response.json().get("replies", []):
                if reply.get("authorType") == "bot":
                    return reply
            return None

        bot_feed_reply = await _wait_value(
            find_bot_feed_reply,
            timeout=12.0,
            label="bot nested feed reply",
        )
        assert bot_feed_reply["parentReplyId"] == trigger_reply_id
        assert bot_feed_reply["content"] == "谢谢你的评论，楼中楼回复"
        await _settle_actor(actor, store)

        # 5) Recalled user message purges Bot session context but keeps epochs.
        conv_resp = await http.post(
            "/api/conversations",
            headers=admin_headers,
            json={"type": "direct", "botIds": [bot_id]},
        )
        assert conv_resp.status_code in (200, 201), conv_resp.text
        dm_id = conv_resp.json()["conversation"]["id"]
        message_resp = await http.post(
            f"/api/conversations/{dm_id}/messages",
            headers=admin_headers,
            json={
                "type": "text",
                "text": "冒烟撤回测试：请回我",
            },
        )
        assert message_resp.status_code == 201, message_resp.text
        user_message_id = message_resp.json()["message"]["id"]

        async def find_bot_dm_reply() -> dict[str, Any] | None:
            response = await http.get(
                f"/api/conversations/{dm_id}/messages",
                headers=admin_headers,
                params={"limit": 100},
            )
            if response.status_code != 200:
                return None
            for message in response.json().get("messages", []):
                if (
                    message.get("senderType") == "bot"
                    and "冒烟回复" in str(message.get("text") or "")
                ):
                    return message
            return None

        bot_dm_reply = await _wait_value(
            find_bot_dm_reply,
            timeout=12.0,
            label="bot dm reply",
        )
        assert bot_dm_reply is not None
        await _settle_actor(actor, store)
        dm_events_before = [
            event
            for event in store.fetch_unprocessed(0)
            if str(event.channel_id) == dm_id
        ]
        assert any(
            event.external_msg_id == user_message_id
            and event.role == "user"
            for event in dm_events_before
        )
        user_seq = next(
            int(event.seq)
            for event in dm_events_before
            if event.external_msg_id == user_message_id
        )
        assert any(
            event.role == "assistant" and int(event.seq) > user_seq
            for event in dm_events_before
        )
        assert any(
            event.role == "tool" and int(event.seq) > user_seq
            for event in dm_events_before
        )
        epochs_before = _epochs_snapshot(store)
        assert epochs_before
        assert any(
            str(row.get("frozen_zone_a") or "").strip()
            for row in epochs_before
        )

        delete_resp = await http.delete(
            f"/api/conversations/{dm_id}/messages/{user_message_id}",
            headers=admin_headers,
        )
        assert delete_resp.status_code == 200, delete_resp.text
        await _wait_until(
            lambda: any(
                log.get("detail", {}).get("message_id")
                == user_message_id
                for log in store.list_audit_logs(
                    event_type="message_purged"
                )
            ),
            timeout=8.0,
            label="message_purged audit",
        )
        dm_events_after = [
            event
            for event in store.fetch_unprocessed(0)
            if str(event.channel_id) == dm_id
        ]
        assert dm_events_after == []
        assert _epochs_snapshot(store) == epochs_before
    finally:
        if client_ws is not None:
            try:
                await client_ws.close()
            except Exception:  # noqa: BLE001, S110
                pass
        if manager is not None:
            await manager.stop()
        await http.aclose()
        await _stop_uvicorn(server, server_task)
