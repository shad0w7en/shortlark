"""Full pipeline: new replay file -> snapshot -> real FFmpeg encode -> review -> the user
approves -> uploaded. Nothing uploads before the approval."""

from __future__ import annotations

import shutil
import time

from conftest import FakeObs, needs_ffmpeg
from stream_clipper.config import Config
from stream_clipper.engine import Engine
from stream_clipper.notify import Notifier
from stream_clipper.obs import take_snapshot
from stream_clipper.queue_db import DONE, REVIEW
from stream_clipper.youtube import UploadResult


class FakeYT:
    def __init__(self):
        self.uploads = []

    def upload(self, path, title, description, tags, privacy, **kw):
        self.uploads.append((path, title, privacy))
        return UploadResult("abc123", privacy)


@needs_ffmpeg
def test_engine_end_to_end(tmp_path, replay_file):
    replays = tmp_path / "Videos"
    replays.mkdir()
    shutil.copy(replay_file, replays / "Replay 2026-11-30 21-00-00.mkv")  # pre-existing
    cfg = Config()
    cfg.paths.replay_dir = str(replays)
    cfg.watch.poll_seconds = 0.1
    cfg.watch.stable_seconds = 0.3
    cfg.watch.min_bytes = 1000
    cfg.youtube.delete_clip_after_upload = True
    cfg.general.notifications = False
    cfg.youtube.ai_titles = False

    eng = Engine(cfg, Notifier(False))
    scene_at_detection = {"scene": "Gameplay"}
    eng.watcher.snapshot = lambda: take_snapshot(
        lambda: FakeObs(scene_at_detection["scene"]), "Dslr")
    yt = FakeYT()
    eng.uploader.client_factory = lambda: yt
    eng.start()
    try:
        shutil.copy(replay_file, replays / "Replay 2026-11-30 22-15-03.mkv")
        time.sleep(0.15)
        scene_at_detection["scene"] = "Talking"  # streamer switches scene right after
        deadline = time.time() + 60
        while time.time() < deadline and not eng.queue.list(REVIEW):
            time.sleep(0.1)
        time.sleep(0.5)
        assert yt.uploads == [], "nothing uploads before the user approves it"
        [job] = eng.queue.list(REVIEW)
        eng.queue.approve(job.id, job.title, job.description, job.tags, "unlisted", None)
        eng.uploader.wake()
        while time.time() < deadline and not yt.uploads:
            time.sleep(0.1)
    finally:
        eng.stop()

    assert len(yt.uploads) == 1, "exactly the new replay is uploaded"
    path, title, privacy = yt.uploads[0]
    assert path.name == "Short 2026-11-30 22-15-03.mp4"
    assert title.startswith("Gameplay | ")  # layout/title from the moment of the save
    assert privacy == "unlisted"
    jobs = eng.queue.list()
    assert len(jobs) == 1 and jobs[0].status == DONE and jobs[0].video_id == "abc123"
    assert not path.exists()  # deleted after YouTube confirmed


def test_wait_for_engine_retries_until_obs_is_up(monkeypatch):
    import threading

    from stream_clipper import engine as eng_mod
    from stream_clipper.obs import ObsError

    calls = {"n": 0}

    def fake_engine(cfg):
        calls["n"] += 1
        if calls["n"] < 3:
            raise ObsError("OBS is not reachable")
        return "engine"

    monkeypatch.setattr(eng_mod, "Engine", fake_engine)
    waits = []
    got = eng_mod.wait_for_engine(Config(), threading.Event(), waits.append, retry_seconds=0)
    assert got == "engine" and calls["n"] == 3 and len(waits) == 1
    stop = threading.Event()
    stop.set()
    assert eng_mod.wait_for_engine(Config(), stop) is None


def test_upload_client_factory_uses_the_saved_sign_in(monkeypatch):
    from stream_clipper import engine

    cfg = Config()
    cfg.youtube.token_file = "upload-token.json"
    used = []
    monkeypatch.setattr(
        engine, "load_credentials", lambda path: used.append(path) or object()
    )
    monkeypatch.setattr(engine, "YouTubeClient", lambda creds: creds)

    assert engine.youtube_client_factory(cfg)()
    assert used == [cfg.token_path()]


def test_clip_loop_shares_which_replay_is_being_made(tmp_path):
    import json
    import queue as stdqueue
    from pathlib import Path
    from types import SimpleNamespace

    from stream_clipper import paths
    from stream_clipper.clipper import ClipError
    from stream_clipper.engine import Engine
    from stream_clipper.queue_db import KEY_MAKING, UploadQueue

    q = UploadQueue(paths.queue_db())
    seen = []

    def process(path, snap, out):
        seen.append(json.loads(q.get_state(KEY_MAKING)))
        raise ClipError("broken")

    eng = Engine.__new__(Engine)
    eng.queue, eng.output_dir = q, tmp_path
    eng.notifier = Notifier(False)
    eng.clipper = SimpleNamespace(process=process)
    eng._jobs = stdqueue.Queue()
    for item in ((Path("Replay 1.mkv"), None), (Path("Replay 2.mkv"), None), None):
        eng._jobs.put(item)

    eng._clip_loop()

    assert [s["name"] for s in seen] == ["Replay 1.mkv", "Replay 2.mkv"]
    assert "since" in seen[0]
    assert q.get_state(KEY_MAKING) is None
