from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from conftest import FakeObs, needs_ffmpeg
from stream_clipper import __version__, cli, paths
from stream_clipper.config import Config
from stream_clipper.doctor import FAIL, OK, WARN, print_report, run_checks
from stream_clipper.log import LOGGER_NAME, get_logger, setup_logging, teardown_logging
from stream_clipper.obs import ObsSession, explain
from stream_clipper.queue_db import UploadQueue
from stream_clipper.setup_wizard import write_env


class FakeSession(ObsSession):
    def __init__(self, scene: str = "Gameplay", **kw):
        super().__init__("localhost", 4455, "", 1.0, "Dslr")
        self._scene, self._kw = scene, kw

    def client(self):
        return FakeObs(self._scene, **self._kw)


def by_name(checks):
    return {c.name: c for c in checks}


@needs_ffmpeg
def test_doctor_all_good(tmp_path):
    replay = tmp_path / "videos"
    replay.mkdir()
    cfg = Config()
    cfg.youtube.enabled = False
    cfg.paths.replay_dir = str(replay)
    q = UploadQueue(paths.queue_db())
    checks = by_name(run_checks(cfg, FakeSession(), False, q))
    assert checks["FFmpeg"].status == OK
    assert checks["Encoder"].status == OK
    assert checks["OBS connection"].status == OK and "31.0.0" in checks["OBS connection"].detail
    assert checks["Facecam"].status == OK and "stacked" in checks["Facecam"].detail
    assert checks["Replay buffer"].status == OK
    assert checks["Clip length"].status == OK and "30s" in checks["Clip length"].detail
    assert checks["Replay folder"].status == OK
    assert checks["Output folder"].status == OK
    assert checks["Upload queue"].status == OK


@needs_ffmpeg
def test_doctor_reports_problems(tmp_path):
    cfg = Config()
    cfg.paths.replay_dir = str(tmp_path / "missing")
    q = UploadQueue(paths.queue_db())
    q.add("a.mp4", "t")
    q.claim_next()
    q.mark_failed(1, "x", "PERMANENT")
    checks = by_name(run_checks(cfg, FakeSession("Hidden", replay_active=False,
                                                rb_seconds="600"), False, q))
    assert checks["Facecam"].status == WARN
    assert checks["Replay buffer"].status == WARN and "Start Replay Buffer" in \
        checks["Replay buffer"].detail
    assert checks["Clip length"].status == WARN and "capped" in checks["Clip length"].detail
    assert checks["Replay folder"].status == FAIL
    assert checks["client_secret.json"].status == FAIL
    assert checks["YouTube login"].status == FAIL
    assert checks["Upload queue"].status == WARN


@needs_ffmpeg
def test_doctor_obs_down(capsys):
    cfg = Config()
    cfg.youtube.enabled = False
    s = FakeSession(fail=ConnectionRefusedError(111, "Connection refused"))
    checks = run_checks(cfg, s, False, UploadQueue(paths.queue_db()))
    c = by_name(checks)
    assert c["OBS connection"].status == FAIL and "not reachable" in c["OBS connection"].detail
    assert print_report(checks) == 1
    out = capsys.readouterr().out
    assert "[FAIL] OBS connection" in out and "Traceback" not in out


def test_explain_messages():
    from obsws_python.error import OBSSDKRequestError

    assert "password" in explain(Exception("Authentication failed (4009)"))
    assert "not found" in explain(OBSSDKRequestError("GetSceneItemList", 600, "nope"))
    assert "did not answer" in explain(TimeoutError("timed out"))


def test_obsws_logging_is_silenced(caplog):
    from stream_clipper.log import silence_third_party

    silence_third_party()
    lg = logging.getLogger("obsws_python.baseclient.ObsClient")
    lg.info("Connecting with parameters: password='hunter2'")
    lg.exception("ConnectionRefusedError: boom")
    assert "hunter2" not in caplog.text and "boom" not in caplog.text


