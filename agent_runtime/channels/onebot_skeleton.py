"""QQ / OneBot v11 WebSocket adapter skeleton.

Configuration guide (fill in when connecting a real OneBot v11 implementation):

1. Run a OneBot v11 compatible implementation (NapCat / Lagrange / go-cqhttp)
   exposing a forward WebSocket endpoint, e.g. ``ws://127.0.0.1:3001``.
2. Instantiate::

       adapter = OneBotAdapter(
           ws_url="ws://127.0.0.1:3001",
           access_token="optional-token",
           self_id="123456789",
           actor=actor,
       )

3. Implement the TODO hooks below (event parsing / send_msg / group member
   lookup).  Inbound envelopes should use ``channel_type="onebot"`` so QQ
   messages share the same singleton session timeline.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .base import ChannelAdapter, InboundEnvelope


class OneBotAdapter(ChannelAdapter):
    """Skeleton for OneBot v11; safe to instantiate but I/O is not wired yet."""

    def __init__(
        self,
        ws_url: str | None = None,
        *,
        access_token: str | None = None,
        self_id: str | None = None,
        actor: Any | None = None,
        on_event: Any | None = None,
    ) -> None:
        self.ws_url = ws_url or "ws://127.0.0.1:3001"
        self.access_token = access_token or ""
        self.self_id = self_id or ""
        self.actor = actor
        self._on_event = on_event
        self.connected = False

    async def start(self) -> None:
        # TODO(Phase 2C/OneBot): connect to ws_url, handle auth if configured,
        # list groups (get_group_list), and dispatch push events as envelopes.
        self.connected = False

    async def stop(self) -> None:
        self.connected = False

    async def send_text(
        self,
        channel_id: str,
        text: str,
        *,
        reply_to_id: str | None = None,
        image_path: str | None = None,
        client_nonce: str | None = None,
    ) -> dict[str, Any]:
        del channel_id, text, reply_to_id, image_path, client_nonce
        # TODO(OneBot): implement send_group_msg / send_private_msg action.
        return {
            "ok": False,
            "error": "not_implemented",
            "message": "OneBot v11 send_text skeleton is not wired yet",
        }

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        del channel_id, is_typing

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        return {
            "conversationId": channel_id,
            "latestMessageId": None,
            "latestMessageAt": None,
            "botsSinceLastUser": 0,
            "inFlightSpeakers": [],
        }

    def envelope_from_event(self, event: Mapping[str, Any]) -> InboundEnvelope | None:
        """Placeholder converter for OneBot message events.

        TODO(OneBot): map ``message_type``/``group_id``/``user_id``/``message``
        into :class:`InboundEnvelope` with ``channel_type="onebot"``.
        """

        if not isinstance(event, Mapping):
            return None
        return None


__all__ = ["OneBotAdapter"]
