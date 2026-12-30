# ruff: noqa: B008
"""Single public feed REST API (Weibo/X/QZone style timeline)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from fastapi import APIRouter, Depends, Query

from .db import ChatDatabase
from .deps import get_current_user, get_db, get_hub
from .errors import forbidden, not_found, validation_error
from .schemas import (
    CreateFeedPostRequest,
    CreateFeedReplyRequest,
    MarkNotificationsReadRequest,
)
from .serializers import (
    feed_notification_view,
    feed_post_view,
    feed_reply_view,
)
from .ws_hub import WebSocketHub

router = APIRouter()

_FEED_MENTION_RE = re.compile(
    r"@([^\s@，,。.!！?？:：;；()（）\[\]【】\"'<>]+)"
)


def _notification_preview(text: Any, fallback: str = "") -> str:
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        cleaned = fallback
    return cleaned[:120]


def resolve_feed_mentions(
    db: ChatDatabase,
    content: str,
    mentioned_bot_ids: Iterable[str] | None = None,
    mentioned_user_ids: Iterable[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Merge explicit mention IDs with @displayName matches, ignoring invalid."""

    bot_ids: list[str] = []
    user_ids: list[str] = []

    def add_bot(bot_id: str) -> None:
        if bot_id and bot_id not in bot_ids:
            bot_ids.append(bot_id)

    def add_user(user_id: str) -> None:
        if user_id and user_id not in user_ids:
            user_ids.append(user_id)

    for raw in mentioned_bot_ids or []:
        value = str(raw or "").strip()
        if not value:
            continue
        bot = db.get_bot(value) or db.get_bot_by_account(value)
        if bot is not None:
            add_bot(str(bot["id"]))
    for raw in mentioned_user_ids or []:
        value = str(raw or "").strip()
        if not value:
            continue
        user = db.get_user(value)
        if user is not None:
            add_user(str(user["id"]))

    text = str(content or "")
    if text:
        bot_names = {
            str(bot.get("display_name") or "").strip().casefold(): bot
            for bot in db.list_bots()
            if str(bot.get("display_name") or "").strip()
        }
        user_names = {
            str(user.get("display_name") or "").strip().casefold(): user
            for user in db.list_users()
            if str(user.get("display_name") or "").strip()
        }
        for token in _FEED_MENTION_RE.findall(text):
            name = token.strip().casefold()
            if not name:
                continue
            bot = bot_names.get(name)
            if bot is not None:
                add_bot(str(bot["id"]))
            user = user_names.get(name)
            if user is not None:
                add_user(str(user["id"]))
    return bot_ids, user_ids


def _mentioned_bot_ids(row: Mapping[str, Any]) -> list[str]:
    return [
        str(item)
        for item in ChatDatabase.parse_json_list(
            row.get("mentioned_bot_ids_json")
        )
    ]


def _mentioned_user_ids(row: Mapping[str, Any]) -> list[str]:
    return [
        str(item)
        for item in ChatDatabase.parse_json_list(
            row.get("mentioned_user_ids_json")
        )
    ]


async def _create_notification_and_push(
    db: ChatDatabase,
    hub: WebSocketHub,
    *,
    recipient_user_id: str,
    actor_type: str,
    actor_id: str,
    kind: str,
    post_id: str,
    reply_id: str | None = None,
    preview: str = "",
    dedupe: bool = False,
) -> None:
    if not recipient_user_id:
        return
    if actor_type == "user" and recipient_user_id == actor_id:
        return
    if db.get_user(recipient_user_id) is None:
        return
    notification = await db.write_transaction(
        db.create_feed_notification,
        recipient_user_id,
        actor_type,
        actor_id,
        kind,
        post_id,
        reply_id=reply_id,
        preview=preview,
        dedupe=dedupe,
    )
    if notification is None:
        return
    unread_count = db.count_unread_feed_notifications(recipient_user_id)
    await hub.send_to_user(
        recipient_user_id,
        {
            "type": "feed.notification.created",
            "notification": feed_notification_view(db, hub, notification),
            "unreadCount": unread_count,
        },
    )


