"""Persistent queue and event history for Shorts scheduling.

Job statuses:
  queued         new Short, never tried
  ready          title/description generated, waiting to be scheduled
  retry          a counted attempt failed; tried again after its backoff
  waiting        not counted: captions not ready yet, or a rate/quota limit
  scheduled      private with a future publish time on YouTube
  manual_review  needs the user (attempts used up, permanent error, captions missing)
  skipped        the user chose to leave this video alone
"""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from stream_clipper.log import get_logger

log = get_logger("shorts_queue")

SCHEMA = """
CREATE TABLE IF NOT EXISTS shorts_jobs (
    video_id TEXT PRIMARY KEY,
    published_at TEXT NOT NULL,
    status TEXT NOT NULL,
    empty_attempts INTEGER NOT NULL DEFAULT 0,
    retry_attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    transcript_source TEXT,
    transcript_language TEXT,
    title TEXT,
    description TEXT,
    publish_at TEXT,
    last_error TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_shorts_jobs_due
    ON shorts_jobs(status, next_attempt_at, published_at);
CREATE TABLE IF NOT EXISTS shorts_job_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id TEXT NOT NULL,
    occurred_at REAL NOT NULL,
    event TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_shorts_job_events_video
    ON shorts_job_events(video_id, id);
CREATE TABLE IF NOT EXISTS shorts_scheduler_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""
SCHEMA_VERSION = 1

QUEUED, READY, RETRY, WAITING = "queued", "ready", "retry", "waiting"
SCHEDULED, MANUAL_REVIEW, SKIPPED = "scheduled", "manual_review", "skipped"
DUE_STATUSES = (QUEUED, READY, RETRY, WAITING)
RETRYABLE_BY_USER = (RETRY, WAITING, MANUAL_REVIEW, SKIPPED)

YTDLP_FAILURES_KEY = "yt_dlp_consecutive_failures"
YTDLP_NEXT_ALLOWED_KEY = "yt_dlp_next_allowed_at"
YTDLP_COOLDOWN_REASON_KEY = "yt_dlp_cooldown_reason"


class ShortsSchedulerQueue:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            self._migrate()
            self._db.commit()

    def _migrate(self) -> None:
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            columns = {row["name"] for row in self._db.execute("PRAGMA table_info(shorts_jobs)")}
            for name, ddl in (
                ("transcript", "TEXT"),
                ("video_title", "TEXT"),
                ("manual_retry", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in columns:
                    self._db.execute(f"ALTER TABLE shorts_jobs ADD COLUMN {name} {ddl}")
            # Version 0 counted rate limits and quota errors as attempts; start those fresh.
            self._db.execute(
                "UPDATE shorts_jobs SET retry_attempts=0 WHERE status=?", (RETRY,),
            )
            self._db.execute(
                "UPDATE shorts_jobs SET status=? WHERE status='failed'", (MANUAL_REVIEW,),
            )
            self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def __enter__(self) -> ShortsSchedulerQueue:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ------------------------------------------------------------------ jobs
    def discover(self, videos: list[dict[str, Any]], now: float | None = None) -> int:
        timestamp = time.time() if now is None else now
        added = 0
        with self._lock, self._db:
            for video in videos:
                video_id = video["id"]
                snippet = video["snippet"]
                title = snippet.get("title")
                cursor = self._db.execute(
                    "INSERT OR IGNORE INTO shorts_jobs "
                    "(video_id, published_at, status, video_title, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (video_id, snippet["publishedAt"], QUEUED, title, timestamp, timestamp),
                )
                if cursor.rowcount:
                    added += 1
                    self._event_locked(
                        video_id, timestamp, "discovered", "Eligible unlisted Short.",
                    )
                elif title:
                    self._db.execute(
                        "UPDATE shorts_jobs SET video_title=? WHERE video_id=?",
                        (title, video_id),
                    )
        return added

    def due_jobs(
        self,
        video_ids: set[str],
        limit: int,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        """Due jobs in run order: new Shorts (oldest first), prepared jobs, manual
        retries, then automatic retries and waits."""
        if not video_ids:
            return []
        timestamp = time.time() if now is None else now
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM shorts_jobs "
                "WHERE status IN (?, ?, ?, ?) AND next_attempt_at <= ? "
                "ORDER BY CASE WHEN status=? THEN 0 WHEN status=? THEN 1 "
                "WHEN manual_retry=1 THEN 2 ELSE 3 END, published_at, created_at",
                (*DUE_STATUSES, timestamp, QUEUED, READY),
            ).fetchall()
        due = [dict(row) for row in rows if row["video_id"] in video_ids]
        return due[:limit] if limit else due

    def get_job(self, video_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM shorts_jobs WHERE video_id=?", (video_id,),
            ).fetchone()
        return None if row is None else dict(row)

    def save_transcript(
        self,
        video_id: str,
        transcript: str,
        source: str,
        language: str,
        now: float | None = None,
    ) -> None:
        timestamp = time.time() if now is None else now
        with self._lock, self._db:
            self._db.execute(
                "UPDATE shorts_jobs SET transcript=?, transcript_source=?, "
                "transcript_language=?, updated_at=? WHERE video_id=?",
                (transcript, source, language, timestamp, video_id),
            )
            self._event_locked(
                video_id, timestamp, "transcript_saved",
                f"source={source}; language={language}; characters={len(transcript)}",
            )

    def mark_retry(
        self,
        video_id: str,
        next_attempt_at: float,
        error: str,
        retry_attempts: int,
        empty_attempts: int,
        event: str,
        now: float | None = None,
        status: str = RETRY,
    ) -> None:
        """Defer a job. RETRY is a counted failure and ends a manual retry; WAITING is
        not counted and keeps a manual retry's place in the queue."""
        timestamp = time.time() if now is None else now
        details = f"{error}; next attempt at {next_attempt_at:.0f} (epoch seconds)"
        manual = "manual_retry" if status == WAITING else "0"
        with self._lock, self._db:
            self._db.execute(
                f"UPDATE shorts_jobs SET status=?, retry_attempts=?, empty_attempts=?, "
                f"next_attempt_at=?, last_error=?, manual_retry={manual}, updated_at=? "
                "WHERE video_id=?",
                (status, retry_attempts, empty_attempts, next_attempt_at, error, timestamp,
                 video_id),
            )
            self._event_locked(video_id, timestamp, event, details)

    def mark_manual_review(
        self,
        video_id: str,
        error: str,
        now: float | None = None,
        retry_attempts: int | None = None,
        empty_attempts: int | None = None,
    ) -> None:
        timestamp = time.time() if now is None else now
        with self._lock, self._db:
            self._db.execute(
                "UPDATE shorts_jobs SET status=?, last_error=?, next_attempt_at=0, "
                "manual_retry=0, retry_attempts=COALESCE(?, retry_attempts), "
                "empty_attempts=COALESCE(?, empty_attempts), updated_at=? WHERE video_id=?",
                (MANUAL_REVIEW, error, retry_attempts, empty_attempts, timestamp, video_id),
            )
            self._event_locked(video_id, timestamp, "manual_review", error)

    def mark_ready(
        self,
        video_id: str,
        title: str,
        description: str,
        transcript_source: str,
        transcript_language: str,
        now: float | None = None,
    ) -> None:
        timestamp = time.time() if now is None else now
        with self._lock, self._db:
            self._db.execute(
                "UPDATE shorts_jobs SET status=?, transcript_source=?, "
                "transcript_language=?, title=?, description=?, next_attempt_at=0, "
                "last_error=NULL, manual_retry=0, updated_at=? WHERE video_id=?",
                (READY, transcript_source, transcript_language, title, description,
                 timestamp, video_id),
            )
            self._event_locked(
                video_id, timestamp, "metadata_ready",
                f"Transcript source={transcript_source}, language={transcript_language}; "
                f"title={title!r}",
            )

    def mark_scheduled(
        self,
        video_id: str,
        publish_at: str,
        now: float | None = None,
    ) -> None:
        timestamp = time.time() if now is None else now
        with self._lock, self._db:
            self._db.execute(
                "UPDATE shorts_jobs SET status=?, publish_at=?, next_attempt_at=0, "
                "last_error=NULL, manual_retry=0, updated_at=? WHERE video_id=?",
                (SCHEDULED, publish_at, timestamp, video_id),
            )
            self._event_locked(video_id, timestamp, "scheduled", f"Publish at {publish_at}.")

    def remember_scheduled(self, items: list[dict[str, Any]], now: float | None = None) -> int:
        """Record Shorts that YouTube says are scheduled. Adds missing ones and corrects
        jobs whose status or time differs from YouTube. Returns how many changed."""
        timestamp = time.time() if now is None else now
        changed = 0
        with self._lock, self._db:
            for item in items:
                video_id, publish_at = item["video_id"], item["publish_at"]
                row = self._db.execute(
                    "SELECT status, publish_at FROM shorts_jobs WHERE video_id=?",
                    (video_id,)).fetchone()
                if row is None:
                    self._db.execute(
                        "INSERT INTO shorts_jobs (video_id, published_at, status, video_title, "
                        "publish_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (video_id, item.get("uploaded_at") or publish_at, SCHEDULED,
                         item.get("title"), publish_at, timestamp, timestamp))
                elif row["status"] == SCHEDULED and row["publish_at"] == publish_at:
                    continue
                else:
                    self._db.execute(
                        "UPDATE shorts_jobs SET status=?, publish_at=?, next_attempt_at=0, "
                        "manual_retry=0, updated_at=? WHERE video_id=?",
                        (SCHEDULED, publish_at, timestamp, video_id))
                changed += 1
                self._event_locked(video_id, timestamp, "seen_scheduled",
                                   f"YouTube shows it scheduled for {publish_at}.")
        return changed

    def mark_schedule_failure(self, video_id: str, error: str, now: float | None = None) -> None:
        """Keep the generated text and the job's place; used for quota/rate limits."""
        timestamp = time.time() if now is None else now
        with self._lock, self._db:
            self._db.execute(
                "UPDATE shorts_jobs SET status=?, last_error=?, updated_at=? "
                "WHERE video_id=?",
                (READY, error, timestamp, video_id),
            )
            self._event_locked(video_id, timestamp, "schedule_failed", error)

    # ------------------------------------------------------------ user actions
    def request_manual_retry(
        self, video_ids: list[str] | None = None, now: float | None = None,
    ) -> list[str]:
        """Retry the given jobs (or every waiting/failed job) without waiting for backoff
        or the attempt limit. Returns the video IDs that were queued."""
        timestamp = time.time() if now is None else now
        marks = ",".join("?" * len(RETRYABLE_BY_USER))
        with self._lock, self._db:
            if video_ids is None:
                rows = self._db.execute(
                    f"SELECT video_id FROM shorts_jobs WHERE status IN ({marks}) "
                    "ORDER BY published_at, video_id", RETRYABLE_BY_USER,
                ).fetchall()
                video_ids = [row["video_id"] for row in rows]
            queued: list[str] = []
            for video_id in video_ids:
                cursor = self._db.execute(
                    f"UPDATE shorts_jobs SET status=?, manual_retry=1, next_attempt_at=0, "
                    f"updated_at=? WHERE video_id=? AND status IN ({marks})",
                    (RETRY, timestamp, video_id, *RETRYABLE_BY_USER),
                )
                if cursor.rowcount:
                    queued.append(video_id)
                    self._event_locked(
                        video_id, timestamp, "manual_retry_requested",
                        "Queued behind new Shorts; backoff and attempt limit skipped.",
                    )
        return queued

    def skip(self, video_id: str, now: float | None = None) -> bool:
        timestamp = time.time() if now is None else now
        with self._lock, self._db:
            cursor = self._db.execute(
                "UPDATE shorts_jobs SET status=?, manual_retry=0, next_attempt_at=0, "
                "updated_at=? WHERE video_id=? AND status<>?",
                (SKIPPED, timestamp, video_id, SCHEDULED),
            )
            if cursor.rowcount:
                self._event_locked(video_id, timestamp, "skipped", "Skipped by the user.")
        return bool(cursor.rowcount)

    def remove(self, video_id: str) -> bool:
        """Forget a job and its history. If the video is still an eligible unlisted
        Short, the next run finds it again as new."""
        with self._lock, self._db:
            cursor = self._db.execute("DELETE FROM shorts_jobs WHERE video_id=?", (video_id,))
            self._db.execute("DELETE FROM shorts_job_events WHERE video_id=?", (video_id,))
        if cursor.rowcount:
            log.info("video=%s event=removed Job and history deleted by the user.", video_id)
        return bool(cursor.rowcount)

    # ---------------------------------------------------------------- history
    def event(self, video_id: str, name: str, details: str = "", now: float | None = None) -> None:
        timestamp = time.time() if now is None else now
        with self._lock, self._db:
            self._event_locked(video_id, timestamp, name, details)

    def _event_locked(self, video_id: str, timestamp: float, name: str, details: str) -> None:
        self._db.execute(
            "INSERT INTO shorts_job_events (video_id, occurred_at, event, details) "
            "VALUES (?, ?, ?, ?)",
            (video_id, timestamp, name, details[:1000]),
        )
        log.info("video=%s event=%s %s", video_id, name, details[:500])

    def events(self, video_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            if video_id:
                rows = self._db.execute(
                    "SELECT * FROM shorts_job_events WHERE video_id=? "
                    "ORDER BY id DESC LIMIT ?", (video_id, limit),
                ).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT * FROM shorts_job_events ORDER BY id DESC LIMIT ?", (limit,),
                ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def jobs(self, limit: int = 100, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._db.execute(
                    "SELECT * FROM shorts_jobs WHERE status=? "
                    "ORDER BY published_at, video_id LIMIT ?", (status, limit),
                ).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT * FROM shorts_jobs ORDER BY published_at, video_id LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(row) for row in rows]

    def scheduled_publish_times(self) -> list[str]:
        with self._lock:
            rows = self._db.execute(
                "SELECT publish_at FROM shorts_jobs WHERE status=? AND publish_at IS NOT NULL",
                (SCHEDULED,),
            ).fetchall()
        return [row["publish_at"] for row in rows]

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT status, COUNT(*) AS count FROM shorts_jobs GROUP BY status",
            ).fetchall()
        return {row["status"]: int(row["count"]) for row in rows}

    # ------------------------------------------------------------------ state
    def get_state(self, key: str) -> str | None:
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM shorts_scheduler_state WHERE key=?", (key,),
            ).fetchone()
        return None if row is None else str(row["value"])

    def set_state(self, key: str, value: str | None) -> None:
        with self._lock, self._db:
            if value is None:
                self._db.execute("DELETE FROM shorts_scheduler_state WHERE key=?", (key,))
            else:
                self._db.execute(
                    "INSERT OR REPLACE INTO shorts_scheduler_state (key, value) VALUES (?, ?)",
                    (key, value),
                )

    def reserve_ytdlp_slot(
        self,
        now: float,
        interval_seconds: int,
        maximum_wait_seconds: int,
    ) -> tuple[float | None, float]:
        """Reserve the next yt-dlp request time, keeping `interval_seconds` between
        requests across runs. Returns (None, wait) when the wait is too long."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute(
                    "SELECT value FROM shorts_scheduler_state WHERE key=?",
                    (YTDLP_NEXT_ALLOWED_KEY,),
                ).fetchone()
                next_allowed = float(row["value"]) if row else now
                wait = max(0.0, next_allowed - now)
                if wait > maximum_wait_seconds:
                    self._db.rollback()
                    return None, wait
                slot = now + wait
                self._db.execute(
                    "INSERT OR REPLACE INTO shorts_scheduler_state (key, value) "
                    "VALUES (?, ?)",
                    (YTDLP_NEXT_ALLOWED_KEY, str(slot + interval_seconds)),
                )
                self._db.commit()
                return slot, wait
            except Exception:
                self._db.rollback()
                raise

    def ytdlp_next_allowed(self) -> float:
        value = self.get_state(YTDLP_NEXT_ALLOWED_KEY)
        try:
            return float(value) if value is not None else 0.0
        except ValueError:
            return 0.0

    def note_ytdlp_success(self) -> None:
        self.set_state(YTDLP_FAILURES_KEY, "0")
        self.set_state(YTDLP_COOLDOWN_REASON_KEY, None)

    def note_ytdlp_failure(
        self,
        now: float,
        maximum_backoff_seconds: int,
        base_seconds: int = 20,
        reason: str = "",
    ) -> tuple[int, float]:
        """Record a yt-dlp block; the cooldown doubles from `base_seconds` per
        consecutive failure up to `maximum_backoff_seconds`."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute(
                    "SELECT value FROM shorts_scheduler_state WHERE key=?",
                    (YTDLP_FAILURES_KEY,),
                ).fetchone()
                failures = (int(row["value"]) if row else 0) + 1
                exponent = min(failures - 1, 16)
                delay = min(base_seconds * 2**exponent, maximum_backoff_seconds)
                current = self._db.execute(
                    "SELECT value FROM shorts_scheduler_state WHERE key=?",
                    (YTDLP_NEXT_ALLOWED_KEY,),
                ).fetchone()
                next_allowed = max(
                    float(current["value"]) if current else 0,
                    now + delay,
                )
                for key, value in (
                    (YTDLP_FAILURES_KEY, str(failures)),
                    (YTDLP_NEXT_ALLOWED_KEY, str(next_allowed)),
                    (YTDLP_COOLDOWN_REASON_KEY, reason),
                ):
                    self._db.execute(
                        "INSERT OR REPLACE INTO shorts_scheduler_state (key, value) "
                        "VALUES (?, ?)", (key, value),
                    )
                self._db.commit()
                return failures, next_allowed
            except Exception:
                self._db.rollback()
                raise
