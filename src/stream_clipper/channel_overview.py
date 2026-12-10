"""What the channel's Shorts look like on YouTube right now: scheduled, unlisted, public.

Read-only. The list comes from `YouTubeClient.uploaded_videos()` (channels.list,
playlistItems.list and videos.list, about 1 quota unit per 50 videos) and is cached in the
app folder, so the window opens instantly and a quota problem still shows the last result.
"""

from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from stream_clipper import paths
from stream_clipper.log import get_logger
from stream_clipper.shorts_planning import (
    SCHEDULE_TZ,
    _as_datetime,
    _is_vertical_or_square,
    eligible_shorts,
    parse_duration,
)

log = get_logger("shorts_overview")

CACHE_FILE = "channel-overview.json"
REFRESH_EVERY = 30 * 60          # automatic refresh while the window is open, at most this often
LOW_QUOTA_UNITS = 9_000          # skip automatic refreshes once today's own count reaches this
DAYS_AHEAD = 14
CACHE_VERSION = 1


def cache_path() -> Path:
    return paths.app_dir() / CACHE_FILE


def is_short(video: dict[str, Any]) -> bool:
    """At most 3 minutes and vertical or square: the same test the scheduler uses."""
    if parse_duration((video.get("contentDetails") or {}).get("duration", "")) > 180:
        return False
    streams = (video.get("fileDetails") or {}).get("videoStreams") or []
    return any(_is_vertical_or_square(stream) for stream in streams)


def _item(video: dict[str, Any], publish_at: str = "") -> dict[str, str]:
    snippet = video.get("snippet") or {}
    return {"video_id": video.get("id", ""), "title": snippet.get("title") or video.get("id", ""),
            "uploaded_at": snippet.get("publishedAt", ""), "publish_at": publish_at}


def build_overview(videos: list[dict[str, Any]], cutoff: date, now: float) -> dict[str, Any]:
    """Group the channel's Shorts by what will happen to them."""
    shorts = [video for video in videos if is_short(video)]
    new_ids = {video["id"] for video in eligible_shorts(shorts, cutoff)}
    scheduled, unlisted_new, unlisted_old = [], [], []
    public = private = 0
    for video in shorts:
        status = video.get("status") or {}
        privacy, publish_at = status.get("privacyStatus"), status.get("publishAt") or ""
        if privacy == "private" and publish_at and _as_datetime(publish_at).timestamp() > now:
            scheduled.append(_item(video, publish_at))
        elif privacy == "public":
            public += 1
        elif privacy == "unlisted" and video["id"] in new_ids:
            unlisted_new.append(_item(video))
        elif privacy == "unlisted" and not publish_at:
            unlisted_old.append(_item(video))
        else:
            private += 1          # private with no future schedule, or anything unusual
    scheduled.sort(key=lambda item: _as_datetime(item["publish_at"]))
    unlisted_new.sort(key=lambda item: item["uploaded_at"])

    today = datetime.fromtimestamp(now, SCHEDULE_TZ).date()
    per_day = {today + timedelta(days=offset): 0 for offset in range(DAYS_AHEAD)}
    for item in scheduled:
        day = _as_datetime(item["publish_at"]).astimezone(SCHEDULE_TZ).date()
        if day in per_day:
            per_day[day] += 1
    return {
        "version": CACHE_VERSION,
        "fetched_at": now,
        "cutoff": cutoff.isoformat(),
        "counts": {"shorts": len(shorts), "other_videos": len(videos) - len(shorts),
                   "scheduled": len(scheduled), "unlisted_new": len(unlisted_new),
                   "unlisted_old": len(unlisted_old), "public": public, "private": private},
        "scheduled": scheduled,
        "unlisted_new": unlisted_new,
        "unlisted_old": unlisted_old[:200],
        "next_publish_at": scheduled[0]["publish_at"] if scheduled else "",
        "last_publish_at": scheduled[-1]["publish_at"] if scheduled else "",
        "days": [{"date": day.isoformat(), "count": count} for day, count in per_day.items()],
    }


def load_cache(path: Path | None = None) -> dict[str, Any] | None:
    try:
        data = json.loads((path or cache_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        return None
    return data


def save_cache(overview: dict[str, Any], path: Path | None = None) -> None:
    target = path or cache_path()
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(overview, ensure_ascii=False), encoding="utf-8")
    temp.replace(target)


def is_fresh(overview: dict[str, Any] | None, now: float) -> bool:
    return bool(overview) and now - float(overview.get("fetched_at") or 0) < REFRESH_EVERY


def remember_scheduled(store: Any, overview: dict[str, Any], now: float) -> int:
    """Put YouTube's scheduled Shorts back into the scheduler's list (for example after
    another Shortlark version removed it), so the Upcoming page and spacing know them."""
    return store.remember_scheduled(overview["scheduled"], now)


def refresh(client: Any, cutoff: date, store: Any | None = None,
            now: float | None = None, path: Path | None = None) -> dict[str, Any]:
    """Fetch from YouTube, save the cache and return the overview. Raises on YouTube errors;
    the caller shows the last cache with the error."""
    moment = time.time() if now is None else now
    log.info("Reading the channel's uploads from YouTube for the Shorts overview")
    overview = build_overview(client.uploaded_videos(), cutoff, moment)
    save_cache(overview, path)
    counts = overview["counts"]
    log.info("Shorts overview: %d Shorts, %d scheduled, %d unlisted after the cutoff, "
             "%d public", counts["shorts"], counts["scheduled"], counts["unlisted_new"],
             counts["public"])
    if store is not None:
        added = remember_scheduled(store, overview, moment)
        if added:
            log.info("Added %d Shorts scheduled on YouTube back to the scheduler list", added)
    return overview


def summary_lines(overview: dict[str, Any] | None, now: float) -> list[str]:
    """Plain text for the CLI and the classic window."""
    if not overview:
        return ["No overview yet. Refresh from YouTube to see your Shorts."]
    counts = overview["counts"]
    fetched = datetime.fromtimestamp(float(overview["fetched_at"])).astimezone()
    lines = [
        f"Your Shorts on YouTube (checked {fetched:%a %d %b, %H:%M}):",
        f"  Scheduled to go public: {counts['scheduled']}",
        f"  Unlisted, waiting for the scheduler: {counts['unlisted_new']}",
        f"  Unlisted from before {overview['cutoff']} (left alone): {counts['unlisted_old']}",
        f"  Public: {counts['public']}",
        f"  Private, not scheduled: {counts['private']}",
    ]
    if overview["scheduled"]:
        first = _as_datetime(overview["next_publish_at"]).astimezone()
        last = _as_datetime(overview["last_publish_at"]).astimezone()
        lines.append(f"  Next goes public: {first:%a %d %b, %H:%M}")
        lines.append(f"  Scheduled through: {last:%a %d %b}")
        lines.append("Next 14 days:")
        for day in overview["days"]:
            if day["count"]:
                moment = date.fromisoformat(day["date"])
                lines.append(f"  {moment:%a %d %b}: {day['count']}")
    if now - float(overview["fetched_at"]) > REFRESH_EVERY:
        lines.append("This may be out of date. Refresh to check YouTube again.")
    return lines
