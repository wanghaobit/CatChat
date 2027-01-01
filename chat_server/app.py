"""FastAPI application factory and unified exception handling."""

from __future__ import annotations

import inspect
import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import ServerConfig
from .db import ChatDatabase
from .errors import ApiError
from .group_coord import GroupCoordinator
from .routes_bot import router as bot_router
from .routes_client import router as client_router
from .routes_feed import router as feed_router
from .routes_world import router as world_router
from .runtime_bridge import RuntimeBusBridge
from .world_state import WorldStateArbitrator
from .ws_hub import WebSocketHub

logger = logging.getLogger("chat_server")

_STATUS_CODES = {
    400: "VALIDATION_ERROR",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    429: "RATE_LIMITED",
    500: "INTERNAL_ERROR",
}


def _error_response(
    status_code: int,
    code: str,
    message: str,
    details: object = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": details,
            }
        },
    )


def _parse_persisted_bool(value: object) -> bool:
    return str(value or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _sync_world_state_enabled_from_db(
    config: ServerConfig, db: ChatDatabase
) -> None:
    """SQLite app_settings is the single authoritative switch source."""

    persisted = db.get_app_setting("world_state_enabled", None)
    if persisted is not None:
        config.world_state_enabled = _parse_persisted_bool(persisted)


def create_app(config: ServerConfig | None = None) -> FastAPI:
    config = config or ServerConfig.from_env()
    db = ChatDatabase(config)
    _sync_world_state_enabled_from_db(config, db)
    coord = GroupCoordinator(config)
    hub = WebSocketHub(config, db, coord=coord)
    world = WorldStateArbitrator(db, config, hub=hub)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        _sync_world_state_enabled_from_db(
            application.state.config, application.state.db
        )
        # Mount a default bridge unless a test/caller injected one first.
        if getattr(application.state, "runtime_bridge", None) is None:
            application.state.runtime_bridge = RuntimeBusBridge(
                config.runtime_bus_url
            )
        try:
            try:
                application.state.world.schedule_world_timers()
            except Exception:  # noqa: BLE001, S110 - timers are best effort
                pass
            yield
        finally:
            try:
                await application.state.world.shutdown_world_timers()
            except Exception:  # noqa: BLE001, S110
                pass
            try:
                await application.state.hub.close_all()
            finally:
                bridge = getattr(application.state, "runtime_bridge", None)
                try:
                    if bridge is not None:
                        closer = getattr(bridge, "close", None)
                        if callable(closer):
                            result = closer()
                            if inspect.isawaitable(result):
                                await result
                finally:
                    application.state.db.close()

    app = FastAPI(
        title="CatChat v2.4",
        version="2.4.0",
        lifespan=lifespan,
    )
    app.state.config = config
    app.state.db = db
    app.state.hub = hub
    app.state.coord = coord
    app.state.world = world

    @app.exception_handler(ApiError)
    async def handle_api_error(
        _request: Request, exc: ApiError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code, content=exc.to_payload()
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        status_code = int(exc.status_code)
        code = _STATUS_CODES.get(
            status_code,
            "INTERNAL_ERROR" if status_code >= 500 else "VALIDATION_ERROR",
        )
        if isinstance(exc.detail, str) and exc.detail:
            message = exc.detail
        else:
            message = "请求失败"
        return _error_response(status_code, code, message)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = [
            {
                "loc": list(error.get("loc", ())),
                "msg": str(error.get("msg", "")),
                "type": str(error.get("type", "")),
            }
            for error in exc.errors()
        ]
        return _error_response(
            400,
            "VALIDATION_ERROR",
            "请求参数校验失败",
            details,
        )

    @app.exception_handler(sqlite3.IntegrityError)
    async def handle_integrity_error(
        _request: Request, _exc: sqlite3.IntegrityError
    ) -> JSONResponse:
        return _error_response(409, "CONFLICT", "资源冲突")

    @app.exception_handler(Exception)
    async def handle_unexpected_error(
        _request: Request, exc: Exception
    ) -> JSONResponse:
        logger.exception("Unhandled chat_server error", exc_info=exc)
        return _error_response(500, "INTERNAL_ERROR", "服务器内部错误")

    app.include_router(client_router)
    app.include_router(feed_router)
    app.include_router(bot_router)
    app.include_router(world_router)

    @app.websocket("/ws/client")
    async def client_websocket(websocket: WebSocket) -> None:
        await hub.handle_client(websocket)

    @app.websocket("/ws/bot")
    async def bot_websocket(websocket: WebSocket) -> None:
        await hub.handle_bot(websocket)

    return app
