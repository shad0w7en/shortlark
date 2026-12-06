"""Queue priority, retry, cooldown and safety rules of the Shorts scheduler.

Everything external is fake: YouTube, yt-dlp, the AI provider and the clock.
"""

from __future__ import annotations

import io
import json
import logging
import urllib.error
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from stream_clipper.config import YouTubeConfig
from stream_clipper.shorts_scheduler import (
    AIConfigError,
    GeneratedMetadata,
    LimitedError,
    MetadataGenerator,
    SchedulerError,
    TranscriptRateLimitError,
    retry_delay_seconds,
    run_schedule_job,
)
from stream_clipper.shorts_scheduler_queue import ShortsSchedulerQueue
from stream_clipper.youtube import YouTubeError

START = datetime(2026, 12, 5, 9, 30, tzinfo=UTC)  # 15:00 IST


class Clock:
    def __init__(self) -> None:
        self.now = START.timestamp()
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def advance(self, seconds: float) -> None:
        self.now += seconds


def video(video_id: str, published: str = "2026-12-05T06:00:00Z",
          privacy: str = "unlisted", publish_at: str | None = None) -> dict:
    status = {"privacyStatus": privacy}
    if publish_at:
        status["publishAt"] = publish_at
    return {
        "id": video_id,
        "snippet": {"publishedAt": published, "title": f"Upload {video_id}",
                    "description": "", "categoryId": "20", "tags": []},
        "status": status,
        "contentDetails": {"duration": "PT30S"},
        "fileDetails": {"videoStreams": [{"widthPixels": 1080, "heightPixels": 1920}]},
    }


class FakeYouTube:
    def __init__(self, videos: list[dict]):
        self.videos = videos
        self.list_calls = 0
        self.api_transcripts: dict[str, object] = {}
        self.api_calls: list[str] = []
        self.updated: list[dict] = []
        self.update_error: Exception | None = None
        self.uploads_between_lists: list[list[dict]] = []

    def uploaded_videos(self):
        self.list_calls += 1
        if self.list_calls > 1 and self.uploads_between_lists:
            self.videos = self.videos + self.uploads_between_lists.pop(0)
        return [dict(v) for v in self.videos]

    def auto_transcript(self, video_id):
        self.api_calls.append(video_id)
        result = self.api_transcripts.get(video_id)
        if isinstance(result, Exception):
            raise result
        return result

    def update_video(self, resource):
        self.updated.append(resource)
        if self.update_error is not None:
            raise self.update_error
        for item in self.videos:  # YouTube now reports the video as scheduled
            if item["id"] == resource["id"]:
                item["status"] = dict(resource["status"])
        return resource


class FakeYtDlp:
    """Per-video scripted results: a (text, language) tuple, None, or an exception."""

    def __init__(self, monkeypatch, default=("yt-dlp words", "en")):
        self.default = default
        self.script: dict[str, list] = {}
        self.calls: list[str] = []
        monkeypatch.setattr("stream_clipper.shorts_scheduler._yt_dlp_transcript", self)

    def __call__(self, video_id):
        self.calls.append(video_id)
        steps = self.script.get(video_id)
        result = steps.pop(0) if steps else self.default
        if isinstance(result, Exception):
            raise result
        return result


class FakeAI:
    def __init__(self):
        self.calls: list[str] = []
        self.results: list = []
        self.checked = 0

    def check_model(self):
        self.checked += 1

    def generate(self, transcript, language=""):
        self.calls.append(transcript)
        result = self.results.pop(0) if self.results else None
        if isinstance(result, Exception):
            raise result
        return result or GeneratedMetadata("Good title", "Short text. #one #two #three")


@pytest.fixture
def env(tmp_path, monkeypatch):
    clock = Clock()
    queue = ShortsSchedulerQueue(tmp_path / "shorts.sqlite3")
    ytdlp = FakeYtDlp(monkeypatch)
    ai = FakeAI()
    config = YouTubeConfig(shorts_cutoff_date="2026-01-01")
    state = SimpleNamespace(clock=clock, queue=queue, ytdlp=ytdlp, ai=ai, config=config)

    def run(client, apply=False, max_videos=None, video_ids=None):
        return run_schedule_job(
            state.config, client, apply=apply, max_videos=max_videos, generator=ai,
            job_queue=queue, clock=clock, sleep=clock.sleep, rng=lambda: 0.0,
            video_ids=video_ids,
        )

    state.run = run
    yield state
    queue.close()
    state.queue.close()


