"""Zero-UUID chat tools and turn-level send guard helpers."""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import time
import uuid
from collections.abc import Mapping
from typing import Any

from ..channels.base import (
    CHANNEL_DIRECT,
    CHANNEL_GROUP,
    is_chat_channel,
    is_direct_channel,
    is_group_channel,
)
from ..think_scrubber import scrub_outbound_text
from .filesystem import resolve_workspace_file


class _CardInputError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _CardLeakError(Exception):
    pass


def _maybe_adapter_result_error(result: Any) -> dict[str, Any] | None:
    if not isinstance(result, Mapping):
        return None
    if result.get("ok") is False:
        return dict(result)
    if "error" in result and not result.get("ok") and "message" not in result:
        return dict(result)
    if "error" in result and result.get("ok") is False:
        return dict(result)
    return None


def _extract_message_id(result: Any) -> str | None:
    if not isinstance(result, Mapping):
        return None
    message = result.get("message")
    if isinstance(message, Mapping) and message.get("id"):
        return str(message["id"])
    for key in ("id", "messageId", "message_id"):
        if result.get(key):
            return str(result[key])
    return None


def _extract_message_created_at(result: Any) -> int | None:
    if result is None:
        return None
    candidates: list[Any] = []
    if isinstance(result, Mapping):
        message = result.get("message")
        if isinstance(message, Mapping):
            candidates.extend(
                [
                    message.get("createdAt"),
                    message.get("created_at"),
                ]
            )
        candidates.extend(
            [
                result.get("createdAt"),
                result.get("created_at"),
            ]
        )
        send_result = result.get("send_result")
        if isinstance(send_result, Mapping):
            candidates.extend(
                [
                    send_result.get("createdAt"),
                    send_result.get("created_at"),
                ]
            )
            nested_message = send_result.get("message")
            if isinstance(nested_message, Mapping):
                candidates.extend(
                    [
                        nested_message.get("createdAt"),
                        nested_message.get("created_at"),
                    ]
                )
    else:
        message = getattr(result, "message", None)
        if message is not None:
            candidates.extend(
                [
                    getattr(message, "createdAt", None),
                    getattr(message, "created_at", None),
                    message.get("createdAt")
                    if isinstance(message, Mapping)
                    else None,
                    message.get("created_at")
                    if isinstance(message, Mapping)
                    else None,
                ]
            )
        candidates.extend(
            [
                getattr(result, "createdAt", None),
                getattr(result, "created_at", None),
            ]
        )
    for candidate in candidates:
        if candidate is None or isinstance(candidate, bool):
            continue
        try:
            value = int(candidate)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return None


def _normalize_alias(alias: str) -> str:
    text = str(alias or "").strip().lower()
    for ch in "「」『』【】[]()（）\"'“”‘’:：":
        text = text.replace(ch, "")
    return " ".join(text.split())


def _parse_alias_intent(alias: str) -> tuple[str | None, str]:
    """Split an explicit direct/group intent prefix from an alias.

    Returns ``(explicit_kind, normalized_remainder)`` where ``explicit_kind``
    is ``"direct"``, ``"group"`` or ``None``.  The prefix is inspected BEFORE
    stripping, so ``私聊「用户」`` / ``群聊「测试群」`` retain their intent and
    can never fall through to the wrong conversation type.
    """

    text = str(alias or "").strip()
    lowered = text.lower()
    explicit_kind: str | None = None
    remainder = text
    if lowered.startswith("chat with "):
        explicit_kind = "direct"
        remainder = text[len("chat with ") :]
    elif lowered == "dm" or (
        lowered.startswith("dm")
        and len(lowered) > 2
        and lowered[2] in " \t\n:：-_,，/「」『』【】[]()（）\"'“”‘’"
    ):
        explicit_kind = "direct"
        remainder = text[2:]
    else:
        for prefix in ("群聊", "私聊", "好友", "群"):
            if text.startswith(prefix):
                explicit_kind = "group" if prefix in {"群聊", "群"} else "direct"
                remainder = text[len(prefix) :]
                break
    return explicit_kind, _normalize_alias(remainder)


def _conversation_kind(conv: Mapping[str, Any] | None) -> str | None:
    if not conv:
        return None
    raw = str(conv.get("type") or conv.get("channelType") or "").strip().lower()
    if raw == "group" or is_group_channel(raw):
        return "group"
    if raw in {"direct", "dm"} or is_direct_channel(raw):
        return "direct"
    return None


