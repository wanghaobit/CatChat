"""Persistent reminder scheduler with a zero-dependency 5-field cron parser."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from .channels.base import InboundEnvelope
from .timezone_utils import (
    format_local_datetime,
    resolve_timezone,
    validate_timezone,
)


def _parse_cron_field(
    raw: str,
    minimum: int,
    maximum: int,
    *,
    is_dow: bool = False,
) -> tuple[set[int], bool]:
    text = str(raw or "").strip()
    if not text:
        raise ValueError("empty cron field")
    wildcard = text == "*"
    allow_max = 7 if is_dow else maximum
    values: set[int] = set()
    for part in text.split(","):
        token = part.strip()
        if not token:
            raise ValueError(f"invalid cron field: {raw}")
        step = 1
        base = token
        if "/" in token:
            base, step_text = token.split("/", 1)
            try:
                step = int(step_text)
            except ValueError as exc:
                raise ValueError(
                    f"invalid cron step: {token}"
                ) from exc
            if step <= 0:
                raise ValueError(f"cron step must be positive: {token}")
        base = base.strip()
        if base == "*":
            start, end = minimum, allow_max
        elif "-" in base:
            bounds = base.split("-", 1)
            try:
                start, end = int(bounds[0]), int(bounds[1])
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"invalid cron range: {token}"
                ) from exc
            if start > end:
                raise ValueError(f"invalid cron range: {token}")
        else:
            try:
                start = int(base)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"invalid cron value: {token}"
                ) from exc
            end = allow_max if "/" in token else start
        if start < minimum or end > allow_max:
            raise ValueError(f"cron value out of range: {token}")
        for value in range(start, end + 1, step):
            mapped = 0 if is_dow and value == 7 else value
            values.add(mapped)
    if not values:
        raise ValueError(f"empty cron field: {raw}")
    return values, wildcard


def _cron_parts(
    cron_expr: str,
) -> tuple[set[int], set[int], set[int], set[int], set[int], bool, bool]:
    fields = str(cron_expr or "").strip().split()
    if len(fields) != 5:
        raise ValueError(
            "cron expression must have exactly 5 fields: minute hour dom month dow"
        )
    minutes, _ = _parse_cron_field(fields[0], 0, 59)
    hours, _ = _parse_cron_field(fields[1], 0, 23)
    doms, dom_wild = _parse_cron_field(fields[2], 1, 31)
    months, _ = _parse_cron_field(fields[3], 1, 12)
    dows, dow_wild = _parse_cron_field(fields[4], 0, 6, is_dow=True)
    return minutes, hours, doms, months, dows, dom_wild, dow_wild


def next_cron_run_ms(cron_expr: str, after_dt: datetime) -> int:
    """Return the next matching UTC epoch ms strictly after ``after_dt``."""

    minutes, hours, doms, months, dows, dom_wild, dow_wild = _cron_parts(
        cron_expr
    )
    if after_dt.tzinfo is None:
        tz = resolve_timezone("")
        base = after_dt.replace(tzinfo=tz)
    else:
        tz = after_dt.tzinfo
        base = after_dt.astimezone(tz)
    candidate_start = base.replace(second=0, microsecond=0) + timedelta(
        minutes=1
    )
    hour_list = sorted(hours)
    minute_list = sorted(minutes)
    current_day = candidate_start.date()
    for _ in range(366 * 8):
        if current_day.month not in months:
            if current_day.month == 12:
                current_day = date(current_day.year + 1, 1, 1)
            else:
                current_day = date(
                    current_day.year, current_day.month + 1, 1
                )
            continue
        cron_dow = (current_day.weekday() + 1) % 7
        dom_match = current_day.day in doms
        dow_match = cron_dow in dows
        if dom_wild and dow_wild:
            day_match = True
        elif dom_wild:
            day_match = dow_match
        elif dow_wild:
            day_match = dom_match
        else:
            day_match = dom_match or dow_match
        if not day_match:
            current_day += timedelta(days=1)
            continue
        first_day = current_day == candidate_start.date()
        min_hour = candidate_start.hour if first_day else 0
        for hour in hour_list:
            if hour < min_hour:
                continue
            min_minute = (
                candidate_start.minute
                if first_day and hour == candidate_start.hour
                else 0
            )
            for minute in minute_list:
                if minute < min_minute:
                    continue
                candidate = datetime(
                    current_day.year,
                    current_day.month,
                    current_day.day,
                    hour,
                    minute,
                    tzinfo=tz,
                )
                if candidate > base:
                    return int(candidate.timestamp() * 1000)
        current_day += timedelta(days=1)
    raise ValueError(f"no matching time for cron expression: {cron_expr}")


def _positive_int(value: Any, name: str, minimum: int = 1) -> int:
    if isinstance(value, bool):
        raise TypeError(f"{name} must be an integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"{name} must be an integer")
        value = int(value)
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if number < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return number


def _format_reminder_local(
    reminder: dict[str, Any],
) -> str:
    return format_local_datetime(
        int(reminder["next_run_at"]),
        str(reminder.get("timezone") or "") or None,
    )


class ReminderScheduler:
    """Persistent reminder poller that injects due reminders into one actor."""

    def __init__(
        self,
        store: Any = None,
        actor: Any = None,
        *,
        workspace: Any = None,
        bot_config: Any = None,
        poll_interval: float = 15.0,
        now_func: Callable[[], float] | None = None,
        now_ms_func: Callable[[], int] | None = None,
        max_active_reminders: int = 50,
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
        if workspace is None and actor is not None:
            workspace = getattr(actor, "workspace", None)
        if bot_config is None and actor is not None:
            bot_config = getattr(actor, "bot_config", None)
        self.store = store
        self.actor = actor
        self.workspace = workspace
        self.bot_config = bot_config
        self.poll_interval = max(0.01, float(poll_interval))
        self.now_func = now_func
        self.now_ms_func = now_ms_func
        self.max_active_reminders = max(1, int(max_active_reminders))
        self._task: asyncio.Task[Any] | None = None
        self._stopped = True
        self._wake = asyncio.Event()

    # ------------------------------------------------------------------
    # Time helpers
    # ------------------------------------------------------------------
    def _now_ms(self) -> int:
        if callable(self.now_ms_func):
            return int(self.now_ms_func())
        if callable(self.now_func):
            return int(float(self.now_func()) * 1000)
        return int(time.time() * 1000)

    def _effective_timezone(self, explicit: str | None = None) -> str:
        if explicit is not None:
            return validate_timezone(explicit)
        if self.actor is not None:
            getter = getattr(self.actor, "effective_timezone", None)
            if callable(getter):
                try:
                    value = str(getter() or "")
                    if value:
                        return validate_timezone(value)
                except ValueError:
                    pass
        bot_tz = str(getattr(self.bot_config, "timezone", "") or "").strip()
        if bot_tz:
            return validate_timezone(bot_tz)
        runtime_tz = str(
            getattr(getattr(self.actor, "runtime_config", None), "timezone", "")
            or ""
        ).strip()
        if runtime_tz:
            return validate_timezone(runtime_tz)
        return ""

    def _audit(
        self,
        event_type: str,
        detail: dict[str, Any],
        *,
        channel: str | None = None,
        channel_id: str | None = None,
    ) -> None:
        if self.store is None:
            return
        try:
            self.store.record_audit(
                event_type,
                channel_type=channel,
                channel_id=channel_id,
                detail=detail,
            )
        except Exception:  # noqa: BLE001, S110 - audit is best effort
            pass

    # ------------------------------------------------------------------
    # CRUD / scheduling
    # ------------------------------------------------------------------
    def create_reminder(
        self,
        content: str,
        *,
        channel: str | None = None,
        channel_id: str | None = None,
        delay_minutes: int | None = None,
        run_at: str | datetime | None = None,
        repeat_interval_minutes: int | None = None,
        repeat_cron: str | None = None,
        timezone: str | None = None,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        if self.store is None:
            raise ValueError("reminder store is not available")
        text = str(content or "").strip()
        if not text:
            raise ValueError("提醒内容不能为空")
        ctx = getattr(self.actor, "current_turn_context", None)
        resolved_channel = str(
            channel
            or getattr(ctx, "channel_type", None)
            or getattr(ctx, "channel", None)
            or ""
        ).strip()
        resolved_channel_id = str(
            channel_id or getattr(ctx, "channel_id", None) or ""
        ).strip()
        if not resolved_channel or not resolved_channel_id:
            raise ValueError("无法确定提醒所属渠道")
        tz = self._effective_timezone(timezone)
        current_ms = self._now_ms() if now_ms is None else int(now_ms)
        modes = [
            delay_minutes is not None,
            run_at is not None,
            repeat_interval_minutes is not None,
            repeat_cron is not None,
        ]
        if sum(1 for item in modes if item) != 1:
            raise ValueError(
                "必须且只能指定 delay_minutes、run_at、"
                "repeat_interval_minutes、repeat_cron 中的一种"
            )
        schedule_type: str
        schedule_spec: str
        next_run_at: int
        if delay_minutes is not None:
            minutes = _positive_int(delay_minutes, "delay_minutes")
            schedule_type = "once"
            schedule_spec = str(minutes)
            next_run_at = current_ms + minutes * 60_000
        elif run_at is not None:
            if isinstance(run_at, datetime):
                dt = run_at
                schedule_spec = dt.isoformat()
            else:
                original = str(run_at).strip()
                if not original:
                    raise ValueError("run_at 不能为空")
                try:
                    dt = datetime.fromisoformat(original)
                except ValueError as exc:
                    raise ValueError(
                        f"无效的 run_at 时间：{original}"
                    ) from exc
                schedule_spec = original
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=resolve_timezone(tz))
            run_at_ms = int(dt.timestamp() * 1000)
            if run_at_ms <= current_ms:
                raise ValueError("run_at 时间已过去，请指定未来时间")
            schedule_type = "once"
            next_run_at = run_at_ms
        elif repeat_interval_minutes is not None:
            minutes = _positive_int(
                repeat_interval_minutes, "repeat_interval_minutes", minimum=1
            )
            schedule_type = "interval"
            schedule_spec = str(minutes)
            next_run_at = current_ms + minutes * 60_000
        else:
            cron_expr = str(repeat_cron or "").strip()
            if not cron_expr:
                raise ValueError("repeat_cron 不能为空")
            now_dt = datetime.fromtimestamp(
                current_ms / 1000.0, tz=resolve_timezone(tz)
            )
            next_run_at = next_cron_run_ms(cron_expr, now_dt)
            schedule_type = "cron"
            schedule_spec = cron_expr
        active = self.store.list_reminders(include_inactive=False)
        if len(active) >= self.max_active_reminders:
            raise ValueError(
                f"活跃提醒数量已达上限 {self.max_active_reminders}"
            )
        reminder = self.store.create_reminder(
            resolved_channel,
            resolved_channel_id,
            text,
            schedule_type,
            schedule_spec,
            next_run_at,
            timezone=tz,
        )
        self._audit(
            "reminder_op",
            {
                "operation": "create",
                "reminder_id": reminder["id"],
                "schedule_type": schedule_type,
                "next_run_at": next_run_at,
            },
            channel=resolved_channel,
            channel_id=resolved_channel_id,
        )
        self._wake.set()
        return dict(reminder)

    schedule_reminder = create_reminder

    def list_reminders(
        self, include_inactive: bool = False
    ) -> list[dict[str, Any]]:
        if self.store is None:
            return []
        return [
            dict(item)
            for item in self.store.list_reminders(
                include_inactive=include_inactive
            )
        ]

    def cancel_reminder(self, reminder_id: str) -> dict[str, Any] | None:
        if self.store is None:
            return None
        reminder = self.store.cancel_reminder(str(reminder_id))
        if reminder is not None:
            self._audit(
                "reminder_op",
                {"operation": "cancel", "reminder_id": reminder_id},
                channel=str(reminder.get("channel") or ""),
                channel_id=str(reminder.get("channel_id") or ""),
            )
        return None if reminder is None else dict(reminder)

    # ------------------------------------------------------------------
    # Scheduling loop
    # ------------------------------------------------------------------
    async def _inject_due(self, reminder: dict[str, Any]) -> None:
        due_at = int(reminder.get("next_run_at") or 0)
        envelope = InboundEnvelope(
            channel=str(reminder["channel"]),
            channel_id=str(reminder["channel_id"]),
            event_type="reminder.due",
            external_msg_id=f"reminder:{reminder['id']}:{due_at}",
            is_direct_addressed=True,
            sender_name="系统提醒",
            text=f"[定时提醒到期] {reminder['content']}",
            meta={
                "reminder_id": reminder["id"],
                "schedule_type": reminder["schedule_type"],
                "next_run_at": due_at,
            },
        )
        sink = getattr(self.actor, "ingest_event", None)
        if callable(sink):
            result = sink(envelope)
            if inspect.isawaitable(result):
                await result

    async def tick(self, now_ms: int | None = None) -> int:
        if self.store is None:
            return 0
        current_ms = self._now_ms() if now_ms is None else int(now_ms)
        due = self.store.list_due_reminders(current_ms)
        fired = 0
        for reminder in due:
            if str(reminder.get("status") or "") != "active":
                continue
            schedule_type = str(reminder.get("schedule_type") or "once")
            spec = str(reminder.get("schedule_spec") or "")
            original_next_run_at = int(
                reminder.get("next_run_at") or current_ms
            )
            fire_next_run_at = original_next_run_at
            if schedule_type == "once":
                status = "fired"
            elif schedule_type == "interval":
                try:
                    minutes = max(1, int(spec))
                except (TypeError, ValueError):
                    minutes = 1
                interval_ms = minutes * 60_000
                if fire_next_run_at <= current_ms:
                    steps = (
                        (current_ms - fire_next_run_at) // interval_ms
                    ) + 1
                    fire_next_run_at += steps * interval_ms
                status = "active"
            elif schedule_type == "cron":
                tz = str(reminder.get("timezone") or "")
                now_dt = datetime.fromtimestamp(
                    current_ms / 1000.0, tz=resolve_timezone(tz)
                )
                try:
                    fire_next_run_at = next_cron_run_ms(spec, now_dt)
                except ValueError:
                    status = "fired"
                else:
                    status = "active"
            else:
                status = "fired"
            reminder_payload = dict(reminder)
            reminder_payload["next_run_at"] = original_next_run_at
            try:
                await self._inject_due(reminder_payload)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._audit(
                    "reminder_op",
                    {
                        "operation": "inject_error",
                        "reminder_id": reminder["id"],
                        "schedule_type": schedule_type,
                        "next_run_at": original_next_run_at,
                        "error": str(exc),
                        "error_type": type(exc).__name__,
                    },
                    channel=str(reminder.get("channel") or ""),
                    channel_id=str(reminder.get("channel_id") or ""),
                )
                continue
            updated = self.store.update_reminder_after_fire(
                reminder["id"],
                status=status,
                next_run_at=fire_next_run_at,
                last_fired_at=current_ms,
            )
            if updated is None:
                continue
            self._audit(
                "reminder_fired",
                {
                    "reminder_id": reminder["id"],
                    "schedule_type": schedule_type,
                    "next_run_at": fire_next_run_at,
                    "status": status,
                },
                channel=str(reminder.get("channel") or ""),
                channel_id=str(reminder.get("channel_id") or ""),
            )
            fired += 1
        return fired

    async def run_once(self, now_ms: int | None = None) -> int:
        return await self.tick(now_ms=now_ms)

    async def _run_loop(self) -> None:
        while not self._stopped:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - poller must stay alive
                self._audit(
                    "reminder_op",
                    {"operation": "tick_error", "error": str(exc)},
                )
            try:
                await asyncio.wait_for(
                    self._wake.wait(), timeout=self.poll_interval
                )
                self._wake.clear()
            except TimeoutError:
                pass

    def start(self) -> ReminderScheduler:
        if self._task is not None and not self._task.done():
            return self
        self._stopped = False
        self._wake.clear()
        self._task = asyncio.create_task(
            self._run_loop(), name="reminder-scheduler"
        )
        return self

    async def stop(self) -> None:
        self._stopped = True
        self._wake.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001, S110
                pass

    def wake(self) -> None:
        self._wake.set()


__all__ = [
    "ReminderScheduler",
    "next_cron_run_ms",
]
