from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_runtime.channels.base import (
    CHANNEL_DIRECT,
    CHANNEL_GROUP,
    DIRECT_CHANNEL_TYPES,
    GROUP_CHANNEL_TYPES,
    is_chat_channel,
    is_direct_channel,
    is_group_channel,
)
from agent_runtime.channels.catchat_adapter import CatChatAdapter
from agent_runtime.config import (
    BotConfig,
    expand_env_vars,
    load_config,
)
from agent_runtime.config import env_first as runtime_env_first
from agent_runtime.launcher import (
    _refresh_bin_wrappers,
    prepare_environment,
    resolve_home,
)
from agent_runtime.launcher import env_first as launcher_env_first
from agent_runtime.session_store import SessionStore
from chat_server.app import create_app
from chat_server.config import ServerConfig, env_first


def _write_basic_yaml(path: Path, *, timezone: str = "") -> None:
    path.write_text(
        "runtime:\n"
        "  control_host: \"127.0.0.1\"\n"
        "  control_port: 8788\n"
        "  chat_server_url: \"http://127.0.0.1:8787\"\n"
        "  bots_dir: \"./bots\"\n"
        f"timezone: \"{timezone}\"\n"
        "defaults:\n"
        "  llm:\n"
        "    provider: \"deepseek\"\n"
        "    model: \"deepseek-chat\"\n"
        "providers:\n"
        "  deepseek:\n"
        "    base_url: \"https://api.deepseek.com/v1\"\n"
        "    default_model: \"deepseek-chat\"\n"
        "bots: []\n",
        encoding="utf-8",
    )


def test_env_first_primary_legacy_fallback_and_default() -> None:
    for helper in (env_first, runtime_env_first, launcher_env_first):
        assert (
            helper(
                {"CATCHAT_PORT": "9000", "CLAWCHAT_PORT": "8000"},
                "CATCHAT_PORT",
                "CLAWCHAT_PORT",
                "8787",
            )
            == "9000"
        )
        assert (
            helper(
                {"CLAWCHAT_PORT": "8000"},
                "CATCHAT_PORT",
                "CLAWCHAT_PORT",
                "8787",
            )
            == "8000"
        )
        assert (
            helper(
                {"CATCHAT_PORT": "", "CLAWCHAT_PORT": "8000"},
                "CATCHAT_PORT",
                "CLAWCHAT_PORT",
                "8787",
            )
            == "8000"
        )
        assert (
            helper({}, "CATCHAT_PORT", "CLAWCHAT_PORT", "8787")
            == "8787"
        )


def test_server_config_primary_and_legacy_env() -> None:
    primary = ServerConfig.from_env(
        {
            "CATCHAT_HOST": "127.0.0.1",
            "CATCHAT_PORT": "9010",
            "CATCHAT_DATA_DIR": "/tmp/catchat-primary-data",
            "CATCHAT_JWT_SECRET": "primary-secret-key-at-least-32-chars",
            "CATCHAT_ADMIN_USERNAME": "primary-admin",
            "CATCHAT_ADMIN_PASSWORD": "primary-password",
            "CATCHAT_MAX_UPLOAD_BYTES": "12345",
            "CATCHAT_EMERGENCY_MAX_BOT_STREAK": "7",
            "CATCHAT_FEED_BOT_POST_HOURLY_LIMIT": "4",
            "CATCHAT_JWT_EXPIRE_SECONDS": "3600",
            "CATCHAT_RUNTIME_HOST": "127.0.0.2",
            "CATCHAT_RUNTIME_PORT": "9999",
            "CATCHAT_TIMEZONE": "Asia/Tokyo",
        }
    )
    assert primary.host == "127.0.0.1"
    assert primary.port == 9010
    assert primary.data_dir == Path("/tmp/catchat-primary-data")
    assert primary.jwt_secret == "primary-secret-key-at-least-32-chars"
    assert primary.admin_username == "primary-admin"
    assert primary.admin_password == "primary-password"
    assert primary.max_upload_bytes == 12345
    assert primary.emergency_max_bot_streak == 7
    assert primary.feed_bot_post_hourly_limit == 4
    assert primary.jwt_expire_seconds == 3600
    assert primary.runtime_bus_url == "http://127.0.0.2:9999"
    assert primary.default_timezone == "Asia/Tokyo"

    legacy = ServerConfig.from_env(
        {
            "CLAWCHAT_HOST": "0.0.0.0",
            "CLAWCHAT_PORT": "9020",
            "CLAWCHAT_DATA_DIR": "/tmp/legacy-data",
            "CLAWCHAT_JWT_SECRET": "legacy-secret-key-at-least-32-chars",
            "CLAWCHAT_ADMIN_USERNAME": "legacy-admin",
            "CLAWCHAT_ADMIN_PASSWORD": "legacy-password",
            "CLAWCHAT_RUNTIME_URL": "http://127.0.0.1:9001/",
            "CLAWCHAT_TIMEZONE": "Asia/Shanghai",
        }
    )
    assert legacy.port == 9020
    assert legacy.data_dir == Path("/tmp/legacy-data")
    assert legacy.jwt_secret == "legacy-secret-key-at-least-32-chars"
    assert legacy.admin_username == "legacy-admin"
    assert legacy.admin_password == "legacy-password"
    assert legacy.runtime_bus_url == "http://127.0.0.1:9001"
    assert legacy.default_timezone == "Asia/Shanghai"

    precedence = ServerConfig.from_env(
        {
            "CATCHAT_PORT": "9030",
            "CLAWCHAT_PORT": "9020",
            "CATCHAT_TIMEZONE": "Asia/Tokyo",
            "CLAWCHAT_TIMEZONE": "Asia/Shanghai",
        }
    )
    assert precedence.port == 9030
    assert precedence.default_timezone == "Asia/Tokyo"


