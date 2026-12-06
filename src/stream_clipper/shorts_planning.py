"""Which uploads are eligible Shorts, when they go public, and the update sent to YouTube."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from datetime import time as daytime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from stream_clipper.shorts_metadata import GeneratedMetadata

SCHEDULE_TZ = ZoneInfo("Asia/Kolkata")


def _as_datetime(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=ZoneInfo("UTC"))
    return parsed


def parse_duration(value: str) -> float:
    match = re.fullmatch(
        r"PT(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?"
        r"(?:(\d+(?:\.\d+)?)S)?",
        value,
    )
    if not match:
        return float("inf")
    hours, minutes, seconds = (float(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def _is_vertical_or_square(stream: dict[str, Any]) -> bool:
    width, height = stream.get("widthPixels"), stream.get("heightPixels")
    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        return False
    if stream.get("rotation") in {"clockwise", "counterClockwise"}:
        width, height = height, width
    return width <= height


def eligible_shorts(videos: list[dict[str, Any]], cutoff: date) -> list[dict[str, Any]]:
    """Only unlisted Shorts uploaded after the cutoff. Private videos are never touched."""
    eligible: list[dict[str, Any]] = []
    for video in videos:
        status = video.get("status") or {}
        if status.get("privacyStatus") != "unlisted" or status.get("publishAt"):
            continue
        snippet = video.get("snippet") or {}
        try:
            uploaded = _as_datetime(snippet["publishedAt"]).astimezone(SCHEDULE_TZ).date()
        except (KeyError, TypeError, ValueError):
            continue
        if uploaded <= cutoff:
            continue
        if parse_duration((video.get("contentDetails") or {}).get("duration", "")) > 180:
            continue
        streams = (video.get("fileDetails") or {}).get("videoStreams") or []
        if not streams:
            continue
        if not any(_is_vertical_or_square(stream) for stream in streams):
            continue
        eligible.append(video)
    eligible.sort(
        key=lambda video: _as_datetime(video["snippet"]["publishedAt"]),
    )
    return eligible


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


HELP_LINE = (
    "Scheduled with Shortlark, a free tool for streamers.\n"
    "Want to use it or need help? Reach out to Shadow7en:\n"
    "Insta: https://www.instagram.com/shadow7en/\n"
    "YT: https://www.youtube.com/@Shadow7eN"
)
MAX_DESCRIPTION_BYTES = 5000  # YouTube Data API: snippet.description is at most 5000 bytes


def with_help_line(description: str) -> str:
    """Add Shortlark's help line once at the end, keeping YouTube's length limit."""
    if HELP_LINE in description:
        return description
    room = MAX_DESCRIPTION_BYTES - len(("\n\n" + HELP_LINE).encode("utf-8"))
    text = description
    while len(text.encode("utf-8")) > room:
        text = text[:-1]
    return f"{text.rstrip()}\n\n{HELP_LINE}"


def build_video_update(
    video: dict[str, Any],
    metadata: GeneratedMetadata,
    publish_at: datetime,
    help_line: bool = False,
) -> dict[str, Any]:
    """Build one videos.update body while retaining the existing writable settings."""
    snippet = video.get("snippet") or {}
    status = video.get("status") or {}
    new_snippet: dict[str, Any] = {
        "title": metadata.title,
        "description": with_help_line(metadata.description) if help_line
        else metadata.description,
        "categoryId": snippet.get("categoryId", "20"),
        "tags": snippet.get("tags", []),
        "defaultAudioLanguage": snippet.get("defaultAudioLanguage", "en-US"),
    }
    if "defaultLanguage" in snippet:
        new_snippet["defaultLanguage"] = snippet["defaultLanguage"]
    new_status: dict[str, Any] = {
        "privacyStatus": "private",
        "publishAt": publish_at.astimezone(ZoneInfo("UTC")).isoformat().replace("+00:00", "Z"),
        "license": status.get("license", "youtube"),
        "embeddable": status.get("embeddable", False),
        "publicStatsViewable": status.get("publicStatsViewable", False),
    }
    for key in ("selfDeclaredMadeForKids", "containsSyntheticMedia"):
        if key in status:
            new_status[key] = status[key]
    return {"id": video["id"], "snippet": new_snippet, "status": new_status}
