"""Runs everything together: watcher -> clip worker -> upload worker.

Used by `shortlark run` and the tray app.
"""

from __future__ import annotations

import json
import os
import queue as _queue
import threading
import time
from pathlib import Path

from stream_clipper import paths
from stream_clipper.clipper import ClipError, Clipper
from stream_clipper.config import Config, dry_run_active
from stream_clipper.log import get_logger
from stream_clipper.notify import Notifier
from stream_clipper.obs import ObsError, ObsSession, ObsSnapshot
from stream_clipper.queue_db import KEY_MAKING, UploadQueue
from stream_clipper.uploader import UploadWorker
from stream_clipper.watcher import ReplayWatcher
from stream_clipper.youtube import YouTubeClient, load_credentials

log = get_logger("engine")


def resolve_replay_dir(cfg: Config, obs: ObsSession | None = None) -> Path:
    if cfg.paths.replay_dir:
        return Path(cfg.paths.replay_dir)
    obs = obs or ObsSession.from_config(cfg)
    try:
        return Path(obs.record_directory())
    except ObsError as exc:
        raise ObsError(f"paths.replay_dir is not set and OBS could not be asked for its "
                       f"Recording Path: {exc}") from None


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


def youtube_client_factory(cfg: Config):
    def factory() -> YouTubeClient:
        return YouTubeClient(load_credentials(cfg.token_path()))
    return factory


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
        self.watcher = ReplayWatcher(
            self.replay_dir, cfg.paths.replay_patterns, self._on_replay, self.obs.snapshot,
            stable_seconds=cfg.watch.stable_seconds, debounce_seconds=cfg.watch.debounce_seconds,
            min_bytes=cfg.watch.min_bytes, max_wait_seconds=cfg.watch.max_wait_seconds,
            poll_seconds=cfg.watch.poll_seconds,
        )
        self.uploader = UploadWorker(self.queue, youtube_client_factory(cfg), cfg.youtube,
                                     self.notifier, cfg.token_path(),
                                     dry_run=dry_run_active(cfg.youtube))
        self._jobs: _queue.Queue[tuple[Path, ObsSnapshot | None] | None] = _queue.Queue()
        self._clip_thread: threading.Thread | None = None
        self.running = False
        self.last_clip: Path | None = None

    def _on_replay(self, path: Path, snap: ObsSnapshot | None) -> None:
        self._jobs.put((path, snap))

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
                self.notifier.notify("Short ready", f"{res.output.name} ({res.plan.kind}, "
                                     f"{res.seconds:.0f}s)", res.output)
                if res.job_id is not None:
                    self.uploader.wake()
            except ClipError as exc:
                log.error("%s", exc)
                self.notifier.notify("Clip failed", str(exc))
            except Exception as exc:  # pragma: no cover - defensive
                log.exception("Unexpected error clipping %s: %s", path.name, exc)
                self.notifier.notify("Clip failed", f"{path.name}: {exc}")
            finally:
                self.queue.set_state(KEY_MAKING, None)

    def start(self) -> None:
        self.queue.set_state(KEY_MAKING, None)   # left over if the app was closed mid-clip
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._clip_thread = threading.Thread(target=self._clip_loop, name="clipper", daemon=True)
        self._clip_thread.start()
        self.watcher.start()
        if self.cfg.youtube.enabled:
            self.uploader.start()
        self.running = True
        log.info("Clips go to %s", self.output_dir)
        log.info("Press the OBS 'Save Replay' hotkey to make a Short. Ctrl+C to stop.")

    def stop(self) -> None:
        self.watcher.stop()
        self._jobs.put(None)
        if self._clip_thread is not None:
            self._clip_thread.join(timeout=600)
        self.uploader.stop()
        self.running = False
        log.info("Stopped.")
