"""Tool wrapper exposing the read-only ``spawn_helper`` capability."""

from __future__ import annotations

import asyncio
from typing import Any

from ..subagent import SubagentRunner


class SubagentTools:
    def __init__(
        self,
        workspace: Any = None,
        store: Any = None,
        llm_client: Any = None,
        *,
        actor: Any = None,
        llm: Any = None,
        bot_config: Any = None,
        web_tools: Any = None,
        web_config: Any = None,
        enable_web: bool | None = None,
        memory_tools: Any = None,
        semaphore: asyncio.Semaphore | None = None,
        max_iterations: int = 8,
        timeout_seconds: float = 60.0,
        max_result_chars: int = 3000,
    ) -> None:
        if (
            actor is None
            and store is None
            and llm_client is None
            and llm is None
            and workspace is not None
            and hasattr(workspace, "workspace")
            and hasattr(workspace, "store")
        ):
            actor = workspace
            workspace = None
        self.actor = actor
        self.workspace = (
            workspace
            if workspace is not None
            else getattr(actor, "workspace", None)
        )
        self.store = (
            store
            if store is not None
            else getattr(actor, "store", None)
        )
        self.llm_client = (
            llm_client
            if llm_client is not None
            else (llm or getattr(actor, "llm_client", None))
        )
        self.bot_config = (
            bot_config
            if bot_config is not None
            else getattr(actor, "bot_config", None)
        )
        self.web_tools = web_tools
        self.web_config = web_config
        self.enable_web = enable_web
        self.memory_tools = memory_tools
        self.semaphore = semaphore
        self.max_iterations = max_iterations
        self.timeout_seconds = timeout_seconds
        self.max_result_chars = max_result_chars

    def _runner(self) -> SubagentRunner:
        return SubagentRunner(
            self.workspace,
            self.store,
            self.llm_client,
            actor=self.actor,
            bot_config=self.bot_config,
            web_tools=self.web_tools,
            web_config=self.web_config,
            enable_web=self.enable_web,
            memory_tools=self.memory_tools,
            max_iterations=self.max_iterations,
            timeout_seconds=self.timeout_seconds,
            max_result_chars=self.max_result_chars,
            semaphore=self.semaphore,
        )

    async def spawn_helper(
        self,
        task: str,
        focus: str | None = None,
        allow_web: bool = True,
        ctx: Any = None,
    ) -> dict[str, Any]:
        del ctx
        return await self._runner().run(
            task,
            focus=focus,
            allow_web=bool(allow_web),
        )


__all__ = ["SubagentTools"]
