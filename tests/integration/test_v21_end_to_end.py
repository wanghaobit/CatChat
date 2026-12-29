from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import time
from pathlib import Path
from typing import Any

import httpx
import yaml
from websockets.asyncio.client import connect as ws_connect

from agent_runtime.config import load_config
from agent_runtime.llm_client import LLMResponse, LLMToolCall, LLMUsage
from agent_runtime.main import AgentRuntimeManager
from agent_runtime.prompt_builder import PromptBuilder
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


async def _start_uvicorn(
    app: Any, port: int
) -> tuple[Any, asyncio.Task[Any]]:
    import uvicorn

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


async def _stop_uvicorn(server: Any, task: asyncio.Task[Any]) -> None:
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


class _V21MockLLM:
    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.calls: list[dict[str, Any]] = []

    @staticmethod
    def _last_user_text(messages: list[dict[str, Any]]) -> str:
        for message in reversed(messages):
            if message.get("role") != "user":
                continue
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

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        prompt = json.dumps(messages, ensure_ascii=False)
        self.prompts.append(prompt)
        self.calls.append(
            {
                "messages": json.loads(prompt),
                "tools": tools,
                "json_mode": json_mode,
                "model_override": model_override,
            }
        )
        if tools is None:
            return LLMResponse(
                content=json.dumps(
                    {
                        "action": "do_nothing",
                        "impulse": 0,
                        "reason": "integration quiet",
                    },
                    ensure_ascii=False,
                ),
                usage=LLMUsage(),
            )
        last = messages[-1] if messages else {}
        if last.get("role") == "tool":
            previous = messages[-2] if len(messages) >= 2 else {}
            raw_calls = previous.get("tool_calls") or []
            previous_name = ""
            if raw_calls and isinstance(raw_calls[0], dict):
                previous_name = str(
                    (raw_calls[0].get("function") or {}).get("name") or ""
                )
            if previous_name == "start_background_job":
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-reply-start",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {"text": "已启动后台任务"},
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=LLMUsage(),
                )
            if previous_name == "cancel_job":
                return LLMResponse(
                    content="",
                    tool_calls=[
                        LLMToolCall(
                            id="call-reply-cancel",
                            name="send_reply",
                            arguments_json=json.dumps(
                                {"text": "已停止后台任务"},
                                ensure_ascii=False,
                            ),
                        )
                    ],
                    usage=LLMUsage(),
                )
            return LLMResponse(content="", usage=LLMUsage())
        text = self._last_user_text(messages)
        if "启动长任务" in text:
            return self._tool_call(
                "call-start-long",
                "start_background_job",
                {
                    "title": "长任务",
                    "command": "echo long-started && sleep 30",
                    "timeout_seconds": 60,
                },
            )
        if "启动短任务" in text:
            return self._tool_call(
                "call-start-short",
                "start_background_job",
                {
                    "title": "短任务",
                    "command": "echo done-ok",
                    "timeout_seconds": 30,
                },
            )
        if "取消后台任务" in text:
            match = re.search(r"job_id=(job_[A-Za-z0-9]+)", text)
            return self._tool_call(
                "call-cancel",
                "cancel_job",
                {
                    "job_id": match.group(1) if match else "",
                    "reason": "integration_cancel",
                },
            )
        if "随便聊聊" in text:
            return self._tool_call(
                "call-chat",
                "send_reply",
                {"text": "在呢"},
            )
        if "发送文件" in text:
            return self._tool_call(
                "call-file",
                "send_reply",
                {"text": "文件发你", "file_path": "report.txt"},
            )
        if "后台任务汇报" in text or "后台任务结果" in text:
            reply = (
                "后台任务完成了，输出 done-ok"
                if "done-ok" in text
                else "后台任务已完成"
            )
            return self._tool_call(
                "call-job-report",
                "send_reply",
                {"text": reply},
            )
        return LLMResponse(content="", usage=LLMUsage())

    @staticmethod
    def _tool_call(
        call_id: str, name: str, arguments: dict[str, Any]
    ) -> LLMResponse:
        return LLMResponse(
            content="",
            tool_calls=[
                LLMToolCall(
                    id=call_id,
                    name=name,
                    arguments_json=json.dumps(
                        arguments, ensure_ascii=False
                    ),
                )
            ],
            usage=LLMUsage(),
        )


