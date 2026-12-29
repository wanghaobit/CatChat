# ruff: noqa: B008
"""Single public feed REST API (Weibo/X/QZone style timeline)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from fastapi import APIRouter, Depends, Query

from .db import ChatDatabase
from .deps import get_current_user, get_db, get_hub
from .errors import forbidden, not_found, validation_error
from .schemas import (
    CreateFeedPostRequest,
    CreateFeedReplyRequest,
)
from .serializers import feed_post_view, feed_reply_view
from .ws_hub import WebSocketHub

router = APIRouter()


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
    await hub.broadcast_to_bots(payload, exclude_bot_id=exclude_bot_id)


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
    await hub.broadcast_to_bots(bot_payload, exclude_bot_id=exclude_bot_id)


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
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    rows, has_more = db.list_feed_posts(
        limit=limit,
        before=before,
        before_id=before_id,
        tag=tag,
        q=q,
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
    post = await db.write_transaction(
        db.create_feed_post,
        "user",
        user["id"],
        payload.content,
        payload.tags,
        upload_ids,
    )
    await broadcast_feed_post_created(db, hub, post)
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
    _get_post_or_404(db, post_id)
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
    if payload.parent_reply_id:
        parent = db.get_feed_reply(payload.parent_reply_id)
        if parent is None:
            raise not_found("上级评论不存在")
        if parent["post_id"] != post_id:
            raise validation_error("上级评论不属于该动态")
    reply = await db.write_transaction(
        db.create_feed_reply,
        post_id,
        "user",
        user["id"],
        payload.content,
        parent_reply_id=payload.parent_reply_id,
        upload_ids=upload_ids,
    )
    updated_post = db.get_feed_post(post_id) or post
    await broadcast_feed_reply_created(db, hub, updated_post, reply)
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
