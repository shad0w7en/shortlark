"""Shorts at a glance: YouTube's own view of the channel, cached, with fake YouTube data."""

from __future__ import annotations

import json
import subprocess
import time
from datetime import UTC, date, datetime

import pytest

from stream_clipper import channel_overview, paths
from stream_clipper.cli import main
from stream_clipper.config import Config, YouTubeConfig
from stream_clipper.desktop_api import DesktopApi
from stream_clipper.shorts_scheduler import run_schedule_job
from stream_clipper.shorts_scheduler_queue import ShortsSchedulerQueue
from stream_clipper.youtube import LIMIT, YouTubeError
from test_shorts_scheduler import FakeClient, FakeGenerator, video

NOW = datetime(2026, 12, 10, 4, 0, tzinfo=UTC).timestamp()      # 09:30 in Kolkata
CUTOFF = date(2026, 12, 1)


def channel() -> list[dict]:
    return [
        video("sch1", publish_at="2026-12-11T12:30:00Z", privacy="private"),
        video("sch2", publish_at="2026-12-11T14:30:00Z", privacy="private"),
        video("sch3", publish_at="2026-12-20T05:00:00Z", privacy="private"),
        video("sch4", publish_at="2027-01-30T05:00:00Z", privacy="private"),   # past 14 days
        video("new1", published="2026-12-08T06:00:00Z"),                      # after cutoff
        video("new2", published="2026-12-05T06:00:00Z"),
        video("old1", published="2026-11-20T06:00:00Z"),                      # before cutoff
        video("pub1", privacy="public"),
        video("pub2", privacy="public"),
        video("prv1", privacy="private"),
        video("gone", publish_at="2026-12-01T05:00:00Z", privacy="private"),  # time passed
        video("long", duration="PT4M"),                                       # not a Short
        video("wide", width=1920, height=1080),                               # not a Short
        video("widepub", width=1920, height=1080, privacy="public"),
    ]


class FakeYouTube:
    def __init__(self, videos=None, error: Exception | None = None):
        self.videos, self.error, self.calls = videos or [], error, 0

    def uploaded_videos(self):
        self.calls += 1
        if self.error:
            raise self.error
        return self.videos


def test_groups_shorts_by_what_happens_to_them():
    overview = channel_overview.build_overview(channel(), CUTOFF, NOW)

    assert overview["counts"] == {"shorts": 11, "other_videos": 3, "scheduled": 4,
                                  "unlisted_new": 2, "unlisted_old": 1, "public": 2,
                                  "private": 2}
    assert [i["video_id"] for i in overview["scheduled"]] == ["sch1", "sch2", "sch3", "sch4"]
    assert [i["video_id"] for i in overview["unlisted_new"]] == ["new2", "new1"]
    assert overview["next_publish_at"] == "2026-12-11T12:30:00Z"
    assert overview["last_publish_at"] == "2027-01-30T05:00:00Z"


def test_counts_each_of_the_next_14_days_in_schedule_time():
    days = channel_overview.build_overview(channel(), CUTOFF, NOW)["days"]

    assert len(days) == 14 and days[0]["date"] == "2026-12-10"
    by_date = {d["date"]: d["count"] for d in days}
    assert by_date["2026-12-11"] == 2 and by_date["2026-12-20"] == 1
    assert sum(by_date.values()) == 3                     # sch4 is further away


def test_cache_is_saved_and_fresh_for_30_minutes():
    store = None
    overview = channel_overview.refresh(FakeYouTube(channel()), CUTOFF, store, now=NOW)

    assert channel_overview.load_cache() == json.loads(json.dumps(overview))
    assert channel_overview.is_fresh(overview, NOW + 29 * 60)
    assert not channel_overview.is_fresh(overview, NOW + 31 * 60)
    assert not channel_overview.is_fresh(None, NOW)


def test_refresh_puts_youtube_schedules_back_into_the_scheduler_list():
    with ShortsSchedulerQueue(paths.shorts_scheduler_db()) as store:
        store.discover([video("sch1")], now=NOW - 100)            # known, but not scheduled
        channel_overview.refresh(FakeYouTube(channel()), CUTOFF, store, now=NOW)
        times = sorted(store.scheduled_publish_times())
        assert times == ["2026-12-11T12:30:00Z", "2026-12-11T14:30:00Z",
                         "2026-12-20T05:00:00Z", "2027-01-30T05:00:00Z"]
        assert store.get_job("sch1")["status"] == "scheduled"
        assert {e["event"] for e in store.events(limit=50)} == {"discovered", "seen_scheduled"}
        # A second refresh with nothing new changes nothing.
        assert channel_overview.remember_scheduled(
            store, channel_overview.build_overview(channel(), CUTOFF, NOW), NOW) == 0


