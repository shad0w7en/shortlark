"""Engine wiring for AI Shorts, and the OBS 'busy' check that holds work until the stream ends."""

from __future__ import annotations

import sqlite3

from conftest import FakeObs, needs_ffmpeg
from stream_clipper import paths
from stream_clipper.config import Config
from stream_clipper.obs import ObsError, ObsSession, take_snapshot


def _cfg(tmp_path, ai: bool) -> Config:
    cfg = Config()
    cfg.paths.replay_dir = str(tmp_path / "replays")
    cfg.paths.output_dir = str(tmp_path / "out")
    cfg.general.notifications = False
    cfg.ai_shorts.enabled = ai
    cfg.youtube.scene_games = {"Gameplay": "Valorant"}
    (tmp_path / "replays").mkdir(exist_ok=True)
    return cfg


def _tables() -> set[str]:
    db = sqlite3.connect(str(paths.queue_db()))
    try:
        return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        db.close()


@needs_ffmpeg
def test_feature_off_keeps_the_v130_clip_path(tmp_path, isolated):
    from stream_clipper.engine import Engine

    eng = Engine(_cfg(tmp_path, ai=False))
    assert eng.ai_worker is None
    eng._on_replay(tmp_path / "replays" / "Replay 1.mkv", None)
    assert eng._jobs.get_nowait()[0].name == "Replay 1.mkv"
    assert "ai_jobs" not in _tables()           # nothing new is written with the feature off
    eng.queue.close()


@needs_ffmpeg
def test_feature_on_saves_a_job_at_once_with_the_snapshot_and_game(tmp_path, isolated):
    from stream_clipper.engine import Engine

    eng = Engine(_cfg(tmp_path, ai=True))
    woken = []
    eng.ai_worker.wake = lambda: woken.append(1)
    snap = take_snapshot(lambda: FakeObs("Gameplay"), "Dslr")
    replay = tmp_path / "replays" / "Replay 2.mkv"
    eng._on_replay(replay, snap)
    eng._on_replay(replay, snap)                 # the watcher saw it twice: one job only
    jobs = eng.ai_worker.jobs.list()
    assert len(jobs) == 1 and jobs[0]["game"] == "Valorant" and jobs[0]["scene"] == "Gameplay"
    assert eng._jobs.empty() and woken == [1]
    assert eng.uploader.dry_run is False         # not a dev copy: real uploads after approval
    eng.ai_worker.jobs.close()
    eng.queue.close()


@needs_ffmpeg
def test_the_ai_worker_never_gets_a_youtube_client(tmp_path, isolated):
    """AI Shorts only make Shorts for Review; uploading is the uploader's job after the
    user approves, so the worker has nothing that could upload or set a publish time."""
    from stream_clipper.engine import Engine

    eng = Engine(_cfg(tmp_path, ai=True))
    worker = eng.ai_worker
    assert not any(hasattr(worker, name) for name in
                   ("youtube_factory", "_upload", "_schedule", "dry_run", "paused"))
    worker.jobs.close()
    eng.queue.close()


@needs_ffmpeg
def test_dev_copy_uploads_as_a_dry_run(tmp_path, isolated, monkeypatch):
    from stream_clipper.engine import Engine

    monkeypatch.setenv(paths.DEV_ENV, "1")
    monkeypatch.setattr(ObsSession, "record_directory", lambda self: str(tmp_path / "rec"))
    eng = Engine(_cfg(tmp_path, ai=True))
    assert eng.uploader.dry_run is True
    eng.ai_worker.jobs.close()
    eng.queue.close()


def _session(monkeypatch, client):
    session = ObsSession("localhost", 4455, "", 1.0, "Dslr")
    monkeypatch.setattr(session, "client", client)
    return session


def test_busy_while_streaming_or_recording(monkeypatch):
    assert _session(monkeypatch, lambda: FakeObs(streaming=True)).busy()
    assert _session(monkeypatch, lambda: FakeObs(recording=True)).busy()
    assert not _session(monkeypatch, lambda: FakeObs()).busy()


def test_obs_closed_counts_as_not_busy(monkeypatch):
    def closed():
        raise ObsError("OBS is not running")
    assert not _session(monkeypatch, closed).busy()


def test_obs_open_but_not_answering_counts_as_busy(monkeypatch):
    obs = FakeObs(fail=RuntimeError("timed out"))
    assert _session(monkeypatch, lambda: obs).busy() and obs.disconnected


@needs_ffmpeg
def test_ai_shorts_go_to_their_own_folder_not_the_clipper_one(tmp_path, isolated):
    from stream_clipper.engine import Engine

    cfg = _cfg(tmp_path, ai=True)
    cfg.ai_shorts.output_dir = str(tmp_path / "AI Shorts here")
    eng = Engine(cfg)
    assert eng.ai_worker.output_dir == tmp_path / "AI Shorts here"
    assert eng.output_dir == tmp_path / "out"                     # clipper folder unchanged
    eng.ai_worker.jobs.close()
    eng.queue.close()


@needs_ffmpeg
def test_saving_a_replay_records_the_cam_in_every_scene_only_with_ai_shorts(tmp_path, isolated,
                                                                         monkeypatch):
    from stream_clipper.engine import Engine
    from stream_clipper.obs import ObsSession

    asked = []
    monkeypatch.setattr(ObsSession, "snapshot",
                        lambda self, all_scenes=False: asked.append(all_scenes))
    for ai in (False, True):
        eng = Engine(_cfg(tmp_path, ai=ai))
        eng.watcher.snapshot()
        if eng.ai_worker:
            eng.ai_worker.jobs.close()
        eng.queue.close()
    assert asked == [False, True]
