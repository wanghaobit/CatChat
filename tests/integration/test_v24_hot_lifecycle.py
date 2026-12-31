from __future__ import annotations

import asyncio
import socket
import sqlite3
import tarfile
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
import yaml

from agent_runtime import backup as backup_module
from agent_runtime import bot_cli, cli_utils, onboarding
from agent_runtime import doctor as doctor_module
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


def _scripted_input(answers: list[str]) -> Any:
    iterator = iter(answers)

    def _input(_prompt: str) -> str:
        try:
            return next(iterator)
        except StopIteration as exc:
            raise EOFError from exc

    return _input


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
        health_resp = await http.get("/health")
        assert health_resp.status_code == 200
        health_body = health_resp.json()
        assert health_body["service"] == "catchat"
        assert health_body["version"] == "2.4.0"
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


def test_v24_release_smoke_init_doctor_backup_and_bot_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        bot_cli, "_local_bus_online", lambda _url: False
    )
    monkeypatch.setattr(
        doctor_module, "_probe_health", lambda _url: False
    )
    monkeypatch.setattr(
        doctor_module, "_port_open", lambda _port: False
    )
    home = tmp_path / "release-home"

    # 1) Interactive zh-TW init with multi-select coexisting addresses.
    init_answers = [
        "twadmin",  # admin username
        "secret123",  # admin password
        "Asia/Taipei",  # timezone
        "2",  # deepseek provider
        "",  # default base url
        "sk-tw-smoke-key",  # api key
        "",  # default model
        "n",  # skip live LLM test
        "1,3",  # LAN + public URL coexisting
        "http://192.168.50.12:19001",  # LAN URL
        "https://chat.example.com",  # public URL
        "",  # tavily blank
        "",  # brave blank
        "",  # default Bot display name
        "",  # default Bot id
        "",  # default bio
        "",  # default preset
        "",  # shell off default
        "",  # web on default
        "",  # no more bots
    ]
    init_outputs: list[str] = []
    init_code = onboarding.run_init(
        home,
        args=["--lang", "zh-TW", "--no-start"],
        input_fn=_scripted_input(init_answers),
        print_fn=init_outputs.append,
    )
    assert init_code == 0, "\n".join(init_outputs)
    env = cli_utils.read_env_file(home / ".env")
    assert env["CATCHAT_LANGUAGE"] == "zh-TW"
    assert env["CATCHAT_LAN_URL"] == "http://192.168.50.12:19001"
    assert env["CATCHAT_PUBLIC_URL"] == "https://chat.example.com"
    assert (home / ".env").stat().st_mode & 0o777 == 0o600
    tw_soul_path = home / "bots" / "xiaohe" / "SOUL.md"
    tw_agent_path = home / "bots" / "xiaohe" / "AGENT.md"
    tw_soul = tw_soul_path.read_text(encoding="utf-8")
    tw_agent = tw_agent_path.read_text(encoding="utf-8")
    assert "小禾" in tw_soul
    assert "說話" in tw_agent or "記憶" in tw_agent
    assert "说话" not in tw_agent

    # 2) Doctor --skip-llm passes with zero FAIL results.
    doctor_lines: list[str] = []
    doctor_code = doctor_module.run_doctor(
        home,
        args=["--skip-llm"],
        print_fn=doctor_lines.append,
    )
    doctor_text = "\n".join(doctor_lines)
    assert doctor_code == 0, doctor_text
    assert "[FAIL]" not in doctor_text
    assert "[OK]" in doctor_text
    assert "CatChat" in doctor_text

    # 3) Backup produces a 0o600 consistent archive with readable DB +
    # zh-TW SOUL.md.
    backup_lines: list[str] = []
    backup_code = backup_module.run_backup(
        home,
        print_fn=backup_lines.append,
    )
    assert backup_code == 0, "\n".join(backup_lines)
    archives = sorted(
        (home / "backups").glob("catchat-backup-*.tar.gz")
    )
    assert len(archives) == 1
    archive_path = archives[0]
    assert archive_path.stat().st_mode & 0o777 == 0o600
    with tarfile.open(archive_path, "r:gz") as archive:
        names = archive.getnames()
        assert "data/chat.sqlite" in names
        assert "bots/xiaohe/SOUL.md" in names
        sqlite_member = archive.extractfile("data/chat.sqlite")
        soul_member = archive.extractfile("bots/xiaohe/SOUL.md")
        assert sqlite_member is not None
        assert soul_member is not None
        sqlite_bytes = sqlite_member.read()
        archived_soul = soul_member.read().decode("utf-8")
    assert "小禾" in archived_soul
    assert "性格底色" in archived_soul or "說話" in archived_soul
    extracted_db = tmp_path / "extracted-chat.sqlite"
    extracted_db.write_bytes(sqlite_bytes)
    conn = sqlite3.connect(str(extracted_db))
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] >= 1
        assert conn.execute("SELECT COUNT(*) FROM bots").fetchone()[0] >= 1
    finally:
        conn.close()

    # 4) Full Bot lifecycle: addbot -> stopbot -> startbot -> delbot -y ->
    # trash -> revivebot, preserving memories and config snapshot.
    add_out: list[str] = []
    assert (
        bot_cli.run_bot_command(
            "addbot",
            [
                "Nova",
                "--id",
                "nova",
                "--preset",
                "tech_friend",
                "--lang",
                "zh-TW",
                "--non-interactive",
            ],
            home=home,
            print_fn=add_out.append,
        )
        == 0
    )
    nova_dir = home / "bots" / "nova"
    assert nova_dir.is_dir()
    soul_path = nova_dir / "SOUL.md"
    agent_path = nova_dir / "AGENT.md"
    memory_path = nova_dir / "MEMORY.md"
    assert soul_path.is_file() and agent_path.is_file()
    original_soul = soul_path.read_bytes()
    original_agent = agent_path.read_bytes()
    memory_path.write_text(
        "# MEMORY\n\n## 長期記憶\n- 復活後必須保留的 2.4.0 記憶\n",
        encoding="utf-8",
    )
    original_memory = memory_path.read_bytes()
    keepsake = nova_dir / "workspace" / "release-keepsake.txt"
    keepsake.parent.mkdir(parents=True, exist_ok=True)
    keepsake.write_text("release-smoke-keep", encoding="utf-8")
    store = SessionStore(nova_dir)
    try:
        store.set_state("release_smoke_marker", "保留-2.4.0")
    finally:
        store.close()

    def read_yaml_doc() -> dict[str, Any]:
        return yaml.safe_load(
            (home / "bots.yaml").read_text(encoding="utf-8")
        )

    def nova_entry() -> dict[str, Any]:
        return next(
            bot
            for bot in read_yaml_doc()["bots"]
            if bot.get("id") == "nova"
        )

    assert nova_entry()["enabled"] is True
    stop_out: list[str] = []
    assert (
        bot_cli.run_bot_command(
            "stopbot",
            ["Nova"],
            home=home,
            print_fn=stop_out.append,
        )
        == 0
    )
    assert nova_entry()["enabled"] is False
    assert memory_path.read_bytes() == original_memory
    assert soul_path.read_bytes() == original_soul

    start_out: list[str] = []
    assert (
        bot_cli.run_bot_command(
            "startbot",
            ["nova"],
            home=home,
            print_fn=start_out.append,
        )
        == 0
    )
    assert nova_entry()["enabled"] is True

    del_out: list[str] = []
    assert (
        bot_cli.run_bot_command(
            "delbot",
            ["nova", "-y"],
            home=home,
            print_fn=del_out.append,
        )
        == 0
    )
    assert not nova_dir.exists()
    assert all(
        bot.get("id") != "nova"
        for bot in read_yaml_doc()["bots"]
    )
    trashed_entries = list_trashed_bots(home)
    assert len(trashed_entries) == 1
    assert trashed_entries[0]["botId"] == "nova"
    trash_meta = (
        Path(trashed_entries[0]["trashDir"]) / TRASH_META_FILENAME
    )
    assert trash_meta.stat().st_mode & 0o777 == 0o600

    trash_out: list[str] = []
    assert (
        bot_cli.run_bot_command(
            "trash",
            [],
            home=home,
            print_fn=trash_out.append,
        )
        == 0
    )
    trash_text = "\n".join(trash_out)
    assert "nova" in trash_text
    assert "30" in trash_text

    revive_out: list[str] = []
    assert (
        bot_cli.run_bot_command(
            "revivebot",
            ["nova"],
            home=home,
            print_fn=revive_out.append,
        )
        == 0
    )
    assert nova_dir.is_dir()
    assert not (nova_dir / TRASH_META_FILENAME).exists()
    assert soul_path.read_bytes() == original_soul
    assert agent_path.read_bytes() == original_agent
    assert memory_path.read_bytes() == original_memory
    assert keepsake.read_text(encoding="utf-8") == "release-smoke-keep"
    restored_store = SessionStore(nova_dir)
    try:
        assert (
            restored_store.get_state("release_smoke_marker")
            == "保留-2.4.0"
        )
    finally:
        restored_store.close()
    revived_entry = nova_entry()
    assert revived_entry["enabled"] is True
    assert revived_entry["language"] == "zh-TW"
    assert revived_entry["display_name"] == "Nova"
    assert revived_entry["persona_template"] == "tech_friend"
    assert revived_entry["bot_token"]
    db = cli_utils.open_home_db(home)
    try:
        row = db.get_bot_by_account("nova")
        assert row is not None and bool(row["enabled"]) is True
        from chat_server.auth import verify_bot_token

        assert verify_bot_token(
            revived_entry["bot_token"], row["token_hash"]
        )
    finally:
        db.close()
