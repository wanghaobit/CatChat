from __future__ import annotations

import asyncio
import socket
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from agent_runtime.config import (
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    SkillsPolicyConfig,
)
from agent_runtime.llm_client import LLMResponse, LLMUsage
from agent_runtime.main import AgentRuntimeManager
from agent_runtime.session_store import SessionFileLock, SessionStore
from agent_runtime.trash_manager import (
    TRASH_META_FILENAME,
    list_trashed_bots,
    move_bot_to_trash,
    revive_bot_from_trash,
)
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


class _LifecycleLLM:
    async def complete(self, *args: Any, **kwargs: Any) -> LLMResponse:
        del args, kwargs
        return LLMResponse(content="嗯", usage=LLMUsage())


async def test_v24_hot_add_stop_start_remove_trash_revive_e2e(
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
        jwt_secret="v24-hot-lifecycle-secret-key-at-least-32",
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
    control_http: httpx.AsyncClient | None = None
    manager: AgentRuntimeManager | None = None
    try:
        admin_login = await http.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-pass"},
        )
        assert admin_login.status_code == 200, admin_login.text
        admin_headers = {
            "Authorization": f"Bearer {admin_login.json()['accessToken']}"
        }
        created = await http.post(
            "/api/admin/bots",
            headers=admin_headers,
            json={
                "accountId": "momo",
                "displayName": "墨墨",
                "bio": "旧签名",
            },
        )
        assert created.status_code == 201, created.text
        created_payload = created.json()
        bot_id = created_payload["bot"]["id"]
        bot_token = created_payload["token"]

        runtime_config = RuntimeConfig(
            control_host="127.0.0.1",
            control_port=control_port,
            chat_server_url=base_url,
            bots_dir=tmp_path / "bots",
            defaults=RuntimeDefaults(
                llm=LlmConfig(
                    base_url="http://127.0.0.1:1/v1",
                    model="mock",
                    triage_model="mock",
                ),
                skills=SkillsPolicyConfig(),
            ),
            bots=[],
        )
        manager = AgentRuntimeManager(
            runtime_config,
            llm_factory=lambda *_: _LifecycleLLM(),
            read_delay_range=(0.0, 0.0),
            in_flight_wait_sec=0.0,
            feed_read_delay_range=(0.0, 0.0),
            start_control_bus=True,
        )
        await manager.start()
        control_http = httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{control_port}",
            timeout=15.0,
            trust_env=False,
        )
        health = (await control_http.get("/local/health")).json()
        assert health["bots"] == []
        assert health["stoppedBots"] == []

        # 1) Hot add without restarting runtime or server.
        add_resp = await control_http.post(
            "/local/bots/add",
            json={
                "bot": {
                    "id": "momo",
                    "account_id": "momo",
                    "display_name": "墨墨",
                    "bio": "旧签名",
                    "token": bot_token,
                    "enabled": True,
                    "heartbeat": {"enabled": False},
                    "memory_curator": {"enabled": False},
                }
            },
        )
        assert add_resp.status_code == 200, add_resp.text
        assert add_resp.json() == {
            "ok": True,
            "botId": "momo",
            "status": "running",
        }
        assert "momo" in manager.actors

        async def server_bot_online(online: bool) -> bool:
            response = await http.get(
                "/api/bots?includeDisabled=true",
                headers=admin_headers,
            )
            if response.status_code != 200:
                return False
            for item in response.json().get("bots", []):
                if item.get("id") == bot_id:
                    return bool(item.get("online")) is online
            return False

        await _wait_until(
            lambda: server_bot_online(True),
            timeout=12.0,
            label="hot-added bot online",
        )
        actor = manager.actors["momo"]
        momo_dir = tmp_path / "bots" / "momo"
        assert momo_dir.is_dir()
        assert actor.workspace.soul_path.is_file()

        # Plant durable memory, sqlite state and a skill file.
        actor.workspace.append_memory("主人喜欢手冲咖啡")
        actor.store.set_state("revive_marker", "保留记忆42")
        keepsake = actor.workspace.skills_dir / "keepsake"
        keepsake.mkdir(parents=True, exist_ok=True)
        (keepsake / "SKILL.md").write_text(
            "# keepsake skill\n", encoding="utf-8"
        )
        assert "手冲咖啡" in actor.workspace.read_memory_md()

        # 2) Hot stop: offline, lock released, files stay untouched.
        stop_resp = await control_http.post("/local/bots/momo/stop")
        assert stop_resp.status_code == 200, stop_resp.text
        assert stop_resp.json() == {
            "ok": True,
            "botId": "momo",
            "status": "stopped",
        }
        assert "momo" not in manager.actors
        await _wait_until(
            lambda: server_bot_online(False),
            timeout=12.0,
            label="stopped bot offline",
        )
        health = (await control_http.get("/local/health")).json()
        assert health["bots"] == []
        assert health["stoppedBots"] == ["momo"]
        lock_probe = SessionFileLock(momo_dir / "session.lock")
        lock_probe.acquire()
        lock_probe.release()
        assert (momo_dir / "SOUL.md").is_file()
        assert "手冲咖啡" in (
            momo_dir / "MEMORY.md"
        ).read_text(encoding="utf-8")
        assert (keepsake / "SKILL.md").is_file()

        # 3) Hot start: back online, lock re-held, memory intact.
        start_resp = await control_http.post("/local/bots/momo/start")
        assert start_resp.status_code == 200, start_resp.text
        assert start_resp.json() == {
            "ok": True,
            "botId": "momo",
            "status": "running",
        }
        assert "momo" in manager.actors
        await _wait_until(
            lambda: server_bot_online(True),
            timeout=12.0,
            label="restarted bot online",
        )
        assert (
            manager.actors["momo"].store.get_state("revive_marker")
            == "保留记忆42"
        )
        health = (await control_http.get("/local/health")).json()
        assert health["bots"] == ["momo"]
        assert health["stoppedBots"] == []

        # 4) Hot remove, then server hide + move directory into .trash.
        remove_resp = await control_http.post("/local/bots/momo/remove")
        assert remove_resp.status_code == 200, remove_resp.text
        assert remove_resp.json() == {
            "ok": True,
            "botId": "momo",
            "status": "removed",
        }
        assert "momo" not in manager.actors
        assert manager.find_bot_config("momo") is None
        assert momo_dir.is_dir()
        lock_after_remove = SessionFileLock(momo_dir / "session.lock")
        lock_after_remove.acquire()
        lock_after_remove.release()
        await _wait_until(
            lambda: server_bot_online(False),
            timeout=12.0,
            label="removed bot offline",
        )

        assert chat_app.state.db.set_bot_enabled("momo", False) is not None
        default_list = await http.get(
            "/api/bots", headers=admin_headers
        )
        assert all(
            bot["id"] != bot_id
            for bot in default_list.json()["bots"]
        )
        all_list = await http.get(
            "/api/bots?includeDisabled=true",
            headers=admin_headers,
        )
        disabled_entry = next(
            bot
            for bot in all_list.json()["bots"]
            if bot["id"] == bot_id
        )
        assert disabled_entry["enabled"] is False

        trashed = move_bot_to_trash(
            tmp_path,
            "momo",
            account_id="momo",
            display_name="墨墨",
            bots_yaml_entry={
                "id": "momo",
                "account_id": "momo",
                "display_name": "墨墨",
                "bot_token": bot_token,
                "enabled": True,
            },
        )
        assert trashed["moved"] is True
        trash_dir = Path(trashed["trashDir"])
        assert not momo_dir.exists()
        assert trash_dir.is_dir()
        meta_path = trash_dir / TRASH_META_FILENAME
        assert meta_path.is_file()
        assert meta_path.stat().st_mode & 0o777 == 0o600
        assert len(list_trashed_bots(tmp_path)) == 1

        # 5) Revive restores complete files, then hot add reloads from disk.
        revived = revive_bot_from_trash(tmp_path, "momo")
        assert Path(revived["path"]) == momo_dir
        assert momo_dir.is_dir()
        assert not (momo_dir / TRASH_META_FILENAME).exists()
        assert "手冲咖啡" in (
            momo_dir / "MEMORY.md"
        ).read_text(encoding="utf-8")
        assert (momo_dir / "skills" / "keepsake" / "SKILL.md").is_file()
        restored_store = SessionStore(momo_dir)
        try:
            assert (
                restored_store.get_state("revive_marker")
                == "保留记忆42"
            )
        finally:
            restored_store.close()
        assert chat_app.state.db.set_bot_enabled("momo", True) is not None

        (tmp_path / "bots.yaml").write_text(
            "\n".join(
                [
                    "bots:",
                    "  - id: momo",
                    "    account_id: momo",
                    "    display_name: 墨墨",
                    "    bio: 旧签名",
                    f"    bot_token: {bot_token}",
                    "    enabled: true",
                    "    heartbeat:",
                    "      enabled: false",
                    "    memory_curator:",
                    "      enabled: false",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        revive_add = await control_http.post(
            "/local/bots/add",
            json={"botId": "momo", "reloadFromDisk": True},
        )
        assert revive_add.status_code == 200, revive_add.text
        assert revive_add.json() == {
            "ok": True,
            "botId": "momo",
            "status": "running",
        }
        assert "momo" in manager.actors
        await _wait_until(
            lambda: server_bot_online(True),
            timeout=12.0,
            label="revived bot online",
        )
        revived_actor = manager.actors["momo"]
        assert "手冲咖啡" in revived_actor.workspace.read_memory_md()
        assert (
            revived_actor.store.get_state("revive_marker")
            == "保留记忆42"
        )
        assert (
            revived_actor.workspace.skills_dir
            / "keepsake"
            / "SKILL.md"
        ).is_file()
        health = (await control_http.get("/local/health")).json()
        assert health["bots"] == ["momo"]
        assert health["stoppedBots"] == []
    finally:
        if manager is not None:
            try:
                await manager.stop()
            except Exception:  # noqa: BLE001, S110
                pass
        if control_http is not None:
            try:
                await control_http.aclose()
            except Exception:  # noqa: BLE001, S110
                pass
        try:
            await http.aclose()
        except Exception:  # noqa: BLE001, S110
            pass
        await _stop_uvicorn(server, server_task)
