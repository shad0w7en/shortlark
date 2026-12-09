"""Persistent AI Shorts jobs, in the upload queue database (queue.sqlite3).

A job is saved the moment a replay appears, with the OBS snapshot (scene and facecam
position), and after every finished step, so a restart resumes from the last finished step.

Steps, in order (`step` is the last one finished):
  saved -> transcribed -> planned -> rendered -> (handed to Review: status done)
Status:
  waiting   due at next_attempt_at
  working   being worked on (put back to waiting after a crash)
  held      needs the user: AI unavailable after retries, sign-in refused, a problem that
            retrying on its own did not fix
  done      the rendered Short is in Review (see queue_db.review_for_ai_job); it is
            uploaded only when the user approves that one Short there
  failed    cannot be made (the replay is missing or broken)

Nothing here talks to YouTube: uploads and publish times belong to Review and the uploader.
Finished jobs are forgotten after RETENTION_DAYS, like finished uploads.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from stream_clipper.geometry import Box
from stream_clipper.log import get_logger
from stream_clipper.obs import CamPlace, ObsSnapshot

log = get_logger("ai_jobs")

STEPS = ("saved", "transcribed", "planned", "rendered")
WAITING, WORKING, HELD, DONE, FAILED = ("waiting", "working", "held", "done", "failed")
OPEN = (WAITING, WORKING, HELD)
RETENTION_DAYS = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    replay_path TEXT NOT NULL UNIQUE,
    snapshot TEXT,
    scene TEXT,
    game TEXT NOT NULL DEFAULT '',
    saved_at REAL NOT NULL,
    step TEXT NOT NULL DEFAULT 'saved',
    status TEXT NOT NULL DEFAULT 'waiting',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    last_error TEXT,
    error_kind TEXT,
    transcript TEXT,
    levels TEXT,
    faces TEXT,
    plan TEXT,
    output_path TEXT,
    upload_started_at REAL,
    upload_session TEXT,
    upload_status TEXT,
    video_id TEXT,
    publish_at TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_jobs_due ON ai_jobs(status, next_attempt_at);
CREATE TABLE IF NOT EXISTS ai_job_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    occurred_at REAL NOT NULL,
    step TEXT NOT NULL,
    event TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_ai_job_events_job ON ai_job_events(job_id, id);
"""
ADDED_COLUMNS = ("faces",)   # columns added after the first version, all TEXT
FIELDS = {"snapshot", "scene", "game", "step", "status", "attempts", "next_attempt_at",
          "last_error", "error_kind", "transcript", "levels", "faces", "plan", "output_path",
          "upload_started_at", "upload_session", "upload_status", "video_id", "publish_at"}


def snapshot_to_json(snap: ObsSnapshot | None) -> str | None:
    return None if snap is None else json.dumps(asdict(snap))


def snapshot_from_json(text: str | None) -> ObsSnapshot | None:
    if not text:
        return None
    data = json.loads(text)
    for key in ("facecam", "facecam_raw"):
        if data.get(key) is not None:
            data[key] = Box(**data[key])
    data["places"] = [CamPlace(p["scene"], Box(**p["box"]), float(p["coverage"]))
                      for p in data.get("places") or []]
    return ObsSnapshot(**data)


def open_existing(path: Path | str) -> AiJobs | None:
    """The job store, or None while AI Shorts has never been used, so nothing new is
    written to the database with the feature off."""
    if not Path(path).is_file():
        return None
    con = sqlite3.connect(str(path))
    try:
        found = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND "
                            "name='ai_jobs'").fetchone()
    finally:
        con.close()
    return AiJobs(path) if found else None


