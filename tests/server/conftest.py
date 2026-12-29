from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from chat_server.app import create_app
from chat_server.config import ServerConfig


@pytest.fixture()
def config(tmp_path: Any) -> ServerConfig:
    return ServerConfig(
        data_dir=tmp_path / "data",
        jwt_secret="unit-test-secret-key-at-least-32-chars-long",
        admin_username="admin",
        admin_password="admin-password",
        max_upload_bytes=1024 * 1024,
        emergency_max_bot_streak=15,
        feed_bot_post_hourly_limit=6,
    )


@pytest.fixture()
def app(config: ServerConfig) -> Iterator[Any]:
    application = create_app(config)
    yield application
    application.state.db.close()


@pytest.fixture()
def client(app: Any) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


def login(client: TestClient, username: str, password: str) -> str:
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.text
    return str(response.json()["accessToken"])


def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def admin_headers(client: TestClient, config: ServerConfig) -> dict[str, str]:
    return auth_headers(login(client, config.admin_username, config.admin_password))


@pytest.fixture()
def make_user(
    client: TestClient, admin_headers: dict[str, str]
) -> Callable[..., dict[str, Any]]:
    def _make(
        username: str,
        password: str = "user-password",
        display_name: str | None = None,
    ) -> dict[str, Any]:
        response = client.post(
            "/api/admin/users",
            headers=admin_headers,
            json={
                "username": username,
                "displayName": display_name or username.title(),
                "password": password,
            },
        )
        assert response.status_code == 201, response.text
        user = response.json()["user"]
        token = login(client, username, password)
        return {"user": user, "token": token, "headers": auth_headers(token)}

    return _make


@pytest.fixture()
def make_bot(
    client: TestClient, admin_headers: dict[str, str]
) -> Callable[..., dict[str, Any]]:
    def _make(
        account_id: str, display_name: str = "测试Bot", bio: str = ""
    ) -> dict[str, Any]:
        response = client.post(
            "/api/admin/bots",
            headers=admin_headers,
            json={
                "accountId": account_id,
                "displayName": display_name,
                "bio": bio,
            },
        )
        assert response.status_code == 201, response.text
        bot = response.json()["bot"]
        token = response.json()["token"]
        return {
            "bot": bot,
            "token": token,
            "headers": {
                "X-Bot-Account": account_id,
                "Authorization": f"Bearer {token}",
            },
        }

    return _make


def create_group(
    client: TestClient,
    owner_headers: dict[str, str],
    title: str,
    *,
    user_ids: list[str] | None = None,
    bot_ids: list[str] | None = None,
) -> dict[str, Any]:
    response = client.post(
        "/api/conversations",
        headers=owner_headers,
        json={
            "type": "group",
            "title": title,
            "userIds": user_ids or [],
            "botIds": bot_ids or [],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["conversation"]