def test_health_reports_catchat_service(tmp_path: Path) -> None:
    app = create_app(
        ServerConfig(
            data_dir=tmp_path / "health-data",
            jwt_secret="health-test-secret-key-at-least-32-chars",
        )
    )
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["service"] == "catchat"
    assert body["version"] == "2.3.0"


def test_runtime_config_primary_legacy_and_yaml_placeholder_fallback(
    tmp_path: Path,
) -> None:
    yaml_path = tmp_path / "bots.yaml"
    _write_basic_yaml(yaml_path)

    primary = load_config(
        yaml_path,
        env={
            "CATCHAT_TIMEZONE": "Asia/Tokyo",
            "CLAWCHAT_TIMEZONE": "Asia/Shanghai",
        },
    )
    assert primary.timezone == "Asia/Tokyo"
    legacy = load_config(
        yaml_path, env={"CLAWCHAT_TIMEZONE": "Asia/Shanghai"}
    )
    assert legacy.timezone == "Asia/Shanghai"
    assert load_config(
        env={"CATCHAT_BOTS_CONFIG": str(yaml_path)}
    ).chat_server_url == "http://127.0.0.1:8787"
    assert load_config(
        env={"CLAWCHAT_BOTS_CONFIG": str(yaml_path)}
    ).chat_server_url == "http://127.0.0.1:8787"
    assert (
        expand_env_vars(
            "${CATCHAT_TIMEZONE:-UTC}",
            env={"CLAWCHAT_TIMEZONE": "Asia/Seoul"},
        )
        == "Asia/Seoul"
    )
    assert (
        expand_env_vars(
            "${CLAWCHAT_TIMEZONE:-UTC}",
            env={"CATCHAT_TIMEZONE": "Asia/Tokyo"},
        )
        == "Asia/Tokyo"
    )


def test_channel_helpers_support_new_and_historical_types() -> None:
    assert CHANNEL_DIRECT == "catchat_direct"
    assert CHANNEL_GROUP == "catchat_group"
    assert DIRECT_CHANNEL_TYPES == frozenset(
        {"catchat_direct", "clawchat_direct"}
    )
    assert GROUP_CHANNEL_TYPES == frozenset(
        {"catchat_group", "clawchat_group"}
    )
    for channel_type in (
        "catchat_direct",
        "clawchat_direct",
        "clawchat_dm",
    ):
        assert is_direct_channel(channel_type) is True
        assert is_chat_channel(channel_type) is True
        assert is_group_channel(channel_type) is False
    for channel_type in ("catchat_group", "clawchat_group"):
        assert is_group_channel(channel_type) is True
        assert is_chat_channel(channel_type) is True
        assert is_direct_channel(channel_type) is False
    for channel_type in ("cli", "feed", "onebot", None, ""):
        assert is_direct_channel(channel_type) is False
        assert is_group_channel(channel_type) is False
        assert is_chat_channel(channel_type) is False


