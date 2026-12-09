"""AI Shorts worker: one saved replay at a time, one step at a time.

  transcribe (local) -> plan (shortlark.in) -> render (once) -> hand to Review

Each finished step is saved, so a restart continues from there. The finished Short goes to
the same Review list as every other clip, with the AI's title, description and tags and a
suggested publish time. Nothing is uploaded from here: a Short goes to YouTube only when the
user approves that one Short in Review (see review.py and uploader.py).

When to work:
  after_stream  wait while OBS is streaming or recording; work when both stop or OBS closes
  live          work at once, transcribing on a few CPU threads and rendering at low
                priority so the game and the stream do not lag

Failures:
  temporary (network, AI reply, FFmpeg)  retried with backoff and jitter, then held for the
                                         user with the reason and a Retry button
  daily or rate limits of the AI         wait (Retry-After) without counting an attempt
  sign-in refused, not installed         held for the user at once
  replay missing or broken               failed
"""

from __future__ import annotations

import dataclasses
import json
import random
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from stream_clipper import audio_levels, edit_plan, render, transcribe
from stream_clipper.ai_jobs import DONE, FAILED, HELD, WAITING, AiJobs, snapshot_from_json
from stream_clipper.ai_titles import AIConfigError, AIError, LimitedError, ask_shortlark
from stream_clipper.cam_track import CamRun, cam_runs
from stream_clipper.clipper import output_name, unique_path
from stream_clipper.config import Config
from stream_clipper.faces import FaceTrack
from stream_clipper.ffmpeg import FfmpegError, has_encoder, probe
from stream_clipper.geometry import IntBox
from stream_clipper.layout import plan_layout
from stream_clipper.log import FAILURES_LOGGER, get_logger
from stream_clipper.notify import Notifier
from stream_clipper.queue_db import DRAFT_NONE, REVIEW, UploadQueue
from stream_clipper.titles import _fit_tags, build_metadata

log = get_logger("ai_shorts")
failures_log = get_logger(FAILURES_LOGGER.removeprefix("stream_clipper."))

EDIT_PLAN_PATH = "/api/v1/ai/edit-plan"
KEY_AI_WORKING = "ai.working"   # {"job": id, "step": ..., "name": ..., "since": t}
KEY_AI_GATED = "ai.gated"       # "1" while edits wait for OBS to stop streaming/recording
LIVE_CPU_THREADS = 2
LIMIT_WAIT = 60.0               # recheck a rate limit without a Retry-After this soon
SIGN_IN_WAIT = 15 * 60.0        # not signed in to YouTube yet: look again this soon
RETRY_BASE_SECONDS = 60.0
RETRY_MAX_SECONDS = 6 * 3600.0
RETRY_JITTER = 0.25
STEP_AFTER = {"saved": "transcribe", "transcribed": "plan", "planned": "render",
              "rendered": "handoff"}
STEP_WORDS = {"transcribe": "Listening to the clip", "plan": "Planning the edit",
              "render": "Making the video", "handoff": "Adding it to Review"}


