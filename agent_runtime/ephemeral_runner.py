"""Stateless ephemeral context runner for short JSON branch decisions.

This helper intentionally never writes to ``session_events`` and never touches
the main conversation history.  It may only write an ``ephemeral_decision``
audit record for observability.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Mapping
from typing import Any


def _extract_content(result: Any) -> Any:
    if isinstance(result, str):
        return result
    if isinstance(result, Mapping):
        if "content" in result:
            return result.get("content")
        message = result.get("message")
        if isinstance(message, Mapping) and "content" in message:
            return message.get("content")
        return result
    content = getattr(result, "content", None)
    if content is not None:
        return content
    return result


def _parse_json_object(value: Any) -> dict[str, Any] | None:
    if isinstance(value, Mapping):
        return dict(value)
    text = str(value or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    parsed: Any = None
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(text[start : end + 1])
            except (TypeError, ValueError):
                parsed = None
    if isinstance(parsed, Mapping):
        return dict(parsed)
    return None


def _result_finish_reason(result: Any) -> str:
    if isinstance(result, Mapping):
        raw = result.get(
            "finish_reason", result.get("finishReason", "")
        )
    else:
        raw = getattr(
            result, "finish_reason", getattr(result, "finishReason", "")
        )
    return str(raw or "").strip().lower()


def _usage_tokens(result: Any) -> tuple[int, int, int]:
    usage: Any = None
    if isinstance(result, Mapping):
        usage = result.get("usage")
        if not isinstance(usage, Mapping):
            usage = {
                "prompt_tokens": result.get("prompt_tokens", 0),
                "cached_tokens": result.get("cached_tokens", 0),
                "completion_tokens": result.get("completion_tokens", 0),
            }
    else:
        usage = getattr(result, "usage", None)
    tokens: list[int] = []
    for key in ("prompt_tokens", "cached_tokens", "completion_tokens"):
        try:
            if isinstance(usage, Mapping):
                value = usage.get(key, 0)
            elif usage is not None:
                value = getattr(usage, key, 0)
            else:
                value = 0
            tokens.append(max(0, int(value or 0)))
        except (TypeError, ValueError):
            tokens.append(0)
    return (tokens[0], tokens[1], tokens[2])


class EphemeralContextRunner:
    """Single-turn short JSON decision runner with zero history pollution."""

    def __init__(
        self,
        actor: Any | None = None,
        *,
        store: Any | None = None,
        triage_llm: Any | None = None,
        llm_client: Any | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        # Convenience for tests calling EphemeralContextRunner(fake_llm).
        if (
            actor is not None
            and not hasattr(actor, "store")
            and not hasattr(actor, "triage_llm")
            and not hasattr(actor, "llm_client")
            and callable(getattr(actor, "complete", None))
            and triage_llm is None
        ):
            triage_llm = actor
            actor = None
        self.actor = actor
        self.store = store if store is not None else getattr(actor, "store", None)
        self._triage_llm = triage_llm
        self._llm_client = llm_client
        self.timeout_seconds = max(0.01, float(timeout_seconds))

    def _resolve_llm(self) -> Any:
        if self._triage_llm is not None:
            return self._triage_llm
        if self.actor is not None:
            candidate = getattr(self.actor, "triage_llm", None)
            if candidate is not None:
                return candidate
            candidate = getattr(self.actor, "llm_client", None)
            if candidate is not None:
                return candidate
        if self._llm_client is not None:
            return self._llm_client
        return None

    def _audit(
        self,
        *,
        purpose: str,
        ok: bool,
        max_tokens: int,
        result: Any = None,
        error: str = "",
        parsed: Mapping[str, Any] | None = None,
        finish_reason: str = "",
    ) -> None:
        store = self.store
        if store is None:
            return
        recorder = getattr(store, "record_audit", None)
        if not callable(recorder):
            return
        prompt_tokens, cached_tokens, completion_tokens = _usage_tokens(result)
        raw_content = _extract_content(result)
        raw_preview = (
            str(raw_content)[:400] if isinstance(raw_content, str) else ""
        )
        detail: dict[str, Any] = {
            "purpose": str(purpose or "ephemeral"),
            "ok": bool(ok),
            "max_tokens": int(max_tokens),
            "error": str(error or ""),
            "finish_reason": str(finish_reason or ""),
        }
        if parsed is not None:
            detail["decision"] = dict(parsed)
        if raw_preview:
            detail["raw_preview"] = raw_preview
        try:
            recorder(
                "ephemeral_decision",
                prompt_tokens=prompt_tokens,
                cached_tokens=cached_tokens,
                completion_tokens=completion_tokens,
                detail=detail,
            )
        except Exception:  # noqa: BLE001 - audit must never break callers
            return

    async def _call_llm(
        self,
        llm: Any,
        messages: list[dict[str, Any]],
        *,
        max_tokens: int,
    ) -> Any:
        complete = getattr(llm, "complete", None)
        if not callable(complete):
            return None
        desired: dict[str, Any] = {
            "json_mode": True,
            "max_tokens": int(max_tokens),
        }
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
        if model_override:
            desired["model_override"] = model_override
        attempts: list[dict[str, Any]] = []
        try:
            signature = inspect.signature(complete)
            params = signature.parameters
            has_varkw = any(
                param.kind == inspect.Parameter.VAR_KEYWORD
                for param in params.values()
            )
            if has_varkw:
                attempts.append(dict(desired))
            else:
                accepted = set(params.keys())
                attempts.append(
                    {
                        key: value
                        for key, value in desired.items()
                        if key in accepted
                    }
                )
        except (TypeError, ValueError):
            attempts.append(dict(desired))
        base = attempts[0]
        for drop_key in ("model_override", "max_tokens", "json_mode"):
            if drop_key in base:
                smaller = {
                    key: value
                    for key, value in base.items()
                    if key != drop_key
                }
                if smaller not in attempts:
                    attempts.append(smaller)
        if {} not in attempts:
            attempts.append({})
        last_error: Exception | None = None
        for kwargs in attempts:
            try:
                result = complete(messages, **kwargs)
                if inspect.isawaitable(result):
                    result = await result
                return result
            except TypeError as exc:
                last_error = exc
                continue
        if last_error is not None:
            raise last_error
        return None

    async def decide(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 1536,
        purpose: str = "ephemeral",
    ) -> dict[str, Any] | None:
        llm = self._resolve_llm()
        if llm is None:
            self._audit(
                purpose=purpose,
                ok=False,
                max_tokens=max_tokens,
                error="llm_unavailable",
            )
            return None
        messages = [
            {"role": "system", "content": str(system_prompt or "")},
            {"role": "user", "content": str(user_prompt or "")},
        ]
        try:
            result = await asyncio.wait_for(
                self._call_llm(
                    llm, messages, max_tokens=int(max_tokens)
                ),
                timeout=self.timeout_seconds,
            )
        except TimeoutError:
            self._audit(
                purpose=purpose,
                ok=False,
                max_tokens=max_tokens,
                error="timeout",
            )
            return None
        except Exception as exc:  # noqa: BLE001 - ephemeral is best effort
            self._audit(
                purpose=purpose,
                ok=False,
                max_tokens=max_tokens,
                error=str(exc),
            )
            return None
        raw_content = _extract_content(result)
        parsed = _parse_json_object(raw_content)
        finish_reason = _result_finish_reason(result)
        if parsed is None:
            empty_content = not str(raw_content or "").strip()
            if isinstance(result, Mapping):
                reasoning_stripped = bool(
                    result.get(
                        "raw_reasoning_stripped",
                        result.get("rawReasoningStripped", False),
                    )
                )
            else:
                reasoning_stripped = bool(
                    getattr(result, "raw_reasoning_stripped", False)
                )
            if finish_reason == "length":
                error_kind = (
                    "truncated_in_reasoning"
                    if empty_content and reasoning_stripped
                    else "truncated_json"
                )
            elif empty_content:
                error_kind = "empty_content"
            else:
                error_kind = "invalid_json"
            self._audit(
                purpose=purpose,
                ok=False,
                max_tokens=max_tokens,
                result=result,
                error=error_kind,
                finish_reason=finish_reason,
            )
            return None
        self._audit(
            purpose=purpose,
            ok=True,
            max_tokens=max_tokens,
            result=result,
            parsed=parsed,
            finish_reason=finish_reason,
        )
        return parsed


__all__ = ["EphemeralContextRunner"]