def test_new_schedules_keep_the_gap_after_youtubes_existing_ones(monkeypatch):
    """The planner reads publishAt from YouTube itself, so it keeps the gap even when the
    local scheduler list was emptied by another version."""
    monkeypatch.setattr("stream_clipper.shorts_scheduler._yt_dlp_transcript", lambda _v: None)
    taken = datetime(2026, 12, 10, 4, 30, tzinfo=UTC)          # 10:00 IST, first free slot
    client = FakeClient([video("taken", publish_at="2026-12-10T04:30:00Z", privacy="private"),
                         video("fresh", published="2026-12-09T06:00:00Z")])
    with ShortsSchedulerQueue(paths.shorts_scheduler_db()) as store:
        assert store.scheduled_publish_times() == []
        run_schedule_job(YouTubeConfig(shorts_cutoff_date="2026-12-01"), client, apply=True,
                         now=datetime.fromtimestamp(NOW, UTC), generator=FakeGenerator(),
                         job_queue=store, clock=lambda: NOW, sleep=lambda _s: None)

    assert [r["id"] for r in client.updated] == ["fresh"]
    publish_at = datetime.fromisoformat(
        client.updated[0]["status"]["publishAt"].replace("Z", "+00:00"))
    assert (publish_at - taken).total_seconds() >= 2 * 3600


def _cfg() -> Config:
    cfg = Config()
    cfg.youtube.shorts_cutoff_date = "2026-12-01"
    return cfg


# ---------------------------------------------------------------- the window
def make_api(clock=lambda: NOW, client=None) -> DesktopApi:
    api = DesktopApi(clock=clock, opener=print, schtasks=lambda args, **_k:
                     subprocess.CompletedProcess(args, 1, "", "not found"))
    if client is not None:
        api._youtube_client = lambda _cfg: client
    return api


def wait_for(api: DesktopApi, name: str) -> dict:
    for _ in range(500):
        state = api.task(name)
        if not state.get("running"):
            return state
        time.sleep(0.01)
    raise AssertionError("task did not finish")


@pytest.fixture
def signed_in(monkeypatch):
    cfg = _cfg()
    monkeypatch.setattr(DesktopApi, "_cfg", lambda self: cfg)
    cfg.token_path().parent.mkdir(parents=True, exist_ok=True)
    cfg.token_path().write_text(json.dumps({"client_id": "test-client"}), encoding="utf-8")
    return cfg


def test_window_shows_the_overview_and_local_queues(signed_in):
    api = make_api(client=FakeYouTube(channel()))
    assert api.overview()["has_data"] is False

    assert api.refresh_overview()["started"]
    assert wait_for(api, "overview")["ok"]
    data = api.overview()

    assert data["counts"]["scheduled"] == 4 and data["counts"]["unlisted_new"] == 2
    assert data["next"] and data["through"] and data["checked"]
    assert len(data["days"]) == 14 and not data["stale"] and not data["error"]
    assert data["local"]["uploaded_today"] == 0 and "review" in data["local"]


def test_upcoming_uses_youtube_even_when_the_local_list_is_empty(signed_in):
    channel_overview.save_cache(channel_overview.build_overview(channel(), CUTOFF, NOW))
    data = make_api().upcoming()

    assert [i["video_id"] for i in data["scheduled"]] == ["sch1", "sch2", "sch3", "sch4"]
    assert [len(day["items"]) for day in data["days"]] == [2, 1, 1]
    assert [i["video_id"] for i in data["unlisted"]] == ["new2", "new1"]
    assert make_api().dashboard()["headline"].startswith("All good. The next Short goes public")


def test_quota_error_keeps_the_last_result_and_says_why(signed_in):
    channel_overview.save_cache(channel_overview.build_overview(channel(), CUTOFF, NOW - 3600))
    quota = YouTubeError(LIMIT, "quotaExceeded", "The API project's daily quota is used up.")
    api = make_api(client=FakeYouTube(error=quota))

    api.refresh_overview()
    assert wait_for(api, "overview")["ok"] is False
    data = api.overview()

    assert data["counts"]["scheduled"] == 4 and data["stale"]
    assert "quota is used up" in data["error"] and "saved last time" in data["error"]
    assert data["checked"]


def test_automatic_refresh_skips_when_fresh_tried_recently_or_quota_low(signed_in):
    from stream_clipper.youtube import project_key
    from stream_clipper.youtube_quota import PACIFIC, YouTubeQuotaMeter

    youtube = FakeYouTube(channel())
    now = [NOW]
    api = make_api(clock=lambda: now[0], client=youtube)
    assert api.refresh_overview(auto=True)["started"]
    wait_for(api, "overview")
    assert not api.refresh_overview(auto=True)["started"]               # fresh

    now[0] += 31 * 60
    meter = YouTubeQuotaMeter(paths.queue_db(), project_key("test-client"),
                              clock=lambda: datetime.fromtimestamp(now[0], PACIFIC))
    meter.record("captions.download", 9_000)
    low = api.refresh_overview(auto=True)
    assert not low["started"] and "quota" in low["message"]
    assert api.refresh_overview()["started"]                            # by hand still works
    wait_for(api, "overview")
    assert youtube.calls == 2


def test_cli_overview_prints_the_saved_copy(signed_in, capsys, monkeypatch):
    from stream_clipper import cli

    monkeypatch.setattr(cli, "_load", lambda args: signed_in)
    channel_overview.save_cache(channel_overview.build_overview(channel(), CUTOFF, NOW))
    assert main(["shorts", "overview", "--cached"]) == 0
    out = capsys.readouterr().out

    assert "Scheduled to go public: 4" in out and "Public: 2" in out
    assert "Unlisted, waiting for the scheduler: 2" in out
