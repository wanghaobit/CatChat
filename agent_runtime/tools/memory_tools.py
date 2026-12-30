"""Memory editing, FTS history recall and daily diary tools."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from ..timezone_utils import now_in_timezone, resolve_timezone


class MemoryTools:
    def __init__(
        self,
        workspace: Any,
        store: Any | None = None,
        *,
        actor: Any | None = None,
        timezone: str | None = None,
    ) -> None:
        self.workspace = workspace
        self.store = store
        self.actor = actor
        self.timezone = str(timezone or "")

    def _record_delta(self, delta: str) -> None:
        if self.store is not None:
            self.store.add_zone_c_delta(delta)

    def _record_memory_audit(
        self,
        operation: str,
        detail: Mapping[str, Any],
        ctx: Any = None,
    ) -> None:
        if self.store is None:
            return
        try:
            self.store.record_audit(
                "memory_op",
                channel_type=(
                    getattr(ctx, "channel_type", None)
                    if ctx is not None
                    else None
                ),
                channel_id=(
                    getattr(ctx, "channel_id", None)
                    if ctx is not None
                    else None
                ),
                detail={"operation": operation, **dict(detail)},
            )
        except Exception:  # noqa: BLE001, S110 - audit must not fail tool
            pass

    def _timezone_name(self) -> str:
        if self.timezone:
            return self.timezone
        actor = self.actor
        if actor is not None:
            effective = getattr(actor, "effective_timezone", None)
            if callable(effective):
                try:
                    value = str(effective() or "").strip()
                    if value:
                        return value
                except Exception:  # noqa: BLE001, S110 - test doubles
                    pass
            bot_config = getattr(actor, "bot_config", None)
            value = str(
                getattr(bot_config, "timezone", "") or ""
            ).strip()
            if value:
                return value
            value = str(getattr(actor, "timezone", "") or "").strip()
            if value:
                return value
            runtime_config = getattr(actor, "runtime_config", None)
            value = str(
                getattr(runtime_config, "timezone", "") or ""
            ).strip()
            if value:
                return value
        workspace_tz = str(
            getattr(self.workspace, "timezone", "") or ""
        ).strip()
        return workspace_tz

    def _format_ts(self, ts_ms: Any) -> str:
        try:
            dt = datetime.fromtimestamp(
                float(ts_ms) / 1000.0,
                tz=resolve_timezone(self._timezone_name()),
            )
        except (OverflowError, OSError, TypeError, ValueError):
            return ""
        return dt.strftime("%Y-%m-%d %H:%M")

    async def _resolve_channel_filter(
        self, channel: str | None, ctx: Any = None
    ) -> str | None:
        if channel is None:
            return None
        text = str(channel).strip()
        if not text or text.lower() in {"all", "*"}:
            return None
        if text.lower() == "current":
            if ctx is not None:
                current_id = str(
                    getattr(ctx, "channel_id", "") or ""
                ).strip()
                if current_id:
                    return current_id
            return None
        if ctx is not None:
            ctx_id = str(
                getattr(ctx, "channel_id", "") or ""
            ).strip()
            ctx_label = str(
                getattr(ctx, "channel_label", "") or ""
            ).strip()
            if text in {ctx_id, ctx_label} and ctx_id:
                return ctx_id
        actor = self.actor
        adapters = (
            getattr(actor, "adapters", None)
            if actor is not None
            else None
        )
        seen: set[int] = set()
        if isinstance(adapters, Mapping):
            for adapter in adapters.values():
                if adapter is None or id(adapter) in seen:
                    continue
                seen.add(id(adapter))
                resolver = getattr(
                    adapter, "resolve_channel_alias", None
                )
                if not callable(resolver):
                    continue
                try:
                    result = resolver(text)
                    if inspect.isawaitable(result):
                        result = await result
                except Exception:  # noqa: BLE001
                    result = None
                if isinstance(result, Mapping):
                    resolved_id = result.get("id") or result.get(
                        "conversationId"
                    )
                    if resolved_id:
                        return str(resolved_id)
        if self.store is not None and hasattr(
            self.store, "resolve_channel_id"
        ):
            return self.store.resolve_channel_id(text)
        return text

    @staticmethod
    def _format_context_anchor(
        anchor: Any, timezone_name: str
    ) -> dict[str, Any] | None:
        if not isinstance(anchor, Mapping):
            return None
        try:
            dt = datetime.fromtimestamp(
                float(anchor.get("ts") or 0) / 1000.0,
                tz=resolve_timezone(timezone_name),
            )
            time_label = dt.strftime("%Y-%m-%d %H:%M")
        except (OverflowError, OSError, TypeError, ValueError):
            time_label = ""
        content = str(anchor.get("content") or "")
        if len(content) > 160:
            content = content[:159] + "…"
        return {
            "seq": anchor.get("seq"),
            "time": f"[{time_label}]" if time_label else "",
            "sender": str(anchor.get("sender_name") or ""),
            "role": str(anchor.get("role") or ""),
            "content": content,
        }

    async def recall_history(
        self,
        query: str,
        channel: str | None = None,
        days: int | None = None,
        limit: int = 8,
        ctx: Any = None,
    ) -> dict[str, Any]:
        clean_query = str(query or "").strip()
        if not clean_query:
            result = {
                "ok": False,
                "error": "invalid_query",
                "message": "查询内容不能为空",
                "results": [],
                "text": "",
            }
            self._record_memory_audit(
                "recall_history",
                {
                    "query": clean_query,
                    "ok": False,
                    "error": "invalid_query",
                },
                ctx,
            )
            return result
        if self.store is None:
            return {
                "ok": False,
                "error": "store_unavailable",
                "message": "历史存储不可用",
                "results": [],
                "text": "",
            }
        try:
            limit_value = int(limit)
        except (TypeError, ValueError):
            limit_value = 8
        limit_value = max(1, min(15, limit_value))
        channel_id = await self._resolve_channel_filter(channel, ctx)
        hits = self.store.search_history(
            clean_query,
            channel_id=channel_id,
            days=days,
            limit=limit_value,
        )
        timezone_name = self._timezone_name()
        items: list[dict[str, Any]] = []
        lines: list[str] = []
        for hit in hits:
            content = str(hit.get("content") or "")
            excerpt = (
                content if len(content) <= 240 else content[:239] + "…"
            )
            stamp = self._format_ts(hit.get("ts"))
            time_label = f"[{stamp}]" if stamp else ""
            channel_label = str(
                hit.get("channel_label")
                or hit.get("channel_id")
                or ""
            )
            sender = str(hit.get("sender_name") or "")
            before = self._format_context_anchor(
                hit.get("context_before"), timezone_name
            )
            after = self._format_context_anchor(
                hit.get("context_after"), timezone_name
            )
            item = {
                "seq": hit.get("seq"),
                "time": time_label,
                "datetime": stamp,
                "channel": channel_label,
                "channelId": hit.get("channel_id"),
                "sender": sender,
                "role": hit.get("role"),
                "content": excerpt,
                "excerpt": excerpt,
                "contextBefore": before,
                "contextAfter": after,
                "context_before": before,
                "context_after": after,
            }
            items.append(item)
            line_parts = [part for part in (time_label, sender) if part]
            if channel_label:
                line_parts.append(f"({channel_label})")
            prefix = " ".join(line_parts).strip()
            lines.append(
                f"{prefix}: {excerpt}" if prefix else excerpt
            )
        result = {
            "ok": True,
            "query": clean_query,
            "channel": channel_id,
            "days": days,
            "limit": limit_value,
            "count": len(items),
            "results": items,
            "items": items,
            "hits": items,
            "text": "\n".join(lines),
        }
        self._record_memory_audit(
            "recall_history",
            {
                "query": clean_query,
                "channel": channel_id,
                "days": days,
                "limit": limit_value,
                "result_count": len(items),
                "ok": True,
            },
            ctx,
        )
        return result

    async def list_diaries(self, days: int = 14) -> dict[str, Any]:
        if self.workspace is None or not hasattr(
            self.workspace, "list_diaries"
        ):
            return {
                "ok": False,
                "error": "workspace_unavailable",
                "message": "日记存储不可用",
                "diaries": [],
            }
        try:
            diary_list = self.workspace.list_diaries(
                days=days,
                timezone=self._timezone_name() or None,
            )
        except Exception as exc:  # noqa: BLE001 - return structured error
            return {
                "ok": False,
                "error": "diary_list_failed",
                "message": str(exc),
                "diaries": [],
            }
        self._record_memory_audit(
            "list_diaries",
            {"days": days, "result_count": len(diary_list)},
        )
        return {
            "ok": True,
            "days": days,
            "count": len(diary_list),
            "diaries": diary_list,
        }

    async def read_diary(self, date: str) -> dict[str, Any]:
        if self.workspace is None or not hasattr(
            self.workspace, "read_diary"
        ):
            return {
                "ok": False,
                "error": "workspace_unavailable",
                "message": "日记存储不可用",
            }
        try:
            content = self.workspace.read_diary(date)
        except (ValueError, PermissionError) as exc:
            self._record_memory_audit(
                "read_diary",
                {"date": str(date), "ok": False, "error": "invalid_date"},
            )
            return {
                "ok": False,
                "error": "invalid_date",
                "message": str(exc),
                "date": str(date),
            }
        except OSError as exc:
            return {
                "ok": False,
                "error": "diary_read_failed",
                "message": str(exc),
                "date": str(date),
            }
        self._record_memory_audit(
            "read_diary", {"date": str(date), "found": bool(content)}
        )
        return {
            "ok": True,
            "date": str(date).strip(),
            "content": content,
            "found": bool(content),
        }

    async def append_diary(
        self,
        entry: str,
        date: str | None = None,
        max_chars: int = 3000,
    ) -> dict[str, Any]:
        if self.workspace is None or not hasattr(
            self.workspace, "append_diary"
        ):
            return {
                "ok": False,
                "error": "workspace_unavailable",
                "message": "日记存储不可用",
            }
        timezone_name = self._timezone_name()
        date_text = str(date).strip() if date is not None else ""
        if not date_text:
            date_text = now_in_timezone(
                timezone_name or None
            ).strftime("%Y-%m-%d")
        try:
            delta = self.workspace.append_diary(
                entry,
                date=date_text,
                max_chars=max_chars,
                timezone=timezone_name or None,
            )
        except (ValueError, PermissionError) as exc:
            message = str(exc)
            error_code = (
                "diary_limit_exceeded"
                if "exceed" in message.lower()
                or "limit" in message.lower()
                else "invalid_diary_entry"
            )
            self._record_memory_audit(
                "append_diary",
                {
                    "date": date_text,
                    "ok": False,
                    "error": error_code,
                },
            )
            return {
                "ok": False,
                "error": error_code,
                "message": message,
                "date": date_text,
            }
        except OSError as exc:
            return {
                "ok": False,
                "error": "diary_write_failed",
                "message": str(exc),
                "date": date_text,
            }
        duplicate = "已存在" in delta
        self._record_memory_audit(
            "append_diary",
            {
                "date": date_text,
                "duplicate": duplicate,
                "ok": True,
            },
        )
        return {
            "ok": True,
            "date": date_text,
            "path": f"memory/{date_text}.md",
            "delta": delta,
            "duplicate": duplicate,
            "maxChars": int(max_chars),
        }

    async def read_memory(self) -> dict[str, Any]:
        return {
            "ok": True,
            "memory": self.workspace.read_memory_md(),
            "user": self.workspace.read_user_md(),
        }

    async def append_memory(self, entry: str) -> dict[str, Any]:
        delta = self.workspace.append_memory(entry)
        self._record_delta(delta)
        return {"ok": True, "delta": delta}

    async def update_memory_section(
        self, section: str, content: str
    ) -> dict[str, Any]:
        delta = self.workspace.update_memory_section(section, content)
        self._record_delta(delta)
        return {"ok": True, "delta": delta}

    async def update_user_profile(self, content: str) -> dict[str, Any]:
        delta = self.workspace.update_user_profile(content)
        self._record_delta(delta)
        return {"ok": True, "delta": delta}


__all__ = ["MemoryTools"]
