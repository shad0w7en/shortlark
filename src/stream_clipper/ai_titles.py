"""AI drafts of a Short's title and description, written while the clip waits for review.

The draft is only a suggestion: it fills the review form, and nothing goes to YouTube until
the user approves the Short. How it's written:
1. FFmpeg takes the clip's sound from the file on this PC (mono, 16 kHz, Opus, at most
   180 seconds, about 0.5 MB). No YouTube data is used: no captions, no downloads.
2. The sound goes to shortlark.in, which asks Google's Gemini for a title and description
   and keeps neither the sound nor the text. The request carries the user's short-lived
   YouTube access token, so the server can apply the daily limit per channel.
"""

from __future__ import annotations

import base64
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stream_clipper import shortlark_service as service
from stream_clipper.ffmpeg import FfmpegError, run
from stream_clipper.log import get_logger
from stream_clipper.queue_db import (
    DRAFT_FAILED,
    DRAFT_READY,
    DRAFT_WAITING,
    DRAFT_WRITING,
    UploadQueue,
)

log = get_logger("ai_titles")

MAX_AUDIO_SECONDS = 180
MAX_AUDIO_BASE64 = 2_000_000      # what shortlark.in accepts
AUDIO_MIME = "audio/ogg"
AI_RETRIES = 4
TITLE_MAX = 100
DESCRIPTION_MAX_BYTES = 5000


class AIError(Exception):
    """The draft couldn't be written this time."""


class LimitedError(AIError):
    """A daily or rate limit. Not the clip's fault; try again later."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class AIConfigError(AIError):
    """The sign-in is missing or refused; no draft can be written until it's fixed."""


@dataclass(frozen=True)
class Draft:
    title: str
    description: str
    remaining_today: int | None = None


def extract_audio(ffmpeg: Path, clip: Path, workdir: Path,
                  max_seconds: int = MAX_AUDIO_SECONDS) -> bytes:
    """The clip's sound as small Ogg Opus bytes. Raises AIError when there is none."""
    out = workdir / "draft-audio.ogg"
    try:
        run([str(ffmpeg), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
             "-i", str(clip), "-t", str(max_seconds), "-map", "0:a:0", "-vn",
             "-ac", "1", "-ar", "16000", "-c:a", "libopus", "-b:a", "24k", str(out)],
            timeout=300)
    except FfmpegError as exc:
        raise AIError(f"Couldn't read the clip's sound: {exc}") from None
    data = out.read_bytes() if out.is_file() else b""
    if not data:
        raise AIError("The clip has no sound to write a title from.")
    return data


def clean_draft(title: str, description: str) -> tuple[str, str]:
    """Keep the AI's text inside what YouTube accepts."""
    title = re.sub(r"\s+", " ", re.sub(r"[<>]", "", title)).strip()
    if len(title) > TITLE_MAX:
        title = title[:TITLE_MAX].rsplit(" ", 1)[0].strip() or title[:TITLE_MAX].strip()
    description = re.sub(r"[<>]", "", description).strip()
    data = description.encode("utf-8")
    if len(data) > DESCRIPTION_MAX_BYTES:
        description = data[:DESCRIPTION_MAX_BYTES].decode("utf-8", errors="ignore")
    return title, description


def write_draft(audio: bytes, token_provider: Callable[[], str],
                sleep: Callable[[float], None] = time.sleep) -> Draft:
    """Ask shortlark.in for a title and description of this sound."""
    data = base64.b64encode(audio).decode("ascii")
    if len(data) > MAX_AUDIO_BASE64:
        raise AIError("The clip's sound is too long for an AI title.")
    body = {"audio": {"data": data, "mimeType": AUDIO_MIME}}
    for attempt in range(AI_RETRIES):
        try:
            token = token_provider()
        except Exception as exc:
            raise AIConfigError(f"Shortlark couldn't use your YouTube sign-in: {exc}") from None
        try:
            response = service.post("/api/v1/ai/metadata", token, body, timeout=60)
        except service.ServiceUnreachable as exc:
            if attempt == AI_RETRIES - 1:
                raise AIError(f"Could not reach Shortlark ({exc}).") from None
            sleep(min(60.0, 2.0 ** (attempt + 1)))
            continue
        if response.status == 200:
            title, description = response.body.get("title"), response.body.get("description")
            if not isinstance(title, str) or not isinstance(description, str):
                raise AIError("Shortlark's answer had no title and description.")
            title, description = clean_draft(title, description)
            if not title or not description:
                raise AIError("Shortlark's answer had no title and description.")
            remaining = response.body.get("remainingToday")
            return Draft(title, description, remaining if isinstance(remaining, int) else None)
        message = response.error_message or f"HTTP {response.status}"
        if response.status in {401, 403}:
            raise AIConfigError(
                f"Shortlark couldn't confirm your YouTube sign-in for AI titles: {message} "
                "Sign in to YouTube again in Settings.")
        if response.status == 400:
            raise AIError(f"Shortlark couldn't use this clip's sound: {message}")
        if response.error_code == "quota_exceeded" or (response.retry_after or 0) > 300:
            raise LimitedError(message, retry_after=response.retry_after or 3600)
        if response.status in {408, 429, 500, 502, 503, 504} and attempt < AI_RETRIES - 1:
            wait = response.retry_after
            sleep(wait if wait is not None else min(60.0, 2.0 ** (attempt + 1)))
            continue
        if response.status == 429:
            raise LimitedError(message, retry_after=response.retry_after or 60)
        raise AIError(f"Shortlark couldn't write a title: {message}")
    raise AIError("Shortlark's AI titles failed after retries.")


