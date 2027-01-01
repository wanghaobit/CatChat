"""Database row -> public camelCase JSON view helpers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .cards import build_card_view


def avatar_url(upload_id: str | None) -> str | None:
    if not upload_id:
        return None
    return f"/api/avatars/{upload_id}"


def user_profile(user: Mapping[str, Any], online: bool = False) -> dict[str, Any]:
    return {
        "id": user["id"],
        "type": "user",
        "username": user["username"],
        "displayName": user["display_name"],
        "bio": user.get("bio") or "",
        "role": user["role"],
        "online": bool(online),
        "avatarUrl": avatar_url(user.get("avatar_upload_id")),
        "timezone": user.get("timezone") or "",
    }


def bot_profile(bot: Mapping[str, Any], online: bool = False) -> dict[str, Any]:
    return {
        "id": bot["id"],
        "type": "bot",
        "accountId": bot["account_id"],
        "displayName": bot["display_name"],
        "bio": bot.get("bio") or "",
        "enabled": bool(bot["enabled"]),
        "online": bool(online),
        "avatarUrl": avatar_url(bot.get("avatar_upload_id")),
        "profileSource": bot.get("profile_source") or "config",
        "bioSource": bot.get("bio_source") or "config",
        "statusEmoji": bot.get("status_emoji") or "",
        "statusText": bot.get("status_text") or "",
        "statusUpdatedAt": (
            int(bot["status_updated_at"])
            if bot.get("status_updated_at") is not None
            else None
        ),
    }


def actor_ref_user(
    user: Mapping[str, Any], online: bool = False
) -> dict[str, Any]:
    return {
        "id": user["id"],
        "type": "user",
        "displayName": user["display_name"],
        "avatarUrl": avatar_url(user.get("avatar_upload_id")),
        "online": bool(online),
        "bio": user.get("bio") or "",
    }


def actor_ref_bot(bot: Mapping[str, Any], online: bool = False) -> dict[str, Any]:
    return {
        "id": bot["id"],
        "type": "bot",
        "displayName": bot["display_name"],
        "avatarUrl": avatar_url(bot.get("avatar_upload_id")),
        "online": bool(online),
        "bio": bot.get("bio") or "",
        "statusEmoji": bot.get("status_emoji") or "",
        "statusText": bot.get("status_text") or "",
        "statusUpdatedAt": (
            int(bot["status_updated_at"])
            if bot.get("status_updated_at") is not None
            else None
        ),
    }


def actor_ref(
    db: Any,
    hub: Any,
    actor_type: str,
    actor_id: str,
) -> dict[str, Any]:
    if actor_type == "user":
        user = db.get_user(actor_id)
        if user is not None:
            online = (
                hub.is_user_online(user["id"]) if hub is not None else False
            )
            return actor_ref_user(user, online)
    elif actor_type == "bot":
        bot = db.get_bot(actor_id)
        if bot is not None:
            online = hub.is_bot_online(bot["id"]) if hub is not None else False
            return actor_ref_bot(bot, online)
    return {
        "id": actor_id,
        "type": actor_type,
        "displayName": actor_id,
        "avatarUrl": None,
        "online": False,
        "bio": "",
    }


def attachment_view(upload: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": upload["id"],
        "kind": upload["kind"],
        "filename": upload["filename"],
        "mimeType": upload["mime_type"],
        "sizeBytes": int(upload["size_bytes"]),
        "width": upload.get("width"),
        "height": upload.get("height"),
        "url": f"/api/media/{upload['id']}",
    }


def message_view(
    db: Any,
    hub: Any,
    row: Mapping[str, Any],
    *,
    viewer_type: str | None = None,
    viewer_id: str | None = None,
) -> dict[str, Any]:
    deleted = row.get("deleted_at") is not None
    sender = actor_ref(db, hub, row["sender_type"], row["sender_id"])
    upload = None
    if not deleted and row.get("upload_id"):
        upload_row = db.get_upload(row["upload_id"])
        if upload_row is not None:
            upload = attachment_view(upload_row)
    mentioned = db.parse_mentioned_bot_ids(row)
    reply_to_id = row.get("reply_to_id")
    reply_preview = None
    if reply_to_id:
        reply_target = db.get_message(str(reply_to_id))
        visible_reply = (
            reply_target is not None
            and reply_target.get("conversation_id")
            == row.get("conversation_id")
        )
        if visible_reply and reply_target is not None:
            try:
                visible_reply = db.is_message_visible_to_viewer(
                    str(row["conversation_id"]),
                    str(reply_target["id"]),
                    viewer_type,
                    viewer_id,
                )
            except Exception:  # noqa: BLE001 - conservative visibility
                visible_reply = False
        if visible_reply and reply_target is not None:
            reply_deleted = reply_target.get("deleted_at") is not None
            reply_preview = {
                "id": reply_target["id"],
                "senderType": reply_target["sender_type"],
                "senderId": reply_target["sender_id"],
                "text": None
                if reply_deleted
                else reply_target.get("text"),
                "deleted": reply_deleted,
            }
        else:
            reply_to_id = None
    view: dict[str, Any] = {
        "id": row["id"],
        "conversationId": row["conversation_id"],
        "senderType": row["sender_type"],
        "sender": sender,
        "type": row["message_type"],
        "text": None if deleted else row.get("text"),
        "attachment": upload,
        "replyToId": reply_to_id,
        "replyTo": reply_preview,
        "mentionedBotIds": mentioned,
        "clientNonce": row.get("client_nonce"),
        "deleted": deleted,
        "deletedAt": row.get("deleted_at"),
        "createdAt": int(row["created_at"]),
    }
    if row["message_type"] == "card":
        card_view = None
        card_json = row.get("card_json")
        if not deleted and card_json:
            try:
                actions = (
                    db.get_card_actions(row["id"])
                    if hasattr(db, "get_card_actions")
                    else []
                )
                card_view = build_card_view(
                    card_json, actions, viewer_type, viewer_id
                )
            except (TypeError, ValueError):
                card_view = None
        view["card"] = card_view
    return view


def conversation_view(
    db: Any,
    hub: Any,
    conv: Mapping[str, Any],
    *,
    viewer_type: str | None = None,
    viewer_id: str | None = None,
) -> dict[str, Any]:
    settings = db.get_settings(conv["id"])
    members: list[dict[str, Any]] = []
    for membership in db.get_members(conv["id"]):
        member_type = membership["member_type"]
        member_id = membership["member_id"]
        if member_type == "user":
            profile_row = db.get_user(member_id)
            online = (
                hub.is_user_online(member_id) if hub is not None else False
            )
            profile = (
                user_profile(profile_row, online)
                if profile_row is not None
                else None
            )
        else:
            profile_row = db.get_bot(member_id)
            online = (
                hub.is_bot_online(member_id) if hub is not None else False
            )
            profile = (
                bot_profile(profile_row, online)
                if profile_row is not None
                else None
            )
        if profile is None:
            continue
        members.append(
            {
                "type": member_type,
                "role": membership["member_role"],
                "profile": profile,
            }
        )
    last = db.get_latest_message(
        conv["id"], viewer_type, viewer_id
    )
    return {
        "id": conv["id"],
        "type": conv["type"],
        "kind": str(conv.get("kind") or "normal"),
        "title": conv.get("title"),
        "worldPlaceId": conv.get("world_place_id"),
        "archivedAt": conv.get("archived_at"),
        "closingAt": conv.get("closing_at"),
        "closingReason": conv.get("closing_reason"),
        "avatarUrl": avatar_url(conv.get("avatar_upload_id")),
        "createdAt": int(conv["created_at"]),
        "updatedAt": int(conv["updated_at"]),
        "settings": {
            "autonomyEnabled": bool(settings["autonomy_enabled"]),
            "emergencyMaxBotStreak": int(
                settings["emergency_max_bot_streak"]
            ),
        },
        "members": members,
        "lastMessage": (
            message_view(
                db,
                hub,
                last,
                viewer_type=viewer_type,
                viewer_id=viewer_id,
            )
            if last is not None
            else None
        ),
    }


def feed_post_view(
    db: Any,
    hub: Any,
    post: Mapping[str, Any],
    *,
    viewer_type: str | None = None,
    viewer_id: str | None = None,
) -> dict[str, Any]:
    upload_ids = db.parse_json_list(post.get("upload_ids"))
    attachments: list[dict[str, Any]] = []
    for upload_id in upload_ids:
        upload = db.get_upload(str(upload_id))
        if upload is not None:
            attachments.append(attachment_view(upload))
    tags = [str(tag) for tag in db.parse_json_list(post.get("tags"))]
    mentioned_bots = [
        str(item)
        for item in db.parse_json_list(post.get("mentioned_bot_ids_json"))
    ]
    mentioned_users = [
        str(item)
        for item in db.parse_json_list(post.get("mentioned_user_ids_json"))
    ]
    liked_by_me = False
    if viewer_type and viewer_id:
        liked_by_me = db.is_feed_liked(
            post["id"], viewer_type, viewer_id
        )
    return {
        "id": post["id"],
        "authorType": post["author_type"],
        "author": actor_ref(db, hub, post["author_type"], post["author_id"]),
        "content": post["content"],
        "tags": tags,
        "attachments": attachments,
        "mentionedBotIds": mentioned_bots,
        "mentionedUserIds": mentioned_users,
        "likeCount": int(post["like_count"]),
        "likedByMe": bool(liked_by_me),
        "replyCount": int(post["reply_count"]),
        "lastReplyAt": post.get("last_reply_at"),
        "createdAt": int(post["created_at"]),
    }


def feed_reply_view(
    db: Any, hub: Any, reply: Mapping[str, Any]
) -> dict[str, Any]:
    upload_ids = db.parse_json_list(reply.get("upload_ids"))
    attachments: list[dict[str, Any]] = []
    for upload_id in upload_ids:
        upload = db.get_upload(str(upload_id))
        if upload is not None:
            attachments.append(attachment_view(upload))
    mentioned_bots = [
        str(item)
        for item in db.parse_json_list(reply.get("mentioned_bot_ids_json"))
    ]
    mentioned_users = [
        str(item)
        for item in db.parse_json_list(reply.get("mentioned_user_ids_json"))
    ]
    return {
        "id": reply["id"],
        "postId": reply["post_id"],
        "authorType": reply["author_type"],
        "author": actor_ref(
            db, hub, reply["author_type"], reply["author_id"]
        ),
        "parentReplyId": reply.get("parent_reply_id"),
        "content": reply["content"],
        "attachments": attachments,
        "mentionedBotIds": mentioned_bots,
        "mentionedUserIds": mentioned_users,
        "createdAt": int(reply["created_at"]),
    }


def feed_notification_view(
    db: Any, hub: Any, row: Mapping[str, Any]
) -> dict[str, Any]:
    del hub
    actor_type = row["actor_type"]
    actor_id = row["actor_id"]
    actor_name = actor_id
    avatar_id: str | None = None
    if actor_type == "user":
        actor_row = db.get_user(actor_id)
        if actor_row is not None:
            actor_name = actor_row.get("display_name") or actor_id
            avatar_id = actor_row.get("avatar_upload_id")
    elif actor_type == "bot":
        actor_row = db.get_bot(actor_id)
        if actor_row is not None:
            actor_name = actor_row.get("display_name") or actor_id
            avatar_id = actor_row.get("avatar_upload_id")
    return {
        "id": row["id"],
        "kind": row["kind"],
        "actor": {
            "type": actor_type,
            "id": actor_id,
            "displayName": actor_name,
            "avatarUrl": avatar_url(avatar_id),
        },
        "postId": row["post_id"],
        "replyId": row.get("reply_id"),
        "preview": row.get("preview") or "",
        "read": row.get("read_at") is not None,
        "readAt": row.get("read_at"),
        "createdAt": int(row["created_at"]),
    }


def in_flight_speaker_view(speaker: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "botId": speaker.get("bot_id") or speaker.get("botId"),
        "displayName": speaker.get("display_name")
        or speaker.get("displayName")
        or "",
        "since": int(speaker["since"]),
    }