async def notify_feed_post_mentions(
    db: ChatDatabase,
    hub: WebSocketHub,
    post_row: Mapping[str, Any],
    mentioned_user_ids: Iterable[str],
) -> None:
    actor_type = str(post_row["author_type"])
    actor_id = str(post_row["author_id"])
    preview = _notification_preview(post_row.get("content"), "[动态]")
    for user_id in _unique(str(uid) for uid in mentioned_user_ids):
        await _create_notification_and_push(
            db,
            hub,
            recipient_user_id=user_id,
            actor_type=actor_type,
            actor_id=actor_id,
            kind="mention",
            post_id=str(post_row["id"]),
            preview=preview,
        )


async def notify_feed_like_created(
    db: ChatDatabase,
    hub: WebSocketHub,
    post_row: Mapping[str, Any],
    *,
    actor_type: str,
    actor_id: str,
) -> None:
    if post_row["author_type"] != "user":
        return
    recipient = str(post_row["author_id"])
    preview = _notification_preview(post_row.get("content"), "[动态]")
    await _create_notification_and_push(
        db,
        hub,
        recipient_user_id=recipient,
        actor_type=actor_type,
        actor_id=actor_id,
        kind="like",
        post_id=str(post_row["id"]),
        preview=preview,
        dedupe=True,
    )


async def notify_feed_reply_created(
    db: ChatDatabase,
    hub: WebSocketHub,
    post_row: Mapping[str, Any],
    reply_row: Mapping[str, Any],
    parent_reply: Mapping[str, Any] | None,
    mentioned_user_ids: Iterable[str],
) -> None:
    actor_type = str(reply_row["author_type"])
    actor_id = str(reply_row["author_id"])
    preview = _notification_preview(reply_row.get("content"), "[评论]")
    recipients: list[str] = []

    def add_reply_recipient(user_id: str) -> None:
        if user_id and user_id not in recipients:
            recipients.append(user_id)

    if post_row["author_type"] == "user":
        add_reply_recipient(str(post_row["author_id"]))
    if (
        parent_reply is not None
        and parent_reply["author_type"] == "user"
    ):
        add_reply_recipient(str(parent_reply["author_id"]))
    for user_id in recipients:
        await _create_notification_and_push(
            db,
            hub,
            recipient_user_id=user_id,
            actor_type=actor_type,
            actor_id=actor_id,
            kind="reply",
            post_id=str(post_row["id"]),
            reply_id=str(reply_row["id"]),
            preview=preview,
        )
    for user_id in _unique(str(uid) for uid in mentioned_user_ids):
        await _create_notification_and_push(
            db,
            hub,
            recipient_user_id=user_id,
            actor_type=actor_type,
            actor_id=actor_id,
            kind="mention",
            post_id=str(post_row["id"]),
            reply_id=str(reply_row["id"]),
            preview=preview,
        )


async def _broadcast_feed_payload_to_bots(
    hub: WebSocketHub,
    payload: Mapping[str, Any],
    mentioned_bot_ids: Iterable[str],
    *,
    exclude_bot_id: str | None,
) -> None:
    mentioned = {str(item) for item in mentioned_bot_ids}
    online_ids = getattr(hub, "online_bot_ids", None)
    if callable(online_ids) and hasattr(hub, "send_to_bot"):
        for bot_id in sorted(online_ids()):
            if exclude_bot_id and bot_id == exclude_bot_id:
                continue
            frame = dict(payload)
            frame["wasMentioned"] = bot_id in mentioned
            await hub.send_to_bot(bot_id, frame)
        return
    await hub.broadcast_to_bots(
        dict(payload), exclude_bot_id=exclude_bot_id
    )


