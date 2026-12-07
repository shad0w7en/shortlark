"""The data and actions behind the Shortlark window (no window needed)."""

from __future__ import annotations

import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from stream_clipper import paths
from stream_clipper.desktop_api import DesktopApi, parse_log_lines, review_reason
from stream_clipper.shorts_scheduler_queue import ShortsSchedulerQueue

NOW = datetime(2026, 12, 6, 4, 0, tzinfo=UTC).timestamp()


def no_task(args, **kwargs):
    return subprocess.CompletedProcess(args, 1, "", "not found")


def make_api(opened=None) -> DesktopApi:
    return DesktopApi(clock=lambda: NOW, opener=(opened.append if opened is not None else print),
                      schtasks=no_task)


def short(video_id: str, published: str = "2026-12-04T10:00:00Z") -> dict:
    return {"id": video_id, "snippet": {"publishedAt": published, "title": f"clip {video_id}"}}


def fill_queue() -> None:
    with ShortsSchedulerQueue(paths.shorts_scheduler_db()) as q:
        q.discover([short("sched1"), short("sched2"), short("old"), short("rev"), short("new")],
                   now=NOW - 600)
        q.mark_ready("sched1", "Title one", "Desc #a #b #c", "yt-dlp", "hi", now=NOW - 500)
        q.mark_scheduled("sched1", "2026-12-08T04:30:00Z", now=NOW - 400)
        q.mark_ready("sched2", "Title two", "Desc #a #b #c", "yt-dlp", "hi", now=NOW - 500)
        q.mark_scheduled("sched2", "2026-12-07T04:30:00Z", now=NOW - 300)
        q.mark_ready("old", "Old one", "Desc #a #b #c", "yt-dlp", "hi", now=NOW - 500)
        q.mark_scheduled("old", "2026-12-01T04:30:00Z", now=NOW - 300)   # already public
        q.mark_manual_review("rev", "No captions 48 hours after upload (yt-dlp=empty).",
                             now=NOW - 200)


def test_upcoming_lists_future_schedules_in_order_and_counts_the_rest():
    fill_queue()
    data = make_api().upcoming()

    assert [item["video_id"] for item in data["scheduled"]] == ["sched2", "sched1"]
    assert data["scheduled"][0]["title"] == "Title two"
    assert data["waiting"] == 1          # "new" still needs a transcript and title


def test_review_items_explain_what_happened_and_what_to_do():
    fill_queue()
    items = make_api().review()["items"]

    assert len(items) == 1 and items[0]["video_id"] == "rev"
    assert items[0]["headline"] == "No captions 48 hours after upload"
    assert "YouTube Studio" in items[0]["advice"]
    assert review_reason("Failed (3 of 3 attempts used)")[0] == "All automatic attempts used"
    headline, advice = review_reason("No transcript returned by either source.")
    assert headline == "No captions found" and "YouTube Studio" in advice


def test_dashboard_summarises_queue_sign_in_and_automation():
    fill_queue()
    data = make_api().dashboard()

    assert data["headline"] == "1 Short needs your review."
    assert data["today"]["scheduled"] == 2 and len(data["upcoming"]) == 2
    assert data["automation"] == {"enabled": False, "time": "09:00"}
    assert data["youtube"] == {"ok": False, "text": "Not signed in"}


def test_recent_activity_is_written_in_plain_sentences():
    fill_queue()
    activity = make_api().activity(limit=10)
    texts = [entry["text"] for entry in activity]

    assert texts[0] == "Needs review: No captions 48 hours after upload"
    assert any(text.startswith("Scheduled “Title two” to go public ") for text in texts)
    assert texts[-1] == "Found 5 new unlisted Shorts"
    assert not any("status=" in text or "retry_attempts" in text for text in texts)
    assert activity[0]["level"] == "bad"


def test_retry_and_skip_change_the_queue():
    fill_queue()
    api = make_api()

    assert api.retry(["rev"])["ok"] is True
    assert api.review()["items"] == []
    assert api.skip("new")["ok"] is True
    assert api.retry(None)["count"] == 2  # "rev" again and the skipped "new"


