"""Persistent upload queue in SQLite, so nothing is lost on a crash or reboot."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass, fields
from pathlib import Path

PENDING, UPLOADING, DONE, FAILED = "pending", "uploading", "done", "failed"
# Written by Shortlark 1.6+ when it shares this database (same app folder): a clip held for
# the user's approval, and one the user discarded. 1.4 never uploads either by itself.
REVIEW, DISCARDED = "review", "discarded"
# Live progress in the state table, so the window sees what the tray app is doing.
KEY_MAKING = "clipper.making"            # {"name": replay file, "since": time}
KEY_UPLOAD_PROGRESS = "upload.progress"  # {"job_id": id, "percent": 0-100}

SCHEMA = """
CREATE TABLE IF NOT EXISTS uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL DEFAULT 'youtube',
    clip_path TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    privacy TEXT NOT NULL DEFAULT 'private',
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    last_error TEXT,
    error_kind TEXT,
    video_id TEXT,
    final_privacy TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_uploads_status ON uploads(status, next_attempt_at);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT);
"""


@dataclass
class Job:
    id: int
    platform: str
    clip_path: str
    title: str
    description: str
    tags: list[str]
    privacy: str
    status: str
    attempts: int
    next_attempt_at: float
    last_error: str | None
    error_kind: str | None
    video_id: str | None
    final_privacy: str | None
    created_at: float
    updated_at: float


JOB_FIELDS = {f.name for f in fields(Job)}


class UploadQueue:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---- jobs ---------------------------------------------------------------
    def add(self, clip_path: str | Path, title: str, description: str = "",
            tags: list[str] | None = None, privacy: str = "private",
            platform: str = "youtube") -> int:
        now = time.time()
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO uploads (platform, clip_path, title, description, tags, privacy,"
                " status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (platform, str(clip_path), title, description, json.dumps(tags or []), privacy,
                 PENDING, now, now),
            )
            self._db.commit()
            return int(cur.lastrowid)

    def _row(self, r: sqlite3.Row) -> Job:
        # Newer versions add columns (1.6: publish_at, draft_status, ...); ignore them.
        d = {k: v for k, v in dict(r).items() if k in JOB_FIELDS}
        d["tags"] = json.loads(d["tags"] or "[]")
        return Job(**d)

    def get(self, job_id: int) -> Job | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM uploads WHERE id=?", (job_id,)).fetchone()
        return self._row(r) if r else None

    def list(self, status: str | None = None) -> list[Job]:
        with self._lock:
            if status:
                rows = self._db.execute(
                    "SELECT * FROM uploads WHERE status=? ORDER BY id", (status,)).fetchall()
            else:
                rows = self._db.execute("SELECT * FROM uploads ORDER BY id").fetchall()
        return [self._row(r) for r in rows]

    def recent(self, limit: int = 8) -> list[Job]:
        """Newest jobs first."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM uploads ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._row(r) for r in rows]

    def title_for(self, video_id: str) -> str | None:
        """The title a clip was uploaded with, by its YouTube video ID."""
        with self._lock:
            row = self._db.execute("SELECT title FROM uploads WHERE video_id=? "
                                   "ORDER BY id DESC LIMIT 1", (video_id,)).fetchone()
        return row["title"] if row else None

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT status, COUNT(*) AS n FROM uploads GROUP BY status").fetchall()
        out = {PENDING: 0, UPLOADING: 0, DONE: 0, FAILED: 0, REVIEW: 0, DISCARDED: 0}
        out.update({r["status"]: r["n"] for r in rows})
        return out

    def done_since(self, since: float) -> int:
        """Clips uploaded at or after `since`."""
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) AS n FROM uploads WHERE status=? AND updated_at>=?",
                (DONE, since)).fetchone()
        return int(row["n"])

    def claim_next(self, now: float | None = None, platform: str = "youtube") -> Job | None:
        """Atomically take the next due pending job and mark it uploading. Safe when
        another app (tray or window) uses the same database: a job it took first is
        never taken again."""
        now = time.time() if now is None else now
        with self._lock:
            while True:
                r = self._db.execute(
                    "SELECT * FROM uploads WHERE status=? AND platform=? AND next_attempt_at<=?"
                    " ORDER BY next_attempt_at, id LIMIT 1",
                    (PENDING, platform, now)).fetchone()
                if r is None:
                    return None
                cur = self._db.execute(
                    "UPDATE uploads SET status=?, updated_at=? WHERE id=? AND status=?",
                    (UPLOADING, now, r["id"], PENDING))
                self._db.commit()
                if cur.rowcount == 1:
                    break
        job = self._row(r)
        job.status = UPLOADING
        return job

    def next_due_at(self, platform: str = "youtube") -> float | None:
        with self._lock:
            r = self._db.execute(
                "SELECT MIN(next_attempt_at) AS t FROM uploads WHERE status=? AND platform=?",
                (PENDING, platform)).fetchone()
        return None if r is None or r["t"] is None else float(r["t"])

    def mark_done(self, job_id: int, video_id: str, final_privacy: str | None = None) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE uploads SET status=?, video_id=?, final_privacy=?, last_error=NULL,"
                " error_kind=NULL, updated_at=? WHERE id=?",
                (DONE, video_id, final_privacy, time.time(), job_id))
            self._db.commit()

    def mark_retry(self, job_id: int, when: float, error: str, kind: str,
                   count_attempt: bool = True) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE uploads SET status=?, next_attempt_at=?, last_error=?, error_kind=?,"
                " attempts=attempts+?, updated_at=? WHERE id=?",
                (PENDING, when, error, kind, 1 if count_attempt else 0, time.time(), job_id))
            self._db.commit()

    def mark_failed(self, job_id: int, error: str, kind: str) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE uploads SET status=?, last_error=?, error_kind=?, attempts=attempts+1,"
                " updated_at=? WHERE id=?", (FAILED, error, kind, time.time(), job_id))
            self._db.commit()

    def make_due(self, kinds: tuple[str, ...], now: float) -> int:
        """Pending jobs that wait because of one of these error kinds become due now."""
        marks = ",".join("?" * len(kinds))
        with self._lock:
            cur = self._db.execute(
                f"UPDATE uploads SET next_attempt_at=?, updated_at=? WHERE status=? "
                f"AND next_attempt_at>? AND error_kind IN ({marks})",
                (now, time.time(), PENDING, now, *kinds))
            self._db.commit()
            return cur.rowcount

    def recover(self) -> int:
        """After a crash, jobs left 'uploading' go back to pending."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE uploads SET status=?, updated_at=? WHERE status=?",
                (PENDING, time.time(), UPLOADING))
            self._db.commit()
            return cur.rowcount

    def retry(self, job_id: int | None = None) -> int:
        """Move failed job(s) (or one specific waiting job) back to pending, now, attempts
        reset. Never touches a clip that is uploading or uploaded."""
        with self._lock:
            if job_id is None:
                cur = self._db.execute(
                    "UPDATE uploads SET status=?, attempts=0, next_attempt_at=0, updated_at=?"
                    " WHERE status=?", (PENDING, time.time(), FAILED))
            else:
                cur = self._db.execute(
                    "UPDATE uploads SET status=?, attempts=0, next_attempt_at=0, updated_at=?"
                    " WHERE id=? AND status IN (?,?)",
                    (PENDING, time.time(), job_id, PENDING, FAILED))
            self._db.commit()
            return cur.rowcount

    def upload_now(self, job_id: int | None, now: float, include_held: bool = False) -> int:
        """'Upload now': the waiting or failed clip (or all of them) is due at once; a
        failed one gets its tries back. A clip held for approval by Shortlark 1.6
        ('review') is uploaded when it is named, or by 'Upload all' (include_held); plain
        'all' leaves those alone. Never touches a clip that is uploading, uploaded or
        discarded. Returns how many changed."""
        sql = ("UPDATE uploads SET attempts=CASE WHEN status=? THEN 0 ELSE attempts END,"
               " status=?, next_attempt_at=?, updated_at=? WHERE ")
        params: tuple = (FAILED, PENDING, now, time.time())
        if job_id is not None:
            sql += "status IN (?,?,?) AND id=?"
            params += (PENDING, FAILED, REVIEW, job_id)
        elif include_held:
            sql += "status IN (?,?,?)"
            params += (PENDING, FAILED, REVIEW)
        else:
            sql += "status IN (?,?)"
            params += (PENDING, FAILED)
        with self._lock:
            cur = self._db.execute(sql, params)
            self._db.commit()
            return cur.rowcount

    def clear(self, which: str = "done") -> int:
        """Delete rows: 'done', 'failed', 'pending' or 'all' (never touches clip files)."""
        with self._lock:
            if which == "all":
                cur = self._db.execute("DELETE FROM uploads")
            else:
                cur = self._db.execute("DELETE FROM uploads WHERE status=?", (which,))
            self._db.commit()
            return cur.rowcount

    # ---- global pause state -------------------------------------------------
    def set_state(self, key: str, value: str | None) -> None:
        with self._lock:
            if value is None:
                self._db.execute("DELETE FROM state WHERE key=?", (key,))
            else:
                self._db.execute("INSERT OR REPLACE INTO state (key, value) VALUES (?,?)",
                                 (key, value))
            self._db.commit()

    def get_state(self, key: str) -> str | None:
        with self._lock:
            r = self._db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return None if r is None else r["value"]
