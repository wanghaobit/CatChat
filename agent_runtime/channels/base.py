"""Standard channel adapter contract shared by CLI, CatChat and future QQ."""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CHANNEL_DIRECT = "catchat_direct"
CHANNEL_GROUP = "catchat_group"
DIRECT_CHANNEL_TYPES = frozenset({"catchat_direct", "clawchat_direct"})
GROUP_CHANNEL_TYPES = frozenset({"catchat_group", "clawchat_group"})
# Historical SQLite events used ``clawchat_dm`` before v2.3.
_LEGACY_DIRECT_DM = "clawchat_dm"
_ALL_DIRECT_CHANNEL_TYPES = DIRECT_CHANNEL_TYPES | {_LEGACY_DIRECT_DM}


def is_direct_channel(channel_type: Any) -> bool:
    return str(channel_type or "").strip().lower() in _ALL_DIRECT_CHANNEL_TYPES


def is_group_channel(channel_type: Any) -> bool:
    return str(channel_type or "").strip().lower() in GROUP_CHANNEL_TYPES


def is_chat_channel(channel_type: Any) -> bool:
    return is_direct_channel(channel_type) or is_group_channel(channel_type)


class InboundEnvelope(BaseModel):
    """Normalised inbound event delivered to :meth:`BotActor.ingest_event`."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    channel_type: Literal[
        "cli",
        "catchat_direct",
        "catchat_group",
        "clawchat_dm",
        "clawchat_direct",
        "clawchat_group",
        "feed",
        "onebot",
    ] = "cli"
    channel_id: str = ""
    channel_label: str = ""
    event_type: str | None = None
    external_msg_id: str | None = None
    sender_type: Literal["user", "bot", "system"] = "user"
    sender_id: str = "system"
    sender_name: str = ""
    text: str = ""
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    was_mentioned: bool = False
    is_mandatory_reply: bool = False
    is_direct_addressed: bool = False
    meta: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        data = dict(value)
        if "channel" in data and "channel_type" not in data:
            data["channel_type"] = data.get("channel")
        direct = bool(data.get("is_direct_addressed", False))
        if direct:
            data.setdefault("is_mandatory_reply", True)
            data.setdefault("was_mentioned", True)
        return data

    @property
    def channel(self) -> str:
        return self.channel_type


class ChannelAdapter(ABC):
    """Minimal adapter protocol defined in 接口设计文档 §6."""

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...

    @abstractmethod
    async def send_text(
        self,
        channel_id: str,
        text: str,
        *,
        reply_to_id: str | None = None,
        image_path: str | None = None,
        client_nonce: str | None = None,
    ) -> dict[str, Any]: ...

    async def send_file(
        self,
        channel_id: str,
        file_path: str,
        text: str = "",
        reply_to_message_id: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool = False,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def send_image(
        self,
        channel_id: str,
        image_path: str,
        text: str = "",
        reply_to_message_id: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool = False,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def update_signature(self, signature: str) -> dict[str, Any]:
        raise NotImplementedError

    async def send_card(
        self,
        channel_id: str,
        card: dict[str, Any],
        text: str = "",
        reply_to_id: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool = False,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def update_status(self, emoji: str, text: str) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    async def set_typing(self, channel_id: str, is_typing: bool) -> None: ...

    @abstractmethod
    async def get_channel_state(self, channel_id: str) -> dict[str, Any]: ...

    # Optional capabilities.  They are deliberately concrete defaults so
    # minimal test doubles only need the five abstract methods above.

    async def list_feed_posts(
        self, limit: int = 20, tag: str | None = None
    ) -> Any:
        raise NotImplementedError

    async def read_feed_post(self, post_id: str) -> Any:
        raise NotImplementedError

    async def create_feed_post(
        self,
        content: str,
        tags: list[str] | None = None,
        image_path: str | None = None,
        image_paths: list[str] | None = None,
    ) -> Any:
        raise NotImplementedError

    async def reply_feed_post(
        self,
        post_id: str,
        content: str,
        parent_reply_id: str | None = None,
    ) -> Any:
        raise NotImplementedError

    async def like_feed_post(self, post_id: str) -> Any:
        raise NotImplementedError

    async def get_conversations(self) -> list[dict[str, Any]]:
        return []

    async def resolve_channel_alias(self, alias: str) -> Any:
        return None

    # Stage 2 world-state contract.  Concrete adapters opt in by overriding
    # these; unsupported channels simply raise NotImplementedError.
    async def get_world_view(self, timezone: str | None = None) -> Any:
        raise NotImplementedError

    async def update_my_presence(
        self,
        payload: Mapping[str, Any] | None = None,
        *,
        leave_mode: str | None = None,
        scene_action: str | None = None,
        visibility: str | None = None,
        movement_state: str | None = None,
        destination: str | None = None,
        **kwargs: Any,
    ) -> Any:
        raise NotImplementedError

    async def propose_activity(
        self, payload: Mapping[str, Any] | None = None, **kwargs: Any
    ) -> Any:
        raise NotImplementedError

    async def respond_proposal(
        self,
        proposal_id: Any = None,
        decision: Any = None,
        *,
        arrived: bool = True,
        **kwargs: Any,
    ) -> Any:
        raise NotImplementedError

    async def note_user_presence(
        self,
        payload: Mapping[str, Any] | None = None,
        *,
        presence_action: str | None = None,
        destination: str | None = None,
        **kwargs: Any,
    ) -> Any:
        raise NotImplementedError

    async def get_world_config(self) -> Any:
        raise NotImplementedError

    async def get_world_places(self) -> Any:
        raise NotImplementedError

    async def resolve_world_place(
        self,
        payload: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        raise NotImplementedError

    async def merge_world_place_alias(
        self,
        payload: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        raise NotImplementedError

    async def report_world_event(
        self,
        payload: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        raise NotImplementedError

    async def end_world_event(
        self,
        event_id: Any = None,
        **kwargs: Any,
    ) -> Any:
        raise NotImplementedError


class CLIChannelAdapter(ChannelAdapter):
    """In-process adapter for terminal turns (standalone or local bus attach)."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.started = False

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.started = False

    async def send_text(
        self,
        channel_id: str,
        text: str,
        *,
        reply_to_id: str | None = None,
        image_path: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool | None = None,
    ) -> dict[str, Any]:
        del is_autonomous
        message_id = f"cli-{uuid.uuid4().hex}"
        record = {
            "id": message_id,
            "channel_id": channel_id,
            "text": text,
            "reply_to_id": reply_to_id,
            "image_path": image_path,
            "client_nonce": client_nonce,
        }
        self.sent.append(record)
        return {
            "ok": True,
            "id": message_id,
            "message": {"id": message_id, "text": text, "channelId": channel_id},
        }

    async def send_file(
        self,
        channel_id: str,
        file_path: str,
        text: str = "",
        reply_to_message_id: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool = False,
    ) -> dict[str, Any]:
        del is_autonomous, client_nonce
        message_id = f"cli-file-{uuid.uuid4().hex}"
        record = {
            "id": message_id,
            "channel_id": channel_id,
            "text": text,
            "file_path": file_path,
            "reply_to_message_id": reply_to_message_id,
        }
        self.sent.append(record)
        return {
            "ok": True,
            "id": message_id,
            "message": {"id": message_id, "text": text, "channelId": channel_id},
        }

    async def send_image(
        self,
        channel_id: str,
        image_path: str,
        text: str = "",
        reply_to_message_id: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool = False,
    ) -> dict[str, Any]:
        del is_autonomous, client_nonce
        message_id = f"cli-image-{uuid.uuid4().hex}"
        record = {
            "id": message_id,
            "channel_id": channel_id,
            "text": text,
            "image_path": image_path,
            "reply_to_message_id": reply_to_message_id,
        }
        self.sent.append(record)
        return {
            "ok": True,
            "id": message_id,
            "message": {"id": message_id, "text": text, "channelId": channel_id},
        }

    async def send_card(
        self,
        channel_id: str,
        card: dict[str, Any],
        text: str = "",
        reply_to_id: str | None = None,
        client_nonce: str | None = None,
        is_autonomous: bool = False,
    ) -> dict[str, Any]:
        """Return a local readable summary receipt for terminal turns."""

        del is_autonomous
        card_type = ""
        title = ""
        if isinstance(card, dict):
            card_type = str(
                card.get("cardType") or card.get("card_type") or ""
            ).strip()
            title = str(card.get("title") or "").strip()
        prefix = {
            "poll": "投票",
            "checklist": "清单",
            "comparison": "对比",
        }.get(card_type, "卡片")
        summary = str(text or "").strip() or (
            f"[{prefix}] {title}" if title else f"[{prefix}]"
        )
        message_id = f"cli-card-{uuid.uuid4().hex}"
        record = {
            "id": message_id,
            "channel_id": channel_id,
            "type": "card",
            "card": card if isinstance(card, dict) else {},
            "text": summary,
            "reply_to_id": reply_to_id,
            "client_nonce": client_nonce,
        }
        self.sent.append(record)
        return {
            "ok": True,
            "id": message_id,
            "local": True,
            "card_type": card_type,
            "text": summary,
            "message": {
                "id": message_id,
                "text": summary,
                "channelId": channel_id,
                "type": "card",
            },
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


__all__ = [
    "CHANNEL_DIRECT",
    "CHANNEL_GROUP",
    "DIRECT_CHANNEL_TYPES",
    "GROUP_CHANNEL_TYPES",
    "CLIChannelAdapter",
    "ChannelAdapter",
    "InboundEnvelope",
    "is_chat_channel",
    "is_direct_channel",
    "is_group_channel",
]
