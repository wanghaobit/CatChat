from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from chat_server.app import create_app
from chat_server.config import ServerConfig
from chat_server.db import ChatDatabase
from chat_server.errors import ApiError
from chat_server.runtime_bridge import RuntimeBusBridge
from chat_server.upload_utils import probe_image_dimensions


# ---------------------------------------------------------------------------
# Shared helpers / fake runtime bridge fixture
# ---------------------------------------------------------------------------
class FakeBridge:
    def __init__(self) -> None:
        self.offline = False
        self.closed = False
        self.config_calls = 0
        self.sync_calls: list[str] = []
        self.sync_should_raise = False
        self.slash_calls: list[tuple[str, dict[str, Any]]] = []
        self.global_updates: list[dict[str, Any]] = []
        self.bot_updates: list[tuple[str, dict[str, Any]]] = []
        self.llm_tests: list[dict[str, Any]] = []
        self.config_view: dict[str, Any] = {
            "timezone": "Asia/Shanghai",
            "providers": {},
            "defaultLlm": {},
            "bots": [],
        }
        self.slash_result: dict[str, Any] = {
            "ok": True,
            "title": "指令回执",
            "message": "执行完成",
            "requiresConfirmation": False,
            "data": {},
        }
        self.global_result: dict[str, Any] = {"ok": True}
        self.bot_result: dict[str, Any] = {"ok": True}
        self.llm_result: dict[str, Any] = {"ok": True, "success": True}

    def _check_offline(self) -> None:
        if self.offline:
            raise ApiError(
                "RUNTIME_OFFLINE",
                "智能体运行时未在线，请先启动 agent_runtime",
                503,
            )

    async def sync_timezone(self, timezone: str) -> bool:
        self.sync_calls.append(timezone)
        if self.sync_should_raise:
            raise RuntimeError("bridge down")
        return True

    async def execute_slash(
        self, bot_account_id: str, payload: dict[str, Any]
    ) -> Any:
        self._check_offline()
        self.slash_calls.append((bot_account_id, payload))
        return dict(self.slash_result)

    async def get_config(self) -> Any:
        self._check_offline()
        self.config_calls += 1
        return dict(self.config_view)

    async def update_global_config(self, payload: dict[str, Any]) -> Any:
        self._check_offline()
        self.global_updates.append(payload)
        return dict(self.global_result)

    async def update_bot_config(
        self, bot_account_id: str, payload: dict[str, Any]
    ) -> Any:
        self._check_offline()
        self.bot_updates.append((bot_account_id, payload))
        return dict(self.bot_result)

    async def test_llm(self, payload: dict[str, Any]) -> Any:
        self._check_offline()
        self.llm_tests.append(payload)
        return dict(self.llm_result)

    async def close(self) -> None:
        self.closed = True


@pytest.fixture()
def bridge() -> FakeBridge:
    return FakeBridge()


@pytest.fixture()
def app(config: ServerConfig, bridge: FakeBridge) -> Iterator[Any]:
    application = create_app(config)
    application.state.runtime_bridge = bridge
    yield application
    application.state.db.close()


@pytest.fixture()
def client(app: Any) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


def _recv_type(ws: Any, event_type: str, attempts: int = 40) -> dict[str, Any]:
    for _ in range(attempts):
        event = ws.receive_json()
        if event.get("type") == event_type:
            return event
    raise AssertionError(f"did not receive {event_type}")


