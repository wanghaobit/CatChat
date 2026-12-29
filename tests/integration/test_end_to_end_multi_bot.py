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

from agent_runtime.channels.cli_client import run_cli_session
from agent_runtime.config import (
    BotConfig,
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    SkillsPolicyConfig,
)
from agent_runtime.llm_client import LLMResponse, LLMToolCall, LLMUsage
from agent_runtime.main import AgentRuntimeManager
from chat_server.app import create_app
from chat_server.config import ServerConfig


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _wait_until(predicate: Any, timeout: float = 8.0, label: str = "") -> None:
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


def _content_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text", ""))
            for part in content
            if isinstance(part, dict)
        )
    return ""


def _last_user_text(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            return _content_text(message)
    return ""


class IntegrationMockLLM:
    def __init__(self, bot_id: str) -> None:
        self.bot_id = bot_id
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        self.calls.append(
            {
                "messages": messages,
                "tools": tools,
                "json_mode": json_mode,
                "model_override": model_override,
            }
        )
        all_text = json.dumps(messages, ensure_ascii=False)
        usage = LLMUsage(prompt_tokens=1000, cached_tokens=760, completion_tokens=40)
        if json_mode:
            if "拉花" in all_text or "耶加雪菲" in all_text:
                if self.bot_id == "xiaohe":
                    payload = {
                        "interest_score": 55,
                        "relevance_score": 55,
                        "social_fit": "good_addition",
                        "action": "like_only",
                        "reason": "咖啡照片点个赞",
                    }
                else:
                    payload = {
                        "interest_score": 88,
                        "relevance_score": 86,
                        "social_fit": "good_addition",
                        "action": "speak",
                        "reason": "想问问这杯咖啡的风味",
                    }
            elif self.bot_id == "xiaohe" and "露营" in all_text:
                payload = {
                    "interest_score": 90,
                    "relevance_score": 88,
                    "social_fit": "good_addition",
                    "action": "speak",
                    "reason": "露营可以带手冲咖啡",
                }
            else:
                payload = {
                    "interest_score": 20,
                    "relevance_score": 15,
                    "social_fit": "already_covered",
                    "action": "silent",
                    "reason": "【本轮我不该发言】",
                }
            return LLMResponse(
                content=json.dumps(payload, ensure_ascii=False),
                usage=LLMUsage(prompt_tokens=200, cached_tokens=150, completion_tokens=20),
            )
        if tools is not None:
            if messages and messages[-1].get("role") == "tool":
                return LLMResponse(content="", usage=usage)
            last_text = _last_user_text(messages)
            if "暗号" in last_text:
                match = re.search(r"蓝鲸\d+", all_text)
                phrase = match.group(0) if match else "蓝鲸42"
                if "暗号是" in last_text and "？" not in last_text and "什么" not in last_text:
                    reply = f"记下了，暗号是{phrase}。"
                else:
                    reply = f"你之前说过，暗号是{phrase}，我没忘。"
                return LLMResponse(content=reply, usage=usage)
            if "露营" in last_text and self.bot_id == "xiaohe":
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-group-reply",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {
                                    "text": "露营不错啊，我带手冲咖啡和炉头。",
                                    "reply_to_index": 1,
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=usage,
                )
            if ("拉花" in last_text or "耶加雪菲" in last_text) and self.bot_id == "azhou":
                match = re.search(r"post_id=([0-9a-fA-F-]+)", last_text)
                post_id = match.group(1) if match else ""
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-feed-reply",
                            name="reply_feed_post",
                            arguments_json=json.dumps(
                                {
                                    "post_id": post_id,
                                    "content": "这杯拉花可以啊，看着就香。",
                                },
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=usage,
                )
            return LLMResponse(content="好的。", usage=usage)
        return LLMResponse(content="## 核心事实\n- 集成测试摘要", usage=usage)