def _member_names(member: Mapping[str, Any]) -> list[str]:
    profiles: list[Any] = [member]
    profile = member.get("profile")
    if isinstance(profile, Mapping):
        profiles.insert(0, profile)
    names: list[str] = []
    for item in profiles:
        if not isinstance(item, Mapping):
            continue
        for key in ("displayName", "name", "username", "accountId"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                names.append(value)
    return names


def _member_id(member: Mapping[str, Any]) -> str:
    profile = member.get("profile")
    if isinstance(profile, Mapping):
        return str(profile.get("id") or "")
    return str(member.get("id") or "")


def _conversation_candidate(conv: Mapping[str, Any]) -> dict[str, Any]:
    kind = _conversation_kind(conv) or ""
    return {
        "id": str(conv.get("id") or ""),
        "type": kind,
        "channel_type": _channel_type_from_conv(conv) or "",
        "title": str(conv.get("title") or ""),
        "label": _conv_label(conv, ""),
    }


def _match_conversation(
    conversations: list[dict[str, Any]], alias: str, self_bot_id: str | None = None
) -> dict[str, Any] | None:
    explicit_kind, wanted = _parse_alias_intent(alias)
    if not wanted:
        return None
    best_by_key: dict[str, tuple[int, dict[str, Any]]] = {}
    for index, conv in enumerate(conversations):
        if not isinstance(conv, Mapping):
            continue
        kind = _conversation_kind(conv)
        if explicit_kind is not None and kind != explicit_kind:
            continue
        conv_id = str(conv.get("id") or "")
        score = 0
        if conv_id and _normalize_alias(conv_id) == wanted:
            score = max(score, 120)
        # Group conversations may only match by title/id; member matching is
        # reserved for direct conversations to prevent private DMs leaking
        # into a group that happens to contain the same member.
        title = str(conv.get("title") or "")
        if title:
            norm_title = _normalize_alias(title)
            if norm_title == wanted:
                score = max(score, 100)
            elif wanted in norm_title or norm_title in wanted:
                score = max(score, 60)
        if kind == "direct":
            members = conv.get("members")
            if isinstance(members, list):
                for member in members:
                    if not isinstance(member, Mapping):
                        continue
                    member_id = _member_id(member)
                    if self_bot_id and member_id and member_id == str(self_bot_id):
                        continue
                    for name in _member_names(member):
                        norm_name = _normalize_alias(name)
                        if not norm_name:
                            continue
                        if norm_name == wanted:
                            score = max(score, 90)
                        elif wanted in norm_name:
                            score = max(score, 50)
        if not score:
            continue
        key = conv_id or f"__index_{index}__"
        previous = best_by_key.get(key)
        if previous is None or score > previous[0]:
            best_by_key[key] = (score, dict(conv))
    if not best_by_key:
        return None
    top_score = max(score for score, _conv in best_by_key.values())
    top = [
        conv
        for score, conv in best_by_key.values()
        if score == top_score
    ]
    if len(top) > 1:
        return {
            "ok": False,
            "error": "ambiguous_channel",
            "message": (
                f"频道别名「{alias}」匹配到多个同名会话，"
                "请明确指定是私聊还是群聊，或使用更准确的名称。"
            ),
            "alias": str(alias),
            "candidates": [_conversation_candidate(conv) for conv in top],
        }
    return top[0]


def _channel_type_from_conv(conv: Mapping[str, Any] | None) -> str | None:
    if not conv:
        return None
    raw = str(conv.get("type") or conv.get("channelType") or "").lower()
    if raw == "group" or is_group_channel(raw):
        return CHANNEL_GROUP
    if raw in {"direct", "dm"} or is_direct_channel(raw):
        return CHANNEL_DIRECT
    return None


def _conv_label(
    conv: Mapping[str, Any] | None,
    fallback: str,
    self_bot_id: str | None = None,
) -> str:
    if not conv:
        return fallback
    title = conv.get("title")
    raw_type = str(conv.get("type") or "").lower()
    if raw_type == "group" or is_group_channel(raw_type):
        return f"群聊「{title}」" if title else fallback
    if title:
        return str(title) if str(title).startswith(("群聊", "私聊")) else f"私聊「{title}」"
    members = conv.get("members")
    if isinstance(members, list):
        for member in members:
            if not isinstance(member, Mapping):
                continue
            member_id = _member_id(member)
            if self_bot_id and member_id and member_id == str(self_bot_id):
                continue
            profile = member.get("profile")
            if isinstance(profile, Mapping):
                name = profile.get("displayName")
            else:
                name = member.get("displayName") or member.get("name")
            if name:
                return f"私聊「{name}」"
    return fallback


class ChatTools:
    """Chat-facing tools bound to a bot actor and the active TurnContext."""

    DEFAULT_IMAGE_DEDUP_WINDOW_SECONDS = 300.0

    def __init__(
        self,
        actor: Any | None = None,
        *,
        workspace: Any | None = None,
        store: Any | None = None,
        bot_config: Any | None = None,
        adapters: dict[str, Any] | None = None,
        get_adapter: Any | None = None,
        image_dedup_window_seconds: float = DEFAULT_IMAGE_DEDUP_WINDOW_SECONDS,
        clock: Any | None = None,
    ) -> None:
        self.actor = actor
        self._workspace_override = workspace
        self._store_override = store
        self._bot_config_override = bot_config
        self._adapters_override = adapters
        self._get_adapter_cb = get_adapter
        self._image_dedup_window_seconds = max(0.0, float(image_dedup_window_seconds))
        self._clock = clock or time.monotonic
        # (channel_id, content_hash) -> (last_resolved_path, sent_monotonic_ts)
        self._recent_sent_images: dict[
            tuple[str, str], tuple[str, float]
        ] = {}

    @staticmethod
    def _image_content_hash(resolved_path: str) -> str:
        hasher = hashlib.sha256()
        try:
            with open(resolved_path, "rb") as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    hasher.update(chunk)
            return f"sha256:{hasher.hexdigest()}"
        except OSError:
            try:
                st = os.stat(resolved_path)
                return f"stat:{resolved_path}:{int(st.st_size)}:{int(st.st_mtime_ns)}"
            except OSError:
                return f"path:{resolved_path}"

    @classmethod
    def _image_fingerprint(cls, resolved_path: str) -> str:
        return cls._image_content_hash(resolved_path)

    def _prune_recent_sent_images(self, now: float) -> None:
        window = self._image_dedup_window_seconds
        if window <= 0.0:
            self._recent_sent_images.clear()
            return
        expired = [
            key
            for key, (_path, sent_ts) in self._recent_sent_images.items()
            if (now - sent_ts) >= window
        ]
        for key in expired:
            self._recent_sent_images.pop(key, None)

    def _is_duplicate_image(self, channel_id: str, resolved_path: str) -> bool:
        if self._image_dedup_window_seconds <= 0.0:
            return False
        now = float(self._clock())
        self._prune_recent_sent_images(now)
        content_hash = self._image_content_hash(resolved_path)
        key = (str(channel_id), content_hash)
        entry = self._recent_sent_images.get(key)
        if entry is None:
            return False
        _prev_path, sent_ts = entry
        if (now - sent_ts) >= self._image_dedup_window_seconds:
            self._recent_sent_images.pop(key, None)
            return False
        return True

    def _record_sent_image(self, channel_id: str, resolved_path: str) -> None:
        if self._image_dedup_window_seconds <= 0.0:
            return
        now = float(self._clock())
        self._prune_recent_sent_images(now)
        content_hash = self._image_content_hash(resolved_path)
        self._recent_sent_images[(str(channel_id), content_hash)] = (
            resolved_path,
            now,
        )

    # ------------------------------------------------------------------
    # Dependency accessors
    # ------------------------------------------------------------------
    @property
    def workspace(self) -> Any:
        if self.actor is not None and hasattr(self.actor, "workspace"):
            return self.actor.workspace
        return self._workspace_override

    @property
    def store(self) -> Any:
        if self.actor is not None and hasattr(self.actor, "store"):
            return self.actor.store
        return self._store_override

    @property
    def bot_config(self) -> Any:
        if self.actor is not None and hasattr(self.actor, "bot_config"):
            return self.actor.bot_config
        return self._bot_config_override

    def _bot_id(self) -> str:
        cfg = self.bot_config
        return str(getattr(cfg, "id", "bot") or "bot")

    def _display_name(self) -> str:
        cfg = self.bot_config
        return str(
            getattr(cfg, "display_name", None)
            or getattr(cfg, "id", None)
            or "Bot"
        )

    def _adapter_for(self, channel_type: str, channel_id: str | None = None) -> Any:
        if self._get_adapter_cb is not None:
            adapter = self._get_adapter_cb(channel_type, channel_id)
            if adapter is not None:
                return adapter
        if self.actor is not None and hasattr(self.actor, "get_adapter"):
            adapter = self.actor.get_adapter(channel_type, channel_id)
            if adapter is not None:
                return adapter
        adapters = (
            getattr(self.actor, "adapters", None)
            if self.actor is not None
            else self._adapters_override
        ) or {}
        if channel_id and channel_id in adapters:
            return adapters[channel_id]
        if channel_type in adapters:
            return adapters[channel_type]
        if is_chat_channel(channel_type) or str(channel_type).startswith(
            ("catchat", "clawchat")
        ):
            for key in ("catchat", "clawchat"):
                if key in adapters:
                    return adapters[key]
        if channel_type == "feed":
            for key in ("feed", "catchat", "clawchat"):
                if key in adapters:
                    return adapters[key]
        if len(adapters) == 1:
            return next(iter(adapters.values()))
        return None

    def _conversation_kind_for_ctx(self, ctx: Any) -> str:
        for attr in ("conversation_kind", "conversationKind", "channel_kind"):
            value = getattr(ctx, attr, None)
            if str(value or "").strip():
                return str(value).strip().lower()
        social = getattr(ctx, "social_context", None)
        if isinstance(social, Mapping):
            for key in (
                "conversation_kind",
                "conversationKind",
                "channel_kind",
            ):
                value = social.get(key)
                if str(value or "").strip():
                    return str(value).strip().lower()
        events = getattr(ctx, "batch_events", None)
        if isinstance(events, list):
            for event in reversed(events):
                meta: Any = None
                if isinstance(event, Mapping):
                    meta = event.get("meta") or event.get("meta_json")
                else:
                    meta = getattr(event, "meta", None) or getattr(
                        event, "meta_json", None
                    )
                if isinstance(meta, str) and meta.strip():
                    try:
                        parsed = json.loads(meta)
                    except (TypeError, ValueError):
                        parsed = None
                    meta = parsed
                if not isinstance(meta, Mapping):
                    continue
                for key in ("conversation_kind", "conversationKind"):
                    value = meta.get(key)
                    if str(value or "").strip():
                        return str(value).strip().lower()
        channel_type = str(getattr(ctx, "channel_type", "") or "")
        channel_id = str(getattr(ctx, "channel_id", "") or "")
        adapter = self._adapter_for(channel_type, channel_id)
        kinds = getattr(adapter, "_conversation_kinds", None)
        if isinstance(kinds, Mapping) and channel_id:
            value = kinds.get(channel_id)
            if str(value or "").strip():
                return str(value).strip().lower()
        return ""

    def _is_ordinary_group_ctx(self, ctx: Any) -> bool:
        if not is_group_channel(getattr(ctx, "channel_type", None)):
            return False
        return self._conversation_kind_for_ctx(ctx) != "world"

    def _audit(self, event_type: str, ctx: Any, detail: dict[str, Any]) -> None:
        store = self.store
        if store is None:
            return
        try:
            store.record_audit(
                event_type,
                channel_type=getattr(ctx, "channel_type", None),
                channel_id=getattr(ctx, "channel_id", None),
                detail=detail,
            )
        except Exception:  # noqa: BLE001, S110 - audit must never crash tool call
            pass

    @staticmethod
    def _ensure_ctx(ctx: Any, actor: Any = None) -> Any:
        if ctx is not None:
            return ctx
        if actor is not None:
            current = getattr(actor, "current_turn_context", None)
            if current is not None:
                return current
        from ..tool_registry import TurnContext

        return TurnContext(
            channel_type="cli",
            channel_id="terminal",
            channel_label="终端 CLI",
            mandatory_reply=True,
        )

    # ------------------------------------------------------------------
    # Adapter invocation helpers
    # ------------------------------------------------------------------
    @staticmethod
    async def _call_freshness_checker(checker: Any, ctx: Any, text: str) -> bool:
        try:
            signature = inspect.signature(checker)
            positional = [
                param
                for param in signature.parameters.values()
                if param.kind
                in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                )
            ]
            has_varargs = any(
                param.kind == inspect.Parameter.VAR_POSITIONAL
                for param in signature.parameters.values()
            )
            if has_varargs or len(positional) >= 2:
                first_name = positional[0].name.lower() if positional else ""
                if "text" in first_name or "content" in first_name:
                    result = checker(text, ctx)
                else:
                    result = checker(ctx, text)
            elif len(positional) == 1:
                name = positional[0].name.lower()
                if "ctx" in name or "context" in name or "turn" in name:
                    result = checker(ctx)
                else:
                    result = checker(text)
            else:
                result = checker()
            if inspect.isawaitable(result):
                result = await result
            return bool(result)
        except Exception:  # noqa: BLE001 - fail open? safer fail closed on error
            return False

    @staticmethod
    async def _adapter_send(
        adapter: Any,
        channel_id: str,
        text: str,
        *,
        reply_to_id: str | None,
        image_path: str | None,
        client_nonce: str,
        is_autonomous: bool | None,
    ) -> Any:
        kwargs: dict[str, Any] = {
            "reply_to_id": reply_to_id,
            "image_path": image_path,
            "client_nonce": client_nonce,
        }
        if is_autonomous is not None:
            accepts = False
            try:
                signature = inspect.signature(adapter.send_text)
                accepts = "is_autonomous" in signature.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD
                    for p in signature.parameters.values()
                )
            except (TypeError, ValueError):
                accepts = False
            if accepts:
                kwargs["is_autonomous"] = is_autonomous
        result = adapter.send_text(channel_id, text, **kwargs)
        if inspect.isawaitable(result):
            result = await result
        return result

    @staticmethod
    async def _adapter_send_card(
        adapter: Any,
        channel_id: str,
        card: dict[str, Any],
        *,
        text: str,
        reply_to_id: str | None,
        client_nonce: str,
        is_autonomous: bool | None,
    ) -> Any:
        sender = getattr(adapter, "send_card", None)
        if not callable(sender):
            raise NotImplementedError("adapter does not support send_card")
        kwargs: dict[str, Any] = {
            "text": text,
            "reply_to_id": reply_to_id,
            "client_nonce": client_nonce,
        }
        if is_autonomous is not None:
            try:
                signature = inspect.signature(sender)
                accepts = (
                    "is_autonomous" in signature.parameters
                    or any(
                        param.kind == inspect.Parameter.VAR_KEYWORD
                        for param in signature.parameters.values()
                    )
                )
            except (TypeError, ValueError):
                accepts = True
            if accepts:
                kwargs["is_autonomous"] = is_autonomous
        try:
            result = sender(channel_id, card, **kwargs)
        except TypeError:
            result = sender(
                channel_id,
                card,
                text=text,
                client_nonce=client_nonce,
            )
        if inspect.isawaitable(result):
            result = await result
        return result

    @staticmethod
    async def _adapter_send_file(
        adapter: Any,
        channel_id: str,
        file_path: str,
        *,
        text: str,
        reply_to_id: str | None,
        client_nonce: str,
        is_autonomous: bool | None,
    ) -> Any:
        sender = getattr(adapter, "send_file", None)
        if not callable(sender):
            return {
                "ok": False,
                "error": "send_file_unsupported",
                "message": "adapter does not support send_file",
            }
        kwargs: dict[str, Any] = {
            "text": text,
            "reply_to_message_id": reply_to_id,
            "client_nonce": client_nonce,
        }
        if is_autonomous is not None:
            try:
                signature = inspect.signature(sender)
                accepts = "is_autonomous" in signature.parameters or any(
                    param.kind == inspect.Parameter.VAR_KEYWORD
                    for param in signature.parameters.values()
                )
            except (TypeError, ValueError):
                accepts = True
            if accepts:
                kwargs["is_autonomous"] = is_autonomous
        try:
            result = sender(channel_id, file_path, **kwargs)
        except TypeError:
            try:
                result = sender(
                    channel_id,
                    file_path,
                    text=text,
                    reply_to_message_id=reply_to_id,
                    client_nonce=client_nonce,
                )
            except TypeError:
                result = sender(channel_id, file_path, text)
        if inspect.isawaitable(result):
            result = await result
        return result

    @staticmethod
    async def _adapter_send_image(
        adapter: Any,
        channel_id: str,
        image_path: str,
        *,
        text: str,
        reply_to_id: str | None,
        client_nonce: str,
        is_autonomous: bool | None,
    ) -> Any:
        sender = getattr(adapter, "send_image", None)
        if callable(sender):
            kwargs: dict[str, Any] = {
                "text": text,
                "reply_to_message_id": reply_to_id,
                "client_nonce": client_nonce,
            }
            if is_autonomous is not None:
                try:
                    signature = inspect.signature(sender)
                    accepts = "is_autonomous" in signature.parameters or any(
                        param.kind == inspect.Parameter.VAR_KEYWORD
                        for param in signature.parameters.values()
                    )
                except (TypeError, ValueError):
                    accepts = True
                if accepts:
                    kwargs["is_autonomous"] = is_autonomous
            try:
                try:
                    result = sender(channel_id, image_path, **kwargs)
                except TypeError:
                    try:
                        result = sender(
                            channel_id,
                            image_path,
                            text=text,
                            reply_to_message_id=reply_to_id,
                            client_nonce=client_nonce,
                        )
                    except TypeError:
                        result = sender(channel_id, image_path, text)
                if inspect.isawaitable(result):
                    result = await result
                return result
            except NotImplementedError:
                pass
        return await ChatTools._adapter_send(
            adapter,
            channel_id,
            text,
            reply_to_id=reply_to_id,
            image_path=image_path,
            client_nonce=client_nonce,
            is_autonomous=is_autonomous,
        )

    @staticmethod
    def _append_self_sent(
        store: Any,
        bot_id: str,
        display_name: str,
        *,
        channel_type: str,
        channel_id: str,
        channel_label: str,
        content: str,
        message_id: str | None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        if store is None:
            return
        try:
            store.append_event(
                channel_type=channel_type,
                channel_id=channel_id,
                channel_label=channel_label,
                role="assistant",
                sender_type="self",
                sender_id=bot_id,
                sender_name=display_name,
                content=content,
                external_msg_id=message_id,
                visibility="self_sent",
                meta=meta or {},
            )
        except Exception:  # noqa: BLE001, S110 - recording failure must not undo send
            pass

    # ------------------------------------------------------------------
    # Tools
    # ------------------------------------------------------------------
    def _scene_event_world_tools(self) -> Any:
        from .world_tools import WorldTools

        actor = self.actor
        existing = getattr(actor, "world_tools", None) if actor is not None else None
        if existing is not None and callable(
            getattr(existing, "_resolve_targets", None)
        ) and callable(getattr(existing, "_invoke_adapter", None)):
            return existing
        runtime_config = (
            getattr(actor, "runtime_config", None)
            if actor is not None
            else None
        )
        return WorldTools(
            actor,
            workspace=self.workspace,
            store=self.store,
            bot_config=self.bot_config,
            adapters=self._adapters_override,
            get_adapter=self._get_adapter_cb,
            runtime_config=runtime_config,
            chat_tools=self,
        )

    @staticmethod
    def _scene_target_list(value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value.strip()] if value.strip() else []
        if isinstance(value, (list, tuple, set)):
            return [
                str(item).strip()
                for item in value
                if str(item or "").strip()
            ]
        return [str(value).strip()] if str(value or "").strip() else []

    async def _resolve_scene_event_targets(
        self, ctx: Any, targets: Any
    ) -> list[str]:
        raw_targets = self._scene_target_list(targets)
        if not raw_targets:
            return []
        world_tools = self._scene_event_world_tools()
        resolver = getattr(world_tools, "_resolve_targets", None)
        resolved: Any = []
        if callable(resolver):
            try:
                resolved = resolver(ctx, raw_targets)
                if inspect.isawaitable(resolved):
                    resolved = await resolved
            except Exception:  # noqa: BLE001 - best effort resolution
                resolved = []
        keys: list[str] = []
        if isinstance(resolved, list):
            for item in resolved:
                if not isinstance(item, Mapping):
                    continue
                actor_type = str(
                    item.get("actorType")
                    or item.get("actor_type")
                    or ""
                ).strip().lower()
                actor_id = str(
                    item.get("actorId")
                    or item.get("actor_id")
                    or ""
                ).strip()
                if not actor_type or not actor_id:
                    continue
                key = f"{actor_type}:{actor_id}"
                if key not in keys:
                    keys.append(key)
        if not keys:
            for raw in raw_targets:
                text = str(raw or "").strip()
                if ":" in text:
                    actor_type, actor_id = text.split(":", 1)
                    actor_type = actor_type.strip().lower()
                    actor_id = actor_id.strip()
                    if actor_type in {"user", "bot"} and actor_id:
                        key = f"{actor_type}:{actor_id}"
                        if key not in keys:
                            keys.append(key)
        return keys

    @staticmethod
    def _world_event_occurred_at(ctx: Any) -> int:
        raw: Any = getattr(ctx, "occurred_at", None)
        if raw is None:
            social = getattr(ctx, "social_context", None)
            if isinstance(social, Mapping):
                raw = (
                    social.get("occurredAt")
                    or social.get("occurred_at")
                    or social.get("nowMs")
                    or social.get("now_ms")
                )
        if raw is not None:
            try:
                value = int(raw)
                if value > 0:
                    return value
            except (TypeError, ValueError):
                pass
        return int(time.time() * 1000)

    async def _invoke_scene_event_adapter(
        self,
        ctx: Any,
        method_name: str,
        fields: dict[str, Any],
    ) -> Any:
        from .world_tools import _with_snake_aliases

        world_tools = self._scene_event_world_tools()
        invoke = getattr(world_tools, "_invoke_adapter", None)
        if not callable(invoke):
            return None
        try:
            result = invoke(
                ctx,
                method_name,
                _with_snake_aliases(fields),
            )
            if inspect.isawaitable(result):
                result = await result
            return result
        except Exception as exc:  # noqa: BLE001 - world event best effort
            self._audit(
                "error",
                ctx,
                {
                    "tool": "send_reply",
                    "world_event": method_name,
                    "message": str(exc),
                },
            )
            return None

    async def send_reply(
        self,
        text: str,
        ctx: Any = None,
        reply_to_index: int | None = None,
        image_path: str | None = None,
        file_path: str | None = None,
        scene_action: str | None = None,
        scene_action_targets: Any = None,
        scene_action_kind: str | None = None,
        end_world_event_id: str | None = None,
    ) -> dict[str, Any]:
        ctx = self._ensure_ctx(ctx, self.actor)
        raw_text = "" if text is None else str(text)
        raw_scene_action = " ".join(str(scene_action or "").split()).strip()
        scene_action_clean = ""
        scene_action_suppressed = False
        scene_action_suppressed_reason: str | None = None
        scene_action_stripped_think = False
        if raw_scene_action:
            scene_scrub = scrub_outbound_text(raw_scene_action)
            if scene_scrub.clean_text is None:
                scene_action_suppressed = True
                scene_action_suppressed_reason = scene_scrub.suppressed_reason
                self._audit(
                    "leak_suppressed",
                    ctx,
                    {
                        "tool": "send_reply",
                        "field": "scene_action",
                        "reason": scene_scrub.suppressed_reason,
                        "stripped_think": scene_scrub.stripped_think,
                    },
                )
            else:
                scene_action_clean = scene_scrub.clean_text.strip()
                scene_action_stripped_think = bool(scene_scrub.stripped_think)
        end_event_id = str(end_world_event_id or "").strip()
        has_image = bool(image_path is not None and str(image_path).strip())
        has_file = bool(file_path is not None and str(file_path).strip())
        ordinary_group_scene_blocked = False
        if (
            (scene_action_clean or end_event_id)
            and self._is_ordinary_group_ctx(ctx)
        ):
            ordinary_group_scene_blocked = True
            self._audit(
                "scene_action_disabled",
                ctx,
                {
                    "tool": "send_reply",
                    "has_scene_action": bool(scene_action_clean),
                    "has_end_event_id": bool(end_event_id),
                    "reason": "ordinary_group_scene_action_disabled",
                },
            )
            # The body still goes out; only the physical-scene fields vanish.
            scene_action_clean = ""
            scene_action_suppressed = False
            scene_action_suppressed_reason = None
            end_event_id = ""
        if not raw_text.strip() and scene_action_clean:
            raw_text = f"（{scene_action_clean}）"
        if (
            ordinary_group_scene_blocked
            and not raw_text.strip()
            and not has_image
            and not has_file
        ):
            return {
                "ok": False,
                "error": "scene_action_disabled_in_ordinary_group",
                "message": (
                    "普通群聊已禁用物理现场动作。请只发送普通文本；"
                    "如需更新位置或活动，请调用 update_my_presence。"
                ),
            }
        if has_image and has_file:
            return {
                "ok": False,
                "error": "conflicting_attachments",
                "message": "单条消息不能同时附带图片和文件",
            }
        scrub = scrub_outbound_text(raw_text)
        stripped_think = bool(scrub.stripped_think) or scene_action_stripped_think
        if scrub.clean_text is None:
            if (has_image or has_file) and not raw_text.strip():
                clean_text = ""
            elif scene_action_suppressed and not raw_text.strip():
                return {
                    "ok": False,
                    "error": "leak_suppressed",
                    "suppressed_reason": scene_action_suppressed_reason,
                }
            else:
                self._audit(
                    "leak_suppressed",
                    ctx,
                    {
                        "reason": scrub.suppressed_reason,
                        "stripped_think": scrub.stripped_think,
                    },
                )
                return {
                    "ok": False,
                    "error": "leak_suppressed",
                    "suppressed_reason": scrub.suppressed_reason,
                }
        else:
            clean_text = scrub.clean_text

        resolved_image_path: str | None = None
        if image_path is not None and str(image_path).strip():
            workspace = self.workspace or getattr(self.actor, "workspace", None)
            if workspace is None:
                message = "workspace is not configured for image_path validation"
                self._audit(
                    "error",
                    ctx,
                    {
                        "tool": "send_reply",
                        "error": "invalid_image_path",
                        "image_path": str(image_path),
                        "message": message,
                    },
                )
                return {
                    "ok": False,
                    "error": "invalid_image_path",
                    "message": message,
                }
            try:
                resolved_image_path = str(
                    resolve_workspace_file(workspace, str(image_path))
                )
            except Exception as exc:  # noqa: BLE001 - reject unsafe/missing files
                message = str(exc) or "invalid image path"
                self._audit(
                    "error",
                    ctx,
                    {
                        "tool": "send_reply",
                        "error": "invalid_image_path",
                        "image_path": str(image_path),
                        "message": message,
                    },
                )
                return {
                    "ok": False,
                    "error": "invalid_image_path",
                    "message": message,
                }

        resolved_file_path: str | None = None
        if has_file:
            workspace = self.workspace or getattr(self.actor, "workspace", None)
            if workspace is None:
                message = "workspace is not configured for file_path validation"
                self._audit(
                    "error",
                    ctx,
                    {
                        "tool": "send_reply",
                        "error": "invalid_file_path",
                        "file_path": str(file_path),
                        "message": message,
                    },
                )
                return {
                    "ok": False,
                    "error": "invalid_file_path",
                    "message": message,
                }
            try:
                resolved_file_path = str(
                    resolve_workspace_file(workspace, str(file_path))
                )
            except Exception as exc:  # noqa: BLE001 - reject unsafe/missing files
                message = str(exc) or "invalid file path"
                self._audit(
                    "error",
                    ctx,
                    {
                        "tool": "send_reply",
                        "error": "invalid_file_path",
                        "file_path": str(file_path),
                        "message": message,
                    },
                )
                return {
                    "ok": False,
                    "error": "invalid_file_path",
                    "message": message,
                }

        reply_to_id: str | None = None
        if reply_to_index is not None:
            index: int | None
            try:
                index = int(reply_to_index)
            except (TypeError, ValueError):
                index = None
            if index is not None and ctx is not None:
                mapping = getattr(ctx, "batch_index_to_msg_id", {}) or {}
                reply_to_id = mapping.get(index)
                if reply_to_id is None:
                    reply_to_id = mapping.get(str(index))  # type: ignore[arg-type]
            if reply_to_id is not None:
                reply_to_id = str(reply_to_id)

        if (
            not getattr(ctx, "mandatory_reply", False)
            and is_group_channel(getattr(ctx, "channel_type", None))
            and getattr(ctx, "freshness_checker", None) is not None
        ):
            fresh = await self._call_freshness_checker(
                ctx.freshness_checker, ctx, clean_text
            )
            if not fresh:
                if getattr(ctx, "declined", False):
                    return {
                        "ok": False,
                        "error": "duplicate_reply_suppressed",
                        "message": "群里刚有其他伙伴发了相近回复，本轮已自动静默避免复述",
                    }
                return {
                    "ok": False,
                    "error": "stale_context",
                    "message": "话题已经推进，放弃过时回复",
                }

        if resolved_image_path is not None:
            target_channel_id = str(getattr(ctx, "channel_id", "") or "")
            if self._is_duplicate_image(target_channel_id, resolved_image_path):
                self._audit(
                    "duplicate_image_suppressed",
                    ctx,
                    {
                        "tool": "send_reply",
                        "channel_id": target_channel_id,
                        "image_path": resolved_image_path,
                    },
                )
                return {
                    "ok": False,
                    "error": "duplicate_image_suppressed",
                    "message": (
                        "这张图片刚才已经发给当前会话了，无需重复发送；"
                        "如果只需补充文字说明，请不要附带 image_path。"
                    ),
                    "image_path": resolved_image_path,
                }

        adapter = self._adapter_for(
            str(getattr(ctx, "channel_type", "")),
            getattr(ctx, "channel_id", None),
        )
        if adapter is None:
            return {
                "ok": False,
                "error": "adapter_not_found",
                "message": f"no adapter for channel {getattr(ctx, 'channel_type', '')}",
            }
        nonce = uuid.uuid4().hex
        try:
            if resolved_file_path is not None:
                result = await self._adapter_send_file(
                    adapter,
                    str(getattr(ctx, "channel_id", "")),
                    resolved_file_path,
                    text=clean_text,
                    reply_to_id=reply_to_id,
                    client_nonce=nonce,
                    is_autonomous=not bool(
                        getattr(ctx, "mandatory_reply", False)
                    ),
                )
            else:
                result = await self._adapter_send(
                    adapter,
                    str(getattr(ctx, "channel_id", "")),
                    clean_text,
                    reply_to_id=reply_to_id,
                    image_path=resolved_image_path,
                    client_nonce=nonce,
                    is_autonomous=not bool(
                        getattr(ctx, "mandatory_reply", False)
                    ),
                )
        except Exception as exc:  # noqa: BLE001 - tool error is returned to LLM
            self._audit("error", ctx, {"tool": "send_reply", "message": str(exc)})
            return {"ok": False, "error": "send_failed", "message": str(exc)}
        error = _maybe_adapter_result_error(result)
        if error is not None:
            self._audit(
                "error",
                ctx,
                {"tool": "send_reply", "message": json.dumps(error, ensure_ascii=False)},
            )
            return error

        message_id = _extract_message_id(result)
        created_at_ms = _extract_message_created_at(result)
        if resolved_image_path is not None:
            self._record_sent_image(
                str(getattr(ctx, "channel_id", "") or ""),
                resolved_image_path,
            )
        ctx.sent_count = int(getattr(ctx, "sent_count", 0) or 0) + 1
        ctx.last_sent_text = clean_text
        ctx.last_sent_message_id = message_id
        ctx.last_sent_created_at = created_at_ms
        ctx.last_scene_action = scene_action_clean
        self._append_self_sent(
            self.store,
            self._bot_id(),
            self._display_name(),
            channel_type=str(getattr(ctx, "channel_type", "cli")),
            channel_id=str(getattr(ctx, "channel_id", "")),
            channel_label=str(getattr(ctx, "channel_label", "")),
            content=clean_text,
            message_id=message_id,
            meta={
                "reply_to_id": reply_to_id,
                "reply_to_index": reply_to_index,
                "client_nonce": nonce,
                **(
                    {"image_path": resolved_image_path}
                    if resolved_image_path is not None
                    else {}
                ),
                **(
                    {"file_path": resolved_file_path}
                    if resolved_file_path is not None
                    else {}
                ),
            },
        )
        response: dict[str, Any] = {
            "ok": True,
            "sent": True,
            "text": clean_text,
            "reply_to_id": reply_to_id,
            "message_id": message_id,
            "stripped_think": stripped_think,
        }
        if resolved_image_path is not None:
            response["image_path"] = resolved_image_path
        if resolved_file_path is not None:
            response["file_path"] = resolved_file_path
        if ordinary_group_scene_blocked:
            response["scene_action_ignored"] = True
            response["warning"] = (
                "当前是普通群聊，send_reply 的物理场景动作已禁用；未生成或结束"
                "任何世界现场事件，正文仍正常发送。位置或活动变化请用 "
                "update_my_presence 上报。"
            )
        if scene_action_clean or end_event_id or scene_action_suppressed:
            ctx.scene_action_reported = True
            event_result: Any = None
            if scene_action_clean:
                target_keys = await self._resolve_scene_event_targets(
                    ctx, scene_action_targets
                )
                kind_value = (
                    "instant"
                    if str(scene_action_kind or "").strip().lower()
                    == "instant"
                    else "ongoing"
                )
                occurred_at_value = (
                    created_at_ms
                    if created_at_ms is not None
                    else self._world_event_occurred_at(ctx)
                )
                fields: dict[str, Any] = {
                    "conversationId": str(
                        getattr(ctx, "channel_id", "") or ""
                    ),
                    "sourceMessageId": message_id,
                    "occurredAt": occurred_at_value,
                    "description": scene_action_clean,
                    "targetIds": target_keys,
                    "kind": kind_value,
                    "source": "tool",
                }
                if end_event_id:
                    fields["endEventIds"] = [end_event_id]
                event_result = await self._invoke_scene_event_adapter(
                    ctx, "report_world_event", fields
                )
            elif end_event_id:
                fields = {
                    "eventId": end_event_id,
                    "event_id": end_event_id,
                }
                event_result = await self._invoke_scene_event_adapter(
                    ctx, "end_world_event", fields
                )
            if event_result is not None:
                response["scene_event"] = event_result
        return response

    async def send_card(
        self,
        card_type: str,
        title: str,
        ctx: Any = None,
        description: str = "",
        options: Any = None,
        multi_select: bool = False,
        items: Any = None,
        columns: Any = None,
        subtitle: str = "",
        reply_to_index: int | None = None,
    ) -> dict[str, Any]:
        ctx = self._ensure_ctx(ctx, self.actor)
        stripped_think = False
        leak_info: dict[str, Any] = {}

        def clean_text(
            value: Any,
            field: str,
            *,
            required: bool = False,
            max_len: int | None = None,
        ) -> str:
            nonlocal stripped_think
            raw = "" if value is None else str(value)
            if not raw.strip():
                if required:
                    raise _CardInputError(
                        "invalid_card", f"{field} 不能为空"
                    )
                return ""
            scrub = scrub_outbound_text(raw)
            if scrub.stripped_think:
                stripped_think = True
            if scrub.clean_text is None:
                leak_info.update(
                    {
                        "field": field,
                        "reason": scrub.suppressed_reason,
                        "stripped_think": scrub.stripped_think,
                    }
                )
                raise _CardLeakError()
            cleaned = scrub.clean_text.strip()
            if not cleaned and required:
                raise _CardInputError("invalid_card", f"{field} 不能为空")
            if max_len is not None and len(cleaned) > max_len:
                raise _CardInputError(
                    "invalid_card",
                    f"{field} 不能超过 {max_len} 个字符",
                )
            return cleaned

        def parse_bool(value: Any, default: bool = False) -> bool:
            if value is None:
                return default
            if isinstance(value, bool):
                return value
            if isinstance(value, str):
                lowered = value.strip().lower()
                if lowered in {"1", "true", "yes", "on"}:
                    return True
                if lowered in {"0", "false", "no", "off", ""}:
                    return False
                raise _CardInputError(
                    "invalid_card", f"无效的布尔值：{value}"
                )
            return bool(value)

        try:
            type_name = str(card_type or "").strip().lower()
            if type_name not in {"poll", "checklist", "comparison"}:
                raise _CardInputError(
                    "invalid_card_type",
                    "card_type 只能是 poll / checklist / comparison",
                )
            clean_title = clean_text(
                title, "title", required=True, max_len=40
            )
            clean_description = clean_text(
                description, "description", max_len=100
            )
            if type_name == "poll":
                if not isinstance(options, (list, tuple)):
                    raise _CardInputError(
                        "invalid_card", "poll 必须提供 options 数组"
                    )
                if not 2 <= len(options) <= 6:
                    raise _CardInputError(
                        "invalid_card",
                        "poll 的 options 数量必须在 2–6 项之间",
                    )
                used_ids: set[str] = set()
                parsed_options: list[dict[str, str]] = []
                for index, option in enumerate(options):
                    raw_id: Any = None
                    if isinstance(option, str):
                        raw_label: Any = option
                    elif isinstance(option, Mapping):
                        raw_id = option.get("id")
                        if raw_id is None:
                            raw_label = option.get("label")
                            if raw_label is None:
                                raw_label = option.get("text")
                        else:
                            raw_label = option.get("label")
                            if raw_label is None:
                                raw_label = option.get("text")
                    else:
                        raise _CardInputError(
                            "invalid_card",
                            f"options[{index}] 格式无效",
                        )
                    label = clean_text(
                        raw_label,
                        f"options[{index}].label",
                        required=True,
                    )
                    option_id = (
                        str(raw_id).strip()
                        if raw_id is not None
                        else ""
                    )
                    if option_id:
                        if option_id in used_ids:
                            raise _CardInputError(
                                "invalid_card",
                                f"options 的 id 不能重复：{option_id}",
                            )
                        used_ids.add(option_id)
                    else:
                        suffix = index + 1
                        option_id = f"opt_{suffix}"
                        while option_id in used_ids:
                            suffix += 1
                            option_id = f"opt_{suffix}"
                        used_ids.add(option_id)
                    parsed_options.append(
                        {"id": option_id, "label": label}
                    )
                card_payload: dict[str, Any] = {
                    "cardType": "poll",
                    "title": clean_title,
                    "description": clean_description,
                    "multiSelect": parse_bool(
                        multi_select, default=False
                    ),
                    "options": parsed_options,
                }
                summary = f"[投票] {clean_title}"
            elif type_name == "checklist":
                if not isinstance(items, (list, tuple)):
                    raise _CardInputError(
                        "invalid_card", "checklist 必须提供 items 数组"
                    )
                if not 2 <= len(items) <= 12:
                    raise _CardInputError(
                        "invalid_card",
                        "checklist 的 items 数量必须在 2–12 项之间",
                    )
                used_item_ids: set[str] = set()
                parsed_items: list[dict[str, Any]] = []
                for index, item in enumerate(items):
                    raw_id: Any = None
                    checked_value: Any = False
                    if isinstance(item, str):
                        raw_text: Any = item
                    elif isinstance(item, Mapping):
                        raw_id = item.get("id")
                        raw_text = item.get("text")
                        if raw_text is None:
                            raw_text = item.get("label")
                        checked_value = item.get("checked", False)
                    else:
                        raise _CardInputError(
                            "invalid_card",
                            f"items[{index}] 格式无效",
                        )
                    text_value = clean_text(
                        raw_text,
                        f"items[{index}].text",
                        required=True,
                    )
                    item_id = (
                        str(raw_id).strip()
                        if raw_id is not None
                        else ""
                    )
                    if item_id:
                        if item_id in used_item_ids:
                            raise _CardInputError(
                                "invalid_card",
                                f"items 的 id 不能重复：{item_id}",
                            )
                        used_item_ids.add(item_id)
                    else:
                        suffix = index + 1
                        item_id = f"item_{suffix}"
                        while item_id in used_item_ids:
                            suffix += 1
                            item_id = f"item_{suffix}"
                        used_item_ids.add(item_id)
                    parsed_items.append(
                        {
                            "id": item_id,
                            "text": text_value,
                            "checked": parse_bool(
                                checked_value, default=False
                            ),
                        }
                    )
                card_payload = {
                    "cardType": "checklist",
                    "title": clean_title,
                    "description": clean_description,
                    "items": parsed_items,
                }
                summary = f"[清单] {clean_title}"
            else:
                clean_subtitle = clean_text(
                    subtitle, "subtitle", max_len=100
                )
                if not clean_subtitle:
                    clean_subtitle = clean_description
                if not isinstance(columns, (list, tuple)):
                    raise _CardInputError(
                        "invalid_card",
                        "comparison 必须提供 columns 数组",
                    )
                if not 2 <= len(columns) <= 4:
                    raise _CardInputError(
                        "invalid_card",
                        "comparison 的 columns 数量必须在 2–4 项之间",
                    )
                parsed_columns: list[dict[str, Any]] = []
                for index, column in enumerate(columns):
                    if not isinstance(column, Mapping):
                        raise _CardInputError(
                            "invalid_card",
                            f"columns[{index}] 格式无效",
                        )
                    name = clean_text(
                        column.get("name"),
                        f"columns[{index}].name",
                        required=True,
                        max_len=80,
                    )
                    badge = clean_text(
                        column.get("badge"),
                        f"columns[{index}].badge",
                    )
                    raw_highlights = column.get("highlights")
                    if raw_highlights is None:
                        raw_highlights = []
                    if not isinstance(raw_highlights, (list, tuple)):
                        raise _CardInputError(
                            "invalid_card",
                            f"columns[{index}].highlights 必须为数组",
                        )
                    if len(raw_highlights) > 12:
                        raise _CardInputError(
                            "invalid_card",
                            f"columns[{index}].highlights 最多 12 项",
                        )
                    highlights: list[str] = []
                    for h_index, highlight in enumerate(
                        raw_highlights
                    ):
                        highlight_text = clean_text(
                            highlight,
                            f"columns[{index}].highlights[{h_index}]",
                        )
                        if highlight_text:
                            highlights.append(highlight_text)
                    parsed_columns.append(
                        {
                            "name": name,
                            "badge": badge,
                            "highlights": highlights,
                            "pros": clean_text(
                                column.get("pros"),
                                f"columns[{index}].pros",
                            ),
                            "cons": clean_text(
                                column.get("cons"),
                                f"columns[{index}].cons",
                            ),
                            "note": clean_text(
                                column.get("note"),
                                f"columns[{index}].note",
                            ),
                        }
                    )
                card_payload = {
                    "cardType": "comparison",
                    "title": clean_title,
                    "subtitle": clean_subtitle,
                    "columns": parsed_columns,
                }
                summary = f"[对比] {clean_title}"
        except _CardLeakError:
            self._audit(
                "leak_suppressed",
                ctx,
                {
                    "tool": "send_card",
                    "field": leak_info.get("field"),
                    "reason": leak_info.get("reason"),
                    "stripped_think": leak_info.get(
                        "stripped_think", False
                    ),
                },
            )
            return {
                "ok": False,
                "error": "leak_suppressed",
                "suppressed_reason": leak_info.get("reason"),
                "field": leak_info.get("field"),
            }
        except _CardInputError as exc:
            return {
                "ok": False,
                "error": exc.code,
                "message": exc.message,
            }

        reply_to_id: str | None = None
        if reply_to_index is not None:
            try:
                index = int(reply_to_index)
            except (TypeError, ValueError):
                index = None
            if index is not None and ctx is not None:
                mapping = getattr(ctx, "batch_index_to_msg_id", {}) or {}
                reply_to_id = mapping.get(index)
                if reply_to_id is None:
                    reply_to_id = mapping.get(str(index))  # type: ignore[arg-type]
            if reply_to_id is not None:
                reply_to_id = str(reply_to_id)
        if (
            not getattr(ctx, "mandatory_reply", False)
            and is_group_channel(getattr(ctx, "channel_type", None))
            and getattr(ctx, "freshness_checker", None) is not None
        ):
            fresh = await self._call_freshness_checker(
                ctx.freshness_checker, ctx, summary
            )
            if not fresh:
                return {
                    "ok": False,
                    "error": "stale_context",
                    "message": "话题已经推进，放弃过时卡片",
                }
        adapters: list[Any] = []
        preferred = self._adapter_for(
            str(getattr(ctx, "channel_type", "")),
            getattr(ctx, "channel_id", None),
        )
        if preferred is not None:
            adapters.append(preferred)
        for candidate in self._all_adapters():
            if candidate not in adapters:
                adapters.append(candidate)
        if not adapters:
            return {
                "ok": False,
                "error": "adapter_not_found",
                "message": f"no adapter for channel {getattr(ctx, 'channel_type', '')}",
            }
        nonce = uuid.uuid4().hex
        adapter = None
        result: Any = None
        for candidate in adapters:
            if not callable(getattr(candidate, "send_card", None)):
                continue
            try:
                candidate_result = await self._adapter_send_card(
                    candidate,
                    str(getattr(ctx, "channel_id", "")),
                    card_payload,
                    text=summary,
                    reply_to_id=reply_to_id,
                    client_nonce=nonce,
                    is_autonomous=not bool(
                        getattr(ctx, "mandatory_reply", False)
                    ),
                )
            except NotImplementedError:
                continue
            except Exception as exc:  # noqa: BLE001 - tool error returned
                self._audit(
                    "error",
                    ctx,
                    {"tool": "send_card", "message": str(exc)},
                )
                return {
                    "ok": False,
                    "error": "send_failed",
                    "message": str(exc),
                }
            adapter = candidate
            result = candidate_result
            break
        if adapter is None:
            return {
                "ok": False,
                "error": "send_card_unsupported",
                "message": "当前渠道不支持发送交互卡片",
            }
        error = _maybe_adapter_result_error(result)
        if error is not None:
            self._audit(
                "error",
                ctx,
                {
                    "tool": "send_card",
                    "message": json.dumps(
                        error, ensure_ascii=False
                    ),
                },
            )
            return error
        message_id = _extract_message_id(result)
        ctx.sent_count = int(getattr(ctx, "sent_count", 0) or 0) + 1
        ctx.last_sent_text = summary
        self._append_self_sent(
            self.store,
            self._bot_id(),
            self._display_name(),
            channel_type=str(getattr(ctx, "channel_type", "cli")),
            channel_id=str(getattr(ctx, "channel_id", "")),
            channel_label=str(getattr(ctx, "channel_label", "")),
            content=summary,
            message_id=message_id,
            meta={
                "tool": "send_card",
                "message_type": "card",
                "card_type": type_name,
                "card": card_payload,
                "client_nonce": nonce,
                "reply_to_id": reply_to_id,
                "reply_to_index": reply_to_index,
            },
        )
        return {
            "ok": True,
            "sent": True,
            "card_type": type_name,
            "title": clean_title,
            "summary": summary,
            "text": summary,
            "card": card_payload,
            "reply_to_id": reply_to_id,
            "message_id": message_id,
            "client_nonce": nonce,
            "stripped_think": stripped_think,
        }

    async def update_status(
        self, emoji: str = "", text: str = "", ctx: Any = None
    ) -> dict[str, Any]:
        ctx = self._ensure_ctx(ctx, self.actor)
        raw_text = "" if text is None else str(text)
        raw_emoji = "" if emoji is None else str(emoji)
        stripped_think = False
        if raw_text.strip():
            scrub = scrub_outbound_text(raw_text)
            stripped_think = scrub.stripped_think
            if scrub.clean_text is None:
                self._audit(
                    "leak_suppressed",
                    ctx,
                    {
                        "tool": "update_status",
                        "reason": scrub.suppressed_reason,
                        "stripped_think": scrub.stripped_think,
                    },
                )
                return {
                    "ok": False,
                    "error": "leak_suppressed",
                    "suppressed_reason": scrub.suppressed_reason,
                }
            status_text = re.sub(
                r"[\r\n]+", " ", scrub.clean_text
            ).strip()[:16]
        else:
            status_text = ""
        clearing = not status_text
        status_emoji = "" if clearing else re.sub(
            r"[\r\n]+", "", raw_emoji
        ).strip()
        if status_emoji:
            kept: list[str] = []
            byte_len = 0
            for char in status_emoji:
                char_bytes = len(char.encode("utf-8"))
                if len(kept) >= 4 or byte_len + char_bytes > 8:
                    break
                kept.append(char)
                byte_len += char_bytes
            status_emoji = "".join(kept)

        store = self.store
        now_ms = int(time.time() * 1000)
        cooldown_ms = 15 * 60 * 1000
        if not clearing and store is not None:
            raw_last = store.get_state("last_status_update_ts")
            try:
                last_ts = int(float(raw_last)) if raw_last not in (None, "") else 0
            except (TypeError, ValueError):
                last_ts = 0
            if last_ts > 0 and 0 <= now_ms - last_ts < cooldown_ms:
                remaining = max(
                    1, int((cooldown_ms - (now_ms - last_ts)) / 1000)
                )
                self._audit(
                    "status_op",
                    ctx,
                    {
                        "operation": "update_status",
                        "emoji": status_emoji,
                        "text": status_text,
                        "cleared": False,
                        "ok": False,
                        "error": "status_cooldown",
                    },
                )
                return {
                    "ok": False,
                    "error": "status_cooldown",
                    "message": (
                        "状态更新太频繁，15 分钟内只能更新一次；"
                        "清空状态不受冷却限制"
                    ),
                    "retryAfterSeconds": remaining,
                    "cooldownSeconds": 900,
                }

        adapters: list[Any] = []
        preferred = self._adapter_for(
            str(getattr(ctx, "channel_type", "")),
            getattr(ctx, "channel_id", None),
        )
        if preferred is not None:
            adapters.append(preferred)
        for candidate in self._all_adapters():
            if candidate not in adapters:
                adapters.append(candidate)
        adapter = None
        result: Any = None
        for candidate in adapters:
            method = getattr(candidate, "update_status", None)
            if not callable(method):
                continue
            try:
                candidate_result = method(status_emoji, status_text)
                if inspect.isawaitable(candidate_result):
                    candidate_result = await candidate_result
            except NotImplementedError:
                continue
            except Exception as exc:  # noqa: BLE001
                self._audit(
                    "error",
                    ctx,
                    {"tool": "update_status", "message": str(exc)},
                )
                return {
                    "ok": False,
                    "error": "status_update_failed",
                    "message": str(exc),
                }
            adapter = candidate
            result = candidate_result
            break
        if adapter is None:
            return {
                "ok": False,
                "error": "status_unsupported",
                "message": "当前渠道不支持更新实时状态",
            }
        error = _maybe_adapter_result_error(result)
        if error is not None:
            self._audit(
                "status_op",
                ctx,
                {
                    "operation": "update_status",
                    "emoji": status_emoji,
                    "text": status_text,
                    "cleared": clearing,
                    "ok": False,
                    "error": str(error.get("error") or "status_update_failed"),
                },
            )
            return error
        updated_emoji = status_emoji
        updated_text = status_text
        status_updated_at = now_ms if not clearing else None
        if isinstance(result, Mapping):
            if result.get("statusEmoji") is not None:
                updated_emoji = str(result.get("statusEmoji") or "")
            if result.get("statusText") is not None:
                updated_text = str(result.get("statusText") or "")
            if "statusUpdatedAt" in result:
                status_updated_at = result.get("statusUpdatedAt")
            bot = result.get("bot")
            if isinstance(bot, Mapping):
                if bot.get("statusEmoji") is not None:
                    updated_emoji = str(bot.get("statusEmoji") or "")
                if bot.get("statusText") is not None:
                    updated_text = str(bot.get("statusText") or "")
                if "statusUpdatedAt" in bot:
                    status_updated_at = bot.get("statusUpdatedAt")
        if clearing:
            updated_emoji = ""
            updated_text = ""
            status_updated_at = None
        if store is not None and not clearing:
            store.set_state(
                "last_status_update_ts", str(now_ms)
            )
        bot_config = self.bot_config
        for target in (
            bot_config,
            getattr(self.actor, "bot_config", None),
            self.actor,
            adapter,
        ):
            if target is None:
                continue
            try:
                target.status_emoji = updated_emoji
                target.status_text = updated_text
                target.status_updated_at = status_updated_at
            except Exception:  # noqa: BLE001, S110 - minimal test doubles
                pass
        self._audit(
            "status_op",
            ctx,
            {
                "operation": "update_status",
                "emoji": updated_emoji,
                "text": updated_text,
                "cleared": clearing,
                "ok": True,
            },
        )
        return {
            "ok": True,
            "updated": True,
            "emoji": updated_emoji,
            "text": updated_text,
            "statusEmoji": updated_emoji,
            "statusText": updated_text,
            "statusUpdatedAt": status_updated_at,
            "cleared": clearing,
            "stripped_think": stripped_think,
        }

    async def update_signature(
        self, signature: str, ctx: Any = None
    ) -> dict[str, Any]:
        ctx = self._ensure_ctx(ctx, self.actor)
        raw = "" if signature is None else str(signature)
        scrub = scrub_outbound_text(raw)
        if scrub.clean_text is None:
            self._audit(
                "leak_suppressed",
                ctx,
                {
                    "reason": scrub.suppressed_reason,
                    "stripped_think": scrub.stripped_think,
                    "tool": "update_signature",
                },
            )
            return {
                "ok": False,
                "error": "leak_suppressed",
                "suppressed_reason": scrub.suppressed_reason,
            }
        text = scrub.clean_text.strip()[:120]
        if not text:
            return {
                "ok": False,
                "error": "invalid_signature",
                "message": "个性签名不能为空",
            }
        adapters: list[Any] = []
        preferred = self._adapter_for(
            str(getattr(ctx, "channel_type", "")),
            getattr(ctx, "channel_id", None),
        )
        if preferred is not None:
            adapters.append(preferred)
        for candidate in self._all_adapters():
            if candidate not in adapters:
                adapters.append(candidate)
        adapter = None
        result: Any = None
        for candidate in adapters:
            method = getattr(candidate, "update_signature", None)
            if not callable(method):
                continue
            try:
                candidate_result = method(text)
                if inspect.isawaitable(candidate_result):
                    candidate_result = await candidate_result
            except NotImplementedError:
                continue
            except Exception as exc:  # noqa: BLE001
                self._audit(
                    "error",
                    ctx,
                    {"tool": "update_signature", "message": str(exc)},
                )
                return {
                    "ok": False,
                    "error": "signature_update_failed",
                    "message": str(exc),
                }
            adapter = candidate
            result = candidate_result
            break
        if adapter is None:
            return {
                "ok": False,
                "error": "signature_unsupported",
                "message": "当前渠道不支持更新个性签名",
            }
        error = _maybe_adapter_result_error(result)
        if error is not None:
            self._audit(
                "error",
                ctx,
                {
                    "tool": "update_signature",
                    "message": json.dumps(error, ensure_ascii=False),
                },
            )
            return error
        updated_bio = text
        if isinstance(result, Mapping):
            bot = result.get("bot")
            if isinstance(bot, Mapping) and bot.get("bio") is not None:
                updated_bio = str(bot.get("bio"))[:120]
        bot_config = self.bot_config
        if bot_config is not None:
            try:
                bot_config.bio = updated_bio
            except Exception:  # noqa: BLE001, S110 - minimal test doubles
                pass
        if self.actor is not None:
            actor_cfg = getattr(self.actor, "bot_config", None)
            if actor_cfg is not None and actor_cfg is not bot_config:
                try:
                    actor_cfg.bio = updated_bio
                except Exception:  # noqa: BLE001, S110
                    pass
        self._audit(
            "signature_updated",
            ctx,
            {"signature": updated_bio, "length": len(updated_bio)},
        )
        return {
            "ok": True,
            "signature": updated_bio,
            "bio": updated_bio,
            "updated": True,
            "stripped_think": scrub.stripped_think,
        }

    async def stay_silent(self, reason: str, ctx: Any = None) -> dict[str, Any]:
        ctx = self._ensure_ctx(ctx, self.actor)
        ctx.declined = True
        reason_text = "" if reason is None else str(reason)
        self._audit(
            "triage",
            ctx,
            {"decision": "stay_silent", "reason": reason_text[:500]},
        )
        return {"ok": True, "silent": True}

    async def _get_conversations(self, adapter: Any) -> list[dict[str, Any]]:
        getter = getattr(adapter, "get_conversations", None)
        conversations: Any = []
        if callable(getter):
            try:
                result = getter()
                if inspect.isawaitable(result):
                    result = await result
                if isinstance(result, Mapping) and isinstance(
                    result.get("conversations"), list
                ):
                    result = result["conversations"]
                if isinstance(result, list):
                    conversations = result
            except Exception:  # noqa: BLE001 - optional capability
                conversations = []
        if not conversations:
            attr = getattr(adapter, "conversations", None)
            if isinstance(attr, Mapping):
                conversations = list(attr.values())
            elif isinstance(attr, list):
                conversations = attr
        return [dict(c) for c in conversations if isinstance(c, Mapping)]

    def _all_adapters(self) -> list[Any]:
        found: list[Any] = []
        seen: set[int] = set()

        def add(adapter: Any) -> None:
            if adapter is not None and id(adapter) not in seen:
                seen.add(id(adapter))
                found.append(adapter)

        if self.actor is not None:
            for adapter in (getattr(self.actor, "adapters", None) or {}).values():
                add(adapter)
        if self._adapters_override:
            for adapter in self._adapters_override.values():
                add(adapter)
        if self._get_adapter_cb is not None:
            adapter = self._get_adapter_cb("catchat", None)
            if adapter is None:
                adapter = self._get_adapter_cb("clawchat", None)
            add(adapter)
        # Prefer adapters with real alias-resolution capabilities.
        def rank(adapter: Any) -> int:
            has_convs = callable(getattr(adapter, "get_conversations", None))
            resolver = getattr(adapter, "resolve_channel_alias", None)
            class_name = type(adapter).__name__.lower()
            score = 0
            if "catchat" in class_name or "clawchat" in class_name:
                score += 2
            if has_convs:
                score += 1
            if resolver is not None and getattr(resolver, "__func__", None) is not getattr(
                getattr(type(adapter), "resolve_channel_alias", None), "__func__", None
            ):
                score += 1
            return -score

        found.sort(key=rank)
        return found

    async def _resolve_target(
        self, adapter: Any, alias: str, ctx: Any
    ) -> dict[str, Any] | None:
        explicit_kind, _remainder = _parse_alias_intent(alias)
        conversations = await self._get_conversations(adapter)
        self_id = getattr(adapter, "server_bot_id", None)
        target_id: str | None = None
        conv_meta: dict[str, Any] | None = None
        if conversations:
            # Conversation list is authoritative for chat adapters: this is
            # what enforces explicit direct/group intent, disallows matching a
            # group by its member names, and surfaces ambiguous titles instead
            # of silently sending to whichever conversation came first.
            matched = _match_conversation(conversations, alias, self_id)
            if isinstance(matched, Mapping) and matched.get("ok") is False:
                error_result = dict(matched)
                error_result.setdefault("ok", False)
                return error_result
            if matched is None:
                return None
            conv_meta = dict(matched)
            target_id = str(matched.get("id") or "") or None
        else:
            resolved: Any = None
            resolver = getattr(adapter, "resolve_channel_alias", None)
            if callable(resolver):
                try:
                    resolved = resolver(alias)
                    if inspect.isawaitable(resolved):
                        resolved = await resolved
                except Exception:  # noqa: BLE001 - fallback to local matching
                    resolved = None
            if isinstance(resolved, Mapping):
                if resolved.get("ok") is False or resolved.get("error"):
                    error_result = dict(resolved)
                    error_result.setdefault("ok", False)
                    return error_result
                target_id = str(
                    resolved.get("id")
                    or resolved.get("channelId")
                    or resolved.get("conversationId")
                    or ""
                ) or None
                conv_meta = dict(resolved)
            elif isinstance(resolved, str):
                target_id = resolved or None
        if not target_id:
            return None
        if conv_meta is None and conversations:
            for conv in conversations:
                if str(conv.get("id")) == target_id:
                    conv_meta = conv
                    break
        mapped_type = _channel_type_from_conv(conv_meta)
        if mapped_type is None:
            from_dict = (
                conv_meta.get("type") if isinstance(conv_meta, Mapping) else None
            )
            if isinstance(from_dict, str):
                lower_type = from_dict.lower()
                if is_group_channel(lower_type) or lower_type == "group":
                    mapped_type = CHANNEL_GROUP
                elif lower_type in {"direct", "dm"} or is_direct_channel(
                    lower_type
                ):
                    mapped_type = CHANNEL_DIRECT
        if mapped_type is None and explicit_kind is not None:
            mapped_type = (
                CHANNEL_DIRECT if explicit_kind == "direct" else CHANNEL_GROUP
            )
        if mapped_type is None:
            ctx_type = str(getattr(ctx, "channel_type", "") or "")
            if is_group_channel(ctx_type):
                mapped_type = CHANNEL_GROUP
            elif is_direct_channel(ctx_type):
                mapped_type = CHANNEL_DIRECT
            elif ctx_type.startswith(("catchat", "clawchat")):
                mapped_type = ctx_type
            elif "catchat" in getattr(
                adapter, "__class__", None
            ).__name__.lower() or "clawchat" in getattr(
                adapter, "__class__", None
            ).__name__.lower():
                mapped_type = CHANNEL_GROUP
            else:
                mapped_type = ctx_type or CHANNEL_GROUP
        if explicit_kind == "direct" and mapped_type != CHANNEL_DIRECT:
            return None
        if explicit_kind == "group" and mapped_type != CHANNEL_GROUP:
            return None
        label = _conv_label(conv_meta, alias, self_id)
        if conv_meta is not None:
            raw_channel_type = str(conv_meta.get("channelType") or "")
            if is_group_channel(raw_channel_type) or is_direct_channel(
                raw_channel_type
            ):
                mapped_type = (
                    CHANNEL_GROUP
                    if is_group_channel(raw_channel_type)
                    else CHANNEL_DIRECT
                )
            if conv_meta.get("label"):
                label = str(conv_meta["label"])
            elif is_group_channel(
                str(conv_meta.get("type") or "")
            ) or str(conv_meta.get("type") or "") == "group":
                title = conv_meta.get("title")
                label = f"群聊「{title}」" if title else label
            elif is_direct_channel(
                str(conv_meta.get("type") or "")
            ) or str(conv_meta.get("type") or "") in {"direct", "dm"}:
                title = conv_meta.get("title")
                label = f"私聊「{title}」" if title else label
        return {
            "id": target_id,
            "type": mapped_type,
            "label": label,
            "channel_type": mapped_type,
            "channel_label": label,
        }

    async def send_to_channel(
        self,
        channel_alias: str,
        text: str,
        ctx: Any = None,
        image_path: str | None = None,
        file_path: str | None = None,
    ) -> dict[str, Any]:
        ctx = self._ensure_ctx(ctx, self.actor)
        raw_text = "" if text is None else str(text)
        has_image = bool(image_path is not None and str(image_path).strip())
        has_file = bool(file_path is not None and str(file_path).strip())
        if has_image and has_file:
            return {
                "ok": False,
                "error": "conflicting_attachments",
                "message": "单条消息不能同时附带图片和文件",
            }
        scrub = scrub_outbound_text(raw_text)
        stripped_think = scrub.stripped_think
        if scrub.clean_text is None:
            if (has_image or has_file) and not raw_text.strip():
                clean_text = ""
            else:
                self._audit(
                    "leak_suppressed",
                    ctx,
                    {
                        "reason": scrub.suppressed_reason,
                        "stripped_think": scrub.stripped_think,
                        "tool": "send_to_channel",
                    },
                )
                return {
                    "ok": False,
                    "error": "leak_suppressed",
                    "suppressed_reason": scrub.suppressed_reason,
                }
        else:
            clean_text = scrub.clean_text
        if not has_image and not has_file and not clean_text.strip():
            return {
                "ok": False,
                "error": "empty_message",
                "message": "消息内容不能为空",
            }
        resolved_image_path: str | None = None
        if has_image:
            workspace = self.workspace or getattr(
                self.actor, "workspace", None
            )
            if workspace is None:
                message = "workspace is not configured for image_path validation"
                self._audit(
                    "error",
                    ctx,
                    {
                        "tool": "send_to_channel",
                        "error": "invalid_image_path",
                        "image_path": str(image_path),
                        "message": message,
                    },
                )
                return {
                    "ok": False,
                    "error": "invalid_image_path",
                    "message": message,
                }
            try:
                resolved_image_path = str(
                    resolve_workspace_file(workspace, str(image_path))
                )
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or "invalid image path"
                self._audit(
                    "error",
                    ctx,
                    {
                        "tool": "send_to_channel",
                        "error": "invalid_image_path",
                        "image_path": str(image_path),
                        "message": message,
                    },
                )
                return {
                    "ok": False,
                    "error": "invalid_image_path",
                    "message": message,
                }
        resolved_file_path: str | None = None
        if has_file:
            workspace = self.workspace or getattr(
                self.actor, "workspace", None
            )
            if workspace is None:
                message = "workspace is not configured for file_path validation"
                self._audit(
                    "error",
                    ctx,
                    {
                        "tool": "send_to_channel",
                        "error": "invalid_file_path",
                        "file_path": str(file_path),
                        "message": message,
                    },
                )
                return {
                    "ok": False,
                    "error": "invalid_file_path",
                    "message": message,
                }
            try:
                resolved_file_path = str(
                    resolve_workspace_file(workspace, str(file_path))
                )
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or "invalid file path"
                self._audit(
                    "error",
                    ctx,
                    {
                        "tool": "send_to_channel",
                        "error": "invalid_file_path",
                        "file_path": str(file_path),
                        "message": message,
                    },
                )
                return {
                    "ok": False,
                    "error": "invalid_file_path",
                    "message": message,
                }
        alias = str(channel_alias or "").strip()
        if not alias:
            return {"ok": False, "error": "invalid_alias", "message": "频道别名不能为空"}
        adapters: list[Any] = []
        preferred = self._adapter_for(
            str(getattr(ctx, "channel_type", "")),
            getattr(ctx, "channel_id", None),
        )
        if preferred is not None:
            adapters.append(preferred)
        for candidate in self._all_adapters():
            if candidate not in adapters:
                adapters.append(candidate)
        if not adapters:
            return {"ok": False, "error": "adapter_not_found"}
        adapter = None
        target: dict[str, Any] | None = None
        for candidate in adapters:
            resolved_target = await self._resolve_target(candidate, alias, ctx)
            if isinstance(resolved_target, Mapping) and resolved_target.get(
                "ok"
            ) is False:
                error_result = dict(resolved_target)
                self._audit(
                    "error",
                    ctx,
                    {
                        "tool": "send_to_channel",
                        "error": str(
                            error_result.get("error") or "resolve_failed"
                        ),
                        "alias": alias,
                        "candidates": error_result.get("candidates", []),
                    },
                )
                return error_result
            if resolved_target is not None:
                target = resolved_target
                adapter = candidate
                break
        if adapter is None or target is None:
            return {
                "ok": False,
                "error": "channel_not_found",
                "alias": alias,
            }
        if resolved_image_path is not None and self._is_duplicate_image(
            str(target["id"]), resolved_image_path
        ):
            self._audit(
                "duplicate_image_suppressed",
                ctx,
                {
                    "tool": "send_to_channel",
                    "channel_id": str(target["id"]),
                    "alias": alias,
                    "image_path": resolved_image_path,
                },
            )
            return {
                "ok": False,
                "error": "duplicate_image_suppressed",
                "message": (
                    "这张图片刚才已经发给该会话了，无需重复发送；"
                    "如果只需补充文字说明，请不要附带 image_path。"
                ),
                "channel_id": target["id"],
                "image_path": resolved_image_path,
            }
        nonce = uuid.uuid4().hex
        try:
            if resolved_file_path is not None:
                result = await self._adapter_send_file(
                    adapter,
                    target["id"],
                    resolved_file_path,
                    text=clean_text,
                    reply_to_id=None,
                    client_nonce=nonce,
                    is_autonomous=False,
                )
            elif resolved_image_path is not None:
                result = await self._adapter_send_image(
                    adapter,
                    target["id"],
                    resolved_image_path,
                    text=clean_text,
                    reply_to_id=None,
                    client_nonce=nonce,
                    is_autonomous=False,
                )
            else:
                result = await self._adapter_send(
                    adapter,
                    target["id"],
                    clean_text,
                    reply_to_id=None,
                    image_path=None,
                    client_nonce=nonce,
                    is_autonomous=False,
                )
        except Exception as exc:  # noqa: BLE001
            self._audit(
                "error",
                ctx,
                {"tool": "send_to_channel", "message": str(exc)},
            )
            return {"ok": False, "error": "send_failed", "message": str(exc)}
        error = _maybe_adapter_result_error(result)
        if error is not None:
            self._audit(
                "error",
                ctx,
                {
                    "tool": "send_to_channel",
                    "message": json.dumps(error, ensure_ascii=False),
                },
            )
            return error
        message_id = _extract_message_id(result)
        if resolved_image_path is not None:
            self._record_sent_image(str(target["id"]), resolved_image_path)
        if ctx is not None and str(target["id"]) == str(
            getattr(ctx, "channel_id", "") or ""
        ):
            ctx.sent_count = int(getattr(ctx, "sent_count", 0) or 0) + 1
            ctx.last_sent_text = clean_text
        meta: dict[str, Any] = {
            "cross_channel": True,
            "alias": alias,
            "client_nonce": nonce,
        }
        if resolved_image_path is not None:
            meta["attachment_kind"] = "image"
            meta["image_path"] = resolved_image_path
        elif resolved_file_path is not None:
            meta["attachment_kind"] = "file"
            meta["file_path"] = resolved_file_path
        self._append_self_sent(
            self.store,
            self._bot_id(),
            self._display_name(),
            channel_type=target["type"],
            channel_id=target["id"],
            channel_label=target["label"],
            content=clean_text,
            message_id=message_id,
            meta=meta,
        )
        response = {
            "ok": True,
            "sent": True,
            "channel_id": target["id"],
            "channel_label": target["label"],
            "channel_type": target["type"],
            "text": clean_text,
            "message_id": message_id,
            "stripped_think": stripped_think,
        }
        if resolved_image_path is not None:
            response["image_path"] = resolved_image_path
        if resolved_file_path is not None:
            response["file_path"] = resolved_file_path
        return response


__all__ = ["ChatTools"]
