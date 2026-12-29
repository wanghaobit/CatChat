"""FastAPI dependencies shared by route modules."""

from __future__ import annotations

from typing import Any

from fastapi import Request

from .auth import verify_access_token, verify_bot_token
from .config import ServerConfig
from .db import ChatDatabase
from .errors import forbidden, unauthorized
from .runtime_bridge import RuntimeBusBridge


def get_config(request: Request) -> ServerConfig:
    return request.app.state.config


def get_db(request: Request) -> ChatDatabase:
    return request.app.state.db


def get_hub(request: Request) -> Any:
    return request.app.state.hub


def get_coord(request: Request) -> Any:
    return request.app.state.coord


def get_runtime_bridge(request: Request) -> Any:
    bridge = getattr(request.app.state, "runtime_bridge", None)
    if bridge is None:
        bridge = RuntimeBusBridge(
            request.app.state.config.runtime_bus_url
        )
        request.app.state.runtime_bridge = bridge
    return bridge


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    parts = header.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def get_current_user(request: Request) -> dict[str, Any]:
    db: ChatDatabase = request.app.state.db
    config: ServerConfig = request.app.state.config
    token = _bearer_token(request)
    if not token:
        raise unauthorized()
    claims = verify_access_token(token, config.jwt_secret)
    if not claims:
        raise unauthorized()
    user = db.get_user(str(claims.get("sub")))
    if user is None:
        raise unauthorized()
    return user


def require_admin(request: Request) -> dict[str, Any]:
    user = get_current_user(request)
    if user.get("role") != "admin":
        raise forbidden("需要管理员权限")
    return user


def get_current_bot(request: Request) -> dict[str, Any]:
    db: ChatDatabase = request.app.state.db
    account_id = request.headers.get("x-bot-account")
    token = _bearer_token(request)
    if not account_id or not token:
        raise unauthorized("Bot 鉴权失败")
    bot = db.get_bot_by_account(account_id)
    if (
        bot is None
        or not bool(bot.get("enabled"))
        or not verify_bot_token(token, bot.get("token_hash", ""))
    ):
        raise unauthorized("Bot 鉴权失败")
    return bot
