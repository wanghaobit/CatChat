"""Async OpenAI-compatible LLM client with usage/cache accounting.

Only the standard ``/chat/completions`` contract is used, so the runtime works
with DeepSeek, OpenAI and any compatible local gateway.  Reasoning fields are
explicitly discarded at the boundary: they are never exposed through
:class:`LLMResponse`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol, Self, runtime_checkable

import httpx

from .config import LlmConfig


class LLMError(RuntimeError):
    """Base error raised for transport or malformed response failures."""


class LLMHTTPError(LLMError):
    """HTTP-level failure from the LLM endpoint."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        response_text: str = "",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response_text = response_text


@dataclass
class LLMUsage:
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0

    @property
    def cache_hit_rate(self) -> float:
        if self.prompt_tokens <= 0:
            return 0.0
        return self.cached_tokens / self.prompt_tokens


@dataclass
class LLMToolCall:
    id: str = ""
    name: str = ""
    arguments_json: str = "{}"

    def __post_init__(self) -> None:
        if not isinstance(self.arguments_json, str):
            self.arguments_json = json.dumps(
                self.arguments_json, ensure_ascii=False, separators=(",", ":")
            )

    def parsed_arguments(self) -> dict[str, Any]:
        try:
            parsed = json.loads(self.arguments_json)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}


@dataclass
class LLMResponse:
    content: str | None = ""
    tool_calls: list[LLMToolCall] = field(default_factory=list)
    usage: LLMUsage = field(default_factory=LLMUsage)
    raw_reasoning_stripped: bool = False
    finish_reason: str = ""


@runtime_checkable
class LLMProvider(Protocol):
    """Minimal async provider protocol, easy to replace with a Mock in tests."""

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse: ...


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def parse_usage(raw_usage: dict[str, Any] | None) -> LLMUsage:
    """Parse usage metrics from DeepSeek and OpenAI compatible payloads."""

    if not isinstance(raw_usage, dict):
        return LLMUsage()
    prompt_tokens = _as_int(
        raw_usage.get("prompt_tokens", raw_usage.get("input_tokens"))
    )
    completion_tokens = _as_int(
        raw_usage.get("completion_tokens", raw_usage.get("output_tokens"))
    )
    cached_tokens = _as_int(raw_usage.get("prompt_cache_hit_tokens"))
    if cached_tokens == 0:
        details = raw_usage.get("prompt_tokens_details")
        if isinstance(details, dict):
            cached_tokens = _as_int(details.get("cached_tokens"))
    if cached_tokens == 0:
        details = raw_usage.get("input_tokens_details")
        if isinstance(details, dict):
            cached_tokens = _as_int(details.get("cached_tokens"))
    if cached_tokens == 0:
        cached_tokens = _as_int(raw_usage.get("cached_tokens"))
    if prompt_tokens > 0 and cached_tokens > prompt_tokens:
        cached_tokens = prompt_tokens
    return LLMUsage(
        prompt_tokens=prompt_tokens,
        cached_tokens=cached_tokens,
        completion_tokens=completion_tokens,
    )


def _extract_content(message: dict[str, Any]) -> str:
    content = message.get("content")
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and (
                part.get("type") == "text" or "text" in part
            ):
                parts.append(str(part.get("text", "")))
        return "".join(parts)
    return str(content)


def _parse_tool_calls(message: dict[str, Any]) -> list[LLMToolCall]:
    raw_calls: list[Any] = []
    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, list):
        raw_calls.extend(tool_calls)
    legacy = message.get("function_call")
    if isinstance(legacy, dict):
        raw_calls.append({"id": "call_legacy", "function": legacy})
    parsed: list[LLMToolCall] = []
    for index, raw_call in enumerate(raw_calls):
        if not isinstance(raw_call, dict):
            continue
        function = raw_call.get("function")
        if not isinstance(function, dict):
            function = {}
        call_id = str(
            raw_call.get("id")
            or function.get("id")
            or f"call_{index + 1}"
        )
        name = str(function.get("name") or raw_call.get("name") or "")
        arguments = function.get("arguments", raw_call.get("arguments", "{}"))
        if arguments is None:
            arguments = "{}"
        if not isinstance(arguments, str):
            arguments = json.dumps(
                arguments, ensure_ascii=False, separators=(",", ":")
            )
        parsed.append(LLMToolCall(id=call_id, name=name, arguments_json=arguments))
    return parsed


