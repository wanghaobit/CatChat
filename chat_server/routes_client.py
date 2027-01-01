# ruff: noqa: B008
"""Client REST API: health, auth, users, bots, conversations, messages, media."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from collections.abc import Mapping
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Query, Request, Response

from .auth import (
    create_access_token,
    verify_password,
)
from .cards import build_card_view, card_summary, validate_card
from .config import ServerConfig
from .db import ChatDatabase
from .delivery import (
    broadcast_bot_updated,
    broadcast_card_updated,
    broadcast_conversation_updated,
    broadcast_message_created,
    broadcast_message_deleted,
    broadcast_user_updated,
    notify_message_inbound,
)
from .deps import (
    get_config,
    get_coord,
    get_current_user,
    get_db,
    get_hub,
    get_runtime_bridge,
    require_admin,
)
from .errors import (
    ApiError,
    conflict,
    forbidden,
    not_a_member,
    not_found,
    validation_error,
)
from .schemas import (
    AddMembersRequest,
    AdminUpdateBotRequest,
    AvatarUpdateRequest,
    CardActionRequest,
    CreateBotRequest,
    CreateConversationRequest,
    CreateUserRequest,
    LoginRequest,
    SendMessageRequest,
    SlashCommandRequest,
    TestRuntimeLlmRequest,
    UpdateConversationRequest,
    UpdateMeRequest,
    UpdateRuntimeBotRequest,
    UpdateRuntimeGlobalRequest,
    UpdateSettingsRequest,
)
from .serializers import (
    attachment_view,
    bot_profile,
    conversation_view,
    message_view,
    user_profile,
)
from .upload_utils import ingest_upload, media_file_response
from .ws_hub import WebSocketHub

router = APIRouter()
logger = logging.getLogger("chat_server.routes_client")

_BOT_FLAG_RE = re.compile(r"(?:^|\s)--bot(?:=|\s+)([^\s]+)")
_MENTION_RE = re.compile(r"@([^\s@，,。.!！?？:：;；]+)")

_STATIC_SLASH_COMMANDS: tuple[dict[str, Any], ...] = (
    {
        "command": "/status",
        "title": "查看状态",
        "description": "查看当前会话、模型与缓存命中率",
        "usage": "/status",
        "source": "builtin",
        "adminOnly": False,
        "requiresConfirm": False,
        "skillSlug": None,
    },
    {
        "command": "/model",
        "title": "切换模型",
        "description": "查看或切换当前 Bot 使用的模型",
        "usage": "/model [default|<provider>/<model>]",
        "source": "builtin",
        "adminOnly": False,
        "requiresConfirm": False,
        "skillSlug": None,
    },
    {
        "command": "/skills",
        "title": "技能列表",
        "description": "查看当前 Bot 的活跃技能",
        "usage": "/skills [list|show <slug>]",
        "source": "builtin",
        "adminOnly": False,
        "requiresConfirm": False,
        "skillSlug": None,
    },
    {
        "command": "/reminders",
        "title": "定时提醒",
        "description": "查看或取消定时提醒",
        "usage": "/reminders [cancel <id>]",
        "source": "builtin",
        "adminOnly": False,
        "requiresConfirm": False,
        "skillSlug": None,
    },
    {
        "command": "/jobs",
        "title": "后台任务",
        "description": "查看或取消后台任务",
        "usage": "/jobs [cancel <job_id>]",
        "source": "builtin",
        "adminOnly": False,
        "requiresConfirm": False,
        "skillSlug": None,
    },
    {
        "command": "/curate",
        "title": "整理记忆",
        "description": "手动触发一次今日记忆整理",
        "usage": "/curate [YYYY-MM-DD]",
        "source": "builtin",
        "adminOnly": False,
        "requiresConfirm": False,
        "skillSlug": None,
    },
    {
        "command": "/reset",
        "title": "重置上下文",
        "description": "重置当前会话上下文（需确认）",
        "usage": "/reset [confirm <code>]",
        "source": "builtin",
        "adminOnly": True,
        "requiresConfirm": True,
        "skillSlug": None,
    },
)


def _fallback_slash_commands(is_admin: bool) -> list[dict[str, Any]]:
    return [
        dict(command)
        for command in _STATIC_SLASH_COMMANDS
        if is_admin or not command.get("adminOnly")
    ]


def _match_bot(
    bot_rows: list[dict[str, Any]], value: Any
) -> dict[str, Any] | None:
    query = str(value or "").strip()
    if not query:
        return None
    lowered = query.lower()
    for bot in bot_rows:
        candidates = {
            str(bot.get("id") or ""),
            str(bot.get("account_id") or ""),
            str(bot.get("display_name") or ""),
        }
        if query in candidates or lowered in {item.lower() for item in candidates}:
            return bot
    return None


def _resolve_slash_target(
    db: ChatDatabase,
    conv: dict[str, Any],
    command: str,
    target_bot_id: str | None,
) -> dict[str, Any]:
    bot_rows: list[dict[str, Any]] = []
    for member in db.get_members(conv["id"]):
        if member["member_type"] != "bot":
            continue
        bot = db.get_bot(member["member_id"])
        if bot is not None:
            bot_rows.append(bot)
    if conv["type"] == "direct":
        if not bot_rows:
            raise validation_error("该会话中没有 Bot")
        return bot_rows[0]
    if target_bot_id is not None and str(target_bot_id).strip():
        target = _match_bot(bot_rows, target_bot_id)
        if target is None:
            raise validation_error("目标 Bot 不在该群聊中")
        return target
    flag_match = _BOT_FLAG_RE.search(command)
    if flag_match:
        flag_value = flag_match.group(1).strip("\"'")
        target = _match_bot(bot_rows, flag_value)
        if target is None:
            raise validation_error(f"未找到指定的 Bot：{flag_value}")
        return target
    for mention in _MENTION_RE.findall(command):
        target = _match_bot(bot_rows, mention)
        if target is not None:
            return target
    if len(bot_rows) == 1:
        return bot_rows[0]
    if not bot_rows:
        raise validation_error("该会话中没有 Bot")
    raise ApiError(
        "AMBIGUOUS_TARGET",
        "群聊中有多个 Bot，请指定要执行指令的目标 Bot",
        400,
        {
            "bots": [
                {
                    "id": bot["id"],
                    "accountId": bot["account_id"],
                    "displayName": bot["display_name"],
                }
                for bot in bot_rows
            ]
        },
    )


def _unique(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _get_conversation_or_404(db: ChatDatabase, conv_id: str) -> dict[str, Any]:
    conv = db.get_conversation(conv_id)
    if conv is None:
        raise not_found("会话不存在")
    return conv


def _require_member(
    db: ChatDatabase, conv_id: str, user_id: str
) -> dict[str, Any]:
    membership = db.get_member(conv_id, "user", user_id)
    if membership is None:
        raise not_a_member()
    return membership


def _reject_archived_world_chat(conv: Mapping[str, Any]) -> None:
    if (
        str(conv.get("kind") or "normal") == "world"
        and conv.get("archived_at") is not None
    ):
        raise ApiError(
            "WORLD_CHAT_ARCHIVED",
            "现场临时群已归档，无法继续发送消息",
            400,
        )


def _reject_world_chat_managed(conv: Mapping[str, Any]) -> None:
    if str(conv.get("kind") or "normal") == "world":
        raise ApiError(
            "WORLD_CHAT_MANAGED_BY_ENGINE",
            "现场临时群由世界状态引擎自动管理",
            400,
        )


def _require_manager(
    db: ChatDatabase, conv_id: str, user: dict[str, Any]
) -> dict[str, Any]:
    _get_conversation_or_404(db, conv_id)
    if user.get("role") == "admin":
        membership = db.get_member(conv_id, "user", user["id"])
        return membership or {
            "conversation_id": conv_id,
            "member_type": "user",
            "member_id": user["id"],
            "member_role": "admin",
        }
    membership = db.get_member(conv_id, "user", user["id"])
    if membership is None:
        raise not_a_member()
    if membership["member_role"] not in {"owner", "admin"}:
        raise forbidden("只有群主或管理员可以执行此操作")
    return membership


def _validate_owned_upload(
    db: ChatDatabase,
    upload_id: str,
    owner_type: str,
    owner_id: str,
) -> dict[str, Any]:
    upload = db.get_upload(upload_id)
    if upload is None:
        raise not_found("附件不存在")
    if upload["owner_type"] != owner_type or upload["owner_id"] != owner_id:
        raise forbidden("无权使用该附件")
    return upload


def _require_upload_kind(
    upload: dict[str, Any], expected: str, message: str
) -> None:
    if upload["kind"] != expected:
        raise validation_error(message)


def _settings_view(settings: dict[str, Any]) -> dict[str, Any]:
    return {
        "autonomyEnabled": bool(settings["autonomy_enabled"]),
        "emergencyMaxBotStreak": int(settings["emergency_max_bot_streak"]),
    }


# ---------------------------------------------------------------------------
# 3.1 Health / auth / profiles / admin
# ---------------------------------------------------------------------------
@router.get("/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "service": "catchat",
        "version": "2.4.0",
        "time": int(time.time() * 1000),
    }


@router.post("/api/auth/login")
async def login(
    payload: LoginRequest,
    db: ChatDatabase = Depends(get_db),
    config: ServerConfig = Depends(get_config),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    user = db.get_user_by_username(payload.username)
    if user is None or not verify_password(payload.password, user["password_hash"]):
        from .errors import unauthorized

        raise unauthorized("用户名或密码错误")
    token = create_access_token(
        user["id"], config.jwt_secret, config.jwt_expire_seconds
    )
    online = hub.is_user_online(user["id"])
    return {"accessToken": token, "user": user_profile(user, online)}


@router.get("/api/me")
async def get_me(
    user: dict[str, Any] = Depends(get_current_user),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    return {"user": user_profile(user, hub.is_user_online(user["id"]))}


@router.put("/api/me")
async def update_me(
    payload: UpdateMeRequest,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
    bridge: Any = Depends(get_runtime_bridge),
) -> dict[str, Any]:
    fields = payload.model_dump(exclude_unset=True)
    updates: dict[str, Any] = {}
    previous_timezone = str(user.get("timezone") or "")
    if "display_name" in fields:
        value = fields["display_name"]
        if value is None or not str(value).strip():
            raise validation_error("昵称不能为空")
        updates["display_name"] = str(value).strip()
    if "bio" in fields:
        value = fields["bio"]
        updates["bio"] = "" if value is None else str(value)
    if "avatar_upload_id" in fields:
        upload_id = fields["avatar_upload_id"]
        if upload_id is None:
            updates["avatar_upload_id"] = None
        else:
            upload = db.get_upload(upload_id)
            if upload is None:
                raise not_found("头像附件不存在")
            _require_upload_kind(upload, "image", "头像附件必须为图片")
            if (
                upload["owner_type"] != "user"
                or upload["owner_id"] != user["id"]
            ):
                raise forbidden("无权使用该头像附件")
            updates["avatar_upload_id"] = upload_id
    if "timezone" in fields:
        value = fields["timezone"]
        timezone = "" if value is None else str(value).strip()
        if timezone:
            try:
                ZoneInfo(timezone)
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise validation_error(f"无效的时区：{timezone}") from exc
        updates["timezone"] = timezone
    if updates:
        updated = await db.write_transaction(
            db.update_user, user["id"], **updates
        )
        if updated is None:
            raise not_found("用户不存在")
        user = updated
        await broadcast_user_updated(hub, user)
        new_timezone = str(user.get("timezone") or "")
        if (
            "timezone" in updates
            and new_timezone != previous_timezone
            and user.get("role") == "admin"
        ):
            try:
                await bridge.sync_timezone(new_timezone)
            except Exception as exc:  # noqa: BLE001 - best effort
                logger.warning("sync_timezone to runtime failed: %s", exc)
    return {"user": user_profile(user, hub.is_user_online(user["id"]))}


@router.get("/api/users")
async def list_users(
    _user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    return {
        "users": [
            user_profile(item, hub.is_user_online(item["id"]))
            for item in db.list_users()
        ]
    }


@router.post("/api/admin/users", status_code=201)
async def admin_create_user(
    payload: CreateUserRequest,
    _admin: dict[str, Any] = Depends(require_admin),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    username = payload.username.strip()
    display_name = payload.display_name.strip()
    if not username or not display_name or not payload.password:
        raise validation_error("用户名、昵称和密码不能为空")
    if db.get_user_by_username(username) is not None:
        raise conflict("用户名已存在")
    try:
        created = await db.write_transaction(
            db.create_user,
            username,
            display_name,
            password=payload.password,
            role="user",
        )
    except sqlite3.IntegrityError as exc:
        raise conflict("用户名已存在") from exc
    return {
        "user": user_profile(created, hub.is_user_online(created["id"]))
    }


@router.get("/api/bots")
async def list_bots(
    include_disabled: bool = Query(
        default=False, alias="includeDisabled"
    ),
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    show_disabled = bool(
        include_disabled and user.get("role") == "admin"
    )
    return {
        "bots": [
            bot_profile(bot, hub.is_bot_online(bot["id"]))
            for bot in db.list_bots()
            if show_disabled or bool(bot.get("enabled"))
        ]
    }


@router.get("/api/profiles/{actor_type}/{actor_id}")
async def get_actor_profile(
    actor_type: str,
    actor_id: str,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    if actor_type not in {"user", "bot"}:
        raise validation_error("actorType 必须为 user 或 bot")
    actor: dict[str, Any] | None
    if actor_type == "user":
        actor = db.get_user(actor_id)
        if actor is None:
            raise not_found("用户不存在")
        profile = user_profile(
            actor, hub.is_user_online(actor["id"])
        )
    else:
        actor = db.get_bot(actor_id) or db.get_bot_by_account(actor_id)
        if actor is None:
            raise not_found("Bot 不存在")
        profile = bot_profile(
            actor, hub.is_bot_online(actor["id"])
        )
        profile["role"] = None
    real_id = str(actor["id"])
    is_self = actor_type == "user" and real_id == user["id"]
    direct_conversation_id = None
    if not is_self:
        direct = db.get_direct_conversation(
            user["id"], actor_type, real_id
        )
        if direct is not None:
            direct_conversation_id = str(direct["id"])
    return {
        "profile": profile,
        "stats": {
            "feedPostCount": db.count_feed_posts_by_author(
                actor_type, real_id
            )
        },
        "canEditProfile": bool(is_self),
        "canAdminConfigureBot": bool(
            actor_type == "bot" and user.get("role") == "admin"
        ),
        "directConversationId": direct_conversation_id,
    }


@router.post("/api/admin/bots", status_code=201)
async def admin_create_bot(
    payload: CreateBotRequest,
    _admin: dict[str, Any] = Depends(require_admin),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    account_id = payload.account_id.strip()
    display_name = payload.display_name.strip()
    if not account_id or not display_name:
        raise validation_error("accountId 和 displayName 不能为空")
    if db.get_bot_by_account(account_id) is not None:
        raise conflict("Bot 账号已存在")
    try:
        bot, token = await db.write_transaction(
            db.create_bot,
            account_id,
            display_name,
            payload.bio or "",
        )
    except sqlite3.IntegrityError as exc:
        raise conflict("Bot 账号已存在") from exc
    return {
        "bot": bot_profile(bot, hub.is_bot_online(bot["id"])),
        "token": token,
    }


@router.patch("/api/admin/bots/{bot_id}")
async def admin_update_bot(
    bot_id: str,
    payload: AdminUpdateBotRequest,
    _admin: dict[str, Any] = Depends(require_admin),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    bot = db.get_bot(bot_id)
    if bot is None:
        raise not_found("Bot 不存在")
    fields = payload.model_fields_set
    updates: dict[str, Any] = {}
    if "display_name" in fields:
        value = payload.display_name
        if value is None or not str(value).strip():
            raise validation_error("昵称不能为空")
        updates["display_name"] = str(value).strip()
    if "bio" in fields:
        value = payload.bio
        updates["bio"] = "" if value is None else str(value)
    if "avatar_upload_id" in fields:
        upload_id = payload.avatar_upload_id
        if upload_id is None:
            updates["avatar_upload_id"] = None
        else:
            upload = db.get_upload(upload_id)
            if upload is None:
                raise not_found("头像附件不存在")
            _require_upload_kind(upload, "image", "头像附件必须为图片")
            updates["avatar_upload_id"] = upload_id
    if "display_name" in fields or "bio" in fields:
        updates["profile_source"] = "admin"
    if "bio" in fields:
        updates["bio_source"] = "admin"
    updated = bot
    if updates:
        updated_row = await db.write_transaction(
            db.update_bot_profile, bot_id, **updates
        )
        if updated_row is None:
            raise not_found("Bot 不存在")
        updated = updated_row
        await broadcast_bot_updated(hub, updated)
    return {"bot": bot_profile(updated, hub.is_bot_online(updated["id"]))}


async def _apply_bot_avatar_update(
    bot_id: str,
    payload: AvatarUpdateRequest,
    user: dict[str, Any],
    db: ChatDatabase,
    hub: WebSocketHub,
) -> dict[str, Any]:
    bot = db.get_bot(bot_id)
    if bot is None:
        raise not_found("Bot 不存在")
    is_admin = user.get("role") == "admin"
    if not is_admin and not db.user_shares_conversation_with_bot(
        user["id"], bot_id
    ):
        raise forbidden("只有管理员或同会话成员可以修改 Bot 头像")
    upload = db.get_upload(payload.avatar_upload_id)
    if upload is None:
        raise not_found("头像附件不存在")
    _require_upload_kind(upload, "image", "头像附件必须为图片")
    if not is_admin:
        owned_by_user = (
            upload["owner_type"] == "user"
            and upload["owner_id"] == user["id"]
        )
        owned_by_bot = (
            upload["owner_type"] == "bot"
            and upload["owner_id"] == bot_id
        )
        if not (owned_by_user or owned_by_bot):
            raise forbidden("无权使用该头像附件")
    updated = await db.write_transaction(
        db.update_bot, bot_id, avatar_upload_id=payload.avatar_upload_id
    )
    if updated is None:
        raise not_found("Bot 不存在")
    await broadcast_bot_updated(hub, updated)
    return {
        "bot": bot_profile(updated, hub.is_bot_online(updated["id"]))
    }


@router.put("/api/bots/{bot_id}/avatar")
async def update_bot_avatar(
    bot_id: str,
    payload: AvatarUpdateRequest,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    return await _apply_bot_avatar_update(bot_id, payload, user, db, hub)


@router.put("/api/admin/bots/{bot_id}/avatar")
async def admin_update_bot_avatar(
    bot_id: str,
    payload: AvatarUpdateRequest,
    admin: dict[str, Any] = Depends(require_admin),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    return await _apply_bot_avatar_update(bot_id, payload, admin, db, hub)


# ---------------------------------------------------------------------------
# 3.2 Conversations / group management
# ---------------------------------------------------------------------------
@router.get("/api/conversations")
async def list_conversations(
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    convs = db.list_conversations_for_user(user["id"])
    return {
        "conversations": [
            conversation_view(
                db, hub, conv, viewer_type="user", viewer_id=user["id"]
            )
            for conv in convs
        ]
    }


@router.post("/api/conversations")
async def create_conversation(
    payload: CreateConversationRequest,
    response: Response,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    user_ids = _unique([uid for uid in payload.user_ids if uid != user["id"]])
    bot_ids = _unique(payload.bot_ids)

    if payload.type == "direct":
        target_count = len(user_ids) + len(bot_ids)
        if target_count != 1:
            raise validation_error("私聊必须且只能指定一个用户或 Bot")
        if user_ids:
            target_type = "user"
            target_id = user_ids[0]
            if db.get_user(target_id) is None:
                raise not_found("目标用户不存在")
        else:
            target_type = "bot"
            target_id = bot_ids[0]
            if db.get_bot(target_id) is None:
                raise not_found("目标 Bot 不存在")
        conv, created = await db.write_transaction(
            db.get_or_create_direct,
            user["id"],
            target_type,
            target_id,
        )
        if created:
            await broadcast_conversation_updated(db, hub, conv["id"])
        response.status_code = 201 if created else 200
        return {"conversation": conversation_view(db, hub, conv)}

    for uid in user_ids:
        if db.get_user(uid) is None:
            raise not_found("成员用户不存在")
    for bid in bot_ids:
        if db.get_bot(bid) is None:
            raise not_found("成员 Bot 不存在")
    title = payload.title
    if title is not None:
        title = title.strip() or None
    conv = await db.write_transaction(
        db.create_group,
        user["id"],
        title,
        user_ids,
        bot_ids,
    )
    await broadcast_conversation_updated(db, hub, conv["id"])
    response.status_code = 201
    return {"conversation": conversation_view(db, hub, conv)}


@router.patch("/api/conversations/{conv_id}")
async def update_conversation(
    conv_id: str,
    payload: UpdateConversationRequest,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    existing_conv = _get_conversation_or_404(db, conv_id)
    _reject_world_chat_managed(existing_conv)
    _require_manager(db, conv_id, user)
    fields = payload.model_dump(exclude_unset=True)
    updates: dict[str, Any] = {}
    if "title" in fields:
        value = fields["title"]
        if value is None:
            updates["title"] = None
        else:
            stripped = str(value).strip()
            if not stripped:
                raise validation_error("群名称不能为空")
            updates["title"] = stripped
    if "avatar_upload_id" in fields:
        upload_id = fields["avatar_upload_id"]
        if upload_id is None:
            updates["avatar_upload_id"] = None
        else:
            upload = db.get_upload(upload_id)
            if upload is None:
                raise not_found("头像附件不存在")
            _require_upload_kind(upload, "image", "头像附件必须为图片")
            if user.get("role") != "admin" and not (
                upload["owner_type"] == "user"
                and upload["owner_id"] == user["id"]
            ):
                raise forbidden("无权使用该头像附件")
            updates["avatar_upload_id"] = upload_id
    if updates:
        conv = await db.write_transaction(
            db.update_conversation, conv_id, **updates
        )
        if conv is None:
            raise not_found("会话不存在")
        await broadcast_conversation_updated(db, hub, conv_id)
    else:
        conv = _get_conversation_or_404(db, conv_id)
    return {"conversation": conversation_view(db, hub, conv)}


@router.post("/api/conversations/{conv_id}/members")
async def add_conversation_members(
    conv_id: str,
    payload: AddMembersRequest,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    conv = _get_conversation_or_404(db, conv_id)
    _reject_world_chat_managed(conv)
    _require_manager(db, conv_id, user)
    if conv["type"] != "group":
        raise validation_error("私聊不支持添加成员")
    user_ids = _unique(payload.user_ids)
    bot_ids = _unique(payload.bot_ids)
    for uid in user_ids:
        if db.get_user(uid) is None:
            raise not_found("成员用户不存在")
    for bid in bot_ids:
        if db.get_bot(bid) is None:
            raise not_found("成员 Bot 不存在")
    added = await db.write_transaction(
        db.add_members, conv_id, user_ids, bot_ids
    )
    if added:
        await broadcast_conversation_updated(db, hub, conv_id)
    conv = _get_conversation_or_404(db, conv_id)
    return {"conversation": conversation_view(db, hub, conv)}


@router.delete("/api/conversations/{conv_id}/members/{member_type}/{member_id}")
async def remove_conversation_member(
    conv_id: str,
    member_type: str,
    member_id: str,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    if member_type not in {"user", "bot"}:
        raise validation_error("memberType 必须为 user 或 bot")
    conv_row = _get_conversation_or_404(db, conv_id)
    _reject_world_chat_managed(conv_row)
    if conv_row["type"] != "group":
        raise validation_error("私聊不支持移除或退出成员")
    is_admin = user.get("role") == "admin"
    is_self_leave = member_type == "user" and member_id == user["id"]
    if not is_admin and not is_self_leave:
        _require_manager(db, conv_id, user)
    target = db.get_member(conv_id, member_type, member_id)
    if target is None:
        raise not_found("成员不在该会话中")
    if target["member_role"] == "owner" and not is_admin and not is_self_leave:
        raise forbidden("不能移除群主")
    await db.write_transaction(db.remove_member, conv_id, member_type, member_id)
    await broadcast_conversation_updated(db, hub, conv_id)
    conv = _get_conversation_or_404(db, conv_id)
    return {"conversation": conversation_view(db, hub, conv)}


@router.delete("/api/conversations/{conv_id}")
async def delete_conversation(
    conv_id: str,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    conv = _get_conversation_or_404(db, conv_id)
    _reject_world_chat_managed(conv)
    _require_manager(db, conv_id, user)
    deleted = await db.write_transaction(db.delete_conversation, conv_id)
    if not deleted:
        raise not_found("会话不存在")
    return {"ok": True, "conversationId": conv_id}


@router.get("/api/conversations/{conv_id}/settings")
async def get_conversation_settings(
    conv_id: str,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
) -> dict[str, Any]:
    _get_conversation_or_404(db, conv_id)
    _require_member(db, conv_id, user["id"])
    return {"settings": _settings_view(db.get_settings(conv_id))}


@router.put("/api/conversations/{conv_id}/settings")
async def update_conversation_settings(
    conv_id: str,
    payload: UpdateSettingsRequest,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    _require_manager(db, conv_id, user)
    fields = payload.model_dump(exclude_unset=True)
    updates: dict[str, Any] = {}
    if "autonomy_enabled" in fields:
        value = fields["autonomy_enabled"]
        if value is None:
            raise validation_error("autonomyEnabled 不能为空")
        updates["autonomy_enabled"] = bool(value)
    if "emergency_max_bot_streak" in fields:
        value = fields["emergency_max_bot_streak"]
        if value is None:
            raise validation_error("emergencyMaxBotStreak 不能为空")
        updates["emergency_max_bot_streak"] = int(value)
    if updates:
        settings = await db.write_transaction(
            db.update_settings, conv_id, **updates
        )
        await broadcast_conversation_updated(db, hub, conv_id)
    else:
        settings = db.get_settings(conv_id)
    return {"settings": _settings_view(settings)}


# ---------------------------------------------------------------------------
# 3.3 Messages
# ---------------------------------------------------------------------------
@router.get("/api/conversations/{conv_id}/messages")
async def list_messages(
    conv_id: str,
    after: int = Query(default=0, ge=0),
    after_id: str = Query(default="", alias="afterId"),
    before: int | None = Query(default=None, ge=0),
    before_id: str = Query(default="", alias="beforeId"),
    limit: int = Query(default=50, ge=1, le=200),
    q: str | None = Query(default=None),
    message_type: Literal[
        "text", "image", "file", "audio", "card"
    ] | None = Query(default=None, alias="type"),
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    _get_conversation_or_404(db, conv_id)
    _require_member(db, conv_id, user["id"])
    rows, has_more = db.list_messages(
        conv_id,
        after=after,
        after_id=after_id,
        before=before,
        before_id=before_id,
        limit=limit,
        q=q,
        message_type=message_type,
        viewer_type="user",
        viewer_id=user["id"],
    )
    return {
        "messages": [
            message_view(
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


@router.post("/api/conversations/{conv_id}/command")
async def execute_conversation_command(
    conv_id: str,
    payload: SlashCommandRequest,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    bridge: Any = Depends(get_runtime_bridge),
) -> dict[str, Any]:
    conv = _get_conversation_or_404(db, conv_id)
    _reject_archived_world_chat(conv)
    _require_member(db, conv_id, user["id"])
    command = payload.command.strip()
    if not command or not command.startswith("/"):
        raise validation_error("指令不能为空且必须以 / 开头")
    bot = _resolve_slash_target(
        db, conv, command, payload.target_bot_id
    )
    target_payload = {
        "command": command,
        "convId": conv_id,
        "conversationType": conv["type"],
        "userId": user["id"],
        "userRole": user["role"],
        "senderName": user["display_name"],
    }
    result = await bridge.execute_slash(bot["account_id"], target_payload)
    response_data: dict[str, Any] = {}
    if isinstance(result, Mapping):
        response_data.update(result)
    else:
        response_data["data"] = result
    response_data.setdefault("ok", True)
    response_data["ephemeral"] = True
    response_data["botId"] = bot["id"]
    response_data["botAccountId"] = bot["account_id"]
    response_data["botDisplayName"] = bot["display_name"]
    response_data["command"] = command
    response_data.setdefault("data", {})
    return response_data


def _select_slash_commands_bot(
    db: ChatDatabase,
    conv: dict[str, Any],
    bot_id: str | None,
) -> dict[str, Any] | None:
    bot_rows: list[dict[str, Any]] = []
    for bot_member_id in db.get_bot_member_ids_ordered(conv["id"]):
        bot = db.get_bot(bot_member_id)
        if bot is not None:
            bot_rows.append(bot)
    if conv["type"] == "direct":
        return bot_rows[0] if bot_rows else None
    requested = str(bot_id or "").strip()
    if requested:
        target = _match_bot(bot_rows, requested)
        if target is None:
            raise validation_error("目标 Bot 不在该群聊中")
        return target
    return bot_rows[0] if bot_rows else None


@router.get("/api/conversations/{conv_id}/slash-commands")
async def list_conversation_slash_commands(
    conv_id: str,
    bot_id: str | None = Query(default=None, alias="botId"),
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    bridge: Any = Depends(get_runtime_bridge),
) -> dict[str, Any]:
    conv = _get_conversation_or_404(db, conv_id)
    _require_member(db, conv_id, user["id"])
    is_admin = user.get("role") == "admin"
    target = _select_slash_commands_bot(db, conv, bot_id)

    def fallback_payload() -> dict[str, Any]:
        return {
            "botId": target["account_id"] if target is not None else "",
            "botDisplayName": (
                target["display_name"] if target is not None else ""
            ),
            "fallback": True,
            "commands": _fallback_slash_commands(is_admin),
        }

    if target is None:
        return fallback_payload()
    try:
        result = await bridge.get_slash_commands(
            target["account_id"], is_admin
        )
    except Exception as exc:  # noqa: BLE001 - graceful offline fallback
        logger.warning("slash-commands proxy failed: %s", exc)
        return fallback_payload()
    if not isinstance(result, Mapping):
        return fallback_payload()
    commands = result.get("commands")
    if not isinstance(commands, list):
        return fallback_payload()
    filtered_commands: list[Any] = []
    for command in commands:
        if (
            not is_admin
            and isinstance(command, Mapping)
            and bool(command.get("adminOnly"))
        ):
            continue
        filtered_commands.append(command)
    response_data: dict[str, Any] = dict(result)
    response_data["botId"] = str(
        result.get("botId") or target["account_id"]
    )
    response_data["botDisplayName"] = str(
        result.get("botDisplayName") or target["display_name"]
    )
    response_data["fallback"] = bool(result.get("fallback", False))
    response_data["commands"] = filtered_commands
    return response_data


@router.post("/api/conversations/{conv_id}/messages")
async def post_message(
    conv_id: str,
    payload: SendMessageRequest,
    response: Response,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
    coord: Any = Depends(get_coord),
) -> dict[str, Any]:
    conv = _get_conversation_or_404(db, conv_id)
    _reject_archived_world_chat(conv)
    _require_member(db, conv_id, user["id"])
    if payload.client_nonce:
        existing = db.get_message_by_nonce(
            "user", user["id"], payload.client_nonce
        )
        if existing is not None:
            if existing["conversation_id"] != conv_id:
                raise conflict("clientNonce 已在其他会话中使用")
            response.status_code = 200
            return {
                "message": message_view(
                    db,
                    hub,
                    existing,
                    viewer_type="user",
                    viewer_id=user["id"],
                )
            }
    card_data: dict[str, Any] | None = None
    effective_text = payload.text
    if payload.type == "card":
        try:
            card_data = validate_card(payload.card)
        except ValueError as exc:
            raise validation_error(str(exc)) from exc
        if not str(effective_text or "").strip():
            effective_text = card_summary(card_data)
    if payload.upload_id:
        if payload.type == "card":
            raise validation_error("卡片消息不支持 uploadId")
        upload = _validate_owned_upload(
            db, payload.upload_id, "user", user["id"]
        )
        if payload.type != "text" and upload["kind"] != payload.type:
            raise validation_error("附件类型与消息类型不匹配")
    if payload.reply_to_id:
        reply_target = db.get_message(payload.reply_to_id)
        if reply_target is None:
            raise not_found("引用的消息不存在")
        if reply_target["conversation_id"] != conv_id:
            raise validation_error("引用的消息不属于该会话")
    mentioned = _unique(payload.mentioned_bot_ids)
    row, created = await db.write_transaction(
        db.create_message,
        conv_id,
        "user",
        user["id"],
        payload.type,
        text=effective_text,
        upload_id=payload.upload_id,
        reply_to_id=payload.reply_to_id,
        mentioned_bot_ids=mentioned,
        card_json=(
            json.dumps(card_data, ensure_ascii=False)
            if card_data is not None
            else None
        ),
        client_nonce=payload.client_nonce,
    )
    if created:
        coord.record_user_message(conv_id)
        conv = db.get_conversation(conv_id) or conv
        await broadcast_message_created(db, hub, conv_id, row)
        await notify_message_inbound(db, hub, coord, conv, row)
    elif row["conversation_id"] != conv_id:
        raise conflict("clientNonce 已在其他会话中使用")
    response.status_code = 201 if created else 200
    return {
        "message": message_view(
            db,
            hub,
            row,
            viewer_type="user",
            viewer_id=user["id"],
        )
    }


@router.post("/api/messages/{message_id}/card-action")
async def apply_message_card_action(
    message_id: str,
    payload: CardActionRequest,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    message = db.get_message(message_id)
    if message is None:
        raise not_found("消息不存在")
    conv_id = str(message["conversation_id"])
    conv = _get_conversation_or_404(db, conv_id)
    _reject_archived_world_chat(conv)
    _require_member(db, conv_id, user["id"])
    if message.get("deleted_at") is not None:
        raise validation_error("已撤回的消息无法操作")
    if message["message_type"] != "card" or not message.get("card_json"):
        raise validation_error("该消息不是卡片消息")
    try:
        card_data = validate_card(
            json.loads(str(message["card_json"]))
        )
    except (TypeError, ValueError) as exc:
        raise validation_error("卡片数据无效") from exc

    card_type = card_data["cardType"]
    if card_type == "poll":
        if payload.action not in {None, "vote"}:
            raise validation_error("投票卡不支持该操作")
        option_id = str(payload.option_id or "").strip()
        valid_ids = {
            str(option["id"]) for option in card_data["options"]
        }
        if not option_id or option_id not in valid_ids:
            raise validation_error("无效的投票选项")
        mode = "toggle" if card_data.get("multiSelect") else "single"
        await db.write_transaction(
            db.apply_card_action,
            message_id,
            "user",
            user["id"],
            option_id,
            mode=mode,
        )
    elif card_type == "checklist":
        if payload.action not in {None, "toggle"}:
            raise validation_error("清单卡不支持该操作")
        item_id = str(payload.item_id or "").strip()
        valid_items = {
            str(item["id"]): item for item in card_data["items"]
        }
        if not item_id or item_id not in valid_items:
            raise validation_error("无效的清单项")
        initial_checked = bool(
            valid_items[item_id].get("checked", False)
        )
        await db.write_transaction(
            db.apply_card_action,
            message_id,
            "user",
            user["id"],
            item_id,
            mode="shared_toggle",
            initial_checked=initial_checked,
        )
    else:
        raise validation_error("对比卡不支持互动")

    actions = db.get_card_actions(message_id)
    card_view = build_card_view(
        card_data, actions, "user", user["id"]
    )
    updated_at = int(time.time() * 1000)
    actor = {
        "type": "user",
        "id": user["id"],
        "displayName": user["display_name"],
    }
    await broadcast_card_updated(
        db,
        hub,
        message,
        card_data,
        actor,
        updated_at,
    )
    return {
        "messageId": message_id,
        "conversationId": conv_id,
        "card": card_view,
    }


@router.delete("/api/conversations/{conv_id}/messages/{msg_id}")
async def delete_message(
    conv_id: str,
    msg_id: str,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    hub: WebSocketHub = Depends(get_hub),
) -> dict[str, Any]:
    _get_conversation_or_404(db, conv_id)
    message = db.get_message(msg_id)
    if message is None or message["conversation_id"] != conv_id:
        raise not_found("消息不存在")
    can_delete = user.get("role") == "admin" or (
        message["sender_type"] == "user"
        and message["sender_id"] == user["id"]
    )
    if not can_delete:
        raise forbidden("只能撤回自己发送的消息")
    updated = await db.write_transaction(
        db.delete_message, msg_id, "user", user["id"]
    )
    if updated is None:
        raise not_found("消息不存在")
    deleted_at = int(updated["deleted_at"])
    await broadcast_message_deleted(db, hub, conv_id, msg_id, deleted_at)
    world = getattr(request.app.state, "world", None)
    if world is not None:
        try:
            notify_result = await db.write_transaction(
                world.notify_world_message_deleted,
                msg_id,
            )
            notify_events = (
                list(notify_result.get("events") or [])
                if isinstance(notify_result, Mapping)
                else []
            )
            if notify_events:
                from .routes_world import (
                    _dispatch_events as dispatch_world_events,
                )

                await dispatch_world_events(hub, notify_events)
        except Exception as exc:  # noqa: BLE001 - best effort refresh
            logger.debug(
                "world view refresh after delete failed: %s", exc
            )
    return {"messageId": msg_id, "deletedAt": deleted_at}


@router.get("/api/messages/deletions")
async def list_message_deletions(
    since_ts: int = Query(default=0, ge=0, alias="sinceTs"),
    since_id: str = Query(default="", alias="sinceId"),
    conversation_id: str | None = Query(default=None, alias="conversationId"),
    limit: int = Query(default=200, ge=1, le=500),
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
) -> dict[str, Any]:
    conv_filter: str | None = None
    if conversation_id is not None and str(conversation_id).strip():
        conv_filter = str(conversation_id).strip()
        _get_conversation_or_404(db, conv_filter)
        _require_member(db, conv_filter, user["id"])
    deletions, has_more = db.list_deleted_messages_since(
        viewer_type="user",
        viewer_id=str(user["id"]),
        since_ts=since_ts,
        since_id=since_id,
        conversation_id=conv_filter,
        limit=limit,
    )
    return {
        "serverNow": db.now_ms(),
        "deletions": deletions,
        "hasMore": has_more,
    }


# ---------------------------------------------------------------------------
# 3.4 Uploads and media
# ---------------------------------------------------------------------------
@router.post("/api/uploads", status_code=201)
async def upload_media(
    request: Request,
    kind: str = Query(...),
    filename: str | None = Query(default=None),
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
    config: ServerConfig = Depends(get_config),
) -> dict[str, Any]:
    upload = await ingest_upload(
        request,
        db,
        config,
        owner_type="user",
        owner_id=user["id"],
        kind=kind,
        filename=filename,
    )
    return {"upload": attachment_view(upload)}


@router.get("/api/media/{upload_id}")
async def get_media(
    upload_id: str,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
) -> Any:
    upload = db.get_upload(upload_id)
    if upload is None:
        raise not_found("媒体不存在")
    allowed = (
        (
            upload["owner_type"] == "user"
            and upload["owner_id"] == user["id"]
        )
        or db.is_upload_in_user_conversation(upload_id, user["id"])
        or db.is_upload_public(upload_id)
    )
    if not allowed:
        raise forbidden("无权访问该媒体")
    return media_file_response(db, upload)


@router.get("/api/avatars/{upload_id}")
async def get_avatar(
    upload_id: str,
    user: dict[str, Any] = Depends(get_current_user),
    db: ChatDatabase = Depends(get_db),
) -> Any:
    upload = db.get_upload(upload_id)
    if upload is None:
        raise not_found("头像不存在")
    is_owner = (
        upload["owner_type"] == "user" and upload["owner_id"] == user["id"]
    )
    if upload["kind"] != "image" or not (
        db.is_upload_avatar(upload_id) or is_owner
    ):
        raise forbidden("无权访问该头像")
    return media_file_response(db, upload)


# ---------------------------------------------------------------------------
# 3.5 Admin runtime configuration proxy (/api/admin/runtime/*)
# ---------------------------------------------------------------------------
def _with_global_world_enabled(
    result: Any, enabled: bool
) -> dict[str, Any]:
    response = (
        dict(result)
        if isinstance(result, Mapping)
        else {"config": result}
    )
    global_raw = response.get("global")
    global_section = (
        dict(global_raw)
        if isinstance(global_raw, Mapping)
        else {}
    )
    global_section["worldStateEnabled"] = bool(enabled)
    response["global"] = global_section
    return response


async def _broadcast_world_view_to_users(
    request: Request,
    world: Any,
) -> None:
    db: ChatDatabase = request.app.state.db
    hub: Any = request.app.state.hub
    online_user_ids = list(
        getattr(hub, "client_sockets", {}).keys()
        if isinstance(getattr(hub, "client_sockets", None), Mapping)
        else []
    )
    from .routes_world import _dispatch_events as dispatch_world_events

    for user_id in online_user_ids:
        try:
            view, world_events = await db.write_transaction(
                world.project_user_view_with_events,
                str(user_id),
                None,
                None,
            )
        except Exception as exc:  # noqa: BLE001 - best effort broadcast
            logger.debug(
                "world view broadcast failed for %s: %s", user_id, exc
            )
            continue
        await dispatch_world_events(hub, list(world_events or []))
        sender = getattr(hub, "send_to_user", None)
        if callable(sender):
            await sender(
                str(user_id),
                {"type": "world.view.updated", "view": view},
            )


async def _broadcast_world_disabled(request: Request) -> None:
    hub: Any = request.app.state.hub
    payload = {
        "type": "world.view.updated",
        "view": {"enabled": False},
    }
    sockets = getattr(hub, "client_sockets", None)
    if isinstance(sockets, Mapping) and sockets:
        sender = getattr(hub, "send_to_user", None)
        if callable(sender):
            for user_id in list(sockets.keys()):
                await sender(str(user_id), payload)
            return
    broadcaster = getattr(hub, "broadcast_to_all_users", None)
    if callable(broadcaster):
        await broadcaster(payload)


@router.get("/api/admin/runtime/config")
async def admin_get_runtime_config(
    request: Request,
    _admin: dict[str, Any] = Depends(require_admin),
    bridge: Any = Depends(get_runtime_bridge),
) -> dict[str, Any]:
    result = await bridge.get_config()
    config: ServerConfig = request.app.state.config
    return _with_global_world_enabled(
        result, bool(config.world_state_enabled)
    )


@router.put("/api/admin/runtime/global")
async def admin_update_runtime_global(
    payload: UpdateRuntimeGlobalRequest,
    request: Request,
    _admin: dict[str, Any] = Depends(require_admin),
    bridge: Any = Depends(get_runtime_bridge),
    db: ChatDatabase = Depends(get_db),
) -> dict[str, Any]:
    data = payload.model_dump(by_alias=True, exclude_unset=True)
    timezone = data.get("timezone")
    if timezone:
        try:
            ZoneInfo(str(timezone))
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise validation_error(f"无效的时区：{timezone}") from exc
    world_flag_present = "worldStateEnabled" in data
    world_enabled: bool | None = None
    if world_flag_present:
        raw_flag = data.get("worldStateEnabled")
        if raw_flag is None:
            data.pop("worldStateEnabled", None)
            world_flag_present = False
        else:
            world_enabled = bool(raw_flag)
            data["worldStateEnabled"] = world_enabled
            config: ServerConfig = request.app.state.config
            await db.write_transaction(
                db.set_app_setting,
                "world_state_enabled",
                "true" if world_enabled else "false",
            )
            config.world_state_enabled = world_enabled
            if world_enabled:
                await _broadcast_world_view_to_users(
                    request, request.app.state.world
                )
                request.app.state.world.schedule_world_timers()
            else:
                archived_chats = await db.write_transaction(
                    request.app.state.world.world_chats.archive_all_world_chats,
                    "disabled",
                    now_ms=request.app.state.world._now(),
                )
                hub = request.app.state.hub
                for archived in archived_chats:
                    payload = {
                        "type": "conversation.archived",
                        "conversationId": archived["conversationId"],
                        "reason": archived["reason"],
                        "archivedAt": archived["archivedAt"],
                    }
                    users = archived.get("userIds") or []
                    if users:
                        await hub.broadcast_to_users(users, payload)
                    for bot_id in archived.get("botIds") or []:
                        await hub.send_to_bot(str(bot_id), payload)
                await _broadcast_world_disabled(request)
    try:
        result = await bridge.update_global_config(data)
    except ApiError as exc:
        offline_only_world = (
            world_enabled is not None
            and set(data.keys()) <= {"worldStateEnabled"}
            and exc.code == "RUNTIME_OFFLINE"
        )
        if offline_only_world:
            return {
                "ok": True,
                "worldStateEnabled": bool(world_enabled),
                "runtimeSynced": False,
            }
        raise
    response = (
        dict(result)
        if isinstance(result, Mapping)
        else {"ok": True, "result": result}
    )
    if world_enabled is not None:
        response["worldStateEnabled"] = bool(world_enabled)
        response["runtimeSynced"] = True
        global_raw = response.get("global")
        global_section = (
            dict(global_raw)
            if isinstance(global_raw, Mapping)
            else {}
        )
        global_section["worldStateEnabled"] = bool(world_enabled)
        response["global"] = global_section
    return response


@router.put("/api/admin/runtime/bots/{bot_account_id}")
async def admin_update_runtime_bot(
    bot_account_id: str,
    payload: UpdateRuntimeBotRequest,
    _admin: dict[str, Any] = Depends(require_admin),
    bridge: Any = Depends(get_runtime_bridge),
) -> dict[str, Any]:
    data = payload.model_dump(by_alias=True, exclude_unset=True)
    result = await bridge.update_bot_config(bot_account_id, data)
    return result if isinstance(result, dict) else {"ok": True, "result": result}


@router.post("/api/admin/runtime/llm/test")
async def admin_test_runtime_llm(
    payload: TestRuntimeLlmRequest,
    _admin: dict[str, Any] = Depends(require_admin),
    bridge: Any = Depends(get_runtime_bridge),
) -> dict[str, Any]:
    data = payload.model_dump(by_alias=True, exclude_unset=True)
    result = await bridge.test_llm(data)
    return result if isinstance(result, dict) else {"ok": True, "result": result}
