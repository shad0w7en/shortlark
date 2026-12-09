"""Everything the Shortlark window can show or do, as plain data.

pywebview exposes one `DesktopApi` object to the page as `window.pywebview.api`. Each public
method returns JSON-friendly dicts. Slow work (sign-in, AI drafts, setup check) runs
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

from stream_clipper import __version__, app_actions, paths, review
from stream_clipper.config import Config, ConfigError, load_config
from stream_clipper.log import get_logger

log = get_logger("desktop")
UI_PREFS_FILE = "ui.json"
THEMES = ("system", "light", "dark")
LOG_FILE = "stream-clipper.log"
LOG_LINE = re.compile(
    r"^(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d),\d+ (\w+)\s+([\w.]+): (.*)$"
)
TECH_PREFIX = re.compile(r"^(?:(?:video|job|step|source|attempt|event)=\S+(?: \([^)]*\))?\s*)+")
STUDIO = "https://studio.youtube.com/video/{}/edit"
CREDITS = {  # the maker's pages, shown under the app name
    "instagram": "https://www.instagram.com/shadow7en/",
    "youtube": "https://www.youtube.com/@Shadow7eN",
}


ISO_TIME = re.compile(
    r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d)(?: [A-Za-z_]+/[A-Za-z_]+)?"
)
PLAIN_WORDS: dict[str, str] = {}


def friendly_log_message(message: str) -> str:
    """Drop the technical key=value prefix and write times the way people read them."""
    text = TECH_PREFIX.sub("", message).strip() or message
    for technical, plain in PLAIN_WORDS.items():
        text = text.replace(technical, plain)
    return ISO_TIME.sub(lambda match: _when(match.group(0).split(" ")[0]), text)


def _is_detail(level: str, logger: str) -> bool:
    """Bookkeeping lines that repeat what another line already said."""
    return level == "INFO" and logger.endswith("legacy")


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
    if "review" in logger or "ai_titles" in logger:
        return "review"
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
                 file_opener: Callable[[Path], Any] = app_actions.open_path) -> None:
        self._config_path = config_path
        self._clock = clock
        self._opener = opener
        self._file_opener = file_opener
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

    @staticmethod
    def _uploads():
        from stream_clipper.queue_db import UploadQueue

        return UploadQueue(paths.queue_db())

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
        return not self._signed_in(cfg)

    @staticmethod
    def _signed_in(cfg: Config) -> bool:
        """Signed in to YouTube through the Google client this build uses. A sign-in from
        1.4 (the user's own Google project) doesn't count: shortlark.in only accepts
        tokens issued to Shortlark's client, so those users sign in once more."""
        from stream_clipper.shortlark_service import client_id_of
        from stream_clipper.youtube import has_retired_scope

        client, token = cfg.client_secret_path(), cfg.token_path()
        if not (client.is_file() and token.is_file()) or has_retired_scope(token):
            return False
        expected = client_id_of(client)
        return not expected or client_id_of(token) == expected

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
            elif what == "google_permissions":
                self._opener(app_actions.GOOGLE_PERMISSIONS_URL)
            else:
                return {"ok": False, "message": "Nothing to open."}
        except (ConfigError, OSError) as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

    # ---- dashboard
    def dashboard(self) -> dict[str, Any]:
        now = self._clock()
        upcoming = self.upcoming()["scheduled"]
        with self._uploads() as uploads:
            counts = uploads.counts()
        to_review = counts["review"]
        if to_review:
            plural_text = "1 Short is" if to_review == 1 else f"{to_review} Shorts are"
            headline = f"{plural_text} waiting for your review."
        elif upcoming:
            headline = f"All good. The next Short goes public {upcoming[0]['when']}."
        else:
            headline = "All good. Nothing is waiting for you."
        return {
            "headline": headline,
            "watching": self._watching(),
            "youtube": self._sign_in_status(now),
            "review": to_review,
            "today": self._today(now, to_review, len(upcoming)),
            "upcoming": upcoming[:5],
        }

    def _today(self, now: float, to_review: int, scheduled: int) -> dict[str, Any]:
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
                "review": to_review, "scheduled": scheduled}

    def _watching(self) -> dict[str, Any]:
        """Short status for the Clipper tile; the folder is separate so it never overflows."""
        folder = str(self._engine.replay_dir) if self._engine is not None else ""
        return {"active": self._engine is not None, "status": self._watch_status,
                "folder": folder,
                "folder_short": f"…{os.sep}{Path(folder).name}" if folder else ""}

    def clips(self, limit: int = 8) -> dict[str, Any]:
        """What the clipper is doing right now, and where each recent Short has got to:
        made -> reviewed -> uploaded. Read from the database, so it also shows what the tray
        app is doing."""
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
            waiting = uploads.counts()["pending"]
        finally:
            uploads.close()

        live: list[dict[str, str]] = []
        if making and now - float(making.get("since", 0)) < MAKING_STALE_SECONDS:
            live.append({"text": f"Making a Short from {making.get('name', 'a replay')}",
                         "level": "busy"})
        percent = None
        for job in jobs:
            if job.status == "uploading" and progress and progress.get("job_id") == job.id:
                percent = int(progress.get("percent", 0))
                live.append({"text": f"Uploading “{job.title}”: {percent}%", "level": "busy"})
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
            if job.status == "review" and job.draft_status == "writing":
                live.append({"text": f"Writing an AI title for {Path(job.clip_path).name}",
                             "level": "busy"})
            step, level = _clip_step(job, percent, now, paused)
            items.append({"title": job.title,
                          "when": _when(job.created_at), "step": step, "level": level,
                          "video_id": job.video_id or "", "job_id": job.id,
                          "can_upload": job.status in ("pending", "failed"),
                          "can_review": job.status == "review"})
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

    # ---- review: nothing goes to YouTube until the user approves that Short
    def review(self) -> dict[str, Any]:
        cfg = self._safe_cfg()
        with self._uploads() as uploads:
            items = review.review_items(uploads, cfg, self._clock())
        notes = self._ai_notes([i["ai_job_id"] for i in items if i["ai_job_id"]])
        for item in items:
            item["made"] = _when(item["made"])
            item["ai_note"] = notes.get(item["ai_job_id"], "") if item["ai_edit"] else ""
        return {"items": items, "ai_titles": cfg.youtube.ai_titles,
                "signed_in": self._signed_in(cfg), "ai_shorts": self._ai_progress()}

    # ---- AI Shorts: edits being made, and making one again
    @staticmethod
    def _ai_jobs():
        from stream_clipper.ai_jobs import open_existing

        return open_existing(paths.queue_db())

    def _ai_notes(self, ids: list[int]) -> dict[int, str]:
        """What the AI edit did, in a few words, for Shorts in Review."""
        jobs = self._ai_jobs() if ids else None
        if jobs is None:
            return {}
        out: dict[int, str] = {}
        try:
            for job_id in ids:
                job = jobs.get(job_id)
                if not job or not job.get("plan"):
                    continue
                plan = json.loads(job["plan"])
                cut = sum(b - a for a, b in plan.get("segments") or [])
                if not plan.get("used_ai"):
                    out[job_id] = (f"No speech found: the whole clip ({cut:.0f} s) with the "
                                   "usual title.")
                else:
                    zooms = len(plan.get("zooms") or [])
                    out[job_id] = (f"Edited to {cut:.0f} s · captions"
                                   + (" · hook" if plan.get("hook") else "")
                                   + (f" · {plural(zooms, 'zoom')}" if zooms else ""))
        finally:
            jobs.close()
        return out

    def _ai_progress(self) -> list[dict[str, Any]]:
        """AI Shorts not in Review yet: waiting for the stream to end, being edited, or
        held with the reason and a Retry button."""
        from stream_clipper.ai_pipeline import (
            KEY_AI_GATED,
            KEY_AI_WORKING,
            STEP_AFTER,
            STEP_WORDS,
        )

        jobs = self._ai_jobs()
        if jobs is None:
            return []
        try:
            open_jobs = jobs.in_progress()
        finally:
            jobs.close()
        if not open_jobs:
            return []
        with self._uploads() as uploads:
            working = _json_state(uploads.get_state(KEY_AI_WORKING)) or {}
            gated = uploads.get_state(KEY_AI_GATED) == "1"
        engine_on = self._engine is not None
        out = []
        for job in open_jobs:
            name = Path(job["replay_path"]).name
            step = STEP_AFTER.get(job["step"], "")
            if job["status"] in ("held", "failed"):
                text, level = job["last_error"] or "Something went wrong.", "warn"
            elif working.get("job") == job["id"]:
                text, level = f"Editing… {STEP_WORDS.get(working.get('step'), '')}", "busy"
            elif not engine_on:
                text, level = "Waiting: it is edited while the clipper is on.", "idle"
            elif gated:
                text, level = "Waiting for the stream to end", "idle"
            elif job["last_error"]:
                text, level = f"Waiting to try again: {job['last_error']}", "warn"
            else:
                text, level = f"Editing… next: {STEP_WORDS.get(step, step)}", "idle"
            out.append({"id": job["id"], "name": name, "text": text, "level": level,
                        "can_retry": job["status"] in ("held", "failed")})
        return out

    def ai_retry(self, ai_job_id: int) -> dict[str, Any]:
        jobs = self._ai_jobs()
        if jobs is None:
            return {"ok": False, "message": "There is no AI Short to retry."}
        try:
            ok = jobs.retry(int(ai_job_id))
        finally:
            jobs.close()
        self._wake_ai()
        return {"ok": ok, "message": "Trying again…" if ok else "It isn't waiting for you."}

    def remake(self, job_id: int) -> dict[str, Any]:
        """Make the edit again: discard this Short from Review, then plan and render it
        again from the same replay. The new one comes back to Review."""
        with self._uploads() as uploads:
            item = uploads.get(int(job_id))
            if item is None or item.status != "review" or item.ai_job_id is None:
                return {"ok": False, "message": "It isn't an AI Short waiting for review."}
            jobs = self._ai_jobs()
            if jobs is None:
                return {"ok": False, "message": "This AI Short can't be made again."}
            try:
                job = jobs.get(item.ai_job_id)
                if job is None or not Path(job["replay_path"]).is_file():
                    return {"ok": False, "message": "The replay it was made from is gone, so "
                            "it can't be made again."}
                if not jobs.remake(item.ai_job_id):
                    return {"ok": False, "message": "It can't be made again right now."}
                uploads.discard(item.id)
            finally:
                jobs.close()
        log.info("step=remake job=%s ai_job=%s The user asked for the edit again.", job_id,
                 item.ai_job_id)
        self._wake_ai()
        extra = "" if self._engine is not None else " It is made while the clipper is on."
        return {"ok": True, "message": "Making the edit again. The new Short comes back to "
                "Review." + extra}

    def _wake_ai(self) -> None:
        worker = getattr(self._engine, "ai_worker", None) if self._engine else None
        if worker is not None:
            worker.wake()

    def approve(self, job_id: int, values: dict[str, Any]) -> dict[str, Any]:
        """Approve one Short with exactly these values. It uploads after this."""
        cfg = self._safe_cfg()
        try:
            with self._uploads() as uploads:
                message = review.approve(
                    uploads, int(job_id), cfg, self._clock(),
                    title=values.get("title", ""), description=values.get("description", ""),
                    tags=values.get("tags", ""), visibility=values.get("visibility", ""),
                    publish_at=values.get("publish_at", ""))
        except review.ReviewError as exc:
            return {"ok": False, "message": str(exc)}
        if not cfg.youtube.enabled:
            return {"ok": True, "message": message + " Uploading is turned off in Settings, "
                    "so it waits until you turn it on."}
        if self._engine is not None:
            self._engine.uploader.wake()
        else:
            self.upload_now(None)
        return {"ok": True, "message": message}

    def discard(self, job_id: int) -> dict[str, Any]:
        with self._uploads() as uploads:
            done = uploads.discard(int(job_id))
        if done:
            log.info("step=discard job=%s Discarded by the user; nothing was uploaded.", job_id)
        return {"ok": done, "message": "Discarded. Nothing was uploaded; the clip file is "
                "still in your clips folder." if done else "It isn't waiting for review."}

    def redraft(self, job_id: int) -> dict[str, Any]:
        """Ask the AI for a new title and description for this Short."""
        cfg = self._safe_cfg()
        if not self._signed_in(cfg):
            return {"ok": False, "message": "Sign in to YouTube first: AI titles need it."}
        if self._engine is not None:
            ok = self._engine.drafts.request(int(job_id))
            return {"ok": ok, "message": "Writing a new AI title…" if ok else
                    "It isn't waiting for review."}

        def work() -> str:
            from stream_clipper.engine import draft_writer
            from stream_clipper.ffmpeg import find_ffmpeg

            ffmpeg = find_ffmpeg(cfg.paths.ffmpeg)
            if ffmpeg is None:
                raise OSError("FFmpeg was not found. Run Check setup in Settings.")
            with self._uploads() as uploads:
                job = uploads.get(int(job_id))
                if job is None:
                    return "It isn't waiting for review."
                writer = draft_writer(cfg, uploads, ffmpeg, None)
                status = writer.write_one(job.id, job.clip_path)
                job = uploads.get(job.id)
            if status == "ready":
                return "New AI title written. Check it before approving."
            return (job.draft_error if job else "") or "It isn't waiting for review."
        started = self._background("draft", work)
        if not started["started"]:
            return started | {"ok": False}
        return started | {"ok": True, "message": "Writing a new AI title…"}

    def open_clip(self, job_id: int) -> dict[str, Any]:
        """Play the clip in the PC's video player, to watch it before approving."""
        with self._uploads() as uploads:
            job = uploads.get(int(job_id))
        if job is None or not Path(job.clip_path).is_file():
            return {"ok": False, "message": "The clip file isn't there any more."}
        try:
            self._file_opener(Path(job.clip_path))
        except OSError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True}

    def upcoming(self) -> dict[str, Any]:
        """Approved Shorts with a publish time that hasn't come yet, soonest first."""
        now = self._clock()
        with self._uploads() as uploads:
            jobs = [j for s in ("pending", "uploading", "done") for j in uploads.list(s)]
        future = []
        for job in jobs:
            if not job.publish_at:
                continue
            moment = datetime.fromisoformat(job.publish_at.replace("Z", "+00:00"))
            if moment.timestamp() > now:
                future.append((job.publish_at, job))
        future.sort(key=lambda pair: pair[0])
        return {"scheduled": [{
            "job_id": job.id, "video_id": job.video_id or "", "title": job.title,
            "publish_at": publish_at, "when": _when(publish_at),
            "status": "Uploaded, scheduled" if job.status == "done" else "Waiting to upload",
        } for publish_at, job in future]}

    # ---- delete my data
    def delete_my_data(self) -> dict[str, Any]:
        cfg = self._safe_cfg()
        if self._engine is not None:
            self.toggle_watching()            # stop uploading with a sign-in being removed
        return self._background("delete_data", lambda: app_actions.delete_my_data(cfg))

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
        elif show in ("review", "clips"):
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
        form.pop("password", None)
        return {
            "form": form, "problem": problem,
            "obs_password_saved": bool(cfg.obs.password),
            "google_ready": cfg.client_secret_path().is_file(),
            "signed_in": self._signed_in(cfg),
            "theme": self._prefs().get("theme", "system"),
        }

    def save_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        from stream_clipper.setup_wizard import write_env

        known = {f.name for f in fields(app_actions.SettingsForm)}
        form = app_actions.form_from_config(self._safe_cfg())
        for key, value in values.items():
            if key in known:
                setattr(form, key, float(value) if key == "split" else value)
        form.ai_titles = app_actions._truthy(form.ai_titles)
        for key in app_actions.AI_BOOLS:
            setattr(form, key, app_actions._truthy(getattr(form, key)))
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

    def upload_now(self, job_id: int | None = None) -> dict[str, Any]:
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
            changed = uploads.upload_now(job_id, now)
            auth_paused = uploads.get_state(KEY_AUTH_PAUSED)
            limit_until = float(uploads.get_state(KEY_LIMIT_UNTIL) or 0)
        finally:
            uploads.close()
        if not changed:
            return {"ok": False, "message": "Nothing is waiting to upload."}
        log.info("step=upload_now source=window Upload now pressed for %s: %d clip(s) are "
                 "due at once.", f"clip #{job_id}" if job_id is not None else "every waiting "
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


def _json_state(value: str | None) -> dict[str, Any] | None:
    try:
        data = json.loads(value) if value else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _short_error(error: str | None) -> str:
    text = (error or "unknown error").strip().splitlines()[0]
    return text if len(text) <= 120 else text[:117] + "…"


def _clip_step(job: Any, percent: int | None, now: float,
               paused: str = "") -> tuple[str, str]:
    """(where this Short has got to, level) in plain words. `paused` says why every
    waiting upload is on hold."""
    if job.status == "review":
        if job.draft_status in ("waiting", "writing"):
            return "Writing an AI title · then it waits for your review", "busy"
        return "Waiting for your review · nothing is uploaded until you approve it", "warn"
    if job.status == "discarded":
        return "Discarded by you · not uploaded", "info"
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
        return "Approved · waiting to upload", "info"
    if job.publish_at:
        return f"Uploaded · goes public {_when(job.publish_at)}", "good"
    return f"Uploaded ({job.final_privacy or job.privacy})", "good"


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"