def _normalize_tool_schema(tool: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(tool, dict):
        return tool
    if "type" in tool or "function" in tool:
        return tool
    if "name" in tool:
        return {"type": "function", "function": dict(tool)}
    return tool


class OpenAICompatibleClient:
    """Async ``/chat/completions`` client built on :mod:`httpx`."""

    def __init__(
        self,
        base_url: str | LlmConfig | None = None,
        api_key: str = "",
        model: str = "deepseek-chat",
        *,
        config: LlmConfig | None = None,
        timeout: float = 90.0,
        transport: httpx.AsyncBaseTransport | None = None,
        http_client: httpx.AsyncClient | None = None,
        triage_model: str | None = None,
    ) -> None:
        if config is None and isinstance(base_url, LlmConfig):
            config = base_url
        if config is not None:
            self.base_url = config.base_url
            self.api_key = config.api_key
            self.model = config.model
            self.triage_model = triage_model or config.triage_model or config.model
        else:
            resolved_base = base_url if isinstance(base_url, str) and base_url else "https://api.deepseek.com/v1"
            self.base_url = resolved_base
            self.api_key = api_key
            self.model = model
            self.triage_model = triage_model or model
        self.timeout = float(timeout)
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=self.timeout, transport=transport
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.aclose()

    @property
    def client(self) -> httpx.AsyncClient:
        return self._client

    def _completions_url(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": model_override or self.model,
            "messages": messages,
            "stream": False,
        }
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        if tools:
            payload["tools"] = [_normalize_tool_schema(t) for t in tools]
            payload["tool_choice"] = "auto"
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        try:
            response = await self._client.post(
                self._completions_url(), headers=headers, json=payload
            )
        except httpx.HTTPError as exc:
            raise LLMError(f"LLM request failed: {exc}") from exc

        if response.status_code >= 400:
            body = response.text[:1000]
            raise LLMHTTPError(
                f"LLM endpoint returned HTTP {response.status_code}: {body}",
                status_code=response.status_code,
                response_text=body,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise LLMError(f"LLM endpoint returned non-JSON body: {response.text[:500]}") from exc
        if not isinstance(data, dict):
            raise LLMError("LLM response root is not a JSON object")
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            message = data.get("error") if isinstance(data.get("error"), dict) else None
            detail = message.get("message") if message else str(data)[:300]
            raise LLMError(f"LLM response missing choices: {detail}")
        first = choices[0] if isinstance(choices[0], dict) else {}
        raw_message = first.get("message")
        if not isinstance(raw_message, dict):
            raw_message = {}

        reasoning_values = [
            raw_message.get("reasoning_content"),
            raw_message.get("reasoning"),
        ]
        reasoning_stripped = any(
            (isinstance(value, str) and bool(value.strip()))
            or (not isinstance(value, str) and bool(value))
            for value in reasoning_values
            if value is not None
        )
        # Always discard reasoning fields: LLMResponse has no slot for them.
        content = _extract_content(raw_message)
        tool_calls = _parse_tool_calls(raw_message)
        usage = parse_usage(data.get("usage"))
        raw_finish_reason = first.get(
            "finish_reason", first.get("finishReason")
        )
        finish_reason = (
            str(raw_finish_reason or "").strip().lower()
        )
        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            raw_reasoning_stripped=reasoning_stripped,
            finish_reason=finish_reason,
        )

    async def complete_json(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model_override: str | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Convenience wrapper forcing OpenAI JSON Object mode."""

        return await self.complete(
            messages,
            tools=tools,
            json_mode=True,
            model_override=model_override,
            max_tokens=max_tokens,
        )


__all__ = [
    "LLMError",
    "LLMHTTPError",
    "LLMProvider",
    "LLMResponse",
    "LLMToolCall",
    "LLMUsage",
    "OpenAICompatibleClient",
    "parse_usage",
]