def _write_runtime_yaml(
    tmp_path: Path,
    *,
    server_url: str,
    control_port: int,
    bot_token: str,
) -> Path:
    bots_dir = tmp_path / "bots"
    bots_dir.mkdir(parents=True, exist_ok=True)
    data = {
        "runtime": {
            "control_host": "127.0.0.1",
            "control_port": control_port,
            "chat_server_url": server_url,
            "bots_dir": str(bots_dir),
        },
        "timezone": "Asia/Shanghai",
        "providers": {
            "deepseek": {
                "base_url": f"{server_url}/v1",
                "api_key": "sk-global-secret",
                "default_model": "deepseek-chat",
            },
            "local": {
                "base_url": "http://127.0.0.1:11434/v1",
                "api_key": "local-secret-key",
                "default_model": "local-model",
            },
        },
        "defaults": {
            "llm": {
                "provider": "deepseek",
                "base_url": f"{server_url}/v1",
                "api_key": "sk-global-secret",
                "model": "deepseek-chat",
                "triage_model": "triage-mock",
                "context_window_tokens": 32000,
            },
            "skills": {
                "max_active_skills": 12,
                "auto_create_cooldown_turns": 10,
                "auto_create_cooldown_hours": 12,
                "similarity_block_threshold": 0.5,
            },
        },
        "bots": [
            {
                "id": "xiaohe",
                "display_name": "小禾",
                "account_id": "xiaohe",
                "bot_token": bot_token,
                "bio": "喜欢折腾代码、咖啡和深夜听歌",
                "persona_template": "tech_friend",
                "enable_shell": True,
                "social": {
                    "group_reply_threshold": 55,
                    "feed_reply_threshold": 60,
                    "turn_continuation_drive": 25,
                    "proactive_feed_post_drive": 25,
                    "proactive_dm_drive": 15,
                },
                "heartbeat": {
                    "enabled": False,
                    "min_interval_minutes": 60,
                    "max_interval_minutes": 240,
                    "quiet_hours_start": "23:30",
                    "quiet_hours_end": "08:00",
                    "max_daily_proactive_posts": 3,
                    "max_daily_proactive_dms": 1,
                },
                "llm": {},
            }
        ],
    }
    path = tmp_path / "bots.yaml"
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return path


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


