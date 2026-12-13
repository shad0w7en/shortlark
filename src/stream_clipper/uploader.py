"""Background worker that drains the upload queue.

Only clips the user approved ('pending') are uploaded, with exactly the approved title,
description, tags, visibility and publish time. Nothing is added to them.

Error handling:
  LIMIT      uploadLimitExceeded / quotaExceeded: pause ALL uploads (quota: until just after
             midnight Pacific; channel limit: limit_pause_hours) and resume by themselves.
             The job keeps its attempt count (it wasn't the job's fault).
  SHORTLARK  shortlark.in says the channel's upload limit for today is reached (1.8): pause
             all uploads until its Retry-After (midnight UTC), like a YouTube limit. If
             shortlark.in doesn't answer, the upload goes ahead.
  AUTH       pause all uploads and notify; resumes when the login is renewed
             (shortlark youtube-login) - detected via the token file changing.
  TRANSIENT  retry this job with exponential backoff: 60s, 120s, ... capped at 6h, until
             youtube.max_attempts, then failed.
  PERMANENT  mark failed immediately (e.g. invalid title, file deleted).

Only one app on the PC uploads at a time (an OS file lock, released if the app crashes).
A clip marked 'uploading' is only put back in the queue by the app that holds the lock,
so an upload in progress in another app is never reset and uploaded twice.
"""

from __future__ import annotations

import json
import random
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from stream_clipper import paths
from stream_clipper.config import YouTubeConfig
from stream_clipper.log import get_logger
from stream_clipper.notify import Notifier
from stream_clipper.queue_db import KEY_UPLOAD_PROGRESS, KEY_USER_PAUSED, Job, UploadQueue
from stream_clipper.run_lock import AlreadyRunning, single_instance
from stream_clipper.youtube import (
    AUTH,
    LIMIT,
    PERMANENT,
    TRANSIENT,
    UploadResult,
    YouTubeError,
    classify,
    next_pacific_midnight,
)

log = get_logger("uploader")

BACKOFF_BASE = 60.0
BACKOFF_CAP = 6 * 3600.0
KEY_LIMIT_UNTIL = "youtube.limit_until"
KEY_LIMIT_REASON = "youtube.limit_reason"
KEY_AUTH_PAUSED = "youtube.auth_paused"
KEY_AUTH_TOKEN_MTIME = "youtube.auth_token_mtime"
SHORTLARK_LIMIT = "shortlarkLimit"   # KEY_LIMIT_REASON when shortlark.in said no
OTHER_APP_CHECK_SECONDS = 30.0   # how often a waiting app checks if the other one stopped


class Uploader(Protocol):
    def upload(self, path: Path, title: str, description: str, tags: list[str],
               privacy: str, category_id: str = ..., made_for_kids: bool = ...,
               notify_subscribers: bool = ...,
               progress: Callable[[float], None] | None = ...,
               publish_at: str | None = ...) -> UploadResult: ...


def limit_reason_text(reason: str | None) -> str:
    """Why uploads are paused by a YouTube limit, in plain words."""
    if reason == "uploadLimitExceeded":
        return ("YouTube's daily upload limit for this channel is reached (verifying the "
                "channel's phone number in YouTube Studio raises it)")
    if reason == SHORTLARK_LIMIT:
        return ("this channel's uploads for today on Shortlark are used up (they start "
                "again after midnight UTC)")
    if reason == "quotaExceeded":
        return ("this Google project's uploads for today are used up (YouTube resets them at "
                "midnight Pacific Time)")
    return "a YouTube limit was reached"


def resume_paused_uploads(queue: UploadQueue, now: float) -> bool:
    """Lift a limit or sign-in pause so waiting clips are tried now. If YouTube still
    refuses, the next upload pauses again. Returns whether uploads were paused."""
    paused = bool(queue.get_state(KEY_LIMIT_UNTIL) or queue.get_state(KEY_AUTH_PAUSED))
    for key in (KEY_LIMIT_UNTIL, KEY_LIMIT_REASON, KEY_AUTH_PAUSED, KEY_AUTH_TOKEN_MTIME):
        queue.set_state(key, None)
    queue.make_due((LIMIT, AUTH), now)
    if paused:
        log.info("Uploads resumed; trying the waiting clips now.")
    return paused