def _unique(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _get_post_or_404(db: ChatDatabase, post_id: str) -> dict[str, Any]:
    post = db.get_feed_post(post_id)
    if post is None:
        raise not_found("动态不存在")
    return post


def validate_feed_uploads(
    db: ChatDatabase,
    upload_ids: Iterable[str],
    *,
    owner_type: str,
    owner_id: str,
) -> list[str]:
    normalized = _unique(upload_ids)
    if len(normalized) > 9:
        raise validation_error("单条动态最多附带 9 张图片")
    for upload_id in normalized:
        upload = db.get_upload(upload_id)
        if upload is None:
            raise not_found("附件不存在")
        if upload["owner_type"] != owner_type or upload["owner_id"] != owner_id:
            raise forbidden("无权使用该附件")
        if upload["kind"] != "image":
            raise validation_error("动态附件仅支持图片")
    return normalized


# ---------------------------------------------------------------------------
# Realtime feed broadcasts (also reused by the Bot Gateway)
# ---------------------------------------------------------------------------
async def broadcast_feed_post_created(
    db: ChatDatabase,
    hub: WebSocketHub,
    post_row: dict[str, Any],
) -> None:
    payload = {
        "type": "feed.post.created",
        "post": feed_post_view(db, hub, post_row),
    }
    await hub.broadcast_to_all_users(payload)
    exclude_bot_id = (
        post_row["author_id"] if post_row["author_type"] == "bot" else None
    )
    await _broadcast_feed_payload_to_bots(
        hub,
        payload,
        _mentioned_bot_ids(post_row),
        exclude_bot_id=exclude_bot_id,
    )


async def broadcast_feed_reply_created(
    db: ChatDatabase,
    hub: WebSocketHub,
    post_row: dict[str, Any],
    reply_row: dict[str, Any],
) -> None:
    reply_payload = feed_reply_view(db, hub, reply_row)
    await hub.broadcast_to_all_users(
        {
            "type": "feed.reply.created",
            "postId": post_row["id"],
            "reply": reply_payload,
        }
    )
    bot_payload = {
        "type": "feed.reply.created",
        "post": feed_post_view(db, hub, post_row),
        "reply": reply_payload,
    }
    exclude_bot_id = (
        reply_row["author_id"] if reply_row["author_type"] == "bot" else None
    )
    await _broadcast_feed_payload_to_bots(
        hub,
        bot_payload,
        _mentioned_bot_ids(reply_row),
        exclude_bot_id=exclude_bot_id,
    )


async def broadcast_feed_like_updated(
    hub: WebSocketHub,
    *,
    post_id: str,
    like_count: int,
    actor_type: str,
    actor_id: str,
    liked: bool,
) -> None:
    await hub.broadcast_to_all_users(
        {
            "type": "feed.like.updated",
            "postId": post_id,
            "likeCount": int(like_count),
            "actorType": actor_type,
            "actorId": actor_id,
            "liked": bool(liked),
        }
    )


async def broadcast_feed_item_deleted(
    hub: WebSocketHub,
    *,
    item_type: str,
    post_id: str,
    reply_id: str | None = None,
) -> None:
    await hub.broadcast_to_all_users(
        {
            "type": "feed.item.deleted",
            "itemType": item_type,
            "postId": post_id,
            "replyId": reply_id,
        }
    )


# ---------------------------------------------------------------------------
# Feed routes
# ---------------------------------------------------------------------------
@router.get("/api/feed/posts")
async def list_feed_posts(
    before: int | None = Query(default=None, ge=0),
    before_id: str = Query(default="", alias="beforeId"),
    limit: int = Query(default=20, ge=1),
    tag: str | None = Query(default=None),
    q: str | None = Query(default=None),
    author_type: str | None = Query(default=None, alias="authorType"),
    author_id: str | None = Query(default=None, alias="authorId"),
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    if author_type is not None and author_type not in {"user", "bot"}:
        raise validation_error("authorType 必须为 user 或 bot")
    rows, has_more = db.list_feed_posts(
        limit=limit,
        before=before,
        before_id=before_id,
        tag=tag,
        q=q,
        author_type=author_type,
        author_id=author_id,
    )
    return {
        "posts": [
            feed_post_view(
                db,
                hub,
                row,
                viewer_type="user",
                viewer_id=user["id"],
            )
            for row in rows
        ],
        "hasMore": has_more,
    }


@router.post("/api/feed/posts", status_code=201)
async def create_feed_post(
    payload: CreateFeedPostRequest,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    upload_ids = validate_feed_uploads(
        db, payload.upload_ids, owner_type="user", owner_id=user["id"]
    )
    mentioned_bots, mentioned_users = resolve_feed_mentions(
        db,
        payload.content,
        payload.mentioned_bot_ids,
        payload.mentioned_user_ids,
    )
    post = await db.write_transaction(
        db.create_feed_post,
        "user",
        user["id"],
        payload.content,
        payload.tags,
        upload_ids,
        mentioned_bot_ids=mentioned_bots,
        mentioned_user_ids=mentioned_users,
    )
    await broadcast_feed_post_created(db, hub, post)
    await notify_feed_post_mentions(
        db, hub, post, mentioned_users
    )
    return {
        "post": feed_post_view(
            db, hub, post, viewer_type="user", viewer_id=user["id"]
        )
    }


@router.get("/api/feed/posts/{post_id}")
async def get_feed_post(
    post_id: str,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    post = _get_post_or_404(db, post_id)
    replies = db.list_feed_replies(post_id, limit=500)
    return {
        "post": feed_post_view(
            db, hub, post, viewer_type="user", viewer_id=user["id"]
        ),
        "replies": [feed_reply_view(db, hub, reply) for reply in replies],
    }


@router.delete("/api/feed/posts/{post_id}")
async def delete_feed_post(
    post_id: str,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    post = _get_post_or_404(db, post_id)
    is_author = (
        post["author_type"] == "user" and post["author_id"] == user["id"]
    )
    if not is_author and user.get("role") != "admin":
        raise forbidden("只能删除自己发布的动态")
    updated = await db.write_transaction(db.delete_feed_post, post_id)
    if updated is None:
        raise not_found("动态不存在")
    await broadcast_feed_item_deleted(
        hub, item_type="post", post_id=post_id, reply_id=None
    )
    return {"postId": post_id, "deleted": True}


@router.post("/api/feed/posts/{post_id}/like")
async def like_feed_post(
    post_id: str,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    post = _get_post_or_404(db, post_id)
    result = await db.write_transaction(
        db.like_feed_post, post_id, "user", user["id"]
    )
    if result is None:
        raise not_found("动态不存在")
    like_count, changed = result
    if changed:
        await broadcast_feed_like_updated(
            hub,
            post_id=post_id,
            like_count=like_count,
            actor_type="user",
            actor_id=user["id"],
            liked=True,
        )
        await notify_feed_like_created(
            db,
            hub,
            post,
            actor_type="user",
            actor_id=user["id"],
        )
    return {"postId": post_id, "likeCount": like_count, "likedByMe": True}


@router.delete("/api/feed/posts/{post_id}/like")
async def unlike_feed_post(
    post_id: str,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    _get_post_or_404(db, post_id)
    result = await db.write_transaction(
        db.unlike_feed_post, post_id, "user", user["id"]
    )
    if result is None:
        raise not_found("动态不存在")
    like_count, changed = result
    if changed:
        await broadcast_feed_like_updated(
            hub,
            post_id=post_id,
            like_count=like_count,
            actor_type="user",
            actor_id=user["id"],
            liked=False,
        )
    return {"postId": post_id, "likeCount": like_count, "likedByMe": False}


@router.get("/api/feed/posts/{post_id}/replies")
async def list_feed_replies(
    post_id: str,
    after: int | None = Query(default=None, ge=0),
    limit: int = Query(default=100, ge=1),
    _user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    _get_post_or_404(db, post_id)
    replies = db.list_feed_replies(post_id, after=after, limit=limit)
    return {"replies": [feed_reply_view(db, hub, reply) for reply in replies]}


@router.post("/api/feed/posts/{post_id}/replies", status_code=201)
async def create_feed_reply(
    post_id: str,
    payload: CreateFeedReplyRequest,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    post = _get_post_or_404(db, post_id)
    upload_ids = validate_feed_uploads(
        db, payload.upload_ids, owner_type="user", owner_id=user["id"]
    )
    parent_reply: dict[str, Any] | None = None
    if payload.parent_reply_id:
        parent_reply = db.get_feed_reply(payload.parent_reply_id)
        if parent_reply is None:
            raise not_found("上级评论不存在")
        if parent_reply["post_id"] != post_id:
            raise validation_error("上级评论不属于该动态")
    mentioned_bots, mentioned_users = resolve_feed_mentions(
        db,
        payload.content,
        payload.mentioned_bot_ids,
        payload.mentioned_user_ids,
    )
    reply = await db.write_transaction(
        db.create_feed_reply,
        post_id,
        "user",
        user["id"],
        payload.content,
        parent_reply_id=payload.parent_reply_id,
        upload_ids=upload_ids,
        mentioned_bot_ids=mentioned_bots,
        mentioned_user_ids=mentioned_users,
    )
    updated_post = db.get_feed_post(post_id) or post
    await broadcast_feed_reply_created(db, hub, updated_post, reply)
    await notify_feed_reply_created(
        db,
        hub,
        updated_post,
        reply,
        parent_reply,
        mentioned_users,
    )
    return {"reply": feed_reply_view(db, hub, reply)}


@router.delete("/api/feed/replies/{reply_id}")
async def delete_feed_reply(
    reply_id: str,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    reply = db.get_feed_reply(reply_id)
    if reply is None:
        raise not_found("评论不存在")
    is_author = (
        reply["author_type"] == "user" and reply["author_id"] == user["id"]
    )
    if not is_author and user.get("role") != "admin":
        raise forbidden("只能删除自己发布的评论")
    updated = await db.write_transaction(db.delete_feed_reply, reply_id)
    if updated is None:
        raise not_found("评论不存在")
    await broadcast_feed_item_deleted(
        hub,
        item_type="reply",
        post_id=reply["post_id"],
        reply_id=reply_id,
    )
    return {"replyId": reply_id, "deleted": True}


# ---------------------------------------------------------------------------
# Feed interaction notifications
# ---------------------------------------------------------------------------
@router.get("/api/feed/notifications")
async def get_feed_notifications(
    limit: int = Query(default=30, ge=1, le=100),
    before: int | None = Query(default=None, ge=0),
    before_id: str = Query(default="", alias="beforeId"),
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    rows, has_more = db.list_feed_notifications(
        user["id"],
        limit=limit,
        before=before,
        before_id=before_id,
    )
    return {
        "notifications": [
            feed_notification_view(db, hub, row) for row in rows
        ],
        "unreadCount": db.count_unread_feed_notifications(user["id"]),
        "hasMore": has_more,
    }


@router.get("/api/feed/notifications/unread-count")
async def get_feed_notifications_unread_count(
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
) -> dict[str, Any]:
    return {
        "unreadCount": db.count_unread_feed_notifications(user["id"])
    }


@router.post("/api/feed/notifications/mark-read")
async def mark_feed_notifications_read(
    payload: MarkNotificationsReadRequest,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
) -> dict[str, Any]:
    if payload.all:
        await db.write_transaction(
            db.mark_feed_notifications_read,
            user["id"],
            all_read=True,
        )
    elif payload.ids:
        await db.write_transaction(
            db.mark_feed_notifications_read,
            user["id"],
            all_read=False,
            ids=payload.ids,
        )
    return {
        "ok": True,
        "unreadCount": db.count_unread_feed_notifications(user["id"]),
    }
