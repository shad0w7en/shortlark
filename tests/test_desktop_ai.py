"""AI Shorts in the window: settings, live status and the user's actions."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import UTC, datetime

from stream_clipper import paths
from stream_clipper.ai_jobs import HELD, REVIEW, UNCLEAR_UPLOAD, AiJobs
from stream_clipper.ai_pipeline import KEY_AI_WORKING
from stream_clipper.config import load_config
from stream_clipper.desktop_api import DesktopApi, ai_job_view
from stream_clipper.queue_db import UploadQueue

NOW = datetime(2026, 12, 6, 8, 0, tzinfo=UTC).timestamp()


def make_api() -> DesktopApi:
    return DesktopApi(clock=lambda: NOW, opener=print,
                      schtasks=lambda a, **k: subprocess.CompletedProcess(a, 1, "", ""))


def _tables() -> set[str]:
    db = paths.queue_db()
    if not db.is_file():
        return set()
    con = sqlite3.connect(str(db))
    try:
        return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        con.close()


def test_saving_settings_with_ai_shorts_off_writes_no_ai_shorts_lines():
    api = make_api()
    assert api.save_settings({"port": "4455"})["ok"]
    assert "AI_SHORTS" not in paths.env_file().read_text()   # v1.3.0 can still read it


def test_ai_shorts_settings_round_trip():
    api = make_api()
    result = api.save_settings({"ai_shorts_enabled": True, "ai_shorts_live": True,
                                "ai_shorts_review": True, "ai_shorts_gap_hours": "2",
                                "ai_shorts_window_start": "11:00",
                                "ai_shorts_window_end": "21:30", "ai_shorts_mic_track": "2",
                                "ai_shorts_game_track": "3", "ai_shorts_hook": False})
    assert result["ok"], result
    a = load_config().ai_shorts
    assert (a.enabled, a.process_when, a.review_before_upload, a.gap_hours) == \
        (True, "live", True, 2.0)
    assert (a.window_start, a.window_end, a.mic_track, a.game_track, a.hook) == \
        ("11:00", "21:30", 2, 3, False)
    form = api.settings()["form"]
    assert form["ai_shorts_enabled"] is True and form["ai_shorts_live"] is True
    # turning it off again is written too, because the lines now exist
    assert api.save_settings({"ai_shorts_enabled": False})["ok"]
    assert load_config().ai_shorts.enabled is False


def test_bad_ai_shorts_values_are_refused_in_plain_words():
    api = make_api()
    r = api.save_settings({"ai_shorts_gap_hours": "lots"})
    assert not r["ok"] and "AI Shorts" in r["message"]


def test_status_with_the_feature_never_used_writes_nothing():
    assert make_api().ai_shorts() == {"enabled": False, "live": False, "now": [],
                                      "items": [], "busy": False}
    assert "ai_jobs" not in _tables()


def _jobs(tmp_path):
    jobs = AiJobs(paths.queue_db())
    ids = [jobs.add(tmp_path / f"Replay {i}.mkv", None, "Valorant", NOW - 600 + i)
           for i in range(4)]
    return jobs, ids


def test_status_lists_jobs_with_plain_words_and_actions(tmp_path):
    jobs, (saved, review, held, done) = _jobs(tmp_path)
    clip = tmp_path / "Short.mp4"
    clip.write_bytes(b"x")
    jobs.update(review, step="rendered", status=REVIEW, output_path=str(clip),
                plan=json.dumps({"title": "Clutch"}))
    jobs.update(held, step="rendered", status=HELD, error_kind=UNCLEAR_UPLOAD,
                last_error="It is unclear whether the upload finished.")
    jobs.update(done, step="scheduled", status="done", video_id="vid1",
                publish_at="2026-12-06T16:30:00+05:30")
    jobs.close()
    queue = UploadQueue(paths.queue_db())
    queue.set_state(KEY_AI_WORKING, json.dumps({"job": saved, "step": "render",
                                                "name": "Replay 0.mkv", "since": NOW - 5}))
    queue.close()

    data = make_api().ai_shorts()
    assert data["busy"] and data["now"][0]["text"] == "Making the Short from Replay 0.mkv"
    by_id = {i["id"]: i for i in data["items"]}
    assert "after OBS stops" in by_id[saved]["text"]
    assert by_id[review]["actions"] == ["open", "approve"] and by_id[review]["title"] == "Clutch"
    assert by_id[held]["actions"] == ["upload_again"] and by_id[held]["level"] == "bad"
    assert by_id[done]["text"].startswith("Scheduled · goes public")


def test_actions_move_the_job_and_refuse_stale_ones(tmp_path):
    jobs, (_saved, review, held, _done) = _jobs(tmp_path)
    jobs.update(review, step="rendered", status=REVIEW)
    jobs.update(held, step="rendered", status=HELD, error_kind=UNCLEAR_UPLOAD)
    jobs.close()
    api = make_api()
    assert api.ai_action("approve", review)["ok"]
    assert not api.ai_action("approve", review)["ok"]          # already approved
    assert api.ai_action("upload_again", held)["ok"]
    assert not api.ai_action("delete_everything", held)["ok"]


def test_open_uses_the_saved_path_only(tmp_path, monkeypatch):
    from stream_clipper import app_actions

    opened = []
    monkeypatch.setattr(app_actions, "open_path", opened.append)
    jobs, (first, *_rest) = _jobs(tmp_path)
    assert not make_api().ai_open(first)["ok"]                  # nothing made yet
    clip = tmp_path / "Short.mp4"
    clip.write_bytes(b"x")
    jobs.update(first, output_path=str(clip))
    jobs.close()
    assert make_api().ai_open(first)["ok"] and opened == [clip]


def test_job_view_retry_wait_and_dry_run():
    base = {"id": 1, "replay_path": "C:/r/Replay.mkv", "saved_at": NOW, "game": "",
            "plan": None, "output_path": None, "video_id": None}
    retry = ai_job_view(base | {"status": "waiting", "step": "transcribed",
                                "last_error": "AI problem: timeout",
                                "next_attempt_at": NOW + 120}, NOW, False)
    assert retry["level"] == "warn" and "Will try again" in retry["text"]
    dry = ai_job_view(base | {"status": "done", "step": "scheduled",
                              "publish_at": "2026-12-06T16:30:00+05:30"}, NOW, False)
    assert dry["text"].startswith("Dry run")


def test_a_form_without_ai_shorts_fields_keeps_the_saved_ai_shorts_settings():
    """The older tray dashboard builds its own form without AI Shorts fields."""
    from stream_clipper import app_actions
    from stream_clipper.config import Config

    cfg = Config()
    cfg.ai_shorts.enabled, cfg.ai_shorts.gap_hours = True, 2.5
    form = app_actions.form_from_config(cfg)
    old_style = app_actions.SettingsForm(**{k: getattr(form, k) for k in (
        "host", "port", "facecam", "replay_dir", "ffmpeg", "aspect", "split", "shorts_cutoff",
        "shorts_max_videos", "shorts_window_enabled", "shorts_window_start",
        "shorts_window_end", "shorts_gap_hours", "ai_provider", "ai_model")})
    out = app_actions.config_from_form(cfg, old_style)
    assert out.ai_shorts.enabled is True and out.ai_shorts.gap_hours == 2.5


def test_ai_shorts_folder_is_saved_and_shown(tmp_path):
    api = make_api()
    assert api.settings()["ai_shorts_default_dir"].endswith("AI Shorts")
    assert api.save_settings({"ai_shorts_enabled": True,
                              "ai_shorts_output_dir": str(tmp_path / "AI")})["ok"]
    assert load_config().ai_shorts.output_dir == str(tmp_path / "AI")
    assert api.settings()["form"]["ai_shorts_output_dir"] == str(tmp_path / "AI")
    assert api.save_settings({"ai_shorts_output_dir": ""})["ok"]   # back to the default
    assert load_config().ai_shorts.output_dir == ""


def _waiting_on_youtube(tmp_path):
    """Two AI Shorts: one rendered and waiting on YouTube's daily uploads, one scheduled."""
    from stream_clipper.uploader import KEY_LIMIT_REASON, KEY_LIMIT_UNTIL

    jobs, (waiting, done, _a, _b) = _jobs(tmp_path)
    jobs.update(waiting, step="rendered", status="waiting", next_attempt_at=NOW + 3600,
                error_kind="youtube_quota", last_error="uploads for today are used up")
    jobs.update(done, step="scheduled", status="done", video_id="vid1")
    jobs.update(_a, step="scheduled", status="done", video_id="vid2")
    jobs.update(_b, step="scheduled", status="done", video_id="vid3")
    jobs.close()
    queue = UploadQueue(paths.queue_db())
    queue.set_state(KEY_LIMIT_UNTIL, str(NOW + 3600))
    queue.set_state(KEY_LIMIT_REASON, "quotaExceeded")
    queue.close()
    return waiting