# ----------------------------------------------------------------- priority
def test_named_video_is_the_only_one_handled_and_reuses_previewed_text(env):
    client = FakeYouTube([video("picked", "2026-12-05T01:00:00Z")])
    env.ai.results = [GeneratedMetadata("Previewed title", "Previewed text. #a #b #c")]
    env.run(client)  # preview saves the text
    client.videos += [video("new1", "2026-12-05T04:00:00Z"),
                      video("new2", "2026-12-05T05:00:00Z")]
    env.ytdlp.calls.clear()
    env.ai.calls.clear()

    result = env.run(client, apply=True, video_ids=["picked"])

    assert [item["id"] for item in client.updated] == ["picked"]
    assert client.updated[0]["snippet"]["title"] == "Previewed title"
    assert env.ytdlp.calls == [] and env.ai.calls == []
    assert result.scheduled == 1
    assert {job["video_id"]: job["status"] for job in env.queue.jobs(10)}["new1"] == "queued"


def test_named_video_that_is_not_eligible_changes_nothing(env, capsys):
    client = FakeYouTube([video("a", "2026-12-05T01:00:00Z")])

    result = env.run(client, apply=True, video_ids=["missing"])

    assert client.updated == [] and env.ytdlp.calls == []
    assert result.considered == 0
    assert "missing" in capsys.readouterr().out


def test_new_shorts_go_first_oldest_first_and_retries_last(env):
    env.ytdlp.script["old-retry"] = [RuntimeError("network down")]
    client = FakeYouTube([video("old-retry", "2026-12-05T01:00:00Z")])
    env.run(client)  # old-retry fails once (counted)
    env.clock.advance(3600)
    client.videos += [video("newer", "2026-12-05T05:00:00Z"),
                      video("older", "2026-12-05T04:00:00Z")]
    env.ytdlp.calls.clear()

    env.run(client)

    assert env.ytdlp.calls == ["older", "newer", "old-retry"]


def test_uploads_are_checked_again_before_each_retry(env):
    env.ytdlp.script["r1"] = [RuntimeError("x")]
    env.ytdlp.script["r2"] = [RuntimeError("x")]
    client = FakeYouTube([video("r1", "2026-12-05T01:00:00Z"),
                          video("r2", "2026-12-05T02:00:00Z")])
    env.run(client)
    env.clock.advance(3600)
    env.ytdlp.calls.clear()
    client.list_calls = 0
    client.uploads_between_lists = [[video("fresh", "2026-12-05T08:00:00Z")]]

    env.run(client)

    # r1 is first; after it a re-check finds "fresh", which goes before r2.
    assert env.ytdlp.calls == ["r1", "fresh", "r2"]
    assert client.list_calls >= 2


def test_per_run_limit_cannot_be_filled_by_retries_while_new_shorts_wait(env):
    for index in range(3):
        env.ytdlp.script[f"r{index}"] = [RuntimeError("x")]
    client = FakeYouTube([video(f"r{index}", "2026-12-05T01:00:00Z") for index in range(3)])
    env.run(client)
    env.clock.advance(3600)
    client.videos.append(video("new", "2026-12-05T08:00:00Z"))
    env.ytdlp.calls.clear()

    env.run(client, max_videos=1)

    assert env.ytdlp.calls == ["new"]


# ------------------------------------------------------------------ retries
def test_backoff_from_60_seconds_doubles_with_jitter_and_caps_at_6_hours():
    assert [retry_delay_seconds(n, lambda: 0.0) for n in (1, 2, 3)] == [60, 120, 240]
    assert retry_delay_seconds(2, lambda: 1.0) == 150  # +25% jitter
    assert retry_delay_seconds(30, lambda: 1.0) == 6 * 3600