def test_session_store_migrates_legacy_schema_and_appends_new_channels(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "session.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        "CREATE TABLE session_events ("
        "seq INTEGER PRIMARY KEY AUTOINCREMENT,"
        "epoch_id INTEGER NOT NULL,"
        "ts INTEGER NOT NULL,"
        "channel_type TEXT NOT NULL CHECK(channel_type IN ("
        "'cli', 'clawchat_dm', 'clawchat_group', 'feed', 'onebot', "
        "'system_delta')),"
        "channel_id TEXT NOT NULL,"
        "channel_label TEXT NOT NULL,"
        "external_msg_id TEXT,"
        "role TEXT NOT NULL CHECK(role IN ('user', 'assistant', 'tool')),"
        "sender_type TEXT NOT NULL,"
        "sender_id TEXT NOT NULL,"
        "sender_name TEXT NOT NULL,"
        "content TEXT NOT NULL,"
        "attachments_json TEXT NOT NULL DEFAULT '[]',"
        "tool_calls_json TEXT,"
        "tool_call_id TEXT,"
        "tool_name TEXT,"
        "visibility TEXT NOT NULL CHECK(visibility IN ("
        "'direct', 'observed', 'self_sent', 'internal_tool')),"
        "was_mentioned INTEGER NOT NULL DEFAULT 0,"
        "meta_json TEXT NOT NULL DEFAULT '{}'"
        ");"
        "CREATE UNIQUE INDEX idx_events_external_dedup "
        "ON session_events(channel_type, channel_id, external_msg_id) "
        "WHERE external_msg_id IS NOT NULL;"
        "CREATE INDEX idx_events_epoch_seq "
        "ON session_events(epoch_id, seq);"
    )
    conn.execute(
        "INSERT INTO session_events ("
        "epoch_id, ts, channel_type, channel_id, channel_label, "
        "external_msg_id, role, sender_type, sender_id, sender_name, "
        "content, visibility"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            1,
            1000,
            "clawchat_dm",
            "dm-old",
            "私聊「旧」",
            "ext-old",
            "user",
            "user",
            "u1",
            "用户",
            "历史消息",
            "direct",
        ),
    )
    conn.commit()
    conn.close()

    with SessionStore(db_path) as store:
        old_events = store.fetch_unprocessed(0)
        assert len(old_events) == 1
        assert old_events[0].channel_type == "clawchat_dm"
        assert old_events[0].content == "历史消息"
        first_seq, inserted = store.append_event(
            channel_type="catchat_direct",
            channel_id="dm-old",
            channel_label="私聊「旧」",
            role="user",
            sender_type="user",
            sender_id="u1",
            sender_name="用户",
            content="新渠道私聊",
            visibility="direct",
        )
        assert inserted is True
        assert first_seq > 1
        second_seq, inserted_group = store.append_event(
            channel_type="catchat_group",
            channel_id="g-new",
            channel_label="群聊「新」",
            role="user",
            sender_type="user",
            sender_id="u1",
            sender_name="用户",
            content="新渠道群聊",
            visibility="observed",
        )
        assert inserted_group is True
        assert second_seq > first_seq
        stored = store.fetch_unprocessed(0)
        assert [event.channel_type for event in stored] == [
            "clawchat_dm",
            "catchat_direct",
            "catchat_group",
        ]
        assert is_direct_channel(stored[1].channel_type)
        assert is_group_channel(stored[2].channel_type)


class _SinkActor:
    def __init__(self, store: SessionStore) -> None:
        self.store = store
        self.events: list[Any] = []

    def ingest_event(self, envelope: Any) -> tuple[int, bool]:
        self.events.append(envelope)
        return len(self.events), True


