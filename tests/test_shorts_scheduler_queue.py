from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from stream_clipper.config import YouTubeConfig
from stream_clipper.shorts_scheduler import GeneratedMetadata, run_schedule_job
from stream_clipper.shorts_scheduler_queue import (
    YTDLP_FAILURES_KEY,
    YTDLP_NEXT_ALLOWED_KEY,
    ShortsSchedulerQueue,
)

IST = ZoneInfo("Asia/Kolkata")


def video(video_id: str) -> dict:
    return {
        "id": video_id,
        "snippet": {
            "publishedAt": "2026-12-01T10:00:00Z",
            "title": "Original",
            "description": "Original description",
            "categoryId": "20",
            "tags": [],
        },
        "status": {"privacyStatus": "unlisted"},
        "contentDetails": {"duration": "PT30S"},
        "fileDetails": {
            "videoStreams": [{"widthPixels": 1080, "heightPixels": 1920}],
        },
    }


class Client:
    def __init__(self, videos: list[dict], transcript: bool = True):
        self.videos = videos
        self.transcript = transcript
        self.updated: list[dict] = []

    def uploaded_videos(self):
        return self.videos

    def auto_transcript(self, _video_id: str):
        if not self.transcript:
            return None
        return "Transcript text", "en"

    def update_video(self, resource: dict):
        self.updated.append(resource)
        return resource


class Generator:
    def generate(self, _transcript: str, _language: str = ""):
        return GeneratedMetadata("A title", "A description. #one #two #three")


def test_ytdlp_backoff_doubles_to_one_hour_and_resets(tmp_path):
    queue = ShortsSchedulerQueue(tmp_path / "shorts.sqlite3")
    try:
        delays = []
        now = 100.0
        for _ in range(10):
            _failures, next_allowed = queue.note_ytdlp_failure(now, 3600)
            delays.append(next_allowed - now)
            now = next_allowed

        assert delays == [20, 40, 80, 160, 320, 640, 1280, 2560, 3600, 3600]
        queue.note_ytdlp_success()
        assert queue.get_state(YTDLP_FAILURES_KEY) == "0"
        assert float(queue.get_state(YTDLP_NEXT_ALLOWED_KEY)) == now
    finally:
        queue.close()


def test_due_job_order_serves_new_shorts_then_ready_jobs_then_retries(tmp_path):
    queue = ShortsSchedulerQueue(tmp_path / "shorts.sqlite3")
    try:
        queue.discover([video(f"video-{index}") for index in range(4)], now=100)
        queue.mark_ready("video-0", "t", "d", "yt-dlp", "en", now=101)
        queue.mark_ready("video-1", "t", "d", "yt-dlp", "en", now=101)
        queue.mark_retry("video-2", 100, "empty", 1, 1, "retry", now=101)
        ids = {f"video-{index}" for index in range(4)}

        preview_order = [
            job["video_id"] for job in queue.due_jobs(ids, 4, now=200)
        ]

        assert preview_order == ["video-3", "video-0", "video-1", "video-2"]
        assert queue.due_jobs(ids, 1, now=200)[0]["video_id"] == "video-3"
        assert queue.due_jobs({"video-2"}, 1, now=200)[0]["video_id"] == "video-2"
    finally:
        queue.close()


