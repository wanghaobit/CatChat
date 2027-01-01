from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from agent_runtime.config import LlmConfig
from agent_runtime.llm_client import (
    LLMHTTPError,
    LLMProvider,
    LLMResponse,
    LLMToolCall,
    LLMUsage,
    OpenAICompatibleClient,
    parse_usage,
)


@pytest.mark.asyncio
async def test_openai_client_tools_json_reasoning_and_deepseek_cache() -> None:
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("authorization"),
                "body": body,
            }
        )
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "我先看看记忆。",
                            "reasoning_content": "SECRET CHAIN OF THOUGHT",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "read_memory",
                                        "arguments": '{"section":"长期记忆"}',
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {
                    "prompt_tokens": 1000,
                    "completion_tokens": 120,
                    "prompt_cache_hit_tokens": 860,
                },
            },
        )

    config = LlmConfig(
        base_url="https://llm.example/v1",
        api_key="sk-test",
        model="deepseek-chat",
        triage_model="deepseek-triage",
    )
    transport = httpx.MockTransport(handler)
    async with OpenAICompatibleClient(config, transport=transport) as client:
        assert isinstance(client, LLMProvider)
        messages = [
            {"role": "system", "content": "sys"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "看看这张图"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64,AAAA"},
                    },
                ],
            },
        ]
        tools = [
            {
                "name": "read_memory",
                "description": "读取记忆",
                "parameters": {"type": "object", "properties": {}},
            }
        ]
        response = await client.complete(
            messages,
            tools=tools,
            json_mode=True,
            model_override="deepseek-override",
        )

    assert len(captured) == 1
    sent = captured[0]
    assert sent["url"] == "https://llm.example/v1/chat/completions"
    assert sent["auth"] == "Bearer sk-test"
    assert sent["body"]["model"] == "deepseek-override"
    assert sent["body"]["response_format"] == {"type": "json_object"}
    assert sent["body"]["messages"] == messages  # multimodal content passes through
    assert sent["body"]["tools"][0]["type"] == "function"
    assert sent["body"]["tools"][0]["function"]["name"] == "read_memory"

    assert isinstance(response, LLMResponse)
    assert response.content == "我先看看记忆。"
    assert "SECRET" not in (response.content or "")
    assert response.raw_reasoning_stripped is True
    assert response.finish_reason == "tool_calls"
    assert response.usage == LLMUsage(
        prompt_tokens=1000, cached_tokens=860, completion_tokens=120
    )
    assert response.usage.cache_hit_rate == pytest.approx(0.86)
    assert len(response.tool_calls) == 1
    call = response.tool_calls[0]
    assert isinstance(call, LLMToolCall)
    assert call.id == "call_1"
    assert call.name == "read_memory"
    assert call.arguments_json == '{"section":"长期记忆"}'
    assert call.parsed_arguments() == {"section": "长期记忆"}


@pytest.mark.asyncio
async def test_openai_client_openai_cached_tokens_and_http_error() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "好的",
                                "reasoning": "hidden",
                            }
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 500,
                        "completion_tokens": 20,
                        "prompt_tokens_details": {"cached_tokens": 400},
                    },
                },
            )
        return httpx.Response(429, json={"error": {"message": "rate limited"}})

    transport = httpx.MockTransport(handler)
    client = OpenAICompatibleClient(
        base_url="https://api.openai.com/v1/chat/completions",
        api_key="k",
        model="gpt-test",
        transport=transport,
    )
    try:
        response = await client.complete([{"role": "user", "content": "hi"}])
        assert response.content == "好的"
        assert response.raw_reasoning_stripped is True
        assert response.usage.cached_tokens == 400
        assert response.usage.prompt_tokens == 500
        assert response.usage.completion_tokens == 20
        assert response.tool_calls == []
        with pytest.raises(LLMHTTPError) as exc_info:
            await client.complete([{"role": "user", "content": "hi"}])
        assert exc_info.value.status_code == 429
    finally:
        await client.aclose()

    # Direct usage parser compatibility.
    assert parse_usage(
        {"prompt_tokens": 10, "prompt_cache_hit_tokens": 7, "completion_tokens": 2}
    ).cached_tokens == 7
    assert parse_usage(
        {"prompt_tokens": 10, "prompt_tokens_details": {"cached_tokens": 8}}
    ).cached_tokens == 8
    assert parse_usage(None) == LLMUsage()
    assert LLMToolCall(arguments_json={"a": 1}).arguments_json == '{"a":1}'