def _make_group(
    client: TestClient,
    headers: dict[str, str],
    title: str,
    *,
    user_ids: list[str] | None = None,
    bot_ids: list[str] | None = None,
) -> dict[str, Any]:
    response = client.post(
        "/api/conversations",
        headers=headers,
        json={
            "type": "group",
            "title": title,
            "userIds": user_ids or [],
            "botIds": bot_ids or [],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["conversation"]


def _make_direct(
    client: TestClient,
    headers: dict[str, str],
    *,
    user_ids: list[str] | None = None,
    bot_ids: list[str] | None = None,
) -> dict[str, Any]:
    response = client.post(
        "/api/conversations",
        headers=headers,
        json={
            "type": "direct",
            "userIds": user_ids or [],
            "botIds": bot_ids or [],
        },
    )
    assert response.status_code in {200, 201}, response.text
    return response.json()["conversation"]


# ---------------------------------------------------------------------------
# Image byte builders
# ---------------------------------------------------------------------------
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


def _gif(width: int, height: int) -> bytes:
    return (
        b"GIF89a"
        + width.to_bytes(2, "little")
        + height.to_bytes(2, "little")
        + b"\x00\x00\x00\x3b"
    )


def _jpeg(
    width: int,
    height: int,
    *,
    orientation: int | None = None,
    fill_bytes: bool = False,
) -> bytes:
    parts: list[bytes] = [b"\xff\xd8"]
    if orientation is not None:
        tiff = (
            b"II"
            + (42).to_bytes(2, "little")
            + (8).to_bytes(4, "little")
            + (1).to_bytes(2, "little")
            + (0x0112).to_bytes(2, "little")
            + (3).to_bytes(2, "little")
            + (1).to_bytes(4, "little")
            + orientation.to_bytes(2, "little")
            + b"\x00\x00"
            + (0).to_bytes(4, "little")
        )
        payload = b"Exif\x00\x00" + tiff
        parts.append(
            b"\xff\xe1"
            + (len(payload) + 2).to_bytes(2, "big")
            + payload
        )
    sof = (
        b"\x08"
        + height.to_bytes(2, "big")
        + width.to_bytes(2, "big")
        + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    )
    prefix = b"\xff\xff" if fill_bytes else b"\xff"
    parts.append(
        prefix + b"\xc0" + (len(sof) + 2).to_bytes(2, "big") + sof
    )
    parts.append(b"\xff\xd9")
    return b"".join(parts)


def _webp(chunk_type: bytes, payload: bytes) -> bytes:
    chunk = chunk_type + len(payload).to_bytes(4, "little") + payload
    return b"RIFF" + (4 + len(chunk)).to_bytes(4, "little") + b"WEBP" + chunk


def _webp_vp8(width: int, height: int) -> bytes:
    payload = (
        b"\x00\x00\x00\x9d\x01\x2a"
        + width.to_bytes(2, "little")
        + height.to_bytes(2, "little")
    )
    return _webp(b"VP8 ", payload)


def _webp_vp8l(width: int, height: int) -> bytes:
    bits = (width - 1) | ((height - 1) << 14)
    return _webp(b"VP8L", b"\x2f" + bits.to_bytes(4, "little"))


def _webp_vp8x(width: int, height: int) -> bytes:
    payload = (
        b"\x00\x00\x00\x00"
        + (width - 1).to_bytes(3, "little")
        + (height - 1).to_bytes(3, "little")
    )
    return _webp(b"VP8X", payload)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
def test_v21_config_runtime_bus_url_and_timezone() -> None:
    defaults = ServerConfig.from_env({})
    assert defaults.runtime_bus_url == "http://127.0.0.1:8788"
    assert defaults.default_timezone == ""

    host_port = ServerConfig.from_env(
        {
            "CATCHAT_RUNTIME_HOST": "127.0.0.2",
            "CATCHAT_RUNTIME_PORT": "9999",
        }
    )
    assert host_port.runtime_bus_url == "http://127.0.0.2:9999"

    explicit = ServerConfig.from_env(
        {
            "CATCHAT_RUNTIME_URL": "http://127.0.0.1:9000/",
            "CATCHAT_RUNTIME_HOST": "127.0.0.2",
            "CATCHAT_RUNTIME_PORT": "9999",
            "CATCHAT_TIMEZONE": "Asia/Shanghai",
        }
    )
    assert explicit.runtime_bus_url == "http://127.0.0.1:9000"
    assert explicit.default_timezone == "Asia/Shanghai"

    legacy = ServerConfig.from_env(
        {
            "CLAWCHAT_RUNTIME_HOST": "127.0.0.3",
            "CLAWCHAT_RUNTIME_PORT": "9998",
            "CLAWCHAT_TIMEZONE": "Asia/Tokyo",
        }
    )
    assert legacy.runtime_bus_url == "http://127.0.0.3:9998"
    assert legacy.default_timezone == "Asia/Tokyo"

    priority = ServerConfig.from_env(
        {
            "CATCHAT_RUNTIME_HOST": "127.0.0.2",
            "CLAWCHAT_RUNTIME_HOST": "127.0.0.3",
            "CATCHAT_TIMEZONE": "Asia/Shanghai",
            "CLAWCHAT_TIMEZONE": "Asia/Tokyo",
        }
    )
    assert priority.runtime_bus_url == "http://127.0.0.2:8788"
    assert priority.default_timezone == "Asia/Shanghai"


# ---------------------------------------------------------------------------
# DB migration
# ---------------------------------------------------------------------------
def test_old_database_incremental_migration(tmp_path: Path) -> None:
    data_dir = tmp_path / "old-data"
    data_dir.mkdir()
    db_path = data_dir / "chat.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        "CREATE TABLE users ("
        "id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE, "
        "display_name TEXT NOT NULL, bio TEXT NOT NULL DEFAULT '', "
        "password_hash TEXT NOT NULL, "
        "role TEXT NOT NULL CHECK(role IN ('admin', 'user')), "
        "avatar_upload_id TEXT, created_at INTEGER NOT NULL);"
        "CREATE TABLE bots ("
        "id TEXT PRIMARY KEY, account_id TEXT NOT NULL UNIQUE, "
        "display_name TEXT NOT NULL, bio TEXT NOT NULL DEFAULT '', "
        "token_hash TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, "
        "avatar_upload_id TEXT, created_at INTEGER NOT NULL);"
    )
    conn.execute(
        "INSERT INTO users (id, username, display_name, bio, password_hash, "
        "role, avatar_upload_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("u-old", "olduser", "旧用户", "旧签名", "hash", "user", None, 1000),
    )
    conn.execute(
        "INSERT INTO bots (id, account_id, display_name, bio, token_hash, "
        "enabled, avatar_upload_id, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("b-old", "oldbot", "旧Bot", "旧简介", "thash", 1, None, 1000),
    )
    conn.commit()
    conn.close()

    config = ServerConfig(
        data_dir=data_dir,
        jwt_secret="migration-secret-at-least-32-characters",
        admin_username="mig-admin",
        admin_password="mig-password",
    )
    db = ChatDatabase(config)
    try:
        user_columns = {
            row["name"]
            for row in db.conn.execute("PRAGMA table_info(users)").fetchall()
        }
        bot_columns = {
            row["name"]
            for row in db.conn.execute("PRAGMA table_info(bots)").fetchall()
        }
        assert "timezone" in user_columns
        assert "profile_source" in bot_columns
        assert "bio_source" in bot_columns

        old_user = db.get_user("u-old")
        assert old_user is not None
        assert old_user["display_name"] == "旧用户"
        assert old_user["bio"] == "旧签名"
        assert old_user["timezone"] == ""
        old_bot = db.get_bot("b-old")
        assert old_bot is not None
        assert old_bot["display_name"] == "旧Bot"
        assert old_bot["bio"] == "旧简介"
        assert old_bot["profile_source"] == "config"
        assert old_bot["bio_source"] == "config"
        assert db.get_user_by_username("mig-admin") is not None

        updated_user = db.update_user("u-old", timezone="Asia/Shanghai")
        assert updated_user is not None
        assert updated_user["timezone"] == "Asia/Shanghai"

        updated_bot = db.update_bot_profile(
            "b-old",
            display_name="新Bot",
            bio="新简介",
            profile_source="admin",
        )
        assert updated_bot is not None
        assert updated_bot["display_name"] == "新Bot"
        assert updated_bot["bio"] == "新简介"
        assert updated_bot["profile_source"] == "admin"
        # Unspecified fields remain untouched.
        untouched = db.update_bot_profile("b-old", bio="只改简介")
        assert untouched is not None
        assert untouched["display_name"] == "新Bot"
        assert untouched["avatar_upload_id"] == old_bot["avatar_upload_id"]
        assert untouched["profile_source"] == "admin"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Image dimension probing + upload
# ---------------------------------------------------------------------------
def test_probe_image_dimensions_formats_and_corruption() -> None:
    assert probe_image_dimensions(_png(640, 480)) == (640, 480)
    assert probe_image_dimensions(_gif(320, 240)) == (320, 240)
    assert probe_image_dimensions(_jpeg(800, 600)) == (800, 600)
    assert probe_image_dimensions(_jpeg(800, 600, fill_bytes=True)) == (800, 600)
    assert probe_image_dimensions(_jpeg(800, 600, orientation=1)) == (800, 600)
    assert probe_image_dimensions(_jpeg(800, 600, orientation=3)) == (800, 600)
    assert probe_image_dimensions(_jpeg(800, 600, orientation=6)) == (600, 800)
    assert probe_image_dimensions(_jpeg(800, 600, orientation=8)) == (600, 800)
    assert probe_image_dimensions(_webp_vp8(640, 480)) == (640, 480)
    assert probe_image_dimensions(_webp_vp8l(512, 256)) == (512, 256)
    assert probe_image_dimensions(_webp_vp8x(1024, 768)) == (1024, 768)

    bad_samples = [
        b"",
        b"not-an-image",
        b"\x89PNG\r\n\x1a\n",
        _png(640, 480)[:20],
        _gif(320, 240)[:8],
        _jpeg(800, 600)[:6],
        _webp_vp8(640, 480)[:18],
        b"\xff\xd8\xff\xe1\x00\x05Exif\x00\x00",
        b"\xff\xd8\xff\xc0\x00\x01\x00",
        _webp(b"VP8 ", b"\x00\x01"),
        _webp(b"NOPE", b"\x00" * 20),
    ]
    for sample in bad_samples:
        assert probe_image_dimensions(sample) == (None, None)
        assert probe_image_dimensions(sample, "image/jpeg") == (None, None)
    assert probe_image_dimensions(b"not-bytes-like", "image/png") == (None, None)


def test_upload_probes_and_returns_image_dimensions(
    client: TestClient, make_user: Any
) -> None:
    user = make_user("v21-upload")
    cases = [
        ("shot.png", "image/png", _png(640, 480), 640, 480),
        ("anim.gif", "image/gif", _gif(320, 240), 320, 240),
        ("photo.jpg", "image/jpeg", _jpeg(800, 600, orientation=6), 600, 800),
        ("pic.webp", "image/webp", _webp_vp8x(1024, 768), 1024, 768),
    ]
    for filename, mime, payload, width, height in cases:
        response = client.post(
            "/api/uploads",
            headers={**user["headers"], "Content-Type": mime},
            params={"kind": "image", "filename": filename},
            content=payload,
        )
        assert response.status_code == 201, response.text
        upload = response.json()["upload"]
        assert upload["width"] == width
        assert upload["height"] == height
        assert upload["mimeType"] == mime

    corrupt = client.post(
        "/api/uploads",
        headers={**user["headers"], "Content-Type": "image/png"},
        params={"kind": "image", "filename": "broken.png"},
        content=b"not-a-real-png",
    )
    assert corrupt.status_code == 201
    assert corrupt.json()["upload"]["width"] is None
    assert corrupt.json()["upload"]["height"] is None

    file_upload = client.post(
        "/api/uploads",
        headers={**user["headers"], "Content-Type": "text/plain"},
        params={"kind": "file", "filename": "note.txt"},
        content=b"hello",
    )
    assert file_upload.status_code == 201
    assert file_upload.json()["upload"]["width"] is None
    assert file_upload.json()["upload"]["height"] is None


# ---------------------------------------------------------------------------
# PUT /api/me timezone + user.updated + best-effort runtime sync
# ---------------------------------------------------------------------------
def test_update_me_timezone_validation_broadcast_and_sync(
    client: TestClient,
    make_user: Any,
    admin_headers: dict[str, str],
    bridge: FakeBridge,
) -> None:
    user = make_user("tz-user")
    assert user["user"]["timezone"] == ""

    with client.websocket_connect("/ws/client") as ws:
        ws.send_json({"type": "auth", "token": user["token"]})
        assert ws.receive_json()["type"] == "auth.ok"

        invalid = client.put(
            "/api/me",
            headers=user["headers"],
            json={"timezone": "Not/AZone"},
        )
        assert invalid.status_code == 400
        assert invalid.json()["error"]["code"] == "VALIDATION_ERROR"
        assert bridge.sync_calls == []

        valid = client.put(
            "/api/me",
            headers=user["headers"],
            json={"displayName": "时区用户", "timezone": "Asia/Shanghai"},
        )
        assert valid.status_code == 200
        assert valid.json()["user"]["timezone"] == "Asia/Shanghai"
        assert valid.json()["user"]["displayName"] == "时区用户"
        # Ordinary users persist personal timezone without overriding global
        # runtime timezone.
        assert bridge.sync_calls == []
        event = _recv_type(ws, "user.updated")
        assert event["user"]["id"] == user["user"]["id"]
        assert event["user"]["timezone"] == "Asia/Shanghai"
        assert event["user"]["displayName"] == "时区用户"

        # Unchanged timezone must not trigger runtime sync.
        same = client.put(
            "/api/me",
            headers=user["headers"],
            json={"bio": "新签名", "timezone": "Asia/Shanghai"},
        )
        assert same.status_code == 200
        assert bridge.sync_calls == []
        _recv_type(ws, "user.updated")

        # Even if bridge sync would fail, normal user updates are isolated.
        bridge.sync_should_raise = True
        best_effort = client.put(
            "/api/me",
            headers=user["headers"],
            json={"timezone": "America/New_York"},
        )
        assert best_effort.status_code == 200
        assert best_effort.json()["user"]["timezone"] == "America/New_York"
        assert bridge.sync_calls == []
        _recv_type(ws, "user.updated")

        # Clearing personal timezone is allowed without touching runtime.
        cleared = client.put(
            "/api/me",
            headers=user["headers"],
            json={"timezone": ""},
        )
        assert cleared.status_code == 200
        assert cleared.json()["user"]["timezone"] == ""
        assert bridge.sync_calls == []
        _recv_type(ws, "user.updated")

    # Admin timezone changes still best-effort sync the global runtime zone.
    bridge.sync_should_raise = False
    admin_update = client.put(
        "/api/me",
        headers=admin_headers,
        json={"timezone": "Asia/Tokyo"},
    )
    assert admin_update.status_code == 200
    assert admin_update.json()["user"]["timezone"] == "Asia/Tokyo"
    assert bridge.sync_calls == ["Asia/Tokyo"]

    bridge.sync_should_raise = True
    admin_best_effort = client.put(
        "/api/me",
        headers=admin_headers,
        json={"timezone": "America/New_York"},
    )
    assert admin_best_effort.status_code == 200
    assert admin_best_effort.json()["user"]["timezone"] == "America/New_York"
    assert bridge.sync_calls == ["Asia/Tokyo", "America/New_York"]

    bridge.sync_should_raise = False
    admin_cleared = client.put(
        "/api/me",
        headers=admin_headers,
        json={"timezone": ""},
    )
    assert admin_cleared.status_code == 200
    assert admin_cleared.json()["user"]["timezone"] == ""
    assert bridge.sync_calls == [
        "Asia/Tokyo",
        "America/New_York",
        "",
    ]


def test_round2_timezone_update_only_admin_syncs_runtime(
    client: TestClient,
    make_user: Any,
    admin_headers: dict[str, str],
    bridge: FakeBridge,
) -> None:
    normal = make_user("tz-round2-normal")
    regular_change = client.put(
        "/api/me",
        headers=normal["headers"],
        json={"timezone": "Europe/London"},
    )
    assert regular_change.status_code == 200
    assert regular_change.json()["user"]["timezone"] == "Europe/London"
    assert bridge.sync_calls == []

    admin_change = client.put(
        "/api/me",
        headers=admin_headers,
        json={"timezone": "Asia/Shanghai"},
    )
    assert admin_change.status_code == 200
    assert admin_change.json()["user"]["timezone"] == "Asia/Shanghai"
    assert bridge.sync_calls == ["Asia/Shanghai"]

    # A later ordinary-user change still never overrides global runtime.
    regular_again = client.put(
        "/api/me",
        headers=normal["headers"],
        json={"timezone": "Asia/Tokyo"},
    )
    assert regular_again.status_code == 200
    assert regular_again.json()["user"]["timezone"] == "Asia/Tokyo"
    assert bridge.sync_calls == ["Asia/Shanghai"]


# ---------------------------------------------------------------------------
# Admin Bot profile editing + broadcast + profile_source protection
# ---------------------------------------------------------------------------
def test_admin_patch_bot_profile_broadcast_and_protection(
    client: TestClient,
    admin_headers: dict[str, str],
    make_user: Any,
    make_bot: Any,
) -> None:
    owner = make_user("botedit-owner")
    bot = make_bot("botedit-bot", "旧名字", "旧签名")
    bot_id = bot["bot"]["id"]
    account_id = bot["bot"]["accountId"]

    avatar_upload = client.post(
        "/api/uploads",
        headers={**admin_headers, "Content-Type": "image/png"},
        params={"kind": "image", "filename": "avatar.png"},
        content=_png(128, 128),
    )
    assert avatar_upload.status_code == 201
    avatar_id = avatar_upload.json()["upload"]["id"]

    with (
        client.websocket_connect("/ws/client") as client_ws,
        client.websocket_connect("/ws/bot") as bot_ws,
    ):
        client_ws.send_json({"type": "auth", "token": owner["token"]})
        assert client_ws.receive_json()["type"] == "auth.ok"
        bot_ws.send_json(
            {
                "type": "auth",
                "accountId": account_id,
                "token": bot["token"],
            }
        )
        assert bot_ws.receive_json()["type"] == "auth.ok"
        _recv_type(client_ws, "bot.presence")

        denied = client.patch(
            f"/api/admin/bots/{bot_id}",
            headers=owner["headers"],
            json={"displayName": "越权修改"},
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "FORBIDDEN"

        patched = client.patch(
            f"/api/admin/bots/{bot_id}",
            headers=admin_headers,
            json={
                "displayName": "  新名字  ",
                "bio": "新签名",
                "avatarUploadId": avatar_id,
            },
        )
        assert patched.status_code == 200, patched.text
        updated_bot = patched.json()["bot"]
        assert updated_bot["displayName"] == "新名字"
        assert updated_bot["bio"] == "新签名"
        assert updated_bot["profileSource"] == "admin"
        assert updated_bot["avatarUrl"] == f"/api/avatars/{avatar_id}"

        client_event = _recv_type(client_ws, "bot.updated")
        bot_event = _recv_type(bot_ws, "bot.updated")
        assert client_event["bot"]["displayName"] == "新名字"
        assert client_event["bot"]["profileSource"] == "admin"
        assert bot_event["bot"]["id"] == bot_id
        assert bot_event["bot"]["displayName"] == "新名字"

        # syncMode="seed" must not overwrite admin-edited displayName/bio.
        seeded = client.put(
            "/internal/bots/profile",
            headers=bot["headers"],
            json={"displayName": "配置覆盖", "bio": "配置签名"},
        )
        assert seeded.status_code == 200
        assert seeded.json()["bot"]["displayName"] == "新名字"
        assert seeded.json()["bot"]["bio"] == "新签名"
        assert seeded.json()["bot"]["profileSource"] == "admin"

        # syncMode="force" overrides admin edits and broadcasts bot.updated.
        forced = client.put(
            "/internal/bots/profile",
            headers=bot["headers"],
            json={
                "displayName": "强制新名",
                "bio": "强制签名",
                "syncMode": "force",
            },
        )
        assert forced.status_code == 200
        assert forced.json()["bot"]["displayName"] == "强制新名"
        assert forced.json()["bot"]["bio"] == "强制签名"
        forced_client_event = _recv_type(client_ws, "bot.updated")
        forced_bot_event = _recv_type(bot_ws, "bot.updated")
        assert forced_client_event["bot"]["displayName"] == "强制新名"
        assert forced_bot_event["bot"]["bio"] == "强制签名"

        # Existing avatar route keeps working and broadcasts bot.updated too.
        avatar_upload_2 = client.post(
            "/api/uploads",
            headers={**admin_headers, "Content-Type": "image/png"},
            params={"kind": "image", "filename": "avatar2.png"},
            content=_png(96, 96),
        )
        avatar_id_2 = avatar_upload_2.json()["upload"]["id"]
        avatar_resp = client.put(
            f"/api/bots/{bot_id}/avatar",
            headers=admin_headers,
            json={"avatarUploadId": avatar_id_2},
        )
        assert avatar_resp.status_code == 200
        assert (
            avatar_resp.json()["bot"]["avatarUrl"]
            == f"/api/avatars/{avatar_id_2}"
        )
        _recv_type(client_ws, "bot.updated")
        _recv_type(bot_ws, "bot.updated")

        # Admin alias route also works for admins only.
        alias_denied = client.put(
            f"/api/admin/bots/{bot_id}/avatar",
            headers=owner["headers"],
            json={"avatarUploadId": avatar_id},
        )
        assert alias_denied.status_code == 403
        alias_ok = client.put(
            f"/api/admin/bots/{bot_id}/avatar",
            headers=admin_headers,
            json={"avatarUploadId": avatar_id},
        )
        assert alias_ok.status_code == 200
        _recv_type(client_ws, "bot.updated")
        _recv_type(bot_ws, "bot.updated")

        # Validation errors.
        blank_name = client.patch(
            f"/api/admin/bots/{bot_id}",
            headers=admin_headers,
            json={"displayName": "   "},
        )
        assert blank_name.status_code == 400
        assert blank_name.json()["error"]["code"] == "VALIDATION_ERROR"

        file_upload = client.post(
            "/api/uploads",
            headers={**admin_headers, "Content-Type": "text/plain"},
            params={"kind": "file", "filename": "not-image.txt"},
            content=b"hello",
        )
        file_id = file_upload.json()["upload"]["id"]
        bad_avatar = client.patch(
            f"/api/admin/bots/{bot_id}",
            headers=admin_headers,
            json={"avatarUploadId": file_id},
        )
        assert bad_avatar.status_code == 400
        assert bad_avatar.json()["error"]["code"] == "VALIDATION_ERROR"

        missing_avatar = client.patch(
            f"/api/admin/bots/{bot_id}",
            headers=admin_headers,
            json={"avatarUploadId": "does-not-exist"},
        )
        assert missing_avatar.status_code == 404

        missing_bot = client.patch(
            "/api/admin/bots/no-such-bot",
            headers=admin_headers,
            json={"bio": "x"},
        )
        assert missing_bot.status_code == 404


# ---------------------------------------------------------------------------
# Messages type filter + soft delete exclusion + composite cursor
# ---------------------------------------------------------------------------
def test_messages_type_filter_and_cursor(
    client: TestClient, make_user: Any, make_bot: Any
) -> None:
    user = make_user("msgfilter-user")
    bot = make_bot("msgfilter-bot", "小禾")
    conv = _make_direct(client, user["headers"], bot_ids=[bot["bot"]["id"]])
    conv_id = conv["id"]

    image_upload = client.post(
        "/api/uploads",
        headers={**user["headers"], "Content-Type": "image/png"},
        params={"kind": "image", "filename": "a.png"},
        content=_png(64, 64),
    ).json()["upload"]
    image_upload_2 = client.post(
        "/api/uploads",
        headers={**user["headers"], "Content-Type": "image/png"},
        params={"kind": "image", "filename": "b.png"},
        content=_png(80, 80),
    ).json()["upload"]
    file_upload = client.post(
        "/api/uploads",
        headers={**user["headers"], "Content-Type": "text/plain"},
        params={"kind": "file", "filename": "doc.txt"},
        content=b"document",
    ).json()["upload"]

    text_msg = client.post(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        json={"type": "text", "text": "文字消息"},
    )
    assert text_msg.status_code == 201
    image_msg_1 = client.post(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        json={"type": "image", "uploadId": image_upload["id"]},
    )
    assert image_msg_1.status_code == 201
    image_msg_2 = client.post(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        json={"type": "image", "uploadId": image_upload_2["id"]},
    )
    assert image_msg_2.status_code == 201
    file_msg = client.post(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        json={"type": "file", "uploadId": file_upload["id"]},
    )
    assert file_msg.status_code == 201

    # Soft delete the second image; type=image must exclude it.
    deleted = client.delete(
        f"/api/conversations/{conv_id}/messages/"
        f"{image_msg_2.json()['message']['id']}",
        headers=user["headers"],
    )
    assert deleted.status_code == 200

    image_list = client.get(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        params={"type": "image"},
    )
    assert image_list.status_code == 200
    image_body = image_list.json()
    assert [m["id"] for m in image_body["messages"]] == [
        image_msg_1.json()["message"]["id"]
    ]
    assert image_body["messages"][0]["attachment"]["width"] == 64
    assert image_body["messages"][0]["attachment"]["height"] == 64
    assert image_body["hasMore"] is False

    file_list = client.get(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        params={"type": "file"},
    )
    assert [m["id"] for m in file_list.json()["messages"]] == [
        file_msg.json()["message"]["id"]
    ]

    text_list = client.get(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        params={"type": "text"},
    )
    assert [m["id"] for m in text_list.json()["messages"]] == [
        text_msg.json()["message"]["id"]
    ]

    all_messages = client.get(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
    ).json()["messages"]
    assert len(all_messages) == 4
    assert any(m["deleted"] for m in all_messages)

    # beforeId composite cursor works together with type filtering.
    first_image_id = image_msg_1.json()["message"]["id"]
    before_cursor = client.get(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        params={
            "type": "image",
            "before": image_msg_2.json()["message"]["createdAt"],
            "beforeId": image_msg_2.json()["message"]["id"],
        },
    )
    assert before_cursor.status_code == 200
    assert [m["id"] for m in before_cursor.json()["messages"]] == [
        first_image_id
    ]

    too_large_limit = client.get(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        params={"limit": 201},
    )
    assert too_large_limit.status_code == 400
    max_limit = client.get(
        f"/api/conversations/{conv_id}/messages",
        headers=user["headers"],
        params={"limit": 200},
    )
    assert max_limit.status_code == 200


# ---------------------------------------------------------------------------
# Slash commands
# ---------------------------------------------------------------------------
def test_slash_command_private_group_targets_and_privacy(
    client: TestClient,
    make_user: Any,
    make_bot: Any,
    bridge: FakeBridge,
) -> None:
    owner = make_user("slash-owner")
    other = make_user("slash-other")
    outsider = make_user("slash-outsider")
    bot1 = make_bot("slash-bot1", "小禾")
    bot2 = make_bot("slash-bot2", "阿周")
    outsider_bot = make_bot("slash-bot3", "编外Bot")
    bot1_id = bot1["bot"]["id"]
    bot2_id = bot2["bot"]["id"]

    # Private chat with a Bot auto-selects that Bot.
    dm = _make_direct(client, owner["headers"], bot_ids=[bot1_id])
    dm_cmd = client.post(
        f"/api/conversations/{dm['id']}/command",
        headers=owner["headers"],
        json={"command": " /status "},
    )
    assert dm_cmd.status_code == 200, dm_cmd.text
    dm_body = dm_cmd.json()
    assert dm_body["ephemeral"] is True
    assert dm_body["ok"] is True
    assert dm_body["botId"] == bot1_id
    assert dm_body["botAccountId"] == "slash-bot1"
    assert dm_body["botDisplayName"] == "小禾"
    assert dm_body["command"] == "/status"
    assert dm_body["title"] == "指令回执"
    assert dm_body["message"] == "执行完成"
    assert dm_body["data"] == {}
    account_id, forwarded = bridge.slash_calls[-1]
    assert account_id == "slash-bot1"
    assert forwarded["command"] == "/status"
    assert forwarded["convId"] == dm["id"]
    assert forwarded["conversationType"] == "direct"
    assert forwarded["userId"] == owner["user"]["id"]
    assert forwarded["userRole"] == "user"
    assert forwarded["senderName"] == owner["user"]["displayName"]
    assert (
        client.get(
            f"/api/conversations/{dm['id']}/messages",
            headers=owner["headers"],
        ).json()["messages"]
        == []
    )

    # Pure human private chat -> 400 VALIDATION_ERROR.
    human_dm = _make_direct(
        client, owner["headers"], user_ids=[other["user"]["id"]]
    )
    no_bot = client.post(
        f"/api/conversations/{human_dm['id']}/command",
        headers=owner["headers"],
        json={"command": "/status"},
    )
    assert no_bot.status_code == 400
    assert no_bot.json()["error"]["code"] == "VALIDATION_ERROR"
    assert no_bot.json()["error"]["message"] == "该会话中没有 Bot"

    # Group with a single Bot auto-selects it.
    single_group = _make_group(
        client,
        owner["headers"],
        "单Bot群",
        user_ids=[other["user"]["id"]],
        bot_ids=[bot1_id],
    )
    single_cmd = client.post(
        f"/api/conversations/{single_group['id']}/command",
        headers=owner["headers"],
        json={"command": "/help"},
    )
    assert single_cmd.status_code == 200
    assert single_cmd.json()["botId"] == bot1_id
    assert bridge.slash_calls[-1][1]["conversationType"] == "group"

    # Group with multiple Bots and no target -> AMBIGUOUS_TARGET with candidates.
    group = _make_group(
        client,
        owner["headers"],
        "多Bot群",
        user_ids=[other["user"]["id"]],
        bot_ids=[bot1_id, bot2_id],
    )
    group_id = group["id"]
    with client.websocket_connect("/ws/client") as other_ws:
        other_ws.send_json({"type": "auth", "token": other["token"]})
        assert other_ws.receive_json()["type"] == "auth.ok"

        ambiguous = client.post(
            f"/api/conversations/{group_id}/command",
            headers=owner["headers"],
            json={"command": "/status"},
        )
        assert ambiguous.status_code == 400
        assert ambiguous.json()["error"]["code"] == "AMBIGUOUS_TARGET"
        candidates = ambiguous.json()["error"]["details"]["bots"]
        assert {item["accountId"] for item in candidates} == {
            "slash-bot1",
            "slash-bot2",
        }
        assert {item["id"] for item in candidates} == {bot1_id, bot2_id}
        assert all(item.get("displayName") for item in candidates)

        # targetBotId hit.
        by_id = client.post(
            f"/api/conversations/{group_id}/command",
            headers=owner["headers"],
            json={"command": "/status", "targetBotId": bot1_id},
        )
        assert by_id.status_code == 200
        assert by_id.json()["botId"] == bot1_id
        assert bridge.slash_calls[-1][0] == "slash-bot1"
        assert bridge.slash_calls[-1][1]["convId"] == group_id

        # --bot flag hit by accountId.
        by_flag = client.post(
            f"/api/conversations/{group_id}/command",
            headers=owner["headers"],
            json={"command": "/status --bot slash-bot2"},
        )
        assert by_flag.status_code == 200
        assert by_flag.json()["botId"] == bot2_id
        assert bridge.slash_calls[-1][0] == "slash-bot2"

        # @nickname hit.
        by_mention = client.post(
            f"/api/conversations/{group_id}/command",
            headers=owner["headers"],
            json={"command": "/status @小禾"},
        )
        assert by_mention.status_code == 200
        assert by_mention.json()["botId"] == bot1_id
        assert bridge.slash_calls[-1][0] == "slash-bot1"

        # targetBotId that is not a member -> 400 VALIDATION_ERROR.
        not_member = client.post(
            f"/api/conversations/{group_id}/command",
            headers=owner["headers"],
            json={
                "command": "/status",
                "targetBotId": outsider_bot["bot"]["id"],
            },
        )
        assert not_member.status_code == 400
        assert not_member.json()["error"]["code"] == "VALIDATION_ERROR"

        # Non-member -> 403 NOT_A_MEMBER.
        forbidden = client.post(
            f"/api/conversations/{group_id}/command",
            headers=outsider["headers"],
            json={"command": "/status"},
        )
        assert forbidden.status_code == 403
        assert forbidden.json()["error"]["code"] == "NOT_A_MEMBER"

        # Invalid command -> 400 VALIDATION_ERROR.
        for bad_command in ("status", "   "):
            invalid = client.post(
                f"/api/conversations/{group_id}/command",
                headers=owner["headers"],
                json={"command": bad_command},
            )
            assert invalid.status_code == 400
            assert invalid.json()["error"]["code"] == "VALIDATION_ERROR"

        # Commands never persisted or broadcast to other members.
        history = client.get(
            f"/api/conversations/{group_id}/messages",
            headers=owner["headers"],
        ).json()["messages"]
        assert history == []
        sent = client.post(
            f"/api/conversations/{group_id}/messages",
            headers=owner["headers"],
            json={"type": "text", "text": "普通消息"},
        )
        assert sent.status_code == 201
        next_event = other_ws.receive_json()
        assert next_event["type"] == "message.created"
        assert next_event["message"]["text"] == "普通消息"

    # Offline runtime -> 503 RUNTIME_OFFLINE.
    bridge.offline = True
    offline = client.post(
        f"/api/conversations/{dm['id']}/command",
        headers=owner["headers"],
        json={"command": "/status"},
    )
    assert offline.status_code == 503
    assert offline.json()["error"]["code"] == "RUNTIME_OFFLINE"
    assert (
        offline.json()["error"]["message"]
        == "智能体运行时未在线，请先启动 agent_runtime"
    )


# ---------------------------------------------------------------------------
# Admin runtime proxy
# ---------------------------------------------------------------------------
def test_admin_runtime_proxy_permissions_and_forwarding(
    client: TestClient,
    admin_headers: dict[str, str],
    make_user: Any,
    bridge: FakeBridge,
) -> None:
    user = make_user("runtime-nonadmin")
    endpoints = [
        ("GET", "/api/admin/runtime/config", None),
        ("PUT", "/api/admin/runtime/global", {"timezone": "Asia/Shanghai"}),
        (
            "PUT",
            "/api/admin/runtime/bots/xiaohe",
            {"useCustomLlm": False},
        ),
        ("POST", "/api/admin/runtime/llm/test", {"model": "mock"}),
    ]
    for method, path, body in endpoints:
        response = client.request(
            method, path, headers=user["headers"], json=body
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "FORBIDDEN"
    assert bridge.config_calls == 0
    assert bridge.global_updates == []
    assert bridge.bot_updates == []
    assert bridge.llm_tests == []

    # GET config
    config_resp = client.get(
        "/api/admin/runtime/config", headers=admin_headers
    )
    assert config_resp.status_code == 200
    config_body = config_resp.json()
    assert config_body["global"] == {"worldStateEnabled": False}
    assert {
        key: value for key, value in config_body.items() if key != "global"
    } == bridge.config_view
    assert bridge.config_calls == 1

    # PUT global (camelCase passthrough incl. extra fields + nested dicts)
    global_payload = {
        "timezone": "Asia/Shanghai",
        "providers": {
            "deepseek": {
                "baseUrl": "https://api.deepseek.com/v1",
                "defaultModel": "deepseek-chat",
                "apiKey": "sk-secret",
            }
        },
        "defaultLlm": {
            "provider": "deepseek",
            "model": "deepseek-chat",
            "triageModel": "deepseek-chat",
        },
        "heartbeatDefault": {"enabled": False},
    }
    global_resp = client.put(
        "/api/admin/runtime/global",
        headers=admin_headers,
        json=global_payload,
    )
    assert global_resp.status_code == 200
    assert bridge.global_updates[-1] == global_payload

    invalid_tz = client.put(
        "/api/admin/runtime/global",
        headers=admin_headers,
        json={"timezone": "Invalid/Zone"},
    )
    assert invalid_tz.status_code == 400
    assert invalid_tz.json()["error"]["code"] == "VALIDATION_ERROR"
    assert len(bridge.global_updates) == 1

    # PUT bot config
    bot_payload = {
        "useCustomLlm": True,
        "llmOverride": {
            "provider": "openai",
            "baseUrl": "https://api.example.com/v1",
            "model": "gpt-x",
        },
        "social": {"groupInterestThreshold": 61},
        "heartbeat": {"enabled": True, "intervalMinutes": 45},
        "customExtra": "pass-through",
    }
    bot_resp = client.put(
        "/api/admin/runtime/bots/xiaohe",
        headers=admin_headers,
        json=bot_payload,
    )
    assert bot_resp.status_code == 200
    assert bridge.bot_updates[-1] == ("xiaohe", bot_payload)

    # POST llm/test
    llm_payload = {
        "provider": "deepseek",
        "baseUrl": "https://api.deepseek.com/v1",
        "apiKey": "sk-test",
        "model": "deepseek-chat",
        "fallbackBotId": "bot-1",
    }
    llm_resp = client.post(
        "/api/admin/runtime/llm/test",
        headers=admin_headers,
        json=llm_payload,
    )
    assert llm_resp.status_code == 200
    assert llm_resp.json() == {"ok": True, "success": True}
    assert bridge.llm_tests[-1] == llm_payload

    # Runtime offline -> 503 RUNTIME_OFFLINE on all proxy endpoints.
    bridge.offline = True
    offline_get = client.get(
        "/api/admin/runtime/config", headers=admin_headers
    )
    assert offline_get.status_code == 503
    assert offline_get.json()["error"]["code"] == "RUNTIME_OFFLINE"
    offline_put = client.put(
        "/api/admin/runtime/global",
        headers=admin_headers,
        json={"timezone": "Asia/Shanghai"},
    )
    assert offline_put.status_code == 503
    assert offline_put.json()["error"]["code"] == "RUNTIME_OFFLINE"
    offline_llm = client.post(
        "/api/admin/runtime/llm/test",
        headers=admin_headers,
        json={"model": "mock"},
    )
    assert offline_llm.status_code == 503
    assert offline_llm.json()["error"]["code"] == "RUNTIME_OFFLINE"


# ---------------------------------------------------------------------------
# RuntimeBusBridge + lifespan bridge injection/cleanup
# ---------------------------------------------------------------------------
async def test_runtime_bridge_transport_errors_and_methods() -> None:
    offline_bridge = RuntimeBusBridge("http://127.0.0.1:1", timeout=0.2)
    try:
        assert offline_bridge.timeout == 0.2
        assert offline_bridge._client.trust_env is False
        with pytest.raises(ApiError) as offline_exc:
            await offline_bridge.get_config()
        assert offline_exc.value.status_code == 503
        assert offline_exc.value.code == "RUNTIME_OFFLINE"
        assert (
            offline_exc.value.message
            == "智能体运行时未在线，请先启动 agent_runtime"
        )
        assert await offline_bridge.sync_timezone("Asia/Shanghai") is False
    finally:
        await offline_bridge.close()

    requests: list[tuple[str, str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        parsed = json.loads(body) if body else None
        requests.append((request.method, request.url.path, parsed))
        if request.url.path == "/local/config":
            return httpx.Response(200, json={"timezone": "Asia/Shanghai"})
        if request.url.path == "/local/bots/xiaohe/slash":
            return httpx.Response(200, json={"ok": True, "title": "回执"})
        if request.url.path == "/local/config/global":
            return httpx.Response(200, json={"ok": True})
        if request.url.path == "/local/config/bots/xiaohe":
            return httpx.Response(200, json={"ok": True})
        if request.url.path == "/local/config/llm/test":
            return httpx.Response(200, json={"ok": True, "success": True})
        if request.url.path == "/local/forbidden":
            return httpx.Response(
                403,
                json={
                    "error": {
                        "code": "FORBIDDEN",
                        "message": "无权访问",
                        "details": {"why": "test"},
                    }
                },
            )
        if request.url.path == "/local/plain-error":
            return httpx.Response(500, text="boom")
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})

    bridge = RuntimeBusBridge("http://runtime.test/", timeout=2.0)
    await bridge._client.aclose()
    bridge._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), trust_env=False
    )
    try:
        assert bridge.base_url == "http://runtime.test"
        assert await bridge.get_config() == {"timezone": "Asia/Shanghai"}
        slash = await bridge.execute_slash(
            "xiaohe", {"command": "/status", "convId": "c1"}
        )
        assert slash == {"ok": True, "title": "回执"}
        assert await bridge.update_global_config({"timezone": "UTC"}) == {
            "ok": True
        }
        assert await bridge.update_bot_config(
            "xiaohe", {"useCustomLlm": True}
        ) == {"ok": True}
        assert await bridge.test_llm({"model": "m"}) == {
            "ok": True,
            "success": True,
        }
        assert await bridge.sync_timezone("Asia/Shanghai") is True
        assert ("POST", "/local/bots/xiaohe/slash", {
            "command": "/status",
            "convId": "c1",
        }) in requests
        assert ("PUT", "/local/config/bots/xiaohe", {
            "useCustomLlm": True,
        }) in requests

        with pytest.raises(ApiError) as upstream_exc:
            await bridge.request("GET", "/local/forbidden")
        assert upstream_exc.value.status_code == 403
        assert upstream_exc.value.code == "FORBIDDEN"
        assert upstream_exc.value.message == "无权访问"
        assert upstream_exc.value.details == {"why": "test"}

        with pytest.raises(ApiError) as plain_exc:
            await bridge.request("GET", "/local/plain-error")
        assert plain_exc.value.status_code == 500
        assert plain_exc.value.code == "RUNTIME_HTTP_500"
        assert plain_exc.value.message == "boom"
    finally:
        await bridge.close()


def test_lifespan_mounts_and_closes_injected_runtime_bridge(
    config: ServerConfig,
) -> None:
    fake = FakeBridge()
    application = create_app(config)
    application.state.runtime_bridge = fake
    with TestClient(application):
        assert application.state.runtime_bridge is fake
        assert fake.closed is False
    assert fake.closed is True

    default_app = create_app(config)
    with TestClient(default_app):
        assert isinstance(
            default_app.state.runtime_bridge, RuntimeBusBridge
        )


def test_default_admin_avatar_seeding_and_custom_preserved(
    tmp_path: Path,
) -> None:
    asset_path = (
        Path(__file__).resolve().parents[2]
        / "chat_server"
        / "assets"
        / "default_admin_avatar.jpg"
    )
    assert asset_path.is_file()
    asset_bytes = asset_path.read_bytes()
    assert len(asset_bytes) > 0
    avatar_config = ServerConfig(
        data_dir=tmp_path / "avatar-data",
        jwt_secret="avatar-seed-test-secret-key-32-chars",
        admin_username="avatar-admin",
        admin_password="avatar-admin-pass",
    )
    application = create_app(avatar_config)
    with TestClient(application) as client:
        login = client.post(
            "/api/auth/login",
            json={
                "username": "avatar-admin",
                "password": "avatar-admin-pass",
            },
        )
        assert login.status_code == 200, login.text
        headers = {
            "Authorization": f"Bearer {login.json()['accessToken']}"
        }
        me = client.get("/api/me", headers=headers)
        assert me.status_code == 200
        user = me.json()["user"]
        assert user["avatarUrl"] is not None
        default_upload_id = user["avatarUrl"].rsplit("/", 1)[1]
        db = application.state.db
        admin_row = db.get_user_by_username("avatar-admin")
        assert admin_row is not None
        assert admin_row["avatar_upload_id"] == default_upload_id
        upload = db.get_upload(default_upload_id)
        assert upload is not None
        assert upload["kind"] == "image"
        assert upload["mime_type"] == "image/jpeg"
        assert upload["width"] == 512
        assert upload["height"] == 512
        assert upload["owner_type"] == "user"
        assert upload["owner_id"] == admin_row["id"]
        assert upload["filename"] == "default_admin_avatar.jpg"
        stored_file = db.uploads_dir / upload["storage_name"]
        assert stored_file.is_file()
        assert stored_file.read_bytes() == asset_bytes
        avatar_resp = client.get(user["avatarUrl"], headers=headers)
        assert avatar_resp.status_code == 200
        assert avatar_resp.content == asset_bytes

        custom_upload = client.post(
            "/api/uploads",
            headers={
                **headers,
                "Content-Type": "image/png",
            },
            params={"kind": "image", "filename": "custom.png"},
            content=_png(32, 24),
        )
        assert custom_upload.status_code == 201
        custom_id = custom_upload.json()["upload"]["id"]
        updated = client.put(
            "/api/me",
            headers=headers,
            json={"avatarUploadId": custom_id},
        )
        assert updated.status_code == 200
        assert (
            updated.json()["user"]["avatarUrl"]
            == f"/api/avatars/{custom_id}"
        )

    # Re-opening the database must not overwrite a custom admin avatar.
    restarted = create_app(avatar_config)
    with TestClient(restarted) as client:
        login = client.post(
            "/api/auth/login",
            json={
                "username": "avatar-admin",
                "password": "avatar-admin-pass",
            },
        )
        headers = {
            "Authorization": f"Bearer {login.json()['accessToken']}"
        }
        me = client.get("/api/me", headers=headers)
        assert me.status_code == 200
        assert me.json()["user"]["avatarUrl"] == (
            f"/api/avatars/{custom_id}"
        )
        admin_row = restarted.state.db.get_user_by_username("avatar-admin")
        assert admin_row is not None
        assert admin_row["avatar_upload_id"] == custom_id