def test_three_counted_failures_then_manual_review_with_failures_log(env, caplog):
    env.ytdlp.script["v"] = [RuntimeError("boom 1"), RuntimeError("boom 2"),
                             RuntimeError("boom 3")]
    client = FakeYouTube([video("v")])
    client.api_transcripts["v"] = YouTubeError("TRANSIENT", "backendError", "api down")

    delays = []
    for _ in range(3):
        env.run(client)
        job = env.queue.get_job("v")
        if job["status"] == "retry":
            delays.append(job["next_attempt_at"] - env.clock())
            env.clock.now = job["next_attempt_at"]

    job = env.queue.get_job("v")
    assert delays == [60, 120]
    assert job["status"] == "manual_review" and job["retry_attempts"] == 3
    assert "3 of 3 attempts used" in job["last_error"]
    review = [r for r in caplog.records if r.name == "stream_clipper.failures"]
    assert len(review) == 1
    text = review[0].getMessage()
    assert "Upload v" in text and "https://studio.youtube.com/video/v/edit" in text
    assert "boom 1" in text and "boom 3" in text
    env.clock.advance(86_400)
    assert env.run(client).considered == 0  # not retried automatically


def test_attempt_limit_is_configurable(env):
    env.config.shorts_max_attempts = 1
    env.ytdlp.script["v"] = [RuntimeError("boom")]
    client = FakeYouTube([video("v")])
    env.config.shorts_transcript_sources = ["yt-dlp"]

    env.run(client)

    assert env.queue.get_job("v")["status"] == "manual_review"


def test_yt_dlp_429_cools_down_one_hour_then_longer_and_is_not_counted(env):
    env.config.shorts_transcript_sources = ["yt-dlp"]
    env.ytdlp.script["v"] = [TranscriptRateLimitError("HTTP 429"),
                             TranscriptRateLimitError("bot check")]
    client = FakeYouTube([video("v")])

    first = env.run(client)
    job = env.queue.get_job("v")
    assert job["status"] == "waiting" and job["retry_attempts"] == 0
    assert job["next_attempt_at"] == env.clock() + 3600
    assert "cooling down" in first.waits[0]

    env.clock.now = job["next_attempt_at"]
    env.run(client)
    job = env.queue.get_job("v")
    assert job["status"] == "waiting" and job["retry_attempts"] == 0
    assert job["next_attempt_at"] == env.clock() + 7200


def test_cooldown_skips_yt_dlp_and_uses_api_without_waiting(env):
    env.ytdlp.script["a"] = [TranscriptRateLimitError("HTTP 429")]
    client = FakeYouTube([video("a"), video("b")])
    client.api_transcripts = {"a": None, "b": ("api words", "hi")}

    result = env.run(client)

    assert env.ytdlp.calls == ["a"]          # nothing more sent to yt-dlp this run
    assert client.api_calls == ["a", "b"]
    assert env.queue.get_job("b")["transcript"] == "api words"
    assert result.previewed == 1


def test_twenty_seconds_between_yt_dlp_requests_across_runs(env):
    env.config.shorts_transcript_sources = ["yt-dlp"]
    client = FakeYouTube([video("a"), video("b")])

    env.run(client)
    client.videos.append(video("c"))
    env.run(client)

    assert env.clock.sleeps == [20, 20]


def test_quota_and_rate_limits_do_not_count_as_attempts(env):
    env.config.shorts_transcript_sources = ["youtube_api"]
    client = FakeYouTube([video("v")])
    client.api_transcripts["v"] = YouTubeError("LIMIT", "quotaExceeded", "quota")

    env.run(client)

    job = env.queue.get_job("v")
    assert job["status"] == "waiting" and job["retry_attempts"] == 0
    assert job["next_attempt_at"] > env.clock() + 3600  # after midnight Pacific


def test_youtube_quota_on_update_ends_the_run_so_run_now_can_start_again(env, capsys):
    client = FakeYouTube([video("a", "2026-12-05T01:00:00Z"),
                          video("b", "2026-12-05T02:00:00Z"),
                          video("c", "2026-12-05T03:00:00Z")])
    client.update_error = YouTubeError("LIMIT", "quotaExceeded", "quota")

    result = env.run(client, apply=True)

    # No more captions or AI titles once nothing can be scheduled this run.
    assert env.ytdlp.calls == ["a"] and len(env.ai.calls) == 1
    assert env.queue.get_job("a")["status"] == "ready"
    assert env.queue.get_job("b") is None or env.queue.get_job("b")["status"] == "queued"
    assert result.failed == 1
    assert "Choose another Google client in Settings" in capsys.readouterr().out

    # A new run (e.g. after switching the Google client) tries the saved Short again.
    client.update_error = None
    env.run(client, apply=True)
    assert env.queue.get_job("a")["status"] == "scheduled"


