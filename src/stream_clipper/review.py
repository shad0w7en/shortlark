"""Reviewing a Short before it goes to YouTube: what the user sees, and checking what they
approve. Used by the window, the classic window and the command line.

Nothing is uploaded until the user approves that one Short. The upload then uses exactly the
approved title, description, tags, visibility and publish time; nothing is added.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from stream_clipper.config import Config
from stream_clipper.log import get_logger
from stream_clipper.queue_db import REVIEW, Job, UploadQueue
from stream_clipper.shorts_planning import suggest_publish_times, to_rfc3339
from stream_clipper.titles import DESC_MAX_BYTES, TAGS_MAX_CHARS, TITLE_MAX

log = get_logger("review")

VISIBILITIES = ("schedule", "unlisted", "private", "public")
MIN_LEAD_SECONDS = 15 * 60          # a scheduled time must be at least this far ahead
CATEGORY_NAMES = {"1": "Film & Animation", "2": "Autos & Vehicles", "10": "Music",
                  "15": "Pets & Animals", "17": "Sports", "19": "Travel & Events",
                  "20": "Gaming", "22": "People & Blogs", "23": "Comedy",
                  "24": "Entertainment", "25": "News & Politics", "26": "Howto & Style",
                  "27": "Education", "28": "Science & Technology"}


class ReviewError(ValueError):
    """What the user needs to fix before approving, in plain words."""


def parse_tags(tags: str | list[str]) -> list[str]:
    items = tags if isinstance(tags, list) else str(tags).split(",")
    out: list[str] = []
    for tag in items:
        tag = str(tag).strip()
        if tag and tag.lower() not in {t.lower() for t in out}:
            out.append(tag)
    return out


def parse_publish_at(value: str, tz: ZoneInfo) -> datetime:
    """An ISO time with an offset (the window sends UTC), or 'YYYY-MM-DD HH:MM' in `tz`."""
    text = str(value or "").strip()
    if not text:
        raise ReviewError("Choose when the Short should go public.")
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        raise ReviewError("Write the publish time like 2026-12-24 18:30.") from None
    return moment if moment.tzinfo else moment.replace(tzinfo=tz)


def check_approval(title: str, description: str, tags: str | list[str], visibility: str,
                   publish_at: str, now: float, tz: ZoneInfo
                   ) -> tuple[str, str, list[str], str, str | None]:
    """Check what the user is approving. Returns (title, description, tags, privacy,
    publish_at) for the upload, or raises ReviewError saying what to fix."""
    title = str(title or "").strip()
    description = str(description or "").strip()
    if not title:
        raise ReviewError("Write a title.")
    if len(title) > TITLE_MAX:
        raise ReviewError(f"The title is {len(title)} characters; YouTube allows {TITLE_MAX}.")
    if re.search(r"[<>]", title + description):
        raise ReviewError("YouTube doesn't allow < or > in titles and descriptions.")
    size = len(description.encode("utf-8"))
    if size > DESC_MAX_BYTES:
        raise ReviewError(f"The description is too long ({size} bytes; YouTube allows "
                          f"{DESC_MAX_BYTES}).")
    tag_list = parse_tags(tags)
    if sum(len(t) + (2 if " " in t else 0) for t in tag_list) + max(0, len(tag_list) - 1) \
            > TAGS_MAX_CHARS:
        raise ReviewError(f"The tags are too long; YouTube allows {TAGS_MAX_CHARS} characters.")
    if visibility not in VISIBILITIES:
        raise ReviewError("Choose who can see the Short.")
    if visibility != "schedule":
        return title, description, tag_list, visibility, None
    moment = parse_publish_at(publish_at, tz)
    if moment.timestamp() < now + MIN_LEAD_SECONDS:
        raise ReviewError("Pick a publish time at least 15 minutes from now.")
    return title, description, tag_list, "private", to_rfc3339(moment)


def approve(queue: UploadQueue, job_id: int, cfg: Config, now: float, *, title: str,
            description: str, tags: str | list[str], visibility: str,
            publish_at: str = "") -> str:
    """Approve one Short. Returns a plain sentence; raises ReviewError."""
    values = check_approval(title, description, tags, visibility, publish_at, now, cfg.tz)
    title, description, tag_list, privacy, when = values
    if not queue.approve(job_id, title, description, tag_list, privacy, when, now):
        raise ReviewError("This Short isn't waiting for review any more.")
    log.info("step=approve job=%d Approved by the user: privacy=%s publish_at=%s title=%r",
             job_id, privacy, when or "-", title)
    if when:
        return f"Approved. It uploads as private and goes public {when_text(when)}."
    return f"Approved. It uploads as {privacy}."


def when_text(value: str | None) -> str:
    """'Mon 7 Dec, 22:00' in this PC's time zone."""
    if not value:
        return ""
    moment = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone()
    return f"{moment:%a} {moment.day} {moment:%b}, {moment:%H:%M}"


def review_items(queue: UploadQueue, cfg: Config, now: float) -> list[dict[str, Any]]:
    """Clips waiting for review, oldest first, each with a suggested publish time."""
    jobs: list[Job] = queue.list(REVIEW)
    suggestions = suggest_publish_times(cfg.youtube, len(jobs),
                                        datetime.fromtimestamp(now, ZoneInfo("UTC")),
                                        queue.publish_times())
    category = CATEGORY_NAMES.get(cfg.youtube.category_id, f"category {cfg.youtube.category_id}")
    kids = "Made for kids" if cfg.youtube.made_for_kids else "Not made for kids"
    items = []
    for job, suggested in zip(jobs, suggestions, strict=True):
        items.append({
            "job_id": job.id, "title": job.title, "description": job.description,
            "tags": ", ".join(job.tags), "clip": job.clip_path,
            "file_name": job.clip_path.replace("\\", "/").rsplit("/", 1)[-1],
            "made": job.created_at, "draft": job.draft_status,
            "ai_edit": job.ai_job_id is not None, "ai_job_id": job.ai_job_id,
            "draft_error": job.draft_error or "",
            "suggested_publish_at": to_rfc3339(suggested),
            "suggested_text": when_text(to_rfc3339(suggested)),
            "settings_line": f"{kids} · {category}"
                             + (" · subscribers notified" if cfg.youtube.notify_subscribers
                                else ""),
        })
    return items