def test_log_lines_are_parsed_friendly_and_filtered():
    raw = [
        "2026-12-06 03:57:01,123 INFO    stream_clipper.shorts_scheduler: video=abc "
        "step=transcript source=yt-dlp attempt=1/3 Requesting original-language captions.\n",
        "2026-12-06 03:57:02,000 WARNING stream_clipper.uploader: Upload paused.\n",
        "  second line of the warning\n",
    ]
    entries = parse_log_lines(raw)

    assert entries[0]["message"] == "Requesting original-language captions."
    assert entries[0]["video"] == "abc" and entries[0]["area"] == "scheduler"
    assert entries[1]["area"] == "clips" and "second line" in entries[1]["technical"]

    assert entries[0]["detail"] is False


def test_plain_log_view_hides_queue_bookkeeping_and_reads_times_naturally():
    raw = [
        "2026-12-06 04:00:11,937 INFO    stream_clipper.shorts_queue: video=abc "
        "event=processing_started status=queued; retry_attempts=0; empty_attempts=0; manual=0\n",
        "2026-12-06 04:00:08,842 INFO    stream_clipper.shorts_scheduler: video=abc "
        "step=schedule source=youtube_api attempt=1/3 videos.update to private, "
        "publish at 2026-12-09T22:00:00+05:30.\n",
        "2026-12-06 04:00:11,937 INFO    stream_clipper.shorts_scheduler: video=abc "
        "step=schedule source=youtube_api attempt=1/3 "
        "Scheduled for 2026-12-09T22:00:00+05:30 Asia/Kolkata.\n",
    ]
    queue, request, done = parse_log_lines(raw)

    assert queue["detail"] is True and request["detail"] is False
    assert "2026-12-09T" not in request["message"] + done["message"]
    assert request["message"].startswith("Asking YouTube to schedule it for Wed 9 Dec, ")
    assert done["message"].startswith("Scheduled for Wed 9 Dec, ")
    assert "Asia/Kolkata" not in done["message"]


def test_problem_filter_reads_the_log_file():
    raw = [
        "2026-12-06 03:57:01,123 INFO    stream_clipper.shorts_scheduler: ok\n",
        "2026-12-06 03:57:02,000 WARNING stream_clipper.uploader: Upload paused.\n",
    ]
    paths.log_dir().joinpath("stream-clipper.log").write_text("".join(raw), encoding="utf-8")
    problems = make_api().logs("problems")["entries"]
    assert [e["message"] for e in problems] == ["Upload paused."]


def test_settings_never_return_secrets_and_save_validates(monkeypatch):
    monkeypatch.setenv("STREAMCLIPPER_YOUTUBE_AI_API_KEY", "secret-value")
    api = make_api()
    data = api.settings()

    assert "ai_key_saved" not in data and "ai_api_key" not in data["form"]
    assert "secret-value" not in str(data)
    assert api.save_settings({"port": "not a number"})["ok"] is False
    result = api.save_settings({"port": "4470", "shorts_max_videos": "0"})
    assert result == {"ok": True, "message": "Settings saved."}
    assert 'STREAMCLIPPER_OBS_PORT="4470"' in paths.env_file().read_text()


def test_only_youtube_studio_links_for_real_video_ids_are_opened():
    opened: list[str] = []
    api = make_api(opened)

    assert api.open("studio", "abcDEF_123-x")["ok"] is True
    assert api.open("studio", "https://evil.example")["ok"] is False
    assert opened == ["https://studio.youtube.com/video/abcDEF_123-x/edit"]


def test_theme_choice_is_remembered():
    api = make_api()
    assert api.set_theme("dark") == {"ok": True}
    assert api.app_info()["theme"] == "dark"
    assert api.set_theme("purple")["ok"] is False


def test_everything_the_window_needs_is_installed():
    import pytest

    pytest.importorskip("webview")
    from stream_clipper.desktop_app import bundle_problems
    from stream_clipper.gui import gui_main

    assert bundle_problems() == []
    assert gui_main(["--smoke-test"]) == 0


def test_yt_dlp_can_be_updated_and_switched_back_from_the_window(monkeypatch):
    import time as real_time

    from stream_clipper import ytdlp_update
    from test_ytdlp_update import FakePyPI, wheel

    monkeypatch.setattr(ytdlp_update, "bundled_version", lambda: "2026.11.23")
    api = DesktopApi(clock=lambda: NOW, schtasks=no_task,
                     fetch=FakePyPI("2026.12.1", wheel("2026.12.1")))

    def finish(name):
        deadline = real_time.monotonic() + 5   # the work runs in a thread; no fake waits
        while api.task(name)["running"] and real_time.monotonic() < deadline:
            real_time.sleep(0.01)
        return api.task(name)

    assert api.update_ytdlp()["started"] is True
    done = finish("ytdlp")
    assert done["ok"] is True and "Updated yt-dlp to 2026.12.1" in done["output"]
    assert api.settings()["ytdlp"] == {"version": "2026.12.1", "downloaded": True}

    api.update_ytdlp()
    assert "already have the newest" in finish("ytdlp")["output"]
    assert api.use_built_in_ytdlp()["ok"] is True
    assert api.settings()["ytdlp"] == {"version": "2026.11.23", "downloaded": False}


