"""Reusable realtime delivery helpers shared by client and bot routes."""

from __future__ import annotations

from typing import Any

from .cards import build_card_view
from .db import ChatDatabase
from .serializers import (
    bot_profile,
    conversation_view,
    message_view,
    user_profile,
)
from .ws_hub import WebSocketHub


def conversation_member_ids(
    db: ChatDatabase, conv_id: str
) -> tuple[list[str], list[str]]:
    user_ids: list[str] = []
    bot_ids: list[str] = []
    for member in db.get_members(conv_id):
        if member["member_type"] == "user":
            if member["member_id"] not in user_ids:
                user_ids.append(member["member_id"])
        elif member["member_id"] not in bot_ids:
            bot_ids.append(member["member_id"])
    return user_ids, bot_ids


async def broadcast_message_created(
    db: ChatDatabase,
    hub: WebSocketHub,
    conv_id: str,
    message_row: dict[str, Any],
) -> None:
    user_ids, _ = conversation_member_ids(db, conv_id)
    conv = db.get_conversation(conv_id)
    if conv is not None and str(conv.get("kind") or "normal") == "world":
        for uid in user_ids:
            await hub.send_to_user(
                uid,
                {
                    "type": "message.created",
                    "message": message_view(
                        db,
                        hub,
                        message_row,
                        viewer_type="user",
                        viewer_id=uid,
                    ),
                },
            )
        return
    payload = {
        "type": "message.created",
        "message": message_view(db, hub, message_row),
    }
    await hub.broadcast_to_users(user_ids, payload)


async def notify_message_inbound(
    db: ChatDatabase,
    hub: WebSocketHub,
    coord: Any,
    conv: dict[str, Any],
    message_row: dict[str, Any],
) -> None:
    """Push message.inbound to bots in the conversation except the sender."""

    _, bot_ids = conversation_member_ids(db, conv["id"])
    sender_type = message_row["sender_type"]
    sender_id = message_row["sender_id"]
    recipients = [
        bot_id
        for bot_id in bot_ids
        if not (sender_type == "bot" and bot_id == sender_id)
    ]
    if not recipients:
        return
    settings = db.get_settings(conv["id"])
    autonomy_enabled = bool(settings["autonomy_enabled"])
    bots_since = coord.get_bots_since_last_user(conv["id"])
    mentioned = db.parse_mentioned_bot_ids(message_row)
    for bot_id in recipients:
        speakers = coord.get_in_flight_speakers(
            conv["id"], exclude_bot_id=bot_id
        )
        message_payload = message_view(
            db,
            hub,
            message_row,
            viewer_type="bot",
            viewer_id=bot_id,
        )
        conversation_payload = conversation_view(
            db,
            hub,
            conv,
            viewer_type="bot",
            viewer_id=bot_id,
        )
        frame = {
            "type": "message.inbound",
            "message": message_payload,
            "conversation": conversation_payload,
            "groupContext": {
                "wasMentioned": bot_id in mentioned,
                "autonomyEnabled": autonomy_enabled,
                "botsSinceLastUser": bots_since,
                "inFlightSpeakers": speakers,
            },
        }
        await hub.send_to_bot(bot_id, frame)


async def broadcast_message_deleted(
    db: ChatDatabase,
    hub: WebSocketHub,
    conv_id: str,
    message_id: str,
    deleted_at: int,
) -> None:
    user_ids, bot_ids = conversation_member_ids(db, conv_id)
    payload = {
        "type": "message.deleted",
        "conversationId": conv_id,
        "messageId": message_id,
        "deletedAt": deleted_at,
    }
    await hub.broadcast_to_users(user_ids, payload)
    bot_payload = {
        "type": "message.deleted",
        "conversationId": conv_id,
        "messageId": message_id,
    }
    for bot_id in bot_ids:
        await hub.send_to_bot(bot_id, bot_payload)


async def broadcast_conversation_updated(
    db: ChatDatabase,
    hub: WebSocketHub,
    conv_id: str,
    *,
    include_bots: bool = False,
) -> None:
    conv = db.get_conversation(conv_id)
    if conv is None:
        return
    user_ids, bot_ids = conversation_member_ids(db, conv_id)
    if str(conv.get("kind") or "normal") == "world":
        for uid in user_ids:
            await hub.send_to_user(
                uid,
                {
                    "type": "conversation.updated",
                    "conversation": conversation_view(
                        db,
                        hub,
                        conv,
                        viewer_type="user",
                        viewer_id=uid,
                    ),
                },
            )
        for bot_id in bot_ids:
            await hub.send_to_bot(
                bot_id,
                {
                    "type": "conversation.updated",
                    "conversation": conversation_view(
                        db,
                        hub,
                        conv,
                        viewer_type="bot",
                        viewer_id=bot_id,
                    ),
                },
            )
        return
    payload = {
        "type": "conversation.updated",
        "conversation": conversation_view(db, hub, conv),
    }
    await hub.broadcast_to_users(user_ids, payload)
    if include_bots:
        for bot_id in bot_ids:
            await hub.send_to_bot(bot_id, payload)


async def broadcast_typing_status(
    db: ChatDatabase,
    hub: WebSocketHub,
    conv_id: str,
    bot: dict[str, Any],
    is_typing: bool,
) -> None:
    user_ids, _ = conversation_member_ids(db, conv_id)
    payload = {
        "type": "typing.status",
        "conversationId": conv_id,
        "actorType": "bot",
        "actorId": bot["id"],
        "displayName": bot["display_name"],
        "isTyping": bool(is_typing),
    }
    await hub.broadcast_to_users(user_ids, payload)


async def broadcast_user_updated(
    hub: WebSocketHub, user_row: dict[str, Any]
) -> None:
    online = (
        hub.is_user_online(user_row["id"])
        if hasattr(hub, "is_user_online")
        else False
    )
    payload = {
        "type": "user.updated",
        "user": user_profile(user_row, online),
    }
    await hub.broadcast_to_all_users(payload)


async def broadcast_bot_updated(
    hub: WebSocketHub,
    bot_row: dict[str, Any],
    *,
    status_source: str | None = None,
) -> None:
    online = (
        hub.is_bot_online(bot_row["id"])
        if hasattr(hub, "is_bot_online")
        else False
    )
    payload: dict[str, Any] = {
        "type": "bot.updated",
        "bot": bot_profile(bot_row, online),
    }
    if status_source is not None:
        payload["statusSource"] = status_source
    await hub.broadcast_to_all_users(payload)
    await hub.send_to_bot(bot_row["id"], payload)


async def broadcast_card_updated(
    db: ChatDatabase,
    hub: WebSocketHub,
    message_row: dict[str, Any],
    card_data: dict[str, Any],
    actor: dict[str, Any],
    updated_at: int,
) -> None:
    conv_id = str(message_row["conversation_id"])
    message_id = str(message_row["id"])
    user_ids, bot_ids = conversation_member_ids(db, conv_id)
    actions = db.get_card_actions(message_id)

    def payload_for(
        viewer_type: str, viewer_id: str
    ) -> dict[str, Any]:
        return {
            "type": "message.card.updated",
            "conversationId": conv_id,
            "messageId": message_id,
            "actor": actor,
            "card": build_card_view(
                card_data, actions, viewer_type, viewer_id
            ),
            "updatedAt": int(updated_at),
        }

    for user_id in user_ids:
        await hub.send_to_user(
            user_id, payload_for("user", user_id)
        )
    for bot_id in bot_ids:
        await hub.send_to_bot(
            bot_id, payload_for("bot", bot_id)
        )
