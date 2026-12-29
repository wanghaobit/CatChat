"""Async background-job tools bound to a bot's BackgroundJobManager."""

from __future__ import annotations

from typing import Any

from ..job_manager import BackgroundJobManager


class JobTools:
    def __init__(
        self,
        store: Any = None,
        actor: Any = None,
        job_manager: Any = None,
        *,
        workspace: Any = None,
        bot_config: Any = None,
        shell_enabled: bool | None = None,
    ) -> None:
        if (
            actor is None
            and store is not None
            and hasattr(store, "store")
            and hasattr(store, "workspace")
            and not hasattr(store, "connection")
        ):
            actor = store
            store = getattr(actor, "store", None)
            if workspace is None:
                workspace = getattr(actor, "workspace", None)
        if store is None and actor is not None:
            store = getattr(actor, "store", None)
        if workspace is None and actor is not None:
            workspace = getattr(actor, "workspace", None)
        if bot_config is None and actor is not None:
            bot_config = getattr(actor, "bot_config", None)
        self.store = store
        self.actor = actor
        self.workspace = workspace
        self.bot_config = bot_config
        self._shell_enabled_override = shell_enabled
        self.job_manager = job_manager or getattr(
            actor, "job_manager", None
        )
        if self.job_manager is None and self.store is not None:
            self.job_manager = BackgroundJobManager(
                store=self.store,
                workspace=self.workspace,
                actor=self.actor,
                bot_config=self.bot_config,
            )

    def _shell_enabled(self) -> bool:
        if self._shell_enabled_override is not None:
            return bool(self._shell_enabled_override)
        registry = getattr(self.actor, "tool_registry", None)
        if registry is not None and hasattr(registry, "enable_shell"):
            return bool(registry.enable_shell)
        return bool(getattr(self.bot_config, "enable_shell", False))

    def _ctx(self, ctx: Any) -> Any:
        if ctx is not None:
            return ctx
        return getattr(self.actor, "current_turn_context", None)

    async def start_background_job(
        self,
        title: str,
        command: str,
        timeout_seconds: float = 1800,
        ctx: Any = None,
    ) -> dict[str, Any]:
        if not self._shell_enabled():
            return {
                "ok": False,
                "error": "shell_disabled",
                "message": "当前 Bot 未开启 enable_shell，无法启动后台任务",
            }
        if self.job_manager is None:
            return {
                "ok": False,
                "error": "job_manager_unavailable",
                "message": "后台任务管理器不可用",
            }
        context = self._ctx(ctx)
        channel = str(
            getattr(context, "channel_type", None)
            or getattr(context, "channel", None)
            or "cli"
        ).strip()
        channel_id = str(
            getattr(context, "channel_id", None) or "terminal"
        ).strip()
        return await self.job_manager.start_job(
            title,
            command,
            channel=channel,
            channel_id=channel_id,
            timeout_seconds=timeout_seconds,
        )

    async def list_jobs(
        self, include_finished: bool = False, ctx: Any = None
    ) -> dict[str, Any]:
        del ctx
        if self.job_manager is None:
            return {"ok": True, "jobs": []}
        return {
            "ok": True,
            "jobs": self.job_manager.list_jobs(
                include_finished=include_finished
            ),
        }

    async def get_job_output(
        self,
        job_id: str,
        tail_chars: int = 2000,
        ctx: Any = None,
    ) -> dict[str, Any]:
        del ctx
        if self.job_manager is None:
            return {
                "ok": False,
                "error": "job_manager_unavailable",
                "message": "后台任务管理器不可用",
            }
        return self.job_manager.get_job_output(
            job_id, tail_chars=tail_chars
        )

    async def cancel_job(
        self,
        job_id: str,
        reason: str = "",
        ctx: Any = None,
    ) -> dict[str, Any]:
        del ctx
        if self.job_manager is None:
            return {
                "ok": False,
                "error": "job_manager_unavailable",
                "message": "后台任务管理器不可用",
            }
        return await self.job_manager.cancel_job(
            job_id, reason=reason or "user_cancelled"
        )


__all__ = ["JobTools"]