def test_credit_links_open_the_makers_pages():
    opened: list[str] = []
    api = make_api(opened)

    assert api.open("instagram")["ok"] is True and api.open("youtube")["ok"] is True
    assert opened == ["https://www.instagram.com/shadow7en/",
                      "https://www.youtube.com/@Shadow7eN"]


def test_shortlark_gets_its_own_taskbar_button_and_icon(monkeypatch):
    import ctypes
    import sys
    from types import SimpleNamespace

    from stream_clipper import gui

    if sys.platform != "win32":
        return
    seen = []
    fake = SimpleNamespace(shell32=SimpleNamespace(
        SetCurrentProcessExplicitAppUserModelID=seen.append))
    monkeypatch.setattr(ctypes, "windll", fake)
    gui.use_own_taskbar_button()
    assert seen == ["Shadow7en.Shortlark"]


def test_help_line_cannot_be_turned_off_from_the_window():
    api = make_api()
    assert "shorts_help_line" not in api.settings()["form"]

    assert api.save_settings({"shorts_help_line": False})["ok"] is True   # ignored
    assert "HELP_LINE" not in paths.env_file().read_text()
    ui = (Path(paths.__file__).parent / "data" / "ui" / "app.js").read_text(encoding="utf-8")
    assert "shorts_help_line" not in ui


# ------------------------------------------------------------------ clipper
class FakeEngine:
    def __init__(self, replay_dir: Path):
        self.replay_dir = replay_dir
        self.output_dir = replay_dir / "shorts"
        self.started = self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


def test_watching_status_is_short_and_the_folder_is_separate(monkeypatch, tmp_path):
    import threading

    from stream_clipper import engine

    folder = tmp_path / "A very long folder name that would not fit" / "OBS" / "Replays"
    monkeypatch.setattr(engine, "wait_for_engine",
                        lambda cfg, stop, on_wait=None: FakeEngine(folder))
    api = make_api()
    api._starting = threading.Event()
    api._start_watching()

    watching = api.dashboard()["watching"]
    assert watching["active"] is True
    assert watching["status"] == "Watching for replays"
    assert watching["folder"] == str(folder)
    assert watching["folder_short"] == f"…{os.sep}Replays"


class FakeWindow:
    def __init__(self, picked):
        self.picked, self.calls = picked, []

    def create_file_dialog(self, dialog_type, directory="", **kwargs):
        self.calls.append((dialog_type, directory))
        return self.picked


def test_browse_for_the_replay_folder_returns_the_picked_folder(tmp_path):
    import webview

    api = make_api()
    assert api.choose_replay_folder()["ok"] is False          # no window yet
    window = FakeWindow([str(tmp_path)])
    api.attach(window)

    result = api.choose_replay_folder(str(tmp_path))

    assert result == {"ok": True, "path": str(tmp_path)}
    assert window.calls == [(webview.FileDialog.FOLDER, str(tmp_path))]
    window.picked = None                                      # cancelled
    assert api.choose_replay_folder("Z:/missing") == {"ok": False, "path": ""}
    assert window.calls[-1][1] == ""                          # missing folder is not offered


