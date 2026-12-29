from __future__ import annotations

from typing import Any


def _recv_type(ws: Any, event_type: str, attempts: int = 40) -> dict[str, Any]:
    for _ in range(attempts):
        event = ws.receive_json()
        if event.get("type") == event_type:
            return event
    raise AssertionError(f"did not receive {event_type}")


def test_upload_rejects_zero_byte_files(client: Any, make_user: Any) -> None:
    user = make_user("r3-upload-user")

    raw_empty = client.post(
        "/api/uploads",
        headers={**user["headers"], "Content-Type": "image/png"},
        params={"kind": "image", "filename": "empty.png"},
        content=b"",
    )
    assert raw_empty.status_code == 400
    assert raw_empty.json()["error"]["code"] == "VALIDATION_ERROR"
    assert raw_empty.json()["error"]["message"] == "上传文件内容不能为空"

    multipart_empty = client.post(
        "/api/uploads",
        headers=user["headers"],
        params={"kind": "file", "filename": "empty.txt"},
        files={"file": ("empty.txt", b"", "text/plain")},
    )
    assert multipart_empty.status_code == 400
    assert multipart_empty.json()["error"]["code"] == "VALIDATION_ERROR"
    assert multipart_empty.json()["error"]["message"] == "上传文件内容不能为空"

    # Non-empty upload still succeeds.
    ok = client.post(
        "/api/uploads",
        headers={**user["headers"], "Content-Type": "image/png"},
        params={"kind": "image", "filename": "ok.png"},
        content=b"\x89PNG-data",
    )
    assert ok.status_code == 201
    assert ok.json()["upload"]["sizeBytes"] == len(b"\x89PNG-data")


def test_new_conversation_broadcasts_conversation_updated(
    client: Any, make_user: Any, make_bot: Any
) -> None:
    owner = make_user("r3-conv-owner")
    member = make_user("r3-conv-member")
    bot = make_bot("r3-conv-bot", "小禾")

    with client.websocket_connect("/ws/client") as ws:
        ws.send_json({"type": "auth", "token": member["token"]})
        assert ws.receive_json()["type"] == "auth.ok"

        group_resp = client.post(
            "/api/conversations",
            headers=owner["headers"],
            json={
                "type": "group",
                "title": "实时新群",
                "userIds": [member["user"]["id"]],
                "botIds": [bot["bot"]["id"]],
            },
        )
        assert group_resp.status_code == 201
        group = group_resp.json()["conversation"]
        group_event = _recv_type(ws, "conversation.updated")
        assert group_event["conversation"]["id"] == group["id"]
        assert group_event["conversation"]["type"] == "group"
        assert group_event["conversation"]["title"] == "实时新群"
        member_ids = {
            item["profile"]["id"]
            for item in group_event["conversation"]["members"]
        }
        assert member["user"]["id"] in member_ids

        direct_resp = client.post(
            "/api/conversations",
            headers=owner["headers"],
            json={"type": "direct", "userIds": [member["user"]["id"]]},
        )
        assert direct_resp.status_code == 201
        direct = direct_resp.json()["conversation"]
        direct_event = _recv_type(ws, "conversation.updated")
        assert direct_event["conversation"]["id"] == direct["id"]
        assert direct_event["conversation"]["type"] == "direct"

        # Reusing the existing direct conversation returns 200 and must not
        # re-broadcast a new conversation creation event.
        reused = client.post(
            "/api/conversations",
            headers=owner["headers"],
            json={"type": "direct", "userIds": [member["user"]["id"]]},
        )
        assert reused.status_code == 200
        assert reused.json()["conversation"]["id"] == direct["id"]
