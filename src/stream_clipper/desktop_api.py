"""Everything the Shortlark window can show or do, as plain data.

pywebview exposes one `DesktopApi` object to the page as `window.pywebview.api`. Each public
method returns JSON-friendly dicts. Slow work (sign-in, scheduler runs, setup check) runs
in a background thread; the page polls `task()` so the window never freezes. No method
returns secrets: the page only learns whether a key or file is saved.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import webbrowser
from collections.abc import Callable
from dataclasses import asdict, fields
from datetime import date, datetime
from pathlib import Path
from typing import Any

from stream_clipper import __version__, app_actions, automation, paths, ytdlp_update
from stream_clipper.config import Config, ConfigError, load_config
from stream_clipper.log import get_logger

log = get_logger("desktop")
UI_PREFS_FILE = "ui.json"
THEMES = ("system", "light", "dark")
LOG_FILE = "stream-clipper.log"
LOG_LINE = re.compile(
    r"^(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d),\d+ (\w+)\s+([\w.]+): (.*)$"
)
TECH_PREFIX = re.compile(r"^(?:(?:video|step|source|attempt|event)=\S+(?: \([^)]*\))?\s*)+")
STUDIO = "https://studio.youtube.com/video/{}/edit"
CREDITS = {  # the maker's pages, shown under the app name
    "instagram": "https://www.instagram.com/shadow7en/",
    "youtube": "https://www.youtube.com/@Shadow7eN",
}


# ----------------------------------------------------------------- plain-English bits
def review_reason(error: str) -> tuple[str, str]:
    """(headline, what to do) for a Short in manual review."""
    text = error or ""
    if "No captions" in text:
        return ("No captions 48 hours after upload",
                "YouTube made no captions, so there is nothing to write a title from. The "
                "clip may have no speech. Add a title in YouTube Studio and skip it, or retry "
                "if it has speech.")
    if "No transcript returned" in text:
        return ("No captions found",
                "Neither YouTube nor yt-dlp had captions for this Short, so there is nothing "
                "to write a title from. It may have no speech. Add a title in YouTube Studio "
                "and skip it, or retry later.")
    if "attempts used" in text:
        return ("All automatic attempts used",
                "It failed several times in a row. Nothing was changed on YouTube. "
                "Retry usually works; if it keeps failing, check the details.")
    if "manual retry failed" in text:
        return ("Your retry did not work either",
                "Nothing was changed on YouTube. Check the details, fix the cause if you "
                "can, then retry or skip it.")
    if "not confirmed" in text.lower() or "did not report" in text.lower():
        return ("YouTube did not confirm the schedule",
                "Check the video in YouTube Studio. If it is scheduled, skip it here; "
                "if not, retry.")
    return ("YouTube or the AI refused this Short",
            "This kind of error does not fix itself. Read the details, set the title in "
            "YouTube Studio and skip it, or retry after fixing the cause.")


ISO_TIME = re.compile(
    r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d)(?: [A-Za-z_]+/[A-Za-z_]+)?"
)
PLAIN_WORDS = {"videos.update to private, publish at": "Asking YouTube to schedule it for"}


def friendly_log_message(message: str) -> str:
    """Drop the technical key=value prefix and write times the way people read them."""
    text = TECH_PREFIX.sub("", message).strip() or message
    for technical, plain in PLAIN_WORDS.items():
        text = text.replace(technical, plain)
    return ISO_TIME.sub(lambda match: _when(match.group(0).split(" ")[0]), text)


def _is_detail(level: str, logger: str) -> bool:
    """The queue's own bookkeeping lines repeat what the scheduler already said."""
    return level == "INFO" and logger.endswith("shorts_queue")


def parse_log_lines(lines: list[str]) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for line in lines:
        match = LOG_LINE.match(line.rstrip("\n"))
        if match:
            day, clock, level, logger, message = match.groups()
            video = re.search(r"\bvideo=([\w-]+)", message)
            entries.append({
                "day": day, "time": clock[:5], "level": level, "logger": logger,
                "area": _log_area(logger), "message": friendly_log_message(message),
                "technical": f"{level} {logger}: {message}",
                "video": video.group(1) if video else "",
                "detail": _is_detail(level, logger),
            })
        elif entries and line.strip():  # continuation of a multi-line message
            entries[-1]["technical"] += "\n" + line.rstrip("\n")
    return entries


def _log_area(logger: str) -> str:
    if "shorts" in logger or "automation" in logger:
        return "scheduler"
    if any(word in logger for word in ("clipper", "upload", "engine", "watcher", "obs",
                                       "queue", "youtube", "ffmpeg")):
        return "clips"
    return "app"


def _when(value: str | float | None) -> str:
    """Local, short and readable: 'Mon 7 Dec, 22:00'."""
    if not value:
        return ""
    moment = datetime.fromtimestamp(value) if isinstance(value, (int, float)) else \
        datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone()
    return f"{moment:%a} {moment.day} {moment:%b}, {moment:%H:%M}"


