"""SSRF-safe web search and webpage fetching tools."""

from __future__ import annotations

import asyncio
import base64
import inspect
import ipaddress
import json
import re
import socket
from collections.abc import Mapping
from contextlib import asynccontextmanager
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit

import httpx

from ..config import WEB_SEARCH_PROVIDERS, WebToolsConfig

MAX_FETCH_BYTES = 1_500_000
MAX_FETCH_CHARS = 12_000
MAX_REDIRECTS = 5
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
_ALLOWED_NON_TEXT_PREFIXES = ("text/",)
_ALLOWED_APPLICATION_TYPES = frozenset(
    {
        "application/json",
        "application/xml",
        "application/xhtml+xml",
    }
)
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_BLOCKED_HOSTS = frozenset(
    {"localhost", "ip6-localhost", "ip6-loopback"}
)
_BLOCKED_HOST_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
)
_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
_FAKE_IP_BENCHMARK_NETWORK = ipaddress.ip_network("198.18.0.0/15")
_NAT64_PUBLIC_NETWORK = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL_NETWORK = ipaddress.ip_network("64:ff9b:1::/48")
_BINARY_MAGIC_PREFIXES = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
    b"%PDF-",
    b"PK\x03\x04",
)
_DDG_CHALLENGE_MARKERS = (
    "anomaly-modal",
    "bots use duckduckgo",
    "please complete the following challenge",
    "cc=botnet",
)
_EXCLUDED_HTML_TAGS = frozenset(
    {"script", "style", "noscript", "svg", "template", "iframe"}
)
_VOID_HTML_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
_BLOCK_HTML_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
        "ul",
    }
)


def _ssrf_blocked(message: str, *, url: str = "", reason: str = "") -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": False,
        "error": "ssrf_blocked",
        "message": message,
    }
    if url:
        result["url"] = url
    if reason:
        result["reason"] = reason
    return result


def _sanitize_url_for_display(url: str) -> str:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return url
    if parsed.username is None and parsed.password is None:
        return url
    netloc = parsed.netloc.rsplit("@", 1)[-1]
    return urlunsplit(
        (parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment)
    )


def _ip_block_reason(
    value: str, *, allow_fake_ip: bool = False
) -> str | None:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return "invalid_address"
    if isinstance(address, ipaddress.IPv6Address):
        mapped = address.ipv4_mapped
        if mapped is not None:
            address = mapped
        else:
            if address in _NAT64_LOCAL_NETWORK:
                return "nat64_local"
            if address in _NAT64_PUBLIC_NETWORK:
                embedded = ipaddress.IPv4Address(
                    int(address) & 0xFFFFFFFF
                )
                if _ip_block_reason(str(embedded)) is not None:
                    return "nat64_private"
                return None
            if address.sixtofour is not None:
                embedded_reason = _ip_block_reason(
                    str(address.sixtofour)
                )
                if embedded_reason is not None:
                    return embedded_reason
                return None
            if address.teredo is not None:
                for embedded in address.teredo:
                    embedded_reason = _ip_block_reason(str(embedded))
                    if embedded_reason is not None:
                        return embedded_reason
                return None
    if (
        isinstance(address, ipaddress.IPv4Address)
        and address in _FAKE_IP_BENCHMARK_NETWORK
    ):
        return None if allow_fake_ip else "private"
    if isinstance(address, ipaddress.IPv4Address) and address in _CGNAT_NETWORK:
        return "cgnat"
    if address.is_private:
        return "private"
    if address.is_loopback:
        return "loopback"
    if address.is_link_local:
        return "link_local"
    if address.is_multicast:
        return "multicast"
    if address.is_reserved:
        return "reserved"
    if address.is_unspecified:
        return "unspecified"
    return None


async def validate_public_url(
    url: str, allow_fake_ip_dns: bool = True
) -> dict[str, Any]:
    """Validate a URL and every resolved address against SSRF rules.

    Returns a structured result; blocked targets return
    ``{"ok": False, "error": "ssrf_blocked", ...}``.
    """

    if not isinstance(url, str):
        return _ssrf_blocked("SSRF 防护：URL 必须是字符串")
    text = url.strip()
    if not text:
        return _ssrf_blocked("SSRF 防护：URL 不能为空")
    try:
        parsed = urlsplit(text)
        if parsed.username is not None or parsed.password is not None:
            return _ssrf_blocked(
                "SSRF 防护：URL 不允许包含账号或密码",
                reason="credentials_not_allowed",
            )
        scheme = str(parsed.scheme or "").lower()
        if scheme not in {"http", "https"}:
            return _ssrf_blocked(
                "SSRF 防护：仅允许 http:// 与 https:// URL",
                url=text,
                reason="invalid_scheme",
            )
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return _ssrf_blocked(
            "SSRF 防护：URL 格式无效", url=text, reason="invalid_url"
        )
    if not hostname:
        return _ssrf_blocked(
            "SSRF 防护：URL 缺少主机名",
            url=text,
            reason="missing_hostname",
        )
    host = str(hostname).rstrip(".").lower()
    if not host:
        return _ssrf_blocked(
            "SSRF 防护：URL 主机名为空",
            url=text,
            reason="missing_hostname",
        )
    if host in _BLOCKED_HOSTS or any(
        host.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES
    ):
        return _ssrf_blocked(
            f"SSRF 防护：禁止访问本地或内网域名 {host}",
            url=text,
            reason="blocked_hostname",
        )
    resolved_port = port or (443 if scheme == "https" else 80)
    literal_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        candidate = host
        if candidate.startswith("[") and candidate.endswith("]"):
            candidate = candidate[1:-1]
        literal_ip = ipaddress.ip_address(candidate)
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        reason = _ip_block_reason(str(literal_ip))
        if reason is not None:
            return _ssrf_blocked(
                f"SSRF 防护：目标 IP {literal_ip} 属于禁止访问范围",
                url=text,
                reason=reason,
            )
        return {
            "ok": True,
            "url": text,
            "hostname": host,
            "port": resolved_port,
            "addresses": [str(literal_ip)],
        }
    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo,
            host,
            resolved_port,
            type=socket.SOCK_STREAM,
        )
    except Exception as exc:  # noqa: BLE001 - DNS errors are blocked safely
        return _ssrf_blocked(
            f"SSRF 防护：无法解析主机名 {host}（{type(exc).__name__}）",
            url=text,
            reason="dns_error",
        )
    addresses: list[str] = []
    for info in infos or []:
        try:
            sockaddr = info[4]
            address_text = str(sockaddr[0])
        except (IndexError, TypeError):
            return _ssrf_blocked(
                f"SSRF 防护：无法获取 {host} 的解析地址",
                url=text,
                reason="dns_error",
            )
        reason = _ip_block_reason(
            address_text,
            allow_fake_ip=bool(allow_fake_ip_dns),
        )
        if reason is not None:
            return _ssrf_blocked(
                f"SSRF 防护：域名 {host} 解析到禁止访问的 IP {address_text}",
                url=text,
                reason=reason,
            )
        if address_text not in addresses:
            addresses.append(address_text)
    if not addresses:
        return _ssrf_blocked(
            f"SSRF 防护：域名 {host} 没有可用解析地址",
            url=text,
            reason="dns_error",
        )
    return {
        "ok": True,
        "url": text,
        "hostname": host,
        "port": resolved_port,
        "addresses": addresses,
    }


