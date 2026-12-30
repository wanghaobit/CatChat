from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import agent_runtime.main as main_module
from agent_runtime.bot_workspace import (
    SUPPORTED_LANGUAGES,
    TEMPLATES_DIR,
    BotWorkspace,
    normalize_language,
)
from agent_runtime.config import (
    BotConfig,
    HeartbeatConfig,
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    SkillsPolicyConfig,
)
from agent_runtime.llm_client import LLMResponse, LLMUsage
from agent_runtime.main import AgentRuntimeManager
from agent_runtime.session_store import SessionFileLock, SessionStore
from agent_runtime.trash_manager import (
    TRASH_DAY_MS,
    TRASH_META_FILENAME,
    TRASH_RETENTION_DAYS,
    TrashConflictError,
    TrashNotFoundError,
    find_trashed_bot,
    list_trashed_bots,
    move_bot_to_trash,
    purge_expired_trash,
    revive_bot_from_trash,
)
from chat_server.app import create_app
from chat_server.config import ServerConfig

EXPECTED_TEMPLATE_FILES = {
    "AGENT.md",
    "MEMORY.md",
    "USER.md",
    "SOUL_casual_friend.md",
    "SOUL_tech_friend.md",
    "SOUL_art_friend.md",
    "SOUL_sharp_friend.md",
}


class _FakeLLM:
    async def complete(self, *args: Any, **kwargs: Any) -> LLMResponse:
        del args, kwargs
        return LLMResponse(content="嗯", usage=LLMUsage())


