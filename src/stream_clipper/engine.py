"""Runs everything together: watcher -> clip worker -> AI drafts -> (user approves) ->
upload worker.

With AI Shorts on, each replay becomes an AI Shorts job instead: the AI Shorts worker
transcribes, plans, renders and adds ONE item to the same Review list. It uploads only after
the user approves it there, like every other clip.

Used by `shortlark run` and the tray app.
"""

from __future__ import annotations

import functools
import json
import os
import queue as _queue
import threading
import time
from pathlib import Path
from typing import Any

from stream_clipper import paths
from stream_clipper.clipper import ClipError, Clipper
from stream_clipper.config import Config, dry_run_active
from stream_clipper.log import get_logger
from stream_clipper.notify import Notifier
from stream_clipper.obs import ObsError, ObsSession, ObsSnapshot
from stream_clipper.queue_db import KEY_MAKING, UploadQueue
from stream_clipper.titles import game_for_scene
from stream_clipper.uploader import UploadWorker
from stream_clipper.watcher import ReplayWatcher
from stream_clipper.youtube import YouTubeClient, load_credentials

log = get_logger("engine")


class DevFolderError(ClipError):
    """A development copy would share replays with the real app (a setup problem, so
    wait_for_engine does not keep retrying as it does while OBS is closed)."""


