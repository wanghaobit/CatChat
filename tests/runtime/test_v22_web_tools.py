from __future__ import annotations

import asyncio
import base64
import json
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_runtime.channels.base import ChannelAdapter
from agent_runtime.config import (
    BotConfig,
    LlmConfig,
    RuntimeConfig,
    RuntimeDefaults,
    WebToolsConfig,
    load_config,
)
from agent_runtime.llm_client import LLMResponse, LLMUsage
from agent_runtime.main import AgentRuntimeManager
from agent_runtime.runtime_overrides import (
    apply_overrides_to_config,
    build_public_config_view,
    load_runtime_overrides,
    update_bot_runtime_config,
)
from agent_runtime.tool_registry import ToolRegistry, TurnContext
from agent_runtime.tools import web_tools
from agent_runtime.tools.web_tools import (
    MAX_FETCH_BYTES,
    WebTools,
    validate_public_url,
)


class FakeAuditStore:
    def __init__(self) -> None:
        self.audits: list[dict[str, Any]] = []

    def record_audit(
        self,
        event_type: str,
        *,
        channel_type: str | None = None,
        channel_id: str | None = None,
        detail: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        del kwargs
        self.audits.append(
            {
                "event_type": event_type,
                "channel_type": channel_type,
                "channel_id": channel_id,
                "detail": dict(detail or {}),
            }
        )


class _RecordingLLM:
    def __init__(self, _config: LlmConfig | None = None) -> None:
        self.calls: list[Any] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        json_mode: bool = False,
        model_override: str | None = None,
    ) -> LLMResponse:
        del messages, tools, json_mode, model_override
        return LLMResponse(content="ok", usage=LLMUsage())

    async def aclose(self) -> None:
        return None


class _RecordingAdapter(ChannelAdapter):
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def send_text(
        self,
        channel_id: str,
        text: str,
        *,
        reply_to_id: str | None = None,
        image_path: str | None = None,
        client_nonce: str | None = None,
    ) -> dict[str, Any]:
        del reply_to_id, image_path, client_nonce
        self.sent.append({"channel_id": channel_id, "text": text})
        return {"ok": True, "id": "m-1"}

    async def set_typing(self, channel_id: str, is_typing: bool) -> None:
        del channel_id, is_typing

    async def get_channel_state(self, channel_id: str) -> dict[str, Any]:
        return {"conversationId": channel_id, "inFlightSpeakers": []}


def _patch_public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_getaddrinfo(
        host: str, port: int, *args: Any, **kwargs: Any
    ) -> list[Any]:
        del host, args, kwargs
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("93.184.216.34", int(port)),
            )
        ]

    monkeypatch.setattr(web_tools.socket, "getaddrinfo", fake_getaddrinfo)


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/resource",
        "http://localhost/",
        "http://sub.localhost/",
        "http://foo.local/",
        "http://foo.internal/",
        "http://foo.localdomain/",
        "http://127.0.0.1/",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data",
        "http://100.64.0.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::ffff:169.254.169.254]/",
    ],
)
async def test_validate_public_url_blocks_ssrf_targets(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_public_dns(monkeypatch)
    result = await validate_public_url(url)
    assert result["ok"] is False, url
    assert result["error"] == "ssrf_blocked", url


async def test_validate_public_url_allows_public_host_and_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_public_dns(monkeypatch)
    allowed = await validate_public_url(
        "https://public.example/article?id=1"
    )
    assert allowed["ok"] is True
    assert allowed["hostname"] == "public.example"
    assert allowed["addresses"] == ["93.184.216.34"]
    literal = await validate_public_url("https://93.184.216.34/page")
    assert literal["ok"] is True
    assert literal["addresses"] == ["93.184.216.34"]

    # Any blocked IP among all DNS answers must reject the hostname.
    def mixed_getaddrinfo(
        host: str, port: int, *args: Any, **kwargs: Any
    ) -> list[Any]:
        del host, args, kwargs
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("93.184.216.34", int(port)),
            ),
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("10.0.0.8", int(port)),
            ),
        ]

    monkeypatch.setattr(web_tools.socket, "getaddrinfo", mixed_getaddrinfo)
    mixed = await validate_public_url("https://mixed.example/")
    assert mixed["ok"] is False
    assert mixed["error"] == "ssrf_blocked"