def test_permanent_error_goes_straight_to_manual_review(env):
    client = FakeYouTube([video("v")])
    env.ai.results = [GeneratedMetadata("T", "D #a #b #c")]
    client.update_error = YouTubeError("PERMANENT", "invalidTitle", "bad title")

    env.run(client, apply=True)

    job = env.queue.get_job("v")
    assert job["status"] == "manual_review" and job["retry_attempts"] == 0


def test_saved_transcript_is_not_fetched_again(env):
    client = FakeYouTube([video("v")])
    env.ai.results = [SchedulerError("not JSON")]

    env.run(client)
    env.clock.now = env.queue.get_job("v")["next_attempt_at"]
    env.run(client)

    assert env.ytdlp.calls == ["v"]
    assert env.ai.calls == ["yt-dlp words", "yt-dlp words"]
    assert env.queue.get_job("v")["status"] == "ready"


def test_transcript_source_order_is_configurable(env):
    env.config.shorts_transcript_sources = ["youtube_api", "yt-dlp"]
    client = FakeYouTube([video("v")])
    client.api_transcripts["v"] = ("api words", "en")

    env.run(client)

    assert client.api_calls == ["v"] and env.ytdlp.calls == []


def test_api_transcripts_stop_before_quota_needed_for_scheduling(env):
    env.ytdlp.default = None
    client = FakeYouTube([video("v")])
    client.quota_usage = lambda: SimpleNamespace(units_used=8_900)

    env.run(client)

    assert client.api_calls == []
    assert env.queue.get_job("v")["status"] == "waiting"


# ----------------------------------------------------------------------- AI
def test_invalid_ai_response_is_never_published(env):
    client = FakeYouTube([video("v")])
    env.ai.results = [SchedulerError("AI response was not valid JSON metadata.")]

    env.run(client, apply=True)

    assert client.updated == []
    job = env.queue.get_job("v")
    assert job["status"] == "retry" and job["retry_attempts"] == 1
    assert "Invalid or failed AI response" in job["last_error"]


def test_ai_rate_limit_waits_for_retry_after_without_counting(env):
    client = FakeYouTube([video("a"), video("b")])
    env.ai.results = [LimitedError("Gemini rate limit", retry_after=900)]

    env.run(client)

    a = env.queue.get_job("a")
    assert a["status"] == "waiting" and a["retry_attempts"] == 0
    assert a["next_attempt_at"] == env.clock() + 900
    assert env.ai.calls == ["yt-dlp words"]  # b is left for a later run
    assert env.queue.get_job("b")["status"] == "queued"


def test_ai_configuration_error_stops_run_without_touching_jobs(env):
    client = FakeYouTube([video("a"), video("b")])
    env.ai.results = [AIConfigError("Gemini has no model called 'x'.")]

    with pytest.raises(AIConfigError):
        env.run(client)

    assert env.queue.get_job("a")["retry_attempts"] == 0
    assert env.queue.get_job("b")["status"] == "queued"


def test_model_check_reports_unknown_model(monkeypatch):
    seen = {}

    def not_found(request, timeout):
        seen["url"], seen["headers"] = request.full_url, dict(request.header_items())
        raise urllib.error.HTTPError(request.full_url, 404, "nf", {}, io.BytesIO(b"{}"))

    monkeypatch.setattr("urllib.request.urlopen", not_found)

    with pytest.raises(AIConfigError, match="no model called 'gemini-9'"):
        MetadataGenerator("gemini", "gemini-9", "secret-key").check_model()
    assert seen["url"].endswith("/v1beta/models/gemini-9")
    assert "secret-key" not in seen["url"]  # key travels in a header, never the URL


