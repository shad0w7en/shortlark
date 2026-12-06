"""Publish times shared by AI Shorts and the Shorts scheduler, so slots never collide.

Bookings live in the scheduler's database (shorts-scheduler.sqlite3), next to the
scheduler's own scheduled jobs. A booking is made under a write lock (BEGIN IMMEDIATE), so
two processes cannot take the same time. A new slot keeps the larger of the two gaps from
every booked or scheduled Short, on both sides, and stays inside the daily window
(Asia/Kolkata). It can be today, but never sooner than `lead_minutes` from now.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import time as daytime
from pathlib import Path

from stream_clipper.log import get_logger
from stream_clipper.shorts_planning import SCHEDULE_TZ, _as_datetime

log = get_logger("publish_slots")

AI_SHORTS = "ai_shorts"
BOOKED, CONFIRMED = "booked", "confirmed"
SCHEMA = """
CREATE TABLE IF NOT EXISTS publish_slots (
    owner TEXT NOT NULL,
    ref TEXT NOT NULL,
    publish_at TEXT NOT NULL,
    gap_hours REAL NOT NULL,
    video_id TEXT,
    state TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (owner, ref)
);
"""
SEARCH_LIMIT = 5000  # candidate steps before giving up (years of slots)


@dataclass(frozen=True)
class Taken:
    at: datetime
    gap_hours: float


@dataclass(frozen=True)
class Window:
    start: daytime
    end: daytime
    lead_minutes: int


def round_up(dt: datetime, minutes: int = 5) -> datetime:
    """The first time on the `minutes` grid that is not earlier than `dt`."""
    base = dt.replace(second=0, microsecond=0)
    if base < dt:
        base += timedelta(minutes=1)
    return base + timedelta(minutes=(-base.minute) % minutes)


def earliest_slot(now: datetime, gap_hours: float, window: Window,
                  taken: list[Taken]) -> datetime:
    """The first time, on a 5-minute grid, inside the window, `lead_minutes` or more from
    now, at least max(own gap, their gap) away from every taken slot."""
    candidate = round_up(_as_datetime(now).astimezone(SCHEDULE_TZ)
                         + timedelta(minutes=window.lead_minutes))
    for _ in range(SEARCH_LIMIT):
        local = candidate.timetz().replace(tzinfo=None)
        if local < window.start:
            candidate = datetime.combine(candidate.date(), window.start, SCHEDULE_TZ)
        elif local > window.end:
            candidate = datetime.combine(candidate.date() + timedelta(days=1), window.start,
                                         SCHEDULE_TZ)
        clash = [t for t in taken
                 if abs(candidate - t.at) < timedelta(hours=max(gap_hours, t.gap_hours))]
        if not clash:
            return candidate
        candidate = round_up(max(t.at + timedelta(hours=max(gap_hours, t.gap_hours))
                                 for t in clash))
    raise ValueError("No free publish time was found; check the gap and window settings.")


class PublishSlots:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), timeout=30, check_same_thread=False,
                                   isolation_level=None)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def __enter__(self) -> PublishSlots:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _scheduler_jobs(self, gap_hours: float) -> list[Taken]:
        """Shorts the scheduler has already made private with a publish time."""
        try:
            rows = self._db.execute(
                "SELECT publish_at FROM shorts_jobs WHERE status='scheduled' "
                "AND publish_at IS NOT NULL").fetchall()
        except sqlite3.OperationalError:  # the scheduler has never run here
            return []
        return [Taken(_as_datetime(r["publish_at"]), gap_hours) for r in rows]

    def taken(self, scheduler_gap_hours: float, exclude: tuple[str, str] | None = None
              ) -> list[Taken]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM publish_slots").fetchall()
            out = [Taken(_as_datetime(r["publish_at"]), float(r["gap_hours"])) for r in rows
                   if (r["owner"], r["ref"]) != exclude]
            return out + self._scheduler_jobs(scheduler_gap_hours)

    def book(self, owner: str, ref: str, now: datetime, gap_hours: float, window: Window,
             scheduler_gap_hours: float) -> datetime:
        """Book (or move) this Short's slot and return it."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                slot = earliest_slot(now, gap_hours, window,
                                     self.taken(scheduler_gap_hours, (owner, ref)))
                self._db.execute(
                    "INSERT INTO publish_slots (owner, ref, publish_at, gap_hours, state, "
                    "updated_at) VALUES (?,?,?,?,?,?) ON CONFLICT(owner, ref) DO UPDATE SET "
                    "publish_at=excluded.publish_at, gap_hours=excluded.gap_hours, "
                    "state=excluded.state, updated_at=excluded.updated_at",
                    (owner, ref, slot.isoformat(), gap_hours, BOOKED, time.time()))
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise
        log.info("ref=%s step=book_slot source=%s Publish time booked: %s", ref, owner,
                 slot.isoformat())
        return slot

    def get(self, owner: str, ref: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM publish_slots WHERE owner=? AND ref=?",
                                   (owner, ref)).fetchone()
        return None if row is None else dict(row)

    def confirm(self, owner: str, ref: str, video_id: str) -> None:
        with self._lock:
            self._db.execute("UPDATE publish_slots SET state=?, video_id=?, updated_at=? "
                             "WHERE owner=? AND ref=?",
                             (CONFIRMED, video_id, time.time(), owner, ref))

    def set_video(self, owner: str, ref: str, video_id: str) -> None:
        with self._lock:
            self._db.execute("UPDATE publish_slots SET video_id=?, updated_at=? "
                             "WHERE owner=? AND ref=?", (video_id, time.time(), owner, ref))

    def release(self, owner: str, ref: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM publish_slots WHERE owner=? AND ref=? AND state=?",
                             (owner, ref, BOOKED))

    def times(self, owner: str = AI_SHORTS) -> list[datetime]:
        with self._lock:
            rows = self._db.execute("SELECT publish_at FROM publish_slots WHERE owner=?",
                                    (owner,)).fetchall()
        return [_as_datetime(r["publish_at"]) for r in rows]

    def video_ids(self, owner: str = AI_SHORTS) -> set[str]:
        """Videos another part of the app manages; the scheduler leaves them alone."""
        with self._lock:
            rows = self._db.execute("SELECT video_id FROM publish_slots WHERE owner=? AND "
                                    "video_id IS NOT NULL", (owner,)).fetchall()
        return {r["video_id"] for r in rows}