def backoff_seconds(attempt: int) -> float:
    """attempt = 1 for the first retry."""
    return min(BACKOFF_CAP, BACKOFF_BASE * (2 ** max(0, attempt - 1)))


class UploadWorker:
    def __init__(
        self,
        queue: UploadQueue,
        client_factory: Callable[[], Uploader],
        cfg: YouTubeConfig,
        notifier: Notifier | None = None,
        token_path: Path | None = None,
        clock: Callable[[], float] = time.time,
        lock_path: Path | None = None,
    ):
        self.queue = queue
        self.client_factory = client_factory
        self.cfg = cfg
        self.notifier = notifier or Notifier(False)
        self.token_path = token_path
        self.clock = clock
        self.lock_path = lock_path or paths.uploader_lock()
        self._client: Any = None
        self.sleep: Callable[[float], None] = time.sleep  # fake in tests
        self.jitter: Callable[[], float] = random.random  # 0..1; fake in tests
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- pause state ----------------------------------------------------------
    def _token_mtime(self) -> str:
        try:
            return str(self.token_path.stat().st_mtime) if self.token_path else ""
        except OSError:
            return ""

    def paused_reason(self) -> str | None:
        now = self.clock()
        if self.queue.get_state(KEY_USER_PAUSED):
            return "you paused uploads (press Resume uploads)"
        if self.queue.get_state(KEY_AUTH_PAUSED):
            if self._token_mtime() and self._token_mtime() != self.queue.get_state(
                    KEY_AUTH_TOKEN_MTIME):
                log.info("YouTube login was renewed; resuming uploads.")
                self.queue.set_state(KEY_AUTH_PAUSED, None)
                self._client = None
            else:
                return "waiting for YouTube login (run: shortlark youtube-login)"
        until = self.queue.get_state(KEY_LIMIT_UNTIL)
        if until and float(until) > now:
            mins = (float(until) - now) / 60
            return f"upload limit reached, resuming in {mins:.0f} min"
        if until:
            self.queue.set_state(KEY_LIMIT_UNTIL, None)
            self.queue.set_state(KEY_LIMIT_REASON, None)
        return None

    # ---- one step -----------------------------------------------------------
    def process_one(self) -> str:
        """Try one job. Returns 'paused', 'idle', 'done', 'retry' or 'failed'."""
        if self.paused_reason():
            return "paused"
        job = self.queue.claim_next(self.clock())
        if job is None:
            return "idle"
        log.info("Uploading #%d '%s' (attempt %d of %d)", job.id, job.title,
                 job.attempts + 1, self.cfg.max_attempts)
        self._show_progress(job.id, 0.0)
        try:
            if self._client is None:
                self._client = self.client_factory()
            refusal = self._shortlark_says_wait()
            if refusal:
                self._clear_progress()
                return self._pause_for_shortlark(job, *refusal)
            res = self._client.upload(
                Path(job.clip_path), job.title, job.description, job.tags, job.privacy,
                category_id=self.cfg.category_id, made_for_kids=self.cfg.made_for_kids,
                notify_subscribers=self.cfg.notify_subscribers,
                progress=lambda done: self._show_progress(job.id, done),
                publish_at=job.publish_at)
        except Exception as exc:
            self._clear_progress()
            return self._handle_error(job, classify(exc))
        self._clear_progress()
        return self._handle_success(job, res)

    def _clear_progress(self) -> None:
        try:
            self.queue.set_state(KEY_UPLOAD_PROGRESS, None)
        except sqlite3.Error as exc:  # only a progress bar; never lose the upload for it
            log.warning("Could not clear the upload progress: %s", exc)

    def _record_done(self, job: Job, res: UploadResult) -> None:
        """YouTube has the video now. If this isn't saved, the next start would upload it
        again, so a busy database is retried before giving up."""
        for wait in (1.0, 5.0, 0.0):
            try:
                self.queue.mark_done(job.id, res.video_id, res.privacy)
                return
            except sqlite3.Error as exc:
                if not wait:
                    log.error("step=upload video_id=%s job=%d Uploaded, but Shortlark could "
                              "not save that: %s. If this clip uploads again, delete the "
                              "copy on YouTube.", res.video_id, job.id, exc)
                    raise
                log.warning("step=upload job=%d Could not save the upload yet (%s); "
                            "retrying in %.0f s", job.id, exc, wait)
                self.sleep(wait)

    def _show_progress(self, job_id: int, done: float) -> None:
        percent = max(0, min(100, int(done * 100)))
        self.queue.set_state(KEY_UPLOAD_PROGRESS,
                             json.dumps({"job_id": job_id, "percent": percent}))

    def _shortlark_says_wait(self) -> tuple[str, float] | None:
        """Ask shortlark.in before uploading, when this build can give it a token. Never
        stops an upload because of a problem on our side: any error means go ahead."""
        token_provider = getattr(self._client, "access_token", None)
        if not callable(token_provider):
            return None
        from stream_clipper import shortlark_service

        try:
            return shortlark_service.upload_check(token_provider())
        except Exception as exc:
            log.debug("step=upload_check Skipped: %s", exc)
            return None

    def _pause_for_shortlark(self, job: Job, message: str, wait: float) -> str:
        now = self.clock()
        until = now + wait
        self.queue.mark_retry(job.id, until, message, LIMIT, count_attempt=False)
        self.queue.set_state(KEY_LIMIT_UNTIL, str(until))
        self.queue.set_state(KEY_LIMIT_REASON, SHORTLARK_LIMIT)
        hours = wait / 3600
        log.warning("step=upload job=%d source=shortlark.in %s Pausing uploads for %.1f h.",
                    job.id, message, hours)
        self.notifier.notify("Uploads paused", f"{message} (about {hours:.0f} h)")
        return "retry"

    def _report_upload(self) -> None:
        """Count the upload on shortlark.in, in the background so it never delays the
        queue. Only builds whose client can give an access token report."""
        token_provider = getattr(self._client, "access_token", None)
        if not callable(token_provider):
            return
        from stream_clipper import shortlark_service

        threading.Thread(target=shortlark_service.report_upload, args=(token_provider,),
                         name="upload-report", daemon=True).start()

    def _handle_success(self, job: Job, res: UploadResult) -> str:
        self._record_done(job, res)
        self._report_upload()
        url = f"https://youtu.be/{res.video_id}"
        log.info("Uploaded #%d '%s' -> %s (%s)", job.id, job.title, url, res.privacy)
        note = ""
        expected = "private" if job.publish_at else job.privacy
        if job.publish_at:
            note = f" It goes public {job.publish_at.replace('T', ' ').rstrip('Z')} UTC."
        if res.privacy and res.privacy != expected:
            note = (f" YouTube set it to '{res.privacy}' instead of '{expected}'. "
                    "If it says 'locked as private', the API project needs an audit or "
                    "the channel needs attention in YouTube Studio.")
            log.warning("Privacy mismatch for #%d:%s", job.id, note)
        self.notifier.notify("Short uploaded", f"{job.title}\n{url}{note}")
        if self.cfg.delete_clip_after_upload:
            try:
                Path(job.clip_path).unlink()
                log.info("Deleted local clip %s (YouTube confirmed the upload)", job.clip_path)
            except OSError as exc:
                log.warning("Could not delete %s: %s", job.clip_path, exc)
        return "done"

    def _handle_error(self, job: Job, err: YouTubeError) -> str:
        now = self.clock()
        if err.kind == LIMIT:
            until = (next_pacific_midnight(now) if err.reason == "quotaExceeded"
                     else now + self.cfg.limit_pause_hours * 3600)
            self.queue.mark_retry(job.id, until, str(err), LIMIT, count_attempt=False)
            self.queue.set_state(KEY_LIMIT_UNTIL, str(until))
            self.queue.set_state(KEY_LIMIT_REASON, err.reason)
            hours = (until - now) / 3600
            log.warning("%s Pausing uploads for %.1f h.", err, hours)
            self.notifier.notify("Uploads paused", f"{err} (about {hours:.0f} h)")
            return "retry"
        if err.kind == AUTH:
            self.queue.mark_retry(job.id, now, str(err), AUTH, count_attempt=False)
            self.queue.set_state(KEY_AUTH_PAUSED, "1")
            self.queue.set_state(KEY_AUTH_TOKEN_MTIME, self._token_mtime())
            self._client = None
            log.error("Uploads paused: %s", err)
            self.notifier.notify("YouTube login needed", str(err))
            return "retry"
        if err.kind == TRANSIENT and job.attempts + 1 < self.cfg.max_attempts:
            delay = max(backoff_seconds(job.attempts + 1) * (1 + 0.2 * self.jitter()),
                        err.retry_after or 0.0)
            self.queue.mark_retry(job.id, now + delay, str(err), TRANSIENT)
            self._client = None
            log.warning("Upload #%d failed (%s); retry %d/%d in %.0f s", job.id, err,
                        job.attempts + 2, self.cfg.max_attempts, delay)
            return "retry"
        kind = err.kind if err.kind == PERMANENT else f"{err.kind} (gave up)"
        self.queue.mark_failed(job.id, str(err), kind)
        log.error("Upload #%d failed for good: %s", job.id, err)
        self.notifier.notify("Upload failed", f"{job.title}: {err}")
        return "failed"

    # ---- one uploader on the PC ----------------------------------------------------
    def _recover(self) -> None:
        """Only call while holding the uploader lock: then no other app is uploading, so a
        clip still marked 'uploading' was left by a crash or a closed app."""
        self.queue.set_state(KEY_UPLOAD_PROGRESS, None)
        n = self.queue.recover()
        if n:
            log.info("Recovered %d upload(s) interrupted last time.", n)

    def run_once(self) -> str:
        """Upload every clip that is due now, one at a time, then return: 'idle' when
        nothing is left, 'paused' if YouTube uploads are paused, or 'busy' if another app
        is uploading (it picks the clips up itself)."""
        try:
            with single_instance(self.lock_path):
                self._recover()
                while True:
                    result = self.process_one()
                    if result in ("idle", "paused"):
                        return result
        except AlreadyRunning:
            log.info("Another Shortlark app is uploading; it will upload the waiting clips.")
            return "busy"

    # ---- thread ---------------------------------------------------------------
    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="uploader", daemon=True)
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        told = False
        while not self._stop.is_set():
            try:
                with single_instance(self.lock_path):
                    self._recover()
                    self._work()
                return
            except AlreadyRunning:
                if not told:
                    log.info("Another Shortlark app is uploading; this one waits until it "
                             "closes.")
                    told = True
                self._wake.wait(OTHER_APP_CHECK_SECONDS)
                self._wake.clear()

    def _work(self) -> None:
        last_pause_msg = None
        while not self._stop.is_set():
            try:
                result = self.process_one()
            except Exception as exc:  # pragma: no cover - defensive
                log.error("Uploader error: %s", exc)
                result = "idle"
            if result == "paused":
                msg = self.paused_reason()
                if msg != last_pause_msg:
                    log.info("Uploads paused: %s", msg)
                    last_pause_msg = msg
                wait = 30.0
            elif result in ("done", "retry", "failed"):
                last_pause_msg = None
                continue
            else:
                due = self.queue.next_due_at()
                wait = 30.0 if due is None else max(1.0, min(30.0, due - self.clock()))
            self._wake.wait(wait)
            self._wake.clear()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