async def test_fetch_url_blocks_redirect_to_localhost_and_restricts_hops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_public_dns(monkeypatch)
    requests_seen: list[str] = []
    local_hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(str(request.url))
        if request.url.host == "public.example":
            return httpx.Response(
                302,
                headers={
                    "Location": "http://127.0.0.1:8788/local/config"
                },
            )
        local_hits.append(str(request.url))
        return httpx.Response(200, text="should never be reached")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        tools = WebTools(WebToolsConfig(), client=client)
        result = await tools.fetch_url("https://public.example/start")
    assert result["ok"] is False
    assert result["error"] == "ssrf_blocked"
    assert local_hits == []
    assert len(requests_seen) == 1

    # Safe multi-hop redirects are followed manually and final URL reported.
    def safe_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(
                301, headers={"Location": "/middle"}
            )
        if request.url.path == "/middle":
            return httpx.Response(
                307,
                headers={"Location": "https://public.example/final"},
            )
        return httpx.Response(
            200,
            headers={"Content-Type": "text/plain"},
            text="safe final text",
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(safe_handler)
    ) as client:
        tools = WebTools(WebToolsConfig(), client=client)
        followed = await tools.fetch_url("https://public.example/start")
    assert followed["ok"] is True
    assert followed["url"] == "https://public.example/final"
    assert followed["content"] == "safe final text"

    # More than five redirects is rejected deterministically.
    def loop_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302, headers={"Location": str(request.url)}
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(loop_handler)
    ) as client:
        tools = WebTools(WebToolsConfig(), client=client)
        looped = await tools.fetch_url("https://public.example/loop")
    assert looped["ok"] is False
    assert looped["error"] == "too_many_redirects"


async def test_fetch_url_html_cleaning_binary_cap_and_max_chars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_public_dns(monkeypatch)
    store = FakeAuditStore()
    html = (
        "<!doctype html><html><head>"
        "<title>  测试标题  </title>"
        "<style>body { color: red; }</style>"
        "<script>alert('secret-script')</script>"
        "</head><body>"
        "<h1>主标题</h1>"
        "<p>Hello <b>world</b> &amp; friends</p>"
        "<noscript>NO_SCRIPT_TEXT</noscript>"
        "<svg><text>SVG_SECRET</text></svg>"
        "<template>TEMPLATE_SECRET</template>"
        "<iframe>IFRAME_SECRET</iframe>"
        "</body></html>"
    )

    def html_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            content=html.encode("utf-8"),
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(html_handler)
    ) as client:
        tools = WebTools(
            WebToolsConfig(fetch_max_chars=8000),
            client=client,
            store=store,
        )
        result = await tools.fetch_url("https://public.example/page")
    assert result["ok"] is True
    assert result["status_code"] == 200
    assert result["title"] == "测试标题"
    assert result["truncated"] is False
    content = result["content"]
    assert "主标题" in content
    assert "Hello world & friends" in content
    for hidden_text in (
        "secret-script",
        "color: red",
        "NO_SCRIPT_TEXT",
        "SVG_SECRET",
        "TEMPLATE_SECRET",
        "IFRAME_SECRET",
    ):
        assert hidden_text not in content
    web_audits = [
        item for item in store.audits if item["event_type"] == "web_op"
    ]
    assert web_audits
    assert web_audits[-1]["detail"]["operation"] == "fetch_url"

    # JSON is decoded directly (no HTML extraction).
    def json_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json; charset=utf-8"},
            content=b'{"hello": "world"}',
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(json_handler)
    ) as client:
        tools = WebTools(WebToolsConfig(), client=client)
        json_result = await tools.fetch_url("https://public.example/data")
    assert json_result["ok"] is True
    assert json_result["title"] == ""
    assert json.loads(json_result["content"]) == {"hello": "world"}

    # Binary responses are rejected.
    def binary_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            headers={"Content-Type": "application/octet-stream"},
            content=b"\x00\x01\x02binary",
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(binary_handler)
    ) as client:
        tools = WebTools(WebToolsConfig(), client=client)
        binary_result = await tools.fetch_url("https://public.example/file")
    assert binary_result["ok"] is False
    assert binary_result["error"] == "unsupported_content_type"

    # max_chars truncation including the 12000 hard cap.
    long_text = "A" * 20_000

    def long_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            headers={"Content-Type": "text/plain; charset=utf-8"},
            text=long_text,
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(long_handler)
    ) as client:
        tools = WebTools(
            WebToolsConfig(fetch_max_chars=50), client=client
        )
        capped = await tools.fetch_url("https://public.example/long")
        assert capped["ok"] is True
        assert len(capped["content"]) == 50
        assert capped["truncated"] is True
        hard_capped = await tools.fetch_url(
            "https://public.example/long", max_chars=20_000
        )
        assert len(hard_capped["content"]) == 12_000
        assert hard_capped["truncated"] is True

    # 1.5 MB streaming body cap.
    huge_body = b"Z" * (MAX_FETCH_BYTES + 100_000)

    def huge_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            headers={"Content-Type": "text/plain"},
            content=huge_body,
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(huge_handler)
    ) as client:
        tools = WebTools(WebToolsConfig(), client=client)
        huge = await tools.fetch_url(
            "https://public.example/huge", max_chars=12_000
        )
    assert huge["ok"] is True
    assert huge["truncated"] is True
    assert len(huge["content"]) == 12_000