def test_captionless_job_retries_three_times_then_stays_manual_review(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr("stream_clipper.shorts_scheduler._yt_dlp_transcript", lambda _id: None)
    monkeypatch.setattr("stream_clipper.shorts_scheduler.time.sleep", lambda _seconds: None)
    monkeypatch.setattr(
        ShortsSchedulerQueue,
        "reserve_ytdlp_slot",
        lambda _self, now, _interval, _maximum_wait: (now, 0),
    )
    queue = ShortsSchedulerQueue(tmp_path / "shorts.sqlite3")
    client = Client([video("captionless")], transcript=False)
    now = datetime.now(IST)

    try:
        for attempt in range(4):
            result = run_schedule_job(
                YouTubeConfig(shorts_cutoff_date="2026-01-01"),
                client,
                job_queue=queue,
                now=now,
                generator=Generator(),
            )
            now += timedelta(minutes=5)
            if attempt < 3:
                assert result.deferred == 1
                assert result.manual_review == 0
            else:
                assert result.manual_review == 1

        job = queue.get_job("captionless")
        events = queue.events("captionless")
        assert job["status"] == "manual_review"
        assert job["empty_attempts"] == 4
        assert [event["event"] for event in events].count("no_caption_retry_scheduled") == 3
        assert [event["event"] for event in events].count("manual_review") == 1

        final = run_schedule_job(
            YouTubeConfig(shorts_cutoff_date="2026-01-01"),
            client,
            job_queue=queue,
            now=now + timedelta(minutes=5),
            generator=Generator(),
        )
        assert final.considered == 0
    finally:
        queue.close()


def test_preview_batches_cover_queued_videos_before_repreviewing_ready_ones(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr("stream_clipper.shorts_scheduler._yt_dlp_transcript", lambda _id: None)
    monkeypatch.setattr("stream_clipper.shorts_scheduler.time.sleep", lambda _seconds: None)
    monkeypatch.setattr(
        ShortsSchedulerQueue,
        "reserve_ytdlp_slot",
        lambda _self, now, _interval, _maximum_wait: (now, 0),
    )
    queue = ShortsSchedulerQueue(tmp_path / "shorts.sqlite3")
    client = Client([video(f"video-{index}") for index in range(12)])
    now = datetime.now(IST)

    try:
        first = run_schedule_job(
            YouTubeConfig(shorts_cutoff_date="2026-01-01"),
            client,
            job_queue=queue,
            now=now,
            generator=Generator(),
        )
        second = run_schedule_job(
            YouTubeConfig(shorts_cutoff_date="2026-01-01"),
            client,
            job_queue=queue,
            now=now + timedelta(minutes=1),
            generator=Generator(),
        )

        assert first.considered == 10 and first.previewed == 10
        assert second.considered == 10 and second.previewed == 10
        assert queue.counts() == {"ready": 12}
    finally:
        queue.close()


def test_apply_reuses_preview_metadata_without_requerying_transcript_or_ai(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(
        "stream_clipper.shorts_scheduler._yt_dlp_transcript",
        lambda _video_id: ("Transcript text", "en"),
    )
    monkeypatch.setattr(
        ShortsSchedulerQueue,
        "reserve_ytdlp_slot",
        lambda _self, now, _interval, _maximum_wait: (now, 0),
    )
    queue = ShortsSchedulerQueue(tmp_path / "shorts.sqlite3")

    class NoApiClient(Client):
        def auto_transcript(self, _video_id: str):
            raise AssertionError("API should not be used when yt-dlp has a transcript")

    class NoGenerator:
        def generate(self, *_args):
            raise AssertionError("AI generation should be reused from the preview")

    client = NoApiClient([video("ready")])
    now = datetime.now(IST)
    config = YouTubeConfig(shorts_cutoff_date="2026-01-01")

    try:
        preview = run_schedule_job(
            config, client, job_queue=queue, now=now, generator=Generator(),
        )
        applied = run_schedule_job(
            config, client, job_queue=queue, apply=True, now=now, generator=NoGenerator(),
        )

        assert preview.previewed == 1
        assert applied.scheduled == 1
        assert queue.get_job("ready")["status"] == "scheduled"
        assert len(client.updated) == 1
    finally:
        queue.close()


def test_next_ytdlp_slot_is_persisted_between_queue_instances(tmp_path):
    path = tmp_path / "shorts.sqlite3"
    first = ShortsSchedulerQueue(path)
    try:
        slot, wait = first.reserve_ytdlp_slot(100, 20, 20)
        assert (slot, wait) == (100, 0)
    finally:
        first.close()

    second = ShortsSchedulerQueue(path)
    try:
        slot, wait = second.reserve_ytdlp_slot(101, 20, 20)
        assert (slot, wait) == (120, 19)
        slot, wait = second.reserve_ytdlp_slot(121, 20, 20)
        assert (slot, wait) == (140, 19)
        slot, wait = second.reserve_ytdlp_slot(121, 20, 20)
        assert slot is None
        assert wait == 39
    finally:
        second.close()