class RollingFrames:
    def __init__(self, ws: Any) -> None:
        self.ws = ws
        self.frames: list[dict[str, Any]] = []
        self.changed = asyncio.Event()
        self.task = asyncio.create_task(self._reader())

    async def _reader(self) -> None:
        try:
            async for raw in self.ws:
                text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                frame = json.loads(text)
                if isinstance(frame, dict):
                    self.frames.append(frame)
                    self.changed.set()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            return

    def clear(self) -> None:
        self.frames.clear()

    async def wait_frame(
        self, predicate: Any, timeout: float = 8.0, label: str = ""
    ) -> dict[str, Any]:
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            for frame in self.frames:
                if predicate(frame):
                    return frame
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise AssertionError(
                    f"websocket frame not received: {label}; frames={self.frames[-10:]}"
                )
            self.changed.clear()
            try:
                await asyncio.wait_for(self.changed.wait(), timeout=remaining)
            except TimeoutError:
                pass

    async def close(self) -> None:
        if not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
                pass


async def _start_uvicorn(app: Any, port: int) -> tuple[uvicorn.Server, asyncio.Task[Any]]:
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
    await _wait_until(lambda: server.started, timeout=6.0, label="uvicorn started")
    return server, task


async def _stop_uvicorn(server: uvicorn.Server, task: asyncio.Task[Any]) -> None:
    server.should_exit = True
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=6.0)
    except Exception:  # noqa: BLE001
        if not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
                pass


