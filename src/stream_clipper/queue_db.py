"""Persistent upload queue in SQLite, so nothing is lost on a crash or reboot.

A new clip waits in 'review' until the user approves it. Only an approved clip ('pending')
is ever uploaded, with exactly the title, description, tags, visibility and publish time
the user approved. Statuses:
  review     made, waiting for the user to check it (an AI draft may be written meanwhile)
  pending    approved, waiting to upload
  uploading  being uploaded now
  done       uploaded
  failed     upload failed for good (the user can retry)
  discarded  the user chose not to upload it (the clip file is kept)
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

PENDING, UPLOADING, DONE, FAILED = "pending", "uploading", "done", "failed"
REVIEW, DISCARDED = "review", "discarded"
# AI draft of the title and description, while a clip is in review.
DRAFT_NONE, DRAFT_WAITING, DRAFT_WRITING = "none", "waiting", "writing"
DRAFT_READY, DRAFT_FAILED = "ready", "failed"
SCHEMA_VERSION = 1
RETENTION_DAYS = 30
# Live progress in the state table, so the window sees what the tray app is doing.
KEY_MAKING = "clipper.making"            # {"name": replay file, "since": time}
KEY_UPLOAD_PROGRESS = "upload.progress"  # {"job_id": id, "percent": 0-100}
KEY_USER_PAUSED = "upload.user_paused"   # "1" while the user paused uploads by hand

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
NEW_COLUMNS = (
    ("publish_at", "TEXT"),
    ("draft_status", "TEXT NOT NULL DEFAULT 'none'"),
    ("draft_error", "TEXT"),
    ("approved_at", "REAL"),
)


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
    publish_at: str | None = None
    draft_status: str = DRAFT_NONE
    draft_error: str | None = None
    approved_at: float | None = None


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
            self._migrate()
            self._db.commit()

    def _migrate(self) -> None:
        """1.6: clips wait for the user's approval. Clips queued by an older version were
        never approved, so they go to review instead of uploading by themselves."""
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version >= SCHEMA_VERSION:
            return
        columns = {row["name"] for row in self._db.execute("PRAGMA table_info(uploads)")}
        for name, ddl in NEW_COLUMNS:
            if name not in columns:
                self._db.execute(f"ALTER TABLE uploads ADD COLUMN {name} {ddl}")
        self._db.execute("UPDATE uploads SET status=?, next_attempt_at=0 WHERE status IN (?,?)",
                         (REVIEW, PENDING, UPLOADING))
        self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def __enter__(self) -> UploadQueue:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    # ---- jobs ---------------------------------------------------------------
    def add(self, clip_path: str | Path, title: str, description: str = "",
            tags: list[str] | None = None, privacy: str = "private",
            platform: str = "youtube", status: str = REVIEW,
            draft_status: str = DRAFT_NONE) -> int:
        """Add a clip. It waits in review for the user's approval unless `status` says
        otherwise (tests only)."""
        now = time.time()
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO uploads (platform, clip_path, title, description, tags, privacy,"
                " status, draft_status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (platform, str(clip_path), title, description, json.dumps(tags or []), privacy,
                 status, draft_status, now, now),
            )
            self._db.commit()
            return int(cur.lastrowid)

    def _row(self, r: sqlite3.Row) -> Job:
        d = dict(r)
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
        out = {REVIEW: 0, PENDING: 0, UPLOADING: 0, DONE: 0, FAILED: 0, DISCARDED: 0}
        out.update({r["status"]: r["n"] for r in rows})
        return out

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

    def upload_now(self, job_id: int | None, now: float) -> int:
        """'Upload now': the waiting or failed clip (or all of them) is due at once; a
        failed one gets its tries back. Never touches a clip that is uploading or
        uploaded. Returns how many clips changed."""
        sql = ("UPDATE uploads SET attempts=CASE WHEN status=? THEN 0 ELSE attempts END,"
               " status=?, next_attempt_at=?, updated_at=? WHERE status IN (?,?)")
        params: tuple = (FAILED, PENDING, now, time.time(), PENDING, FAILED)
        if job_id is not None:
            sql += " AND id=?"
            params += (job_id,)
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

    # ---- review ---------------------------------------------------------------
    def approve(self, job_id: int, title: str, description: str, tags: list[str],
                privacy: str, publish_at: str | None, now: float | None = None) -> bool:
        """The user approved this clip with these exact values: it may now upload.
        Only a clip in review can be approved. Returns whether it was."""
        now = time.time() if now is None else now
        with self._lock:
            cur = self._db.execute(
                "UPDATE uploads SET status=?, title=?, description=?, tags=?, privacy=?,"
                " publish_at=?, approved_at=?, attempts=0, next_attempt_at=0, last_error=NULL,"
                " error_kind=NULL, updated_at=? WHERE id=? AND status=?",
                (PENDING, title, description, json.dumps(tags), privacy, publish_at, now, now,
                 job_id, REVIEW))
            self._db.commit()
            return cur.rowcount == 1

    def discard(self, job_id: int, also_failed: bool = False) -> bool:
        """Don't upload this clip. The file is kept. From review (or, when asked, a clip
        that failed to upload)."""
        allowed = (REVIEW, FAILED) if also_failed else (REVIEW,)
        marks = ",".join("?" * len(allowed))
        with self._lock:
            cur = self._db.execute(
                f"UPDATE uploads SET status=?, updated_at=? WHERE id=? AND status IN ({marks})",
                (DISCARDED, time.time(), job_id, *allowed))
            self._db.commit()
            return cur.rowcount == 1

    def back_to_review(self, job_id: int) -> bool:
        """Undo an approval before the upload starts, or bring a failed or discarded clip
        back to review. Never touches a clip that is uploading or uploaded."""
        with self._lock:
            cur = self._db.execute(
                "UPDATE uploads SET status=?, approved_at=NULL, attempts=0, next_attempt_at=0,"
                " updated_at=? WHERE id=? AND status IN (?,?,?)",
                (REVIEW, time.time(), job_id, PENDING, FAILED, DISCARDED))
            self._db.commit()
            return cur.rowcount == 1

    def delete(self, job_id: int) -> Job | None:
        """Forget one clip from the list, whatever its status except uploading. Returns
        what was forgotten. Nothing on YouTube is touched; files are the caller's call."""
        with self._lock:
            job = self.get(job_id)
            if job is None or job.status == UPLOADING:
                return None
            self._db.execute("DELETE FROM uploads WHERE id=? AND status!=?",
                             (job_id, UPLOADING))
            self._db.commit()
            return job

    def history(self, status: str = "", query: str = "", limit: int = 200) -> list[Job]:
        """Newest first, optionally one status and a title/file search."""
        sql, params = "SELECT * FROM uploads WHERE 1=1", []
        if status:
            sql += " AND status=?"
            params.append(status)
        if query:
            sql += " AND (title LIKE ? ESCAPE '\\' OR clip_path LIKE ? ESCAPE '\\')"
            like = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            params += [like, like]
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._db.execute(sql, params).fetchall()
        return [self._row(r) for r in rows]

    def set_draft(self, job_id: int, draft_status: str, error: str | None = None,
                  title: str | None = None, description: str | None = None) -> bool:
        """Record the AI draft's progress; a finished draft replaces the title and
        description. Only while the clip is in review, so an approved clip never changes."""
        sets, params = ["draft_status=?", "draft_error=?", "updated_at=?"], \
            [draft_status, error, time.time()]
        if title is not None:
            sets.append("title=?")
            params.append(title)
        if description is not None:
            sets.append("description=?")
            params.append(description)
        with self._lock:
            cur = self._db.execute(
                f"UPDATE uploads SET {', '.join(sets)} WHERE id=? AND status=?",
                (*params, job_id, REVIEW))
            self._db.commit()
            return cur.rowcount == 1

    def request_all_drafts(self) -> list[int]:
        """Ask for an AI draft of every clip in review that has none yet (or whose last try
        failed). Returns their ids, oldest first."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id FROM uploads WHERE status=? AND draft_status IN (?,?) ORDER BY id",
                (REVIEW, DRAFT_NONE, DRAFT_FAILED)).fetchall()
            ids = [r["id"] for r in rows]
            self._db.executemany(
                "UPDATE uploads SET draft_status=?, draft_error=NULL, updated_at=? WHERE id=?",
                [(DRAFT_WAITING, time.time(), i) for i in ids])
            self._db.commit()
        return ids

    def drafts_waiting(self) -> list[Job]:
        """Clips in review whose AI draft hasn't been written yet (or was interrupted)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM uploads WHERE status=? AND draft_status IN (?,?) ORDER BY id",
                (REVIEW, DRAFT_WAITING, DRAFT_WRITING)).fetchall()
        return [self._row(r) for r in rows]

    def publish_times(self) -> list[str]:
        """Publish times of approved Shorts (waiting, uploading or uploaded)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT publish_at FROM uploads WHERE publish_at IS NOT NULL AND status IN"
                " (?,?,?)", (PENDING, UPLOADING, DONE)).fetchall()
        return [r["publish_at"] for r in rows]

    def purge_old(self, now: float | None = None, days: int = RETENTION_DAYS) -> int:
        """Forget finished clips (uploaded, failed or discarded) older than `days`, so the
        YouTube video IDs and titles aren't kept longer than needed. Files are kept."""
        cutoff = (time.time() if now is None else now) - days * 86400
        with self._lock:
            cur = self._db.execute(
                "DELETE FROM uploads WHERE status IN (?,?,?) AND updated_at<?",
                (DONE, FAILED, DISCARDED, cutoff))
            self._db.commit()
            return cur.rowcount

    def forget_youtube_data(self) -> int:
        """'Delete my data': drop uploaded Shorts from the list (their YouTube IDs) and
        clear video IDs everywhere. Clips still in review or waiting keep their place."""
        with self._lock:
            cur = self._db.execute("DELETE FROM uploads WHERE status=?", (DONE,))
            self._db.execute("UPDATE uploads SET video_id=NULL, final_privacy=NULL")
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