def _provider_responses(
    requests_seen: list[httpx.Request],
) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(request)
        host = str(request.url.host or "")
        if host == "api.tavily.com":
            assert request.method == "POST"
            body = json.loads(request.content.decode("utf-8"))
            assert body["api_key"] == "tv-secret-key-1234"
            assert body["query"] == "最新消息"
            assert body["max_results"] in {5, 8}
            assert body["search_depth"] == "basic"
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "Tavily Title",
                            "url": "https://tavily.example/result",
                            "content": "Tavily snippet",
                        }
                    ]
                },
            )
        if host == "google.serper.dev":
            assert request.method == "POST"
            assert (
                request.headers.get("X-API-KEY")
                == "serper-secret-key-1234"
            )
            body = json.loads(request.content.decode("utf-8"))
            assert body["q"] == "最新消息"
            assert body["num"] in {5, 8}
            return httpx.Response(
                200,
                json={
                    "organic": [
                        {
                            "title": "Serper Title",
                            "link": "https://serper.example/result",
                            "snippet": "Serper snippet",
                        }
                    ]
                },
            )
        if host == "api.search.brave.com":
            assert request.method == "GET"
            assert (
                request.headers.get("X-Subscription-Token")
                == "brave-secret-key-1234"
            )
            assert request.url.params.get("q") == "最新消息"
            assert request.url.params.get("count") in {"5", "8"}
            return httpx.Response(
                200,
                json={
                    "web": {
                        "results": [
                            {
                                "title": "Brave Title",
                                "url": "https://brave.example/result",
                                "description": "Brave snippet",
                            }
                        ]
                    }
                },
            )
        if host == "html.duckduckgo.com":
            assert request.method == "GET"
            assert "Mozilla" in (request.headers.get("User-Agent") or "")
            assert request.url.params.get("q") == "最新消息"
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                text=(
                    '<div class="result results_links">'
                    '<h2 class="result__title">'
                    '<a class="result__a" '
                    'href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fddg.example%2Fpath%3Fa%3D1%26b%3D2&amp;rut=abc">'
                    "DDG <b>Title</b></a></h2>"
                    '<a class="result__snippet" href="x">'
                    "DDG snippet &amp; more</a>"
                    "</div>"
                    '<div class="result results_links">'
                    '<a class="result-link" href="https://ddg.example/second">'
                    "Second Title</a>"
                    '<div class="result-snippet">Second snippet</div>'
                    "</div>"
                ),
            )
        raise AssertionError(f"unexpected host: {host}")

    return handler


@pytest.mark.parametrize(
    ("config", "expected_provider", "expected_url", "expected_title"),
    [
        (
            WebToolsConfig(
                provider="auto",
                tavily_api_key="tv-secret-key-1234",
                serper_api_key="serper-secret-key-1234",
                brave_api_key="brave-secret-key-1234",
            ),
            "tavily",
            "https://tavily.example/result",
            "Tavily Title",
        ),
        (
            WebToolsConfig(
                provider="auto",
                serper_api_key="serper-secret-key-1234",
                brave_api_key="brave-secret-key-1234",
            ),
            "serper",
            "https://serper.example/result",
            "Serper Title",
        ),
        (
            WebToolsConfig(
                provider="auto",
                brave_api_key="brave-secret-key-1234",
            ),
            "brave",
            "https://brave.example/result",
            "Brave Title",
        ),
        (
            WebToolsConfig(provider="auto"),
            "duckduckgo",
            "https://ddg.example/path?a=1&b=2",
            "DDG Title",
        ),
        (
            WebToolsConfig(
                provider="duckduckgo",
                tavily_api_key="tv-secret-key-1234",
            ),
            "duckduckgo",
            "https://ddg.example/path?a=1&b=2",
            "DDG Title",
        ),
    ],
)
async def test_web_search_provider_routing_parsing_and_limits(
    config: WebToolsConfig,
    expected_provider: str,
    expected_url: str,
    expected_title: str,
) -> None:
    requests_seen: list[httpx.Request] = []
    store = FakeAuditStore()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            _provider_responses(requests_seen)
        )
    ) as client:
        tools = WebTools(config, client=client, store=store)
        result = await tools.web_search("  最新消息  ", limit=5)
        assert result["ok"] is True
        assert result["provider"] == expected_provider
        assert result["query"] == "最新消息"
        assert result["results"][0]["title"] == expected_title
        assert result["results"][0]["url"] == expected_url
        assert result["results"][0]["snippet"]
        if expected_provider == "duckduckgo":
            assert result["results"][0]["snippet"] == "DDG snippet & more"
            assert result["results"][1]["url"] == "https://ddg.example/second"
        # Limit is clamped into 1..8 for request parameters.
        await tools.web_search("最新消息", limit=99)
        if expected_provider in {"tavily", "serper"}:
            body = json.loads(requests_seen[-1].content.decode("utf-8"))
            assert body.get("max_results", body.get("num")) == 8
        elif expected_provider == "brave":
            assert requests_seen[-1].url.params.get("count") == "8"
    web_audits = [
        item for item in store.audits if item["event_type"] == "web_op"
    ]
    assert len(web_audits) >= 2
    assert all(
        item["detail"]["operation"] == "web_search"
        for item in web_audits
    )


