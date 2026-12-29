"""Bot reminder tools wired to the persistent ReminderScheduler."""

from __future__ import annotations

from typing import Any

from ..reminder_scheduler import ReminderScheduler, _format_reminder_local


class ReminderTools:
    def __init__(
        self,
        store: Any = None,
        actor: Any = None,
        scheduler: Any = None,
        *,
        bot_config: Any = None,
        workspace: Any = None,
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
        if store is None and actor is not None:
            store = getattr(actor, "store", None)
        if bot_config is None and actor is not None:
            bot_config = getattr(actor, "bot_config", None)
        if workspace is None and actor is not None:
            workspace = getattr(actor, "workspace", None)
        self.store = store
        self.actor = actor
        self.bot_config = bot_config
        self.workspace = workspace
        self.scheduler = scheduler or getattr(
            actor, "reminder_scheduler", None
        )
        if self.scheduler is None and self.store is not None:
            self.scheduler = ReminderScheduler(
                store=self.store,
                actor=self.actor,
                workspace=self.workspace,
                bot_config=self.bot_config,
            )

    def _ctx(self, ctx: Any) -> Any:
        if ctx is not None:
            return ctx
        return getattr(self.actor, "current_turn_context", None)

    async def create_reminder(
        self,
        content: str,
        delay_minutes: int | None = None,
        run_at: str | None = None,
        repeat_interval_minutes: int | None = None,
        repeat_cron: str | None = None,
        ctx: Any = None,
    ) -> dict[str, Any]:
        if self.scheduler is None:
            return {
                "ok": False,
                "error": "reminder_unavailable",
                "message": "定时提醒服务不可用",
            }
        context = self._ctx(ctx)
        channel = str(
            getattr(context, "channel_type", None)
            or getattr(context, "channel", None)
            or ""
        ).strip()
        channel_id = str(
            getattr(context, "channel_id", None) or ""
        ).strip()
        if not channel or not channel_id:
            return {
                "ok": False,
                "error": "invalid_context",
                "message": "缺少当前会话上下文，无法创建定时提醒",
            }
        try:
            reminder = self.scheduler.create_reminder(
                content,
                channel=channel,
                channel_id=channel_id,
                delay_minutes=delay_minutes,
                run_at=run_at,
                repeat_interval_minutes=repeat_interval_minutes,
                repeat_cron=repeat_cron,
            )
        except Exception as exc:  # noqa: BLE001 - return structured tool error
            return {
                "ok": False,
                "error": "invalid_reminder",
                "message": str(exc),
            }
        return {
            "ok": True,
            "reminder": {
                "id": reminder["id"],
                "content": reminder["content"],
                "schedule_type": reminder["schedule_type"],
                "next_run_at_local": _format_reminder_local(reminder),
                "timezone": reminder.get("timezone") or "",
            },
        }

    async def list_reminders(
        self, include_inactive: bool = False, ctx: Any = None
    ) -> dict[str, Any]:
        del ctx
        if self.scheduler is not None:
            reminders = self.scheduler.list_reminders(
                include_inactive=include_inactive
            )
        elif self.store is not None:
            reminders = [
                dict(item)
                for item in self.store.list_reminders(
                    include_inactive=include_inactive
                )
            ]
        else:
            reminders = []
        return {"ok": True, "reminders": reminders}

    async def cancel_reminder(
        self, reminder_id: str, ctx: Any = None
    ) -> dict[str, Any]:
        del ctx
        rid = str(reminder_id or "").strip()
        if not rid:
            return {
                "ok": False,
                "error": "invalid_arguments",
                "message": "reminder_id 不能为空",
            }
        reminder: dict[str, Any] | None = None
        if self.scheduler is not None:
            reminder = self.scheduler.cancel_reminder(rid)
        elif self.store is not None:
            row = self.store.cancel_reminder(rid)
            reminder = None if row is None else dict(row)
        if reminder is None:
            return {
                "ok": False,
                "error": "reminder_not_found",
                "message": f"提醒不存在：{rid}",
            }
        return {
            "ok": True,
            "reminder": reminder,
            "status": reminder.get("status") or "cancelled",
        }


__all__ = ["ReminderTools"]