class AiJobs:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)  # new tables only; the uploads table is untouched
            columns = {r[1] for r in self._db.execute("PRAGMA table_info(ai_jobs)")}
            for name in ADDED_COLUMNS:          # tables made by an earlier version
                if name not in columns:
                    self._db.execute(f"ALTER TABLE ai_jobs ADD COLUMN {name} TEXT")
            # Test builds before 1.6 uploaded and scheduled from here. Their jobs waiting for
            # a review of their own, or for an upload, go to the one Review list instead;
            # nothing is uploaded from this table any more.
            self._db.execute(
                "UPDATE ai_jobs SET step='rendered', status=?, next_attempt_at=0, attempts=0,"
                " upload_session=NULL WHERE status IN ('review',?,?) AND step='rendered' "
                "AND video_id IS NULL AND upload_session IS NULL", (WAITING, WAITING, WORKING))
            self._db.execute("UPDATE ai_jobs SET status=? WHERE step IN "
                             "('uploaded','scheduled') AND status!=?", (DONE, DONE))
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---------------------------------------------------------------- jobs
    def add(self, replay: Path, snapshot: ObsSnapshot | None, game: str,
            now: float | None = None) -> int | None:
        """Save a new replay as a job. None if this replay already has one."""
        now = time.time() if now is None else now
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO ai_jobs (replay_path, snapshot, scene, game, saved_at, "
                "created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                (str(replay), snapshot_to_json(snapshot), snapshot.scene if snapshot else None,
                 game, snapshot.taken_at if snapshot else now, now, now))
            if not cur.rowcount:
                return None
            job_id = int(cur.lastrowid)
            self._event_locked(job_id, now, "saved", "saved",
                               f"replay={replay.name}; game={game or '-'}")
        return job_id

    def get(self, job_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM ai_jobs WHERE id=?", (job_id,)).fetchone()
        return None if row is None else dict(row)

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM ai_jobs ORDER BY id DESC LIMIT ?",
                                    (limit,)).fetchall()
        return [dict(r) for r in rows]

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT status, COUNT(*) AS n FROM ai_jobs GROUP BY status").fetchall()
        return {r["status"]: int(r["n"]) for r in rows}

    def in_progress(self) -> list[dict[str, Any]]:
        """Jobs not handed to Review yet (waiting, being made or held), oldest first."""
        marks = ",".join("?" * len(OPEN))
        with self._lock:
            rows = self._db.execute(f"SELECT * FROM ai_jobs WHERE status IN ({marks}) "
                                    "ORDER BY id", OPEN).fetchall()
        return [dict(r) for r in rows]

    def claim_next(self, now: float | None = None) -> dict[str, Any] | None:
        """Take the oldest due job and mark it working."""
        now = time.time() if now is None else now
        with self._lock, self._db:
            row = self._db.execute(
                "SELECT * FROM ai_jobs WHERE status=? AND next_attempt_at<=? "
                "ORDER BY next_attempt_at, id LIMIT 1", (WAITING, now)).fetchone()
            if row is None:
                return None
            self._db.execute("UPDATE ai_jobs SET status=?, updated_at=? WHERE id=?",
                             (WORKING, now, row["id"]))
        job = dict(row)
        job["status"] = WORKING
        return job

    def next_due_at(self) -> float | None:
        with self._lock:
            row = self._db.execute("SELECT MIN(next_attempt_at) AS t FROM ai_jobs "
                                   "WHERE status=?", (WAITING,)).fetchone()
        return None if row["t"] is None else float(row["t"])

    def update(self, job_id: int, now: float | None = None, **values: Any) -> None:
        unknown = set(values) - FIELDS
        if unknown:
            raise ValueError(f"unknown ai_jobs fields: {sorted(unknown)}")
        now = time.time() if now is None else now
        sets = ", ".join(f"{k}=?" for k in values)
        with self._lock, self._db:
            self._db.execute(f"UPDATE ai_jobs SET {sets}, updated_at=? WHERE id=?",
                             (*values.values(), now, job_id))

    def recover(self) -> int:
        """After a crash, jobs left 'working' go back to waiting (their saved step is kept)."""
        with self._lock, self._db:
            cur = self._db.execute("UPDATE ai_jobs SET status=?, updated_at=? WHERE status=?",
                                   (WAITING, time.time(), WORKING))
        return cur.rowcount

    # ---------------------------------------------------------------- user actions
    def retry(self, job_id: int) -> bool:
        return self._move(job_id, (HELD, FAILED), "retry", "Retry asked for by the user.",
                          reset_attempts=True)

    def remake(self, job_id: int) -> bool:
        """Make the edit again: ask for a new plan and render again (the transcript is
        kept). Only for a job whose Short was in Review; the caller discards that item."""
        now = time.time()
        with self._lock, self._db:
            cur = self._db.execute(
                "UPDATE ai_jobs SET step='transcribed', status=?, plan=NULL, attempts=0, "
                "next_attempt_at=0, last_error=NULL, error_kind=NULL, updated_at=? "
                "WHERE id=? AND status=? AND transcript IS NOT NULL",
                (WAITING, now, job_id, DONE))
            if cur.rowcount:
                self._event_locked(job_id, now, "transcribed", "remake",
                                   "The user asked for the edit to be made again.")
        return bool(cur.rowcount)

    def purge_old(self, now: float | None = None, days: int = RETENTION_DAYS) -> int:
        """Forget finished jobs (in Review long ago, or failed) older than `days`, with their
        transcripts and history. Files are kept."""
        cutoff = (time.time() if now is None else now) - days * 86400
        with self._lock, self._db:
            ids = [r[0] for r in self._db.execute(
                "SELECT id FROM ai_jobs WHERE status IN (?,?) AND updated_at<?",
                (DONE, FAILED, cutoff))]
            self._delete_locked(ids)
        return len(ids)

    def forget(self) -> int:
        """'Delete my data': forget finished jobs (transcripts, titles, history) and any
        YouTube video ID or publish time an old test build stored. Jobs still being made
        keep their place."""
        with self._lock, self._db:
            ids = [r[0] for r in self._db.execute(
                "SELECT id FROM ai_jobs WHERE status IN (?,?)", (DONE, FAILED))]
            self._delete_locked(ids)
            self._db.execute("UPDATE ai_jobs SET video_id=NULL, publish_at=NULL, "
                             "upload_status=NULL, upload_session=NULL")
        return len(ids)

    def _delete_locked(self, ids: list[int]) -> None:
        for job_id in ids:
            self._db.execute("DELETE FROM ai_job_events WHERE job_id=?", (job_id,))
            self._db.execute("DELETE FROM ai_jobs WHERE id=?", (job_id,))

    def _move(self, job_id: int, allowed: tuple[str, ...], event: str, details: str,
              reset_attempts: bool = False) -> bool:
        now = time.time()
        marks = ",".join("?" * len(allowed))
        extra = ", attempts=0" if reset_attempts else ""
        with self._lock, self._db:
            cur = self._db.execute(
                f"UPDATE ai_jobs SET status=?, next_attempt_at=0, last_error=NULL{extra}, "
                f"updated_at=? WHERE id=? AND status IN ({marks})",
                (WAITING, now, job_id, *allowed))
            if cur.rowcount:
                step = self._db.execute("SELECT step FROM ai_jobs WHERE id=?",
                                        (job_id,)).fetchone()["step"]
                self._event_locked(job_id, now, step, event, details)
        return bool(cur.rowcount)

    # ---------------------------------------------------------------- history
    def event(self, job_id: int, step: str, event: str, details: str = "",
              now: float | None = None) -> None:
        with self._lock, self._db:
            self._event_locked(job_id, time.time() if now is None else now, step, event,
                               details)

    def _event_locked(self, job_id: int, now: float, step: str, event: str,
                      details: str) -> None:
        self._db.execute("INSERT INTO ai_job_events (job_id, occurred_at, step, event, "
                         "details) VALUES (?,?,?,?,?)", (job_id, now, step, event,
                                                         details[:1000]))

    def events(self, job_id: int, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM ai_job_events WHERE job_id=? "
                                    "ORDER BY id DESC LIMIT ?", (job_id, limit)).fetchall()
        return [dict(r) for r in reversed(rows)]