async def test_web_search_errors_redact_keys_and_never_raise() -> None:
    secret = "tv-super-secret-key-9999"
    store = FakeAuditStore()

    def handler(request: httpx.Request) -> httpx.Response:
        del request
        raise httpx.ConnectError(f"network failed using {secret}")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        tools = WebTools(
            WebToolsConfig(
                provider="tavily",
                tavily_api_key=secret,
            ),
            client=client,
            store=store,
        )
        failed = await tools.web_search("查询")
    assert failed["ok"] is False
    assert failed["error"]
    assert failed["message"]
    assert secret not in json.dumps(failed, ensure_ascii=False)
    assert secret not in json.dumps(store.audits, ensure_ascii=False)

    def status_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            429,
            json={"error": f"rate limited {secret}"},
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(status_handler)
    ) as client:
        tools = WebTools(
            WebToolsConfig(
                provider="tavily",
                tavily_api_key=secret,
            ),
            client=client,
            store=store,
        )
        limited = await tools.web_search("查询")
    assert limited["ok"] is False
    assert secret not in json.dumps(limited, ensure_ascii=False)

    def parse_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            content=b"not-json",
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(parse_handler)
    ) as client:
        tools = WebTools(
            WebToolsConfig(
                provider="tavily",
                tavily_api_key=secret,
            ),
            client=client,
        )
        parse_failed = await tools.web_search("查询")
    assert parse_failed["ok"] is False
    assert parse_failed["error"] == "parse_error"
    assert secret not in json.dumps(parse_failed, ensure_ascii=False)

    # Missing explicit provider key also returns structured error.
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={})
        )
    ) as client:
        tools = WebTools(
            WebToolsConfig(provider="serper"), client=client
        )
        missing_key = await tools.web_search("查询")
    assert missing_key["ok"] is False
    assert missing_key["error"] == "missing_api_key"


async def test_web_tools_disabled_and_direct_web_disabled_errors() -> None:
    store = FakeAuditStore()
    tools = WebTools(
        WebToolsConfig(),
        enabled=False,
        store=store,
    )
    search_result = await tools.web_search("查询")
    fetch_result = await tools.fetch_url("https://93.184.216.34/")
    assert search_result == {
        "ok": False,
        "error": "web_disabled",
        "message": "当前 Bot 未开启联网能力",
    }
    assert fetch_result == search_result
    assert all(
        item["event_type"] == "web_op"
        and item["detail"]["error"] == "web_disabled"
        for item in store.audits
    )


def test_web_config_env_and_public_view_masking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WEB_SEARCH_PROVIDER", "serper")
    monkeypatch.setenv("TAVILY_API_KEY", "tv-env-secret")
    monkeypatch.setenv("SERPER_API_KEY", "serper-env-secret")
    monkeypatch.setenv("BRAVE_API_KEY", "brave-env-secret")
    monkeypatch.setenv("WEB_FETCH_TIMEOUT_SECONDS", "7.5")
    monkeypatch.setenv("WEB_FETCH_MAX_CHARS", "1234")
    env_config = WebToolsConfig()
    assert env_config.provider == "serper"
    assert env_config.tavily_api_key == "tv-env-secret"
    assert env_config.serper_api_key == "serper-env-secret"
    assert env_config.brave_api_key == "brave-env-secret"
    assert env_config.fetch_timeout_seconds == 7.5
    assert env_config.fetch_max_chars == 1234

    bot = BotConfig(
        id="xiaohe",
        display_name="小禾",
        account_id="xiaohe",
        bot_token="test-token",
        enable_web=False,
    )
    config = RuntimeConfig(
        control_host="127.0.0.1",
        control_port=8788,
        chat_server_url="http://127.0.0.1:1",
        bots_dir=tmp_path / "bots",
        defaults=RuntimeDefaults(
            llm=LlmConfig(
                base_url="http://127.0.0.1:1/v1",
                model="mock-model",
                triage_model="mock-model",
                context_window_tokens=32000,
            ),
            web=env_config,
        ),
        bots=[bot],
    )
    view = build_public_config_view(config)
    dumped = json.dumps(view, ensure_ascii=False)
    for secret in (
        "tv-env-secret",
        "serper-env-secret",
        "brave-env-secret",
    ):
        assert secret not in dumped
    assert view["web"] == {
        "provider": "serper",
        "tavilyKeyConfigured": True,
        "serperKeyConfigured": True,
        "braveKeyConfigured": True,
    }
    assert view["bots"][0]["enableWeb"] is False

    repo_root = Path(__file__).resolve().parents[2]
    env_example = (repo_root / ".env.example").read_text(encoding="utf-8")
    assert "WEB_SEARCH_PROVIDER=auto" in env_example
    assert "TAVILY_API_KEY" in env_example
    assert "SERPER_API_KEY" in env_example
    assert "BRAVE_API_KEY" in env_example
    example_config = load_config(
        repo_root / "bots.yaml.example",
        env={
            "WEB_SEARCH_PROVIDER": "brave",
            "BRAVE_API_KEY": "example-brave-key",
            "WEB_FETCH_TIMEOUT_SECONDS": "9",
            "WEB_FETCH_MAX_CHARS": "2222",
        },
    )
    assert example_config.defaults.web.provider == "brave"
    assert example_config.defaults.web.brave_api_key == "example-brave-key"
    assert example_config.defaults.web.fetch_timeout_seconds == 9.0
    assert example_config.defaults.web.fetch_max_chars == 2222
    assert all(bot.enable_web is True for bot in example_config.bots)

    template = (
        repo_root / "agent_runtime" / "templates" / "AGENT.md"
    ).read_text(encoding="utf-8")
    assert "web_search" in template
    assert "fetch_url" in template
    assert (
        "查到信息后请用平时和朋友聊天的自然口吻转述，"
        "不要粘贴搜索报告、不要列一二三点或生硬甩一堆链接。"
        in template
    )


