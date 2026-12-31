"""Two-stage missed-presence fallback extractor (Stage 2).

Stage 1 is a sub-millisecond pure local regex gate; Stage 2 runs an
independent, stateless triage LLM call in a background asyncio task and can
only record single-actor presence (self or user) -- never multi-person
proposals.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
from collections.abc import Mapping
from typing import Any

from .tools.world_tools import WorldTools

_EXCLUSION_RE = re.compile(
    r"(上次|上回|昨天|昨晚|前天|前几天|以前|之前|小时候|曾经|改天|下次|"
    r"回头|哪天|以后|将来|明天|周末|下周末|明年|真想|好想|要是|如果|"
    r"假如|假设|梦见|梦到|记得|回忆|那时候|当时|有一次|那次|过去|"
    r"本来想|原计划|打算以后)"
)

_POSITIVE_RE = re.compile(
    r"我(?:现在|刚刚|刚|已经|正在|正|在|准备|马上|这就要|要|去|先|又|再|也)*"
    r"(?:"
    r"去?上(?:个)?(?:厕所|卫生间)|去厕所|去洗手间|"
    r"洗个?澡|冲个?澡|淋浴|沐浴|洗个?手|倒杯?水|倒个?水|"
    r"拿(?:个|一下)?(?:快递|外卖)|"
    r"(?:去)?睡(?:觉|了|一会|会儿)|"
    r"出门|回家|回屋|到(?:家|了|楼下)|下班|起床|起来|到了|"
    r"吃饭|吃早饭|吃午饭|吃晚饭|吃夜宵|买(?:杯)?咖啡|买(?:点)?东西|"
    r"看电影|逛街|散步|开黑|打游戏|连麦|开会|上班|锻炼|健身|跑步|"
    r"打车|上车|坐车|"
    r"在(?:外面|路上|厕所|洗手间|卫生间|浴室|公司|学校|"
    r"超市|商场|咖啡店|咖啡馆|餐厅|电影院|健身房|地铁|公交|车上)"
    r")"
)

_IMPLIED_FIRST_RE = re.compile(
    r"^(?:我)?"
    r"(?:"
    r"刚(?:刚)?(?:到(?:家|了|楼下)?|回(?:家|屋|来了)?|下(?:班|楼|车)?|"
    r"起(?:床|来)?|出门|回来)(?!吗|么|没|没有)"
    r"|"
    r"正在(?:洗澡|冲澡|吃饭|看电影|开黑|打游戏|跑步|健身|工作|学习|"
    r"看书|睡觉|休息|逛街|散步|做饭|开会|外面|路上)"
    r"|"
    r"在(?:外面|路上)"
    r"|"
    r"去(?:洗澡|睡觉|吃饭|出门|上班|买咖啡)"
    r"|"
    r"(?:开黑|吃饭|洗澡|看电影|在路上|在外面)(?![？?吗么没])"
    r")"
)


def matches_world_change_gate(
    bot_text: Any, user_text: Any = ""
) -> bool:
    """Fast local gate for missed real-time presence changes."""

    combined = f"{bot_text or ''}\n{user_text or ''}".strip()
    if not combined:
        return False
    for raw_clause in re.split(r"[，,。！？!?；;\n]+", combined):
        clause = raw_clause.strip()
        if not clause:
            continue
        if _EXCLUSION_RE.search(clause):
            continue
        if _POSITIVE_RE.search(clause) or _IMPLIED_FIRST_RE.search(clause):
            # A bare "到了吗" / "出门吗" question is not a state assertion.
            if re.search(r"(?:吗|么|没|没有)\s*[？?]?$", clause):
                continue
            return True
    return False


def _extract_content(result: Any) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, Mapping):
        content = result.get("content")
        if content is not None:
            return str(content)
        message = result.get("message")
        if isinstance(message, Mapping) and message.get("content") is not None:
            return str(message["content"])
        return ""
    content = getattr(result, "content", None)
    if content is not None:
        return str(content)
    return ""


def _parse_json_payload(text: Any) -> dict[str, Any]:
    cleaned = str(text or "").strip()
    if not cleaned:
        return {}
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    parsed: Any = None
    try:
        parsed = json.loads(cleaned)
    except (TypeError, ValueError):
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(cleaned[start : end + 1])
            except (TypeError, ValueError):
                parsed = None
    if not isinstance(parsed, Mapping):
        return {}
    return dict(parsed)


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    return text in {"1", "true", "yes", "on"}


class WorldFallbackExtractor:
    """Regex-gated asynchronous triage fallback for missed world changes."""

    def __init__(
        self,
        actor: Any | None = None,
        *,
        store: Any | None = None,
        world_tools: Any | None = None,
        triage_llm: Any | None = None,
        runtime_config: Any | None = None,
        config: Any | None = None,
        enabled: bool | None = None,
        fallback_enabled: bool | None = None,
        clock: Any | None = None,
    ) -> None:
        self.actor = actor
        self.store = store if store is not None else getattr(
            actor, "store", None
        )
        self.runtime_config = (
            runtime_config
            or config
            or getattr(actor, "runtime_config", None)
        )
        self.world_tools = world_tools
        self.triage_llm = triage_llm
        if enabled is None:
            if self.runtime_config is not None and hasattr(
                self.runtime_config, "world_state_enabled"
            ):
                enabled = bool(
                    getattr(self.runtime_config, "world_state_enabled", False)
                )
            else:
                enabled = bool(
                    getattr(actor, "world_state_enabled", False)
                )
        if fallback_enabled is None:
            if self.runtime_config is not None and hasattr(
                self.runtime_config, "world_fallback_enabled"
            ):
                fallback_enabled = bool(
                    getattr(self.runtime_config, "world_fallback_enabled", False)
                )
            else:
                fallback_enabled = bool(
                    getattr(actor, "world_fallback_enabled", False)
                )
        self.enabled = bool(enabled)
        self.fallback_enabled = bool(fallback_enabled)
        event_extract = getattr(
            self.runtime_config, "world_event_extract_enabled", True
        ) if self.runtime_config is not None else getattr(
            actor, "world_event_extract_enabled", True
        )
        self.event_extract_enabled = bool(event_extract)
        self._clock = clock
        self._tasks: set[asyncio.Task[Any]] = set()
        self._task_results: dict[asyncio.Task[Any], Any] = {}
        self.last_task: asyncio.Task[Any] | None = None
        self.last_task_result: Any = None

    @property
    def pending_tasks(self) -> list[asyncio.Task[Any]]:
        return list(self._tasks)

    @property
    def tasks(self) -> list[asyncio.Task[Any]]:
        return list(self._tasks)

    @property
    def background_tasks(self) -> list[asyncio.Task[Any]]:
        return list(self._tasks)

    def _now_ms(self) -> int:
        if callable(self._clock):
            return int(self._clock())
        if isinstance(self._clock, (int, float)):
            return int(self._clock)
        return int(time.time() * 1000)

    def _resolve_triage_llm(self) -> Any:
        if self.triage_llm is not None:
            return self.triage_llm
        if self.actor is not None:
            candidate = getattr(self.actor, "triage_llm", None)
            if candidate is not None:
                return candidate
            candidate = getattr(self.actor, "llm_client", None)
            if candidate is not None:
                return candidate
        return None

    def _resolve_world_tools(self) -> Any:
        if self.world_tools is not None:
            return self.world_tools
        if self.actor is not None:
            candidate = getattr(self.actor, "world_tools", None)
            if candidate is not None:
                self.world_tools = candidate
                return candidate
            self.world_tools = WorldTools(
                self.actor,
                get_adapter=getattr(self.actor, "get_adapter", None),
            )
            return self.world_tools
        return None

    def _audit(
        self,
        detail: Mapping[str, Any],
        *,
        channel_type: str | None = None,
        channel_id: str | None = None,
    ) -> None:
        if self.store is None:
            return
        try:
            self.store.record_audit(
                "world_fallback",
                channel_type=channel_type,
                channel_id=channel_id,
                detail=dict(detail),
            )
        except Exception:  # noqa: BLE001, S110
            pass

    @staticmethod
    def _last_user_event(ctx: Any) -> dict[str, Any]:
        events = getattr(ctx, "batch_events", None)
        if not isinstance(events, list):
            return {}
        for event in reversed(events):
            sender_type = ""
            if isinstance(event, Mapping):
                sender_type = str(
                    event.get("sender_type")
                    or event.get("senderType")
                    or ""
                )
            else:
                sender_type = str(
                    getattr(event, "sender_type", "")
                    or getattr(event, "senderType", "")
                    or ""
                )
            if sender_type.strip().lower() != "user":
                continue
            if isinstance(event, Mapping):
                return {
                    "text": str(
                        event.get("content")
                        or event.get("text")
                        or ""
                    ),
                    "sender_id": str(
                        event.get("sender_id")
                        or event.get("senderId")
                        or ""
                    ),
                    "source_message_id": event.get("external_msg_id")
                    or event.get("externalMsgId")
                    or event.get("id"),
                }
            return {
                "text": str(
                    getattr(event, "content", "")
                    or getattr(event, "text", "")
                    or ""
                ),
                "sender_id": str(
                    getattr(event, "sender_id", "")
                    or getattr(event, "senderId", "")
                    or ""
                ),
                "source_message_id": getattr(event, "external_msg_id", None)
                or getattr(event, "externalMsgId", None),
            }
        return {}

    @staticmethod
    def _build_triage_messages(
        bot_text: str, user_text: str, actor: Any = None
    ) -> list[dict[str, Any]]:
        system_prompt = (
            "你是世界状态漏报判别器。只输出严格 JSON，不要解释或 markdown。"
            "只判断本轮是否发生了『此刻真实状态变化』：仅限第一人称即时自述"
            "或用户亲口说出的当前近况；回忆、假设、远期计划、第三人称不算。"
            "输出 schema：{"
            "\"has_real_state_change\": bool, "
            "\"subject\": \"self\"|\"user\"|\"none\", "
            "\"location\": str, \"activity\": str, "
            "\"tier\": \"transient\"|\"activity\"|\"stable\", "
            "\"ttl_minutes\": int, \"reason\": str"
            "}。没有真实变化时 subject 填 none、数组/地点留空。"
        )
        user_prompt = (
            f"Bot 刚发出的回复：{str(bot_text or '')[:1200]}\n"
            f"用户最近的消息：{str(user_text or '')[:1200]}\n"
            "请只输出 JSON 判别结果。"
        )
        _ = actor
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

    async def _call_triage_llm(
        self, llm: Any, messages: list[dict[str, Any]]
    ) -> Any:
        model_override = ""
        if self.actor is not None:
            llm_config = getattr(self.actor, "llm_config", None)
            model_override = str(
                getattr(llm_config, "triage_model", "") or ""
            ).strip()
        if not model_override:
            model_override = str(
                getattr(llm, "triage_model", "") or ""
            ).strip()
        desired: dict[str, Any] = {
            "json_mode": True,
            "max_tokens": 120,
        }
        if model_override:
            desired["model_override"] = model_override
        complete = getattr(llm, "complete", None)
        if not callable(complete):
            return None
        call_kwargs: dict[str, Any] = dict(desired)
        try:
            signature = inspect.signature(complete)
            has_varkw = any(
                param.kind == inspect.Parameter.VAR_KEYWORD
                for param in signature.parameters.values()
            )
            if not has_varkw:
                accepted = set(signature.parameters.keys())
                call_kwargs = {
                    key: value
                    for key, value in desired.items()
                    if key in accepted
                }
        except (TypeError, ValueError):
            call_kwargs = dict(desired)
        attempts: list[dict[str, Any]] = [call_kwargs]
        fallback_kwargs = {
            key: value
            for key, value in call_kwargs.items()
            if key != "max_tokens"
        }
        if fallback_kwargs != call_kwargs:
            attempts.append(fallback_kwargs)
        if "model_override" in fallback_kwargs:
            attempts.append(
                {
                    key: value
                    for key, value in fallback_kwargs.items()
                    if key != "model_override"
                }
            )
        attempts.append({})
        last_type_error: TypeError | None = None
        for kwargs in attempts:
            try:
                result = complete(messages, **kwargs)
                if inspect.isawaitable(result):
                    result = await result
                return result
            except TypeError as exc:
                last_type_error = exc
                continue
        if last_type_error is not None:
            raise last_type_error
        return None

    @staticmethod
    def _validate_triage_payload(
        payload: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        if not _as_bool(payload.get("has_real_state_change")):
            return None
        subject = str(payload.get("subject") or "none").strip().lower()
        if subject not in {"self", "user"}:
            return None
        location = " ".join(
            str(payload.get("location") or "").split()
        ).strip()
        activity = " ".join(
            str(payload.get("activity") or "").split()
        ).strip()
        if not location or not activity:
            return None
        tier = str(payload.get("tier") or "activity").strip().lower()
        if tier not in {"transient", "activity", "stable"}:
            tier = "activity"
        ttl_raw = payload.get("ttl_minutes", payload.get("ttlMinutes"))
        ttl: int | None = None
        if ttl_raw is not None and not isinstance(ttl_raw, bool):
            try:
                ttl = int(ttl_raw)
            except (TypeError, ValueError):
                ttl = None
        if ttl is not None and ttl <= 0:
            ttl = None
        return {
            "subject": subject,
            "location": location,
            "activity": activity,
            "tier": tier,
            "ttl_minutes": ttl,
            "reason": str(payload.get("reason") or "")[:200],
        }

    @staticmethod
    def _filter_kwargs_for_callable(
        method: Any, kwargs: dict[str, Any]
    ) -> dict[str, Any]:
        try:
            signature = inspect.signature(method)
        except (TypeError, ValueError):
            return kwargs
        params = signature.parameters
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return kwargs
        filtered: dict[str, Any] = {}
        accepted = set(params.keys())
        for key, value in kwargs.items():
            if key in accepted:
                filtered[key] = value
                continue
            snake = re.sub(r"([A-Z])", lambda m: "_" + m.group(1).lower(), key)
            if snake in accepted:
                filtered[snake] = value
        return filtered

    async def _invoke_world_tool(
        self,
        world_tools: Any,
        method_name: str,
        kwargs: dict[str, Any],
    ) -> Any:
        method = getattr(world_tools, method_name, None)
        if not callable(method):
            return None
        filtered = self._filter_kwargs_for_callable(method, kwargs)
        try:
            result = method(**filtered)
            if inspect.isawaitable(result):
                result = await result
            return result
        except TypeError:
            try:
                result = method(**kwargs)
                if inspect.isawaitable(result):
                    result = await result
                return result
            except Exception:  # noqa: BLE001
                return None
        except Exception:  # noqa: BLE001
            return None

    def _fallback_ctx(
        self,
        captured: Mapping[str, Any],
        original_ctx: Any = None,
    ) -> Any:
        try:
            from .tool_registry import TurnContext

            return TurnContext(
                channel_type=str(
                    captured.get("channel_type")
                    or getattr(original_ctx, "channel_type", "")
                    or "cli"
                ),
                channel_id=str(
                    captured.get("conversation_id")
                    or getattr(original_ctx, "channel_id", "")
                    or "terminal"
                ),
                channel_label=str(
                    getattr(original_ctx, "channel_label", "") or "世界状态补录"
                ),
                batch_events=list(
                    getattr(original_ctx, "batch_events", []) or []
                ),
                social_context=dict(
                    getattr(original_ctx, "social_context", {}) or {}
                ),
                mandatory_reply=False,
            )
        except Exception:  # noqa: BLE001
            return original_ctx

    async def _run_triage(self, captured: dict[str, Any]) -> dict[str, Any]:
        llm = self._resolve_triage_llm()
        channel_type = captured.get("channel_type")
        channel_id = captured.get("conversation_id")
        if llm is None:
            detail = {
                "status": "skipped_no_llm",
                "gate": True,
                "bot_text": captured.get("bot_text", "")[:500],
                "user_text": captured.get("user_text", "")[:500],
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        messages = self._build_triage_messages(
            str(captured.get("bot_text") or ""),
            str(captured.get("user_text") or ""),
            self.actor,
        )
        try:
            raw = await self._call_triage_llm(llm, messages)
        except Exception as exc:  # noqa: BLE001 - background fallback never raises
            detail = {
                "status": "error",
                "stage": "triage_llm",
                "error": str(exc),
                "error_type": type(exc).__name__,
                "gate": True,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        payload = _parse_json_payload(_extract_content(raw))
        has_change = _as_bool(
            payload.get(
                "has_real_state_change",
                payload.get("hasRealStateChange"),
            )
        )
        subject = str(payload.get("subject") or "none").strip().lower()
        if not has_change or subject not in {"self", "user"}:
            detail = {
                "status": "no_change",
                "has_real_state_change": False,
                "subject": "none",
                "reason": str(payload.get("reason") or "")[:200],
                "gate": True,
                "applied": False,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        validated = self._validate_triage_payload(payload)
        if validated is None:
            detail = {
                "status": "invalid_payload",
                "has_real_state_change": True,
                "subject": subject,
                "gate": True,
                "applied": False,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        world_tools = self._resolve_world_tools()
        if world_tools is None:
            detail = {
                "status": "skipped_no_world_tools",
                "has_real_state_change": True,
                "subject": validated["subject"],
                "gate": True,
                "applied": False,
            }
            self._audit(
                detail,
                channel_type=channel_type,
                channel_id=channel_id,
            )
            return detail
        fallback_ctx = self._fallback_ctx(captured, captured.get("ctx"))
        if_not_updated_since = captured.get("turn_start_ms")
        source = "fallback"
        subject_value = validated["subject"]
        action = (
            "update_my_presence"
            if subject_value == "self"
            else "note_user_presence"
        )
        if subject_value == "self":
            kwargs: dict[str, Any] = {
                "location": validated["location"],
                "activity": validated["activity"],
                "tier": validated["tier"],
                "if_not_updated_since": if_not_updated_since,
                "source": source,
                "ctx": fallback_ctx,
            }
            if validated["ttl_minutes"] is not None:
                kwargs["ttl_minutes"] = validated["ttl_minutes"]
            kwargs["timezone"] = captured.get("timezone") or None
            result = await self._invoke_world_tool(
                world_tools, "update_my_presence", kwargs
            )
        else:
            kwargs = {
                "location": validated["location"],
                "activity": validated["activity"],
                "user_id": str(captured.get("user_id") or "current"),
                "conversation_id": str(
                    captured.get("conversation_id") or ""
                ),
                "if_not_updated_since": if_not_updated_since,
                "source": source,
                "ctx": fallback_ctx,
            }
            if validated["ttl_minutes"] is not None:
                kwargs["ttl_minutes"] = validated["ttl_minutes"]
            if captured.get("source_message_id"):
                kwargs["source_message_id"] = str(
                    captured.get("source_message_id")
                )
            kwargs["timezone"] = captured.get("timezone") or None
            result = await self._invoke_world_tool(
                world_tools, "note_user_presence", kwargs
            )
        applied = bool(
            isinstance(result, Mapping)
            and result.get("ok") is not False
            and not result.get("ignored")
            and not result.get("deduplicated")
        )
        detail = {
            "status": "applied" if applied else "not_applied",
            "has_real_state_change": True,
            "subject": subject_value,
            "action": action,
            "location": validated["location"],
            "activity": validated["activity"],
            "tier": validated["tier"],
            "ttl_minutes": validated["ttl_minutes"],
            "reason": validated["reason"],
            "gate": True,
            "applied": applied,
            "if_not_updated_since": if_not_updated_since,
            "source": source,
            "result": (
                dict(result) if isinstance(result, Mapping) else result
            ),
        }
        self._audit(
            detail,
            channel_type=channel_type,
            channel_id=channel_id,
        )
        return detail

    def _on_task_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        try:
            exc = task.exception()
        except Exception:  # noqa: BLE001
            exc = None
        if exc is not None:
            self._audit(
                {
                    "status": "error",
                    "stage": "task",
                    "error": str(exc),
                    "error_type": type(exc).__name__,
                }
            )

    def maybe_schedule(
        self,
        *args: Any,
        ctx: Any = None,
        bot_text: str | None = None,
        user_text: str | None = None,
        turn_start_ms: int | None = None,
        user_id: str | None = None,
        source_message_id: str | None = None,
        conversation_id: str | None = None,
        channel_type: str | None = None,
        channel_id: str | None = None,
        **kwargs: Any,
    ) -> asyncio.Task[Any] | None:
        for arg in args:
            if isinstance(arg, str):
                if bot_text is None:
                    bot_text = arg
                elif user_text is None:
                    user_text = arg
            elif ctx is None:
                ctx = arg
        if ctx is None:
            ctx = kwargs.get("turn_context") or kwargs.get("context")
        if bot_text is None and ctx is not None:
            bot_text = str(
                getattr(ctx, "last_sent_text", "")
                or kwargs.get("outbound_text")
                or kwargs.get("bot_reply")
                or kwargs.get("assistant_text")
                or ""
            )
        last_user = self._last_user_event(ctx) if ctx is not None else {}
        if user_text is None:
            user_text = str(
                last_user.get("text")
                or kwargs.get("latest_user_text")
                or kwargs.get("user_message")
                or ""
            )
        # Stage 0: zero-overhead fast exits.
        if not self.enabled or not self.fallback_enabled:
            return None
        if ctx is not None and bool(
            getattr(ctx, "world_tool_called", False)
        ):
            return None
        if not str(bot_text or "").strip():
            return None
        if not matches_world_change_gate(bot_text, user_text):
            return None
        llm = self._resolve_triage_llm()
        if llm is None:
            return None
        if source_message_id is None:
            source_message_id = last_user.get("source_message_id")
        if user_id is None:
            user_id = last_user.get("sender_id")
        if conversation_id is None:
            conversation_id = getattr(ctx, "channel_id", None)
        if channel_id is None:
            channel_id = conversation_id
        if channel_type is None:
            channel_type = getattr(ctx, "channel_type", None)
        if turn_start_ms is None:
            turn_start_ms = self._now_ms()
        timezone = ""
        if self.actor is not None:
            effective = getattr(self.actor, "effective_timezone", None)
            if callable(effective):
                try:
                    timezone = str(effective() or "").strip()
                except Exception:  # noqa: BLE001
                    timezone = ""
            if not timezone:
                timezone = str(
                    getattr(self.actor, "timezone", "") or ""
                ).strip()
        captured = {
            "ctx": ctx,
            "bot_text": str(bot_text or ""),
            "user_text": str(user_text or ""),
            "turn_start_ms": int(turn_start_ms),
            "user_id": user_id,
            "source_message_id": source_message_id,
            "conversation_id": conversation_id,
            "channel_type": channel_type,
            "timezone": timezone,
        }
        self._audit(
            {
                "status": "scheduled",
                "gate": True,
                "bot_text": captured["bot_text"][:500],
                "user_text": captured["user_text"][:500],
                "turn_start_ms": captured["turn_start_ms"],
            },
            channel_type=channel_type,
            channel_id=conversation_id,
        )
        task = asyncio.create_task(
            self._run_triage(captured),
            name="world-fallback-triage",
        )
        self._tasks.add(task)
        self.last_task = task
        task.add_done_callback(self._on_task_done)
        return task

    schedule = maybe_schedule

    async def wait_for_pending(
        self, timeout: float | None = None
    ) -> list[Any]:
        results: list[Any] = []
        while self._tasks:
            tasks = list(self._tasks)
            if timeout is None:
                gathered = await asyncio.gather(
                    *tasks, return_exceptions=True
                )
            else:
                gathered = await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=timeout,
                )
            results.extend(gathered)
            self._tasks.difference_update(tasks)
        if self.last_task is not None and self.last_task.done():
            try:
                self.last_task_result = self.last_task.result()
            except Exception:  # noqa: BLE001
                self.last_task_result = None
        return results

    wait_pending = wait_for_pending
    wait_for_tasks = wait_for_pending
    drain = wait_for_pending
    flush = wait_for_pending


__all__ = [
    "WorldFallbackExtractor",
    "matches_world_change_gate",
]
