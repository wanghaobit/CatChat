# ruff: noqa: BLE001
"""WebSocket hub for /ws/client and /ws/bot."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState

from .auth import verify_access_token, verify_bot_token
from .config import ServerConfig
from .db import ChatDatabase
from .serializers import bot_profile

AUTH_TIMEOUT_SECONDS = 5.0
CLOSE_AUTH_TIMEOUT = 4001
CLOSE_AUTH_FAILED = 4003

logger = logging.getLogger("chat_server.ws")


def _now_ms() -> int:
    return int(time.time() * 1000)


class WebSocketHub:
    """Maintains live client and bot sockets and performs safe broadcasts."""

    def __init__(
        self,
        config: ServerConfig,
        db: ChatDatabase,
        coord: Any = None,
    ) -> None:
        self.config = config
        self.db = db
        self.coord = coord
        self.client_sockets: dict[str, set[WebSocket]] = {}
        self.bot_sockets: dict[str, set[WebSocket]] = {}
        self._client_owners: dict[WebSocket, str] = {}
        self._bot_owners: dict[WebSocket, str] = {}

    # ------------------------------------------------------------------
    # Presence
    # ------------------------------------------------------------------
    def is_bot_online(self, bot_id: str) -> bool:
        return bool(self.bot_sockets.get(bot_id))

    def online_bot_ids(self) -> set[str]:
        return {bot_id for bot_id, sockets in self.bot_sockets.items() if sockets}

    def is_user_online(self, user_id: str) -> bool:
        return bool(self.client_sockets.get(user_id))

    # ------------------------------------------------------------------
    # Low-level registration / safe sending
    # ------------------------------------------------------------------
    async def _safe_close(
        self, websocket: WebSocket, code: int, reason: str = ""
    ) -> None:
        try:
            if websocket.application_state != WebSocketState.DISCONNECTED:
                await websocket.close(code=code, reason=reason)
        except Exception:
            return

    async def _safe_send(self, websocket: WebSocket, payload: dict[str, Any]) -> bool:
        try:
            await websocket.send_json(payload)
            return True
        except Exception:
            self._remove_client_socket(websocket)
            self._remove_bot_socket(websocket)
            return False

    def _register_client(self, user_id: str, websocket: WebSocket) -> None:
        self.client_sockets.setdefault(user_id, set()).add(websocket)
        self._client_owners[websocket] = user_id

    def _remove_client_socket(self, websocket: WebSocket) -> None:
        user_id = self._client_owners.pop(websocket, None)
        if user_id is None:
            return
        sockets = self.client_sockets.get(user_id)
        if sockets is not None:
            sockets.discard(websocket)
            if not sockets:
                self.client_sockets.pop(user_id, None)

    def _register_bot(self, bot_id: str, websocket: WebSocket) -> None:
        self.bot_sockets.setdefault(bot_id, set()).add(websocket)
        self._bot_owners[websocket] = bot_id

    def _remove_bot_socket(self, websocket: WebSocket) -> None:
        bot_id = self._bot_owners.pop(websocket, None)
        if bot_id is None:
            return
        sockets = self.bot_sockets.get(bot_id)
        if sockets is not None:
            sockets.discard(websocket)
            if not sockets:
                self.bot_sockets.pop(bot_id, None)

    # ------------------------------------------------------------------
    # Unified unicast / broadcast
    # ------------------------------------------------------------------
    async def send_to_user(self, user_id: str, payload: dict[str, Any]) -> None:
        for websocket in list(self.client_sockets.get(user_id, ())):
            await self._safe_send(websocket, payload)

    async def broadcast_to_users(
        self, user_ids: Any, payload: dict[str, Any]
    ) -> None:
        seen: set[str] = set()
        for user_id in user_ids:
            if user_id in seen:
                continue
            seen.add(user_id)
            await self.send_to_user(user_id, payload)

    async def broadcast_to_all_users(self, payload: dict[str, Any]) -> None:
        for user_id in list(self.client_sockets.keys()):
            await self.send_to_user(user_id, payload)

    async def send_to_bot(self, bot_id: str, payload: dict[str, Any]) -> None:
        for websocket in list(self.bot_sockets.get(bot_id, ())):
            await self._safe_send(websocket, payload)

    async def broadcast_to_bots(
        self,
        payload: dict[str, Any],
        *,
        exclude_bot_id: str | None = None,
    ) -> None:
        for bot_id in list(self.bot_sockets.keys()):
            if exclude_bot_id and bot_id == exclude_bot_id:
                continue
            await self.send_to_bot(bot_id, payload)

    async def broadcast_bot_presence(self, bot_id: str, online: bool) -> None:
        await self.broadcast_to_all_users(
            {"type": "bot.presence", "botId": bot_id, "online": bool(online)}
        )

    async def close_all(self) -> None:
        sockets = list(self._client_owners) + list(self._bot_owners)
        for websocket in sockets:
            await self._safe_close(websocket, 1001, "server shutdown")
        self.client_sockets.clear()
        self.bot_sockets.clear()
        self._client_owners.clear()
        self._bot_owners.clear()

    # ------------------------------------------------------------------
    # /ws/client
    # ------------------------------------------------------------------
    async def handle_client(self, websocket: WebSocket) -> None:
        await websocket.accept()
        try:
            frame = await asyncio.wait_for(
                websocket.receive_json(), timeout=AUTH_TIMEOUT_SECONDS
            )
        except TimeoutError:
            await self._safe_close(websocket, CLOSE_AUTH_TIMEOUT, "auth timeout")
            return
        except WebSocketDisconnect:
            return
        except Exception:
            await self._safe_close(websocket, CLOSE_AUTH_FAILED, "auth failed")
            return
        if not isinstance(frame, dict) or frame.get("type") != "auth":
            await self._safe_close(websocket, CLOSE_AUTH_FAILED, "auth failed")
            return
        token = frame.get("token")
        claims = (
            verify_access_token(token, self.config.jwt_secret)
            if isinstance(token, str)
            else None
        )
        if not claims:
            await self._safe_close(websocket, CLOSE_AUTH_FAILED, "auth failed")
            return
        user_id = str(claims.get("sub"))
        if self.db.get_user(user_id) is None:
            await self._safe_close(websocket, CLOSE_AUTH_FAILED, "auth failed")
            return
        self._register_client(user_id, websocket)
        try:
            await websocket.send_json({"type": "auth.ok", "userId": user_id})
            while True:
                frame = await websocket.receive_json()
                if isinstance(frame, dict) and frame.get("type") == "ping":
                    await self._safe_send(
                        websocket, {"type": "pong", "time": _now_ms()}
                    )
        except WebSocketDisconnect:
            pass
        except Exception:
            logger.debug("client websocket loop ended", exc_info=True)
        finally:
            self._remove_client_socket(websocket)
            try:
                if websocket.application_state != WebSocketState.DISCONNECTED:
                    await websocket.close(code=1000)
            except Exception:
                logger.debug("client websocket close failed", exc_info=True)

    # ------------------------------------------------------------------
    # /ws/bot
    # ------------------------------------------------------------------
    async def handle_bot(self, websocket: WebSocket) -> None:
        await websocket.accept()
        try:
            frame = await asyncio.wait_for(
                websocket.receive_json(), timeout=AUTH_TIMEOUT_SECONDS
            )
        except TimeoutError:
            await self._safe_close(websocket, CLOSE_AUTH_TIMEOUT, "auth timeout")
            return
        except WebSocketDisconnect:
            return
        except Exception:
            await self._safe_close(websocket, CLOSE_AUTH_FAILED, "auth failed")
            return
        if not isinstance(frame, dict) or frame.get("type") != "auth":
            await self._safe_close(websocket, CLOSE_AUTH_FAILED, "auth failed")
            return
        account_id = frame.get("accountId")
        token = frame.get("token")
        bot = (
            self.db.get_bot_by_account(account_id)
            if isinstance(account_id, str)
            else None
        )
        if (
            bot is None
            or not bool(bot["enabled"])
            or not isinstance(token, str)
            or not verify_bot_token(token, bot["token_hash"])
        ):
            await self._safe_close(websocket, CLOSE_AUTH_FAILED, "auth failed")
            return
        bot_id = bot["id"]
        was_online = self.is_bot_online(bot_id)
        self._register_bot(bot_id, websocket)
        try:
            profile = bot_profile(bot, True)
            await websocket.send_json({"type": "auth.ok", "bot": profile})
            if not was_online:
                await self.broadcast_bot_presence(bot_id, True)
            while True:
                frame = await websocket.receive_json()
                if isinstance(frame, dict) and frame.get("type") == "ping":
                    await self._safe_send(
                        websocket, {"type": "pong", "time": _now_ms()}
                    )
        except WebSocketDisconnect:
            pass
        except Exception:
            logger.debug("bot websocket loop ended", exc_info=True)
        finally:
            self._remove_bot_socket(websocket)
            if not self.is_bot_online(bot_id):
                await self.broadcast_bot_presence(bot_id, False)
                if self.coord is not None:
                    affected = self.coord.clear_bot_in_flight(bot_id)
                    for conv_id in affected:
                        user_ids = [
                            member["member_id"]
                            for member in self.db.get_members(conv_id)
                            if member["member_type"] == "user"
                        ]
                        await self.broadcast_to_users(
                            user_ids,
                            {
                                "type": "typing.status",
                                "conversationId": conv_id,
                                "actorType": "bot",
                                "actorId": bot_id,
                                "displayName": bot["display_name"],
                                "isTyping": False,
                            },
                        )
            try:
                if websocket.application_state != WebSocketState.DISCONNECTED:
                    await websocket.close(code=1000)
            except Exception:
                logger.debug("bot websocket close failed", exc_info=True)