def test_tool_registry_dynamic_web_visibility_and_descriptions() -> None:
    store = FakeAuditStore()
    registry = ToolRegistry(
        web_config=WebToolsConfig(),
        store=store,
        enable_web=True,
    )
    assert "web_search" in registry.names
    assert "fetch_url" in registry.names
    for name in ("web_search", "fetch_url"):
        description = next(
            tool["function"]["description"]
            for tool in registry.export_tools()
            if tool["function"]["name"] == name
        )
        assert (
            "查到信息后请用平时和朋友聊天的自然口吻转述，"
            "不要粘贴搜索报告、不要列一二三点或生硬甩一堆链接。"
            in description
        )
    registry.set_enable_web(False)
    assert "web_search" not in registry.names
    assert "fetch_url" not in registry.names
    disabled_result = json.loads(
        asyncio.run(
            registry.execute(
                "web_search",
                {"query": "test"},
                TurnContext(
                    channel_type="cli",
                    channel_id="terminal",
                    channel_label="终端 CLI",
                ),
            )
        )
    )
    assert disabled_result["ok"] is False
    assert disabled_result["error"] == "web_disabled"
    registry.set_enable_web(True)
    assert "web_search" in registry.names
    assert "fetch_url" in registry.names

    bot_disabled = ToolRegistry(
        bot_config=BotConfig(
            id="x",
            display_name="X",
            account_id="x",
            enable_web=False,
        ),
    )
    assert bot_disabled.enable_web is False
    assert "web_search" not in bot_disabled.names


async def test_enable_web_hot_toggle_persist_and_reload(
    tmp_path: Path,
) -> None:
    yaml_path = tmp_path / "bots.yaml"
    yaml_path.write_text(
        (
            "runtime:\n"
            f"  bots_dir: \"{(tmp_path / 'bots').as_posix()}\"\n"
            "providers:\n"
            "  deepseek:\n"
            "    base_url: \"https://deepseek.test/v1\"\n"
            "    api_key: \"sk-global-secret\"\n"
            "    default_model: \"deepseek-chat\"\n"
            "defaults:\n"
            "  llm:\n"
            "    provider: \"deepseek\"\n"
            "    base_url: \"https://deepseek.test/v1\"\n"
            "    api_key: \"sk-global-secret\"\n"
            "    model: \"deepseek-chat\"\n"
            "    triage_model: \"deepseek-triage\"\n"
            "  web:\n"
            "    provider: \"auto\"\n"
            "    tavily_api_key: \"tv-hot-secret\"\n"
            "bots:\n"
            "  - id: \"xiaohe\"\n"
            "    display_name: \"小禾\"\n"
            "    account_id: \"xiaohe\"\n"
            "    enable_web: true\n"
        ),
        encoding="utf-8",
    )
    config = load_config(yaml_path, env={})
    manager = AgentRuntimeManager(
        config,
        llm_factory=lambda _bot, resolved: _RecordingLLM(resolved),
        adapter_factory=lambda _bot, _actor, _cfg: _RecordingAdapter(),
        start_control_bus=False,
        read_delay_range=(0.0, 0.0),
        in_flight_wait_sec=0.0,
    )
    await manager.start()
    try:
        actor = manager.actors["xiaohe"]
        assert actor.enable_web is True
        assert actor.tool_registry.enable_web is True
        assert "web_search" in actor.tool_registry.names
        assert (
            actor.tool_registry.web_config is config.defaults.web
        )
        assert actor.web_config is config.defaults.web

        disabled = await update_bot_runtime_config(
            manager, "xiaohe", {"enableWeb": False}
        )
        assert disabled["bots"][0]["enableWeb"] is False
        assert config.bots[0].enable_web is False
        assert actor.enable_web is False
        assert actor.tool_registry.enable_web is False
        assert "web_search" not in actor.tool_registry.names
        assert "fetch_url" not in actor.tool_registry.names
        disabled_call = json.loads(
            await actor.tool_registry.execute(
                "web_search",
                {"query": "test"},
                TurnContext(
                    channel_type="cli",
                    channel_id="terminal",
                    channel_label="终端 CLI",
                ),
            )
        )
        assert disabled_call["error"] == "web_disabled"

        enabled = await update_bot_runtime_config(
            manager, "xiaohe", {"enable_web": True}
        )
        assert enabled["bots"][0]["enableWeb"] is True
        assert actor.tool_registry.enable_web is True
        assert "web_search" in actor.tool_registry.names
        assert "fetch_url" in actor.tool_registry.names

        await update_bot_runtime_config(
            manager, "xiaohe", {"enableWeb": False}
        )
        assert "web_search" not in actor.tool_registry.names
    finally:
        await manager.stop()

    override_path = tmp_path / "bots" / "_runtime_overrides.json"
    assert override_path.is_file()
    persisted = json.loads(override_path.read_text(encoding="utf-8"))
    assert persisted["bots"]["xiaohe"]["enable_web"] is False
    assert "tv-hot-secret" not in override_path.read_text(encoding="utf-8")
    reloaded = load_config(yaml_path, env={})
    apply_overrides_to_config(
        reloaded, load_runtime_overrides(tmp_path / "bots")
    )
    assert reloaded.bots[0].enable_web is False
    assert build_public_config_view(reloaded)["bots"][0]["enableWeb"] is False
    assert "tv-hot-secret" not in json.dumps(
        build_public_config_view(reloaded)
    )