class DraftWriter:
    """Writes AI drafts for clips in review, one at a time, in a background thread.
    A draft that fails leaves the template title; the user can ask again from Review."""

    def __init__(self, queue: UploadQueue, ffmpeg: Path,
                 token_provider_factory: Callable[[], Callable[[], str]],
                 notify: Callable[[str, str], Any] | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.queue = queue
        self.ffmpeg = ffmpeg
        self.token_provider_factory = token_provider_factory
        self.notify = notify
        self.sleep = sleep
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._quiet: set[int] = set()       # asked for in bulk: no toast for each one
        self.limited: str | None = None     # the last draft hit the daily AI limit

    def request(self, job_id: int) -> bool:
        """Ask for a (new) draft of this clip. Only while it is in review."""
        ok = self.queue.set_draft(job_id, DRAFT_WAITING)
        if ok:
            self._wake.set()
        return ok

    def request_all(self) -> list[int]:
        """Ask for drafts of every Short in review without an AI title. One at a time,
        with no toast for each; it stops when the day's AI titles are used."""
        ids = self.queue.request_all_drafts()
        self._quiet.update(ids)
        if ids:
            self._wake.set()
        return ids

    def write_one(self, job_id: int, clip_path: str) -> str:
        """Write one draft now. Returns the new draft status."""
        self.limited = None
        if not self.queue.set_draft(job_id, DRAFT_WRITING):
            return ""                                   # approved or discarded meanwhile
        log.info("step=ai_draft job=%d Writing an AI title from the clip's sound.", job_id)
        workdir = Path(tempfile.mkdtemp(prefix="shortlark-draft-"))
        try:
            audio = extract_audio(self.ffmpeg, Path(clip_path), workdir)
            draft = write_draft(audio, self.token_provider_factory(), sleep=self.sleep)
        except LimitedError as exc:
            self.limited = f"{exc} You can ask again later."
            self.queue.set_draft(job_id, DRAFT_FAILED, self.limited)
            log.warning("step=ai_draft job=%d Limit reached: %s", job_id, exc)
            return DRAFT_FAILED
        except Exception as exc:
            self.queue.set_draft(job_id, DRAFT_FAILED, str(exc))
            log.warning("step=ai_draft job=%d No AI title: %s", job_id, exc)
            return DRAFT_FAILED
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        self.queue.set_draft(job_id, DRAFT_READY, None, draft.title, draft.description)
        log.info("step=ai_draft job=%d AI title ready for review: %r", job_id, draft.title)
        return DRAFT_READY

    def run_pending(self) -> int:
        done = 0
        while not self._stop.is_set():
            waiting = self.queue.drafts_waiting()
            if not waiting:
                return done
            job = waiting[0]
            status = self.write_one(job.id, job.clip_path)
            if self.limited:
                # The rest would fail the same way: don't ask shortlark.in for each one.
                for rest in waiting[1:]:
                    self.queue.set_draft(rest.id, DRAFT_FAILED, self.limited)
                    self._quiet.discard(rest.id)
                self._quiet.discard(job.id)
                return done + 1
            quiet = job.id in self._quiet
            self._quiet.discard(job.id)
            if status == DRAFT_READY and self.notify and not quiet:
                self.notify("Short ready for review",
                            f"{self.queue.get(job.id).title}\nCheck it in Shortlark, then "
                            "approve it to upload.")
            done += 1
        return done

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="ai-drafts", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_pending()
            except Exception as exc:  # pragma: no cover - defensive
                log.error("AI draft writer error: %s", exc)
            self._wake.wait(30)
            self._wake.clear()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