# ----------------------------------------------------------------------------- API
class DesktopApi:
    """The page's view of the app. `clock`, `opener` and `runner` exist for tests."""

    def __init__(self, config_path: str | None = None, clock: Callable[[], float] = time.time,
                 opener: Callable[[str], Any] = webbrowser.open,
                 schtasks: Callable[..., Any] | None = None,
                 fetch: Callable[[str], bytes] = ytdlp_update.fetch_url) -> None:
        self._config_path = config_path
        self._fetch = fetch
        self._clock = clock
        self._opener = opener
        self._schtasks = schtasks
        self._tasks: dict[str, dict[str, Any]] = {}
        self._task_lock = threading.Lock()
        self._engine: Any = None
        self._starting: threading.Event | None = None
        self._watch_status = "Not watching"
        self._window: Any = None         # set by attach(); private so the page can't reach it
        self._overview_auto_at = float("-inf")

    def attach(self, window: Any) -> None:
        self._window = window

    # ---- helpers
    def _cfg(self) -> Config:
        return load_config(self._config_path)

    def _queue(self):
        from stream_clipper.shorts_scheduler_queue import ShortsSchedulerQueue

        return ShortsSchedulerQueue(paths.shorts_scheduler_db())

    def _automation(self, name: str, *args: Any) -> Any:
        function = getattr(automation, name)
        return function(*args, runner=self._schtasks) if self._schtasks else function(*args)

    def _background(self, name: str, work: Callable[[], str]) -> dict[str, Any]:
        """Run `work` in a thread unless a task with that name is already running."""
        with self._task_lock:
            if self._tasks.get(name, {}).get("running"):
                return {"started": False, "message": "That is already running."}
            self._tasks[name] = {"running": True, "output": "", "ok": None,
                                 "started": self._clock()}

        def run() -> None:
            ok, output = True, ""
            try:
                output = work()
            except Exception as exc:  # shown on screen in plain words, logged in full
                log.exception("Desktop task %s failed", name)
                ok, output = False, str(exc)
            with self._task_lock:
                self._tasks[name].update(running=False, output=output, ok=ok)

        threading.Thread(target=run, daemon=True, name=f"task-{name}").start()
        return {"started": True}

    def task(self, name: str) -> dict[str, Any]:
        with self._task_lock:
            return dict(self._tasks.get(name, {"running": False, "output": "", "ok": None}))

    # ---- app-wide
    def app_info(self) -> dict[str, Any]:
        prefs = self._prefs()
        return {"version": __version__, "theme": prefs.get("theme", "system"),
                "needs_setup": self.needs_setup()}

    def needs_setup(self) -> bool:
        try:
            cfg = self._cfg()
        except ConfigError:
            return True
        return not (cfg.client_secret_path().is_file() and cfg.token_path().is_file()
                    and cfg.youtube.ai_api_key)

    def _prefs(self) -> dict[str, Any]:
        try:
            return json.loads((paths.app_dir() / UI_PREFS_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def set_theme(self, theme: str) -> dict[str, Any]:
        if theme not in THEMES:
            return {"ok": False, "message": "Unknown theme."}
        prefs = self._prefs() | {"theme": theme}
        (paths.app_dir() / UI_PREFS_FILE).write_text(json.dumps(prefs), encoding="utf-8")
        return {"ok": True}

    def open(self, what: str, video_id: str = "") -> dict[str, Any]:
        """Open a folder or a YouTube page outside the app."""
        try:
            if what == "logs":
                app_actions.open_path(paths.log_dir())
            elif what == "app_folder":
                app_actions.open_path(paths.app_dir())
            elif what == "clips":
                folder = self._engine.output_dir if self._engine else \
                    app_actions.clips_folder(self._cfg())
                folder.mkdir(parents=True, exist_ok=True)
                app_actions.open_path(folder)
            elif what == "studio" and re.fullmatch(r"[\w-]{6,20}", video_id):
                self._opener(STUDIO.format(video_id))
            elif what == "help":
                self._opener("https://github.com/shad0w7en/shortlark#readme")
            elif what in CREDITS:
                self._opener(CREDITS[what])
            else:
                return {"ok": False, "message": "Nothing to open."}
        except (ConfigError, OSError) as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

    # ---- dashboard
    def dashboard(self) -> dict[str, Any]:
        now = self._clock()
        upcoming = self.upcoming()["scheduled"]
        with self._queue() as store:
            counts = store.counts()
            events = store.events(None, limit=1)
        enabled = bool(self._automation("is_enabled"))
        run_time = self._automation("start_time") if enabled else None
        review = counts.get("manual_review", 0)
        waiting = sum(counts.get(s, 0) for s in ("queued", "ready", "retry", "waiting"))
        if review:
            plural = "1 Short needs" if review == 1 else f"{review} Shorts need"
            headline = f"{plural} your review."
        elif upcoming:
            headline = f"All good. The next Short goes public {upcoming[0]['when']}."
        else:
            headline = "All good. Nothing is scheduled yet."
        return {
            "headline": headline,
            "automation": {"enabled": enabled, "time": run_time or "09:00"},
            "watching": self._watching(),
            "youtube": self._sign_in_status(now),
            "review": review,
            "today": self._today(now, waiting, review, len(upcoming)),
            "upcoming": upcoming[:5],
            "recent": self.activity(limit=8),
            "last_activity": _when(events[0]["occurred_at"]) if events else "",
        }

    def _today(self, now: float, unlisted: int, review: int, scheduled: int) -> dict[str, Any]:
        """Today's numbers. Uploads left is this app's own count: YouTube doesn't tell apps
        how much quota is left, and it also counts other apps on the same project."""
        from stream_clipper.queue_db import UploadQueue
        from stream_clipper.uploader import KEY_LIMIT_REASON, KEY_LIMIT_UNTIL
        from stream_clipper.youtube import next_pacific_midnight, quota_usage_today
        from stream_clipper.youtube_quota import DEFAULT_DAILY_UPLOAD_CALLS

        uploads = UploadQueue(paths.queue_db())
        try:
            upload_counts = uploads.counts()
            limit_until = float(uploads.get_state(KEY_LIMIT_UNTIL) or 0)
            limit_reason = uploads.get_state(KEY_LIMIT_REASON)
        finally:
            uploads.close()
        usage = quota_usage_today(self._safe_cfg().token_path(), now)
        left = None if usage is None else max(
            0, DEFAULT_DAILY_UPLOAD_CALLS - usage.video_upload_calls)
        if limit_until > now and limit_reason == "quotaExceeded":
            left = 0                       # YouTube said so; trust it over our count
        return {"uploads_left": left, "uploads_limit": DEFAULT_DAILY_UPLOAD_CALLS,
                "resets": _when(next_pacific_midnight(now)),
                "waiting_upload": upload_counts["pending"] + upload_counts["uploading"],
                "unlisted": unlisted, "review": review, "scheduled": scheduled}

    def _scheduling_now(self, uploads: Any) -> dict[str, str] | None:
        """What a running scheduler (in this window or the daily task) is doing."""
        from stream_clipper.run_lock import is_running

        if not is_running(paths.shorts_scheduler_lock()):
            return None
        with self._queue() as store:
            events = store.events(None, limit=1)
        if not events:
            return {"text": "Scheduling: checking YouTube for new Shorts", "level": "busy"}
        video_id, step = events[0]["video_id"], SCHEDULING_STEPS.get(
            events[0]["event"], "working on it")
        title = uploads.title_for(video_id) or video_id
        return {"text": f"Scheduling “{title}”: {step}", "level": "busy"}

    def _watching(self) -> dict[str, Any]:
        """Short status for the Clipper tile; the folder is separate so it never overflows."""
        folder = str(self._engine.replay_dir) if self._engine is not None else ""
        return {"active": self._engine is not None, "status": self._watch_status,
                "folder": folder,
                "folder_short": f"…{os.sep}{Path(folder).name}" if folder else ""}

    def clips(self, limit: int = 8) -> dict[str, Any]:
        """What the clipper is doing right now, and where each recent Short has got to:
        made -> uploaded -> title written -> scheduled. Read from the databases, so it also
        shows what the tray app is doing."""
        from stream_clipper.queue_db import KEY_MAKING, KEY_UPLOAD_PROGRESS, UploadQueue
        from stream_clipper.run_lock import is_running
        from stream_clipper.uploader import (
            KEY_AUTH_PAUSED,
            KEY_LIMIT_REASON,
            KEY_LIMIT_UNTIL,
            limit_reason_text,
        )

        now = self._clock()
        uploads = UploadQueue(paths.queue_db())
        try:
            jobs = uploads.recent(limit)
            making = _json_state(uploads.get_state(KEY_MAKING))
            progress = _json_state(uploads.get_state(KEY_UPLOAD_PROGRESS))
            auth_paused = uploads.get_state(KEY_AUTH_PAUSED)
            limit_until = float(uploads.get_state(KEY_LIMIT_UNTIL) or 0)
            limit_reason = uploads.get_state(KEY_LIMIT_REASON)
            scheduling = self._scheduling_now(uploads)
            counts = uploads.counts()
            waiting = counts["pending"]
            to_upload = counts["pending"] + counts["failed"] + counts["review"]
        finally:
            uploads.close()
        scheduled: dict[str, dict[str, Any]] = {}
        if any(job.video_id for job in jobs):
            with self._queue() as store:
                for job in jobs:
                    found = store.get_job(job.video_id) if job.video_id else None
                    if found:
                        scheduled[job.video_id] = found

        live: list[dict[str, str]] = []
        if making and now - float(making.get("since", 0)) < MAKING_STALE_SECONDS:
            live.append({"text": f"Making a Short from {making.get('name', 'a replay')}",
                         "level": "busy"})
        percent = None
        for job in jobs:
            if job.status == "uploading" and progress and progress.get("job_id") == job.id:
                percent = int(progress.get("percent", 0))
                live.append({"text": f"Uploading “{job.title}”: {percent}%", "level": "busy"})
        if scheduling:
            live.append(scheduling)
        paused = ""
        if auth_paused:
            paused = "Waiting: sign in to YouTube again (Settings)"
            live.append({"text": "Uploads are paused until you sign in again: Settings > "
                                 "Sign in to YouTube.", "level": "warn"})
        elif limit_until > now:
            paused = f"Waiting: uploads are paused until {_when(limit_until)}"
            live.append({"text": f"Uploads are paused until {_when(limit_until)}: "
                                 f"{limit_reason_text(limit_reason)}. They start again by "
                                 "themselves.",
                         "level": "warn", "action": "resume_uploads"})
        elif waiting and not is_running(paths.uploader_lock()):
            # Only an app that is watching (or Upload now) uploads; nothing is right now.
            them = "it" if waiting == 1 else "them"
            live.append({"text": f"{plural(waiting, 'clip')} waiting to upload, but nothing "
                                 f"is uploading {them} right now. Shortlark uploads while the "
                                 "clipper is on.",
                         "level": "warn", "action": "upload_now"})

        items = []
        for job in jobs:
            found = scheduled.get(job.video_id or "")
            step, level = _clip_step(job, found, percent, now, paused)
            items.append({"title": (found or {}).get("title") or job.title,
                          "when": _when(job.created_at), "step": step, "level": level,
                          "video_id": job.video_id or "", "job_id": job.id,
                          "can_upload": job.status in ("pending", "failed", "review")})
        busy = any(n["level"] == "busy" for n in live) or \
            any(i["level"] == "busy" for i in items)
        return {"busy": busy, "now": live, "items": items, "to_upload": to_upload}

    def _sign_in_status(self, now: float) -> dict[str, Any]:
        from stream_clipper.youtube import token_meta

        try:
            cfg = self._cfg()
        except ConfigError:
            return {"ok": False, "text": "Settings need attention"}
        token = cfg.token_path()
        if not token.is_file():
            return {"ok": False, "text": "Not signed in"}
        meta = token_meta(token) or {}
        expires = meta.get("refresh_token_expires_at")
        text = f"Signed in as {meta.get('channel_title') or 'your channel'}"
        if expires and float(expires) < now:
            return {"ok": False, "text": "Sign-in expired. Sign in again in Settings."}
        if expires:
            text += f" until {_when(float(expires))}"
        return {"ok": True, "text": text, "channel": meta.get("channel_title", "")}

    # ---- Shorts at a glance (YouTube's own view, cached)
    def overview(self) -> dict[str, Any]:
        """The cached YouTube overview plus this PC's queues. Never calls YouTube."""
        from stream_clipper import channel_overview
        from stream_clipper.queue_db import UploadQueue

        now = self._clock()
        cached = channel_overview.load_cache()
        task = self.task("overview")
        error = "" if task.get("ok") is not False else task.get("output", "")
        uploads = UploadQueue(paths.queue_db())
        try:
            counts = uploads.counts()
            start_of_day = datetime.fromtimestamp(now).replace(
                hour=0, minute=0, second=0, microsecond=0).timestamp()
            uploaded_today = uploads.done_since(start_of_day)
        finally:
            uploads.close()
        with self._queue() as store:
            jobs = store.counts()
        local = {"waiting_upload": counts["pending"], "uploading": counts["uploading"],
                 "failed": counts["failed"], "review": counts["review"],
                 "discarded": counts["discarded"], "uploaded_today": uploaded_today,
                 "jobs": {key: jobs.get(key, 0) for key in
                          ("queued", "ready", "retry", "waiting", "manual_review", "skipped")}}
        result: dict[str, Any] = {
            "has_data": cached is not None, "refreshing": bool(task.get("running")),
            "stale": not channel_overview.is_fresh(cached, now), "error": error,
            "local": local,
        }
        if cached is None:
            return result
        last = cached["last_publish_at"]
        result.update({
            "checked": _when(float(cached["fetched_at"])),
            "counts": cached["counts"],
            "cutoff": _day(cached["cutoff"]),
            "next": _when(cached["next_publish_at"]),
            "through": _day(_local_date(last)) if last else "",
            "days": [{"label": _day(d["date"], short=True), "count": d["count"]}
                     for d in cached["days"]],
            "unlisted_new": [{"video_id": i["video_id"], "title": i["title"],
                              "uploaded": _when(i["uploaded_at"])}
                             for i in cached["unlisted_new"][:50]],
        })
        return result

    def refresh_overview(self, auto: bool = False) -> dict[str, Any]:
        """Read the channel from YouTube in the background. `auto` refreshes skip when the
        saved result is recent or today's quota is nearly used."""
        from stream_clipper import channel_overview
        from stream_clipper.youtube import quota_usage_today

        now = self._clock()
        try:
            cfg = self._cfg()
        except ConfigError as exc:
            return {"started": False, "message": str(exc)}
        if auto:
            if channel_overview.is_fresh(channel_overview.load_cache(), now) or \
                    now - self._overview_auto_at < channel_overview.REFRESH_EVERY:
                return {"started": False, "message": "Already up to date."}
            usage = quota_usage_today(cfg.token_path(), now)
            if usage is None:
                return {"started": False, "message": "Sign in to YouTube first."}
            if usage.units_used >= channel_overview.LOW_QUOTA_UNITS:
                return {"started": False, "message": "Today's YouTube quota is nearly used, "
                        "so the automatic check is skipped. You can still refresh by hand."}
            self._overview_auto_at = now     # one automatic try per 30 minutes, even on errors
        cutoff = date.fromisoformat(cfg.youtube.shorts_cutoff_date)
        make_client = self._youtube_client

        def work() -> str:
            from stream_clipper.youtube import classify

            try:
                client = make_client(cfg)
                with self._queue() as store:
                    overview = channel_overview.refresh(client, cutoff, store, now=self._clock())
            except Exception as exc:
                log.warning("Could not refresh the Shorts overview: %s", exc)
                error = classify(exc)
                reason = ("Today's YouTube quota is used up. It resets at midnight Pacific Time"
                          if error.reason in ("quotaExceeded", "dailyLimitExceeded")
                          else str(error).rstrip("."))
                raise RuntimeError(f"Could not check YouTube: {reason}. "
                                   "Showing what was saved last time.") from None
            return f"{plural(overview['counts']['shorts'], 'Short')} checked."

        return self._background("overview", work)

    @staticmethod
    def _youtube_client(cfg: Config) -> Any:
        from stream_clipper.youtube import YouTubeClient, load_credentials

        return YouTubeClient(load_credentials(cfg.token_path()))

    # ---- Shorts lists
    def upcoming(self) -> dict[str, Any]:
        """Scheduled Shorts by day. YouTube's own list (cached) is the truth; the
        scheduler's list adds anything scheduled since the last check."""
        from stream_clipper import channel_overview

        now = self._clock()
        with self._queue() as store:
            scheduled = store.jobs(limit=10_000, status="scheduled")
            ready = store.jobs(limit=10_000, status="ready")
            waiting = [j for s in ("queued", "retry", "waiting")
                       for j in store.jobs(limit=10_000, status=s)]

        def item(video_id: str, title: str, publish_at: str, status: str) -> dict[str, Any]:
            return {"video_id": video_id, "title": title or video_id,
                    "publish_at": publish_at or "", "when": _when(publish_at),
                    "time": _when(publish_at).split(", ")[-1] if publish_at else "",
                    "status": status}

        by_id: dict[str, dict[str, Any]] = {}
        for job in scheduled:
            by_id[job["video_id"]] = item(job["video_id"], job["title"] or job["video_title"],
                                          job["publish_at"], "scheduled")
        cached = channel_overview.load_cache()
        if cached:
            for entry in cached["scheduled"]:
                by_id[entry["video_id"]] = item(entry["video_id"], entry["title"],
                                                entry["publish_at"], "scheduled")
        future = [i for i in by_id.values() if i["publish_at"] and datetime.fromisoformat(
            i["publish_at"].replace("Z", "+00:00")).timestamp() > now]
        future.sort(key=lambda i: datetime.fromisoformat(i["publish_at"].replace("Z", "+00:00")))
        days: list[dict[str, Any]] = []
        for entry in future:
            label = _day(_local_date(entry["publish_at"]))
            if not days or days[-1]["label"] != label:
                days.append({"label": label, "items": []})
            days[-1]["items"].append(entry)
        unlisted = [{"video_id": i["video_id"], "title": i["title"],
                     "uploaded": _when(i["uploaded_at"])}
                    for i in (cached["unlisted_new"] if cached else [])]
        return {"scheduled": future, "days": days, "unlisted": unlisted,
                "ready": [item(j["video_id"], j["title"] or j["video_title"], j["publish_at"],
                               j["status"]) for j in ready],
                "waiting": len(waiting),
                "checked": _when(float(cached["fetched_at"])) if cached else ""}

    def review(self) -> dict[str, Any]:
        with self._queue() as store:
            jobs = store.jobs(limit=10_000, status="manual_review")
        items = []
        for job in jobs:
            headline, advice = review_reason(job["last_error"] or "")
            items.append({
                "video_id": job["video_id"],
                "title": job["video_title"] or job["video_id"],
                "uploaded": _when(job["published_at"]),
                "headline": headline, "advice": advice,
                "details": job["last_error"] or "",
                "attempts": job["retry_attempts"],
            })
        return {"items": items}

    def activity(self, limit: int = 8) -> list[dict[str, str]]:
        """What the scheduler did lately, newest first, as plain sentences. Internal steps
        (lookups, previews, requests) are left out; runs of discoveries are grouped."""
        with self._queue() as store:
            events = store.events(None, limit=400)
            titles = {job["video_id"]: job["title"] or job["video_title"] or job["video_id"]
                      for job in store.jobs(limit=100_000)}
        result: list[dict[str, str]] = []
        found = 0
        for event in reversed(events):            # newest first
            kind, details = event["event"], event["details"] or ""
            title = titles.get(event["video_id"], event["video_id"])
            text, level = "", "info"
            if kind == "discovered":
                found += 1
                continue
            if found:
                result.append(_activity(event, f"Found {plural(found, 'new unlisted Short')}"))
                found = 0
            if kind == "scheduled":
                publish = re.search(r"\d{4}-\d\d-\d\dT[\d:]+Z", details)
                text = f"Scheduled “{title}” to go public " + \
                    (_when(publish.group(0)) if publish else "soon")
                level = "good"
            elif kind == "manual_review":
                text, level = f"Needs review: {review_reason(details)[0]}", "bad"
            elif kind == "metadata_ready":
                text = f"Wrote a title: “{title}”"
            elif kind.endswith("retry_scheduled") or kind == "schedule_failed":
                reason = details.split(";")[0].strip().rstrip(".")
                text, level = f"Will try again later: {reason}", "warn"
            if text:
                result.append(_activity(event, text, level))
            if len(result) >= limit:
                return result
        if found:
            result.append(_activity(events[0], f"Found {plural(found, 'new unlisted Short')}"))
        return result[:limit]

    def retry(self, video_ids: list[str] | None = None) -> dict[str, Any]:
        """Retry the given Shorts, or every waiting and failed one if none are given."""
        with self._queue() as store:
            queued = store.request_manual_retry(video_ids or None)
        if not queued:
            return {"ok": False, "message": "Nothing to retry."}
        return {"ok": True, "count": len(queued),
                "message": f"{len(queued)} Short{'s' if len(queued) != 1 else ''} will be "
                           "retried after any new Shorts. Press Run now, or the daily run "
                           "picks them up."}

    def skip(self, video_id: str) -> dict[str, Any]:
        with self._queue() as store:
            done = store.skip(video_id)
        return {"ok": done, "message": "It will be left alone." if done else
                "It is not in the queue or is already scheduled."}

    # ---- scheduler and automation
    def run_scheduler(self, apply: bool) -> dict[str, Any]:
        cfg = self._cfg()
        return self._background("scheduler",
                                lambda: app_actions.run_shorts_scheduler(cfg, bool(apply)))

    def set_automation(self, enabled: bool, run_time: str = "09:00") -> dict[str, Any]:
        try:
            if enabled:
                self._automation("enable", run_time)
            else:
                self._automation("disable")
        except automation.AutomationError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

    # ---- logs
    def logs(self, show: str = "everything", limit: int = 200) -> dict[str, Any]:
        path = paths.log_dir() / LOG_FILE
        try:
            with path.open(encoding="utf-8", errors="replace") as file:
                lines = file.readlines()[-3000:]
        except OSError:
            lines = []
        entries = parse_log_lines(lines)
        if show == "problems":
            entries = [e for e in entries if e["level"] in ("WARNING", "ERROR", "CRITICAL")]
        elif show in ("scheduler", "clips"):
            entries = [e for e in entries if e["area"] == show]
        entries.reverse()
        return {"entries": entries[:limit]}

    def copy_for_help(self) -> str:
        """Recent log lines for sharing; secrets are already removed when logs are written."""
        entries = self.logs("everything", limit=150)["entries"]
        return "\n".join(f"{e['day']} {e['time']} {e['technical']}" for e in reversed(entries))

    # ---- settings
    def settings(self) -> dict[str, Any]:
        try:
            cfg = self._cfg()
            problem = ""
        except ConfigError as exc:
            cfg, problem = Config(), str(exc)
        form = asdict(app_actions.form_from_config(cfg))
        form.pop("password"), form.pop("ai_api_key")
        enabled = bool(self._automation("is_enabled"))
        return {
            "form": form, "problem": problem,
            "ai_key_saved": bool(cfg.youtube.ai_api_key),
            "obs_password_saved": bool(cfg.obs.password),
            "oauth_saved": cfg.client_secret_path().is_file(),
            "automation": {"enabled": enabled,
                           "time": (self._automation("start_time") if enabled else None)
                           or "09:00"},
            "theme": self._prefs().get("theme", "system"),
            "ytdlp": ytdlp_update.status(),
        }

    def save_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        from stream_clipper.setup_wizard import write_env

        known = {f.name for f in fields(app_actions.SettingsForm)}
        form = app_actions.form_from_config(self._safe_cfg())
        for key, value in values.items():
            if key in known:
                setattr(form, key, float(value) if key == "split" else value)
        try:
            cfg = app_actions.config_from_form(self._safe_cfg(), form)
            write_env(app_actions.settings_env_updates(cfg, form))
        except ConfigError as exc:
            return {"ok": False, "message": str(exc)}
        except OSError as exc:
            return {"ok": False, "message": f"Could not save settings: {exc}"}
        return {"ok": True, "message": "Settings saved."}

    def _safe_cfg(self) -> Config:
        try:
            return self._cfg()
        except ConfigError:
            return Config()

    def choose_google_file(self) -> dict[str, Any]:
        """Let the user pick their Google Desktop OAuth JSON, check it and keep a copy."""
        from stream_clipper.setup_wizard import write_env
        from stream_clipper.youtube import ClientSecretError

        if self._window is None:
            return {"ok": False, "message": "File picker is not available."}
        import webview

        picked = self._window.create_file_dialog(
            webview.FileDialog.OPEN, file_types=("Google client file (*.json)",))
        if not picked:
            return {"ok": False, "message": ""}
        target = paths.default_client_secret()
        try:
            app_actions.import_client_secret(Path(picked[0]), target)
            write_env({"STREAMCLIPPER_YOUTUBE_CLIENT_SECRET_FILE": str(target)})
        except (ClientSecretError, OSError) as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, "message": "Google client file saved on this PC."}

    def choose_replay_folder(self, current: str = "") -> dict[str, Any]:
        """Windows folder picker for the replay folder. Saved only when the user presses Save."""
        if self._window is None:
            return {"ok": False, "path": "", "message": "Folder picker is not available."}
        import webview

        start = current if current and Path(current).is_dir() else ""
        picked = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=start)
        if not picked:
            return {"ok": False, "path": ""}
        return {"ok": True, "path": str(picked[0])}

    def resume_uploads(self) -> dict[str, Any]:
        """Try paused uploads now (e.g. after phone-verifying the channel)."""
        from stream_clipper.queue_db import UploadQueue
        from stream_clipper.uploader import resume_paused_uploads

        uploads = UploadQueue(paths.queue_db())
        try:
            resumed = resume_paused_uploads(uploads, self._clock())
        finally:
            uploads.close()
        if self._engine is not None:
            self._engine.uploader.wake()
        return {"ok": resumed, "message": "Trying uploads now. If YouTube still says no, "
                "they pause again." if resumed else "Uploads are not paused."}

    def upload_all(self) -> dict[str, Any]:
        """'Upload all': every waiting, failed and held-by-1.6 clip, now."""
        return self.upload_now(None, include_held=True)

    def upload_now(self, job_id: int | None = None,
                   include_held: bool = False) -> dict[str, Any]:
        """Upload this waiting or failed clip (or all of them) now. Uses the clipper's
        uploader if it is on, else uploads here until nothing is due. Never gets around a
        YouTube pause: those clips upload when it ends."""
        from stream_clipper.queue_db import UploadQueue
        from stream_clipper.run_lock import is_running
        from stream_clipper.uploader import KEY_AUTH_PAUSED, KEY_LIMIT_UNTIL

        cfg = self._safe_cfg()
        if not cfg.youtube.enabled:
            return {"ok": False, "message": "Uploading to YouTube is turned off in Settings. "
                    "Turn it on, then press Upload now again."}
        now = self._clock()
        uploads = UploadQueue(paths.queue_db())
        try:
            changed = uploads.upload_now(job_id, now, include_held)
            auth_paused = uploads.get_state(KEY_AUTH_PAUSED)
            limit_until = float(uploads.get_state(KEY_LIMIT_UNTIL) or 0)
        finally:
            uploads.close()
        if not changed:
            return {"ok": False, "message": "Nothing is waiting to upload."}
        log.info("step=upload_now source=window Upload now pressed for %s: %d clip(s) are "
                 "due at once.", f"clip #{job_id}" if job_id is not None else
                 "every clip, held ones too (Upload all)" if include_held else "every waiting "
                 "clip", changed)
        if auth_paused:
            return {"ok": False, "message": "Uploads are paused until you sign in again: "
                    "Settings > Sign in to YouTube. Your clips upload after that."}
        if limit_until > now:
            return {"ok": False, "message": f"Uploads are paused until {_when(limit_until)} "
                    "because of a YouTube limit. Your clips upload then. If you fixed the "
                    "cause, press Try uploads now."}
        if self._engine is not None:
            self._engine.uploader.wake()
            return {"ok": True, "message": "Uploading now. Follow it in Your Shorts."}
        if is_running(paths.uploader_lock()):
            return {"ok": True, "message": "Shortlark is already uploading in another window "
                    "or the tray app. It uploads these clips within a minute."}
        self._background("upload", lambda: self._upload_here(cfg))
        return {"ok": True, "message": "Uploading now. Follow it in Your Shorts."}

    def _upload_here(self, cfg: Config) -> str:
        """Upload every due clip in this window (the clipper is off), then stop."""
        from stream_clipper.engine import youtube_client_factory
        from stream_clipper.notify import Notifier
        from stream_clipper.queue_db import UploadQueue
        from stream_clipper.uploader import UploadWorker

        uploads = UploadQueue(paths.queue_db())
        try:
            worker = UploadWorker(uploads, youtube_client_factory(cfg), cfg.youtube,
                                  Notifier(cfg.general.notifications), cfg.token_path())
            result = worker.run_once()
        finally:
            uploads.close()
        return {"idle": "Uploads finished.", "paused": "Uploads are paused; see Your Shorts.",
                "busy": "Another Shortlark app is uploading these clips."}[result]

    def sign_in(self) -> dict[str, Any]:
        def work() -> str:
            _text, channel = app_actions.youtube_login(self._cfg())
            self.resume_uploads()
            return f"Signed in. Using channel: {channel['title']}"
        return self._background("sign_in", work)

    def test_ai(self, provider: str, model: str, key: str = "") -> dict[str, Any]:
        from stream_clipper.shorts_metadata import MetadataGenerator
        from stream_clipper.shorts_scheduler import AIConfigError

        saved = self._safe_cfg().youtube.ai_api_key
        try:
            MetadataGenerator(provider, model, key.strip() or saved).check_model()
        except AIConfigError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, "message": "Model found. Key works."}

    def test_obs(self, values: dict[str, Any]) -> dict[str, Any]:
        from stream_clipper.obs import ObsError, ObsSession

        cfg = self._safe_cfg()
        cfg.obs.host = str(values.get("host") or cfg.obs.host).strip()
        try:
            cfg.obs.port = int(values.get("port") or cfg.obs.port)
        except ValueError:
            return {"ok": False, "message": "The OBS port must be a whole number."}
        if values.get("password"):
            cfg.obs.password = values["password"]
        try:
            folder = ObsSession.from_config(cfg).record_directory()
        except ObsError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, "message": f"Connected to OBS. Replays are saved in {folder}."}

    def check_setup(self) -> dict[str, Any]:
        cfg = self._cfg()
        return self._background("doctor", lambda: app_actions.doctor_report(cfg))

    # ---- yt-dlp, which downloads captions; updated without a new Shortlark release
    def update_ytdlp(self) -> dict[str, Any]:
        def work() -> str:
            found = ytdlp_update.check(self._fetch)
            if not found.newer:
                return f"You already have the newest yt-dlp ({found.current})."
            version = ytdlp_update.install(self._fetch, found)
            return (f"Updated yt-dlp to {version}. It is used from the next daily run, "
                    "or after you restart Shortlark.")
        return self._background("ytdlp", work)

    def use_built_in_ytdlp(self) -> dict[str, Any]:
        ytdlp_update.use_built_in()
        return {"ok": True, "message": "Shortlark will use its built-in yt-dlp from the "
                                       "next run."}

    # ---- clipper (watch OBS replays)
    def toggle_watching(self) -> dict[str, Any]:
        if self._engine is None and self._starting is not None and not self._starting.is_set():
            self._starting.set()                     # cancel waiting for OBS
            self._watch_status = "Not watching"
            return {"active": False}
        if self._engine is not None:
            engine, self._engine = self._engine, None
            self._watch_status = "Stopping…"

            def stop() -> None:
                try:
                    engine.stop()
                finally:
                    self._watch_status = "Not watching"
            threading.Thread(target=stop, daemon=True).start()
            return {"active": False}
        self._starting = threading.Event()
        self._watch_status = "Starting…"
        threading.Thread(target=self._start_watching, daemon=True).start()
        return {"active": True}

    def _start_watching(self) -> None:
        from stream_clipper.clipper import ClipError
        from stream_clipper.engine import wait_for_engine

        try:
            engine = wait_for_engine(
                self._cfg(), self._starting,
                on_wait=lambda _m: setattr(self, "_watch_status", "Waiting for OBS…"))
            if engine is None:
                self._watch_status = "Not watching"
                return
            engine.start()
            self._engine = engine
            self._watch_status = "Watching for replays"
        except (ConfigError, ClipError, OSError) as exc:
            self._engine = None
            self._watch_status = f"Could not start: {exc}"

    def shutdown(self) -> None:
        if self._starting is not None:
            self._starting.set()
        if self._engine is not None:
            self._engine.stop()



