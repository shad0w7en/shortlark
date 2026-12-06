"""AI Shorts worker: one saved replay at a time, one step at a time.

  transcribe (local) -> plan (AI) -> render (once) -> upload (private) -> schedule

Each finished step is saved, so a restart continues from there. When to work:
  after_stream  wait while OBS is streaming or recording; work when both stop or OBS closes
  live          work at once, transcribing on a few CPU threads and rendering at low
                priority so the game and the stream do not lag

Failures:
  temporary (network, AI reply, FFmpeg)  retried with backoff and jitter (honouring
                                         Retry-After), then held for the user
  rate/quota/channel limits, sign-in     wait without counting an attempt; uploads
                                         pause together with the normal uploader
  bad AI key/model, refused by YouTube   held for the user at once
  replay missing or broken               failed

No duplicate uploads: the upload session is saved before any video data is sent. After a
crash, YouTube is asked how far that session got; if that cannot be known, the Short is
held ("unclear upload") until the user checks YouTube Studio, and is never re-uploaded on
its own. A publish time that has passed, or is too close, is replaced by a new slot first;
nothing is ever published immediately.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from datetime import time as daytime
from pathlib import Path
from typing import Any

from stream_clipper import audio_levels, edit_plan, render, transcribe
from stream_clipper.ai_jobs import (
    DONE,
    FAILED,
    HELD,
    REVIEW,
    UNCLEAR_UPLOAD,
    WAITING,
    AiJobs,
    snapshot_from_json,
)
from stream_clipper.cam_track import CamRun, cam_runs
from stream_clipper.clipper import output_name, unique_path
from stream_clipper.config import Config
from stream_clipper.faces import FaceTrack
from stream_clipper.ffmpeg import FfmpegError, has_encoder, probe
from stream_clipper.geometry import IntBox
from stream_clipper.layout import plan_layout
from stream_clipper.log import FAILURES_LOGGER, get_logger
from stream_clipper.notify import Notifier
from stream_clipper.publish_slots import AI_SHORTS, PublishSlots, Window
from stream_clipper.queue_db import UploadQueue
from stream_clipper.shorts_errors import AIConfigError, LimitedError, SchedulerError
from stream_clipper.shorts_planning import SCHEDULE_TZ, _as_datetime, with_help_line
from stream_clipper.shorts_scheduler import retry_delay_seconds
from stream_clipper.titles import _fit_tags, build_metadata
from stream_clipper.uploader import (
    KEY_AUTH_PAUSED,
    KEY_AUTH_TOKEN_MTIME,
    KEY_LIMIT_REASON,
    KEY_LIMIT_UNTIL,
)
from stream_clipper.youtube import AUTH, LIMIT, PERMANENT, YouTubeError, next_pacific_midnight

log = get_logger("ai_shorts")
failures_log = get_logger(FAILURES_LOGGER.removeprefix("stream_clipper."))

KEY_AI_WORKING = "ai.working"   # {"job": id, "step": ..., "name": ..., "since": t}
LIVE_CPU_THREADS = 2
LIMIT_WAIT = 60.0               # recheck a rate limit without a Retry-After this soon
PAUSED_RECHECK = 60.0
SAFE_MARGIN_MINUTES = 10        # a booked time closer than this is moved before use


class _Outcome(Exception):
    """How a step failed: kind is temporary | limit | hold | failed."""

    def __init__(self, kind: str, message: str, wait: float | None = None,
                 error_kind: str | None = None):
        super().__init__(message)
        self.kind, self.wait, self.error_kind = kind, wait, error_kind


def classify(exc: BaseException, step: str) -> _Outcome:
    if isinstance(exc, _Outcome):
        return exc
    if isinstance(exc, AIConfigError):
        return _Outcome("hold", f"The AI service refused the request: {exc}", None, "ai_config")
    if isinstance(exc, LimitedError):
        return _Outcome("limit", str(exc), exc.retry_after or LIMIT_WAIT, "ai_limit")
    if isinstance(exc, SchedulerError):
        return _Outcome("temporary", f"AI problem: {exc}", None, "ai")
    if isinstance(exc, YouTubeError):
        if exc.kind == LIMIT:
            quota = exc.reason in {"quotaExceeded", "dailyLimitExceeded"}
            return _Outcome("limit", str(exc), None, "youtube_quota" if quota else "youtube_limit")
        if exc.kind == AUTH:
            return _Outcome("limit", str(exc), None, "youtube_auth")
        if exc.kind == PERMANENT:
            return _Outcome("hold", f"YouTube refused it: {exc}", None, "youtube_refused")
        return _Outcome("temporary", str(exc), None, "youtube")
    if isinstance(exc, ImportError):
        return _Outcome("hold", "Speech recognition is not installed in this copy of "
                        "Shortlark. Install the latest Shortlark, then press Retry.", None,
                        "not_installed")
    if isinstance(exc, FileNotFoundError):
        return _Outcome("failed", f"The replay file is gone: {exc}", None, "missing")
    if isinstance(exc, FfmpegError | transcribe.TranscribeError):
        return _Outcome("temporary", str(exc), None, step)
    return _Outcome("temporary", f"Unexpected problem ({type(exc).__name__}): {exc}", None,
                    step)


def with_pan(lay: Any, pan: tuple[tuple[float, float], ...], start: float, end: float,
             width: int) -> Any:
    """The layout with the camera path for one piece (replay start..end): the crop's left
    edge in pixels, timed from the piece's start. A still camera is just a fixed crop."""
    s = lay.single
    points = [(round(t - start, 3), int(min(max(cx * width - s.w / 2, 0), width - s.w)) // 2 * 2)
              for t, cx in pan]
    length = end - start
    before = [pt for pt in points if pt[0] < 0][-1:]
    after = [pt for pt in points if pt[0] > length][:1]
    points = before + [pt for pt in points if 0 <= pt[0] <= length] + after
    if len({x for _t, x in points}) == 1:
        return dataclasses.replace(lay, single=IntBox(points[0][1], s.y, s.w, s.h))
    return dataclasses.replace(lay, pan=tuple(points))


def run_name(runs: list[CamRun], t: float) -> str:
    """The scene name of the cam place on screen at replay time t (for the log)."""
    for r in runs:
        if r.start <= t + 1e-6 < r.end and r.place is not None:
            where = f" face at {r.face_x:.0%}" if r.face_x is not None else ""
            return f"{r.place.scene}{where}"
    return "no cam"


class AiShortsWorker:
    def __init__(
        self,
        cfg: Config,
        jobs: AiJobs,
        queue: UploadQueue,
        slots_path: Path,
        ffmpeg: Path,
        ffprobe: Path,
        output_dir: Path,
        *,
        transcriber_factory: Callable[[bool], Any],
        ai_factory: Callable[[], Any],
        youtube_factory: Callable[[], Any],
        paused: Callable[[], str | None],
        obs_busy: Callable[[], bool],
        face_finder: Callable[[Path, Any], Any] | None = None,
        notifier: Notifier | None = None,
        dry_run: bool = False,
        token_path: Path | None = None,
        clock: Callable[[], float] = time.time,
        rng: Callable[[], float] | None = None,
    ):
        self.cfg, self.jobs, self.queue = cfg, jobs, queue
        self.slots_path = slots_path
        self.ffmpeg, self.ffprobe, self.output_dir = ffmpeg, ffprobe, output_dir
        self.transcriber_factory = transcriber_factory
        self.ai_factory, self.youtube_factory = ai_factory, youtube_factory
        self.paused, self.obs_busy = paused, obs_busy
        self.face_finder = face_finder
        self.notifier = notifier or Notifier(False)
        self.dry_run, self.token_path = dry_run, token_path
        self.clock = clock
        import random

        self.rng = rng or random.random
        self.live = cfg.ai_shorts.process_when == "live"
        self._transcriber: Any = None
        self._ai: Any = None
        self._youtube: Any = None
        self._nvenc: bool | None = None
        self._told_same_tracks = False  # one notification per run, not per Short
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    # ---------------------------------------------------------------- logging
    def _log(self, level: str, job: dict, step: str, source: str, message: str) -> None:
        attempt = f"{int(job.get('attempts') or 0) + 1}/{self.cfg.ai_shorts.max_attempts}"
        getattr(log, level)("job=%s video=%s step=%s source=%s attempt=%s %s", job["id"],
                            job.get("video_id") or "-", step, source, attempt, message)

    def _event(self, job: dict, step: str, event: str, details: str = "") -> None:
        self.jobs.event(job["id"], step, event, details, self.clock())

    # ---------------------------------------------------------------- one step
    def process_one(self) -> str:
        """Run one step of one due job: 'idle', 'gated', 'paused', 'progress' or 'problem'."""
        due = self.jobs.next_due_at()
        if due is None or due > self.clock():
            return "idle"                  # nothing due: do not ask OBS
        if not self.live and self.obs_busy():
            return "gated"
        job = self.jobs.claim_next(self.clock())
        if job is None:
            return "idle"
        step = {"saved": "transcribe", "transcribed": "plan", "planned": "render",
                "rendered": "upload", "uploaded": "schedule"}.get(job["step"])
        if step is None:  # already scheduled
            self.jobs.update(job["id"], self.clock(), status=DONE)
            return "progress"
        if step in ("upload", "schedule") and not self.dry_run:
            why = self.paused()
            if why:
                self.jobs.update(job["id"], self.clock(), status=WAITING, last_error=why,
                                 error_kind="paused",
                                 next_attempt_at=self.clock() + PAUSED_RECHECK)
                return "paused"
        self.queue.set_state(KEY_AI_WORKING, json.dumps(
            {"job": job["id"], "step": step, "name": Path(job["replay_path"]).name,
             "since": self.clock()}))
        try:
            getattr(self, f"_{step}")(job)
            return "progress"
        except Exception as exc:
            self._failed(job, step, classify(exc, step))
            return "problem"
        finally:
            self.queue.set_state(KEY_AI_WORKING, None)

    def _done_step(self, job: dict, step_done: str, details: str = "", **values: Any) -> None:
        status = values.pop("status", WAITING)
        self.jobs.update(job["id"], self.clock(), step=step_done, status=status,
                         attempts=0, next_attempt_at=0, last_error=None, error_kind=None,
                         **values)
        self._event(job, step_done, step_done, details)
        self._log("info", job, step_done, "-", f"Finished: {details}")

    def _failed(self, job: dict, step: str, out: _Outcome) -> None:
        now = self.clock()
        attempts = int(job.get("attempts") or 0)
        if out.kind == "limit":
            wait = out.wait if out.wait is not None else self._pause_uploads(out)
            self.jobs.update(job["id"], now, status=WAITING, next_attempt_at=now + wait,
                             last_error=str(out), error_kind=out.error_kind)
            self._event(job, step, "waiting", f"{out}; next try in {wait:.0f} s")
            self._log("warning", job, step, out.error_kind or "-",
                      f"Waiting {wait:.0f} s (not counted as an attempt): {out}")
            return
        if out.kind == "temporary" and attempts + 1 < self.cfg.ai_shorts.max_attempts:
            delay = retry_delay_seconds(attempts + 1, self.rng)
            self.jobs.update(job["id"], now, status=WAITING, attempts=attempts + 1,
                             next_attempt_at=now + delay, last_error=str(out),
                             error_kind=out.error_kind)
            self._event(job, step, "retry", f"{out}; retry in {delay:.0f} s")
            self._log("warning", job, step, out.error_kind or "-",
                      f"Failed, retrying in {delay:.0f} s: {out}")
            return
        status = FAILED if out.kind == "failed" else HELD
        message = str(out) if out.kind != "temporary" else \
            f"{out} (gave up after {attempts + 1} attempts)"
        self.jobs.update(job["id"], now, status=status, attempts=attempts + 1,
                         last_error=message, error_kind=out.error_kind)
        self._event(job, step, status, message)
        self._log("error", job, step, out.error_kind or "-", f"{status}: {message}")
        failures_log.error("AI Short %s (%s) %s at step %s: %s", job["id"],
                           Path(job["replay_path"]).name, status, step, message)
        self.notifier.notify("Short needs you" if status == HELD else "Short failed",
                             f"{Path(job['replay_path']).name}: {message}")

    def _pause_uploads(self, out: _Outcome) -> float:
        """Pause every upload (this worker and the uploader) like the uploader does."""
        now = self.clock()
        if out.error_kind == "youtube_auth":
            self.queue.set_state(KEY_AUTH_PAUSED, "1")
            mtime = ""
            if self.token_path is not None and self.token_path.exists():
                mtime = str(self.token_path.stat().st_mtime)
            self.queue.set_state(KEY_AUTH_TOKEN_MTIME, mtime)
            self._youtube = None
            self.notifier.notify("YouTube login needed", str(out))
            return PAUSED_RECHECK
        quota = out.error_kind == "youtube_quota"   # the project's daily allowance
        until = next_pacific_midnight(now) if quota else \
            now + self.cfg.youtube.limit_pause_hours * 3600
        self.queue.set_state(KEY_LIMIT_UNTIL, str(until))
        self.queue.set_state(KEY_LIMIT_REASON, "quotaExceeded" if quota
                             else "uploadLimitExceeded")
        self.notifier.notify("Uploads paused", f"{out} (about {(until - now) / 3600:.0f} h)")
        return until - now

    # ---------------------------------------------------------------- steps
    def _replay(self, job: dict) -> Path:
        path = Path(job["replay_path"])
        if not path.exists():
            raise FileNotFoundError(path.name)
        return path

    def _transcribe(self, job: dict) -> None:
        replay = self._replay(job)
        try:
            info = probe(self.ffprobe, replay)
        except FfmpegError as exc:
            raise _Outcome("failed", f"{replay.name} looks broken: {exc}", None,
                           "broken") from None
        a = self.cfg.ai_shorts
        voice = [a.mic_track] if a.mic_track else self.cfg.clip.audio_tracks
        levels = audio_levels.measure(self.ffmpeg, replay, info.audio_streams, voice,
                                      a.game_track)
        if a.mic_track and levels.same_sound:
            note = (f"OBS tracks {a.mic_track} and {a.game_track} have the same sound, so "
                    "pauses are only cut when everything is quiet. To fix it: in OBS open "
                    "Edit > Advanced Audio Properties and tick only your mic on track "
                    f"{a.mic_track} and only game or desktop audio on track {a.game_track}.")
            self._event(job, "transcribe", "note", note)
            self._log("warning", job, "transcribe", "levels", note)
            if not self._told_same_tracks:
                self._told_same_tracks = True
                self.notifier.notify("Check your OBS audio tracks", note)
        if self._transcriber is None:
            self._transcriber = self.transcriber_factory(self.live)
        text = transcribe.transcribe_file(self._transcriber, self.ffmpeg, replay, voice,
                                          info.audio_streams)
        faces = self._faces(job, replay, info)
        self._done_step(job, "transcribed",
                        f"{len(text.words)} words, language {text.language or '-'}, "
                        f"{text.device or '-'} in {text.seconds:.1f} s",
                        transcript=json.dumps(text.to_json(), ensure_ascii=False),
                        levels=json.dumps(levels.to_json()), faces=faces)

    def _faces(self, job: dict, replay: Path, info: Any) -> str | None:
        """Where the faces are, to follow the cam. Optional: any problem means the Short is
        laid out from the OBS snapshot alone."""
        if self.face_finder is None:
            return None
        try:
            track = self.face_finder(replay, info)
        except Exception as exc:
            self._log("warning", job, "transcribe", "faces",
                      f"Could not look for faces ({exc}); using the OBS layout only.")
            return None
        return None if track is None else json.dumps(track.to_json())

    def _ask(self, system: str, user: str) -> dict[str, Any]:
        if self._ai is None:
            ai = self.ai_factory()
            ai.check_model()
            self._ai = ai
        return self._ai.ask_json(system, user)

    def _plan(self, job: dict) -> None:
        replay = self._replay(job)
        info = probe(self.ffprobe, replay)
        when = datetime.fromtimestamp(job["saved_at"], self.cfg.tz)
        template = build_metadata(self.cfg.youtube, when, job["scene"], int(job["id"]))
        a = self.cfg.ai_shorts
        plan = edit_plan.make_plan(
            transcribe.Transcript.from_json(json.loads(job["transcript"])),
            audio_levels.Levels.from_json(json.loads(job["levels"])), info.duration,
            job["game"], self._ask, (template.title, template.description),
            quiet_db=a.quiet_db, silence_seconds=a.silence_seconds,
            max_seconds=self.cfg.clip.max_seconds, want_hook=a.hook)
        if not a.captions:
            plan.captions = []
        for note in plan.notes:
            self._event(job, "planned", "note", note)
        self._done_step(job, "planned", f"{plan.seconds:.1f} s in {len(plan.segments)} "
                        f"part(s); title {plan.title!r}",
                        plan=json.dumps(plan.to_json(), ensure_ascii=False))

    def _clip_config(self):
        clip = self.cfg.clip
        if clip.encoder == "libx264":  # use the NVIDIA encoder when there is one
            if self._nvenc is None:
                self._nvenc = has_encoder(self.ffmpeg, "h264_nvenc")
            if self._nvenc:
                clip = dataclasses.replace(clip, encoder="h264_nvenc")
        return clip

    def _layouts(self, job: dict, snapshot: Any, info: Any, segments: list[tuple[float, float]],
                 clip: Any) -> tuple[list[tuple[float, float]], list[Any]]:
        """The kept parts, split where the cam moves, each with its layout."""
        track = None
        if job.get("faces"):
            track = FaceTrack.from_json(json.loads(job["faces"]))
        runs = cam_runs(snapshot, track, info.duration, clip.fullscreen_threshold)

        def layout_for(run: CamRun, start: float, end: float) -> Any:
            if run.place is None or snapshot is None:
                return plan_layout(snapshot, info.width, info.height, clip)
            here = dataclasses.replace(snapshot, scene=run.place.scene, facecam=run.place.box,
                                       facecam_raw=run.place.box, facecam_visible=True,
                                       coverage=run.place.coverage)
            lay = plan_layout(here, info.width, info.height, clip, face_x=run.face_x)
            if run.pan and lay.kind == "single" and lay.single is not None:
                lay = with_pan(lay, run.pan, start, end, info.width)
            return lay

        pieces: list[tuple[float, float]] = []
        layouts: list[Any] = []
        for a, b in segments:
            for run in runs:
                start, end = max(a, run.start), min(b, run.end)
                if end - start <= 0:
                    continue
                lay = layout_for(run, start, end)
                joins = abs(pieces[-1][1] - start) < 1e-6 if pieces else False
                if joins and (end - start < 0.1 or lay == layouts[-1]):
                    pieces[-1] = (pieces[-1][0], end)   # same layout or a sliver: join
                    continue
                pieces.append((start, end))
                layouts.append(lay)
        if not pieces:   # pragma: no cover - segments always lie inside the replay
            return segments, [plan_layout(snapshot, info.width, info.height, clip)]
        if len(set(layouts)) > 1:
            summary = "; ".join(
                f"{a:.1f}-{b:.1f} s {lay.kind} ({run_name(runs, a)})"
                for (a, b), lay in zip(pieces, layouts, strict=True))
            self._event(job, "render", "layout", summary)
            self._log("info", job, "render", "layout", f"The cam moves: {summary}")
            return pieces, layouts
        return segments, layouts[:1]

    def _render(self, job: dict) -> None:
        replay = self._replay(job)
        info = probe(self.ffprobe, replay)
        plan = edit_plan.EditPlan.from_json(json.loads(job["plan"]))
        snapshot = snapshot_from_json(job["snapshot"])
        clip = self._clip_config()
        segments, layouts = self._layouts(job, snapshot, info, plan.segments, clip)
        layout = layouts[0]
        when = datetime.fromtimestamp(job["saved_at"], self.cfg.tz)
        dst = Path(job["output_path"]) if job["output_path"] else \
            unique_path(self.output_dir / output_name(replay, when))
        workdir = Path(tempfile.mkdtemp(prefix="shortlark-ai-"))
        try:
            render.render(self.ffmpeg, replay, dst, layout, clip, info, segments,
                          plan.captions, plan.hook, workdir, low_priority=self.live,
                          layouts=layouts if len(set(layouts)) > 1 else None)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        review = self.cfg.ai_shorts.review_before_upload
        self._done_step(job, "rendered", f"{dst.name} ({layout.kind}, {plan.seconds:.0f} s)",
                        output_path=str(dst), status=REVIEW if review else WAITING)
        if review:
            self.notifier.notify("Short ready to review", f"{plan.title}\n{dst.name}", dst)
        if self.cfg.clip.delete_source_after_clip:  # only now that the render succeeded
            try:
                replay.unlink()
                self._event(job, "rendered", "source_deleted", replay.name)
            except OSError as exc:
                log.warning("job=%s step=render Could not delete %s: %s", job["id"],
                            replay.name, exc)

    # ---------------------------------------------------------------- YouTube
    def _client(self) -> Any:
        if self._youtube is None:
            self._youtube = self.youtube_factory()
        return self._youtube

    def _window(self) -> Window:
        a = self.cfg.ai_shorts
        return Window(daytime.fromisoformat(a.window_start), daytime.fromisoformat(a.window_end),
                      a.min_lead_minutes)

    def _book(self, job: dict) -> datetime:
        with PublishSlots(self.slots_path) as slots:
            return slots.book(AI_SHORTS, str(job["id"]),
                              datetime.fromtimestamp(self.clock(), SCHEDULE_TZ),
                              self.cfg.ai_shorts.gap_hours, self._window(),
                              self.cfg.youtube.shorts_gap_hours)

    def _upload(self, job: dict) -> None:
        plan = edit_plan.EditPlan.from_json(json.loads(job["plan"]))
        clip = Path(job["output_path"])
        tags = _fit_tags([*self.cfg.youtube.tags, *(t.lstrip("#") for t in plan.hashtags),
                          *([job["game"]] if job["game"] else [])])
        description = with_help_line(plan.description)
        if self.dry_run:
            slot = self._planned_slot(job)
            with PublishSlots(self.slots_path) as slots:  # a dry run keeps no booking
                slots.release(AI_SHORTS, str(job["id"]))
            log.info("job=%s step=upload source=dry-run DRY RUN: would upload %s as private "
                     "with title %r and publish it at %s. Nothing was sent to YouTube.",
                     job["id"], clip.name, plan.title, slot.isoformat())
            self._done_step(job, "scheduled", f"dry run; would publish at {slot.isoformat()}",
                            publish_at=slot.isoformat(), status=DONE)
            return
        if not clip.is_file():
            raise _Outcome("hold", f"The rendered Short {clip.name} is missing. Retry to "
                           "make it again.", None, "missing_render")
        session, offset = job["upload_session"], 0
        if session:
            state, detail = self._client().upload_status(session, clip.stat().st_size)
            self._event(job, "rendered", "upload_check", f"session state: {state}")
            if state == "done":
                return self._uploaded(job, detail.get("id"), detail.get("status"))
            if state == "partial":
                offset = int(detail)
            else:
                found = self._find_on_channel(job, plan.title)
                if found is not None:
                    return self._uploaded(job, found["id"], found.get("status"))
                raise _Outcome("hold", "It is unclear whether the upload finished. Check "
                               "YouTube Studio: if the Short is not there, press Upload "
                               "again.", None, UNCLEAR_UPLOAD)
        if job["publish_at"] is None:
            slot = self._book(job)
            self.jobs.update(job["id"], self.clock(), publish_at=slot.isoformat())
        if not session:
            self.jobs.update(job["id"], self.clock(), upload_started_at=self.clock())
        self._log("info", job, "upload", "youtube_api",
                  f"Uploading {clip.name} as private" + (f" from byte {offset}" if offset
                                                          else ""))

        def save_session(uri: str) -> None:
            self.jobs.update(job["id"], self.clock(), upload_session=uri)
            self._event(job, "rendered", "upload_session", "YouTube upload session started")

        y = self.cfg.youtube
        result = self._client().upload(
            clip, plan.title, description, tags, "private", category_id=y.category_id,
            made_for_kids=y.made_for_kids, notify_subscribers=y.notify_subscribers,
            session_uri=session, start_offset=offset, on_session=save_session)
        self._uploaded(job, result.video_id, result.status)

    def _find_on_channel(self, job: dict, title: str) -> dict | None:
        started = float(job["upload_started_at"] or job["created_at"]) - 120
        matches = [v for v in self._client().uploaded_videos()
                   if (v.get("snippet") or {}).get("title") == title
                   and _as_datetime(v["snippet"]["publishedAt"]).timestamp() >= started]
        return matches[0] if len(matches) == 1 else None

    def _uploaded(self, job: dict, video_id: str | None, status: dict | None) -> None:
        if not video_id:
            raise _Outcome("hold", "YouTube finished the upload but sent no video ID. Check "
                           "YouTube Studio.", None, UNCLEAR_UPLOAD)
        with PublishSlots(self.slots_path) as slots:
            slots.set_video(AI_SHORTS, str(job["id"]), video_id)
        self._done_step(job, "uploaded", f"video {video_id} (private)", video_id=video_id,
                        upload_status=json.dumps(status or {}), upload_session=None)
        self.notifier.notify("Short uploaded", f"https://youtu.be/{video_id} (private until "
                                               "its publish time)")
        if self.cfg.youtube.delete_clip_after_upload:
            try:
                Path(job["output_path"]).unlink()
            except OSError as exc:
                log.warning("job=%s Could not delete %s: %s", job["id"], job["output_path"],
                            exc)

    def _planned_slot(self, job: dict) -> datetime:
        """The booked publish time, moved to a new slot if it has passed or is too close."""
        now = datetime.fromtimestamp(self.clock(), SCHEDULE_TZ)
        if job["publish_at"]:
            booked = _as_datetime(job["publish_at"])
            if booked >= now + timedelta(minutes=SAFE_MARGIN_MINUTES):
                return booked
            self._event(job, job["step"], "slot_moved",
                        f"{booked.isoformat()} has passed or is too close; picking a new time")
        slot = self._book(job)
        self.jobs.update(job["id"], self.clock(), publish_at=slot.isoformat())
        return slot

    def _schedule(self, job: dict) -> None:
        slot = self._planned_slot(job)
        status = json.loads(job["upload_status"] or "{}")
        try:
            reply = self._client().set_publish_time(job["video_id"], status, slot)
        except YouTubeError as exc:
            if exc.reason != "invalidPublishAt":
                raise
            self.jobs.update(job["id"], self.clock(), publish_at=None)
            raise _Outcome("temporary", f"YouTube did not accept {slot.isoformat()}; a new "
                           "time will be picked.", None, "publish_at") from None
        got = (reply or {}).get("status") or {}
        if got.get("privacyStatus") != "private" or not got.get("publishAt"):
            raise _Outcome("hold", "YouTube did not confirm the private status and publish "
                           "time. Check the Short in YouTube Studio.", None, "unconfirmed")
        with PublishSlots(self.slots_path) as slots:
            slots.confirm(AI_SHORTS, str(job["id"]), job["video_id"])
        local = slot.astimezone(SCHEDULE_TZ).strftime("%d %b %H:%M IST")
        self._done_step(job, "scheduled", f"publishes at {slot.isoformat()}",
                        publish_at=slot.isoformat(), status=DONE)
        self.notifier.notify("Short scheduled", f"https://youtu.be/{job['video_id']} goes "
                                                f"public at {local}")

    # ---------------------------------------------------------------- thread
    def start(self) -> None:
        self.queue.set_state(KEY_AI_WORKING, None)
        n = self.jobs.recover()
        if n:
            log.info("step=recover Continuing %d AI Short(s) interrupted last time.", n)
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="ai-shorts", daemon=True)
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        told_gate = False
        while not self._stop.is_set():
            try:
                result = self.process_one()
            except Exception as exc:  # pragma: no cover - defensive
                log.error("step=loop AI Shorts worker error: %s", exc)
                result = "idle"
            if result == "gated":
                if not told_gate:
                    log.info("step=wait AI Shorts are queued until OBS stops streaming "
                             "and recording.")
                    told_gate = True
                wait = 30.0
            elif result in ("progress", "problem"):
                told_gate = False
                continue
            else:
                due = self.jobs.next_due_at()
                wait = 30.0 if due is None else max(1.0, min(30.0, due - self.clock()))
            self._wake.wait(wait)
            self._wake.clear()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=600)