def test_clips_show_what_is_happening_and_where_each_short_is():
    import json

    from stream_clipper.queue_db import KEY_MAKING, KEY_UPLOAD_PROGRESS, UploadQueue

    fill_queue()
    q = UploadQueue(paths.queue_db())
    for video_id, title in (("sched1", "Gameplay | 1"), ("new", "Gameplay | 2"),
                            ("rev", "Gameplay | 3")):
        q.mark_done(q.add(f"{video_id}.mp4", title, privacy="unlisted"), video_id, "unlisted")
    q.mark_failed(q.add("d.mp4", "Gameplay | 4"), "Clip file is gone: d.mp4", "permanent")
    q.mark_retry(q.add("e.mp4", "Gameplay | 5"), NOW + 1800, "backendError: try later",
                 "transient")
    uploading = q.add("f.mp4", "Gameplay | 6")
    assert q.claim_next(NOW).id == uploading
    q.set_state(KEY_UPLOAD_PROGRESS, json.dumps({"job_id": uploading, "percent": 45}))
    q.set_state(KEY_MAKING, json.dumps({"name": "Replay 9.mkv", "since": NOW - 30}))
    q.close()

    from stream_clipper.run_lock import single_instance

    with single_instance(paths.uploader_lock()):      # the app uploading "Gameplay | 6"
        c = make_api().clips()

    assert c["busy"] is True
    assert [n["text"] for n in c["now"]] == ["Making a Short from Replay 9.mkv",
                                              "Uploading “Gameplay | 6”: 45%"]
    steps = {i["title"]: (i["step"], i["level"]) for i in c["items"]}
    assert steps["Title one"][0].startswith("Scheduled · goes public ")
    assert steps["Title one"][1] == "good"
    assert steps["Gameplay | 2"] == (
        "Uploaded (unlisted) · title and time come with the next scheduling run", "info")
    assert steps["Gameplay | 3"] == ("Needs review: No captions 48 hours after upload", "bad")
    assert steps["Gameplay | 4"] == ("Upload failed: Clip file is gone: d.mp4", "bad")
    assert steps["Gameplay | 5"][0].startswith("Will try uploading again ")
    assert "backendError" in steps["Gameplay | 5"][0] and steps["Gameplay | 5"][1] == "warn"
    assert steps["Gameplay | 6"] == ("Uploading 45%", "busy")
    assert [i["video_id"] for i in c["items"] if i["title"] == "Title one"] == ["sched1"]


def test_clips_when_nothing_is_happening_and_when_uploads_are_paused():
    import json

    from stream_clipper.queue_db import KEY_MAKING, UploadQueue
    from stream_clipper.uploader import KEY_AUTH_PAUSED, KEY_LIMIT_UNTIL

    assert make_api().clips() == {"busy": False, "now": [], "items": []}

    q = UploadQueue(paths.queue_db())
    q.set_state(KEY_MAKING, json.dumps({"name": "Old.mkv", "since": NOW - 7200}))  # stale
    q.set_state(KEY_LIMIT_UNTIL, str(NOW + 3600))
    q.close()
    now = make_api().clips()["now"]
    assert len(now) == 1 and now[0]["level"] == "warn"
    assert now[0]["text"].startswith("Uploads are paused until ")

    q = UploadQueue(paths.queue_db())
    q.set_state(KEY_AUTH_PAUSED, "1")
    q.close()
    assert "Sign in to YouTube" in make_api().clips()["now"][0]["text"]


def test_waiting_shorts_say_uploads_are_paused_and_why_and_can_be_tried_now():
    from stream_clipper.queue_db import UploadQueue
    from stream_clipper.uploader import KEY_LIMIT_REASON, KEY_LIMIT_UNTIL

    q = UploadQueue(paths.queue_db())
    q.mark_retry(q.add("a.mp4", "Clip A"), NOW + 3600, "limit", "LIMIT", count_attempt=False)
    q.add("b.mp4", "Clip B")
    q.set_state(KEY_LIMIT_UNTIL, str(NOW + 3600))
    q.set_state(KEY_LIMIT_REASON, "uploadLimitExceeded")
    q.close()
    api = make_api()

    c = api.clips()
    assert len(c["now"]) == 1 and c["now"][0]["action"] == "resume_uploads"
    assert "daily upload limit for this channel" in c["now"][0]["text"]
    steps = {i["title"]: (i["step"], i["level"]) for i in c["items"]}
    assert steps["Clip B"][0].startswith("Waiting: uploads are paused until ")
    assert steps["Clip A"] == steps["Clip B"] and steps["Clip B"][1] == "warn"

    assert api.resume_uploads()["ok"] is True
    c = api.clips()
    assert [n.get("action") for n in c["now"]] == ["upload_now"]   # the clipper is off
    assert {i["step"] for i in c["items"]} == {"Waiting to upload"}
    assert api.resume_uploads()["ok"] is False      # nothing to resume


def test_project_quota_pause_says_when_it_resets():
    from stream_clipper.queue_db import UploadQueue
    from stream_clipper.uploader import KEY_LIMIT_REASON, KEY_LIMIT_UNTIL

    q = UploadQueue(paths.queue_db())
    q.set_state(KEY_LIMIT_UNTIL, str(NOW + 3600))
    q.set_state(KEY_LIMIT_REASON, "quotaExceeded")
    q.close()
    assert "Google project's uploads for today are used up" in make_api().clips()["now"][0]["text"]