MAKING_STALE_SECONDS = 3600   # a "making" note older than this was left by a crash
SCHEDULING_STEPS = {           # latest scheduler event -> what it is doing now
    "processing_started": "getting captions", "transcript_lookup": "getting captions",
    "transcript_saved": "writing the title", "metadata_ready": "setting the time on YouTube",
    "schedule_requested": "setting the time on YouTube",
}


def _json_state(value: str | None) -> dict[str, Any] | None:
    try:
        data = json.loads(value) if value else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _short_error(error: str | None) -> str:
    text = (error or "unknown error").strip().splitlines()[0]
    return text if len(text) <= 120 else text[:117] + "…"


def _clip_step(job: Any, scheduled: dict[str, Any] | None, percent: int | None,
               now: float, paused: str = "") -> tuple[str, str]:
    """(where this Short has got to, level) in plain words. `paused` says why every
    waiting upload is on hold."""
    if job.status == "uploading":
        return (f"Uploading {percent}%" if percent is not None else "Uploading…"), "busy"
    if job.status == "failed":
        return f"Upload failed: {_short_error(job.last_error)}", "bad"
    if job.status == "review":       # held by Shortlark 1.6, which shares this app folder
        return "Waiting for your OK (from Shortlark 1.6): press Upload now to upload it", "warn"
    if job.status == "discarded":
        return "Discarded (in Shortlark 1.6); it will not be uploaded", "info"
    if job.status == "pending":
        if paused:
            return paused, "warn"
        if job.last_error and job.next_attempt_at > now:
            return (f"Will try uploading again {_when(job.next_attempt_at)}: "
                    f"{_short_error(job.last_error)}"), "warn"
        return "Waiting to upload", "info"
    privacy = job.final_privacy or job.privacy
    status = (scheduled or {}).get("status")
    if status == "scheduled":
        return f"Scheduled · goes public {_when(scheduled['publish_at'])}", "good"
    if status == "ready":
        return "Title written · waiting for a time", "info"
    if status == "manual_review":
        return f"Needs review: {review_reason(scheduled.get('last_error') or '')[0]}", "bad"
    if status == "skipped":
        return "Skipped by you", "info"
    if privacy != "unlisted":
        return f"Uploaded ({privacy})", "good"
    return "Uploaded (unlisted) · title and time come with the next scheduling run", "info"


def _local_date(value: str) -> str:
    """The PC's local calendar date of an ISO time."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().date().isoformat()


def _day(value: str, short: bool = False) -> str:
    """'Thu 10 Dec' (short) or 'Thursday 10 December'."""
    moment = date.fromisoformat(value)
    return f"{moment:%a} {moment.day}" if short else f"{moment:%A} {moment.day} {moment:%B}"


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _activity(event: dict[str, Any], text: str, level: str = "info") -> dict[str, str]:
    moment = datetime.fromtimestamp(event["occurred_at"])
    return {"time": f"{moment:%d %b %H:%M}", "text": text, "level": level,
            "video": event["video_id"]}
