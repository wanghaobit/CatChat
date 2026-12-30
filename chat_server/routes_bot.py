# ruff: noqa: B008
"""Standard Bot Gateway internal REST API (/internal/*)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response

from .config import ServerConfig
from .db import ChatDatabase
from .delivery import (
    broadcast_bot_updated,
    broadcast_message_created,
    broadcast_message_deleted,
    broadcast_typing_status,
    notify_message_inbound,
)
from .deps import (
    get_config,
    get_coord,
    get_current_bot,
    get_db,
    get_hub,
)
from .errors import (
    conflict,
    forbidden,
    not_a_member,
    not_found,
    validation_error,
)
from .routes_feed import (
    broadcast_feed_like_updated,
    broadcast_feed_post_created,
    broadcast_feed_reply_created,
    validate_feed_uploads,
)
from .schemas import (
    BotProfileUpdateRequest,
    BotSendMessageRequest,
    BotSignatureUpdateRequest,
    CreateFeedPostRequest,
    CreateFeedReplyRequest,
    TypingRequest,
)
from .serializers import (
    attachment_view,
    bot_profile,
    conversation_view,
    feed_post_view,
    feed_reply_view,
    message_view,
)
from .upload_utils import ingest_upload, media_file_response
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


def _require_bot_conversation(
    db: ChatDatabase, conv_id: str, bot_id: str
) -> dict[str, Any]:
    conv = db.get_conversation(conv_id)
    if conv is None:
        raise not_found("会话不存在")
    if db.get_member(conv_id, "bot", bot_id) is None:
        raise not_a_member("Bot 不在该会话中")
    return conv


def _get_feed_post_or_404(db: ChatDatabase, post_id: str) -> dict[str, Any]:
    post = db.get_feed_post(post_id)
    if post is None:
        raise not_found("动态不存在")
    return post


# ---------------------------------------------------------------------------
# Bot profile / conversations
# ---------------------------------------------------------------------------
@router.put("/internal/bots/profile")
async def update_bot_profile(
    payload: BotProfileUpdateRequest,
    bot: dict[str, Any] = Depends(get_current_bot),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    fields = payload.model_fields_set
    seed_mode = payload.sync_mode == "seed"
    updates: dict[str, Any] = {}
    if "display_name" in fields and not (
        seed_mode and (bot.get("profile_source") or "config") == "admin"
    ):
        value = payload.display_name
        if value is None or not str(value).strip():
            raise validation_error("昵称不能为空")
        updates["display_name"] = str(value).strip()
    if "bio" in fields and not (
        seed_mode
        and (bot.get("bio_source") or "config") in {"bot", "admin"}
    ):
        value = payload.bio
        updates["bio"] = "" if value is None else str(value)
    if updates:
        updated = await db.write_transaction(
            db.update_bot_profile, bot["id"], **updates
        )
        if updated is None:
            raise not_found("Bot 不存在")
        changed = any(updated.get(key) != bot.get(key) for key in updates)
        bot = updated
        if changed:
            await broadcast_bot_updated(hub, bot)
    return {"bot": bot_profile(bot, hub.is_bot_online(bot["id"]))}


@router.put("/internal/bots/signature")
async def update_bot_signature(
    payload: BotSignatureUpdateRequest,
    bot: dict[str, Any] = Depends(get_current_bot),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    raw = payload.signature if payload.signature is not None else payload.bio
    if raw is None:
        raise validation_error("个性签名不能为空")
    signature = str(raw).strip()[:120]
    if not signature:
        raise validation_error("个性签名不能为空")
    updated = await db.write_transaction(
        db.update_bot_profile,
        bot["id"],
        bio=signature,
        bio_source="bot",
    )
    if updated is None:
        raise not_found("Bot 不存在")
    await broadcast_bot_updated(hub, updated)
    return {"bot": bot_profile(updated, hub.is_bot_online(updated["id"]))}


@router.get("/internal/conversations")
async def list_bot_conversations(
    bot: dict[str, Any] = Depends(get_current_bot),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    convs = db.list_conversations_for_bot(bot["id"])
    return {
        "conversations": [
            conversation_view(db, hub, conv) for conv in convs
        ]
    }


@router.get("/internal/conversations/{conv_id}/state")
async def get_conversation_state(
    conv_id: str,
    bot: dict[str, Any] = Depends(get_current_bot),
    db: ChatDatabase = Depends(get_db),
    coord: Any = Depends(get_coord),
) -> dict[str, Any]:
    _require_bot_conversation(db, conv_id, bot["id"])
    latest = db.get_latest_message(conv_id)
    return {
        "conversationId": conv_id,
        "latestMessageId": latest["id"] if latest is not None else None,
        "latestMessageAt": (
            int(latest["created_at"]) if latest is not None else None
        ),
        "botsSinceLastUser": coord.get_bots_since_last_user(conv_id),
        "inFlightSpeakers": coord.get_in_flight_speakers(conv_id),
    }


@router.post("/internal/conversations/{conv_id}/typing")
async def set_typing(
    conv_id: str,
    payload: TypingRequest,
    bot: dict[str, Any] = Depends(get_current_bot),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
    coord: Any = Depends(get_coord),
) -> dict[str, Any]:
    _require_bot_conversation(db, conv_id, bot["id"])
    coord.set_typing(
        conv_id,
        bot["id"],
        payload.is_typing,
        ttl_seconds=payload.ttl_seconds,
        display_name=bot["display_name"],
    )
    await broadcast_typing_status(
        db, hub, conv_id, bot, payload.is_typing
    )
    return {"ok": True}


# ---------------------------------------------------------------------------
# Bot messages
# ---------------------------------------------------------------------------
@router.post("/internal/conversations/{conv_id}/messages")
async def post_bot_message(
    conv_id: str,
    payload: BotSendMessageRequest,
    response: Response,
    bot: dict[str, Any] = Depends(get_current_bot),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
    coord: Any = Depends(get_coord),
) -> dict[str, Any]:
    conv = _require_bot_conversation(db, conv_id, bot["id"])
    if payload.client_nonce:
        existing = db.get_message_by_nonce(
            "bot", bot["id"], payload.client_nonce
        )
        if existing is not None:
            if existing["conversation_id"] != conv_id:
                raise conflict("clientNonce 已在其他会话中使用")
            response.status_code = 200
            return {"message": message_view(db, hub, existing)}
    if payload.upload_id:
        upload = db.get_upload(payload.upload_id)
        if upload is None:
            raise not_found("附件不存在")
        if (
            upload["owner_type"] != "bot"
            or upload["owner_id"] != bot["id"]
        ):
            raise forbidden("无权使用该附件")
        if payload.type != "text" and upload["kind"] != payload.type:
            raise validation_error("附件类型与消息类型不匹配")
    if payload.reply_to_id:
        target = db.get_message(payload.reply_to_id)
        if target is None:
            raise not_found("引用的消息不存在")
        if target["conversation_id"] != conv_id:
            raise validation_error("引用的消息不属于该会话")

    settings = db.get_settings(conv_id)
    loop_text = (
        payload.text if payload.text is not None else f"<{payload.type}>"
    )
    breaker_error = coord.check_emergency_breaker(
        conv_id,
        bot["id"],
        loop_text,
        is_autonomous=payload.is_autonomous,
        max_streak=int(settings["emergency_max_bot_streak"]),
    )
    if breaker_error is not None:
        raise breaker_error

    mentioned = _unique(payload.mentioned_bot_ids)
    row, created = await db.write_transaction(
        db.create_message,
        conv_id,
        "bot",
        bot["id"],
        payload.type,
        text=payload.text,
        upload_id=payload.upload_id,
        reply_to_id=payload.reply_to_id,
        mentioned_bot_ids=mentioned,
        client_nonce=payload.client_nonce,
    )
    if not created:
        if row["conversation_id"] != conv_id:
            raise conflict("clientNonce 已在其他会话中使用")
        response.status_code = 200
        return {"message": message_view(db, hub, row)}
    coord.record_bot_message(conv_id, bot["id"], loop_text)
    conv = db.get_conversation(conv_id) or conv
    await broadcast_message_created(db, hub, conv_id, row)
    await notify_message_inbound(db, hub, coord, conv, row)
    response.status_code = 201
    return {"message": message_view(db, hub, row)}


@router.delete("/internal/conversations/{conv_id}/messages/{msg_id}")
async def delete_bot_message(
    conv_id: str,
    msg_id: str,
    bot: dict[str, Any] = Depends(get_current_bot),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    _require_bot_conversation(db, conv_id, bot["id"])
    message = db.get_message(msg_id)
    if message is None or message["conversation_id"] != conv_id:
        raise not_found("消息不存在")
    if (
        message["sender_type"] != "bot"
        or message["sender_id"] != bot["id"]
    ):
        raise forbidden("只能撤回自己发送的消息")
    updated = await db.write_transaction(
        db.delete_message, msg_id, "bot", bot["id"]
    )
    if updated is None:
        raise not_found("消息不存在")
    deleted_at = int(updated["deleted_at"])
    await broadcast_message_deleted(db, hub, conv_id, msg_id, deleted_at)
    return {"messageId": msg_id, "deletedAt": deleted_at}


# ---------------------------------------------------------------------------
# Bot uploads / media
# ---------------------------------------------------------------------------
@router.post("/internal/uploads", status_code=201)
async def upload_bot_media(
    request: Request,
    kind: str = Query(...),
    filename: str | None = Query(default=None),
    bot: dict[str, Any] = Depends(get_current_bot),
    db: ChatDatabase = Depends(get_db),
    config: ServerConfig = Depends(get_config),
) -> dict[str, Any]:
    upload = await ingest_upload(
        request,
        db,
        config,
        owner_type="bot",
        owner_id=bot["id"],
        kind=kind,
        filename=filename,
    )
    return {"upload": attachment_view(upload)}


@router.get("/internal/media/{upload_id}")
async def get_bot_media(
    upload_id: str,
    bot: dict[str, Any] = Depends(get_current_bot),
    db: ChatDatabase = Depends(get_db),
) -> Any:
    upload = db.get_upload(upload_id)
    if upload is None:
        raise not_found("媒体不存在")
    allowed = (
        (upload["owner_type"] == "bot" and upload["owner_id"] == bot["id"])
        or db.is_upload_public(upload_id)
        or db.is_upload_in_bot_conversation(upload_id, bot["id"])
    )
    if not allowed:
        raise forbidden("无权访问该媒体")
    return media_file_response(db, upload)


# ---------------------------------------------------------------------------
# Bot feed gateway
# ---------------------------------------------------------------------------
@router.get("/internal/feed/posts")
async def list_feed_posts_internal(
    limit: int = Query(default=20, ge=1),
    before: int | None = Query(default=None, ge=0),
    before_id: str = Query(default="", alias="beforeId"),
    tag: str | None = Query(default=None),
    q: str | None = Query(default=None),
    bot: dict[str, Any] = Depends(get_current_bot),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    rows, _has_more = db.list_feed_posts(
        limit=limit,
        before=before,
        before_id=before_id,
        tag=tag,
        q=q,
    )
    return {
        "posts": [
            feed_post_view(
                db, hub, row, viewer_type="bot", viewer_id=bot["id"]
            )
            for row in rows
        ]
    }


@router.post("/internal/feed/posts", status_code=201)
async def create_feed_post_internal(
    payload: CreateFeedPostRequest,
    bot: dict[str, Any] = Depends(get_current_bot),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
    coord: Any = Depends(get_coord),
) -> dict[str, Any]:
    rate_error = coord.check_feed_rate_limit(bot["id"])
    if rate_error is not None:
        raise rate_error
    upload_ids = validate_feed_uploads(
        db, payload.upload_ids, owner_type="bot", owner_id=bot["id"]
    )
    post = await db.write_transaction(
        db.create_feed_post,
        "bot",
        bot["id"],
        payload.content,
        payload.tags,
        upload_ids,
    )
    coord.record_feed_post(bot["id"])
    await broadcast_feed_post_created(db, hub, post)
    return {
        "post": feed_post_view(
            db, hub, post, viewer_type="bot", viewer_id=bot["id"]
        )
    }


@router.get("/internal/feed/posts/{post_id}")
async def get_feed_post_internal(
    post_id: str,
    bot: dict[str, Any] = Depends(get_current_bot),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    post = _get_feed_post_or_404(db, post_id)
    replies = db.list_feed_replies(post_id, limit=500)
    return {
        "post": feed_post_view(
            db, hub, post, viewer_type="bot", viewer_id=bot["id"]
        ),
        "replies": [feed_reply_view(db, hub, reply) for reply in replies],
    }


@router.post("/internal/feed/posts/{post_id}/like")
async def like_feed_post_internal(
    post_id: str,
    bot: dict[str, Any] = Depends(get_current_bot),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    _get_feed_post_or_404(db, post_id)
    result = await db.write_transaction(
        db.like_feed_post, post_id, "bot", bot["id"]
    )
    if result is None:
        raise not_found("动态不存在")
    like_count, changed = result
    if changed:
        await broadcast_feed_like_updated(
            hub,
            post_id=post_id,
            like_count=like_count,
            actor_type="bot",
            actor_id=bot["id"],
            liked=True,
        )
    return {"postId": post_id, "likeCount": like_count, "liked": True}


@router.delete("/internal/feed/posts/{post_id}/like")
async def unlike_feed_post_internal(
    post_id: str,
    bot: dict[str, Any] = Depends(get_current_bot),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    _get_feed_post_or_404(db, post_id)
    result = await db.write_transaction(
        db.unlike_feed_post, post_id, "bot", bot["id"]
    )
    if result is None:
        raise not_found("动态不存在")
    like_count, changed = result
    if changed:
        await broadcast_feed_like_updated(
            hub,
            post_id=post_id,
            like_count=like_count,
            actor_type="bot",
            actor_id=bot["id"],
            liked=False,
        )
    return {"postId": post_id, "likeCount": like_count, "liked": False}


@router.post("/internal/feed/posts/{post_id}/replies", status_code=201)
async def create_feed_reply_internal(
    post_id: str,
    payload: CreateFeedReplyRequest,
    bot: dict[str, Any] = Depends(get_current_bot),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    post = _get_feed_post_or_404(db, post_id)
    upload_ids = validate_feed_uploads(
        db, payload.upload_ids, owner_type="bot", owner_id=bot["id"]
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
        "bot",
        bot["id"],
        payload.content,
        parent_reply_id=payload.parent_reply_id,
        upload_ids=upload_ids,
    )
    updated_post = db.get_feed_post(post_id) or post
    await broadcast_feed_reply_created(db, hub, updated_post, reply)
    return {"reply": feed_reply_view(db, hub, reply)}