def test_today_shows_uploads_left_and_where_every_short_is():
    import json
    from datetime import datetime

    from stream_clipper.queue_db import UploadQueue
    from stream_clipper.uploader import KEY_LIMIT_REASON, KEY_LIMIT_UNTIL
    from stream_clipper.youtube import project_key
    from stream_clipper.youtube_quota import PACIFIC, YouTubeQuotaMeter

    fill_queue()                     # 2 coming up, 1 already public, 1 review, 1 unlisted
    q = UploadQueue(paths.queue_db())
    q.add("a.mp4", "A")
    q.add("b.mp4", "B")
    q.close()
    api = make_api()
    assert api.dashboard()["today"]["uploads_left"] is None     # not signed in yet

    paths.default_token_file().write_text(json.dumps({"client_id": "abc"}), encoding="utf-8")
    meter = YouTubeQuotaMeter(paths.queue_db(), project_key("abc"),
                              clock=lambda: datetime.fromtimestamp(NOW, PACIFIC))
    for _ in range(3):
        meter.record("videos.insert", 0)

    today = api.dashboard()["today"]
    assert today["uploads_left"] == 97 and today["uploads_limit"] == 100
    assert today["resets"]
    assert (today["waiting_upload"], today["unlisted"], today["review"],
            today["scheduled"]) == (2, 1, 1, 2)

    q = UploadQueue(paths.queue_db())
    q.set_state(KEY_LIMIT_UNTIL, str(NOW + 3600))
    q.set_state(KEY_LIMIT_REASON, "quotaExceeded")    # YouTube said none are left
    q.close()
    assert api.dashboard()["today"]["uploads_left"] == 0


def test_working_on_now_names_the_short_being_scheduled_and_its_step():
    from stream_clipper.queue_db import UploadQueue
    from stream_clipper.run_lock import single_instance

    fill_queue()
    q = UploadQueue(paths.queue_db())
    q.mark_done(q.add("n.mp4", "Funny moment"), "new", "unlisted")
    q.close()
    with ShortsSchedulerQueue(paths.shorts_scheduler_db()) as store:
        store.event("new", "processing_started", "", NOW - 5)

    assert not [n for n in make_api().clips()["now"] if n["text"].startswith("Scheduling")]
    with single_instance(paths.shorts_scheduler_lock()):        # a run is going
        c = make_api().clips()
        assert {"text": "Scheduling “Funny moment”: getting captions",
                "level": "busy"} in c["now"]
        assert c["busy"] is True
        with ShortsSchedulerQueue(paths.shorts_scheduler_db()) as store:
            store.event("new", "transcript_saved", "", NOW - 1)
        assert "writing the title" in make_api().clips()["now"][0]["text"]


# ------------------------------------------------------------------ upload now
def wait_for_task(api, name: str) -> dict:
    import time

    for _ in range(100):
        state = api.task(name)
        if not state["running"]:
            return state
        time.sleep(0.02)
    raise AssertionError(f"{name} never finished")


def fake_youtube(monkeypatch, script):
    from test_uploader import FakeYT

    fake = FakeYT(script)
    monkeypatch.setattr("stream_clipper.engine.youtube_client_factory",
                        lambda cfg: lambda: fake)
    return fake


def test_clips_that_sit_waiting_with_the_clipper_off_can_be_uploaded_now(monkeypatch,
                                                                          tmp_path):
    from stream_clipper.queue_db import DONE, UploadQueue
    from stream_clipper.youtube import UploadResult

    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"x")
    q = UploadQueue(paths.queue_db())
    jid = q.add(clip, "Clip A", privacy="unlisted")
    q.close()
    fake = fake_youtube(monkeypatch, [UploadResult("vidA", "unlisted")])
    api = make_api()

    c = api.clips()
    assert c["now"][0]["action"] == "upload_now"
    assert c["now"][0]["text"].startswith(
        "1 clip waiting to upload, but nothing is uploading it right now.")
    assert c["items"][0]["can_upload"] is True and c["items"][0]["job_id"] == jid

    r = api.upload_now(jid)
    assert r["ok"] is True and r["message"].startswith("Uploading now")
    assert wait_for_task(api, "upload")["output"] == "Uploads finished."
    q = UploadQueue(paths.queue_db())
    assert q.get(jid).status == DONE and q.get(jid).video_id == "vidA"
    q.close()
    assert len(fake.calls) == 1
    c = api.clips()
    assert c["now"] == [] and c["items"][0]["can_upload"] is False


