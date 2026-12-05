"""Persistent queue and event history for Shorts scheduling."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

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

YTDLP_FAILURES_KEY = "yt_dlp_consecutive_failures"
YTDLP_NEXT_ALLOWED_KEY = "yt_dlp_next_allowed_at"


class ShortsSchedulerQueue:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), timeout=30, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            self._db.commit()

    def __enter__(self) -> ShortsSchedulerQueue:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def discover(self, videos: list[dict[str, Any]], now: float | None = None) -> int:
        timestamp = time.time() if now is None else now
        added = 0
        with self._lock, self._db:
            for video in videos:
                video_id = video["id"]
                published_at = video["snippet"]["publishedAt"]
                cursor = self._db.execute(
                    "INSERT OR IGNORE INTO shorts_jobs "
                    "(video_id, published_at, status, created_at, updated_at) "
                    "VALUES (?, ?, 'queued', ?, ?)",
                    (video_id, published_at, timestamp, timestamp),
                )
                if cursor.rowcount:
                    added += 1
                    self._event_locked(
                        video_id, timestamp, "discovered", "Eligible unlisted Short.",
                    )
        return added

    def due_jobs(
        self,
        video_ids: set[str],
        limit: int,
        now: float | None = None,
    ) -> list[dict[str, Any]]:
        if not video_ids:
            return []
        timestamp = time.time() if now is None else now
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM shorts_jobs "
                "WHERE status IN ('queued', 'retry', 'ready') AND next_attempt_at <= ? "
                "ORDER BY CASE status WHEN 'queued' THEN 0 WHEN 'ready' THEN 1 ELSE 2 END, "
                "published_at, created_at",
                (timestamp,),
            ).fetchall()
        due = [dict(row) for row in rows if row["video_id"] in video_ids]
        return due[:limit] if limit else due

    def get_job(self, video_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM shorts_jobs WHERE video_id=?", (video_id,),
            ).fetchone()
        return None if row is None else dict(row)

    def mark_retry(
        self,
        video_id: str,
        next_attempt_at: float,
        error: str,
        retry_attempts: int,
        empty_attempts: int,
        event: str,
        now: float | None = None,
    ) -> None:
        timestamp = time.time() if now is None else now
        details = f"{error}; retry at {next_attempt_at:.3f} UTC"
        with self._lock, self._db:
            self._db.execute(
                "UPDATE shorts_jobs SET status='retry', retry_attempts=?, empty_attempts=?, "
                "next_attempt_at=?, last_error=?, updated_at=? WHERE video_id=?",
                (retry_attempts, empty_attempts, next_attempt_at, error, timestamp, video_id),
            )
            self._event_locked(video_id, timestamp, event, details)

    def mark_manual_review(
        self,
        video_id: str,
        empty_attempts: int,
        error: str,
        now: float | None = None,
    ) -> None:
        timestamp = time.time() if now is None else now
        with self._lock, self._db:
            self._db.execute(
                "UPDATE shorts_jobs SET status='manual_review', empty_attempts=?, "
                "last_error=?, next_attempt_at=0, updated_at=? WHERE video_id=?",
                (empty_attempts, error, timestamp, video_id),
            )
            self._event_locked(
                video_id, timestamp, "manual_review",
                f"No captions after {empty_attempts} complete attempts: {error}",
            )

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
                "UPDATE shorts_jobs SET status='ready', transcript_source=?, "
                "transcript_language=?, title=?, description=?, next_attempt_at=0, "
                "last_error=NULL, updated_at=? WHERE video_id=?",
                (transcript_source, transcript_language, title, description, timestamp, video_id),
            )
            self._event_locked(
                video_id, timestamp, "metadata_ready",
                f"Transcript source={transcript_source}, language={transcript_language}.",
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
                "UPDATE shorts_jobs SET status='scheduled', publish_at=?, next_attempt_at=0, "
                "last_error=NULL, updated_at=? WHERE video_id=?",
                (publish_at, timestamp, video_id),
            )
            self._event_locked(video_id, timestamp, "scheduled", f"Publish at {publish_at}.")

    def mark_schedule_failure(self, video_id: str, error: str, now: float | None = None) -> None:
        timestamp = time.time() if now is None else now
        with self._lock, self._db:
            self._db.execute(
                "UPDATE shorts_jobs SET status='ready', last_error=?, updated_at=? "
                "WHERE video_id=?",
                (error, timestamp, video_id),
            )
            self._event_locked(video_id, timestamp, "schedule_failed", error)

    def mark_failed(self, video_id: str, error: str, now: float | None = None) -> None:
        timestamp = time.time() if now is None else now
        with self._lock, self._db:
            self._db.execute(
                "UPDATE shorts_jobs SET status='failed', last_error=?, next_attempt_at=0, "
                "updated_at=? WHERE video_id=?",
                (error, timestamp, video_id),
            )
            self._event_locked(video_id, timestamp, "failed", error)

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

    def jobs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM shorts_jobs ORDER BY published_at, video_id LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT status, COUNT(*) AS count FROM shorts_jobs GROUP BY status",
            ).fetchall()
        return {row["status"]: int(row["count"]) for row in rows}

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

    def note_ytdlp_success(self) -> None:
        self.set_state(YTDLP_FAILURES_KEY, "0")

    def note_ytdlp_failure(self, now: float, maximum_backoff_seconds: int) -> tuple[int, float]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute(
                    "SELECT value FROM shorts_scheduler_state WHERE key=?",
                    (YTDLP_FAILURES_KEY,),
                ).fetchone()
                failures = (int(row["value"]) if row else 0) + 1
                exponent = min(failures - 1, 16)
                delay = min(20 * 2**exponent, maximum_backoff_seconds)
                current = self._db.execute(
                    "SELECT value FROM shorts_scheduler_state WHERE key=?",
                    (YTDLP_NEXT_ALLOWED_KEY,),
                ).fetchone()
                next_allowed = max(
                    float(current["value"]) if current else 0,
                    now + delay,
                )
                self._db.execute(
                    "INSERT OR REPLACE INTO shorts_scheduler_state (key, value) VALUES (?, ?)",
                    (YTDLP_FAILURES_KEY, str(failures)),
                )
                self._db.execute(
                    "INSERT OR REPLACE INTO shorts_scheduler_state (key, value) VALUES (?, ?)",
                    (YTDLP_NEXT_ALLOWED_KEY, str(next_allowed)),
                )
                self._db.commit()
                return failures, next_allowed
            except Exception:
                self._db.rollback()
                raise
