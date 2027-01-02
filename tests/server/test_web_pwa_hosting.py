from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from chat_server.app import create_app
from chat_server.config import ServerConfig


def _make_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "web_dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "cat-emojis").mkdir(parents=True)
    (dist / "icons").mkdir(parents=True)
    (dist / "index.html").write_text(
        "<!doctype html><html><body>CatChat SPA Shell</body></html>",
        encoding="utf-8",
    )
    (dist / "assets" / "app-abc123.js").write_text(
        "console.log('shell');", encoding="utf-8"
    )
    (dist / "cat-emojis" / "cat_emoji_gm_01_cute.webp").write_bytes(
        b"RIFF\x00\x00\x00\x00WEBP"
    )
    (dist / "icons" / "icon-192.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (dist / "manifest.webmanifest").write_text(
        '{"name":"CatChat"}', encoding="utf-8"
    )
    (dist / "sw.js").write_text(
        "self.addEventListener('fetch', () => {});", encoding="utf-8"
    )
    (tmp_path / "secret.txt").write_text("TOP-SECRET", encoding="utf-8")
    return dist


@pytest.fixture()
def hosted_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Any:
    dist = _make_dist(tmp_path)
    monkeypatch.setenv("CATCHAT_WEB_DIST_DIR", str(dist))
    config = ServerConfig(
        data_dir=tmp_path / "data",
        jwt_secret="web-pwa-hosting-test-secret-at-least-32",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=False,
    )
    app = create_app(config)
    with TestClient(app) as client:
        yield client


def test_spa_index_manifest_service_worker_and_cache_headers(
    hosted_client: TestClient,
) -> None:
    root = hosted_client.get("/")
    assert root.status_code == 200
    assert "CatChat SPA Shell" in root.text
    assert root.headers.get("cache-control") == "no-cache"
    assert root.headers.get("content-type", "").startswith("text/html")

    spa = hosted_client.get("/chats/abc-123")
    assert spa.status_code == 200
    assert "CatChat SPA Shell" in spa.text
    assert spa.headers.get("cache-control") == "no-cache"

    manifest = hosted_client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.json()["name"] == "CatChat"
    assert manifest.headers.get("cache-control") == "no-cache"
    assert "application/manifest+json" in manifest.headers.get(
        "content-type", ""
    )

    sw = hosted_client.get("/sw.js")
    assert sw.status_code == 200
    assert "addEventListener" in sw.text
    assert sw.headers.get("cache-control") == "no-cache"
    assert "javascript" in sw.headers.get("content-type", "")

    asset = hosted_client.get("/assets/app-abc123.js")
    assert asset.status_code == 200
    assert "console.log" in asset.text
    assert (
        asset.headers.get("cache-control")
        == "public, max-age=31536000, immutable"
    )

    emoji = hosted_client.get("/cat-emojis/cat_emoji_gm_01_cute.webp")
    assert emoji.status_code == 200
    assert emoji.content.startswith(b"RIFF")
    assert "image/webp" in emoji.headers.get("content-type", "")
    assert emoji.headers.get("cache-control") == "public, max-age=2592000"

    icon = hosted_client.get("/icons/icon-192.png")
    assert icon.status_code == 200
    assert icon.content.startswith(b"\x89PNG")
    assert icon.headers.get("cache-control") == "public, max-age=2592000"


def test_reserved_api_internal_ws_health_are_never_swallowed_by_spa(
    hosted_client: TestClient,
) -> None:
    for path in (
        "/api/not-found",
        "/internal/not-found",
        "/ws/not-a-socket",
        "/health/not-found",
    ):
        response = hosted_client.get(path)
        assert response.status_code == 404, path
        body = response.json()
        assert body["error"]["code"] == "NOT_FOUND", path
        assert response.headers.get("content-type", "").startswith(
            "application/json"
        )
    health = hosted_client.get("/health")
    assert health.status_code == 200
    assert health.json()["ok"] is True


def test_static_path_traversal_is_rejected(
    hosted_client: TestClient,
) -> None:
    for path in (
        "/assets/%2e%2e/%2e%2e/secret.txt",
        "/assets/..%2F..%2Fsecret.txt",
        "/icons/%2e%2e%2F%2e%2e%2Fsecret.txt",
        "/..%2Fsecret.txt",
        "/cat-emojis/%2e%2e%2F%2e%2e%2Fsecret.txt",
    ):
        response = hosted_client.get(path)
        assert response.status_code == 404, path
        assert "TOP-SECRET" not in response.text
    missing_asset = hosted_client.get("/assets/does-not-exist.js")
    assert missing_asset.status_code == 404
    assert missing_asset.json()["error"]["code"] == "NOT_FOUND"


def test_missing_web_dist_silently_skips_without_breaking_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        "CATCHAT_WEB_DIST_DIR", str(tmp_path / "does-not-exist")
    )
    config = ServerConfig(
        data_dir=tmp_path / "data",
        jwt_secret="web-pwa-hosting-test-secret-at-least-32",
        admin_username="admin",
        admin_password="admin-password",
        world_state_enabled=False,
    )
    app = create_app(config)
    with TestClient(app) as client:
        root = client.get("/")
        assert root.status_code == 404
        assert root.json()["error"]["code"] == "NOT_FOUND"
        health = client.get("/health")
        assert health.status_code == 200, health.text
        assert health.json()["ok"] is True
