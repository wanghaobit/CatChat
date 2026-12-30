"""Zero-UUID chat tools and turn-level send guard helpers."""

from __future__ import annotations

import inspect
import json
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


def _normalize_alias(alias: str) -> str:
    text = str(alias or "").strip().lower()
    for prefix in ("群聊", "私聊", "好友", "群", "chat with "):
        if text.startswith(prefix):
            text = text[len(prefix) :].strip()
    for ch in "「」『』【】[]()（）\"'“”‘’":
        text = text.replace(ch, "")
    return " ".join(text.split())


def _match_conversation(
    conversations: list[dict[str, Any]], alias: str, self_bot_id: str | None = None
) -> dict[str, Any] | None:
    wanted = _normalize_alias(alias)
    if not wanted:
        return None
    best: tuple[int, dict[str, Any]] | None = None
    for conv in conversations:
        if not isinstance(conv, Mapping):
            continue
        score = 0
        conv_id = str(conv.get("id") or "")
        if _normalize_alias(conv_id) == wanted:
            score = max(score, 120)
        title = str(conv.get("title") or "")
        if title:
            norm_title = _normalize_alias(title)
            if norm_title == wanted:
                score = max(score, 100)
            elif wanted in norm_title or norm_title in wanted:
                score = max(score, 60)
        members = conv.get("members")
        if isinstance(members, list):
            for member in members:
                if not isinstance(member, Mapping):
                    continue
                profile = member.get("profile")
                if isinstance(profile, Mapping):
                    member_id = profile.get("id")
                    if self_bot_id and str(member_id) == str(self_bot_id):
                        continue
                    names = [
                        profile.get("displayName"),
                        profile.get("username"),
                        profile.get("accountId"),
                    ]
                else:
                    member_id = member.get("id")
                    if self_bot_id and str(member_id) == str(self_bot_id):
                        continue
                    names = [
                        member.get("displayName"),
                        member.get("name"),
                        member.get("username"),
                    ]
                for name in names:
                    if not name:
                        continue
                    norm_name = _normalize_alias(str(name))
                    if norm_name == wanted:
                        score = max(score, 90)
                    elif wanted in norm_name or norm_name in wanted:
                        score = max(score, 50)
        if score and (best is None or score > best[0]):
            best = (score, dict(conv))
    return best[1] if best else None


def _channel_type_from_conv(conv: Mapping[str, Any] | None) -> str | None:
    if not conv:
        return None
    raw = str(conv.get("type") or conv.get("channelType") or "").lower()
    if raw == "group" or is_group_channel(raw):
        return CHANNEL_GROUP
    if raw in {"direct", "dm"} or is_direct_channel(raw):
        return CHANNEL_DIRECT
    return None


def _conv_label(conv: Mapping[str, Any] | None, fallback: str) -> str:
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

    def __init__(
        self,
        actor: Any | None = None,
        *,
        workspace: Any | None = None,
        store: Any | None = None,
        bot_config: Any | None = None,
        adapters: dict[str, Any] | None = None,
        get_adapter: Any | None = None,
    ) -> None:
        self.actor = actor
        self._workspace_override = workspace
        self._store_override = store
        self._bot_config_override = bot_config
        self._adapters_override = adapters
        self._get_adapter_cb = get_adapter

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
    async def send_reply(
        self,
        text: str,
        ctx: Any = None,
        reply_to_index: int | None = None,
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
                return {
                    "ok": False,
                    "error": "stale_context",
                    "message": "话题已经推进，放弃过时回复",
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
        ctx.sent_count = int(getattr(ctx, "sent_count", 0) or 0) + 1
        ctx.last_sent_text = clean_text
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
        return response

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
        resolved: Any = None
        resolver = getattr(adapter, "resolve_channel_alias", None)
        if callable(resolver):
            try:
                resolved = resolver(alias)
                if inspect.isawaitable(resolved):
                    resolved = await resolved
            except Exception:  # noqa: BLE001 - fallback to local matching
                resolved = None
        conversations: list[dict[str, Any]] = []
        if resolved is None or isinstance(resolved, str):
            conversations = await self._get_conversations(adapter)
        self_id = getattr(adapter, "server_bot_id", None)
        target_id: str | None = None
        conv_meta: dict[str, Any] | None = None
        if isinstance(resolved, Mapping):
            target_id = str(
                resolved.get("id")
                or resolved.get("channelId")
                or resolved.get("conversationId")
                or ""
            ) or None
            conv_meta = dict(resolved)
        elif isinstance(resolved, str):
            target_id = resolved or None
        if target_id is None and conversations:
            matched = _match_conversation(conversations, alias, self_id)
            if matched is not None:
                conv_meta = matched
                target_id = str(matched.get("id") or "") or None
        if target_id is None:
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
        label = _conv_label(conv_meta, alias)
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
        return {"id": target_id, "type": mapped_type, "label": label}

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
            target = await self._resolve_target(candidate, alias, ctx)
            if target is not None:
                adapter = candidate
                break
        if adapter is None or target is None:
            return {
                "ok": False,
                "error": "channel_not_found",
                "alias": alias,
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