def test_no_credits_is_a_configuration_error(monkeypatch):
    def no_credits(request, timeout):
        body = b'{"error": {"code": "insufficient_quota", "message": "no credits"}}'
        raise urllib.error.HTTPError(request.full_url, 429, "x", {}, io.BytesIO(body))

    monkeypatch.setattr("urllib.request.urlopen", no_credits)

    with pytest.raises(AIConfigError, match="no credits"):
        MetadataGenerator("gpt", "gpt-x", "k", min_interval_seconds=0)._request("t", "en")


def test_devanagari_output_is_rejected(monkeypatch):
    reply = {"candidates": [{"content": {"parts": [{"text": json.dumps({
        "title": "बहुत बढ़िया", "description": "Mast clip #a #b #c"})}]}}]}
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda request, timeout: io.BytesIO(json.dumps(reply).encode()))

    with pytest.raises(SchedulerError, match="Roman letters"):
        MetadataGenerator("gemini", "m", "k", min_interval_seconds=0).generate("t", "hi")


# ------------------------------------------------------------ manual retry
def test_manual_retry_skips_backoff_and_limit_and_runs_after_new_shorts(env):
    env.config.shorts_transcript_sources = ["yt-dlp"]
    env.config.shorts_max_attempts = 1
    env.ytdlp.script["stuck"] = [RuntimeError("boom")]
    client = FakeYouTube([video("stuck", "2026-12-05T01:00:00Z")])
    env.run(client)
    assert env.queue.get_job("stuck")["status"] == "manual_review"

    env.queue.request_manual_retry(["stuck"], now=env.clock())
    client.videos.append(video("new"))
    env.ytdlp.calls.clear()
    env.run(client)

    assert env.ytdlp.calls == ["new", "stuck"]
    assert env.queue.get_job("stuck")["status"] == "ready"


def test_failed_manual_retry_returns_to_review(env):
    env.config.shorts_transcript_sources = ["yt-dlp"]
    env.ytdlp.script["v"] = [RuntimeError("a"), RuntimeError("b")]
    client = FakeYouTube([video("v")])
    env.run(client)
    env.queue.request_manual_retry(["v"], now=env.clock())

    env.run(client)

    job = env.queue.get_job("v")
    assert job["status"] == "manual_review" and "manual retry failed" in job["last_error"]


def test_manual_retry_still_respects_yt_dlp_cooldown(env):
    env.config.shorts_transcript_sources = ["yt-dlp"]
    env.ytdlp.script["v"] = [TranscriptRateLimitError("HTTP 429")]
    client = FakeYouTube([video("v")])
    env.run(client)
    env.queue.request_manual_retry(["v"], now=env.clock())

    result = env.run(client)

    assert env.ytdlp.calls == ["v"]  # no request during the cooldown
    job = env.queue.get_job("v")
    assert job["manual_retry"] == 1 and job["status"] == "waiting"
    assert job["next_attempt_at"] == env.queue.ytdlp_next_allowed()
    assert any("cooling down" in wait for wait in result.waits)


# ----------------------------------------------------------- publishing
def test_schedules_from_next_day_two_hours_apart_after_existing(env):
    existing = video("already", privacy="private", publish_at="2026-12-06T06:30:00Z")
    client = FakeYouTube([existing, video("a"), video("b")])

    env.run(client, apply=True)

    times = [u["status"]["publishAt"] for u in client.updated]
    assert times == ["2026-12-06T08:30:00Z", "2026-12-06T10:30:00Z"]  # 14:00, 16:00 IST
    assert all(u["status"]["privacyStatus"] == "private" for u in client.updated)


def test_apply_after_preview_uses_the_previewed_text(env):
    client = FakeYouTube([video("v")])
    env.ai.results = [GeneratedMetadata("Preview title", "Preview text #a #b #c")]
    env.run(client)

    env.run(client, apply=True)

    assert client.updated[0]["snippet"]["title"] == "Preview title"
    assert len(env.ai.calls) == 1


def test_no_duplicate_updates_and_private_videos_are_never_touched(env):
    client = FakeYouTube([video("v"), video("old-private", privacy="private")])

    env.run(client, apply=True)
    env.clock.advance(86_400)
    env.run(client, apply=True)

    assert [u["id"] for u in client.updated] == ["v"]
    assert env.queue.get_job("old-private") is None