def retry_delay_seconds(attempt: int, rng: Callable[[], float] = random.random) -> float:
    """Backoff from 60 s, doubling per attempt, up to 6 hours, plus up to 25% jitter."""
    base = RETRY_BASE_SECONDS * 2 ** min(max(attempt - 1, 0), 16)
    return min(RETRY_MAX_SECONDS, base * (1 + RETRY_JITTER * rng()))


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
        text = str(exc)
        if "couldn't use your YouTube sign-in" in text:
            return _Outcome("limit", "Waiting for you to sign in to YouTube in Settings "
                            "(the AI edit uses that sign-in).", SIGN_IN_WAIT, "sign_in")
        return _Outcome("hold", text, None, "ai_config")
    if isinstance(exc, LimitedError):
        return _Outcome("limit", f"The AI edit is at its limit for now: {exc}",
                        exc.retry_after or LIMIT_WAIT, "ai_limit")
    if isinstance(exc, AIError):
        return _Outcome("temporary", str(exc), None, "ai")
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
        ffmpeg: Path,
        ffprobe: Path,
        output_dir: Path,
        *,
        transcriber_factory: Callable[[bool], Any],
        token_provider_factory: Callable[[], Callable[[], str]],
        obs_busy: Callable[[], bool],
        face_finder: Callable[[Path, Any], Any] | None = None,
        notifier: Notifier | None = None,
        clock: Callable[[], float] = time.time,
        rng: Callable[[], float] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.cfg, self.jobs, self.queue = cfg, jobs, queue
        self.ffmpeg, self.ffprobe, self.output_dir = ffmpeg, ffprobe, output_dir
        self.transcriber_factory = transcriber_factory
        self.token_provider_factory = token_provider_factory
        self.obs_busy = obs_busy
        self.face_finder = face_finder
        self.notifier = notifier or Notifier(False)
        self.clock = clock
        self.rng = rng or random.random
        self.sleep = sleep
        self.live = cfg.ai_shorts.process_when == "live"
        self._transcriber: Any = None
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
        """Run one step of one due job: 'idle', 'gated', 'progress' or 'problem'."""
        due = self.jobs.next_due_at()
        if due is None or due > self.clock():
            return "idle"                  # nothing due: do not ask OBS
        if not self.live and self.obs_busy():
            self.queue.set_state(KEY_AI_GATED, "1")
            return "gated"
        self.queue.set_state(KEY_AI_GATED, None)
        job = self.jobs.claim_next(self.clock())
        if job is None:
            return "idle"
        step = STEP_AFTER.get(job["step"])
        if step is None:   # a step name from an old test build: nothing left to do here
            self.jobs.update(job["id"], self.clock(), status=DONE)
            return "progress"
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
            wait = out.wait if out.wait is not None else LIMIT_WAIT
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

    def _ask(self, body: dict[str, Any]) -> dict[str, Any]:
        return ask_shortlark(EDIT_PLAN_PATH, body, self.token_provider_factory(), "the AI edit",
                             sleep=self.sleep, timeout=120)

    def _template(self, job: dict) -> tuple[str, str]:
        when = datetime.fromtimestamp(job["saved_at"], self.cfg.tz)
        meta = build_metadata(self.cfg.youtube, when, job["scene"], int(job["id"]))
        return meta.title, meta.description

    def _plan(self, job: dict) -> None:
        replay = self._replay(job)
        info = probe(self.ffprobe, replay)
        a = self.cfg.ai_shorts
        plan = edit_plan.make_plan(
            transcribe.Transcript.from_json(json.loads(job["transcript"])),
            audio_levels.Levels.from_json(json.loads(job["levels"])), info.duration,
            job["game"], self._ask, self._template(job),
            quiet_db=a.quiet_db, silence_seconds=a.silence_seconds,
            max_seconds=self.cfg.clip.max_seconds, want_hook=a.hook, want_zooms=a.zooms)
        if not a.captions:
            plan.captions = []
        if not a.zooms:
            plan.zooms = []
        for note in plan.notes:
            self._event(job, "planned", "note", note)
        self._done_step(job, "planned", f"{plan.seconds:.1f} s in {len(plan.segments)} "
                        f"part(s), {len(plan.zooms)} zoom(s); title {plan.title!r}",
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
        crop_share = min(1.0, info.height * 9 / 16 / info.width) if info.width else 0.0
        runs = cam_runs(snapshot, track, info.duration, clip.fullscreen_threshold,
                        crop_share=crop_share)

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
                          layouts=layouts if len(set(layouts)) > 1 else None,
                          zooms=plan.zooms, caption_style=self.cfg.ai_shorts.caption_style)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        self._done_step(job, "rendered", f"{dst.name} ({layout.kind}, {plan.seconds:.0f} s)",
                        output_path=str(dst))

    def _handoff(self, job: dict) -> None:
        """Put the rendered Short in Review with the AI's words. Done once: after a crash
        the Review item that was already added is used."""
        clip = Path(job["output_path"] or "")
        if not clip.is_file():
            self.jobs.update(job["id"], self.clock(), step="planned")
            raise _Outcome("temporary", f"The rendered Short {clip.name} is missing; it will "
                           "be made again.", None, "missing_render")
        plan = edit_plan.EditPlan.from_json(json.loads(job["plan"]))
        item = self.queue.review_for_ai_job(int(job["id"]))
        if item is None:
            tags = _fit_tags([*self.cfg.youtube.tags, *(t.lstrip("#") for t in plan.hashtags),
                              *([job["game"]] if job["game"] else [])])
            item_id = self.queue.add(clip, plan.title, plan.description, tags,
                                     self.cfg.youtube.privacy, status=REVIEW,
                                     draft_status=DRAFT_NONE, ai_job_id=int(job["id"]))
        else:
            item_id = item.id
        self._done_step(job, "rendered", f"in Review as item {item_id}", status=DONE)
        self.notifier.notify("Short ready to review", f"{plan.title}\n{clip.name}", clip)

    # ---------------------------------------------------------------- tidying
    def tidy(self) -> int:
        """With delete_source_after_clip, delete the replays of AI Shorts that have left
        Review (approved or discarded). They are kept while the Short is in Review so
        "Make the edit again" still works. Returns how many were deleted."""
        if not self.cfg.clip.delete_source_after_clip:
            return 0
        deleted = 0
        for job in self.jobs.list(200):
            replay = Path(job["replay_path"])
            if job["status"] != DONE or not replay.exists() or \
                    self.queue.review_for_ai_job(int(job["id"])) is not None:
                continue
            try:
                replay.unlink()
                deleted += 1
                self._event(job, "rendered", "source_deleted", replay.name)
            except OSError as exc:
                log.warning("job=%s Could not delete %s: %s", job["id"], replay.name, exc)
        return deleted

    # ---------------------------------------------------------------- thread
    def start(self) -> None:
        self.queue.set_state(KEY_AI_WORKING, None)
        self.queue.set_state(KEY_AI_GATED, None)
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
            if result == "idle":
                try:
                    self.tidy()
                except Exception as exc:  # pragma: no cover - defensive
                    log.warning("step=tidy %s", exc)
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