class _FakeAdapter:
    def __init__(self) -> None:
        self.started = False
        self.stopped = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True
        self.started = False

    def bind_actor(self, actor: Any) -> Any:
        self.actor = actor
        return self

    async def send_text(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        del args, kwargs
        return {"ok": True}


def _runtime_config(
    tmp_path: Path, bots: list[BotConfig]
) -> RuntimeConfig:
    return RuntimeConfig(
        control_host="127.0.0.1",
        control_port=18798,
        chat_server_url="http://127.0.0.1:1",
        bots_dir=tmp_path / "bots",
        defaults=RuntimeDefaults(
            llm=LlmConfig(
                base_url="http://127.0.0.1:1/v1",
                model="mock",
                triage_model="mock",
            ),
            skills=SkillsPolicyConfig(),
        ),
        bots=bots,
    )


def _bot_cfg(
    bot_id: str,
    *,
    enabled: bool = True,
    display_name: str | None = None,
) -> BotConfig:
    return BotConfig(
        id=bot_id,
        account_id=bot_id,
        display_name=display_name or bot_id.title(),
        heartbeat=HeartbeatConfig(enabled=False),
        memory_curator={"enabled": False},
        enabled=enabled,
    )


def test_trilingual_templates_and_workspace_generation(
    tmp_path: Path,
) -> None:
    assert SUPPORTED_LANGUAGES == ("zh-CN", "zh-TW", "en")
    for language in SUPPORTED_LANGUAGES:
        directory = TEMPLATES_DIR / language
        assert directory.is_dir()
        files = {path.name for path in directory.glob("*.md")}
        assert EXPECTED_TEMPLATE_FILES <= files
        for name in EXPECTED_TEMPLATE_FILES:
            content = (directory / name).read_text(encoding="utf-8")
            assert content.strip(), f"{language}/{name} is empty"

    zh_cn = (TEMPLATES_DIR / "zh-CN" / "AGENT.md").read_text(
        encoding="utf-8"
    )
    zh_tw = (TEMPLATES_DIR / "zh-TW" / "AGENT.md").read_text(
        encoding="utf-8"
    )
    english = (TEMPLATES_DIR / "en" / "AGENT.md").read_text(
        encoding="utf-8"
    )
    assert "说话" in zh_cn or "记忆" in zh_cn
    assert ("說話" in zh_tw or "記憶" in zh_tw) and "說話" in zh_tw
    assert "friend" in english.lower() and "you" in english.lower()
    for simplified in ("说话", "记忆", "网络", "签名", "这里"):
        assert simplified not in zh_tw
    for robotic in (
        "as an ai",
        "i'm here to help",
        "helpful assistant",
        "certainly!",
    ):
        assert robotic not in english.lower()
    assert not re.search(r"[\u4e00-\u9fff]", english)
    assert not any(
        "\u4e00" <= ch <= "\u9fff"
        for ch in (
            TEMPLATES_DIR / "en" / "SOUL_casual_friend.md"
        ).read_text(encoding="utf-8")
    )

    assert normalize_language("zh_tw") == "zh-TW"
    assert normalize_language("EN") == "en"
    assert normalize_language("fr-FR") == "zh-CN"
    assert normalize_language(None) == "zh-CN"

    # zh-TW natural preset rendering with placeholders replaced.
    tw_ws = BotWorkspace(
        tmp_path / "bots" / "atao",
        language="zh-TW",
        soul_preset="art_friend",
        display_name="阿桃",
        bio="愛散步也愛看展",
    )
    assert tw_ws.language == "zh-TW"
    assert tw_ws.soul_preset == "art_friend"
    for name in ("AGENT.md", "MEMORY.md", "USER.md", "SOUL.md"):
        assert (tw_ws.root / name).is_file()
    tw_soul = tw_ws.read_soul_md()
    assert "阿桃" in tw_soul and "愛散步也愛看展" in tw_soul
    assert "{{" not in tw_soul
    assert "說話" in tw_ws.read_agent_md()
    assert "文藝" in tw_soul or "藝術" in tw_soul

    # English natural preset rendering.
    en_ws = BotWorkspace(
        tmp_path / "bots" / "momo-en",
        language="en",
        soul_preset="sharp_friend",
        display_name="Momo",
        bio="Likes strong coffee",
    )
    en_soul = en_ws.read_soul_md()
    assert "Momo" in en_soul and "Likes strong coffee" in en_soul
    assert "{{" not in en_soul
    assert "sharp" in en_soul.lower() or "quick" in en_soul.lower()
    for name in ("AGENT.md", "MEMORY.md", "USER.md", "SOUL.md"):
        text = (en_ws.root / name).read_text(encoding="utf-8")
        assert text.strip()
        assert not re.search(r"[\u4e00-\u9fff]", text)

    # Invalid language falls back to zh-CN.
    fallback_ws = BotWorkspace(
        tmp_path / "bots" / "fallback",
        language="fr",
    )
    assert fallback_ws.language == "zh-CN"
    assert fallback_ws.soul_preset == "casual_friend"

    # Existing files are never overwritten, even when switching language/preset.
    custom_ws = BotWorkspace(
        tmp_path / "bots" / "custom",
        language="zh-CN",
        soul_preset="casual_friend",
        display_name="小满",
    )
    original_agent = "# my custom agent\n"
    original_soul = "# my custom soul\n"
    (custom_ws.agent_path).write_text(original_agent, encoding="utf-8")
    (custom_ws.soul_path).write_text(original_soul, encoding="utf-8")
    custom_ws.ensure_initialized(
        language="en",
        soul_preset="tech_friend",
        display_name="New Name",
    )
    assert custom_ws.agent_path.read_text(encoding="utf-8") == original_agent
    assert custom_ws.soul_path.read_text(encoding="utf-8") == original_soul

    # custom_soul renders placeholders when SOUL.md does not exist yet.
    custom_soul_ws = BotWorkspace(
        tmp_path / "bots" / "custom-soul",
        language="en",
        custom_soul="# SOUL\nYou are {{bot_name}}.\n{{bio}}\n",
        display_name="Nova",
        bio="Night owl",
    )
    rendered = custom_soul_ws.read_soul_md()
    assert "You are Nova." in rendered
    assert "Night owl" in rendered

    # BotConfig carries language/soul preset into from_bot_config.
    bot = BotConfig(
        id="bot-tw",
        account_id="bot-tw",
        display_name="阿禾",
        bio="喜歡咖啡",
        language="zh-TW",
        soul_preset="tech_friend",
    )
    config_ws = BotWorkspace.from_bot_config(tmp_path / "bots", bot)
    assert config_ws.language == "zh-TW"
    assert config_ws.soul_preset == "tech_friend"
    assert "阿禾" in config_ws.read_soul_md()
    assert "說話" in config_ws.read_agent_md()


def test_trash_manager_move_find_revive_and_purge_boundaries(
    tmp_path: Path,
) -> None:
    home = tmp_path
    now_ms = int(
        datetime(2026, 1, 15, 12, 0, tzinfo=UTC).timestamp() * 1000
    )
    source = home / "bots" / "xiaohe"
    (source / "skills" / "tea").mkdir(parents=True)
    (source / "memory").mkdir()
    (source / "workspace").mkdir()
    session_marker = "sqlite-bytes-保留".encode()
    (source / "session.sqlite").write_bytes(session_marker)
    (source / "SOUL.md").write_text("# soul marker\n", encoding="utf-8")
    (source / "skills" / "tea" / "SKILL.md").write_text(
        "# tea skill\n", encoding="utf-8"
    )
    (source / "memory" / "2026-01-14.md").write_text(
        "# diary\n", encoding="utf-8"
    )
    (source / "workspace" / "note.txt").write_text(
        "keep me", encoding="utf-8"
    )

    moved = move_bot_to_trash(
        home,
        "xiaohe",
        account_id="XiaoHeAccount",
        display_name="小禾",
        bots_yaml_entry={"id": "xiaohe", "enabled": True},
        now_ms=now_ms,
    )
    assert moved["ok"] is True
    assert moved["moved"] is True
    assert moved["sourceExisted"] is True
    assert not source.exists()
    trash_dir = Path(moved["trashDir"])
    assert trash_dir.parent == home / ".trash" / "bots"
    assert trash_dir.name.startswith("xiaohe__")
    meta_path = trash_dir / TRASH_META_FILENAME
    assert meta_path.is_file()
    assert meta_path.stat().st_mode & 0o777 == 0o600
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta == {
        "version": 1,
        "botId": "xiaohe",
        "accountId": "XiaoHeAccount",
        "displayName": "小禾",
        "deletedAt": now_ms,
        "expiresAt": now_ms + TRASH_RETENTION_DAYS * TRASH_DAY_MS,
        "retentionDays": TRASH_RETENTION_DAYS,
        "botsYamlEntry": {"id": "xiaohe", "enabled": True},
    }
    assert (trash_dir / "session.sqlite").read_bytes() == session_marker

    # Same-second collision gets _2 suffix.
    source.mkdir(parents=True)
    (source / "SOUL.md").write_text("second version\n", encoding="utf-8")
    moved_second = move_bot_to_trash(
        home,
        "xiaohe",
        account_id="XiaoHeAccount",
        display_name="小禾",
        now_ms=now_ms,
    )
    second_dir = Path(moved_second["trashDir"])
    assert second_dir.name.endswith("_2")
    assert second_dir != trash_dir

    # Missing source still creates a valid metadata tombstone snapshot.
    ghost = move_bot_to_trash(
        home,
        "ghost",
        display_name="幽灵",
        now_ms=now_ms + 1000,
    )
    assert ghost["ok"] is True
    assert ghost["moved"] is False
    assert ghost["sourceExisted"] is False
    ghost_dir = Path(ghost["trashDir"])
    assert ghost_dir.is_dir()
    assert (ghost_dir / TRASH_META_FILENAME).is_file()

    # Invalid ids / traversal are rejected.
    with pytest.raises(ValueError):
        move_bot_to_trash(home, "../escape", now_ms=now_ms)

    listed = list_trashed_bots(home, now_ms=now_ms)
    assert [item["botId"] for item in listed] == [
        "ghost",
        "xiaohe",
        "xiaohe",
    ]
    xiaohe_entries = [
        item for item in listed if item["botId"] == "xiaohe"
    ]
    assert all(item["remainingDays"] == 30 for item in xiaohe_entries)
    assert (
        list_trashed_bots(home, now_ms=now_ms + 29 * TRASH_DAY_MS)[
            1
        ]["remainingDays"]
        in {1, 2}
    )

    # Find by botId, accountId (case-insensitive), and displayName.
    assert len(find_trashed_bot(home, "xiaohe", now_ms=now_ms)) == 2
    assert (
        len(
            find_trashed_bot(
                home, "xiaoheaccount", now_ms=now_ms
            )
        )
        == 2
    )
    assert (
        len(find_trashed_bot(home, "小禾", now_ms=now_ms)) == 2
    )
    assert find_trashed_bot(home, "not-there", now_ms=now_ms) == []

    # Conflict blocks revival before metadata is removed.
    conflict = home / "bots" / "xiaohe"
    conflict.mkdir(parents=True)
    (conflict / "keep.txt").write_text("conflict", encoding="utf-8")
    conflict_entry = next(
        item
        for item in list_trashed_bots(home, now_ms=now_ms)
        if item["botId"] == "xiaohe"
        and Path(item["trashDir"]) == trash_dir
    )
    with pytest.raises(TrashConflictError):
        revive_bot_from_trash(
            home,
            conflict_entry,
            now_ms=now_ms,
        )
    assert (conflict / "keep.txt").read_text(encoding="utf-8") == "conflict"
    assert (
        Path(conflict_entry["trashDir"]) / TRASH_META_FILENAME
    ).is_file()

    # Revive with --as-id restores the complete tree at the new id.
    revived = revive_bot_from_trash(
        home,
        conflict_entry,
        as_id="xiaohe_new",
        now_ms=now_ms,
    )
    restored = home / "bots" / "xiaohe_new"
    assert revived["ok"] is True
    assert revived["meta"]["botId"] == "xiaohe"
    assert revived["botId"] == "xiaohe_new"
    assert Path(revived["path"]) == restored
    assert not Path(conflict_entry["trashDir"]).exists()
    assert (restored / "session.sqlite").read_bytes() == session_marker
    assert (restored / "SOUL.md").is_file()
    assert (restored / "skills" / "tea" / "SKILL.md").is_file()
    assert (restored / "memory" / "2026-01-14.md").is_file()
    assert (restored / "workspace" / "note.txt").read_text(
        encoding="utf-8"
    ) == "keep me"
    assert not (restored / TRASH_META_FILENAME).exists()

    # Normal revive after freeing the original id.
    (conflict / "keep.txt").unlink()
    conflict.rmdir()
    revived_original = revive_bot_from_trash(
        home,
        "xiaohe",
        now_ms=now_ms,
    )
    assert revived_original["path"] == str(home / "bots" / "xiaohe")
    assert (home / "bots" / "xiaohe").is_dir()
    with pytest.raises(TrashNotFoundError):
        revive_bot_from_trash(home, "ghost-nope", now_ms=now_ms)
    ghost_entry = find_trashed_bot(home, "ghost", now_ms=now_ms)[0]
    with pytest.raises(ValueError):
        revive_bot_from_trash(
            home,
            ghost_entry,
            as_id="../bad",
            now_ms=now_ms,
        )

    # Purge boundary: 29 days keeps, exactly 30 days removes.
    old_root = home / ".trash" / "bots"
    old_dir = old_root / "oldbot__20250101_000000"
    old_dir.mkdir(parents=True)
    old_meta = {
        "version": 1,
        "botId": "oldbot",
        "accountId": "oldbot",
        "displayName": "旧Bot",
        "deletedAt": now_ms,
        "expiresAt": now_ms + TRASH_RETENTION_DAYS * TRASH_DAY_MS,
        "retentionDays": TRASH_RETENTION_DAYS,
        "botsYamlEntry": None,
    }
    (old_dir / TRASH_META_FILENAME).write_text(
        json.dumps(old_meta), encoding="utf-8"
    )

    # Non-CatChat folders and malformed metadata are never touched.
    random_dir = old_root / "not-catchat"
    random_dir.mkdir()
    (random_dir / "keep.txt").write_text("safe", encoding="utf-8")
    malformed_dir = old_root / "malformed"
    malformed_dir.mkdir()
    (malformed_dir / TRASH_META_FILENAME).write_text(
        "{not-json", encoding="utf-8"
    )
    wrong_version_dir = old_root / "wrong-version"
    wrong_version_dir.mkdir()
    (wrong_version_dir / TRASH_META_FILENAME).write_text(
        json.dumps(
            {
                **old_meta,
                "botId": "wrongversion",
                "version": 0,
            }
        ),
        encoding="utf-8",
    )

    assert purge_expired_trash(
        home, now_ms=now_ms + 29 * TRASH_DAY_MS
    ) == []
    assert old_dir.is_dir()

    purged = purge_expired_trash(
        home, now_ms=now_ms + 30 * TRASH_DAY_MS
    )
    assert [item["botId"] for item in purged] == ["oldbot"]
    assert not old_dir.exists()
    assert random_dir.is_dir()
    assert (random_dir / "keep.txt").read_text(encoding="utf-8") == "safe"
    assert malformed_dir.is_dir()
    assert wrong_version_dir.is_dir()

    # Ghost entry remains valid until its own expiry.
    assert any(
        item["botId"] == "ghost"
        for item in list_trashed_bots(
            home, now_ms=now_ms + 2 * TRASH_DAY_MS
        )
    )


async def test_manager_skips_disabled_bots_runs_trash_purge_and_hot_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path
    bots_dir = home / "bots"
    expired = home / ".trash" / "bots" / "expired__20240101_000000"
    expired.mkdir(parents=True)
    (expired / TRASH_META_FILENAME).write_text(
        json.dumps(
            {
                "version": 1,
                "botId": "expired",
                "accountId": "expired",
                "displayName": "过期",
                "deletedAt": 1,
                "expiresAt": 2,
                "retentionDays": 30,
                "botsYamlEntry": None,
            }
        ),
        encoding="utf-8",
    )
    purge_calls: list[Path] = []
    original_purge = main_module.purge_expired_trash

    def wrapped_purge(home_arg: Path, *args: Any, **kwargs: Any) -> Any:
        purge_calls.append(Path(home_arg))
        return original_purge(home_arg, *args, **kwargs)

    monkeypatch.setattr(
        main_module, "purge_expired_trash", wrapped_purge
    )
    active = _bot_cfg("active", enabled=True)
    disabled = _bot_cfg("disabled", enabled=False)
    config = _runtime_config(home, [active, disabled])
    manager = AgentRuntimeManager(
        config,
        llm_factory=lambda *_: _FakeLLM(),
        adapter_factory=lambda *_: _FakeAdapter(),
        start_control_bus=False,
        read_delay_range=(0.0, 0.0),
        in_flight_wait_sec=0.0,
        feed_read_delay_range=(0.0, 0.0),
    )
    transport = httpx.ASGITransport(app=manager.local_app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://runtime.test"
    ) as client:
        try:
            await manager.start()
            assert purge_calls == [home]
            assert not expired.exists()
            assert "active" in manager.actors
            assert "disabled" not in manager.actors
            assert not (bots_dir / "disabled").exists()
            assert manager._trash_purge_task is not None
            health = (await client.get("/local/health")).json()
            assert health["bots"] == ["active"]
            assert health["stoppedBots"] == ["disabled"]

            # Hot add via JSON payload (also deduplicated).
            add_payload = {
                "bot": {
                    "id": "momo",
                    "account_id": "momo",
                    "display_name": "墨墨",
                    "bio": "刚上线",
                    "token": "plain-token",
                    "enabled": True,
                    "heartbeat": {"enabled": False},
                    "memory_curator": {"enabled": False},
                }
            }
            added = await client.post("/local/bots/add", json=add_payload)
            assert added.status_code == 200, added.text
            assert added.json() == {
                "ok": True,
                "botId": "momo",
                "status": "running",
            }
            assert manager.find_bot_config("momo") is not None
            assert "momo" in manager.actors
            momo_dir = bots_dir / "momo"
            assert momo_dir.is_dir()
            (momo_dir / "MEMORY.md").write_text(
                "# MEMORY\n\n## 长期记忆\n- 绝密记忆\n",
                encoding="utf-8",
            )
            # Duplicate add replaces config, remains single actor.
            duplicate = await client.post("/local/bots/add", json=add_payload)
            assert duplicate.status_code == 200
            assert list(manager.actors).count("momo") == 1
            health = (await client.get("/local/health")).json()
            assert health["bots"] == ["active", "momo"]
            assert health["stoppedBots"] == ["disabled"]

            # Stop releases the file lock while preserving files in place.
            stopped = await client.post("/local/bots/momo/stop")
            assert stopped.status_code == 200, stopped.text
            assert stopped.json() == {
                "ok": True,
                "botId": "momo",
                "status": "stopped",
            }
            assert "momo" not in manager.actors
            assert manager.find_bot_config("momo").enabled is False
            assert (
                momo_dir / "MEMORY.md"
            ).read_text(encoding="utf-8").count("绝密记忆") == 1
            lock_probe = SessionFileLock(momo_dir / "session.lock")
            lock_probe.acquire()
            lock_probe.release()
            store_probe = SessionStore(momo_dir)
            store_probe.close()
            health = (await client.get("/local/health")).json()
            assert health["stoppedBots"] == ["disabled", "momo"]

            # Start brings it back online and re-acquires the lock.
            started = await client.post("/local/bots/momo/start")
            assert started.status_code == 200, started.text
            assert started.json() == {
                "ok": True,
                "botId": "momo",
                "status": "running",
            }
            assert manager.find_bot_config("momo").enabled is True
            assert "momo" in manager.actors
            held_probe = SessionFileLock(momo_dir / "session.lock")
            from agent_runtime.session_store import SessionLockError

            with pytest.raises(SessionLockError):
                held_probe.acquire()

            # Remove unloads config/actor and still leaves files untouched.
            removed = await client.post("/local/bots/momo/remove")
            assert removed.status_code == 200, removed.text
            assert removed.json() == {
                "ok": True,
                "botId": "momo",
                "status": "removed",
            }
            assert manager.find_bot_config("momo") is None
            assert "momo" not in manager.actors
            assert momo_dir.is_dir()
            lock_after_remove = SessionFileLock(momo_dir / "session.lock")
            lock_after_remove.acquire()
            lock_after_remove.release()

            # Start can also bring a previously disabled configured bot up.
            start_disabled = await client.post(
                "/local/bots/disabled/start"
            )
            assert start_disabled.status_code == 200
            assert "disabled" in manager.actors
            assert manager.find_bot_config("disabled").enabled is True

            # reloadFromDisk: true loads bot config from home/bots.yaml.
            (home / "bots.yaml").write_text(
                (
                    "bots:\n"
                    "  - id: reloaded\n"
                    "    account_id: reloaded\n"
                    "    display_name: 重载Bot\n"
                    "    bot_token: disk-token\n"
                    "    enabled: true\n"
                    "    heartbeat:\n"
                    "      enabled: false\n"
                    "    memory_curator:\n"
                    "      enabled: false\n"
                ),
                encoding="utf-8",
            )
            reloaded = await client.post(
                "/local/bots/add",
                json={"botId": "reloaded", "reloadFromDisk": True},
            )
            assert reloaded.status_code == 200, reloaded.text
            assert reloaded.json()["status"] == "running"
            assert "reloaded" in manager.actors
            assert manager.find_bot_config("reloaded").bot_token == (
                "disk-token"
            )
        finally:
            await manager.stop()
    assert manager._trash_purge_task is None
    assert manager.actors == {}


def test_chat_server_bot_enabled_filter_history_and_auth(
    tmp_path: Path,
) -> None:
    config = ServerConfig(
        data_dir=tmp_path / "server-data",
        jwt_secret="v24-server-test-secret-key-at-least-32",
        admin_username="admin",
        admin_password="admin-pass",
    )
    app = create_app(config)
    with TestClient(app) as client:
        admin_login = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin-pass"},
        )
        assert admin_login.status_code == 200
        admin_headers = {
            "Authorization": f"Bearer {admin_login.json()['accessToken']}"
        }
        created_user = client.post(
            "/api/admin/users",
            headers=admin_headers,
            json={
                "username": "alice",
                "displayName": "Alice",
                "password": "alice-pass",
            },
        )
        assert created_user.status_code == 201
        alice_login = client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "alice-pass"},
        )
        alice_headers = {
            "Authorization": f"Bearer {alice_login.json()['accessToken']}"
        }
        active_bot_resp = client.post(
            "/api/admin/bots",
            headers=admin_headers,
            json={
                "accountId": "active-bot",
                "displayName": "活跃Bot",
                "bio": "在线",
            },
        )
        assert active_bot_resp.status_code == 201
        active_bot = active_bot_resp.json()["bot"]
        disabled_bot_resp = client.post(
            "/api/admin/bots",
            headers=admin_headers,
            json={
                "accountId": "hidden-bot",
                "displayName": "停用Bot",
                "bio": "旧签名",
            },
        )
        assert disabled_bot_resp.status_code == 201
        disabled_payload = disabled_bot_resp.json()
        disabled_bot = disabled_payload["bot"]
        disabled_token = disabled_payload["token"]

        updated = app.state.db.set_bot_enabled("hidden-bot", False)
        assert updated is not None and bool(updated["enabled"]) is False
        assert bool(app.state.db.get_bot(disabled_bot["id"])["enabled"]) is False

        # Create a direct conversation and store a historical bot message.
        conv_resp = client.post(
            "/api/conversations",
            headers=alice_headers,
            json={
                "type": "direct",
                "botIds": [disabled_bot["id"]],
            },
        )
        assert conv_resp.status_code in {200, 201}, conv_resp.text
        conv_id = conv_resp.json()["conversation"]["id"]
        historical = client.post(
            f"/internal/conversations/{conv_id}/messages",
            headers={
                "X-Bot-Account": "hidden-bot",
                "Authorization": f"Bearer {disabled_token}",
            },
            json={"type": "text", "text": "历史消息"},
        )
        # Bot already disabled -> internal API must reject.
        assert historical.status_code == 401
        assert historical.json()["error"]["code"] == "UNAUTHORIZED"
        # Re-enable, post historical message, then disable again.
        assert app.state.db.set_bot_enabled(disabled_bot["id"], True)
        historical = client.post(
            f"/internal/conversations/{conv_id}/messages",
            headers={
                "X-Bot-Account": "hidden-bot",
                "Authorization": f"Bearer {disabled_token}",
            },
            json={"type": "text", "text": "历史消息"},
        )
        assert historical.status_code == 201, historical.text
        assert app.state.db.set_bot_enabled("hidden-bot", False)

        # Default list hides disabled bots for users and admins.
        user_default = client.get(
            "/api/bots", headers=alice_headers
        ).json()["bots"]
        assert [bot["id"] for bot in user_default] == [active_bot["id"]]
        admin_default = client.get(
            "/api/bots", headers=admin_headers
        ).json()["bots"]
        assert [bot["id"] for bot in admin_default] == [active_bot["id"]]
        # includeDisabled only takes effect for admins.
        user_include = client.get(
            "/api/bots?includeDisabled=true",
            headers=alice_headers,
        ).json()["bots"]
        assert [bot["id"] for bot in user_include] == [active_bot["id"]]
        admin_include = client.get(
            "/api/bots?includeDisabled=true",
            headers=admin_headers,
        ).json()["bots"]
        assert {bot["id"] for bot in admin_include} == {
            active_bot["id"],
            disabled_bot["id"],
        }
        assert next(
            bot
            for bot in admin_include
            if bot["id"] == disabled_bot["id"]
        )["enabled"] is False

        # Historical messages still resolve the disabled bot's profile.
        messages_resp = client.get(
            f"/api/conversations/{conv_id}/messages",
            headers=alice_headers,
        )
        assert messages_resp.status_code == 200
        bot_message = next(
            item
            for item in messages_resp.json()["messages"]
            if item["senderType"] == "bot"
        )
        assert bot_message["sender"]["id"] == disabled_bot["id"]
        assert bot_message["sender"]["displayName"] == "停用Bot"
        assert bot_message["sender"]["type"] == "bot"

        # Internal APIs and /ws/bot reject disabled bots.
        internal_profile = client.put(
            "/internal/bots/profile",
            headers={
                "X-Bot-Account": "hidden-bot",
                "Authorization": f"Bearer {disabled_token}",
            },
            json={"displayName": "偷偷改"},
        )
        assert internal_profile.status_code == 401
        internal_convs = client.get(
            "/internal/conversations",
            headers={
                "X-Bot-Account": "hidden-bot",
                "Authorization": f"Bearer {disabled_token}",
            },
        )
        assert internal_convs.status_code == 401
        with client.websocket_connect("/ws/bot") as ws:
            ws.send_json(
                {
                    "type": "auth",
                    "accountId": "hidden-bot",
                    "token": disabled_token,
                }
            )
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_json()
            assert exc_info.value.code == 4003
    app.state.db.close()