@pytest.mark.parametrize(
    ("url", "expected_reason"),
    [
        ("http://[64:ff9b::127.0.0.1]/", "nat64_private"),
        ("http://[64:ff9b:1::1]/", "nat64_local"),
        ("http://[2002:7f00:0001::1]/", None),
        ("http://[2002:0a00:0001::1]/", None),
        (
            "http://[2001:0000:4136:e378:8000:0000:f5ff:fffe]/",
            None,
        ),
    ],
)
async def test_validate_public_url_blocks_ipv6_transition_targets(
    url: str, expected_reason: str | None
) -> None:
    result = await validate_public_url(url)
    assert result["ok"] is False, url
    assert result["error"] == "ssrf_blocked", url
    if expected_reason is not None:
        assert result["reason"] == expected_reason, url


async def test_validate_public_url_credentials_and_public_ipv6() -> None:
    store = FakeAuditStore()
    credentials_result = await validate_public_url(
        "https://user:pass@example.com/secret"
    )
    assert credentials_result["ok"] is False
    assert credentials_result["error"] == "ssrf_blocked"
    assert credentials_result["reason"] == "credentials_not_allowed"
    assert "user:pass" not in json.dumps(
        credentials_result, ensure_ascii=False
    )

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"must not request credentialed URL: {request.url}")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        tools = WebTools(WebToolsConfig(), client=client, store=store)
        fetched = await tools.fetch_url(
            "https://user:pass@example.com/secret"
        )
    assert fetched["ok"] is False
    assert fetched["error"] == "ssrf_blocked"
    assert fetched["reason"] == "credentials_not_allowed"
    assert "user:pass" not in json.dumps(fetched, ensure_ascii=False)
    assert "user:pass" not in json.dumps(store.audits, ensure_ascii=False)

    public_v6 = await validate_public_url(
        "https://[2606:4700:4700::1111]/"
    )
    assert public_v6["ok"] is True
    assert public_v6["hostname"] == "2606:4700:4700::1111"
    # Public embedded IPv4 transitions remain allowed.
    assert (await validate_public_url("http://[64:ff9b::8.8.8.8]/"))[
        "ok"
    ] is True
    assert (
        await validate_public_url("http://[2002:0808:0808::1]/")
    )["ok"] is True


async def test_fetch_url_short_circuits_http_errors_without_streaming_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_public_dns(monkeypatch)

    async def fail_read_body(self: Any, response: Any) -> Any:
        del self, response
        raise AssertionError("streaming body must not be consumed")

    monkeypatch.setattr(WebTools, "_read_response_body", fail_read_body)

    for status in (404, 500, 304):
        def handler(
            request: httpx.Request, status_code: int = status
        ) -> httpx.Response:
            del request
            return httpx.Response(
                status_code,
                headers={"Content-Type": "application/octet-stream"},
                content=b"X" * 4096,
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            tools = WebTools(WebToolsConfig(), client=client)
            result = await tools.fetch_url("https://public.example/error")
        assert result["ok"] is False, status
        assert result["error"] == "http_error", status
        assert result["status_code"] == status


@pytest.mark.parametrize(
    "payload",
    [
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 16,
        b"\xff\xd8\xff\xe0" + b"\x00" * 16,
        b"GIF89a" + b"\x00" * 16,
        b"%PDF-1.7\n" + b"\x00" * 16,
        b"PK\x03\x04" + b"\x00" * 16,
        b"plain-text\x00with-nul",
    ],
)
async def test_fetch_url_sniffs_missing_content_type_binary(
    payload: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_public_dns(monkeypatch)
    store = FakeAuditStore()

    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, content=payload)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        tools = WebTools(WebToolsConfig(), client=client, store=store)
        result = await tools.fetch_url("https://public.example/binary")
    assert result["ok"] is False
    assert result["error"] == "unsupported_content_type"
    assert result["status_code"] == 200
    assert any(
        audit["event_type"] == "web_op"
        and audit["detail"].get("error") == "unsupported_content_type"
        for audit in store.audits
    )


async def test_fetch_url_allows_missing_content_type_utf8_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_public_dns(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, content="你好，世界".encode())

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        tools = WebTools(WebToolsConfig(), client=client)
        result = await tools.fetch_url("https://public.example/text")
    assert result["ok"] is True
    assert result["content"] == "你好，世界"


@pytest.mark.parametrize(
    "challenge_html",
    [
        (
            '<html><body><div class="anomaly-modal">'
            "Please complete the following challenge</div></body></html>"
        ),
        "<html><body>Bots use DuckDuckGo too; cc=botnet</body></html>",
    ],
)
async def test_duckduckgo_detects_challenge_and_status_202(
    challenge_html: str,
) -> None:
    def status_202_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            202,
            headers={"Content-Type": "text/html"},
            text="<html><body>challenge</body></html>",
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(status_202_handler)
    ) as client:
        tools = WebTools(
            WebToolsConfig(provider="duckduckgo"), client=client
        )
        status_result = await tools.web_search("test")
    assert status_result["ok"] is False
    assert status_result["error"] == "rate_limited"
    assert "Tavily" in status_result["message"]

    def challenge_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text=challenge_html,
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(challenge_handler)
    ) as client:
        tools = WebTools(
            WebToolsConfig(provider="duckduckgo"), client=client
        )
        challenge_result = await tools.web_search("test")
    assert challenge_result["ok"] is False
    assert challenge_result["error"] == "rate_limited"
    assert "Tavily" in challenge_result["message"]


