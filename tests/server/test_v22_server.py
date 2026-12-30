from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient


def _recv_type(ws: Any, event_type: str, attempts: int = 40) -> dict[str, Any]:
    for _ in range(attempts):
        event = ws.receive_json()
        if event.get("type") == event_type:
            return event
    raise AssertionError(f"did not receive {event_type}")


def test_bot_signature_update_broadcast_truncation_and_seed_protection(
    client: TestClient,
    admin_headers: dict[str, str],
    make_user: Any,
    make_bot: Any,
) -> None:
    owner = make_user("signature-owner")
    bot = make_bot("signature-bot", "签签", "初始签名")
    bot_id = bot["bot"]["id"]
    account_id = bot["bot"]["accountId"]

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

        missing = client.put(
            "/internal/bots/signature",
            headers=bot["headers"],
            json={},
        )
        assert missing.status_code == 400
        empty = client.put(
            "/internal/bots/signature",
            headers=bot["headers"],
            json={"signature": "   "},
        )
        assert empty.status_code == 400

        updated = client.put(
            "/internal/bots/signature",
            headers=bot["headers"],
            json={"signature": "  今天也在认真生活  "},
        )
        assert updated.status_code == 200, updated.text
        body = updated.json()["bot"]
        assert body["bio"] == "今天也在认真生活"
        assert body["bioSource"] == "bot"
        assert body["profileSource"] == "config"
        client_event = _recv_type(client_ws, "bot.updated")
        bot_event = _recv_type(bot_ws, "bot.updated")
        assert client_event["bot"]["bio"] == "今天也在认真生活"
        assert client_event["bot"]["bioSource"] == "bot"
        assert bot_event["bot"]["bio"] == "今天也在认真生活"
        assert bot_event["bot"]["bioSource"] == "bot"

        # Alias field "bio" works and >120 chars is deterministically truncated.
        long_signature = "签" * 135
        truncated = client.put(
            "/internal/bots/signature",
            headers=bot["headers"],
            json={"bio": long_signature},
        )
        assert truncated.status_code == 200, truncated.text
        truncated_body = truncated.json()["bot"]
        assert len(truncated_body["bio"]) == 120
        assert truncated_body["bio"] == "签" * 120
        assert truncated_body["bioSource"] == "bot"
        _recv_type(client_ws, "bot.updated")
        _recv_type(bot_ws, "bot.updated")

        # bots.yaml seed may still update displayName (config source), but
        # must never overwrite the Bot-written signature.
        seeded = client.put(
            "/internal/bots/profile",
            headers=bot["headers"],
            json={
                "displayName": "配置新名",
                "bio": "配置覆盖签名",
                "syncMode": "seed",
            },
        )
        assert seeded.status_code == 200, seeded.text
        seeded_bot = seeded.json()["bot"]
        assert seeded_bot["displayName"] == "配置新名"
        assert seeded_bot["bio"] == "签" * 120
        assert seeded_bot["bioSource"] == "bot"
        _recv_type(client_ws, "bot.updated")
        _recv_type(bot_ws, "bot.updated")

        # Admin bio edit sets bio_source=admin and is also seed-protected.
        admin_edit = client.patch(
            f"/api/admin/bots/{bot_id}",
            headers=admin_headers,
            json={"bio": "管理员签名"},
        )
        assert admin_edit.status_code == 200, admin_edit.text
        assert admin_edit.json()["bot"]["bio"] == "管理员签名"
        assert admin_edit.json()["bot"]["bioSource"] == "admin"
        _recv_type(client_ws, "bot.updated")
        _recv_type(bot_ws, "bot.updated")

        seeded_after_admin = client.put(
            "/internal/bots/profile",
            headers=bot["headers"],
            json={
                "displayName": "配置覆盖名",
                "bio": "配置覆盖签名2",
                "syncMode": "seed",
            },
        )
        assert seeded_after_admin.status_code == 200, seeded_after_admin.text
        seeded_after_bot = seeded_after_admin.json()["bot"]
        assert seeded_after_bot["displayName"] == "配置新名"
        assert seeded_after_bot["bio"] == "管理员签名"
        assert seeded_after_bot["bioSource"] == "admin"
        assert seeded_after_bot["profileSource"] == "admin"
