"""Local estimates of YouTube Data API quota usage."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")
DEFAULT_DAILY_QUOTA_UNITS = 10_000
DEFAULT_DAILY_UPLOAD_CALLS = 100


@dataclass(frozen=True)
class YouTubeQuotaUsage:
    quota_day: str
    units_used: int
    calls_by_method: dict[str, int]
    units_by_method: dict[str, int]
    video_upload_calls: int


class YouTubeQuotaMeter:
    def __init__(
        self,
        database_path: Path | str,
        project_key: str,
        clock: Callable[[], datetime] | None = None,
    ):
        self._path = Path(database_path)
        self._project_key = project_key
        self._clock = clock or (lambda: datetime.now(PACIFIC))
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(str(self._path), timeout=30)) as database, database:
            database.execute(
                """
                CREATE TABLE IF NOT EXISTS youtube_api_quota_usage (
                    quota_day TEXT NOT NULL,
                    project_key TEXT NOT NULL,
                    method TEXT NOT NULL,
                    calls INTEGER NOT NULL,
                    units INTEGER NOT NULL,
                    PRIMARY KEY (quota_day, project_key, method)
                )
                """
            )

    def _quota_day(self) -> str:
        now = self._clock()
        if now.tzinfo is None:
            raise ValueError("Quota meter clock must return a timezone-aware datetime.")
        return now.astimezone(PACIFIC).date().isoformat()

    def record(self, method: str, units: int) -> None:
        if units < 0:
            raise ValueError("API quota units must not be negative.")
        with closing(sqlite3.connect(str(self._path), timeout=30)) as database, database:
            database.execute(
                """
                INSERT INTO youtube_api_quota_usage
                    (quota_day, project_key, method, calls, units)
                VALUES (?, ?, ?, 1, ?)
                ON CONFLICT (quota_day, project_key, method) DO UPDATE SET
                    calls = calls + 1,
                    units = units + excluded.units
                """,
                (self._quota_day(), self._project_key, method, units),
            )

    def snapshot(self) -> YouTubeQuotaUsage:
        quota_day = self._quota_day()
        with closing(sqlite3.connect(str(self._path), timeout=30)) as database:
            rows = database.execute(
                """
                SELECT method, SUM(calls), SUM(units)
                FROM youtube_api_quota_usage
                WHERE quota_day = ? AND project_key = ?
                GROUP BY method
                """,
                (quota_day, self._project_key),
            ).fetchall()
        calls = {method: int(method_calls) for method, method_calls, _ in rows}
        units = {method: int(method_units) for method, _, method_units in rows}
        return YouTubeQuotaUsage(
            quota_day=quota_day,
            units_used=sum(units.values()),
            calls_by_method=calls,
            units_by_method=units,
            video_upload_calls=calls.get("videos.insert", 0),
        )