def _normalize_text(text: str) -> str:
    return " ".join(str(text or "").split())


class _HtmlTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.parts: list[str] = []
        self._title_buffer: list[str] = []
        self._in_title = False
        self._skip_depth = 0

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        del attrs
        tag = tag.lower()
        if self._skip_depth > 0:
            if tag in _EXCLUDED_HTML_TAGS:
                self._skip_depth += 1
            return
        if tag in _EXCLUDED_HTML_TAGS:
            self._skip_depth = 1
            return
        if tag == "title":
            self._in_title = True
            self._title_buffer = []
            return
        if tag in _BLOCK_HTML_TAGS:
            self.parts.append(" ")

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag.lower() in _EXCLUDED_HTML_TAGS:
            return
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._skip_depth > 0:
            if tag in _EXCLUDED_HTML_TAGS:
                self._skip_depth = max(0, self._skip_depth - 1)
            return
        if tag == "title":
            if self._in_title:
                self.title = _normalize_text("".join(self._title_buffer))
                self._in_title = False
            return
        if tag in _BLOCK_HTML_TAGS:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self._title_buffer.append(data)
            return
        self.parts.append(data)


def _extract_html(html_text: str) -> tuple[str, str]:
    parser = _HtmlTextParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:  # noqa: BLE001, S110 - malformed HTML best effort
        pass
    return parser.title, _normalize_text("".join(parser.parts))


def _decode_ddg_url(href: str) -> str:
    raw = str(href or "").strip()
    if not raw:
        return ""
    target = raw
    if raw.startswith("//"):
        target = "https:" + raw
    try:
        parsed = urlsplit(target)
    except ValueError:
        return raw
    params = parse_qs(parsed.query)
    uddg = params.get("uddg")
    if uddg and str(uddg[0]).strip():
        return str(uddg[0]).strip()
    return target if raw.startswith("//") else raw


class _DuckDuckGoParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self._title_index: int | None = None
        self._snippet_index: int | None = None
        self._capture_kind = ""
        self._capture_depth = 0
        self._buffer: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        tag = tag.lower()
        attr_map = {
            str(key).lower(): "" if value is None else str(value)
            for key, value in attrs
        }
        class_name = attr_map.get("class", "").lower()
        class_tokens = set(class_name.split())
        if self._capture_kind:
            if tag not in _VOID_HTML_TAGS:
                self._capture_depth += 1
            return
        if tag in ("a", "div", "span") and (
            "result__a" in class_tokens
            or "result-link" in class_tokens
        ):
            href = attr_map.get("href", "")
            self.results.append(
                {
                    "title": "",
                    "url": _decode_ddg_url(href),
                    "snippet": "",
                }
            )
            self._title_index = len(self.results) - 1
            self._capture_kind = "title"
            self._capture_depth = 1
            self._buffer = []
            return
        if (
            "result__snippet" in class_tokens
            or "result-snippet" in class_tokens
        ) and self.results:
            self._snippet_index = len(self.results) - 1
            self._capture_kind = "snippet"
            self._capture_depth = 1
            self._buffer = []

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        del attrs
        if tag.lower() in _VOID_HTML_TAGS:
            return
        self.handle_starttag(tag, [])

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if not self._capture_kind or tag in _VOID_HTML_TAGS:
            return
        self._capture_depth -= 1
        if self._capture_depth > 0:
            return
        text = _normalize_text("".join(self._buffer))
        if (
            self._capture_kind == "title"
            and self._title_index is not None
            and self._title_index < len(self.results)
        ):
            self.results[self._title_index]["title"] = text
        elif (
            self._capture_kind == "snippet"
            and self._snippet_index is not None
            and self._snippet_index < len(self.results)
        ):
            self.results[self._snippet_index]["snippet"] = text
        self._capture_kind = ""
        self._capture_depth = 0
        self._buffer = []

    def handle_data(self, data: str) -> None:
        if self._capture_kind:
            self._buffer.append(data)


def _parse_duckduckgo_html(html_text: str, limit: int) -> list[dict[str, str]]:
    parser = _DuckDuckGoParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:  # noqa: BLE001, S110 - malformed HTML best effort
        pass
    results: list[dict[str, str]] = []
    for item in parser.results:
        title = _normalize_text(item.get("title", ""))
        url = str(item.get("url", "")).strip()
        snippet = _normalize_text(item.get("snippet", ""))
        if not title and not url:
            continue
        results.append(
            {"title": title, "url": url, "snippet": snippet}
        )
        if len(results) >= limit:
            break
    return results


def _decode_bing_result_url(raw: str) -> str:
    href = str(raw or "").strip()
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    try:
        parsed = urlsplit(href)
    except ValueError:
        return href
    hostname = str(parsed.hostname or "").lower()
    if hostname.endswith("bing.com") and parsed.path.startswith("/ck/a"):
        params = parse_qs(parsed.query)
        values = params.get("u") or []
        if values:
            token = str(values[0]).strip()
            token = token.removeprefix("a1")
            token = token.replace("-", "+").replace("_", "/")
            token += "=" * (-len(token) % 4)
            try:
                decoded = base64.urlsafe_b64decode(
                    token.encode("ascii")
                ).decode("utf-8")
                if decoded.startswith(("http://", "https://")):
                    return decoded
            except Exception:  # noqa: BLE001, S110
                pass
    return href