def test_a_failed_upload_can_be_tried_again_with_its_tries_back(monkeypatch, tmp_path):
    from stream_clipper.queue_db import DONE, UploadQueue
    from stream_clipper.youtube import UploadResult

    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"x")
    q = UploadQueue(paths.queue_db())
    jid = q.add(clip, "Clip A")
    q.claim_next(NOW)
    q.mark_failed(jid, "backendError (gave up)", "TRANSIENT (gave up)")
    q.close()
    fake_youtube(monkeypatch, [UploadResult("vidA", "private")])
    api = make_api()

    assert api.clips()["items"][0]["can_upload"] is True
    assert api.upload_now(None)["ok"] is True                  # "all" includes failed ones
    wait_for_task(api, "upload")
    q = UploadQueue(paths.queue_db())
    assert q.get(jid).status == DONE
    q.close()


def test_upload_now_never_touches_an_upload_in_progress_or_a_finished_one(monkeypatch):
    from stream_clipper.queue_db import UPLOADING, UploadQueue

    q = UploadQueue(paths.queue_db())
    busy = q.add("a.mp4", "A")
    q.claim_next(NOW)
    done = q.add("b.mp4", "B")
    q.claim_next(NOW)
    q.mark_done(done, "vidB")
    q.close()
    fake = fake_youtube(monkeypatch, [])
    api = make_api()

    assert {i["can_upload"] for i in api.clips()["items"]} == {False}
    for job in (busy, done, None):
        assert api.upload_now(job) == {"ok": False, "message": "Nothing is waiting to upload."}
    q = UploadQueue(paths.queue_db())
    assert q.get(busy).status == UPLOADING
    q.close()
    assert fake.calls == []


def test_upload_now_waits_for_a_youtube_pause_and_says_so(monkeypatch):
    from stream_clipper.queue_db import UploadQueue
    from stream_clipper.uploader import KEY_AUTH_PAUSED, KEY_LIMIT_UNTIL

    q = UploadQueue(paths.queue_db())
    jid = q.add("a.mp4", "A")
    q.set_state(KEY_LIMIT_UNTIL, str(NOW + 3600))
    q.close()
    fake = fake_youtube(monkeypatch, [])
    api = make_api()

    r = api.upload_now(jid)
    assert r["ok"] is False
    assert "paused until" in r["message"] and "Try uploads now" in r["message"]
    q = UploadQueue(paths.queue_db())
    q.set_state(KEY_LIMIT_UNTIL, None)
    q.set_state(KEY_AUTH_PAUSED, "1")
    q.close()
    assert "Sign in to YouTube" in api.upload_now(jid)["message"]
    assert api.task("upload")["ok"] is None and fake.calls == []


def test_upload_now_leaves_it_to_the_app_that_is_already_uploading(monkeypatch):
    from stream_clipper.queue_db import UploadQueue
    from stream_clipper.run_lock import single_instance

    q = UploadQueue(paths.queue_db())
    jid = q.add("a.mp4", "A")
    q.close()
    fake = fake_youtube(monkeypatch, [])
    api = make_api()

    with single_instance(paths.uploader_lock()):            # the tray app is uploading
        assert api.clips()["now"] == []
        r = api.upload_now(jid)
    assert r["ok"] is True and "already uploading" in r["message"]
    assert api.task("upload")["ok"] is None and fake.calls == []


def test_upload_now_wakes_the_clipper_when_it_is_on(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from stream_clipper.queue_db import UploadQueue

    q = UploadQueue(paths.queue_db())
    jid = q.add("a.mp4", "A")
    q.close()
    woken = []
    api = make_api()
    api._engine = SimpleNamespace(uploader=SimpleNamespace(wake=lambda: woken.append(1)))

    assert api.upload_now(jid)["ok"] is True
    assert woken == [1] and api.task("upload")["ok"] is None


def test_upload_now_says_when_uploading_is_turned_off(monkeypatch):
    from stream_clipper.config import Config

    cfg = Config()
    cfg.youtube.enabled = False
    api = make_api()
    monkeypatch.setattr(api, "_safe_cfg", lambda: cfg)
    assert "turned off in Settings" in api.upload_now(None)["message"]
