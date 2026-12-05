from datetime import UTC, datetime
from pathlib import Path

import pytest

from stream_clipper.cli import _print_youtube_quota_usage
from stream_clipper.youtube_quota import YouTubeQuotaMeter


def test_meter_sums_method_units_and_tracks_uploads_separately(tmp_path: Path):
    now = datetime(2026, 12, 4, 20, 0, tzinfo=UTC)
    meter = YouTubeQuotaMeter(tmp_path / "quota.sqlite3", "project-a", clock=lambda: now)

    meter.record("captions.list", 50)
    meter.record("captions.list", 50)
    meter.record("captions.download", 200)
    meter.record("videos.insert", 0)

    usage = meter.snapshot()
    assert usage.quota_day == "2026-12-04"
    assert usage.units_used == 300
    assert usage.calls_by_method == {
        "captions.download": 1,
        "captions.list": 2,
        "videos.insert": 1,
    }
    assert usage.units_by_method["videos.insert"] == 0
    assert usage.video_upload_calls == 1


def test_meter_resets_by_pacific_day_and_separates_projects(tmp_path: Path):
    current_time = [datetime(2026, 12, 4, 7, 30, tzinfo=UTC)]

    def clock():
        return current_time[0]

    database = tmp_path / "quota.sqlite3"
    meter = YouTubeQuotaMeter(database, "project-a", clock=clock)
    other_project = YouTubeQuotaMeter(database, "project-b", clock=clock)

    meter.record("videos.update", 50)
    assert meter.snapshot().quota_day == "2026-12-03"
    assert other_project.snapshot().units_used == 0

    current_time[0] = datetime(2026, 12, 4, 8, 30, tzinfo=UTC)
    assert meter.snapshot().quota_day == "2026-12-04"
    assert meter.snapshot().units_used == 0
    meter.record("videos.update", 50)
    assert meter.snapshot().units_used == 50


def test_meter_requires_timezone_aware_clock(tmp_path: Path):
    meter = YouTubeQuotaMeter(
        tmp_path / "quota.sqlite3", "project-a", clock=lambda: datetime(2026, 12, 4)
    )

    with pytest.raises(ValueError, match="timezone-aware"):
        meter.snapshot()


def test_cli_quota_summary_reports_app_usage_and_unknown_project_balance(capsys, tmp_path: Path):
    meter = YouTubeQuotaMeter(
        tmp_path / "quota.sqlite3",
        "project-a",
        clock=lambda: datetime(2026, 12, 4, 20, 0, tzinfo=UTC),
    )
    meter.record("captions.list", 50)

    class Client:
        def quota_usage(self):
            return meter.snapshot()

    _print_youtube_quota_usage(Client())
    output = capsys.readouterr().out
    assert "50/10,000 default units recorded" in output
    assert "Project-wide remaining quota is unknown locally" in output
    assert "captions.list 1 call(s)/50 units" in output
    assert "other apps" in output


def test_cli_quota_summary_reports_server_confirmed_exhaustion(capsys, tmp_path: Path):
    meter = YouTubeQuotaMeter(
        tmp_path / "quota.sqlite3",
        "project-a",
        clock=lambda: datetime(2026, 12, 4, 20, 0, tzinfo=UTC),
    )
    meter.record("channels.list", 1)

    class Client:
        project_quota_exceeded = True

        def quota_usage(self):
            return meter.snapshot()

    _print_youtube_quota_usage(Client())
    output = capsys.readouterr().out
    assert "quotaExceeded" in output
    assert "0 remaining" in output
    assert "1/10,000 default units recorded" in output