class _BingHtmlParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self._current: dict[str, str] | None = None
        self._li_depth = 0
        self._in_h2 = 0
        self._capture_kind = ""
        self._capture_depth = 0
        self._buffer: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        tag = tag.lower()
        attr_map = {
            str(key).lower(): "" if value is None else str(value)
            for key, value in attrs
        }
        class_tokens = set(
            attr_map.get("class", "").lower().split()
        )
        if self._current is None:
            if tag == "li" and "b_algo" in class_tokens:
                self._current = {"title": "", "url": "", "snippet": ""}
                self.results.append(self._current)
                self._li_depth = 1
            return
        if self._capture_kind:
            if tag not in _VOID_HTML_TAGS:
                self._capture_depth += 1
            return
        if tag == "li":
            self._li_depth += 1
            return
        if tag == "h2":
            self._in_h2 += 1
            return
        if tag == "a" and self._in_h2 > 0:
            href = attr_map.get("href", "").strip()
            if href and not self._current["url"]:
                self._current["url"] = _decode_bing_result_url(href)
                if not self._current["title"]:
                    self._capture_kind = "title"
                    self._capture_depth = 1
                    self._buffer = []
            return
        if tag == "p" and not self._current["snippet"]:
            self._capture_kind = "snippet"
            self._capture_depth = 1
            self._buffer = []
            return
        if (
            not self._current["snippet"]
            and any(
                token in class_tokens
                for token in ("b_snippet", "b_caption")
            )
        ):
            self._capture_kind = "snippet"
            self._capture_depth = 1
            self._buffer = []

    def handle_startendtag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        del attrs
        if tag.lower() in _VOID_HTML_TAGS:
            return
        self.handle_starttag(tag, [])

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._capture_kind:
            if tag in _VOID_HTML_TAGS:
                return
            self._capture_depth -= 1
            if self._capture_depth > 0:
                return
            if self._current is not None:
                self._current[self._capture_kind] = _normalize_text(
                    "".join(self._buffer)
                )
            self._capture_kind = ""
            self._capture_depth = 0
            self._buffer = []
            return
        if self._current is None:
            return
        if tag == "h2" and self._in_h2 > 0:
            self._in_h2 -= 1
        elif tag == "li":
            self._li_depth -= 1
            if self._li_depth <= 0:
                self._current = None
                self._li_depth = 0

    def handle_data(self, data: str) -> None:
        if self._capture_kind:
            self._buffer.append(data)


def _parse_bing_html(html_text: str, limit: int) -> list[dict[str, str]]:
    parser = _BingHtmlParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:  # noqa: BLE001, S110 - malformed HTML best effort
        pass
    results: list[dict[str, str]] = []
    for item in parser.results:
        title = _normalize_text(item.get("title", ""))
        url = str(item.get("url", "")).strip()
        snippet = _normalize_text(item.get("snippet", ""))
        if not title and not url:
            continue
        results.append(
            {"title": title, "url": url, "snippet": snippet}
        )
        if len(results) >= limit:
            break
    return results


def _coerce_web_config(value: Any) -> WebToolsConfig:
    if isinstance(value, WebToolsConfig):
        return value
    if value is None:
        return WebToolsConfig()
    if isinstance(value, Mapping):
        aliases = {
            "provider": "provider",
            "tavily_api_key": "tavily_api_key",
            "tavilyApiKey": "tavily_api_key",
            "serper_api_key": "serper_api_key",
            "serperApiKey": "serper_api_key",
            "brave_api_key": "brave_api_key",
            "braveApiKey": "brave_api_key",
            "fetch_timeout_seconds": "fetch_timeout_seconds",
            "fetchTimeoutSeconds": "fetch_timeout_seconds",
            "fetch_max_chars": "fetch_max_chars",
            "fetchMaxChars": "fetch_max_chars",
            "allow_fake_ip_dns": "allow_fake_ip_dns",
            "allowFakeIpDns": "allow_fake_ip_dns",
        }
        data: dict[str, Any] = {}
        for key, item in value.items():
            mapped = aliases.get(str(key))
            if mapped is not None:
                data[mapped] = item
        return WebToolsConfig(**data)
    fields = (
        "provider",
        "tavily_api_key",
        "serper_api_key",
        "brave_api_key",
        "fetch_timeout_seconds",
        "fetch_max_chars",
        "allow_fake_ip_dns",
    )
    data = {
        name: getattr(value, name)
        for name in fields
        if hasattr(value, name)
    }
    return WebToolsConfig(**data)


def _response_header(response: Any, name: str) -> str:
    headers = getattr(response, "headers", None)
    if headers is None:
        return ""
    try:
        value = headers.get(name)
        if value is not None:
            return str(value)
    except Exception:  # noqa: BLE001, S110 - minimal response doubles
        pass
    try:
        for key, value in headers.items():
            if str(key).lower() == name.lower():
                return str(value)
    except Exception:  # noqa: BLE001, S110
        pass
    return ""


def _content_type_base(value: str) -> str:
    return str(value or "").split(";", 1)[0].strip().lower()


def _is_text_content_type(value: str) -> bool:
    base = _content_type_base(value)
    if not base:
        return True
    if base.startswith(_ALLOWED_NON_TEXT_PREFIXES):
        return True
    if base in _ALLOWED_APPLICATION_TYPES:
        return True
    return base.endswith(("+json", "+xml"))


def _is_html_content_type(value: str) -> bool:
    base = _content_type_base(value)
    return base in {"text/html", "application/xhtml+xml"}


def _looks_like_binary_body(data: bytes) -> bool:
    head = bytes(data[:4096])
    if b"\x00" in head:
        return True
    return any(
        head.startswith(prefix) for prefix in _BINARY_MAGIC_PREFIXES
    )


