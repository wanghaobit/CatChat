"""Timezone validation, formatting and quiet-hours helpers."""

from __future__ import annotations

from datetime import datetime, tzinfo
from datetime import time as dt_time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def validate_timezone(tz_name: str | None) -> str:
    """Return a cleaned IANA timezone name; invalid non-empty names raise."""

    if tz_name is None:
        return ""
    text = str(tz_name).strip()
    if not text:
        return ""
    try:
        ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Invalid timezone: {text}") from exc
    return text


def resolve_timezone(tz_name: str | None = None) -> tzinfo:
    """Resolve a legal IANA zone or fall back to the host local timezone."""

    if tz_name is not None:
        text = str(tz_name).strip()
        if text:
            try:
                return ZoneInfo(validate_timezone(text))
            except ValueError:
                pass
    local = datetime.now().astimezone().tzinfo
    return local or datetime.now().astimezone().tzinfo or ZoneInfo("UTC")


def now_in_timezone(tz_name: str | None = None) -> datetime:
    return datetime.now(resolve_timezone(tz_name))


def _format_ts(ts_ms: float, tz_name: str | None) -> datetime | None:
    try:
        return datetime.fromtimestamp(
            float(ts_ms) / 1000.0, tz=resolve_timezone(tz_name)
        )
    except (OverflowError, OSError, TypeError, ValueError):
        return None


def format_local_clock(ts_ms: float, tz_name: str | None = None) -> str:
    if ts_ms is None:
        return "--:--"
    dt = _format_ts(ts_ms, tz_name)
    if dt is None:
        return "--:--"
    return dt.strftime("%H:%M")


def format_local_datetime(
    ts_ms: float, tz_name: str | None = None
) -> str:
    if ts_ms is None:
        return "--"
    dt = _format_ts(ts_ms, tz_name)
    if dt is None:
        return "--"
    label = dt.tzname() or (
        str(tz_name).strip() if tz_name else "LOCAL"
    )
    return dt.strftime("%Y-%m-%d %H:%M") + f" ({label})"


def _parse_hhmm(value: str | None) -> dt_time | None:
    if value is None:
        return None
    text = str(value).strip()
    parts = text.split(":")
    if len(parts) != 2:
        return None
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except (TypeError, ValueError):
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return dt_time(hour, minute)


def is_in_quiet_hours(
    now_dt: datetime, start_hhmm: str, end_hhmm: str
) -> bool:
    """Return whether ``now_dt`` falls in the quiet window.

    Equal start/end disables quiet hours.  Windows crossing midnight (e.g.
    ``23:30``–``08:00``) are supported.
    """

    start = _parse_hhmm(start_hhmm)
    end = _parse_hhmm(end_hhmm)
    if start is None or end is None:
        return False
    if start == end:
        return False
    current = now_dt.timetz().replace(tzinfo=None)
    if start < end:
        return start <= current < end
    return current >= start or current < end


__all__ = [
    "format_local_clock",
    "format_local_datetime",
    "is_in_quiet_hours",
    "now_in_timezone",
    "resolve_timezone",
    "validate_timezone",
]