# ---- CLI ----------------------------------------------------------------------
def test_cli_help_and_version(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert __version__ in capsys.readouterr().out


def test_cli_config_masks_password(capsys):
    write_env({
        "STREAMCLIPPER_OBS_PASSWORD": "hunter2",
        "STREAMCLIPPER_YOUTUBE_AI_API_KEY": "fake-key-value",   # retired in 1.6: ignored
    })
    assert cli.main(["config"]) == 0
    out = capsys.readouterr().out
    assert "hunter2" not in out and "fake-key-value" not in out
    assert out.count("********") == 1 and "# .env" in out


def test_cli_reports_all_config_errors(capsys, monkeypatch):
    monkeypatch.setenv("STREAMCLIPPER_OBS_PORT", "nope")
    monkeypatch.setenv("STREAMCLIPPER_CLIP_LAYOUT", "diagonal")
    assert cli.main(["config"]) == 2
    out = capsys.readouterr().out
    assert "obs.port" in out and "clip.layout" in out


def test_old_scheduler_commands_are_gone_and_old_settings_still_load(monkeypatch, capsys):
    from stream_clipper import youtube

    for name in ("SCHEDULER_CLIENT_SECRET_FILE", "SHORTS_CUTOFF_DATE", "AI_PROVIDER",
                 "SHORTS_TRANSCRIPT_SOURCES"):
        monkeypatch.setenv(f"STREAMCLIPPER_YOUTUBE_{name}", "old value")
    logins = []
    monkeypatch.setattr(youtube, "login", lambda *args, **kwargs: logins.append(args))

    with pytest.raises(SystemExit):
        cli.main(["schedule-shorts"])
    with pytest.raises(SystemExit):
        cli.main(["shorts", "list"])
    assert cli.main(["youtube-login", "--no-browser"]) == 0
    assert logins == [(paths.default_client_secret(), paths.default_token_file(), "")]


def test_cli_review_approve_and_discard(capsys, tmp_path):
    for name in ("a", "b"):
        (tmp_path / f"{name}.mp4").write_bytes(b"0")
        assert cli.main(["queue", "add", str(tmp_path / f"{name}.mp4")]) == 0
    assert "for review" in capsys.readouterr().out
    assert cli.main(["queue", "review"]) == 0
    out = capsys.readouterr().out
    assert "#1  a.mp4" in out and "suggested publish time" in out

    assert cli.main(["queue", "approve", "1", "--title", "<bad>"]) == 1
    assert "< or >" in capsys.readouterr().out
    assert cli.main(["queue", "approve", "1", "--title", "My title",
                     "--publish-at", "2099-01-01 18:30"]) == 0
    assert "goes public" in capsys.readouterr().out
    assert cli.main(["queue", "discard", "2"]) == 0
    q = UploadQueue(paths.queue_db())
    one, two = q.get(1), q.get(2)
    q.close()
    assert (one.status, one.title, one.privacy) == ("pending", "My title", "private")
    assert one.publish_at == "2099-01-01T13:00:00Z"          # 18:30 India time
    assert two.status == "discarded"


def test_cli_delete_my_data_asks_first(monkeypatch, capsys):
    from stream_clipper import app_actions

    monkeypatch.setattr(app_actions, "delete_my_data", lambda cfg: "All deleted.")
    monkeypatch.setattr("builtins.input", lambda prompt: "no")
    assert cli.main(["delete-my-data"]) == 1
    assert cli.main(["delete-my-data", "--yes"]) == 0
    assert "All deleted." in capsys.readouterr().out


def test_cli_queue_add_list_retry_clear(capsys, tmp_path):
    clip = tmp_path / "Short x.mp4"
    clip.write_bytes(b"0" * 10)
    assert cli.main(["queue", "add", str(clip), "--scene", "Valorant"]) == 0
    assert cli.main(["queue", "list"]) == 0
    out = capsys.readouterr().out
    assert "Added #1 for review: Valorant |" in out and "1 to review" in out
    q = UploadQueue(paths.queue_db())
    q.approve(1, "T", "", [], "unlisted", None)
    q.claim_next()
    q.mark_failed(1, "bad", "PERMANENT")
    q.close()
    assert cli.main(["queue", "retry", "--now"]) == 0
    assert "1 job(s) will be retried" in capsys.readouterr().out
    assert cli.main(["queue", "clear", "all"]) == 0
    assert "Removed 1" in capsys.readouterr().out


@needs_ffmpeg
def test_cli_clip_no_obs(capsys, replay_file, tmp_path):
    out_dir = tmp_path / "out"
    assert cli.main(["clip", str(replay_file), "--no-obs", "--no-upload", "--output",
                     str(out_dir)]) == 0
    assert "Saved" in capsys.readouterr().out
    assert len(list(out_dir.glob("Short *.mp4"))) == 1


def test_cli_clip_missing_file(capsys):
    assert cli.main(["clip", "nope.mkv", "--no-obs"]) == 1


def test_menu_quit(monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda _p="": "0")
    assert cli.main([]) == 0
    assert "Setup wizard" in capsys.readouterr().out


def test_write_env_merges_and_quotes():
    p = write_env({"STREAMCLIPPER_OBS_PASSWORD": 'a"b\\c', "STREAMCLIPPER_OBS_PORT": "4455"})
    write_env({"STREAMCLIPPER_OBS_PORT": "4460"})
    from dotenv import dotenv_values

    vals = dotenv_values(p)
    assert vals["STREAMCLIPPER_OBS_PASSWORD"] == 'a"b\\c'
    assert vals["STREAMCLIPPER_OBS_PORT"] == "4460"


# ---- logging --------------------------------------------------------------------
def ours():
    return [h for h in logging.getLogger(LOGGER_NAME).handlers
            if getattr(h, "_stream_clipper_handler", False)]


def test_logging_rotates_and_tears_down(tmp_path):
    log_file = tmp_path / "logs" / "s.log"
    setup_logging("INFO", log_file, console=False)
    handler = ours()[0]
    assert handler.maxBytes == 1_000_000 and handler.backupCount == 4  # 5 files total
    get_logger("t").info("hello")
    teardown_logging()
    assert "hello" in log_file.read_text()
    assert not ours()


def test_setup_logging_twice_does_not_duplicate(tmp_path):
    setup_logging("INFO", tmp_path / "a.log")
    setup_logging("INFO", tmp_path / "a.log")
    assert len(ours()) == 2  # console + file


# ---- wizard (scripted answers, fake OBS) ---------------------------------------
def test_setup_wizard_writes_env(monkeypatch, tmp_path, capsys):
    from stream_clipper import setup_wizard

    secret = tmp_path / "dl.json"
    secret.write_text(json.dumps({"installed": {"client_id": "x", "client_secret": "y",
                                                "auth_uri": "a", "token_uri": "t"}}))
    monkeypatch.setattr(setup_wizard, "ObsSession", lambda *a, **k: FakeSession())
    monkeypatch.setattr(setup_wizard, "ensure_ffmpeg", lambda ask: Path("ffmpeg"))
    # host, port, follow OBS path?, facecam #1 (Dslr), client secret path, login now?
    answers = iter(["", "", "y", "1", str(secret), "n"])
    rc = setup_wizard.run_wizard(ask=lambda _p: next(answers), secret_ask=lambda _p: "pw")
    assert rc == 0
    from dotenv import dotenv_values

    env = dotenv_values(paths.env_file())
    assert env["STREAMCLIPPER_OBS_PASSWORD"] == "pw"
    assert env["STREAMCLIPPER_OBS_FACECAM_SOURCE"] == "Dslr"
    assert env["STREAMCLIPPER_PATHS_REPLAY_DIR"] == ""
    assert paths.default_client_secret().is_file()
    assert paths.default_config_file().is_file()


def test_signing_in_again_lifts_an_upload_pause(monkeypatch, capsys):
    from stream_clipper import youtube
    from stream_clipper.queue_db import UploadQueue
    from stream_clipper.uploader import KEY_LIMIT_UNTIL

    q = UploadQueue(paths.queue_db())
    q.set_state(KEY_LIMIT_UNTIL, "9999999999")
    q.close()
    monkeypatch.setattr(youtube, "login", lambda *args, **kwargs: None)

    assert cli.main(["youtube-login", "--no-browser"]) == 0

    q = UploadQueue(paths.queue_db())
    assert q.get_state(KEY_LIMIT_UNTIL) is None
    q.close()
    assert "tried again now" in capsys.readouterr().out