async def test_end_to_end_multi_bot(tmp_path: Path) -> None:
    server_port = _free_port()
    control_port = _free_port()
    server_config = ServerConfig(
        host="127.0.0.1",
        port=server_port,
        data_dir=tmp_path / "server-data",
        jwt_secret="integration-test-secret-key-at-least-32-chars",
        admin_username="admin",
        admin_password="admin-pass",
    )
    chat_app = create_app(server_config)
    server, server_task = await _start_uvicorn(chat_app, server_port)
    base_url = f"http://127.0.0.1:{server_port}"
    http = httpx.AsyncClient(base_url=base_url, timeout=15.0, trust_env=False)
    manager: AgentRuntimeManager | None = None
    user_ws: Any = None
    rolling: RollingFrames | None = None
    try:
        # 1) Admin login, create user + two bots, user login.
        admin_login = await http.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-pass"},
        )
        assert admin_login.status_code == 200, admin_login.text
        admin_headers = {
            "Authorization": f"Bearer {admin_login.json()['accessToken']}"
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
        assert created_user.status_code == 201, created_user.text
        user_login = await http.post(
            "/api/auth/login",
            json={"username": "wangh", "password": "user-pass"},
        )
        assert user_login.status_code == 200, user_login.text
        user_token = user_login.json()["accessToken"]
        user_headers = {"Authorization": f"Bearer {user_token}"}

        bot_records: dict[str, tuple[str, str]] = {}
        for account_id, display_name, bio in (
            ("xiaohe", "小禾", "喜欢折腾代码、咖啡和深夜听歌"),
            ("azhou", "阿周", "生活观察员，爱看电影和吐槽"),
        ):
            response = await http.post(
                "/api/admin/bots",
                headers=admin_headers,
                json={
                    "accountId": account_id,
                    "displayName": display_name,
                    "bio": bio,
                },
            )
            assert response.status_code == 201, response.text
            data = response.json()
            bot_records[account_id] = (data["bot"]["id"], data["token"])
        xiaohe_id = bot_records["xiaohe"][0]
        azhou_id = bot_records["azhou"][0]

        # 2) Start AgentRuntimeManager with mock LLMs + control bus.
        runtime_config = RuntimeConfig(
            control_host="127.0.0.1",
            control_port=control_port,
            chat_server_url=base_url,
            bots_dir=tmp_path / "bots",
            defaults=RuntimeDefaults(
                llm=LlmConfig(
                    base_url=f"{base_url}/v1",
                    api_key="",
                    model="integration-mock",
                    triage_model="integration-triage",
                    context_window_tokens=32000,
                ),
                skills=SkillsPolicyConfig(),
            ),
            bots=[
                BotConfig(
                    id="xiaohe",
                    display_name="小禾",
                    account_id="xiaohe",
                    bot_token=bot_records["xiaohe"][1],
                    bio="喜欢折腾代码、咖啡和深夜听歌",
                    persona_template="tech_friend",
                    group_interest_threshold=50,
                    feed_interest_threshold=50,
                ),
                BotConfig(
                    id="azhou",
                    display_name="阿周",
                    account_id="azhou",
                    bot_token=bot_records["azhou"][1],
                    bio="生活观察员，爱看电影和吐槽",
                    persona_template="casual_friend",
                    group_interest_threshold=50,
                    feed_interest_threshold=50,
                ),
            ],
        )
        llms = {bot.id: IntegrationMockLLM(bot.id) for bot in runtime_config.bots}
        manager = AgentRuntimeManager(
            runtime_config,
            llm_factory=lambda bot, _cfg: llms[bot.id],
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.3,
            feed_read_delay_range=(0.0, 0.0),
            start_control_bus=True,
        )
        await manager.start()

        async def bots_online() -> bool:
            response = await http.get("/api/bots", headers=user_headers)
            if response.status_code != 200:
                return False
            online = {
                bot["accountId"]: bool(bot.get("online", False))
                for bot in response.json().get("bots", [])
            }
            return online.get("xiaohe") and online.get("azhou")

        await _wait_until(bots_online, timeout=8.0, label="bots online")

        # Create direct + group conversations.
        dm_resp = await http.post(
            "/api/conversations",
            headers=user_headers,
            json={"type": "direct", "botIds": [xiaohe_id]},
        )
        assert dm_resp.status_code in (200, 201), dm_resp.text
        dm_id = dm_resp.json()["conversation"]["id"]
        group_resp = await http.post(
            "/api/conversations",
            headers=user_headers,
            json={
                "type": "group",
                "title": "深夜茶馆",
                "botIds": [xiaohe_id, azhou_id],
            },
        )
        assert group_resp.status_code in (200, 201), group_resp.text
        group_id = group_resp.json()["conversation"]["id"]

        # User realtime WebSocket.
        user_ws = await ws_connect(f"ws://127.0.0.1:{server_port}/ws/client")
        await user_ws.send(json.dumps({"type": "auth", "token": user_token}))
        auth_frame = json.loads(await asyncio.wait_for(user_ws.recv(), timeout=3.0))
        assert auth_frame.get("type") == "auth.ok"
        rolling = RollingFrames(user_ws)

        # 2b) Terminal CLI Attach tells xiaohe the dark phrase.
        attached = await run_cli_session(
            "xiaohe",
            runtime_config,
            mode="attach",
            inputs=["暗号是蓝鲸42", "/exit"],
            print_func=lambda _line: None,
        )
        assert attached["mode"] == "attach"
        assert attached["turns"]
        assert "蓝鲸42" in attached["turns"][0]["reply"]

        # 3a) DM question -> bot reply pushed to /ws/client.
        rolling.clear()
        dm_send = await http.post(
            f"/api/conversations/{dm_id}/messages",
            headers=user_headers,
            json={
                "type": "text",
                "text": "我们刚才说的暗号是什么？",
                "clientNonce": "dm-nonce-1",
            },
        )
        assert dm_send.status_code == 201, dm_send.text
        dm_frame = await rolling.wait_frame(
            lambda frame: frame.get("type") == "message.created"
            and frame.get("message", {}).get("conversationId") == dm_id
            and frame.get("message", {}).get("senderType") == "bot"
            and frame.get("message", {}).get("sender", {}).get("id") == xiaohe_id,
            label="DM reply",
        )
        assert "蓝鲸42" in dm_frame["message"]["text"]

        # 3b) Group @mention -> xiaohe answers via Bot Gateway; azhou stays quiet.
        rolling.clear()
        mention_send = await http.post(
            f"/api/conversations/{group_id}/messages",
            headers=user_headers,
            json={
                "type": "text",
                "text": "@小禾 暗号是什么？",
                "mentionedBotIds": [xiaohe_id],
                "clientNonce": "group-mention-1",
            },
        )
        assert mention_send.status_code == 201, mention_send.text
        mention_frame = await rolling.wait_frame(
            lambda frame: frame.get("type") == "message.created"
            and frame.get("message", {}).get("conversationId") == group_id
            and frame.get("message", {}).get("senderType") == "bot"
            and frame.get("message", {}).get("sender", {}).get("id") == xiaohe_id,
            label="@mention reply",
        )
        assert "蓝鲸42" in mention_frame["message"]["text"]
        await asyncio.sleep(0.4)
        assert not any(
            frame.get("type") == "message.created"
            and frame.get("message", {}).get("conversationId") == group_id
            and frame.get("message", {}).get("sender", {}).get("id") == azhou_id
            for frame in rolling.frames
        )

        # 4) Autonomous group message: xiaohe speaks, azhou silently observes.
        rolling.clear()
        autonomous_send = await http.post(
            f"/api/conversations/{group_id}/messages",
            headers=user_headers,
            json={
                "type": "text",
                "text": "周末去山里露营怎么样，有人带咖啡吗？",
                "clientNonce": "group-auto-1",
            },
        )
        assert autonomous_send.status_code == 201, autonomous_send.text
        auto_frame = await rolling.wait_frame(
            lambda frame: frame.get("type") == "message.created"
            and frame.get("message", {}).get("conversationId") == group_id
            and frame.get("message", {}).get("senderType") == "bot"
            and frame.get("message", {}).get("sender", {}).get("id") == xiaohe_id,
            label="autonomous group reply",
        )
        assert "露营" in auto_frame["message"]["text"]
        await asyncio.sleep(0.5)
        assert not any(
            frame.get("type") == "message.created"
            and frame.get("message", {}).get("conversationId") == group_id
            and frame.get("message", {}).get("sender", {}).get("id") == azhou_id
            for frame in rolling.frames
        )
        # Zero thought leakage in any outbound group history.
        history_resp = await http.get(
            f"/api/conversations/{group_id}/messages",
            headers=user_headers,
            params={"limit": 200},
        )
        assert history_resp.status_code == 200
        for message in history_resp.json().get("messages", []):
            text = str(message.get("text") or "")
            assert "【本轮我不该发言】" not in text
            assert "NO_REPLY" not in text
            assert not text.startswith("<think>")
        azhou_actor = manager.actors["azhou"]
        azhou_store = azhou_actor.store
        assert any(
            log.get("detail", {}).get("reason") == "【本轮我不该发言】"
            for log in azhou_store.list_audit_logs(event_type="triage")
        )
        azhou_events = azhou_store.list_epoch_events(
            azhou_store.get_current_epoch().epoch_id, None
        )
        assert not any(
            event.visibility == "self_sent"
            and event.channel_type == "clawchat_group"
            for event in azhou_events
        )

        # 5) Feed post -> xiaohe likes_only; azhou comments; user sees both frames.
        rolling.clear()
        feed_post_resp = await http.post(
            "/api/feed/posts",
            headers=user_headers,
            json={
                "content": "今天手冲了一杯耶加雪菲，拉花终于成功了 #咖啡",
                "tags": ["咖啡", "日常"],
            },
        )
        assert feed_post_resp.status_code == 201, feed_post_resp.text
        post_id = feed_post_resp.json()["post"]["id"]
        like_frame = await rolling.wait_frame(
            lambda frame: frame.get("type") == "feed.like.updated"
            and frame.get("postId") == post_id
            and frame.get("actorType") == "bot"
            and frame.get("actorId") == xiaohe_id
            and frame.get("liked") is True,
            timeout=10.0,
            label="feed like broadcast",
        )
        assert like_frame["likeCount"] >= 1
        reply_frame = await rolling.wait_frame(
            lambda frame: frame.get("type") == "feed.reply.created"
            and frame.get("postId") == post_id
            and frame.get("reply", {}).get("author", {}).get("id") == azhou_id,
            timeout=10.0,
            label="feed reply broadcast",
        )
        assert "拉花" in reply_frame["reply"]["content"]

        detail = await http.get(
            f"/api/feed/posts/{post_id}", headers=user_headers
        )
        assert detail.status_code == 200, detail.text
        detail_data = detail.json()
        assert detail_data["post"]["likeCount"] >= 1
        assert detail_data["post"]["replyCount"] >= 1
        assert any(
            reply["author"]["id"] == azhou_id
            for reply in detail_data.get("replies", [])
        )
    finally:
        if rolling is not None:
            await rolling.close()
        if user_ws is not None:
            try:
                await user_ws.close()
            except Exception:  # noqa: BLE001, S110
                pass
        if manager is not None:
            await manager.stop()
        await http.aclose()
        await _stop_uvicorn(server, server_task)
