"""Previewable metadata generation and scheduling for existing YouTube Shorts.

One run: list the channel's uploads, queue eligible unlisted Shorts, then work through
due jobs in priority order (new Shorts oldest first, prepared jobs, manual retries,
then automatic retries). Each job: transcript (saved once found) -> AI title and
description (saved) -> one videos.update that makes it private with a publish time.

Transcripts, AI metadata and publish-time planning live in their own modules; their
names are re-exported here so existing imports keep working.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as daytime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from stream_clipper.config import YouTubeConfig
from stream_clipper.log import FAILURES_LOGGER, get_logger
from stream_clipper.shorts_errors import (
    AIConfigError,
    LimitedError,
    SchedulerError,
    TranscriptRateLimitError,
)
from stream_clipper.shorts_metadata import (
    AI_RETRIES,
    BILLING_HINTS,
    DEVANAGARI,
    MAX_TITLE_LENGTH,
    PROVIDER_NAMES,
    GeneratedMetadata,
    MetadataGenerator,
    _extract_provider_text,
    _retry_delay,
)
from stream_clipper.shorts_planning import (
    SCHEDULE_TZ,
    _as_datetime,
    _is_vertical_or_square,
    _next_window_time,
    build_video_update,
    eligible_shorts,
    parse_duration,
    plan_publish_times,
    with_help_line,
)
from stream_clipper.shorts_scheduler_queue import (
    RETRY,
    WAITING,
    YTDLP_COOLDOWN_REASON_KEY,
    ShortsSchedulerQueue,
)
from stream_clipper.shorts_transcripts import (
    BOT_CHECK,
    YT_DLP_REQUEST_INTERVAL_SECONDS,
    _read_subtitle_transcript,
    _yt_dlp_transcript,
    clean_transcript,
)

__all__ = [
    "AI_RETRIES", "BILLING_HINTS", "BOT_CHECK", "DEVANAGARI", "MAX_TITLE_LENGTH",
    "PROVIDER_NAMES", "SCHEDULE_TZ", "YT_DLP_REQUEST_INTERVAL_SECONDS",
    "AIConfigError", "GeneratedMetadata", "LimitedError", "MetadataGenerator",
    "ScheduleRun", "SchedulerError", "TranscriptLookup", "TranscriptRateLimitError",
    "TranscriptSources", "YouTubeSchedulerClient",
    "_as_datetime", "_extract_provider_text", "_is_vertical_or_square", "_local",
    "_next_window_time", "_read_subtitle_transcript", "_retry_delay", "_yt_dlp_transcript",
    "build_video_update", "clean_transcript", "eligible_shorts", "next_pacific_midnight",
    "parse_duration", "plan_publish_times", "retry_delay_seconds", "run_schedule_job",
]

log = get_logger("shorts_scheduler")
failures_log = get_logger(FAILURES_LOGGER.removeprefix("stream_clipper."))
YT_DLP_COOLDOWN_SECONDS = 60 * 60          # first cooldown after HTTP 429 or a bot check
YT_DLP_MAX_COOLDOWN_SECONDS = 24 * 60 * 60
RETRY_BASE_SECONDS = 60
RETRY_MAX_SECONDS = 6 * 60 * 60
RETRY_JITTER = 0.25                       # up to +25% so retries don't line up
MIN_WAIT_SECONDS = 60
SOURCE_YT_DLP, SOURCE_API = "yt-dlp", "youtube_api"
DAILY_QUOTA_UNITS = 10_000
API_TRANSCRIPT_UNITS = 250                # captions.list 50 + captions.download 200
QUOTA_RESERVE_UNITS = 1_000               # kept for videos.update (50 units each)


@dataclass
class TranscriptSources:
    youtube_api_available: bool = True
    yt_dlp_available: bool = True
    youtube_api_video_lookups: int = 0
    yt_dlp_video_lookups: int = 0
    youtube_api_limit_reason: str | None = None
    yt_dlp_rate_limited: bool = False
    blocked: dict[str, str] = field(default_factory=dict)  # source -> why, this run
    blocked_until: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class TranscriptLookup:
    """results maps each source to found, empty, error, permanent, limited or blocked."""

    transcript: tuple[str, str] | None = None
    source: str | None = None
    results: dict[str, str] = field(default_factory=dict)
    errors: tuple[str, ...] = ()
    wait_until: float = 0.0


def _is_youtube_api_limited(error: Exception) -> bool:
    return (
        getattr(error, "kind", None) in {"LIMIT", "TRANSIENT"}
        and getattr(error, "reason", None) in {
            "quotaExceeded",
            "dailyLimitExceeded",
            "rateLimitExceeded",
            "userRateLimitExceeded",
        }
    )


class YouTubeSchedulerClient(Protocol):
    def uploaded_videos(self) -> list[dict[str, Any]]: ...

    def auto_transcript(self, video_id: str) -> tuple[str, str] | None: ...

    def update_video(self, resource: dict[str, Any]) -> dict[str, Any]: ...


@dataclass
class ScheduleRun:
    considered: int = 0
    skipped: int = 0
    deferred: int = 0
    previewed: int = 0
    scheduled: int = 0
    failed: int = 0
    manual_review: int = 0
    review_ids: list[str] = field(default_factory=list)
    waits: list[str] = field(default_factory=list)


def _local(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, SCHEDULE_TZ).strftime("%d %b %H:%M IST")


def retry_delay_seconds(attempt: int, rng: Callable[[], float] = random.random) -> float:
    """Backoff from 60 s, doubling per attempt, up to 6 hours, plus up to 25% jitter."""
    base = RETRY_BASE_SECONDS * 2 ** min(max(attempt - 1, 0), 16)
    return min(RETRY_MAX_SECONDS, base * (1 + RETRY_JITTER * rng()))


def next_pacific_midnight(now: float) -> float:
    pacific = ZoneInfo("America/Los_Angeles")
    local = datetime.fromtimestamp(now, pacific)
    return (local + timedelta(days=1)).replace(
        hour=0, minute=5, second=0, microsecond=0,
    ).timestamp()


class _Run:
    """State for one scheduler run."""

    def __init__(
        self,
        config: YouTubeConfig,
        client: YouTubeSchedulerClient,
        queue: ShortsSchedulerQueue,
        apply: bool,
        limit: int,
        generator: Any,
        clock: Callable[[], float],
        sleep: Callable[[float], None],
        rng: Callable[[], float],
        only: set[str] | None = None,
    ) -> None:
        self.config = config
        self.only = only
        self.client = client
        self.queue = queue
        self.apply = apply
        self.limit = limit
        self.generator = generator
        self.clock = clock
        self.sleep = sleep
        self.rng = rng
        self.cutoff = date.fromisoformat(config.shorts_cutoff_date)
        self.result = ScheduleRun()
        self.sources = TranscriptSources()
        self.videos_by_id: dict[str, dict[str, Any]] = {}
        self.existing: list[datetime] = []
        self.planned: list[datetime] = []
        self.ai_checked = False
        self.ai_blocked = ""
        self.writes_blocked = ""

    # -------------------------------------------------------------- helpers
    def _log(self, level: int, job: dict[str, Any], step: str, source: str,
             message: str, *args: Any) -> None:
        done = int(job.get("retry_attempts") or 0)
        if job.get("manual_retry"):  # manual retries skip the attempt limit
            attempt = f"manual retry (after {done} automatic)"
        else:
            attempt = f"{done + 1}/{self.config.shorts_max_attempts}"
        log.log(level, "video=%s step=%s source=%s attempt=%s " + message,
                job["video_id"], step, source or "-", attempt, *args)

    def _refresh(self) -> None:
        log.info("step=list_uploads source=youtube_api Checking the channel for Shorts.")
        videos = self.client.uploaded_videos()
        managed = self._ai_slots()[1]
        candidates = [video for video in eligible_shorts(videos, self.cutoff)
                      if video["id"] not in managed]  # AI Shorts handles its own uploads
        added = self.queue.discover(candidates, self.clock())
        if added:
            log.info("step=list_uploads Found %s new eligible Short(s).", added)
        self.videos_by_id = {video["id"]: video for video in candidates}
        self.existing = [
            _as_datetime((video.get("status") or {})["publishAt"])
            for video in videos
            if (video.get("status") or {}).get("privacyStatus") == "private"
            and (video.get("status") or {}).get("publishAt")
        ] + [_as_datetime(value) for value in self.queue.scheduled_publish_times()]

    def _ai_slots(self) -> tuple[list[datetime], set[str]]:
        """Publish times booked by AI Shorts, and the videos it manages."""
        if str(self.queue.path) == ":memory:":
            return [], set()
        from stream_clipper.publish_slots import PublishSlots

        with PublishSlots(self.queue.path) as slots:
            return slots.times(), slots.video_ids()

    def _next_job(self, handled: set[str]) -> dict[str, Any] | None:
        ids = set(self.videos_by_id)
        if self.only is not None:
            ids &= self.only
        for job in self.queue.due_jobs(ids, 0, self.clock()):
            if job["video_id"] not in handled:
                return job
        return None

    @staticmethod
    def _is_retry(job: dict[str, Any]) -> bool:
        return job["status"] in {RETRY, WAITING} or bool(job.get("manual_retry"))

    # --------------------------------------------------------------- outcomes
    def _counted_failure(self, job: dict[str, Any], step: str, source: str, error: str,
                         event: str, retry_after: float | None = None) -> None:
        attempts = int(job["retry_attempts"]) + 1
        if job.get("manual_retry") or attempts >= self.config.shorts_max_attempts:
            why = "manual retry failed" if job.get("manual_retry") else \
                f"{attempts} of {self.config.shorts_max_attempts} attempts used"
            self._manual_review(job, step, source, f"{error} ({why})",
                                retry_attempts=attempts)
            return
        delay = max(retry_delay_seconds(attempts, self.rng), retry_after or 0)
        now = self.clock()
        self.queue.mark_retry(job["video_id"], now + delay, error, attempts,
                              int(job["empty_attempts"]), event, now)
        self._log(logging.WARNING, job, step, source,
                  "Attempt failed; retry in %.0f s at %s. reason=%s",
                  delay, _local(now + delay), error)
        self.result.failed += 1

    def _wait(self, job: dict[str, Any], step: str, source: str, reason: str,
              until: float, event: str, empty_attempts: int | None = None) -> None:
        now = self.clock()
        until = max(until, now + MIN_WAIT_SECONDS)
        empty = int(job["empty_attempts"]) if empty_attempts is None else empty_attempts
        self.queue.mark_retry(job["video_id"], until, reason, int(job["retry_attempts"]),
                              empty, event, now, status=WAITING)
        self._log(logging.INFO, job, step, source, "Waiting (not counted as an attempt) until %s. "
                  "reason=%s", _local(until), reason)
        self.result.deferred += 1

    def _manual_review(self, job: dict[str, Any], step: str, source: str, reason: str,
                       retry_attempts: int | None = None,
                       empty_attempts: int | None = None) -> None:
        video_id = job["video_id"]
        self.queue.mark_manual_review(video_id, reason, self.clock(), retry_attempts,
                                      empty_attempts)
        self._log(logging.ERROR, job, step, source, "Needs manual review. reason=%s", reason)
        history = "\n".join(
            f"    {datetime.fromtimestamp(e['occurred_at'], SCHEDULE_TZ):%Y-%m-%d %H:%M:%S}"
            f"  {e['event']}" + (f" - {e['details']}" if e["details"] else "")
            for e in self.queue.events(video_id, limit=1000)
        )
        title = (self.videos_by_id.get(video_id, {}).get("snippet") or {}).get("title") \
            or job.get("video_title") or "(unknown title)"
        failures_log.error(
            "NEEDS MANUAL REVIEW: %s\n  Video: https://studio.youtube.com/video/%s/edit "
            "(https://youtu.be/%s)\n  Step: %s  Source: %s\n  Reason: %s\n  History:\n%s",
            title, video_id, video_id, step, source or "-", reason, history,
        )
        self.result.manual_review += 1
        self.result.review_ids.append(video_id)

    # ------------------------------------------------------------- transcripts
    def _sources_available(self) -> bool:
        return any(s not in self.sources.blocked for s in self.config.shorts_transcript_sources)

    def _block(self, source: str, reason: str, until: float) -> None:
        if source not in self.sources.blocked:
            self.sources.blocked[source] = reason
            self.sources.blocked_until[source] = until
            self.result.waits.append(f"{source}: {reason}")
            log.warning("step=transcript source=%s Not used for the rest of this run. "
                        "reason=%s", source, reason)
        if source == SOURCE_YT_DLP:
            self.sources.yt_dlp_available = False
        else:
            self.sources.youtube_api_available = False
            self.sources.youtube_api_limit_reason = self.sources.youtube_api_limit_reason \
                or reason

    def _try_yt_dlp(self, job: dict[str, Any]) -> tuple[str, Any, str]:
        video_id = job["video_id"]
        slot, wait = self.queue.reserve_ytdlp_slot(
            self.clock(), YT_DLP_REQUEST_INTERVAL_SECONDS, YT_DLP_REQUEST_INTERVAL_SECONDS,
        )
        if slot is None:
            until = self.clock() + wait
            why = self.queue.get_state(YTDLP_COOLDOWN_REASON_KEY) or "earlier rate limit"
            self._block(SOURCE_YT_DLP, f"cooling down until {_local(until)} after {why}",
                        until)
            return "blocked", None, ""
        if wait:
            self._log(logging.INFO, job, "transcript", SOURCE_YT_DLP,
                      "Waiting %.1f s to keep 20 s between yt-dlp requests.", wait)
            self.sleep(wait)
        self.sources.yt_dlp_video_lookups += 1
        self._log(logging.INFO, job, "transcript", SOURCE_YT_DLP,
                  "Requesting original-language captions.")
        try:
            transcript = _yt_dlp_transcript(video_id)
        except TranscriptRateLimitError as exc:
            failures, until = self.queue.note_ytdlp_failure(
                self.clock(), YT_DLP_MAX_COOLDOWN_SECONDS, YT_DLP_COOLDOWN_SECONDS,
                reason=str(exc),
            )
            self.sources.yt_dlp_rate_limited = True
            self._log(logging.WARNING, job, "transcript", SOURCE_YT_DLP,
                      "Blocked (%s in a row); cooling down until %s. reason=%s",
                      failures, _local(until), exc)
            self._block(SOURCE_YT_DLP, f"cooling down until {_local(until)} after {exc}",
                        until)
            if exc.transcript and clean_transcript(exc.transcript[0]):
                return "found", (clean_transcript(exc.transcript[0]), exc.transcript[1]), ""
            return "limited", None, str(exc)
        except Exception as exc:
            self._log(logging.WARNING, job, "transcript", SOURCE_YT_DLP,
                      "Request failed. reason=%s", exc)
            return "error", None, f"yt-dlp: {exc}"
        self.queue.note_ytdlp_success()
        if transcript and clean_transcript(transcript[0]):
            return "found", (clean_transcript(transcript[0]), transcript[1]), ""
        return "empty", None, ""

    def _api_quota_left(self) -> bool:
        get_usage = getattr(self.client, "quota_usage", None)
        usage = get_usage() if get_usage is not None else None
        if usage is None:
            return True
        return usage.units_used + API_TRANSCRIPT_UNITS <= DAILY_QUOTA_UNITS - QUOTA_RESERVE_UNITS

    def _try_api(self, job: dict[str, Any]) -> tuple[str, Any, str]:
        if not self._api_quota_left():
            self._block(SOURCE_API, "today's YouTube quota is being kept for scheduling",
                        next_pacific_midnight(self.clock()))
            return "blocked", None, ""
        self.sources.youtube_api_video_lookups += 1
        self._log(logging.INFO, job, "transcript", SOURCE_API, "Requesting auto captions "
                  "(captions.list 50 units + download 200 units).")
        try:
            transcript = self.client.auto_transcript(job["video_id"])
        except Exception as exc:
            kind = getattr(exc, "kind", None)
            if kind == "AUTH":
                raise
            if kind == "LIMIT" or _is_youtube_api_limited(exc):
                reason = getattr(exc, "reason", None) or "limit"
                daily = reason in {"quotaExceeded", "dailyLimitExceeded"}
                until = next_pacific_midnight(self.clock()) if daily \
                    else self.clock() + RETRY_BASE_SECONDS
                self.sources.youtube_api_limit_reason = reason
                self._block(SOURCE_API, f"{reason} until {_local(until)}", until)
                return "limited", None, str(exc)
            self._log(logging.WARNING, job, "transcript", SOURCE_API,
                      "Request failed. reason=%s", exc)
            if kind == "PERMANENT":
                return "permanent", None, f"YouTube API: {exc}"
            return "error", None, f"YouTube API: {exc}"
        if transcript and clean_transcript(transcript[0]):
            return "found", (clean_transcript(transcript[0]), transcript[1]), ""
        return "empty", None, ""

    def _lookup(self, job: dict[str, Any]) -> TranscriptLookup:
        results: dict[str, str] = {}
        errors: list[str] = []
        for source in self.config.shorts_transcript_sources:
            if source in self.sources.blocked:
                results[source] = "blocked"
                continue
            attempt = self._try_yt_dlp if source == SOURCE_YT_DLP else self._try_api
            outcome, transcript, error = attempt(job)
            results[source] = outcome
            if error:
                errors.append(error)
            if transcript:
                return TranscriptLookup(transcript, source, results, tuple(errors))
        waits = [self.sources.blocked_until[s] for s in results
                 if results[s] in {"blocked", "limited"} and s in self.sources.blocked_until]
        return TranscriptLookup(None, None, results, tuple(errors), min(waits, default=0.0))

    def _transcript_missing(self, job: dict[str, Any], lookup: TranscriptLookup) -> None:
        outcomes = set(lookup.results.values())
        detail = ", ".join(f"{s}={r}" for s, r in lookup.results.items())
        error = "; ".join(lookup.errors)
        if "empty" in outcomes:
            empty = int(job["empty_attempts"]) + 1
            uploaded = _as_datetime(job["published_at"]).timestamp()
            deadline = uploaded + self.config.shorts_caption_wait_hours * 3600
            now = self.clock()
            if job.get("manual_retry"):
                self._manual_review(job, "transcript", "", f"Captions are still not "
                                    f"available ({detail}).", empty_attempts=empty)
            elif now >= deadline:
                self._manual_review(
                    job, "transcript", "",
                    f"No captions {self.config.shorts_caption_wait_hours:g} hours after "
                    f"upload ({detail}). The video may have no speech.", empty_attempts=empty,
                )
            else:
                until = min(now + retry_delay_seconds(empty, self.rng), deadline)
                self._wait(job, "transcript", "", f"Captions not ready yet ({detail}).",
                           until, "no_caption_wait", empty_attempts=empty)
        elif "error" in outcomes:
            self._counted_failure(job, "transcript", "", error or detail,
                                  "transcript_retry_scheduled")
        elif "permanent" in outcomes:
            self._manual_review(job, "transcript", "", error or detail)
        else:
            self._wait(job, "transcript", "", "Transcript sources are limited: "
                       + "; ".join(self.sources.blocked.values()), lookup.wait_until,
                       "source_wait")

    # ------------------------------------------------------------- metadata
    def _metadata(self, job: dict[str, Any]) -> GeneratedMetadata | None:
        transcript, language = job["transcript"], job["transcript_language"] or ""
        source = self.config.ai_provider
        if not self.ai_checked:
            check = getattr(self.generator, "check_model", None)
            if check is not None:
                check()
            self.ai_checked = True
        self._log(logging.INFO, job, "metadata", source, "Requesting title and description.")
        try:
            generated = self.generator.generate(transcript, language)
        except AIConfigError:
            raise
        except LimitedError as exc:
            until = self.clock() + (exc.retry_after or RETRY_BASE_SECONDS)
            self.ai_blocked = f"{exc} Next try after {_local(until)}."
            self.result.waits.append(f"{source}: {self.ai_blocked}")
            self._wait(job, "metadata", source, str(exc), until, "metadata_wait")
            return None
        except Exception as exc:
            self._counted_failure(job, "metadata", source, f"Invalid or failed AI response: "
                                  f"{exc}", "metadata_retry_scheduled")
            return None
        self.queue.mark_ready(job["video_id"], generated.title, generated.description,
                              job["transcript_source"] or "unknown", language, self.clock())
        return generated

    # -------------------------------------------------------------- schedule
    def _schedule(self, job: dict[str, Any], metadata: GeneratedMetadata) -> None:
        video_id = job["video_id"]
        cfg = self.config
        publish_at = plan_publish_times(
            1, datetime.fromtimestamp(self.clock(), SCHEDULE_TZ),
            self.existing + self.planned + self._ai_slots()[0],
            daytime.fromisoformat(cfg.shorts_window_start),
            daytime.fromisoformat(cfg.shorts_window_end),
            cfg.shorts_gap_hours, cfg.shorts_window_enabled,
        )[0]
        local_time = publish_at.isoformat()
        if not self.apply:
            self.queue.event(video_id, "previewed", local_time, self.clock())
            print(f"PREVIEW {video_id}: {local_time} Asia/Kolkata")
            print(f"  Title: {metadata.title}")
            print(f"  Description: {with_help_line(metadata.description)}")
            self.planned.append(publish_at)
            self.result.previewed += 1
            return
        if self.writes_blocked:
            return  # stays ready; scheduled on a later run
        resource = build_video_update(self.videos_by_id[video_id], metadata, publish_at)
        self.queue.event(video_id, "schedule_requested", local_time, self.clock())
        self._log(logging.INFO, job, "schedule", SOURCE_API,
                  "videos.update to private, publish at %s.", local_time)
        try:
            updated = self.client.update_video(resource)
        except Exception as exc:
            kind = getattr(exc, "kind", None)
            if kind == "AUTH":
                raise
            if kind == "LIMIT" or _is_youtube_api_limited(exc):
                self.queue.mark_schedule_failure(video_id, str(exc), self.clock())
                self.writes_blocked = str(exc)
                self.result.waits.append(
                    f"YouTube updates: {exc} YouTube's quota for this Google project is used "
                    "up, so this run stopped. Choose another Google client in Settings and "
                    "press Run now, or wait until midnight Pacific Time when it resets.")
                self._log(logging.WARNING, job, "schedule", SOURCE_API,
                          "YouTube limit reached; ending this run. reason=%s", exc)
                self.result.failed += 1
                return
            if kind == "PERMANENT":
                self._manual_review(job, "schedule", SOURCE_API, f"YouTube refused the "
                                    f"update: {exc}")
                return
            self._counted_failure(job, "schedule", SOURCE_API, f"Update failed: {exc}",
                                  "schedule_retry_scheduled")
            return
        status = updated.get("status") or {}
        expected_at = resource["status"]["publishAt"]
        returned_at = status.get("publishAt")
        if status.get("privacyStatus") != "private" or not returned_at \
                or _as_datetime(returned_at) != _as_datetime(expected_at):
            # The update may have been applied, so never send it again automatically.
            self._manual_review(job, "schedule", SOURCE_API, "YouTube did not confirm the "
                                f"private status and publish time {expected_at}; check the "
                                "video in YouTube Studio.")
            return
        self.queue.mark_scheduled(video_id, expected_at, self.clock())
        self._log(logging.INFO, job, "schedule", SOURCE_API,
                  "Scheduled for %s Asia/Kolkata.", local_time)
        print(f"SCHEDULED {video_id}: {local_time} Asia/Kolkata")
        self.planned.append(publish_at)
        self.result.scheduled += 1

    # ------------------------------------------------------------------ jobs
    def _process(self, job: dict[str, Any]) -> bool:
        """Work on one job. Returns False if nothing could be done yet (job untouched)."""
        video_id = job["video_id"]
        has_metadata = bool(job["title"] and job["description"])
        if has_metadata and self.writes_blocked and self.apply:
            return False
        if not has_metadata and not job["transcript"] and not self._sources_available():
            return False
        if not has_metadata and self.ai_blocked:
            return False
        self.queue.event(
            video_id, "processing_started",
            f"status={job['status']}; retry_attempts={job['retry_attempts']}; "
            f"empty_attempts={job['empty_attempts']}; manual={job['manual_retry']}",
            self.clock(),
        )
        if has_metadata:
            self._schedule(job, GeneratedMetadata(job["title"], job["description"]))
            return True
        if not job["transcript"]:
            lookup = self._lookup(job)
            detail = ", ".join(f"{s}={r}" for s, r in lookup.results.items())
            self.queue.event(video_id, "transcript_lookup", detail, self.clock())
            if not lookup.transcript:
                self._transcript_missing(job, lookup)
                return True
            text, language = lookup.transcript
            self.queue.save_transcript(video_id, text, lookup.source or "unknown",
                                       language, self.clock())
            job = self.queue.get_job(video_id) or job
        metadata = self._metadata(job)
        if metadata is not None:
            self._schedule(self.queue.get_job(video_id) or job, metadata)
        return True

    def run(self) -> ScheduleRun:
        self._refresh()
        if not self.videos_by_id:
            print(f"No unlisted Shorts uploaded after {self.cutoff.isoformat()} are eligible.")
            return self.result
        for video_id in sorted((self.only or set()) - set(self.videos_by_id)):
            print(f"{video_id} is not an eligible unlisted Short (it may be private, public, "
                  "already scheduled or uploaded before the cutoff); it was left alone.")
        counts = self.queue.counts()
        print("Shorts queue: " + ", ".join(
            f"{status}={count}" for status, count in sorted(counts.items())))
        handled: set[str] = set()
        worked_since_refresh = 0
        while not self.limit or self.result.considered < self.limit:
            job = self._next_job(handled)
            if job is None:
                break
            if self._is_retry(job) and worked_since_refresh:
                try:
                    self._refresh()  # new Shorts always go before a retry
                except Exception as exc:
                    if getattr(exc, "kind", None) == "AUTH":
                        raise
                    log.warning("step=list_uploads Could not re-check uploads; stopping "
                                "retries this run. reason=%s", exc)
                    break
                worked_since_refresh = 0
                job = self._next_job(handled)
                if job is None:
                    break
            handled.add(job["video_id"])
            if self._process(job):
                self.result.considered += 1
                worked_since_refresh += 1
            if self.writes_blocked and self.apply:
                # Nothing more can be scheduled; end now so Run now (e.g. with another
                # Google client) isn't blocked for many minutes by caption requests.
                log.info("step=run Ending the run early: YouTube updates are blocked.")
                break
        if not self.result.considered:
            print("No Shorts jobs are due; queued retries will be picked up on a later run.")
        self._summary()
        return self.result

    def _summary(self) -> None:
        r = self.result
        print(
            f"Scheduler summary: {r.considered} considered, {r.skipped} transcript-unavailable, "
            f"{r.deferred} deferred, {r.previewed} previewed, {r.scheduled} scheduled, "
            f"{r.failed} failed, {r.manual_review} manual review."
        )
        s = self.sources
        api_limit = f"; limit reason={s.youtube_api_limit_reason}" \
            if s.youtube_api_limit_reason else ""
        yt_dlp_limit = "; HTTP 429 rate-limited" if s.yt_dlp_rate_limited else ""
        print(
            "Transcript lookup totals: "
            f"YouTube Data API {s.youtube_api_video_lookups} video(s){api_limit}; "
            f"yt-dlp {s.yt_dlp_video_lookups} video(s){yt_dlp_limit}."
        )
        for wait in r.waits:
            print(f"Waiting: {wait}")
        if r.review_ids:
            print(f"Needs manual review: {', '.join(r.review_ids)} "
                  "(see logs\\failures.log or `shortlark shorts list`).")


def run_schedule_job(
    config: YouTubeConfig,
    client: YouTubeSchedulerClient,
    apply: bool = False,
    max_videos: int | None = None,
    now: datetime | None = None,
    generator: MetadataGenerator | None = None,
    job_queue: ShortsSchedulerQueue | None = None,
    *,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
    rng: Callable[[], float] | None = None,
    video_ids: Iterable[str] | None = None,
) -> ScheduleRun:
    """Run the scheduler once. `video_ids` limits the run to those Shorts.
    `now`/`clock`, `sleep` and `rng` exist for tests."""
    limit = config.shorts_max_videos if max_videos is None else max_videos
    if limit < 0:
        raise SchedulerError("max_videos must be 0 (unlimited) or more.")
    if clock is None:
        clock = (lambda: _as_datetime(now).timestamp()) if now is not None \
            else (lambda: time.time())
    generator = generator or MetadataGenerator(
        config.ai_provider, config.ai_model, config.ai_api_key,
        config.ai_min_interval_seconds,
    )
    args = (config, client)
    kwargs = dict(apply=apply, limit=limit, generator=generator, clock=clock,
                  sleep=sleep or (lambda seconds: time.sleep(seconds)),
                  rng=rng or random.random,
                  only=set(video_ids) if video_ids else None)
    if job_queue is not None:
        return _Run(*args, job_queue, **kwargs).run()
    with ShortsSchedulerQueue(":memory:") as temporary_queue:
        return _Run(*args, temporary_queue, **kwargs).run()