class WebTools:
    """Web search and SSRF-safe URL fetching with audit logging."""

    def __init__(
        self,
        config: WebToolsConfig | Mapping[str, Any] | Any | None = None,
        *,
        web_config: WebToolsConfig | Mapping[str, Any] | Any | None = None,
        enabled: bool | None = None,
        enable_web: bool | None = None,
        actor: Any | None = None,
        store: Any | None = None,
        bot_config: Any | None = None,
        client: Any | None = None,
        http_client: Any | None = None,
        async_client: Any | None = None,
        httpx_client: Any | None = None,
        transport: Any | None = None,
        client_factory: Any | None = None,
        allow_fake_ip_dns: bool | None = None,
    ) -> None:
        raw_config = config if config is not None else web_config
        if raw_config is None and bot_config is not None:
            raw_config = getattr(bot_config, "web", None)
            if raw_config is None:
                raw_config = getattr(bot_config, "web_config", None)
        if raw_config is None and actor is not None:
            raw_config = getattr(actor, "web_config", None)
        if raw_config is None and actor is not None:
            runtime_config = getattr(actor, "runtime_config", None)
            defaults = getattr(runtime_config, "defaults", None)
            raw_config = getattr(defaults, "web", None)
            if raw_config is None:
                bot_cfg = getattr(actor, "bot_config", None)
                raw_config = getattr(bot_cfg, "web", None)
        self.config = _coerce_web_config(raw_config)
        self.web_config = self.config
        if allow_fake_ip_dns is None:
            allow_fake_ip_dns = getattr(
                self.config, "allow_fake_ip_dns", True
            )
        self.allow_fake_ip_dns = bool(allow_fake_ip_dns)
        self.actor = actor
        self._store_override = store
        self._bot_config_override = bot_config
        self._client = (
            client
            or http_client
            or async_client
            or httpx_client
        )
        self._transport = transport
        self._client_factory = client_factory
        raw_enabled = enabled if enabled is not None else enable_web
        if raw_enabled is None and bot_config is not None:
            raw_enabled = getattr(bot_config, "enable_web", True)
        self.enabled = True if raw_enabled is None else bool(raw_enabled)

    @property
    def enable_web(self) -> bool:
        return bool(self.enabled)

    @enable_web.setter
    def enable_web(self, value: bool) -> None:
        self.enabled = bool(value)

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

    def _redact(self, value: Any) -> str:
        text = "" if value is None else str(value)
        for key in (
            self.config.tavily_api_key,
            self.config.serper_api_key,
            self.config.brave_api_key,
        ):
            if key:
                text = text.replace(key, "****")
        return text

    def _safe_detail_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self._redact(value)
        if isinstance(value, Mapping):
            return {
                str(key): self._safe_detail_value(item)
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [self._safe_detail_value(item) for item in value]
        return value

    def _audit_web_op(
        self, operation: str, detail: Mapping[str, Any], ctx: Any = None
    ) -> None:
        store = self.store
        if store is None:
            return
        payload = self._safe_detail_value(
            {"operation": operation, **dict(detail)}
        )
        try:
            store.record_audit(
                "web_op",
                channel_type=getattr(ctx, "channel_type", None)
                if ctx is not None
                else None,
                channel_id=getattr(ctx, "channel_id", None)
                if ctx is not None
                else None,
                detail=payload,
            )
        except Exception:  # noqa: BLE001, S110 - audit must not fail calls
            pass

    def _disabled_result(self, operation: str, ctx: Any = None) -> dict[str, Any]:
        result = {
            "ok": False,
            "error": "web_disabled",
            "message": "当前 Bot 未开启联网能力",
        }
        self._audit_web_op(
            operation, {"ok": False, "error": "web_disabled"}, ctx
        )
        return result

    @asynccontextmanager
    async def _client_context(self, timeout: float) -> Any:
        if self._client is not None:
            yield self._client
            return
        if callable(self._client_factory):
            client = self._client_factory(timeout)
            if inspect.isawaitable(client):
                client = await client
            try:
                yield client
            finally:
                await self._close_client(client)
            return
        kwargs: dict[str, Any] = {
            "follow_redirects": False,
            "timeout": timeout,
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        try:
            client = httpx.AsyncClient(**kwargs)
        except TypeError:
            client = httpx.AsyncClient()
        if hasattr(client, "__aenter__"):
            async with client as active_client:
                yield active_client
        else:
            try:
                yield client
            finally:
                await self._close_client(client)

    @staticmethod
    async def _close_client(client: Any) -> None:
        closer = getattr(client, "aclose", None)
        if not callable(closer):
            closer = getattr(client, "close", None)
        if callable(closer):
            try:
                result = closer()
                if inspect.isawaitable(result):
                    await result
            except Exception:  # noqa: BLE001, S110 - best effort cleanup
                pass

    @staticmethod
    async def _maybe_await(value: Any) -> Any:
        if inspect.isawaitable(value):
            return await value
        return value

    async def _http_get(
        self,
        client: Any,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str],
        params: Mapping[str, Any] | None = None,
        follow_redirects: bool | None = None,
    ) -> Any:
        attempts: list[dict[str, Any]] = []
        base: dict[str, Any] = {"headers": dict(headers)}
        if params is not None:
            base["params"] = dict(params)
        full = dict(base)
        full["timeout"] = timeout
        if follow_redirects is not None:
            full["follow_redirects"] = follow_redirects
        attempts.append(full)
        attempts.append(base)
        if params is not None:
            attempts.append({"params": dict(params)})
        attempts.append({})
        last_error: TypeError | None = None
        for kwargs in attempts:
            try:
                result = client.get(url, **kwargs)
                return await self._maybe_await(result)
            except TypeError as exc:
                last_error = exc
                continue
        assert last_error is not None
        raise last_error

    async def _http_post(
        self,
        client: Any,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str],
        json_body: Mapping[str, Any],
    ) -> Any:
        attempts: list[dict[str, Any]] = [
            {
                "headers": dict(headers),
                "json": dict(json_body),
                "timeout": timeout,
            },
            {"headers": dict(headers), "json": dict(json_body)},
            {"json": dict(json_body)},
            {},
        ]
        last_error: TypeError | None = None
        for kwargs in attempts:
            try:
                result = client.post(url, **kwargs)
                return await self._maybe_await(result)
            except TypeError as exc:
                last_error = exc
                continue
        assert last_error is not None
        raise last_error

    async def _response_json(self, response: Any) -> Any:
        try:
            data = response.json()
            return await self._maybe_await(data)
        except Exception:  # noqa: BLE001, S110 - fallback to manual decode
            pass
        text = getattr(response, "text", None)
        if isinstance(text, str) and text.strip():
            return json.loads(text)
        content = getattr(response, "content", None)
        if isinstance(content, (bytes, bytearray)):
            return json.loads(bytes(content).decode("utf-8", errors="replace"))
        raise ValueError("empty response body")

    def _resolve_provider(self) -> str:
        provider = str(self.config.provider or "auto").strip().lower()
        if provider in WEB_SEARCH_PROVIDERS and provider != "auto":
            return provider
        if self.config.tavily_api_key.strip():
            return "tavily"
        if self.config.serper_api_key.strip():
            return "serper"
        if self.config.brave_api_key.strip():
            return "brave"
        return "duckduckgo"

    def _search_error(
        self, error: str, message: str
    ) -> dict[str, Any]:
        return {
            "ok": False,
            "error": error,
            "message": self._redact(message),
        }

    @staticmethod
    def _normalize_results(
        items: Any,
        *,
        limit: int,
        title_keys: tuple[str, ...],
        url_keys: tuple[str, ...],
        snippet_keys: tuple[str, ...],
    ) -> list[dict[str, str]]:
        if not isinstance(items, list):
            return []
        results: list[dict[str, str]] = []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            title = next(
                (
                    item.get(key)
                    for key in title_keys
                    if item.get(key) is not None
                ),
                "",
            )
            url = next(
                (
                    item.get(key)
                    for key in url_keys
                    if item.get(key) is not None
                ),
                "",
            )
            snippet = next(
                (
                    item.get(key)
                    for key in snippet_keys
                    if item.get(key) is not None
                ),
                "",
            )
            results.append(
                {
                    "title": str(title or "").strip(),
                    "url": str(url or "").strip(),
                    "snippet": str(snippet or "").strip(),
                }
            )
            if len(results) >= limit:
                break
        return results

    async def _check_search_response(
        self, response: Any
    ) -> dict[str, Any] | None:
        status = int(getattr(response, "status_code", 0) or 0)
        if status == 429:
            return self._search_error(
                "rate_limited",
                "搜索服务请求过于频繁（HTTP 429）",
            )
        if status >= 400:
            return self._search_error(
                "search_failed",
                f"搜索服务返回错误（HTTP {status}）",
            )
        return None

    async def _search_tavily(
        self, client: Any, query: str, limit: int, timeout: float
    ) -> dict[str, Any]:
        key = self.config.tavily_api_key.strip()
        if not key:
            return self._search_error(
                "missing_api_key", "Tavily 搜索需要配置 TAVILY_API_KEY"
            )
        try:
            response = await self._http_post(
                client,
                "https://api.tavily.com/search",
                timeout=timeout,
                headers={
                    "User-Agent": BROWSER_USER_AGENT,
                    "Content-Type": "application/json",
                },
                json_body={
                    "api_key": key,
                    "query": query,
                    "max_results": limit,
                    "search_depth": "basic",
                },
            )
        except Exception as exc:  # noqa: BLE001
            return self._search_error(
                "network_error", f"Tavily 搜索请求失败：{exc}"
            )
        failure = await self._check_search_response(response)
        if failure is not None:
            return failure
        try:
            data = await self._response_json(response)
        except Exception:  # noqa: BLE001
            return self._search_error(
                "parse_error", "Tavily 搜索响应解析失败"
            )
        if not isinstance(data, Mapping):
            return self._search_error(
                "parse_error", "Tavily 搜索响应格式异常"
            )
        results = self._normalize_results(
            data.get("results"),
            limit=limit,
            title_keys=("title",),
            url_keys=("url", "link"),
            snippet_keys=("content", "snippet"),
        )
        return {
            "ok": True,
            "provider": "tavily",
            "query": query,
            "results": results,
        }

    async def _search_serper(
        self, client: Any, query: str, limit: int, timeout: float
    ) -> dict[str, Any]:
        key = self.config.serper_api_key.strip()
        if not key:
            return self._search_error(
                "missing_api_key", "Serper 搜索需要配置 SERPER_API_KEY"
            )
        try:
            response = await self._http_post(
                client,
                "https://google.serper.dev/search",
                timeout=timeout,
                headers={
                    "X-API-KEY": key,
                    "Content-Type": "application/json",
                    "User-Agent": BROWSER_USER_AGENT,
                },
                json_body={"q": query, "num": limit},
            )
        except Exception as exc:  # noqa: BLE001
            return self._search_error(
                "network_error", f"Serper 搜索请求失败：{exc}"
            )
        failure = await self._check_search_response(response)
        if failure is not None:
            return failure
        try:
            data = await self._response_json(response)
        except Exception:  # noqa: BLE001
            return self._search_error(
                "parse_error", "Serper 搜索响应解析失败"
            )
        if not isinstance(data, Mapping):
            return self._search_error(
                "parse_error", "Serper 搜索响应格式异常"
            )
        results = self._normalize_results(
            data.get("organic"),
            limit=limit,
            title_keys=("title",),
            url_keys=("link", "url"),
            snippet_keys=("snippet", "description"),
        )
        return {
            "ok": True,
            "provider": "serper",
            "query": query,
            "results": results,
        }

    async def _search_brave(
        self, client: Any, query: str, limit: int, timeout: float
    ) -> dict[str, Any]:
        key = self.config.brave_api_key.strip()
        if not key:
            return self._search_error(
                "missing_api_key", "Brave 搜索需要配置 BRAVE_API_KEY"
            )
        try:
            response = await self._http_get(
                client,
                "https://api.search.brave.com/res/v1/web/search",
                timeout=timeout,
                headers={
                    "X-Subscription-Token": key,
                    "Accept": "application/json",
                    "User-Agent": BROWSER_USER_AGENT,
                },
                params={"q": query, "count": limit},
            )
        except Exception as exc:  # noqa: BLE001
            return self._search_error(
                "network_error", f"Brave 搜索请求失败：{exc}"
            )
        failure = await self._check_search_response(response)
        if failure is not None:
            return failure
        try:
            data = await self._response_json(response)
        except Exception:  # noqa: BLE001
            return self._search_error(
                "parse_error", "Brave 搜索响应解析失败"
            )
        if not isinstance(data, Mapping):
            return self._search_error(
                "parse_error", "Brave 搜索响应格式异常"
            )
        web = data.get("web")
        raw_results = web.get("results") if isinstance(web, Mapping) else None
        results = self._normalize_results(
            raw_results,
            limit=limit,
            title_keys=("title",),
            url_keys=("url",),
            snippet_keys=("description", "snippet"),
        )
        return {
            "ok": True,
            "provider": "brave",
            "query": query,
            "results": results,
        }

    async def _search_duckduckgo(
        self, client: Any, query: str, limit: int, timeout: float
    ) -> dict[str, Any]:
        try:
            response = await self._http_get(
                client,
                "https://html.duckduckgo.com/html/",
                timeout=timeout,
                headers={
                    "User-Agent": BROWSER_USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml",
                },
                params={"q": query},
            )
        except Exception as exc:  # noqa: BLE001
            return self._search_error(
                "network_error", f"DuckDuckGo 搜索请求失败：{exc}"
            )
        status = int(getattr(response, "status_code", 0) or 0)
        if status == 202:
            return self._search_error(
                "rate_limited",
                (
                    "DuckDuckGo 触发了反爬/限流校验（HTTP 202），"
                    "建议配置 Tavily/Serper/Brave API Key 后重试"
                ),
            )
        failure = await self._check_search_response(response)
        if failure is not None:
            return failure
        try:
            html_text = getattr(response, "text", "")
            if not isinstance(html_text, str):
                html_text = str(html_text or "")
            results = _parse_duckduckgo_html(html_text, limit)
        except Exception:  # noqa: BLE001
            return self._search_error(
                "parse_error", "DuckDuckGo 搜索结果解析失败"
            )
        if not results:
            lowered_html = html_text.lower()
            if any(
                marker in lowered_html
                for marker in _DDG_CHALLENGE_MARKERS
            ):
                return self._search_error(
                    "rate_limited",
                    (
                        "DuckDuckGo 触发了反爬/限流校验，"
                        "建议配置 Tavily/Serper/Brave API Key 后重试"
                    ),
                )
        return {
            "ok": True,
            "provider": "duckduckgo",
            "query": query,
            "results": results,
        }

    async def _search_bing(
        self, client: Any, query: str, limit: int, timeout: float
    ) -> dict[str, Any]:
        try:
            response = await self._http_get(
                client,
                "https://www.bing.com/search",
                timeout=timeout,
                headers={
                    "User-Agent": BROWSER_USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml",
                },
                params={"q": query},
            )
        except Exception as exc:  # noqa: BLE001
            return self._search_error(
                "network_error", f"Bing 搜索请求失败：{exc}"
            )
        status = int(getattr(response, "status_code", 0) or 0)
        if status in {202, 429}:
            return self._search_error(
                "rate_limited",
                f"Bing 搜索触发限流（HTTP {status}）",
            )
        failure = await self._check_search_response(response)
        if failure is not None:
            return failure
        try:
            html_text = getattr(response, "text", "")
            if not isinstance(html_text, str):
                html_text = str(html_text or "")
            results = _parse_bing_html(html_text, limit)
        except Exception:  # noqa: BLE001
            return self._search_error(
                "parse_error", "Bing 搜索结果解析失败"
            )
        return {
            "ok": True,
            "provider": "bing",
            "query": query,
            "results": results,
        }

    async def web_search(
        self, query: str, limit: int = 5, ctx: Any = None
    ) -> dict[str, Any]:
        if not self.enabled:
            return self._disabled_result("web_search", ctx)
        clean_query = "" if query is None else str(query).strip()
        if not clean_query:
            result = self._search_error(
                "invalid_query", "搜索关键词不能为空"
            )
            self._audit_web_op(
                "web_search",
                {
                    "query": clean_query,
                    "ok": False,
                    "error": "invalid_query",
                },
                ctx,
            )
            return result
        try:
            limit_value = int(limit)
        except (TypeError, ValueError):
            limit_value = 5
        limit_value = max(1, min(8, limit_value))
        provider = self._resolve_provider()
        timeout = float(self.config.fetch_timeout_seconds or 15.0)
        try:
            async with self._client_context(timeout) as client:
                if provider == "tavily":
                    result = await self._search_tavily(
                        client, clean_query, limit_value, timeout
                    )
                elif provider == "serper":
                    result = await self._search_serper(
                        client, clean_query, limit_value, timeout
                    )
                elif provider == "brave":
                    result = await self._search_brave(
                        client, clean_query, limit_value, timeout
                    )
                elif provider == "bing":
                    result = await self._search_bing(
                        client, clean_query, limit_value, timeout
                    )
                else:
                    result = await self._search_duckduckgo(
                        client, clean_query, limit_value, timeout
                    )
                    if (
                        provider == "duckduckgo"
                        and not result.get("ok")
                        and result.get("error") == "rate_limited"
                        and str(self.config.provider or "auto")
                        .strip()
                        .lower()
                        == "auto"
                    ):
                        fallback = await self._search_bing(
                            client, clean_query, limit_value, timeout
                        )
                        if fallback.get("ok"):
                            result = fallback
                            provider = "bing"
        except Exception as exc:  # noqa: BLE001 - never raise to caller
            result = self._search_error(
                "network_error", f"联网搜索失败：{exc}"
            )
        if result.get("ok"):
            results = result.get("results")
            if not isinstance(results, list):
                results = []
            result = {
                "ok": True,
                "provider": provider,
                "query": clean_query,
                "results": results[:limit_value],
            }
        self._audit_web_op(
            "web_search",
            {
                "provider": provider,
                "query": clean_query,
                "ok": bool(result.get("ok")),
                "error": result.get("error"),
                "result_count": len(result.get("results") or []),
            },
            ctx,
        )
        return result

    def _resolve_max_chars(self, max_chars: Any) -> int:
        value = max_chars if max_chars else self.config.fetch_max_chars
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = int(self.config.fetch_max_chars)
        if number <= 0:
            number = 8000
        return min(number, MAX_FETCH_CHARS)

    @staticmethod
    def _cap_bytes(data: bytes) -> tuple[bytes, bool]:
        if len(data) > MAX_FETCH_BYTES:
            return data[:MAX_FETCH_BYTES], True
        return data, False

    async def _read_response_body(self, response: Any) -> tuple[bytes, bool]:
        chunks = bytearray()
        truncated = False
        aiter = getattr(response, "aiter_bytes", None)
        if callable(aiter):
            try:
                async for chunk in aiter():
                    if not chunk:
                        continue
                    remaining = MAX_FETCH_BYTES - len(chunks)
                    if remaining <= 0:
                        truncated = True
                        break
                    if len(chunk) > remaining:
                        chunks.extend(chunk[:remaining])
                        truncated = True
                        break
                    chunks.extend(chunk)
                return bytes(chunks), truncated
            except Exception:  # noqa: BLE001, S110 - fallback content attr
                pass
        content = getattr(response, "content", None)
        if isinstance(content, (bytes, bytearray)):
            return self._cap_bytes(bytes(content))
        iter_bytes = getattr(response, "iter_bytes", None)
        if callable(iter_bytes):
            try:
                for chunk in iter_bytes():
                    if not chunk:
                        continue
                    remaining = MAX_FETCH_BYTES - len(chunks)
                    if remaining <= 0:
                        truncated = True
                        break
                    if len(chunk) > remaining:
                        chunks.extend(chunk[:remaining])
                        truncated = True
                        break
                    chunks.extend(chunk)
                return bytes(chunks), truncated
            except Exception:  # noqa: BLE001, S110 - fallback text attr
                pass
        text = getattr(response, "text", None)
        if isinstance(text, str):
            return self._cap_bytes(text.encode("utf-8", errors="replace"))
        return b"", False

    async def _fetch_hop(
        self,
        client: Any,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str],
    ) -> dict[str, Any]:
        async def inspect_response(
            response: Any, *, read_body: bool
        ) -> dict[str, Any]:
            status = int(getattr(response, "status_code", 0) or 0)
            location = _response_header(response, "location")
            content_type = _response_header(response, "content-type")
            base: dict[str, Any] = {
                "status": status,
                "location": location,
                "content_type": content_type,
                "encoding": getattr(response, "encoding", None),
            }
            if status in _REDIRECT_STATUSES and location:
                base["redirect"] = True
                return base
            if status >= 400 or (
                300 <= status < 400 and not base.get("redirect")
            ):
                return base
            if not _is_text_content_type(content_type):
                base["unsupported"] = True
                return base
            if read_body:
                body, body_truncated = await self._read_response_body(
                    response
                )
                base["body"] = body
                base["body_truncated"] = body_truncated
            return base

        stream = getattr(client, "stream", None)
        if callable(stream):
            stream_cm: Any = None
            try:
                stream_cm = stream(
                    "GET",
                    url,
                    follow_redirects=False,
                    timeout=timeout,
                    headers=dict(headers),
                )
            except TypeError:
                try:
                    stream_cm = stream(
                        "GET", url, headers=dict(headers)
                    )
                except TypeError:
                    stream_cm = None
            if stream_cm is not None:
                if hasattr(stream_cm, "__aenter__"):
                    async with stream_cm as response:
                        return await inspect_response(
                            response, read_body=True
                        )
                response = await self._maybe_await(stream_cm)
                return await inspect_response(response, read_body=True)
        response = await self._http_get(
            client,
            url,
            timeout=timeout,
            headers=headers,
            follow_redirects=False,
        )
        return await inspect_response(response, read_body=True)

    @staticmethod
    def _decode_body(
        data: bytes, content_type: str, encoding: Any = None
    ) -> str:
        match = re.search(
            r"charset\s*=\s*[\"']?([^;\s\"']+)",
            str(content_type or ""),
            re.IGNORECASE,
        )
        candidates: list[str] = []
        if match:
            candidates.append(match.group(1))
        if isinstance(encoding, str) and encoding.strip():
            candidates.append(encoding.strip())
        candidates.extend(["utf-8", "gb18030"])
        for candidate in candidates:
            try:
                return data.decode(candidate)
            except (LookupError, UnicodeDecodeError):
                continue
        return data.decode("utf-8", errors="replace")

    async def fetch_url(
        self, url: str, max_chars: int | None = None, ctx: Any = None
    ) -> dict[str, Any]:
        if not self.enabled:
            return self._disabled_result("fetch_url", ctx)
        raw_url = "" if url is None else str(url).strip()
        if not raw_url:
            result = _ssrf_blocked(
                "SSRF 防护：URL 不能为空", reason="empty_url"
            )
            self._audit_web_op(
                "fetch_url",
                {
                    "url": raw_url,
                    "ok": False,
                    "error": "ssrf_blocked",
                },
                ctx,
            )
            return result
        max_chars_value = self._resolve_max_chars(max_chars)
        timeout = float(self.config.fetch_timeout_seconds or 15.0)
        headers = {
            "User-Agent": BROWSER_USER_AGENT,
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,"
                "application/json;q=0.8,text/plain;q=0.7,*/*;q=0.1"
            ),
        }
        try:
            async with self._client_context(timeout) as client:
                current_url = raw_url
                redirects = 0
                while True:
                    validation = await validate_public_url(
                        current_url,
                        allow_fake_ip_dns=self.allow_fake_ip_dns,
                    )
                    if not validation.get("ok"):
                        safe_url = _sanitize_url_for_display(current_url)
                        result = _ssrf_blocked(
                            str(
                                validation.get("message")
                                or "SSRF 防护：目标地址不允许访问"
                            ),
                            url=safe_url,
                            reason=str(
                                validation.get("reason") or "blocked"
                            ),
                        )
                        self._audit_web_op(
                            "fetch_url",
                            {
                                "url": safe_url,
                                "ok": False,
                                "error": "ssrf_blocked",
                                "reason": result.get("reason"),
                            },
                            ctx,
                        )
                        return result
                    hop = await self._fetch_hop(
                        client,
                        current_url,
                        timeout=timeout,
                        headers=headers,
                    )
                    status = int(hop.get("status") or 0)
                    if hop.get("redirect"):
                        location = str(hop.get("location") or "").strip()
                        if not location:
                            result = {
                                "ok": False,
                                "error": "http_error",
                                "message": (
                                    f"网页重定向响应缺少 Location（HTTP {status}）"
                                ),
                                "url": current_url,
                                "status_code": status,
                            }
                            self._audit_web_op(
                                "fetch_url",
                                {
                                    "url": current_url,
                                    "ok": False,
                                    "error": "http_error",
                                    "status_code": status,
                                },
                                ctx,
                            )
                            return result
                        redirects += 1
                        if redirects > MAX_REDIRECTS:
                            result = {
                                "ok": False,
                                "error": "too_many_redirects",
                                "message": (
                                    f"网页重定向次数过多（超过 {MAX_REDIRECTS} 跳）"
                                ),
                                "url": current_url,
                            }
                            self._audit_web_op(
                                "fetch_url",
                                {
                                    "url": current_url,
                                    "ok": False,
                                    "error": "too_many_redirects",
                                },
                                ctx,
                            )
                            return result
                        current_url = urljoin(current_url, location)
                        continue
                    if hop.get("unsupported"):
                        content_type = str(hop.get("content_type") or "")
                        result = {
                            "ok": False,
                            "error": "unsupported_content_type",
                            "message": (
                                "拒绝读取非文本二进制响应："
                                f"{content_type or 'unknown'}"
                            ),
                            "url": current_url,
                            "status_code": status,
                        }
                        self._audit_web_op(
                            "fetch_url",
                            {
                                "url": current_url,
                                "ok": False,
                                "error": "unsupported_content_type",
                                "status_code": status,
                            },
                            ctx,
                        )
                        return result
                    if status >= 400:
                        result = {
                            "ok": False,
                            "error": "http_error",
                            "message": f"网页请求失败（HTTP {status}）",
                            "url": current_url,
                            "status_code": status,
                        }
                        self._audit_web_op(
                            "fetch_url",
                            {
                                "url": current_url,
                                "ok": False,
                                "error": "http_error",
                                "status_code": status,
                            },
                            ctx,
                        )
                        return result
                    if 300 <= status < 400:
                        result = {
                            "ok": False,
                            "error": "http_error",
                            "message": (
                                f"网页返回未处理的重定向状态（HTTP {status}）"
                            ),
                            "url": current_url,
                            "status_code": status,
                        }
                        self._audit_web_op(
                            "fetch_url",
                            {
                                "url": current_url,
                                "ok": False,
                                "error": "http_error",
                                "status_code": status,
                            },
                            ctx,
                        )
                        return result
                    content_type = str(hop.get("content_type") or "")
                    body = bytes(hop.get("body") or b"")
                    body_truncated = bool(hop.get("body_truncated"))
                    if (
                        not _content_type_base(content_type)
                        and _looks_like_binary_body(body)
                    ):
                        result = {
                            "ok": False,
                            "error": "unsupported_content_type",
                            "message": (
                                "拒绝读取非文本二进制响应：binary"
                            ),
                            "url": current_url,
                            "status_code": status,
                        }
                        self._audit_web_op(
                            "fetch_url",
                            {
                                "url": current_url,
                                "ok": False,
                                "error": "unsupported_content_type",
                                "status_code": status,
                            },
                            ctx,
                        )
                        return result
                    decoded = self._decode_body(
                        body, content_type, hop.get("encoding")
                    )
                    if _is_html_content_type(content_type) or (
                        not _content_type_base(content_type)
                        and decoded.lstrip().lower().startswith(
                            ("<!doctype html", "<html")
                        )
                    ):
                        title, content = _extract_html(decoded)
                    else:
                        title = ""
                        content = decoded.strip()
                    truncated = body_truncated
                    if len(content) > max_chars_value:
                        content = content[:max_chars_value]
                        truncated = True
                    result = {
                        "ok": True,
                        "url": current_url,
                        "status_code": status,
                        "title": title,
                        "content": content,
                        "truncated": truncated,
                    }
                    self._audit_web_op(
                        "fetch_url",
                        {
                            "url": current_url,
                            "ok": True,
                            "status_code": status,
                            "title": title,
                            "truncated": truncated,
                            "content_chars": len(content),
                        },
                        ctx,
                    )
                    return result
        except Exception as exc:  # noqa: BLE001 - never raise to caller
            result = {
                "ok": False,
                "error": "network_error",
                "message": self._redact(f"网页请求失败：{exc}"),
            }
            self._audit_web_op(
                "fetch_url",
                {
                    "url": _sanitize_url_for_display(raw_url),
                    "ok": False,
                    "error": "network_error",
                },
                ctx,
            )
            return result


