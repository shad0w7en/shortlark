"""Suggested times for Shorts to go public: inside the user's daily window, a few hours
apart, from tomorrow (India time, as before)."""

from __future__ import annotations

from datetime import datetime, timedelta
from datetime import time as daytime
from zoneinfo import ZoneInfo

from stream_clipper.config import YouTubeConfig

SCHEDULE_TZ = ZoneInfo("Asia/Kolkata")


def _as_datetime(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=ZoneInfo("UTC"))
    return parsed


def _next_window_time(
    candidate: datetime,
    start: daytime,
    end: daytime,
    window_enabled: bool,
) -> datetime:
    candidate = candidate.astimezone(SCHEDULE_TZ)
    if not window_enabled:
        return candidate
    if candidate.timetz().replace(tzinfo=None) < start:
        return datetime.combine(candidate.date(), start, SCHEDULE_TZ)
    if candidate.timetz().replace(tzinfo=None) > end:
        next_day = candidate.date() + timedelta(days=1)
        return datetime.combine(next_day, start, SCHEDULE_TZ)
    return candidate


def plan_publish_times(
    count: int,
    now: datetime,
    existing_schedules: list[datetime],
    start: daytime = daytime(10, 0),
    end: daytime = daytime(22, 0),
    gap_hours: float = 2.0,
    window_enabled: bool = True,
) -> list[datetime]:
    """Create local publish times from tomorrow, respecting future schedules and gaps."""
    if count < 0:
        raise ValueError("count must not be negative")
    if gap_hours <= 0:
        raise ValueError("gap_hours must be positive")
    if window_enabled and start >= end:
        raise ValueError("window start must be earlier than window end")
    if count == 0:
        return []

    local_now = _as_datetime(now).astimezone(SCHEDULE_TZ)
    tomorrow = local_now.date() + timedelta(days=1)
    cursor = datetime.combine(tomorrow, start, SCHEDULE_TZ)
    future = [
        _as_datetime(value).astimezone(SCHEDULE_TZ)
        for value in existing_schedules
        if _as_datetime(value) > local_now
    ]
    if future:
        cursor = max(cursor, max(future) + timedelta(hours=gap_hours))
    cursor = _next_window_time(cursor, start, end, window_enabled)

    result: list[datetime] = []
    gap = timedelta(hours=gap_hours)
    for _ in range(count):
        cursor = _next_window_time(cursor, start, end, window_enabled)
        result.append(cursor)
        cursor += gap
    return result


def suggest_publish_times(cfg: YouTubeConfig, count: int, now: datetime,
                          taken: list[str]) -> list[datetime]:
    """Suggested times for Shorts in review: the user's window and gap, after any Short
    already approved for a time. Only a suggestion; the user picks the time."""
    return plan_publish_times(
        count, now, [_as_datetime(value) for value in taken if value],
        start=daytime.fromisoformat(cfg.shorts_window_start),
        end=daytime.fromisoformat(cfg.shorts_window_end),
        gap_hours=cfg.shorts_gap_hours, window_enabled=cfg.shorts_window_enabled)


def to_rfc3339(moment: datetime) -> str:
    """UTC time the way YouTube's status.publishAt wants it."""
    return _as_datetime(moment).astimezone(ZoneInfo("UTC")).isoformat(
        timespec="seconds").replace("+00:00", "Z")
