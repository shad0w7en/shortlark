"""Shared publish times: AI Shorts and the Shorts scheduler never collide."""

from __future__ import annotations

import itertools
import threading
from datetime import datetime, timedelta
from datetime import time as daytime
from zoneinfo import ZoneInfo

from stream_clipper.config import YouTubeConfig
from stream_clipper.publish_slots import (
    AI_SHORTS,
    PublishSlots,
    Taken,
    Window,
    earliest_slot,
)
from stream_clipper.shorts_scheduler import run_schedule_job
from stream_clipper.shorts_scheduler_queue import ShortsSchedulerQueue

IST = ZoneInfo("Asia/Kolkata")
WINDOW = Window(daytime(10, 0), daytime(22, 0), 30)


def ist(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=IST)


def test_slot_can_be_today_but_at_least_30_minutes_ahead():
    assert earliest_slot(ist(6, 14, 2), 1.0, WINDOW, []) == ist(6, 14, 35)


def test_before_the_window_waits_for_its_start_and_after_it_rolls_to_tomorrow():
    assert earliest_slot(ist(6, 7, 0), 1.0, WINDOW, []) == ist(6, 10, 0)
    assert earliest_slot(ist(6, 21, 45), 1.0, WINDOW, []) == ist(7, 10, 0)


def test_gap_is_kept_on_both_sides_using_the_larger_gap():
    taken = [Taken(ist(6, 15, 0), 2.0)]           # a scheduler Short with a 2 h gap
    # 1 h own gap, but the other Short asks for 2 h: 13:00-17:00 is blocked
    assert earliest_slot(ist(6, 12, 50), 1.0, WINDOW, taken) == ist(6, 17, 0)
    # an earlier free time is still used when it is far enough before
    assert earliest_slot(ist(6, 10, 0), 1.0, WINDOW, taken) == ist(6, 10, 30)


def test_backlog_carries_to_the_next_day():
    taken = [Taken(ist(6, h), 1.0) for h in range(10, 23)]
    assert earliest_slot(ist(6, 9, 0), 1.0, WINDOW, taken) == ist(7, 10, 0)


def test_bookings_never_collide_and_rebooking_moves_the_same_short(tmp_path):
    db = tmp_path / "shorts-scheduler.sqlite3"
    with PublishSlots(db) as slots:
        a = slots.book(AI_SHORTS, "1", ist(6, 12), 1.0, WINDOW, 2.0)
        b = slots.book(AI_SHORTS, "2", ist(6, 12), 1.0, WINDOW, 2.0)
        assert (a, b) == (ist(6, 12, 30), ist(6, 13, 30))
        again = slots.book(AI_SHORTS, "1", ist(6, 16), 1.0, WINDOW, 2.0)  # passed: move it
        assert again == ist(6, 16, 30)
        assert sorted(slots.times()) == [ist(6, 13, 30), ist(6, 16, 30)]


def test_two_processes_booking_at_once_get_different_times(tmp_path):
    db = tmp_path / "shorts-scheduler.sqlite3"
    PublishSlots(db).close()
    got = []

    def book(ref):
        with PublishSlots(db) as slots:
            got.append(slots.book(AI_SHORTS, ref, ist(6, 12), 1.0, WINDOW, 2.0))

    threads = [threading.Thread(target=book, args=(str(i),)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    got.sort()
    assert all(b - a >= timedelta(hours=1) for a, b in itertools.pairwise(got))


def test_scheduler_shorts_count_as_taken(tmp_path):
    db = tmp_path / "shorts-scheduler.sqlite3"
    with ShortsSchedulerQueue(db) as q:
        q.discover([{"id": "old", "snippet": {"publishedAt": "2026-12-01T00:00:00Z"}}])
        q.mark_scheduled("old", ist(6, 13).isoformat())
    with PublishSlots(db) as slots:
        assert slots.book(AI_SHORTS, "1", ist(6, 12), 1.0, WINDOW, 2.0) == ist(6, 15, 0)


def test_release_and_confirm(tmp_path):
    with PublishSlots(tmp_path / "s.sqlite3") as slots:
        slots.book(AI_SHORTS, "1", ist(6, 12), 1.0, WINDOW, 2.0)
        slots.release(AI_SHORTS, "1")
        assert slots.get(AI_SHORTS, "1") is None
        slots.book(AI_SHORTS, "2", ist(6, 12), 1.0, WINDOW, 2.0)
        slots.confirm(AI_SHORTS, "2", "vid2")
        slots.release(AI_SHORTS, "2")          # confirmed slots are kept
        assert slots.get(AI_SHORTS, "2")["state"] == "confirmed"
        assert slots.video_ids() == {"vid2"}


def test_huge_gap_pushes_the_slot_far_ahead():
    taken = [Taken(ist(6, 12), 24.0 * 3)]
    assert earliest_slot(ist(6, 12), 1.0, WINDOW, taken) == ist(9, 12)


# ---------------------------------------------------------------- old scheduler side
def _video(video_id):
    return {"id": video_id,
            "snippet": {"publishedAt": "2026-12-05T10:00:00Z", "title": "t", "categoryId": "20",
                        "tags": []},
            "status": {"privacyStatus": "unlisted"},
            "contentDetails": {"duration": "PT30S"},
            "fileDetails": {"videoStreams": [{"widthPixels": 1080, "heightPixels": 1920}]}}


class _Client:
    def __init__(self, videos):
        self.videos, self.updated = videos, []

    def uploaded_videos(self):
        return self.videos

    def auto_transcript(self, _video_id):
        return "Transcript text", "en"

    def update_video(self, resource):
        self.updated.append(resource)
        return resource


class _Generator:
    def generate(self, _t, _l=""):
        from stream_clipper.shorts_scheduler import GeneratedMetadata

        return GeneratedMetadata("A title", "Desc #one #two #three")


def test_old_scheduler_skips_ai_videos_and_avoids_ai_times(tmp_path):
    db = tmp_path / "shorts-scheduler.sqlite3"
    with PublishSlots(db) as slots:   # AI Short booked tomorrow 10:00 and uploaded
        slots.book(AI_SHORTS, "7", ist(7, 9), 1.0, WINDOW, 2.0)
        slots.set_video(AI_SHORTS, "7", "ai-video")
    client = _Client([_video("ai-video"), _video("normal")])
    with ShortsSchedulerQueue(db) as queue:
        run_schedule_job(YouTubeConfig(shorts_cutoff_date="2026-01-01"), client, apply=True,
                         job_queue=queue, now=ist(6, 20), generator=_Generator(),
                         rng=lambda: 0.0)
        assert queue.get_job("ai-video") is None
    assert [r["id"] for r in client.updated] == ["normal"]
    publish = datetime.fromisoformat(client.updated[0]["status"]["publishAt"].replace(
        "Z", "+00:00"))
    assert publish >= ist(7, 10) + timedelta(hours=2)   # after the AI slot plus the gap
