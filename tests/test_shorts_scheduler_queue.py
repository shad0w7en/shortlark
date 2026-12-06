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


def test_missing_captions_wait_uncounted_then_go_to_review_after_48_hours(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr("stream_clipper.shorts_scheduler._yt_dlp_transcript", lambda _id: None)
    monkeypatch.setattr(
        ShortsSchedulerQueue,
        "reserve_ytdlp_slot",
        lambda _self, now, _interval, _maximum_wait: (now, 0),
    )
    queue = ShortsSchedulerQueue(tmp_path / "shorts.sqlite3")
    client = Client([video("captionless")], transcript=False)
    uploaded = datetime(2026, 12, 1, 10, 0, tzinfo=ZoneInfo("UTC"))
    now = uploaded + timedelta(minutes=5)
    config = YouTubeConfig(shorts_cutoff_date="2026-01-01")

    def run_at(when):
        return run_schedule_job(config, client, job_queue=queue, now=when,
                                generator=Generator(), rng=lambda: 0.0)

    try:
        runs = 0
        while queue.get_job("captionless") is None \
                or queue.get_job("captionless")["status"] != "manual_review":
            result = run_at(now)
            job = queue.get_job("captionless")
            if job["status"] == "waiting":
                assert result.deferred == 1 and job["retry_attempts"] == 0
                assert job["next_attempt_at"] <= (uploaded + timedelta(hours=48)).timestamp()
                now = datetime.fromtimestamp(job["next_attempt_at"], ZoneInfo("UTC"))
            runs += 1
            assert runs < 30

        assert now >= uploaded + timedelta(hours=48)
        job = queue.get_job("captionless")
        assert job["retry_attempts"] == 0 and job["empty_attempts"] == runs
        assert "48 hours after upload" in job["last_error"]
        assert run_at(now + timedelta(hours=1)).considered == 0  # never retried by itself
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
            YouTubeConfig(shorts_cutoff_date="2026-01-01", shorts_max_videos=10),
            client,
            job_queue=queue,
            now=now,
            generator=Generator(),
        )
        second = run_schedule_job(
            YouTubeConfig(shorts_cutoff_date="2026-01-01", shorts_max_videos=10),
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


OLD_SCHEMA_ROWS = [
    ("old-retry", "2026-12-04T17:00:00Z", "retry", 0, 4, 500.0, "quotaExceeded"),
    ("old-failed", "2026-12-04T17:01:00Z", "failed", 0, 1, 0.0, "boom"),
    ("old-review", "2026-12-04T17:02:00Z", "manual_review", 4, 3, 0.0, "No transcript"),
]


def test_version_zero_database_is_migrated_without_losing_jobs(tmp_path):
    import sqlite3

    from stream_clipper.shorts_scheduler_queue import SCHEMA

    path = tmp_path / "shorts.sqlite3"
    old = sqlite3.connect(path)
    old.executescript(SCHEMA)
    for row in OLD_SCHEMA_ROWS:
        old.execute(
            "INSERT INTO shorts_jobs (video_id, published_at, status, empty_attempts, "
            "retry_attempts, next_attempt_at, last_error, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1)", row,
        )
    old.execute("INSERT INTO shorts_scheduler_state VALUES ('yt_dlp_next_allowed_at', '42')")
    old.commit()
    old.close()

    queue = ShortsSchedulerQueue(path)
    try:
        retry = queue.get_job("old-retry")
        assert retry["status"] == "retry" and retry["retry_attempts"] == 0
        assert retry["next_attempt_at"] == 500.0 and retry["last_error"] == "quotaExceeded"
        assert retry["transcript"] is None and retry["manual_retry"] == 0
        assert queue.get_job("old-failed")["status"] == "manual_review"
        review = queue.get_job("old-review")
        assert review["status"] == "manual_review" and review["retry_attempts"] == 3
        assert queue.get_state(YTDLP_NEXT_ALLOWED_KEY) == "42"
    finally:
        queue.close()

    reopened = ShortsSchedulerQueue(path)  # a second open must not reset attempts again
    try:
        reopened.mark_retry("old-retry", 600, "err", 2, 0, "transcript_retry_scheduled", 1)
    finally:
        reopened.close()
    again = ShortsSchedulerQueue(path)
    try:
        assert again.get_job("old-retry")["retry_attempts"] == 2
    finally:
        again.close()


def test_manual_retry_runs_after_new_shorts_but_before_automatic_retries(tmp_path):
    queue = ShortsSchedulerQueue(tmp_path / "shorts.sqlite3")
    try:
        queue.discover([video(f"v{index}") for index in range(4)], now=100)
        queue.mark_retry("v0", 150, "err", 1, 0, "transcript_retry_scheduled", 101)
        queue.mark_manual_review("v1", "attempts used up", 101)
        queue.mark_retry("v2", 9_999, "err", 2, 0, "transcript_retry_scheduled", 101)

        assert queue.request_manual_retry(["v1", "v2", "v3"], now=200) == ["v1", "v2"]
        order = [job["video_id"] for job in queue.due_jobs({"v0", "v1", "v2", "v3"}, 0, 200)]

        assert order == ["v3", "v1", "v2", "v0"]
        assert queue.get_job("v2")["next_attempt_at"] == 0
        assert [e["event"] for e in queue.events("v1")][-1] == "manual_retry_requested"
    finally:
        queue.close()


def test_retry_all_only_touches_waiting_and_failed_jobs(tmp_path):
    queue = ShortsSchedulerQueue(tmp_path / "shorts.sqlite3")
    try:
        queue.discover([video(f"v{index}") for index in range(5)], now=100)
        queue.mark_ready("v0", "t", "d", "yt-dlp", "en", now=101)
        queue.mark_scheduled("v1", "2026-12-07T04:30:00Z", now=101)
        queue.mark_retry("v2", 900, "e", 0, 1, "no_caption", 101, status="waiting")
        queue.mark_manual_review("v3", "e", 101)

        assert queue.request_manual_retry(now=200) == ["v2", "v3"]
        assert queue.get_job("v0")["status"] == "ready"
        assert queue.get_job("v1")["status"] == "scheduled"
        assert queue.get_job("v4")["status"] == "queued"
    finally:
        queue.close()


def test_waiting_keeps_manual_retry_but_counted_failure_clears_it(tmp_path):
    queue = ShortsSchedulerQueue(tmp_path / "shorts.sqlite3")
    try:
        queue.discover([video("v")], now=100)
        queue.request_manual_retry(["v"], now=100)  # queued is not retryable by user
        queue.mark_manual_review("v", "e", 101)
        queue.request_manual_retry(["v"], now=102)
        queue.mark_retry("v", 500, "cooldown", 0, 0, "source_wait", 103, status="waiting")
        assert queue.get_job("v")["manual_retry"] == 1
        queue.mark_retry("v", 600, "network", 1, 0, "transcript_retry_scheduled", 104)
        assert queue.get_job("v")["manual_retry"] == 0
    finally:
        queue.close()


def test_skip_and_remove(tmp_path):
    queue = ShortsSchedulerQueue(tmp_path / "shorts.sqlite3")
    try:
        queue.discover([video("a"), video("b"), video("c")], now=100)
        queue.mark_scheduled("c", "2026-12-07T04:30:00Z", now=101)

        assert queue.skip("a", now=102)
        assert not queue.skip("c", now=102)  # never un-track a scheduled video
        assert queue.due_jobs({"a", "b"}, 0, 200)[0]["video_id"] == "b"
        assert len(queue.due_jobs({"a", "b"}, 0, 200)) == 1
        assert queue.remove("b") and not queue.remove("b")
        assert queue.get_job("b") is None and queue.events("b") == []
        assert queue.discover([video("b")], now=300) == 1  # found again as new
        assert queue.scheduled_publish_times() == ["2026-12-07T04:30:00Z"]
    finally:
        queue.close()


def test_saved_transcript_and_video_title_are_persisted(tmp_path):
    path = tmp_path / "shorts.sqlite3"
    with ShortsSchedulerQueue(path) as queue:
        queue.discover([video("v")], now=100)
        queue.save_transcript("v", "kya baat hai", "yt-dlp", "hi", now=101)
    with ShortsSchedulerQueue(path) as queue:
        job = queue.get_job("v")
    assert (job["transcript"], job["transcript_source"], job["transcript_language"]) == (
        "kya baat hai", "yt-dlp", "hi",
    )
    assert job["video_title"] == "Original"


def test_ytdlp_cooldown_starts_at_one_hour_and_records_reason(tmp_path):
    from stream_clipper.shorts_scheduler_queue import YTDLP_COOLDOWN_REASON_KEY

    with ShortsSchedulerQueue(tmp_path / "shorts.sqlite3") as queue:
        _, first = queue.note_ytdlp_failure(0, 86_400, base_seconds=3600, reason="HTTP 429")
        _, second = queue.note_ytdlp_failure(first, 86_400, base_seconds=3600, reason="bot")
        assert first == 3600 and second - first == 7200
        assert queue.get_state(YTDLP_COOLDOWN_REASON_KEY) == "bot"
        queue.note_ytdlp_success()
        assert queue.get_state(YTDLP_COOLDOWN_REASON_KEY) is None