def test_duckduckgo_parser_matches_exact_class_tokens() -> None:
    actions_html = (
        '<a class="result__actions" href="https://example.com/actions">'
        "Actions</a>"
    )
    assert web_tools._parse_duckduckgo_html(actions_html, 5) == []
    valid_html = (
        '<a class="result__a extra-class" '
        'href="https://example.com/result">Exact Title</a>'
    )
    parsed = web_tools._parse_duckduckgo_html(valid_html, 5)
    assert len(parsed) == 1
    assert parsed[0]["title"] == "Exact Title"
    assert parsed[0]["url"] == "https://example.com/result"


async def test_tool_registry_execute_tool_tolerates_malformed_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[tuple[str, int]] = []

    async def fake_web_search(
        self: Any,
        query: str,
        limit: int = 5,
        ctx: Any = None,
    ) -> dict[str, Any]:
        del self, ctx
        captured.append((query, limit))
        return {
            "ok": True,
            "provider": "duckduckgo",
            "query": query,
            "results": [],
        }

    monkeypatch.setattr(web_tools.WebTools, "web_search", fake_web_search)
    registry = ToolRegistry(
        web_config=WebToolsConfig(provider="duckduckgo"),
        store=FakeAuditStore(),
        enable_web=True,
    )
    ctx = TurnContext(
        channel_type="cli",
        channel_id="terminal",
        channel_label="终端 CLI",
    )
    for arguments, expected_limit in (
        ('{"query": "test", "limit": "not-a-number"}', 5),
        ('{"query": "test", "limit": []}', 5),
        ('{"query": "test", "limit": "7"}', 7),
    ):
        raw = await registry.execute_tool(
            "web_search", arguments, ctx
        )
        result = json.loads(raw)
        assert result["ok"] is True, arguments
        assert captured[-1] == ("test", expected_limit), arguments


async def test_validate_public_url_fake_ip_dns_allow_and_literal_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_fake_ip_dns(
        host: str, port: int, *args: Any, **kwargs: Any
    ) -> list[Any]:
        del host, args, kwargs
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("198.18.0.43", int(port)),
            )
        ]

    monkeypatch.setattr(web_tools.socket, "getaddrinfo", fake_fake_ip_dns)
    allowed = await validate_public_url("https://github.com/cat")
    assert allowed["ok"] is True
    assert allowed["hostname"] == "github.com"
    assert allowed["addresses"] == ["198.18.0.43"]

    disallowed = await validate_public_url(
        "https://github.com/cat", allow_fake_ip_dns=False
    )
    assert disallowed["ok"] is False
    assert disallowed["error"] == "ssrf_blocked"

    literal = await validate_public_url("http://198.18.0.43/")
    assert literal["ok"] is False
    assert literal["error"] == "ssrf_blocked"

    # A mixed answer containing a real private address is still blocked.
    def mixed_dns(
        host: str, port: int, *args: Any, **kwargs: Any
    ) -> list[Any]:
        del host, args, kwargs
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("198.18.0.43", int(port)),
            ),
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("10.0.0.8", int(port)),
            ),
        ]

    monkeypatch.setattr(web_tools.socket, "getaddrinfo", mixed_dns)
    mixed = await validate_public_url(
        "https://github.com/mixed", allow_fake_ip_dns=True
    )
    assert mixed["ok"] is False
    assert mixed["error"] == "ssrf_blocked"

    # Real private DNS answers remain blocked for public hostnames.
    for private_addr in (
        "127.0.0.1",
        "10.0.0.8",
        "172.16.5.4",
        "192.168.1.9",
        "169.254.169.254",
        "100.64.1.2",
        "0.0.0.0",
        "::1",
        "fc00::1",
        "fe80::1",
    ):

        def private_dns(
            host: str,
            port: int,
            *args: Any,
            __addr: str = private_addr,
            **kwargs: Any,
        ) -> list[Any]:
            del host, args, kwargs
            family = socket.AF_INET6 if ":" in __addr else socket.AF_INET
            return [
                (
                    family,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    "",
                    (__addr, int(port), 0, 0)
                    if family == socket.AF_INET6
                    else (__addr, int(port)),
                )
            ]

        monkeypatch.setattr(web_tools.socket, "getaddrinfo", private_dns)
        blocked = await validate_public_url(
            "https://public.example/private", allow_fake_ip_dns=True
        )
        assert blocked["ok"] is False, private_addr
        assert blocked["error"] == "ssrf_blocked", private_addr


