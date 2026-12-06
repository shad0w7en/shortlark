"""A development copy must never touch the real app: its Windows task, its replays, YouTube."""

from __future__ import annotations

import subprocess

import pytest

from stream_clipper import automation, paths
from stream_clipper.config import Config, dry_run_active, load_config, validate


class RealLooking:
    """Stands in for subprocess.run; the guard treats the real runner specially, so tests
    patch automation's default runner with this and record every call."""

    def __init__(self, xml: str | None = None):
        self.calls: list[list[str]] = []
        self.xml = xml

    def __call__(self, args, **kwargs):
        self.calls.append(list(args[1:]))
        if "/Query" in args and self.xml is not None:
            return subprocess.CompletedProcess(args, 0, self.xml, "")
        return subprocess.CompletedProcess(args, 1 if "/Query" in args else 0, "", "")


@pytest.fixture
def real_runner(monkeypatch):
    runner = RealLooking(automation.task_xml(
        r"C:\Apps\Shortlark\Shortlark.exe", "--run-shorts", "09:00", "C:/x", "me"))
    monkeypatch.setattr(automation, "REAL_RUNNER", runner)
    return runner


def _writes(runner: RealLooking) -> list[list[str]]:
    return [c for c in runner.calls if c and c[0] in ("/Create", "/Delete", "/Change")]


def test_dev_home_never_creates_or_removes_the_daily_task(real_runner):
    # conftest sets STREAMCLIPPER_HOME, as a development run does
    with pytest.raises(automation.AutomationError, match="development copy"):
        automation.enable("08:00")
    with pytest.raises(automation.AutomationError, match="development copy"):
        automation.disable()
    assert _writes(real_runner) == []


def test_dev_home_never_repoints_the_installed_apps_task(real_runner):
    assert automation.refresh() is False
    assert _writes(real_runner) == []


def test_reading_the_task_is_still_allowed_in_dev(real_runner):
    assert automation.is_enabled() is True
    assert automation.start_time() == "09:00"


def test_source_run_never_repoints_an_installed_exe_task(monkeypatch):
    """Even without STREAMCLIPPER_HOME, running from source must not take over a task that
    runs the installed Shortlark.exe."""
    monkeypatch.delenv(paths.HOME_ENV)
    task = RealLooking(automation.task_xml(
        r"C:\Apps\Shortlark\Shortlark.exe", "--run-shorts", "09:00", "C:/x", "me"))
    assert automation.refresh(task) is False
    assert _writes(task) == []


def test_dev_mode_needs_its_own_home(monkeypatch):
    monkeypatch.setenv(paths.DEV_ENV, "1")
    monkeypatch.delenv(paths.HOME_ENV)
    with pytest.raises(RuntimeError, match="STREAMCLIPPER_HOME"):
        paths.app_dir()


def test_dev_flag_is_not_read_as_a_setting(monkeypatch):
    monkeypatch.setenv(paths.DEV_ENV, "1")
    cfg = load_config()
    assert "general.dev" not in cfg.sources


@pytest.mark.parametrize(("setting", "dev", "expected"), [
    ("auto", False, False),
    ("auto", True, True),
    ("on", False, True),
    ("off", True, False),
])
def test_dry_run_is_on_by_default_only_in_development(monkeypatch, setting, dev, expected):
    if dev:
        monkeypatch.setenv(paths.DEV_ENV, "1")
    cfg = Config()
    cfg.youtube.dry_run = setting
    assert dry_run_active(cfg.youtube) is expected


def test_dry_run_setting_is_checked():
    cfg = Config()
    cfg.youtube.dry_run = "maybe"
    assert any("youtube.dry_run" in p for p in validate(cfg))


def test_dry_run_upload_never_calls_youtube(tmp_path):
    from stream_clipper.config import YouTubeConfig
    from stream_clipper.queue_db import DONE, UploadQueue
    from stream_clipper.uploader import UploadWorker

    clip = tmp_path / "Short.mp4"
    clip.write_bytes(b"x")
    q = UploadQueue(tmp_path / "q.sqlite3")
    job_id = q.add(clip, "Title", "Desc", ["a"], "unlisted")

    def no_client():
        raise AssertionError("YouTube must not be contacted in a dry run")

    worker = UploadWorker(q, no_client, YouTubeConfig(), dry_run=True)
    assert worker.process_one() == "done"
    job = q.get(job_id)
    assert job.status == DONE and job.video_id is None and job.final_privacy == "dry-run"
    assert clip.exists()


def test_dry_run_scheduler_only_previews(monkeypatch):
    from stream_clipper import shorts_runner

    monkeypatch.setenv(paths.DEV_ENV, "1")
    seen = {}
    monkeypatch.setattr(shorts_runner, "_run",
                        lambda cfg, apply, *a, **k: seen.setdefault("apply", apply) and 0)
    shorts_runner.run_scheduler(Config(), apply=True)
    assert seen["apply"] is False


def test_dev_copy_needs_its_own_replay_folder(monkeypatch):
    from stream_clipper import engine

    monkeypatch.setenv(paths.DEV_ENV, "1")
    with pytest.raises(engine.DevFolderError, match="test replay folder"):
        engine.check_dev_replay_dir(Config(), None)


def test_dev_copy_refuses_obs_recording_folder(monkeypatch, tmp_path):
    from stream_clipper import engine

    monkeypatch.setenv(paths.DEV_ENV, "1")
    cfg = Config()
    cfg.paths.replay_dir = str(tmp_path / "Videos")

    class Obs:
        def record_directory(self):
            return str(tmp_path / "videos")  # same folder, different case

    with pytest.raises(engine.DevFolderError, match="same folder"):
        engine.check_dev_replay_dir(cfg, Obs())


def test_dev_copy_accepts_a_separate_folder_even_without_obs(monkeypatch, tmp_path):
    from stream_clipper import engine
    from stream_clipper.obs import ObsError

    monkeypatch.setenv(paths.DEV_ENV, "1")
    cfg = Config()
    cfg.paths.replay_dir = str(tmp_path / "dev-replays")

    class NoObs:
        def record_directory(self):
            raise ObsError("OBS is not running")

    engine.check_dev_replay_dir(cfg, NoObs())   # no error


def test_normal_runs_are_not_checked(tmp_path):
    from stream_clipper import engine

    engine.check_dev_replay_dir(Config(), None)  # v1.3.0 behaviour without the dev flag


def test_folder_problem_stops_instead_of_waiting_for_obs(monkeypatch):
    import threading

    from stream_clipper import engine

    monkeypatch.setenv(paths.DEV_ENV, "1")
    monkeypatch.setattr(engine.ObsSession, "record_directory", lambda self: "C:/Videos")
    with pytest.raises(engine.DevFolderError):
        engine.wait_for_engine(Config(), threading.Event(), retry_seconds=0)