def test_unconfirmed_update_goes_to_review_and_is_not_resent(env):
    class Unconfirmed(FakeYouTube):
        def update_video(self, resource):
            self.updated.append(resource)
            return {"id": resource["id"], "status": {"privacyStatus": "unlisted"}}

    client = Unconfirmed([video("v")])
    env.run(client, apply=True)
    env.clock.advance(86_400)
    env.run(client, apply=True)

    assert len(client.updated) == 1
    assert env.queue.get_job("v")["status"] == "manual_review"


def test_expired_sign_in_stops_the_run(env):
    client = FakeYouTube([video("v")])
    client.update_error = YouTubeError("AUTH", "invalid_grant", "sign in again")

    with pytest.raises(YouTubeError):
        env.run(client, apply=True)
    assert env.queue.get_job("v")["status"] == "ready"


def test_restart_resumes_from_saved_state(env, tmp_path):
    client = FakeYouTube([video("v")])
    env.run(client)  # preview: transcript and text saved
    env.queue.close()
    env.queue = reopened = ShortsSchedulerQueue(tmp_path / "shorts.sqlite3")

    result = run_schedule_job(env.config, client, apply=True, generator=env.ai,
                              job_queue=reopened, clock=env.clock, sleep=env.clock.sleep)

    assert result.scheduled == 1 and env.ytdlp.calls == ["v"] and len(env.ai.calls) == 1


def test_log_lines_name_video_step_source_and_attempt(env, caplog):
    caplog.set_level(logging.INFO)
    env.run(FakeYouTube([video("v")]))

    assert any("video=v step=transcript source=yt-dlp attempt=1/3" in r.getMessage()
               for r in caplog.records)


def test_manual_retry_log_does_not_show_an_attempt_past_the_limit(env, caplog):
    env.config.shorts_transcript_sources = ["yt-dlp"]
    env.config.shorts_max_attempts = 1
    env.ytdlp.script["stuck"] = [RuntimeError("boom")]
    client = FakeYouTube([video("stuck")])
    env.run(client)
    env.queue.request_manual_retry(["stuck"], now=env.clock())
    caplog.clear()
    caplog.set_level(logging.INFO)

    env.run(client)

    lines = [r.getMessage() for r in caplog.records if "video=stuck step=" in r.getMessage()]
    assert lines and all("attempt=manual retry (after 1 automatic)" in line for line in lines)
    assert not any("attempt=2/1" in line for line in lines)


# --------------------------------------------------------------- help line
def test_scheduled_descriptions_end_with_the_shortlark_help_line(env, capsys):
    from stream_clipper.shorts_planning import HELP_LINE

    client = FakeYouTube([video("v")])
    env.ai.results = [GeneratedMetadata("Title", "Clutch moment #a #b #c")]
    env.run(client)                                          # preview shows it too
    assert HELP_LINE.splitlines()[0] in capsys.readouterr().out

    env.run(client, apply=True)

    description = client.updated[0]["snippet"]["description"]
    assert description == "Clutch moment #a #b #c\n\n" + HELP_LINE
    assert "Need help" in HELP_LINE or "need help" in HELP_LINE
    assert "instagram.com/shadow7en" in HELP_LINE and "youtube.com/@Shadow7eN" in HELP_LINE
    assert env.queue.get_job("v")["description"] == "Clutch moment #a #b #c"  # saved text


def test_help_line_is_always_added_and_has_no_setting():
    from stream_clipper.app_actions import SettingsForm
    from stream_clipper.config import YouTubeConfig

    assert not hasattr(YouTubeConfig(), "shorts_help_line")
    assert not hasattr(SettingsForm(), "shorts_help_line")


def test_help_line_is_added_once_and_keeps_youtubes_length_limit():
    from stream_clipper.shorts_planning import HELP_LINE, with_help_line

    once = with_help_line("Desc #a")
    assert with_help_line(once) == once
    long = with_help_line("ह" * 3000)                       # 3 bytes per character
    assert len(long.encode("utf-8")) <= 5000 and long.endswith(HELP_LINE)