async def test_v21_end_to_end_slash_files_rename_and_full_duplex(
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
        jwt_secret="v21-integration-secret-key-at-least-32-chars",
        admin_username="admin",
        admin_password="admin-pass",
        runtime_bus_url=f"http://127.0.0.1:{control_port}",
    )
    chat_app = create_app(server_config)
    server, server_task = await _start_uvicorn(chat_app, server_port)
    base_url = f"http://127.0.0.1:{server_port}"
    http = httpx.AsyncClient(
        base_url=base_url, timeout=15.0, trust_env=False
    )
    managers: list[AgentRuntimeManager] = []
    ws_client: Any = None

    try:
        admin_login = await http.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-pass"},
        )
        assert admin_login.status_code == 200, admin_login.text
        admin_headers = {
            "Authorization": f"Bearer {admin_login.json()['accessToken']}"
        }
        bot_create = await http.post(
            "/api/admin/bots",
            headers=admin_headers,
            json={
                "accountId": "xiaohe",
                "displayName": "小禾",
                "bio": "喜欢折腾代码、咖啡和深夜听歌",
            },
        )
        assert bot_create.status_code == 201, bot_create.text
        bot_data = bot_create.json()
        bot_id = bot_data["bot"]["id"]
        bot_token = bot_data["token"]

        yaml_path = _write_runtime_yaml(
            tmp_path,
            server_url=base_url,
            control_port=control_port,
            bot_token=bot_token,
        )

        def make_factory(record: list[_V21MockLLM]) -> Any:
            def factory(_bot: Any, _resolved: Any) -> _V21MockLLM:
                llm = _V21MockLLM()
                record.append(llm)
                return llm

            return factory

        first_llms: list[_V21MockLLM] = []
        runtime_config = load_config(yaml_path, env={})
        manager = AgentRuntimeManager(
            runtime_config,
            llm_factory=make_factory(first_llms),
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
            feed_read_delay_range=(0.0, 0.0),
            start_control_bus=True,
        )
        managers.append(manager)
        await manager.start()
        assert manager.control_port == control_port

        async def bot_online() -> bool:
            resp = await http.get(
                "/api/bots", headers=admin_headers
            )
            if resp.status_code != 200:
                return False
            return any(
                item["id"] == bot_id and bool(item.get("online"))
                for item in resp.json().get("bots", [])
            )

        await _wait_until(bot_online, timeout=8.0, label="bot online")
        conv_resp = await http.post(
            "/api/conversations",
            headers=admin_headers,
            json={"type": "direct", "botIds": [bot_id]},
        )
        assert conv_resp.status_code in {200, 201}, conv_resp.text
        conv_id = conv_resp.json()["conversation"]["id"]

        # 1) Ephemeral slash commands: /status, /model hot switch, /reset.
        status_resp = await http.post(
            f"/api/conversations/{conv_id}/command",
            headers=admin_headers,
            json={"command": "/status"},
        )
        assert status_resp.status_code == 200, status_resp.text
        status_body = status_resp.json()
        assert status_body["ok"] is True
        assert status_body["ephemeral"] is True
        assert status_body["botAccountId"] == "xiaohe"
        assert status_body["data"]["epochId"] >= 1
        assert "Asia/Shanghai" in status_body["message"]

        model_resp = await http.post(
            f"/api/conversations/{conv_id}/command",
            headers=admin_headers,
            json={"command": "/model local/local-model"},
        )
        assert model_resp.status_code == 200, model_resp.text
        model_body = model_resp.json()
        assert model_body["ok"] is True
        assert model_body["data"]["provider"] == "local"
        assert model_body["data"]["model"] == "local-model"
        config_resp = await http.get(
            "/api/admin/runtime/config", headers=admin_headers
        )
        assert config_resp.status_code == 200, config_resp.text
        config_body = config_resp.json()
        bot_view = next(
            item
            for item in config_body["bots"]
            if item["accountId"] == "xiaohe"
        )
        assert bot_view["resolvedLlm"]["provider"] == "local"
        assert bot_view["resolvedLlm"]["model"] == "local-model"
        assert "local-secret-key" not in json.dumps(config_body)
        assert "sk-global-secret" not in json.dumps(config_body)

        store = manager.stores["xiaohe"]
        workspace = manager.workspaces["xiaohe"]
        tracked_files = [
            workspace.agent_path,
            workspace.soul_path,
            workspace.memory_path,
            workspace.user_path,
            workspace.registry_path,
        ]
        snapshots = {
            path: path.read_bytes()
            for path in tracked_files
            if path.exists()
        }
        assert workspace.agent_path in snapshots
        epoch_before = store.get_current_epoch()
        assert epoch_before is not None
        old_epoch_id = int(epoch_before.epoch_id)

        reset_issue = await http.post(
            f"/api/conversations/{conv_id}/command",
            headers=admin_headers,
            json={"command": "/reset"},
        )
        assert reset_issue.status_code == 200, reset_issue.text
        issue_body = reset_issue.json()
        assert issue_body["ok"] is True
        assert issue_body["requiresConfirmation"] is True
        token = issue_body["confirmToken"]
        assert re.fullmatch(r"[A-Z0-9]{6}", token)
        assert issue_body["confirmCommand"] == f"/reset confirm {token}"
        assert store.get_current_epoch().epoch_id == old_epoch_id

        reset_confirm = await http.post(
            f"/api/conversations/{conv_id}/command",
            headers=admin_headers,
            json={"command": f"/reset confirm {token}"},
        )
        assert reset_confirm.status_code == 200, reset_confirm.text
        confirm_body = reset_confirm.json()
        assert confirm_body["ok"] is True
        assert confirm_body["data"]["newEpoch"] == old_epoch_id + 1
        assert store.get_current_epoch().epoch_id == old_epoch_id + 1
        expected_zone_a = PromptBuilder.build_zone_a(
            workspace, manager.skill_managers["xiaohe"]
        )
        assert store.get_current_epoch()["frozen_zone_a"] == expected_zone_a
        for path, content in snapshots.items():
            assert path.read_bytes() == content, path
        messages_after_reset = await http.get(
            f"/api/conversations/{conv_id}/messages",
            headers=admin_headers,
        )
        assert messages_after_reset.status_code == 200
        assert messages_after_reset.json()["messages"] == []

        # 2) Bot sends a real workspace file; client downloads identical bytes.
        report_bytes = b"col1,col2\n1,2\n"
        report_path = workspace.workspace_dir / "report.txt"
        report_path.write_bytes(report_bytes)
        file_send = await http.post(
            f"/api/conversations/{conv_id}/messages",
            headers=admin_headers,
            json={"type": "text", "text": "发送文件"},
        )
        assert file_send.status_code == 201, file_send.text

        async def _find_bot_file_message() -> dict[str, Any] | None:
            resp = await http.get(
                f"/api/conversations/{conv_id}/messages",
                headers=admin_headers,
                params={"type": "file"},
            )
            if resp.status_code != 200:
                return None
            for message in resp.json().get("messages", []):
                if (
                    message.get("senderType") == "bot"
                    and (message.get("attachment") or {}).get("id")
                ):
                    return message
            return None

        await _wait_until(
            lambda: _find_bot_file_message(),
            timeout=10.0,
            label="bot file message",
        )
        file_message = await _find_bot_file_message()
        assert file_message is not None
        upload_id = file_message["attachment"]["id"]
        assert file_message["attachment"]["filename"] == "report.txt"
        media_resp = await http.get(
            f"/api/media/{upload_id}", headers=admin_headers
        )
        assert media_resp.status_code == 200, media_resp.text
        assert media_resp.content == report_bytes

        # 3) Admin renames the bot -> WS bot.updated updates runtime memory.
        ws_client = await ws_connect(
            f"ws://127.0.0.1:{server_port}/ws/client"
        )
        await ws_client.send(
            json.dumps(
                {
                    "type": "auth",
                    "token": admin_headers["Authorization"].split(" ", 1)[1],
                }
            )
        )
        auth_frame = json.loads(
            await asyncio.wait_for(ws_client.recv(), timeout=3.0)
        )
        assert auth_frame.get("type") == "auth.ok"

        rename_resp = await http.patch(
            f"/api/admin/bots/{bot_id}",
            headers=admin_headers,
            json={
                "displayName": "管理员新名",
                "bio": "管理员新签名",
            },
        )
        assert rename_resp.status_code == 200, rename_resp.text
        assert rename_resp.json()["bot"]["displayName"] == "管理员新名"
        assert rename_resp.json()["bot"]["profileSource"] == "admin"

        updated_frame: dict[str, Any] | None = None
        deadline = asyncio.get_running_loop().time() + 5.0
        while asyncio.get_running_loop().time() < deadline:
            try:
                raw = await asyncio.wait_for(ws_client.recv(), timeout=1.0)
            except TimeoutError:
                break
            frame = json.loads(
                raw.decode("utf-8") if isinstance(raw, bytes) else raw
            )
            if frame.get("type") == "bot.updated":
                updated_frame = frame
                break
        assert updated_frame is not None
        assert updated_frame["bot"]["displayName"] == "管理员新名"
        assert updated_frame["bot"]["profileSource"] == "admin"
        await _wait_until(
            lambda: manager.actors["xiaohe"].display_name == "管理员新名",
            timeout=5.0,
            label="runtime profile hot update",
        )
        assert (
            manager.actors["xiaohe"].bot_config.display_name
            == "管理员新名"
        )
        assert (
            manager.actors["xiaohe"].bot_config.bio
            == "管理员新签名"
        )

        await ws_client.close()
        ws_client = None
        await manager.stop()
        managers.remove(manager)
        store.close()

        # Restart runtime from YAML (old seed name); syncMode=seed preserves
        # the server's admin-edited authoritative profile.
        second_llms: list[_V21MockLLM] = []
        fresh_config = load_config(yaml_path, env={})
        assert fresh_config.bots[0].display_name == "小禾"
        manager2 = AgentRuntimeManager(
            fresh_config,
            llm_factory=make_factory(second_llms),
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
            feed_read_delay_range=(0.0, 0.0),
            start_control_bus=True,
        )
        managers.append(manager2)
        await manager2.start()
        await _wait_until(
            lambda: manager2.actors["xiaohe"].display_name == "管理员新名",
            timeout=8.0,
            label="authoritative profile seed",
        )
        assert (
            manager2.actors["xiaohe"].bot_config.bio == "管理员新签名"
        )
        bots_after_restart = await http.get(
            "/api/bots", headers=admin_headers
        )
        bot_entry = next(
            item
            for item in bots_after_restart.json()["bots"]
            if item["id"] == bot_id
        )
        assert bot_entry["displayName"] == "管理员新名"
        assert bot_entry["profileSource"] == "admin"
        await _wait_until(bot_online, timeout=8.0, label="bot online again")

        async def _messages() -> list[dict[str, Any]]:
            resp = await http.get(
                f"/api/conversations/{conv_id}/messages",
                headers=admin_headers,
                params={"limit": 200},
            )
            assert resp.status_code == 200, resp.text
            return list(resp.json().get("messages", []))

        async def _send_and_wait(
            text: str, predicate: Any, *, timeout: float = 12.0
        ) -> tuple[dict[str, Any], float]:
            before_ids = {item["id"] for item in await _messages()}
            started = time.monotonic()
            sent = await http.post(
                f"/api/conversations/{conv_id}/messages",
                headers=admin_headers,
                json={"type": "text", "text": text},
            )
            assert sent.status_code == 201, sent.text
            found: dict[str, Any] | None = None

            async def check() -> bool:
                nonlocal found
                for item in await _messages():
                    if (
                        item["id"] not in before_ids
                        and item.get("senderType") == "bot"
                        and predicate(item)
                    ):
                        found = item
                        return True
                return False

            await _wait_until(check, timeout=timeout, label=text)
            assert found is not None
            return found, time.monotonic() - started

        # 4) Full-duplex: long job, non-blocking chat with [RUNNING JOBS],
        # interruption cancellation (no completion callback).
        start_reply, _ = await _send_and_wait(
            "启动长任务",
            lambda item: item.get("text") == "已启动后台任务",
        )
        assert start_reply["text"] == "已启动后台任务"
        job_manager = manager2.job_managers["xiaohe"]
        running_jobs = job_manager.list_jobs(include_finished=False)
        assert running_jobs
        long_job = running_jobs[0]
        long_job_id = long_job["job_id"]
        long_pid = int(long_job.get("pid") or 0)
        assert long_pid > 0
        assert long_job["status"] == "running"

        chat_reply, chat_elapsed = await _send_and_wait(
            "随便聊聊", lambda item: item.get("text") == "在呢"
        )
        assert chat_reply["text"] == "在呢"
        assert chat_elapsed < 6.0
        actor2 = manager2.actors["xiaohe"]
        mock_llm = actor2.llm_client
        assert any(
            "[RUNNING JOBS]" in prompt
            and long_job_id in prompt
            and "随便聊聊" in prompt
            for prompt in mock_llm.prompts
        )

        cancel_reply, _ = await _send_and_wait(
            "取消后台任务",
            lambda item: item.get("text") == "已停止后台任务",
        )
        assert cancel_reply["text"] == "已停止后台任务"
        await _wait_until(
            lambda: job_manager.get_job_output(long_job_id)["status"]
            == "cancelled",
            timeout=6.0,
            label="job cancelled",
        )
        if long_pid:
            await _wait_until(
                lambda: not _pid_alive(long_pid),
                timeout=5.0,
                label="cancelled process gone",
            )
        count_before = len(await _messages())
        await asyncio.sleep(0.5)
        assert len(await _messages()) == count_before
        assert not any(
            "done-ok" in str(item.get("text") or "")
            for item in await _messages()
            if item.get("senderType") == "bot"
        )

        # Natural completion callback wakes the bot to report the result.
        short_report, _ = await _send_and_wait(
            "启动短任务",
            lambda item: (
                "后台任务完成" in str(item.get("text") or "")
                and "done-ok" in str(item.get("text") or "")
            ),
            timeout=15.0,
        )
        assert "done-ok" in short_report["text"]
        short_jobs = job_manager.list_jobs(include_finished=True)
        short_job = next(
            job for job in short_jobs if job.get("title") == "短任务"
        )
        assert short_job["status"] == "completed"
        assert short_job["exit_code"] == 0
        assert "done-ok" in short_job["output_tail"]
    finally:
        if ws_client is not None:
            try:
                await ws_client.close()
            except Exception:  # noqa: BLE001, S110
                pass
        for active in managers:
            try:
                await active.stop()
            except Exception:  # noqa: BLE001, S110
                pass
        await http.aclose()
        await _stop_uvicorn(server, server_task)