async def test_fetch_url_allows_public_domain_with_fake_ip_dns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_fake_ip_dns(
        host: str, port: int, *args: Any, **kwargs: Any
    ) -> list[Any]:
        del host, args, kwargs
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("198.18.0.43", int(port)),
            )
        ]

    monkeypatch.setattr(web_tools.socket, "getaddrinfo", fake_fake_ip_dns)

    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            text="<html><body><p>Fake-IP fetch works</p></body></html>",
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        tools = WebTools(WebToolsConfig(), client=client)
        result = await tools.fetch_url("https://github.com/page")
        assert result["ok"] is True
        assert "Fake-IP fetch works" in result["content"]
        disabled = WebTools(
            WebToolsConfig(allow_fake_ip_dns=False),
            client=client,
        )
        blocked = await disabled.fetch_url("https://github.com/page")
        assert blocked["ok"] is False
        assert blocked["error"] == "ssrf_blocked"


_BING_SAMPLE_HTML = """
<html><body><ol id="b_results">
<li class="b_algo extra"><h2><a href="https://example.org/a">Bing Title A</a></h2>
<div class="b_caption"><p class="b_lineclamp">Bing snippet A</p></div></li>
<li class="b_algo"><h2><a href="https://example.org/b">Bing Title B</a></h2>
<p>Bing snippet B</p></li>
<li class="not-a-result"><a href="https://ignored.example/">Ignore</a></li>
</ol></body></html>
"""


async def test_bing_html_parser_explicit_provider_and_auto_fallback() -> None:
    parsed = web_tools._parse_bing_html(_BING_SAMPLE_HTML, 5)
    assert len(parsed) == 2
    assert parsed[0] == {
        "title": "Bing Title A",
        "url": "https://example.org/a",
        "snippet": "Bing snippet A",
    }
    assert parsed[1]["url"] == "https://example.org/b"

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "html.duckduckgo.com":
            return httpx.Response(
                202,
                headers={"Content-Type": "text/html"},
                text="<html><body>challenge</body></html>",
            )
        if request.url.host == "www.bing.com":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text=_BING_SAMPLE_HTML,
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    ) as client:
        auto_tools = WebTools(
            WebToolsConfig(provider="auto"), client=client
        )
        auto_result = await auto_tools.web_search("cat coffee", limit=2)
        assert auto_result["ok"] is True
        assert auto_result["provider"] == "bing"
        assert [item["title"] for item in auto_result["results"]] == [
            "Bing Title A",
            "Bing Title B",
        ]
        assert [request.url.host for request in seen] == [
            "html.duckduckgo.com",
            "www.bing.com",
        ]
        assert seen[1].url.params.get("q") == "cat coffee"

        seen.clear()
        explicit_tools = WebTools(
            WebToolsConfig(provider="bing"), client=client
        )
        explicit_result = await explicit_tools.web_search(
            "explicit bing"
        )
        assert explicit_result["ok"] is True
        assert explicit_result["provider"] == "bing"
        assert [request.url.host for request in seen] == [
            "www.bing.com"
        ]
        # Explicit duckduckgo keeps its own rate-limit error semantics.
        seen.clear()
        duck_tools = WebTools(
            WebToolsConfig(provider="duckduckgo"), client=client
        )
        duck_result = await duck_tools.web_search("no fallback")
        assert duck_result["ok"] is False
        assert duck_result["error"] == "rate_limited"
        assert [request.url.host for request in seen] == [
            "html.duckduckgo.com"
        ]


def test_parse_bing_html_skips_breadcrumb_and_unwraps_ck_redirect() -> None:
    target_url = "https://example.com/real-article?from=bing"
    token = "a1" + base64.urlsafe_b64encode(
        target_url.encode("utf-8")
    ).decode("ascii").rstrip("=")
    html = f"""
    <html><body><ol id="b_results">
      <li class="b_algo">
        <div class="b_tpcn">
          <a href="https://example.com/breadcrumb">
            python.orghttps://example.com/breadcrumb
          </a>
        </div>
        <h2>
          <a href="https://www.bing.com/ck/a?u={token}&amp;ntb=1">
            真正的标题
          </a>
        </h2>
        <div class="b_caption">
          <p class="b_lineclamp">干净的摘要内容</p>
        </div>
      </li>
    </ol></body></html>
    """
    parsed = web_tools._parse_bing_html(html, 5)
    assert len(parsed) == 1
    assert parsed[0]["title"] == "真正的标题"
    assert "python.org" not in parsed[0]["title"]
    assert parsed[0]["url"] == target_url
    assert parsed[0]["snippet"] == "干净的摘要内容"
    assert (
        web_tools._decode_bing_result_url(
            f"https://www.bing.com/ck/a?u={token}&ntb=1"
        )
        == target_url
    )
