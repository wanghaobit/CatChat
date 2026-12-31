from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from agent_runtime import launcher
from agent_runtime.config import load_config
from agent_runtime.heartbeat import IdleHeartbeatEngine
from agent_runtime.llm_client import LLMResponse, LLMUsage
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


async def _settle_actor(
    actor: Any, store: Any, timeout: float = 5.0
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


def _png(width: int, height: int) -> bytes:
    ihdr = (
        width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
        + b"\x08\x06\x00\x00\x00"
    )
    return (
        b"\x89PNG\r\n\x1a\n"
        + (13).to_bytes(4, "big")
        + b"IHDR"
        + ihdr
        + b"\x00\x00\x00\x00"
    )


class _SmokeLLM:
    def __init__(self) -> None:
        self.calls = 0
        self.prompts: list[str] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        del json_mode, model_override
        self.calls += 1
        self.prompts.append(json.dumps(messages, ensure_ascii=False))
        if tools is None:
            return LLMResponse(
                content=json.dumps(
                    {
                        "action": "do_nothing",
                        "impulse": 0,
                        "reason": "release smoke default no",
                    },
                    ensure_ascii=False,
                ),
                usage=LLMUsage(),
            )
        return LLMResponse(content="", usage=LLMUsage())


def _write_runtime_yaml(
    tmp_path: Path,
    *,
    server_url: str,
    control_port: int,
    bot_token: str,
) -> Path:
    bots_dir = tmp_path / "runtime-bots"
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
                "api_key": "sk-release-smoke-secret",
                "default_model": "deepseek-chat",
            }
        },
        "defaults": {
            "llm": {
                "provider": "deepseek",
                "base_url": f"{server_url}/v1",
                "api_key": "sk-release-smoke-secret",
                "model": "deepseek-chat",
                "triage_model": "deepseek-triage",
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
                "bio": "发布冒烟旧签名",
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
                    "enabled": True,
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
    path = tmp_path / "runtime.yaml"
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return path


def _git(
    repo: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=check,
        timeout=30,
    )


def _run_git_update_smoke(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    update_root = tmp_path / "git-update"
    update_root.mkdir()
    bare = update_root / "remote.git"
    subprocess.run(
        ["git", "init", "--bare", "-b", "main", str(bare)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    seed = update_root / "seed"
    seed.mkdir()
    subprocess.run(
        ["git", "init", "-b", "main", str(seed)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    _git(seed, "config", "user.email", "release@example.com")
    _git(seed, "config", "user.name", "Release Smoke")
    (seed / "app.txt").write_text("version-1\n", encoding="utf-8")
    _git(seed, "add", "app.txt")
    _git(seed, "commit", "-m", "initial release")
    _git(seed, "remote", "add", "origin", str(bare))
    _git(seed, "push", "-u", "origin", "main")
    home = update_root / "home"
    subprocess.run(
        ["git", "clone", str(bare), str(home)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    _git(home, "config", "user.email", "release@example.com")
    _git(home, "config", "user.name", "Release Smoke")
    protected = {
        home / ".env": b"LLM_API_KEY=keep-release-env\n",
        home / "bots.yaml": b"bots:\n  - id: xiaohe\n",
        home / "data" / "chat.sqlite": b"sqlite-release-bytes",
        home / "bots" / "xiaohe" / "SOUL.md": b"# release soul\n",
    }
    for path, content in protected.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    (seed / "app.txt").write_text("version-2\n", encoding="utf-8")
    _git(seed, "add", "app.txt")
    _git(seed, "commit", "-m", "feat: release version 2")
    _git(seed, "push", "origin", "main")

    env_snapshot = dict(os.environ)
    try:
        for key in (
            "CATCHAT_HOME",
            "CATCHAT_DATA_DIR",
            "CATCHAT_BOTS_CONFIG",
            "CATCHAT_UPDATE_REMOTE",
            "CLAWCHAT_HOME",
            "CLAWCHAT_DATA_DIR",
            "CLAWCHAT_BOTS_CONFIG",
            "CLAWCHAT_UPDATE_REMOTE",
        ):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("CATCHAT_SKIP_DEP_SYNC", "1")
        monkeypatch.setenv("CATCHAT_BIN_DIR", str(update_root / "bin"))
        monkeypatch.setattr(
            launcher, "_gateway_is_running", lambda _home: False
        )

        def fail_restart(*_args: Any, **_kwargs: Any) -> int:
            raise AssertionError("restart must not run with --no-restart")

        monkeypatch.setattr(launcher, "_gateway_restart", fail_restart)

        old_hash = _git(
            home, "rev-parse", "--short", "HEAD"
        ).stdout.strip()
        check_code = launcher.main(
            ["update", "--check"], home=home
        )
        assert check_code == 0
        assert _git(home, "rev-parse", "--short", "HEAD").stdout.strip() == old_hash
        assert (home / "app.txt").read_text(encoding="utf-8") == "version-1\n"
        for path, content in protected.items():
            assert path.read_bytes() == content

        update_code = launcher.main(
            ["update", "--no-restart"], home=home
        )
        assert update_code == 0
        new_hash = _git(home, "rev-parse", "--short", "HEAD").stdout.strip()
        assert new_hash != old_hash
        assert (home / "app.txt").read_text(encoding="utf-8") == "version-2\n"
        for path, content in protected.items():
            assert path.read_bytes() == content
    finally:
        os.environ.clear()
        os.environ.update(env_snapshot)


async def test_v21_round3_release_smoke(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server_port = _free_port()
    control_port = _free_port()
    while control_port == server_port:
        control_port = _free_port()
    server_config = ServerConfig(
        host="127.0.0.1",
        port=server_port,
        data_dir=tmp_path / "server-data",
        jwt_secret="round3-release-smoke-secret-key-at-least-32",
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
    try:
        admin_login = await http.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-pass"},
        )
        assert admin_login.status_code == 200, admin_login.text
        admin_headers = {
            "Authorization": f"Bearer {admin_login.json()['accessToken']}"
        }

        # 1) Health/version + default admin avatar seeding.
        health = await http.get("/health")
        assert health.status_code == 200
        health_body = health.json()
        assert health_body["version"] == "2.4.0"
        assert health_body["service"] == "catchat"
        assert health_body["ok"] is True

        me = await http.get("/api/me", headers=admin_headers)
        assert me.status_code == 200
        admin_user = me.json()["user"]
        assert admin_user["avatarUrl"] is not None
        assert admin_user["avatarUrl"].startswith("/api/avatars/")
        avatar_upload_id = admin_user["avatarUrl"].rsplit("/", 1)[1]
        assert avatar_upload_id
        avatar_resp = await http.get(
            admin_user["avatarUrl"], headers=admin_headers
        )
        assert avatar_resp.status_code == 200
        asset_path = (
            Path(__file__).resolve().parents[2]
            / "chat_server"
            / "assets"
            / "default_admin_avatar.jpg"
        )
        assert avatar_resp.content == asset_path.read_bytes()

        normal_user_resp = await http.post(
            "/api/admin/users",
            headers=admin_headers,
            json={
                "username": "release-user",
                "displayName": "冒烟用户",
                "password": "user-pass",
            },
        )
        assert normal_user_resp.status_code == 201, normal_user_resp.text
        normal_login = await http.post(
            "/api/auth/login",
            json={"username": "release-user", "password": "user-pass"},
        )
        assert normal_login.status_code == 200
        user_headers = {
            "Authorization": f"Bearer {normal_login.json()['accessToken']}"
        }

        bot_create = await http.post(
            "/api/admin/bots",
            headers=admin_headers,
            json={
                "accountId": "xiaohe",
                "displayName": "小禾",
                "bio": "发布冒烟旧签名",
            },
        )
        assert bot_create.status_code == 201, bot_create.text
        bot_data = bot_create.json()
        bot_id = bot_data["bot"]["id"]
        bot_token = bot_data["token"]

        # 2) Admin rename sets profileSource=admin and survives seed sync.
        rename = await http.patch(
            f"/api/admin/bots/{bot_id}",
            headers=admin_headers,
            json={"displayName": "管理员新名", "bio": "管理员签名"},
        )
        assert rename.status_code == 200, rename.text
        assert rename.json()["bot"]["displayName"] == "管理员新名"
        assert rename.json()["bot"]["profileSource"] == "admin"

        yaml_path = _write_runtime_yaml(
            tmp_path,
            server_url=base_url,
            control_port=control_port,
            bot_token=bot_token,
        )
        llms: list[_SmokeLLM] = []

        def llm_factory(_bot: Any, _resolved: Any) -> _SmokeLLM:
            llm = _SmokeLLM()
            llms.append(llm)
            return llm

        runtime_config = load_config(yaml_path, env={})
        manager = AgentRuntimeManager(
            runtime_config,
            llm_factory=llm_factory,
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
            feed_read_delay_range=(0.0, 0.0),
            start_control_bus=True,
        )
        managers.append(manager)
        await manager.start()
        assert manager.control_port == control_port

        async def bot_online() -> bool:
            resp = await http.get("/api/bots", headers=admin_headers)
            if resp.status_code != 200:
                return False
            return any(
                item["id"] == bot_id and bool(item.get("online"))
                for item in resp.json().get("bots", [])
            )

        await _wait_until(bot_online, timeout=8.0, label="bot online")
        assert manager.actors["xiaohe"].display_name == "管理员新名"

        bot_headers = {
            "X-Bot-Account": "xiaohe",
            "Authorization": f"Bearer {bot_token}",
        }
        seed_resp = await http.put(
            "/internal/bots/profile",
            headers=bot_headers,
            json={
                "displayName": "配置种子旧名",
                "bio": "配置种子旧签名",
                "syncMode": "seed",
            },
        )
        assert seed_resp.status_code == 200, seed_resp.text
        assert seed_resp.json()["bot"]["displayName"] == "管理员新名"
        assert seed_resp.json()["bot"]["bio"] == "管理员签名"
        assert seed_resp.json()["bot"]["profileSource"] == "admin"

        # 3) Admin timezone syncs runtime; normal user timezone is personal only.
        admin_tz = await http.put(
            "/api/me",
            headers=admin_headers,
            json={"timezone": "Asia/Tokyo"},
        )
        assert admin_tz.status_code == 200, admin_tz.text
        assert admin_tz.json()["user"]["timezone"] == "Asia/Tokyo"
        await _wait_until(
            lambda: manager.config.timezone == "Asia/Tokyo",
            timeout=5.0,
            label="admin timezone sync",
        )

        normal_tz = await http.put(
            "/api/me",
            headers=user_headers,
            json={"timezone": "Europe/London"},
        )
        assert normal_tz.status_code == 200
        assert normal_tz.json()["user"]["timezone"] == "Europe/London"
        await asyncio.sleep(0.1)
        assert manager.config.timezone == "Asia/Tokyo"
        runtime_cfg = await http.get(
            "/api/admin/runtime/config", headers=admin_headers
        )
        assert runtime_cfg.status_code == 200
        assert runtime_cfg.json()["timezone"] == "Asia/Tokyo"
        assert "sk-release-smoke-secret" not in runtime_cfg.text

        # 4) Real PNG dimension probing + typed message history filtering.
        image_upload = await http.post(
            "/api/uploads",
            headers={**admin_headers, "Content-Type": "image/png"},
            params={"kind": "image", "filename": "smoke.png"},
            content=_png(64, 32),
        )
        assert image_upload.status_code == 201, image_upload.text
        image_upload_body = image_upload.json()["upload"]
        assert image_upload_body["kind"] == "image"
        assert image_upload_body["width"] == 64
        assert image_upload_body["height"] == 32
        image_upload_id = image_upload_body["id"]

        file_upload = await http.post(
            "/api/uploads",
            headers={**admin_headers, "Content-Type": "text/plain"},
            params={"kind": "file", "filename": "notes.txt"},
            content=b"release notes\n",
        )
        assert file_upload.status_code == 201, file_upload.text
        file_upload_id = file_upload.json()["upload"]["id"]

        conv_resp = await http.post(
            "/api/conversations",
            headers=admin_headers,
            json={"type": "direct", "botIds": [bot_id]},
        )
        assert conv_resp.status_code in {200, 201}, conv_resp.text
        conv_id = conv_resp.json()["conversation"]["id"]

        for payload in (
            {"type": "text", "text": "发布冒烟消息"},
            {"type": "image", "uploadId": image_upload_id},
            {"type": "file", "uploadId": file_upload_id},
        ):
            sent = await http.post(
                f"/api/conversations/{conv_id}/messages",
                headers=admin_headers,
                json=payload,
            )
            assert sent.status_code == 201, sent.text

        image_history = await http.get(
            f"/api/conversations/{conv_id}/messages",
            headers=admin_headers,
            params={"type": "image"},
        )
        assert image_history.status_code == 200
        image_messages = image_history.json()["messages"]
        assert len(image_messages) == 1
        assert image_messages[0]["type"] == "image"
        assert image_messages[0]["attachment"]["id"] == image_upload_id
        assert image_messages[0]["attachment"]["width"] == 64
        assert image_messages[0]["attachment"]["height"] == 32

        file_history = await http.get(
            f"/api/conversations/{conv_id}/messages",
            headers=admin_headers,
            params={"type": "file"},
        )
        assert file_history.status_code == 200
        file_messages = file_history.json()["messages"]
        assert len(file_messages) == 1
        assert file_messages[0]["type"] == "file"
        assert file_messages[0]["attachment"]["filename"] == "notes.txt"

        text_history = await http.get(
            f"/api/conversations/{conv_id}/messages",
            headers=admin_headers,
            params={"type": "text"},
        )
        assert text_history.status_code == 200
        text_messages = text_history.json()["messages"]
        assert any(
            item["type"] == "text" and item["text"] == "发布冒烟消息"
            for item in text_messages
        )
        assert all(item["type"] == "text" for item in text_messages)

        actor = manager.actors["xiaohe"]
        store = manager.stores["xiaohe"]
        workspace = manager.workspaces["xiaohe"]
        await asyncio.sleep(0.2)
        await _settle_actor(actor, store)

        async def all_messages() -> list[dict[str, Any]]:
            resp = await http.get(
                f"/api/conversations/{conv_id}/messages",
                headers=admin_headers,
                params={"limit": 200},
            )
            assert resp.status_code == 200
            return list(resp.json()["messages"])

        messages_before_commands = await all_messages()

        tracked_files = {
            "AGENT.md": workspace.agent_path,
            "SOUL.md": workspace.soul_path,
            "MEMORY.md": workspace.memory_path,
            "USER.md": workspace.user_path,
        }
        file_snapshots = {
            name: path.read_bytes()
            for name, path in tracked_files.items()
            if path.exists()
        }
        assert {"AGENT.md", "SOUL.md", "MEMORY.md", "USER.md"} <= set(
            file_snapshots
        )
        skills_snapshots = {
            str(path.relative_to(workspace.skills_dir)): path.read_bytes()
            for path in workspace.skills_dir.rglob("*")
            if path.is_file()
        }

        # 5) Slash commands: /status, /reset hard denied, two-step /reset.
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
        assert int(status_body["data"]["epochId"]) >= 1

        epoch_before_reset = store.get_current_epoch()
        assert epoch_before_reset is not None
        old_epoch_id = int(epoch_before_reset["epoch_id"])

        hard_reset = await http.post(
            f"/api/conversations/{conv_id}/command",
            headers=admin_headers,
            json={"command": "/reset hard"},
        )
        assert hard_reset.status_code == 200, hard_reset.text
        hard_body = hard_reset.json()
        assert hard_body["ok"] is False
        assert hard_body["title"] == "不支持的重置方式"
        assert "不支持硬重置" in hard_body["message"]
        assert store.get_current_epoch()["epoch_id"] == old_epoch_id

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
        assert issue_body["data"]["hardResetSupported"] is False
        assert store.get_current_epoch()["epoch_id"] == old_epoch_id

        reset_confirm = await http.post(
            f"/api/conversations/{conv_id}/command",
            headers=admin_headers,
            json={"command": f"/reset confirm {token}"},
        )
        assert reset_confirm.status_code == 200, reset_confirm.text
        confirm_body = reset_confirm.json()
        assert confirm_body["ok"] is True
        assert int(confirm_body["data"]["previousEpoch"]) == old_epoch_id
        assert int(confirm_body["data"]["newEpoch"]) == old_epoch_id + 1
        new_epoch = store.get_current_epoch()
        assert new_epoch is not None
        assert int(new_epoch["epoch_id"]) == old_epoch_id + 1
        expected_zone_a = PromptBuilder.build_zone_a(
            workspace, manager.skill_managers["xiaohe"]
        )
        assert new_epoch["frozen_zone_a"] == expected_zone_a

        for name, content in file_snapshots.items():
            assert tracked_files[name].read_bytes() == content, name
        for relative, content in skills_snapshots.items():
            assert (
                workspace.skills_dir / relative
            ).read_bytes() == content, relative
        messages_after_commands = await all_messages()
        assert messages_after_commands == messages_before_commands
        rendered_messages = json.dumps(
            messages_after_commands, ensure_ascii=False
        )
        assert "/reset" not in rendered_messages
        assert "确认重置会话" not in rendered_messages

        # 6) Default-No heartbeat does not pollute events or KV-cache prefix.
        await _settle_actor(actor, store)
        heartbeat_llm = _SmokeLLM()
        heartbeat_engine = IdleHeartbeatEngine(
            actor=actor,
            llm_client=heartbeat_llm,
            recent_activity_cooldown_seconds=0.0,
        )
        events_before = store.count_events()
        epoch_before_heartbeat = store.get_current_epoch()
        heartbeat_result = await heartbeat_engine.run_once(
            now_dt=datetime(2026, 1, 15, 3, 0, tzinfo=UTC)
        )
        assert heartbeat_result["action"] == "do_nothing"
        assert heartbeat_result["executed"] is False
        assert heartbeat_llm.calls >= 1
        assert store.count_events() == events_before
        epoch_after_heartbeat = store.get_current_epoch()
        assert (
            epoch_after_heartbeat["epoch_id"]
            == epoch_before_heartbeat["epoch_id"]
        )
        assert (
            epoch_after_heartbeat["frozen_zone_a"]
            == epoch_before_heartbeat["frozen_zone_a"]
        )
        heartbeat_audits = store.list_audit_logs(
            event_type="heartbeat_tick"
        )
        assert any(
            log["detail"].get("action") == "do_nothing"
            for log in heartbeat_audits
        )
    finally:
        for active in managers:
            try:
                await active.stop()
            except Exception:  # noqa: BLE001, S110
                pass
        await http.aclose()
        await _stop_uvicorn(server, server_task)

    # 7) catchat update --check / --no-restart with byte-level asset safety.
    _run_git_update_smoke(tmp_path, monkeypatch)