@pytest.mark.asyncio
async def test_catchat_adapter_writes_new_channel_types(
    tmp_path: Path,
) -> None:
    store = SessionStore(tmp_path / "bot")
    actor = _SinkActor(store)
    bot = BotConfig(
        id="xiaohe",
        display_name="小禾",
        account_id="xiaohe",
        bot_token="secret-token",
        bio="测试",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(404)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        adapter = CatChatAdapter(
            bot_config=bot,
            chat_server_url="http://gateway.test",
            actor=actor,
            http_client=client,
        )
        for conv_type, channel_id, expected in (
            ("direct", "dm-1", "catchat_direct"),
            ("group", "group-1", "catchat_group"),
        ):
            frame = {
                "type": "message.inbound",
                "message": {
                    "id": f"msg-{channel_id}",
                    "conversationId": channel_id,
                    "senderType": "user",
                    "sender": {"id": "u-1", "displayName": "王同学"},
                    "type": "text",
                    "text": "你好",
                },
                "conversation": {
                    "id": channel_id,
                    "type": conv_type,
                    "title": "测试",
                    "members": [],
                },
                "groupContext": {
                    "wasMentioned": False,
                    "autonomyEnabled": True,
                    "botsSinceLastUser": 0,
                    "inFlightSpeakers": [],
                },
            }
            await adapter._handle_raw(
                json.dumps(frame, ensure_ascii=False)
            )
            assert actor.events[-1].channel_type == expected
            assert is_chat_channel(actor.events[-1].channel_type)


def test_launcher_env_fallback_and_wrapper_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy_home = tmp_path / "legacy-home"
    legacy_home.mkdir()
    primary_home = tmp_path / "primary-home"
    primary_home.mkdir()

    env = {"CLAWCHAT_HOME": str(legacy_home)}
    assert launcher_env_first(
        env, "CATCHAT_HOME", "CLAWCHAT_HOME", ""
    ) == str(legacy_home)
    env["CATCHAT_HOME"] = str(primary_home)
    assert launcher_env_first(
        env, "CATCHAT_HOME", "CLAWCHAT_HOME", ""
    ) == str(primary_home)

    monkeypatch.setenv("CLAWCHAT_HOME", str(legacy_home))
    monkeypatch.delenv("CATCHAT_HOME", raising=False)
    assert resolve_home() == legacy_home.resolve()
    monkeypatch.setenv("CATCHAT_HOME", str(primary_home))
    assert resolve_home() == primary_home.resolve()

    home = tmp_path / "home"
    home.mkdir()
    (home / ".env").write_text(
        "CLAWCHAT_DATA_DIR=./legacy-data\n"
        "CLAWCHAT_BOTS_CONFIG=./legacy-bots.yaml\n",
        encoding="utf-8",
    )
    saved = {
        key: os.environ.get(key)
        for key in (
            "CATCHAT_DATA_DIR",
            "CATCHAT_BOTS_CONFIG",
            "CLAWCHAT_DATA_DIR",
            "CLAWCHAT_BOTS_CONFIG",
        )
    }
    try:
        for key in saved:
            os.environ.pop(key, None)
        prepare_environment(home)
        assert Path(os.environ["CATCHAT_DATA_DIR"]) == (
            home / "legacy-data"
        ).resolve()
        assert Path(
            os.environ["CATCHAT_BOTS_CONFIG"]
        ) == (home / "legacy-bots.yaml").resolve()
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    wrapper = bin_dir / "catchat"
    wrapper.write_text(
        "#!/usr/bin/env bash\n"
        f'export CLAWCHAT_HOME="{home.resolve()}"\n'
        'exec "old" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    entry_dir = home / ".venv" / "bin"
    entry_dir.mkdir(parents=True)
    entry = entry_dir / "catchat"
    entry.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    entry.chmod(0o755)
    old_bin_dir = os.environ.get("CATCHAT_BIN_DIR")
    os.environ["CATCHAT_BIN_DIR"] = str(bin_dir)
    try:
        refreshed = _refresh_bin_wrappers(home)
        assert refreshed == [str(wrapper)]
        content = wrapper.read_text(encoding="utf-8")
        assert f'export CATCHAT_HOME="{home.resolve()}"' in content
        assert "CLAWCHAT_HOME" not in content
        assert f'exec "{entry}" "$@"' in content
    finally:
        if old_bin_dir is None:
            os.environ.pop("CATCHAT_BIN_DIR", None)
        else:
            os.environ["CATCHAT_BIN_DIR"] = old_bin_dir