def test_ai_card_shows_the_scheduler_and_paused_uploads_too(tmp_path):
    from stream_clipper.run_lock import single_instance
    from stream_clipper.shorts_scheduler_queue import ShortsSchedulerQueue

    _waiting_on_youtube(tmp_path)
    with ShortsSchedulerQueue(paths.shorts_scheduler_db()) as store:
        store.event("abc123", "transcript_saved", "", NOW - 2)
    with single_instance(paths.shorts_scheduler_lock()):
        data = make_api().ai_shorts()
    texts = [n["text"] for n in data["now"]]
    assert "Scheduling “abc123”: writing the title" in texts and data["busy"] is True
    paused = [n for n in data["now"] if n.get("action") == "resume_uploads"]
    assert len(paused) == 1 and "uploads for today are used up" in paused[0]["text"]


def test_try_uploads_now_also_wakes_ai_shorts_waiting_on_youtube(tmp_path):
    waiting = _waiting_on_youtube(tmp_path)
    api = make_api()
    assert api.resume_uploads()["ok"] is True
    jobs = AiJobs(paths.queue_db())
    assert jobs.get(waiting)["next_attempt_at"] == NOW
    jobs.close()
    assert [n for n in api.ai_shorts()["now"] if n.get("action")] == []


def test_today_counts_ai_shorts_waiting_to_upload(tmp_path):
    _waiting_on_youtube(tmp_path)
    queue = UploadQueue(paths.queue_db())
    queue.add("clip.mp4", "A clip")
    queue.close()
    today = make_api().dashboard()["today"]
    assert (today["waiting_upload"], today["waiting_ai"]) == (1, 1)


def test_signing_in_again_also_wakes_waiting_ai_shorts(tmp_path, monkeypatch):
    from stream_clipper import cli, youtube

    waiting = _waiting_on_youtube(tmp_path)
    jobs = AiJobs(paths.queue_db())
    jobs.update(waiting, next_attempt_at=9_999_999_999)     # far in the future
    jobs.close()
    monkeypatch.setattr(youtube, "login", lambda *args, **kwargs: None)
    assert cli.main(["youtube-login", "--no-browser"]) == 0
    jobs = AiJobs(paths.queue_db())
    assert jobs.get(waiting)["next_attempt_at"] <= datetime.now(UTC).timestamp()
    jobs.close()


def test_feature_never_used_resume_creates_no_ai_table():
    assert make_api().resume_uploads()["ok"] is False
    assert "ai_jobs" not in _tables()
