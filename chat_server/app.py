"""FastAPI application factory and unified exception handling."""

from __future__ import annotations

import inspect
import logging
import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from fastapi import FastAPI, Request, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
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

    _register_web_static_routes(app)
    return app


def _web_dist_dir() -> Path:
    configured = str(os.environ.get("CATCHAT_WEB_DIST_DIR") or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return (Path(__file__).resolve().parent / "web_dist").resolve()


def _is_reserved_web_path(path: str) -> bool:
    normalized = "/" + str(path or "").lstrip("/")
    for prefix in ("/api", "/internal", "/ws"):
        if normalized == prefix or normalized.startswith(prefix + "/"):
            return True
    return normalized == "/health" or normalized.startswith("/health/")


def _is_unsafe_static_path(raw_path: str) -> bool:
    decoded = unquote(str(raw_path or ""))
    if "\x00" in decoded or "\\" in decoded:
        return True
    candidate = PurePosixPath(decoded)
    return any(part == ".." for part in candidate.parts)


def _resolve_static_file(root: Path, raw_path: str) -> Path | None:
    if _is_unsafe_static_path(raw_path):
        return None
    relative = unquote(str(raw_path or "")).lstrip("/")
    if not relative:
        return None
    root_resolved = root.resolve()
    try:
        target = (root_resolved / relative).resolve()
        target.relative_to(root_resolved)
    except (OSError, ValueError):
        return None
    if not target.is_file():
        return None
    return target


def _static_response(
    root: Path,
    raw_path: str,
    cache_control: str,
    media_type: str | None = None,
) -> FileResponse | JSONResponse:
    target = _resolve_static_file(root, raw_path)
    if target is None:
        return _error_response(404, "NOT_FOUND", "Not Found")
    headers = {"Cache-Control": cache_control}
    return FileResponse(
        target,
        media_type=media_type,
        headers=headers,
    )


def _register_web_static_routes(app: FastAPI) -> None:
    root = _web_dist_dir()
    index_file = root / "index.html"
    if not index_file.is_file():
        return

    @app.get("/assets/{asset_path:path}", include_in_schema=False, response_model=None)
    async def serve_web_assets(asset_path: str) -> FileResponse | JSONResponse:
        return _static_response(
            root,
            f"assets/{asset_path}",
            "public, max-age=31536000, immutable",
        )

    @app.get("/cat-emojis/{emoji_path:path}", include_in_schema=False, response_model=None)
    async def serve_web_cat_emojis(emoji_path: str) -> FileResponse | JSONResponse:
        return _static_response(
            root,
            f"cat-emojis/{emoji_path}",
            "public, max-age=2592000",
        )

    @app.get("/icons/{icon_path:path}", include_in_schema=False, response_model=None)
    async def serve_web_icons(icon_path: str) -> FileResponse | JSONResponse:
        return _static_response(
            root,
            f"icons/{icon_path}",
            "public, max-age=2592000",
        )

    @app.get("/manifest.webmanifest", include_in_schema=False, response_model=None)
    async def serve_web_manifest() -> FileResponse | JSONResponse:
        return _static_response(
            root,
            "manifest.webmanifest",
            "no-cache",
            media_type="application/manifest+json",
        )

    @app.get("/sw.js", include_in_schema=False, response_model=None)
    async def serve_web_service_worker() -> FileResponse | JSONResponse:
        return _static_response(
            root,
            "sw.js",
            "no-cache",
            media_type="application/javascript",
        )

    @app.get("/{full_path:path}", include_in_schema=False, response_model=None)
    async def serve_web_spa(full_path: str) -> FileResponse | JSONResponse:
        normalized = "/" + str(full_path or "").lstrip("/")
        if _is_reserved_web_path(normalized):
            return _error_response(404, "NOT_FOUND", "Not Found")
        if _is_unsafe_static_path(full_path):
            return _error_response(404, "NOT_FOUND", "Not Found")
        return FileResponse(
            index_file,
            media_type="text/html",
            headers={"Cache-Control": "no-cache"},
        )