def _same_folder(a: str | Path, b: str | Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def check_dev_replay_dir(cfg: Config, obs: ObsSession | None) -> None:
    """In development mode, refuse any replay folder the installed app may also watch:
    an empty setting (that means "OBS's Recording Path") or OBS's Recording Path itself."""
    if not paths.dev_mode():
        return
    if not cfg.paths.replay_dir:
        raise DevFolderError(
            "This development copy needs its own test replay folder. Set "
            "paths.replay_dir to a folder OBS does not record to, so it never makes Shorts "
            "from the same replays as your installed app.")
    if obs is None:
        return
    try:
        recording = obs.record_directory()
    except ObsError as exc:
        log.warning("step=dev_check Could not ask OBS for its Recording Path (%s); "
                    "using %s as the test replay folder.", exc, cfg.paths.replay_dir)
        return
    if _same_folder(recording, cfg.paths.replay_dir):
        raise DevFolderError(
            f"This development copy is set to watch {cfg.paths.replay_dir}, the same folder "
            "OBS records to, which your installed app also watches. Use a separate test "
            "replay folder.")


def resolve_replay_dir(cfg: Config, obs: ObsSession | None = None) -> Path:
    if cfg.paths.replay_dir:
        return Path(cfg.paths.replay_dir)
    obs = obs or ObsSession.from_config(cfg)
    try:
        return Path(obs.record_directory())
    except ObsError as exc:
        raise ObsError(f"paths.replay_dir is not set and OBS could not be asked for its "
                       f"Recording Path: {exc}") from None


def youtube_client_factory(cfg: Config):
    def factory() -> YouTubeClient:
        return YouTubeClient(load_credentials(cfg.token_path()))
    return factory


def token_provider_factory(cfg: Config):
    """For AI drafts: a function that returns a current YouTube access token."""
    def factory():
        return youtube_client_factory(cfg)().access_token
    return factory


def draft_writer(cfg: Config, queue: UploadQueue, ffmpeg: Path, notifier: Notifier | None):
    from stream_clipper.ai_titles import DraftWriter

    return DraftWriter(queue, ffmpeg, token_provider_factory(cfg),
                       notify=notifier.notify if notifier else None)


def ai_shorts_worker(cfg: Config, queue: UploadQueue, ffmpeg: Path, ffprobe: Path,
                     output_dir: Path, obs: ObsSession, notifier: Notifier):
    """Build the AI Shorts worker: local speech recognition and face finding, and the AI
    edit plan from shortlark.in (with the YouTube sign-in, like AI drafts)."""
    from stream_clipper.ai_jobs import AiJobs
    from stream_clipper.ai_pipeline import AiShortsWorker
    from stream_clipper.speech_helper import HelperTranscriber, helper_faces, helper_path
    from stream_clipper.transcribe import Transcriber

    a = cfg.ai_shorts
    helper = helper_path()   # the installed app runs speech recognition as its own program

    def transcriber(live: bool) -> Transcriber | HelperTranscriber:
        # live: keep the GPU for the game and use only a few CPU threads
        device, threads = ("cpu", 2) if live else (a.whisper_device, 0)
        if helper is not None:
            return HelperTranscriber(helper, a.whisper_model, device, a.language, threads)
        return Transcriber(a.whisper_model, device, a.language, cpu_threads=threads)

    found: dict[str, Any] = {}

    def faces_here(replay: Path, info: Any) -> Any:   # running from source: in this process
        from stream_clipper import faces

        if "finder" not in found:
            found["finder"] = faces.FaceFinder()
        return faces.find_faces(ffmpeg, replay, info.width, info.height, found["finder"])

    return AiShortsWorker(
        cfg, AiJobs(paths.queue_db()), queue, ffmpeg, ffprobe, output_dir,
        transcriber_factory=transcriber,
        token_provider_factory=token_provider_factory(cfg),
        face_finder=helper_faces(helper, ffmpeg) if helper is not None else faces_here,
        obs_busy=obs.busy, notifier=notifier)


def wait_for_engine(cfg: Config, stop: threading.Event, on_wait=None,
                    retry_seconds: float = 5.0) -> Engine | None:
    """Build the Engine, waiting while OBS isn't running yet (needed to find the replay
    folder when paths.replay_dir is empty). Returns None if `stop` is set first."""
    told = False
    while not stop.is_set():
        try:
            return Engine(cfg)
        except ObsError as exc:
            if not told:
                log.warning("%s", exc)
                log.warning("Waiting for OBS... (start OBS, or Ctrl+C to quit)")
                if on_wait:
                    on_wait(str(exc))
                told = True
            stop.wait(retry_seconds)
    return None


class Engine:
    def __init__(self, cfg: Config, notifier: Notifier | None = None,
                 queue: UploadQueue | None = None):
        self.cfg = cfg
        self.notifier = notifier or Notifier(cfg.general.notifications)
        self.queue = queue or UploadQueue(paths.queue_db())
        self.obs = ObsSession.from_config(cfg)
        check_dev_replay_dir(cfg, self.obs)
        self.clipper = Clipper(cfg, self.queue)
        self.replay_dir = resolve_replay_dir(cfg, self.obs)
        self.output_dir = cfg.output_dir_for(self.replay_dir)
        # AI Shorts also records the cam in every scene: a scene change mid-replay moves it
        snapshot = self.obs.snapshot
        if cfg.ai_shorts.enabled:
            snapshot = functools.partial(self.obs.snapshot, all_scenes=True)
        self.watcher = ReplayWatcher(
            self.replay_dir, cfg.paths.replay_patterns, self._on_replay, snapshot,
            stable_seconds=cfg.watch.stable_seconds, debounce_seconds=cfg.watch.debounce_seconds,
            min_bytes=cfg.watch.min_bytes, max_wait_seconds=cfg.watch.max_wait_seconds,
            poll_seconds=cfg.watch.poll_seconds,
        )
        self.uploader = UploadWorker(self.queue, youtube_client_factory(cfg), cfg.youtube,
                                     self.notifier, cfg.token_path(),
                                     dry_run=dry_run_active(cfg.youtube))
        self.ai_worker = (ai_shorts_worker(cfg, self.queue, self.clipper.ffmpeg,
                                           self.clipper.ffprobe, cfg.ai_shorts_dir(), self.obs,
                                           self.notifier)
                          if cfg.ai_shorts.enabled else None)
        self.drafts = draft_writer(cfg, self.queue, self.clipper.ffmpeg, self.notifier)
        self._jobs: _queue.Queue[tuple[Path, ObsSnapshot | None] | None] = _queue.Queue()
        self._clip_thread: threading.Thread | None = None
        self.running = False
        self.last_clip: Path | None = None

    def _on_replay(self, path: Path, snap: ObsSnapshot | None) -> None:
        if self.ai_worker is None:
            self._jobs.put((path, snap))
            return
        game = game_for_scene(self.cfg.youtube, snap.scene if snap else None)
        job_id = self.ai_worker.jobs.add(path, snap, game)
        if job_id is None:
            log.info("step=save source=watcher %s already has an AI Shorts job.", path.name)
            return
        log.info("job=%s step=save source=watcher Saved %s for AI Shorts (game: %s).",
                 job_id, path.name, game)
        self.ai_worker.wake()

    def _clip_loop(self) -> None:
        while True:
            item = self._jobs.get()
            if item is None:
                return
            path, snap = item
            self.queue.set_state(KEY_MAKING, json.dumps({"name": path.name, "since": time.time()}))
            try:
                res = self.clipper.process(path, snap, self.output_dir)
                self.last_clip = res.output
                if res.job_id is not None and self.cfg.youtube.ai_titles:
                    self.drafts.request(res.job_id)   # notifies when the draft is ready
                else:
                    self.notifier.notify(
                        "Short ready — review it in Shortlark",
                        f"{res.output.name} ({res.seconds:.0f}s). It uploads only after you "
                        "approve it.", res.output)
            except ClipError as exc:
                log.error("%s", exc)
                self.notifier.notify("Clip failed", str(exc))
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("Unexpected error clipping %s: %s", path.name, exc)
                self.notifier.notify("Clip failed", f"{path.name}: {exc}")
            finally:
                self.queue.set_state(KEY_MAKING, None)

    def start(self) -> None:
        from stream_clipper.legacy import clean_up

        clean_up()
        self.queue.set_state(KEY_MAKING, None)   # left over if the app was closed mid-clip
        purged = self.queue.purge_old()
        if purged:
            log.info("Forgot %d finished clip(s) older than 30 days (files are kept).", purged)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        if self.ai_worker is not None:
            gone = self.ai_worker.jobs.purge_old()
            if gone:
                log.info("Forgot %d finished AI Shorts job(s) older than 30 days.", gone)
            self.ai_worker.output_dir.mkdir(parents=True, exist_ok=True)
            self.ai_worker.start()
            log.info("AI Shorts are made after the stream and go to %s, then to Review.",
                     self.ai_worker.output_dir)
        self._clip_thread = threading.Thread(target=self._clip_loop, name="clipper", daemon=True)
        self._clip_thread.start()
        self.watcher.start()
        if self.cfg.youtube.enabled:
            self.uploader.start()
            if self.cfg.youtube.ai_titles:
                self.drafts.start()
        self.running = True
        log.info("Clips go to %s", self.output_dir)
        log.info("Press the OBS 'Save Replay' hotkey to make a Short. Ctrl+C to stop.")

    def stop(self) -> None:
        self.watcher.stop()
        self._jobs.put(None)
        if self._clip_thread is not None:
            self._clip_thread.join(timeout=600)
        if self.ai_worker is not None:
            self.ai_worker.stop()
            self.ai_worker.jobs.close()
        self.uploader.stop()
        self.drafts.stop()
        self.running = False
        log.info("Stopped.")