def _standalone_web_tools(kwargs: dict[str, Any]) -> WebTools:
    config = kwargs.pop("config", None)
    if config is None:
        config = kwargs.pop("web_config", None)
    client = kwargs.pop("client", None)
    if client is None:
        client = kwargs.pop("http_client", None)
    if client is None:
        client = kwargs.pop("async_client", None)
    if client is None:
        client = kwargs.pop("httpx_client", None)
    return WebTools(
        config,
        enabled=kwargs.pop("enabled", None),
        enable_web=kwargs.pop("enable_web", None),
        actor=kwargs.pop("actor", None),
        store=kwargs.pop("store", None),
        bot_config=kwargs.pop("bot_config", None),
        client=client,
        transport=kwargs.pop("transport", None),
        client_factory=kwargs.pop("client_factory", None),
    )


async def web_search(
    query: str, limit: int = 5, **kwargs: Any
) -> dict[str, Any]:
    ctx = kwargs.pop("ctx", None)
    tools = kwargs.pop("tools", None)
    if not isinstance(tools, WebTools):
        tools = _standalone_web_tools(kwargs)
    return await tools.web_search(query, limit, ctx=ctx)


async def fetch_url(
    url: str, max_chars: int | None = None, **kwargs: Any
) -> dict[str, Any]:
    ctx = kwargs.pop("ctx", None)
    tools = kwargs.pop("tools", None)
    if not isinstance(tools, WebTools):
        tools = _standalone_web_tools(kwargs)
    return await tools.fetch_url(url, max_chars, ctx=ctx)


WebSearchTools = WebTools

__all__ = [
    "BROWSER_USER_AGENT",
    "MAX_FETCH_BYTES",
    "MAX_FETCH_CHARS",
    "MAX_REDIRECTS",
    "WebSearchTools",
    "WebTools",
    "WebToolsConfig",
    "fetch_url",
    "validate_public_url",
    "web_search",
]
