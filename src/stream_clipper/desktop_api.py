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
from datetime import datetime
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
        jobs = self._ai_jobs()
        try:
            waiting_ai = jobs.waiting_to_upload() if jobs is not None else 0
        finally:
            if jobs is not None:
                jobs.close()
        usage = quota_usage_today(self._safe_cfg().token_path(), now)
        left = None if usage is None else max(
            0, DEFAULT_DAILY_UPLOAD_CALLS - usage.video_upload_calls)
        if limit_until > now and limit_reason == "quotaExceeded":
            left = 0                       # YouTube said so; trust it over our count
        return {"uploads_left": left, "uploads_limit": DEFAULT_DAILY_UPLOAD_CALLS,
                "resets": _when(next_pacific_midnight(now)),
                "waiting_upload": upload_counts["pending"] + upload_counts["uploading"],
                "waiting_ai": waiting_ai,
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

    def _shared_status(self, uploads: Any, now: float) -> tuple[list[dict[str, str]], str]:
        """Lines both the clips card and the AI Shorts card show: what scheduling is doing
        and whether uploads are paused (with Try uploads now). Also the short label each
        waiting upload gets while paused ("" when not paused)."""
        from stream_clipper.uploader import (
            KEY_AUTH_PAUSED,
            KEY_LIMIT_REASON,
            KEY_LIMIT_UNTIL,
            limit_reason_text,
        )

        lines: list[dict[str, str]] = []
        scheduling = self._scheduling_now(uploads)
        if scheduling:
            lines.append(scheduling)
        limit_until = float(uploads.get_state(KEY_LIMIT_UNTIL) or 0)
        if uploads.get_state(KEY_AUTH_PAUSED):
            lines.append({"text": "Uploads are paused until you sign in again: Settings > "
                                  "Sign in to YouTube.", "level": "warn"})
            return lines, "Waiting: sign in to YouTube again (Settings)"
        if limit_until > now:
            reason = limit_reason_text(uploads.get_state(KEY_LIMIT_REASON))
            lines.append({"text": f"Uploads are paused until {_when(limit_until)}: {reason}. "
                                  "They start again by themselves.",
                          "level": "warn", "action": "resume_uploads"})
            return lines, f"Waiting: uploads are paused until {_when(limit_until)}"
        return lines, ""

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

        now = self._clock()
        uploads = UploadQueue(paths.queue_db())
        try:
            jobs = uploads.recent(limit)
            making = _json_state(uploads.get_state(KEY_MAKING))
            progress = _json_state(uploads.get_state(KEY_UPLOAD_PROGRESS))
            shared, paused = self._shared_status(uploads, now)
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
        live += shared

        items = []
        for job in jobs:
            found = scheduled.get(job.video_id or "")
            step, level = _clip_step(job, found, percent, now, paused)
            items.append({"title": (found or {}).get("title") or job.title,
                          "when": _when(job.created_at), "step": step, "level": level,
                          "video_id": job.video_id or ""})
        busy = any(n["level"] == "busy" for n in live) or \
            any(i["level"] == "busy" for i in items)
        return {"busy": busy, "now": live, "items": items}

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

    # ---- Shorts lists
    def upcoming(self) -> dict[str, Any]:
        now = self._clock()
        with self._queue() as store:
            scheduled = store.jobs(limit=10_000, status="scheduled")
            ready = store.jobs(limit=10_000, status="ready")
            waiting = [j for s in ("queued", "retry", "waiting")
                       for j in store.jobs(limit=10_000, status=s)]

        def item(job: dict[str, Any]) -> dict[str, Any]:
            return {"video_id": job["video_id"],
                    "title": job["title"] or job["video_title"] or job["video_id"],
                    "publish_at": job["publish_at"] or "", "when": _when(job["publish_at"]),
                    "status": job["status"]}

        future = [j for j in scheduled if j["publish_at"] and datetime.fromisoformat(
            j["publish_at"].replace("Z", "+00:00")).timestamp() > now]
        future.sort(key=lambda j: j["publish_at"])
        return {"scheduled": [item(j) for j in future],
                "ready": [item(j) for j in ready],
                "waiting": len(waiting)}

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
            "ai_shorts_default_dir": str(Config().ai_shorts_dir()),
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
        resumed = app_actions.resume_uploads(self._clock())
        if self._engine is not None:
            self._engine.uploader.wake()
            worker = getattr(self._engine, "ai_worker", None)
            if worker is not None:
                worker.wake()
        return {"ok": resumed, "message": "Trying uploads now. If YouTube still says no, "
                "they pause again." if resumed else "Uploads are not paused."}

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

    # ---- AI Shorts
    def _ai_jobs(self):
        """The AI Shorts job store, or None while the feature has never been used."""
        from stream_clipper.ai_jobs import open_existing

        return open_existing(paths.queue_db())

    def ai_shorts(self, limit: int = 15) -> dict[str, Any]:
        """Live status and recent AI Shorts, in plain words, with the actions each allows."""
        from stream_clipper.ai_pipeline import KEY_AI_WORKING
        from stream_clipper.queue_db import UploadQueue

        cfg = self._safe_cfg()
        a = cfg.ai_shorts
        live = a.process_when == "live"
        result: dict[str, Any] = {"enabled": a.enabled, "live": live, "now": [], "items": [],
                                  "busy": False}
        now = self._clock()
        queue = UploadQueue(paths.queue_db())
        try:
            working = _json_state(queue.get_state(KEY_AI_WORKING))
            # With AI Shorts on, this card replaces the clips card, so it shows these too.
            shared, _paused = self._shared_status(queue, now)
        finally:
            queue.close()
        if working and now - float(working.get("since", 0)) < MAKING_STALE_SECONDS:
            verb = AI_STEP_VERBS.get(str(working.get("step")), "Working on")
            result["now"].append({"text": f"{verb} {working.get('name', 'a replay')}",
                                  "level": "busy"})
        result["now"] += shared
        result["busy"] = any(n["level"] == "busy" for n in result["now"])
        jobs = self._ai_jobs()
        if jobs is None:
            return result
        try:
            rows = jobs.list(limit)
        finally:
            jobs.close()
        result["items"] = [ai_job_view(row, now, live) for row in rows]
        return result

    def ai_action(self, action: str, job_id: int) -> dict[str, Any]:
        """approve | retry | upload_again for one AI Short."""
        jobs = self._ai_jobs()
        if jobs is None or action not in ("approve", "retry", "upload_again"):
            return {"ok": False, "message": "Nothing to do."}
        try:
            done = getattr(jobs, action)(int(job_id))
        finally:
            jobs.close()
        worker = getattr(self._engine, "ai_worker", None)
        if done and worker is not None:
            worker.wake()
        messages = {"approve": "Approved. It will be uploaded as private and scheduled.",
                    "retry": "It will be tried again.",
                    "upload_again": "It will be uploaded again."}
        return {"ok": bool(done), "message": messages[action] if done else
                "That Short has moved on already. The list is refreshed."}

    def ai_open(self, job_id: int) -> dict[str, Any]:
        """Open a made AI Short in the default video player (path read from the database)."""
        jobs = self._ai_jobs()
        job = None
        if jobs is not None:
            try:
                job = jobs.get(int(job_id))
            finally:
                jobs.close()
        output = Path(job["output_path"]) if job and job["output_path"] else None
        if output is None or not output.is_file():
            return {"ok": False, "message": "The video file is not there any more."}
        try:
            app_actions.open_path(output)
        except OSError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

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


AI_STEP_VERBS = {"transcribe": "Listening to", "plan": "Writing the edit for",
                 "render": "Making the Short from", "upload": "Uploading the Short from",
                 "schedule": "Setting the publish time for"}
AI_WORKING = {"saved": "Listening…", "transcribed": "Writing the edit…",
              "planned": "Making the video…", "rendered": "Uploading…",
              "uploaded": "Setting the publish time…"}
AI_WAITING = {"saved": "Waiting to be made", "transcribed": "Listened · edit comes next",
              "planned": "Edit written · making the video next",
              "rendered": "Made · upload comes next",
              "uploaded": "Uploaded (private) · publish time comes next"}


def ai_job_view(job: dict[str, Any], now: float, live: bool) -> dict[str, Any]:
    """One AI Short for the window: where it has got to, in plain words, and what the
    user can do with it."""
    status, step, error = job["status"], job["step"], job.get("last_error") or ""
    actions: list[str] = []
    if status == "done":
        if job.get("video_id"):
            text, level = f"Scheduled · goes public {_when(job['publish_at'])}", "good"
        else:
            text, level = f"Dry run · would go public {_when(job['publish_at'])}", "info"
    elif status == "working":
        text, level = AI_WORKING.get(step, "Working…"), "busy"
    elif status == "review":
        text, level, actions = "Made · waiting for you to approve the upload", "warn", \
            ["open", "approve"]
    elif status == "held":
        text, level, actions = f"Needs you: {_short_error(error)}", "bad", ["retry"]
        if job.get("error_kind") == "unclear_upload":
            actions = ["upload_again"]
    elif status == "failed":
        text, level, actions = f"Could not be made: {_short_error(error)}", "bad", ["retry"]
    elif job.get("error_kind") == "paused" and error:
        text, level = f"Waiting: {_short_error(error)}", "warn"
    elif error and float(job.get("next_attempt_at") or 0) > now:
        text, level = (f"Will try again {_when(job['next_attempt_at'])}: "
                       f"{_short_error(error)}"), "warn"
    else:
        text, level = AI_WAITING.get(step, "Waiting"), "info"
        if step == "saved" and not live:
            text = "Saved · made after OBS stops streaming and recording"
    if job.get("output_path") and status != "review" and step in (
            "rendered", "uploaded", "scheduled"):
        actions = ["open", *actions]
    plan = _json_state(job.get("plan")) or {}
    return {"id": job["id"], "name": Path(job["replay_path"]).name,
            "when": _when(job["saved_at"]), "title": plan.get("title") or "",
            "game": job.get("game") or "", "text": text, "level": level,
            "actions": actions, "video_id": job.get("video_id") or ""}


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _activity(event: dict[str, Any], text: str, level: str = "info") -> dict[str, str]:
    moment = datetime.fromtimestamp(event["occurred_at"])
    return {"time": f"{moment:%d %b %H:%M}", "text": text, "level": level,
            "video": event["video_id"]}
