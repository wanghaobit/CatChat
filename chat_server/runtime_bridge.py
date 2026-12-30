"""Async bridge from ``chat_server`` to the local agent_runtime control bus."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

import httpx

from .errors import ApiError

logger = logging.getLogger("chat_server.runtime_bridge")


class RuntimeBusBridge:
    """Thin async HTTP client around the loopback ``/local/*`` control bus."""

    def __init__(self, base_url: str, timeout: float = 15.0) -> None:
        self.base_url = str(base_url).strip().rstrip("/")
        self.timeout = float(timeout)
        # trust_env=False bypasses system HTTP_PROXY / ALL_PROXY for loopback.
        self._client = httpx.AsyncClient(
            timeout=self.timeout, trust_env=False
        )

    def _url(self, path: str) -> str:
        normalized = path if path.startswith("/") else f"/{path}"
        return f"{self.base_url}{normalized}"

    async def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: Mapping[str, str] | None = None,
    ) -> Any:
        try:
            response = await self._client.request(
                method.upper(),
                self._url(path),
                json=json_body,
                params=params,
            )
        except httpx.HTTPError as exc:
            raise ApiError(
                "RUNTIME_OFFLINE",
                "智能体运行时未在线，请先启动 agent_runtime",
                503,
            ) from exc

        if response.status_code >= 400:
            payload: Any = None
            try:
                payload = response.json()
            except ValueError:
                payload = None
            error_obj = (
                payload.get("error")
                if isinstance(payload, Mapping)
                and isinstance(payload.get("error"), Mapping)
                else {}
            )
            code = str(
                error_obj.get("code")
                or f"RUNTIME_HTTP_{response.status_code}"
            )
            message = str(
                error_obj.get("message")
                or response.text[:500]
                or f"运行时请求失败（HTTP {response.status_code}）"
            )
            details = error_obj.get("details")
            raise ApiError(
                code, message, response.status_code, details
            )

        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            return {}

    async def sync_timezone(self, timezone: str) -> bool:
        """Best-effort notify runtime of a changed default timezone."""

        try:
            await self.update_global_config({"timezone": timezone})
            return True
        except Exception as exc:  # noqa: BLE001 - best effort, never blocks
            logger.warning("sync_timezone to runtime failed: %s", exc)
            return False

    async def execute_slash(
        self, bot_account_id: str, payload: dict[str, Any]
    ) -> Any:
        account = quote(str(bot_account_id), safe="")
        return await self.request(
            "POST",
            f"/local/bots/{account}/slash",
            json_body=payload,
        )

    async def get_slash_commands(
        self, bot_id: str, is_admin: bool
    ) -> Any:
        account = quote(str(bot_id), safe="")
        return await self.request(
            "GET",
            f"/local/bots/{account}/slash-commands",
            params={"isAdmin": "true" if is_admin else "false"},
        )

    async def get_config(self) -> Any:
        return await self.request("GET", "/local/config")

    async def update_global_config(self, payload: dict[str, Any]) -> Any:
        return await self.request(
            "PUT", "/local/config/global", json_body=payload
        )

    async def update_bot_config(
        self, bot_account_id: str, payload: dict[str, Any]
    ) -> Any:
        account = quote(str(bot_account_id), safe="")
        return await self.request(
            "PUT", f"/local/config/bots/{account}", json_body=payload
        )

    async def test_llm(self, payload: dict[str, Any]) -> Any:
        return await self.request(
            "POST", "/local/config/llm/test", json_body=payload
        )

    async def close(self) -> None:
        await self._client.aclose()


__all__ = ["RuntimeBusBridge"]
