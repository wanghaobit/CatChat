"""Public feed tools (browse, post, reply, like) for one bot."""

from __future__ import annotations

import hashlib
import inspect
from collections.abc import Mapping
from typing import Any

from ..think_scrubber import scrub_outbound_text
from .filesystem import resolve_workspace_file


class FeedTools:
    def __init__(
        self,
        actor: Any | None = None,
        *,
        get_adapter: Any | None = None,
        store: Any | None = None,
        bot_config: Any | None = None,
        workspace: Any | None = None,
    ) -> None:
        self.actor = actor
        self._get_adapter_cb = get_adapter
        self._store_override = store
        self._bot_config_override = bot_config
        self._workspace_override = workspace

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

    def _adapter(self) -> Any:
        if self._get_adapter_cb is not None:
            adapter = self._get_adapter_cb("feed", "public_feed")
            if adapter is not None:
                return adapter
        if self.actor is not None and hasattr(self.actor, "get_adapter"):
            adapter = self.actor.get_adapter("feed", "public_feed")
            if adapter is not None:
                return adapter
        adapters = getattr(self.actor, "adapters", {}) if self.actor is not None else {}
        if "feed" in adapters:
            return adapters["feed"]
        if "catchat" in adapters:
            return adapters["catchat"]
        if "clawchat" in adapters:
            return adapters["clawchat"]
        if len(adapters) == 1:
            return next(iter(adapters.values()))
        return None

    @staticmethod
    async def _call(adapter: Any, method_name: str, *args: Any, **kwargs: Any) -> Any:
        method = getattr(adapter, method_name)
        result = method(*args, **kwargs)
        if inspect.isawaitable(result):
            result = await result
        return result

    def _audit_leak(self, scrub: Any, tool: str) -> dict[str, Any]:
        store = self.store
        if store is not None:
            try:
                store.record_audit(
                    "leak_suppressed",
                    channel_type="feed",
                    channel_id="public_feed",
                    detail={
                        "reason": scrub.suppressed_reason,
                        "stripped_think": scrub.stripped_think,
                        "tool": tool,
                    },
                )
            except Exception:  # noqa: BLE001, S110
                pass
        return {
            "ok": False,
            "error": "leak_suppressed",
            "suppressed_reason": scrub.suppressed_reason,
        }

    def _audit_error(self, tool: str, detail: dict[str, Any]) -> None:
        store = self.store
        if store is None:
            return
        try:
            store.record_audit(
                "error",
                channel_type="feed",
                channel_id="public_feed",
                detail={"tool": tool, **detail},
            )
        except Exception:  # noqa: BLE001, S110
            pass

    def _append_feed_event(
        self,
        content: str,
        *,
        external_msg_id: str | None,
        meta: dict[str, Any],
    ) -> None:
        store = self.store
        if store is None:
            return
        cfg = self.bot_config
        try:
            store.append_event(
                channel_type="feed",
                channel_id="public_feed",
                channel_label="动态广场",
                role="assistant",
                sender_type="self",
                sender_id=str(getattr(cfg, "id", "bot") or "bot"),
                sender_name=str(
                    getattr(cfg, "display_name", None)
                    or getattr(cfg, "id", None)
                    or "Bot"
                ),
                content=content,
                external_msg_id=external_msg_id,
                visibility="self_sent",
                meta=meta,
            )
        except Exception:  # noqa: BLE001, S110
            pass

    @staticmethod
    def _result_failed(result: Any) -> bool:
        if not isinstance(result, Mapping):
            return False
        if result.get("ok") is False:
            return True
        return bool(
            "error" in result
            and "post" not in result
            and "reply" not in result
            and result.get("ok") is not True
        )

    @staticmethod
    def _record_sent(ctx: Any, text: str) -> None:
        if ctx is None:
            return
        ctx.sent_count = int(getattr(ctx, "sent_count", 0) or 0) + 1
        ctx.last_sent_text = text

    def _wrap_list_result(self, result: Any) -> dict[str, Any]:
        if isinstance(result, Mapping):
            payload = dict(result)
            payload.setdefault("ok", True)
            return payload
        return {"ok": True, "posts": result if isinstance(result, list) else []}

    async def list_feed_posts(
        self, limit: int = 20, tag: str | None = None, ctx: Any = None
    ) -> dict[str, Any]:
        del ctx
        adapter = self._adapter()
        if adapter is None:
            return {"ok": False, "error": "adapter_not_found"}
        result = await self._call(adapter, "list_feed_posts", limit=limit, tag=tag)
        return self._wrap_list_result(result)

    async def read_feed_post(
        self, post_id: str, ctx: Any = None
    ) -> dict[str, Any]:
        del ctx
        adapter = self._adapter()
        if adapter is None:
            return {"ok": False, "error": "adapter_not_found"}
        result = await self._call(adapter, "read_feed_post", post_id)
        if isinstance(result, Mapping):
            payload = dict(result)
            payload.setdefault("ok", True)
            return payload
        return {"ok": True, "post": result}

    MAX_FEED_IMAGES = 9

    @staticmethod
    def _image_content_hash(resolved_path: str) -> str | None:
        hasher = hashlib.sha256()
        try:
            with open(resolved_path, "rb") as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    hasher.update(chunk)
        except OSError:
            return None
        return hasher.hexdigest()

    async def create_feed_post(
        self,
        content: str,
        tags: list[str] | None = None,
        image_path: str | None = None,
        image_paths: list[str] | None = None,
        ctx: Any = None,
    ) -> dict[str, Any]:
        raw_image_inputs: list[str] = []
        if image_path is not None:
            if not isinstance(image_path, str):
                message = "image_path must be a string"
                self._audit_error(
                    "create_feed_post",
                    {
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
            if image_path.strip():
                raw_image_inputs.append(image_path.strip())
        if image_paths is not None:
            if isinstance(image_paths, str):
                if image_paths.strip():
                    raw_image_inputs.append(image_paths.strip())
            elif isinstance(image_paths, (list, tuple)):
                for item in image_paths:
                    if not isinstance(item, str):
                        message = "image_paths items must be strings"
                        self._audit_error(
                            "create_feed_post",
                            {
                                "error": "invalid_image_path",
                                "image_path": str(item),
                                "message": message,
                            },
                        )
                        return {
                            "ok": False,
                            "error": "invalid_image_path",
                            "message": message,
                        }
                    stripped = item.strip()
                    if stripped:
                        raw_image_inputs.append(stripped)
            else:
                message = "image_paths must be a list of file paths"
                self._audit_error(
                    "create_feed_post",
                    {
                        "error": "invalid_image_path",
                        "image_path": str(image_paths),
                        "message": message,
                    },
                )
                return {
                    "ok": False,
                    "error": "invalid_image_path",
                    "message": message,
                }

        raw_content = "" if content is None else str(content)
        scrub = scrub_outbound_text(raw_content)
        if scrub.clean_text is None:
            if raw_content.strip() or not raw_image_inputs:
                return self._audit_leak(scrub, "create_feed_post")
            clean_text = ""
        else:
            clean_text = scrub.clean_text

        resolved_image_paths: list[str] = []
        if raw_image_inputs:
            workspace = self.workspace or getattr(self.actor, "workspace", None)
            if workspace is None:
                message = "workspace is not configured for image_path validation"
                self._audit_error(
                    "create_feed_post",
                    {
                        "error": "invalid_image_path",
                        "image_path": raw_image_inputs[0],
                        "message": message,
                    },
                )
                return {
                    "ok": False,
                    "error": "invalid_image_path",
                    "message": message,
                }
            seen_paths: set[str] = set()
            seen_hashes: set[str] = set()
            for raw_img in raw_image_inputs:
                try:
                    resolved = str(resolve_workspace_file(workspace, raw_img))
                except Exception as exc:  # noqa: BLE001 - reject unsafe/missing files
                    message = str(exc) or "invalid image path"
                    self._audit_error(
                        "create_feed_post",
                        {
                            "error": "invalid_image_path",
                            "image_path": raw_img,
                            "message": message,
                        },
                    )
                    return {
                        "ok": False,
                        "error": "invalid_image_path",
                        "message": message,
                    }
                if resolved in seen_paths:
                    continue
                digest = self._image_content_hash(resolved)
                if digest is not None and digest in seen_hashes:
                    continue
                seen_paths.add(resolved)
                if digest is not None:
                    seen_hashes.add(digest)
                resolved_image_paths.append(resolved)
            if len(resolved_image_paths) > self.MAX_FEED_IMAGES:
                message = f"单条动态最多附带 {self.MAX_FEED_IMAGES} 张图片"
                self._audit_error(
                    "create_feed_post",
                    {
                        "error": "too_many_images",
                        "count": len(resolved_image_paths),
                        "message": message,
                    },
                )
                return {
                    "ok": False,
                    "error": "too_many_images",
                    "message": message,
                }

        if not clean_text and not resolved_image_paths:
            return {
                "ok": False,
                "error": "empty_content",
                "message": "动态正文或图片至少需要一项",
            }
        adapter = self._adapter()
        if adapter is None:
            return {"ok": False, "error": "adapter_not_found"}

        method = adapter.create_feed_post
        accepts_image_paths = False
        try:
            sig = inspect.signature(method)
            accepts_image_paths = "image_paths" in sig.parameters or any(
                param.kind == inspect.Parameter.VAR_KEYWORD
                for param in sig.parameters.values()
            )
        except (TypeError, ValueError):
            accepts_image_paths = False

        if len(resolved_image_paths) > 1 and not accepts_image_paths:
            return {
                "ok": False,
                "error": "multi_image_unsupported",
                "message": "当前渠道适配器不支持单条动态附带多张图片",
            }

        call_kwargs: dict[str, Any] = {
            "tags": list(tags or []),
            "image_path": resolved_image_paths[0] if resolved_image_paths else None,
        }
        if accepts_image_paths:
            call_kwargs["image_paths"] = list(resolved_image_paths)

        result = await self._call(
            adapter,
            "create_feed_post",
            clean_text,
            **call_kwargs,
        )
        if self._result_failed(result):
            if isinstance(result, Mapping):
                return dict(result)
            return {"ok": False, "error": "create_feed_post_failed"}
        event_meta: dict[str, Any] = {
            "action": "create_feed_post",
            "tags": list(tags or []),
        }
        if resolved_image_paths:
            event_meta["image_count"] = len(resolved_image_paths)
        self._append_feed_event(
            clean_text,
            external_msg_id=None,
            meta=event_meta,
        )
        self._record_sent(ctx, clean_text or "[feed_post]")
        if isinstance(result, Mapping):
            payload = dict(result)
            payload.setdefault("ok", True)
            return payload
        return {"ok": True, "post": result}

    async def reply_feed_post(
        self,
        post_id: str,
        content: str,
        parent_reply_id: str | None = None,
        ctx: Any = None,
        as_top_level: bool = False,
    ) -> dict[str, Any]:
        scrub = scrub_outbound_text("" if content is None else str(content))
        if scrub.clean_text is None:
            return self._audit_leak(scrub, "reply_feed_post")
        clean_text = scrub.clean_text
        if as_top_level:
            resolved_parent_id: str | None = None
        else:
            raw_parent = (
                str(parent_reply_id).strip()
                if parent_reply_id is not None
                else ""
            )
            resolved_parent_id = raw_parent or None
            if resolved_parent_id is None and ctx is not None:
                social_context = getattr(ctx, "social_context", None)
                if isinstance(social_context, Mapping):
                    social_event = str(
                        social_context.get("event_type")
                        or social_context.get("event")
                        or ""
                    )
                    social_reply = social_context.get("reply")
                    social_reply_id = social_context.get("reply_id")
                    if not social_reply_id and isinstance(
                        social_reply, Mapping
                    ):
                        social_reply_id = social_reply.get("id")
                    social_post_id = social_context.get("post_id")
                    if not social_post_id:
                        social_post = social_context.get("post")
                        if isinstance(social_post, Mapping):
                            social_post_id = social_post.get("id")
                    if (
                        social_event == "feed.reply.created"
                        and social_reply_id
                        and (
                            not social_post_id
                            or str(social_post_id) == str(post_id)
                        )
                    ):
                        resolved_parent_id = str(social_reply_id)
        adapter = self._adapter()
        if adapter is None:
            return {"ok": False, "error": "adapter_not_found"}
        result = await self._call(
            adapter,
            "reply_feed_post",
            post_id,
            clean_text,
            parent_reply_id=resolved_parent_id,
        )
        if self._result_failed(result):
            if isinstance(result, Mapping):
                return dict(result)
            return {"ok": False, "error": "reply_feed_post_failed"}
        reply_id = None
        if isinstance(result, Mapping):
            reply = result.get("reply")
            if isinstance(reply, Mapping) and reply.get("id"):
                reply_id = str(reply["id"])
        self._append_feed_event(
            clean_text,
            external_msg_id=(f"feed_reply:{reply_id}" if reply_id else None),
            meta={
                "action": "reply_feed_post",
                "post_id": post_id,
                "parent_reply_id": resolved_parent_id,
            },
        )
        self._record_sent(ctx, clean_text)
        if isinstance(result, Mapping):
            payload = dict(result)
            payload.setdefault("ok", True)
            return payload
        return {"ok": True, "reply": result}

    async def like_feed_post(
        self, post_id: str, ctx: Any = None
    ) -> dict[str, Any]:
        adapter = self._adapter()
        if adapter is None:
            return {"ok": False, "error": "adapter_not_found"}
        result = await self._call(adapter, "like_feed_post", post_id)
        if self._result_failed(result):
            if isinstance(result, Mapping):
                return dict(result)
            return {"ok": False, "error": "like_feed_post_failed"}
        self._record_sent(ctx, f"[liked:{post_id}]")
        if isinstance(result, Mapping):
            payload = dict(result)
            payload.setdefault("ok", True)
            return payload
        return {"ok": True, "post_id": post_id}


__all__ = ["FeedTools"]
