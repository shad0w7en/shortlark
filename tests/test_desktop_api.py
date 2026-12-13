"""The data and actions behind the Shortlark window (no window needed)."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from stream_clipper import paths
from stream_clipper.desktop_api import DesktopApi, parse_log_lines
from stream_clipper.queue_db import DISCARDED, PENDING, REVIEW, UploadQueue

NOW = datetime(2026, 12, 6, 4, 0, tzinfo=UTC).timestamp()


def make_api(opened=None, played=None) -> DesktopApi:
    return DesktopApi(clock=lambda: NOW, opener=(opened.append if opened is not None else print),
                      file_opener=(played.append if played is not None else print))


def add(q: UploadQueue, *args, **kwargs) -> int:
    """An approved clip, waiting to upload."""
    return q.add(*args, status=PENDING, **kwargs)


def signed_in(monkeypatch) -> None:
    monkeypatch.setattr(DesktopApi, "_signed_in", staticmethod(lambda cfg: True))


def approved_with_times() -> None:
    with UploadQueue(paths.queue_db()) as q:
        for title, publish_at in (("Title one", "2026-12-08T04:30:00Z"),
                                  ("Title two", "2026-12-07T04:30:00Z"),
                                  ("Old one", "2026-12-01T04:30:00Z")):    # already public
            jid = q.add(f"{title}.mp4", "template")
            q.approve(jid, title, "Desc", [], "private", publish_at, NOW - 600)
        q.add("new.mp4", "Waiting for review")


def test_upcoming_lists_approved_future_times_in_order():
    approved_with_times()
    data = make_api().upcoming()

    assert [item["title"] for item in data["scheduled"]] == ["Title two", "Title one"]
    assert data["scheduled"][0]["status"] == "Waiting to upload"


def test_dashboard_counts_shorts_to_review():
    approved_with_times()
    data = make_api().dashboard()

    assert data["headline"] == "1 Short is waiting for your review."
    assert data["review"] == 1
    assert data["today"]["scheduled"] == 2 and len(data["upcoming"]) == 2
    assert data["youtube"] == {"ok": False, "text": "Not signed in"}
    assert "automation" not in data


def test_review_lists_each_short_with_a_suggested_time_and_its_settings(tmp_path):
    with UploadQueue(paths.queue_db()) as q:
        q.add(tmp_path / "Short 1.mp4", "Valorant | 1", "Desc", ["shorts", "gaming"])
        q.add(tmp_path / "Short 2.mp4", "Valorant | 2", draft_status="waiting")
    items = make_api().review()["items"]

    assert [i["title"] for i in items] == ["Valorant | 1", "Valorant | 2"]
    assert items[0]["tags"] == "shorts, gaming" and items[0]["file_name"] == "Short 1.mp4"
    assert items[1]["draft"] == "waiting"
    first, second = (datetime.fromisoformat(i["suggested_publish_at"].replace("Z", "+00:00"))
                     for i in items)
    assert first.timestamp() > NOW and (second - first).total_seconds() == 2 * 3600
    assert items[0]["settings_line"] == "Not made for kids · Gaming"


def test_approve_uploads_exactly_what_the_user_approved(monkeypatch):
    signed_in(monkeypatch)
    with UploadQueue(paths.queue_db()) as q:
        jid = q.add("a.mp4", "Template title", "Template", ["shorts"])
    api = make_api()
    woken = []
    from types import SimpleNamespace
    api._engine = SimpleNamespace(uploader=SimpleNamespace(wake=lambda: woken.append(1)))

    r = api.approve(jid, {"title": "My title", "description": "Mine #a", "tags": "x, y",
                          "visibility": "schedule", "publish_at": "2026-12-07T14:30:00.000Z"})

    assert r["ok"] is True and "goes public" in r["message"] and woken == [1]
    with UploadQueue(paths.queue_db()) as q:
        job = q.get(jid)
    assert (job.status, job.title, job.description, job.tags, job.privacy, job.publish_at) == (
        PENDING, "My title", "Mine #a", ["x", "y"], "private", "2026-12-07T14:30:00Z")
    assert api.approve(jid, {"title": "Again", "visibility": "public"})["ok"] is False


def test_approve_refuses_what_youtube_would_refuse(monkeypatch):
    signed_in(monkeypatch)
    with UploadQueue(paths.queue_db()) as q:
        jid = q.add("a.mp4", "T")
    api = make_api()
    good = {"title": "Ok", "description": "", "tags": "", "visibility": "unlisted"}

    for change, words in (({"title": "  "}, "Write a title"),
                          ({"title": "x" * 101}, "YouTube allows 100"),
                          ({"title": "a <b>"}, "< or >"),
                          ({"description": "é" * 2501}, "too long"),
                          ({"visibility": "everyone"}, "who can see"),
                          ({"visibility": "schedule", "publish_at": ""}, "Choose when"),
                          ({"visibility": "schedule", "publish_at": "2026-12-06T04:05:00Z"},
                           "15 minutes")):
        r = api.approve(jid, good | change)
        assert r["ok"] is False and words.lower() in r["message"].lower(), change
    with UploadQueue(paths.queue_db()) as q:
        assert q.get(jid).status == REVIEW
    assert api.approve(jid, good)["ok"] is True


def test_discard_keeps_the_file_and_uploads_nothing(tmp_path):
    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"x")
    with UploadQueue(paths.queue_db()) as q:
        jid = q.add(clip, "T")
    api = make_api()

    assert api.discard(jid)["ok"] is True and clip.exists()
    with UploadQueue(paths.queue_db()) as q:
        assert q.get(jid).status == DISCARDED
    assert api.discard(jid)["ok"] is False


def test_the_clip_can_be_watched_before_approving(tmp_path):
    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"x")
    with UploadQueue(paths.queue_db()) as q:
        jid = q.add(clip, "T")
        gone = q.add(tmp_path / "gone.mp4", "T")
    played: list[Path] = []
    api = make_api(played=played)

    assert api.open_clip(jid)["ok"] is True and played == [clip]
    assert api.open_clip(gone)["ok"] is False


def test_a_new_ai_draft_needs_a_sign_in_and_goes_to_the_running_writer(monkeypatch):
    from types import SimpleNamespace

    with UploadQueue(paths.queue_db()) as q:
        jid = q.add("a.mp4", "T")
    api = make_api()
    assert api.redraft(jid)["ok"] is False                       # not signed in
    signed_in(monkeypatch)
    asked = []
    api._engine = SimpleNamespace(drafts=SimpleNamespace(request=lambda j: asked.append(j) or True))
    assert api.redraft(jid)["ok"] is True and asked == [jid]



def test_write_all_ai_titles_needs_a_sign_in_and_goes_to_the_running_writer(monkeypatch):
    from types import SimpleNamespace

    with UploadQueue(paths.queue_db()) as q:
        q.add("a.mp4", "T")
    api = make_api()
    assert api.redraft_all()["ok"] is False                      # not signed in
    signed_in(monkeypatch)
    api._engine = SimpleNamespace(drafts=SimpleNamespace(request_all=lambda: [1, 2]))
    r = api.redraft_all()
    assert r["ok"] is True and "2 Shorts" in r["message"]
    api._engine = SimpleNamespace(drafts=SimpleNamespace(request_all=lambda: []))
    assert "already has an AI title" in api.redraft_all()["message"]



def test_write_all_ai_titles_without_the_clipper_running(monkeypatch):
    from stream_clipper import engine, ffmpeg

    with UploadQueue(paths.queue_db()) as q:
        a = q.add("a.mp4", "T")
        b = q.add("b.mp4", "T")
    signed_in(monkeypatch)
    monkeypatch.setattr(ffmpeg, "find_ffmpeg", lambda configured: Path("ffmpeg"))

    class Writer:
        limited = None

        def __init__(self, uploads):
            self.uploads = uploads

        def request_all(self):
            return self.uploads.request_all_drafts()

        def run_pending(self):
            self.uploads.set_draft(a, "ready", None, "AI", "")
            self.uploads.set_draft(b, "failed", "Limit.")

    monkeypatch.setattr(engine, "draft_writer", lambda cfg, uploads, ff, notify: Writer(uploads))
    api = make_api()
    r = api.redraft_all()
    assert r["ok"] is True and r["started"] is True and "2 Shorts" in r["message"]
    assert wait_for_task(api, "draft")["output"] == "AI titles written for 1 of 2 Shorts."


def test_delete_my_data_runs_in_the_background(monkeypatch):
    from stream_clipper import app_actions

    monkeypatch.setattr(app_actions, "delete_my_data", lambda cfg: "Deleted.")
    api = make_api()
    assert api.delete_my_data()["started"] is True
    assert wait_for_task(api, "delete_data")["output"] == "Deleted."


def test_a_sign_in_from_before_1_6_counts_as_signed_out(tmp_path, monkeypatch):
    from stream_clipper.config import Config

    cfg = Config()
    client = tmp_path / "client.json"
    client.write_text(json.dumps({"installed": {"client_id": "abc"}}), encoding="utf-8")
    monkeypatch.setattr(Config, "client_secret_path", lambda self: client)
    token = cfg.token_path()
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text(json.dumps({"client_id": "abc", "scopes": [
        "https://www.googleapis.com/auth/youtube.upload"]}), encoding="utf-8")
    assert DesktopApi._signed_in(cfg) is True
    token.write_text(json.dumps({"client_id": "abc", "scopes": [
        "https://www.googleapis.com/auth/youtube.force-ssl"]}), encoding="utf-8")
    assert DesktopApi._signed_in(cfg) is False


def test_log_lines_are_parsed_friendly_and_filtered():
    raw = [
        "2026-12-06 03:57:01,123 INFO    stream_clipper.ai_titles: video=abc "
        "step=ai_draft Writing an AI title from the clip's sound.\n",
        "2026-12-06 03:57:02,000 WARNING stream_clipper.uploader: Upload paused.\n",
        "  second line of the warning\n",
    ]
    entries = parse_log_lines(raw)

    assert entries[0]["message"] == "Writing an AI title from the clip's sound."
    assert entries[0]["video"] == "abc" and entries[0]["area"] == "review"
    assert entries[1]["area"] == "clips" and "second line" in entries[1]["technical"]

    assert entries[0]["detail"] is False


def test_plain_log_view_reads_times_naturally():
    raw = ["2026-12-06 04:00:11,937 INFO    stream_clipper.review: step=approve job=3 "
           "Approved: goes public 2026-12-09T22:00:00+05:30.\n"]
    (entry,) = parse_log_lines(raw)

    assert entry["detail"] is False and entry["area"] == "review"
    assert "2026-12-09T" not in entry["message"]
    # Shown in the PC's own time zone, so the expected text depends on where tests run.
    local = datetime.fromisoformat("2026-12-09T22:00:00+05:30").astimezone()
    assert entry["message"] == (
        f"Approved: goes public {local:%a} {local.day} {local:%b}, {local:%H:%M}.")


def test_problem_filter_reads_the_log_file():
    raw = [
        "2026-12-06 03:57:01,123 INFO    stream_clipper.review: ok\n",
        "2026-12-06 03:57:02,000 WARNING stream_clipper.uploader: Upload paused.\n",
    ]
    paths.log_dir().joinpath("stream-clipper.log").write_text("".join(raw), encoding="utf-8")
    problems = make_api().logs("problems")["entries"]
    assert [e["message"] for e in problems] == ["Upload paused."]


def test_settings_never_return_secrets_and_save_validates(monkeypatch):
    monkeypatch.setenv("STREAMCLIPPER_OBS_PASSWORD", "secret-value")
    api = make_api()
    data = api.settings()

    assert "password" not in data["form"] and data["obs_password_saved"] is True
    assert "secret-value" not in str(data)
    assert "automation" not in data and "ytdlp" not in data
    assert api.save_settings({"port": "not a number"})["ok"] is False
    result = api.save_settings({"port": "4470", "ai_titles": False})
    assert result == {"ok": True, "message": "Settings saved."}
    env = paths.env_file().read_text()
    assert 'STREAMCLIPPER_OBS_PORT="4470"' in env
    assert 'STREAMCLIPPER_YOUTUBE_AI_TITLES="false"' in env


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


def test_credit_links_open_the_makers_pages():
    opened: list[str] = []
    api = make_api(opened)

    assert api.open("instagram")["ok"] is True and api.open("youtube")["ok"] is True
    assert api.open("google_permissions")["ok"] is True
    assert opened == ["https://www.instagram.com/shadow7en/",
                      "https://www.youtube.com/@Shadow7eN",
                      "https://myaccount.google.com/connections"]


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


def test_nothing_in_the_window_adds_text_to_descriptions_or_schedules_by_itself():
    ui = (Path(paths.__file__).parent / "data" / "ui" / "app.js").read_text(encoding="utf-8")
    for gone in ("shorts_help_line", "set_automation", "run_scheduler", "update_ytdlp",
                 "Scheduled with Shortlark"):
        assert gone not in ui
    assert "Approve & upload" in ui


def test_pages_draw_nested_lists_of_elements():
    """1.6.0 bug: Review returns one element per Short inside a list; without flattening,
    the page showed "[object HTMLElement]" text instead of the Shorts."""
    ui = (Path(paths.__file__).parent / "data" / "ui" / "app.js").read_text(encoding="utf-8")
    render = ui[ui.index("async function render()"):ui.index("async function updateBadge")]
    assert ".flat(Infinity)" in render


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
    from stream_clipper.queue_db import KEY_MAKING, KEY_UPLOAD_PROGRESS

    q = UploadQueue(paths.queue_db())
    scheduled = q.add("a.mp4", "Gameplay | 1")
    q.approve(scheduled, "Title one", "", [], "private", "2026-12-08T04:30:00Z", NOW)
    q.claim_next(NOW)
    q.mark_done(scheduled, "vid1", "private")
    q.mark_done(add(q, "b.mp4", "Gameplay | 2", privacy="unlisted"), "vid2", "unlisted")
    q.add("c.mp4", "Gameplay | 3")                                   # waiting for review
    q.add("w.mp4", "Gameplay | 7", draft_status="writing")
    q.mark_failed(add(q, "d.mp4", "Gameplay | 4"), "Clip file is gone: d.mp4", "permanent")
    q.mark_retry(add(q, "e.mp4", "Gameplay | 5"), NOW + 1800, "backendError: try later",
                 "transient")
    uploading = add(q, "f.mp4", "Gameplay | 6")
    q.set_state(KEY_UPLOAD_PROGRESS, json.dumps({"job_id": uploading, "percent": 45}))
    q.set_state(KEY_MAKING, json.dumps({"name": "Replay 9.mkv", "since": NOW - 30}))
    q.close()
    q = UploadQueue(paths.queue_db())
    assert q.claim_next(NOW).id == uploading
    q.close()

    from stream_clipper.run_lock import single_instance

    with single_instance(paths.uploader_lock()):      # the app uploading "Gameplay | 6"
        c = make_api().clips()

    assert c["busy"] is True
    assert [n["text"] for n in c["now"]] == ["Making a Short from Replay 9.mkv",
                                              "Uploading “Gameplay | 6”: 45%",
                                              "Writing an AI title for w.mp4"]
    steps = {i["title"]: (i["step"], i["level"]) for i in c["items"]}
    assert steps["Title one"][0].startswith("Uploaded · goes public ")
    assert steps["Gameplay | 2"] == ("Uploaded (unlisted)", "good")
    assert steps["Gameplay | 3"] == (
        "Waiting for your review · nothing is uploaded until you approve it", "warn")
    assert steps["Gameplay | 4"] == ("Upload failed: Clip file is gone: d.mp4", "bad")
    assert steps["Gameplay | 5"][0].startswith("Will try uploading again ")
    assert steps["Gameplay | 6"] == ("Uploading 45%", "busy")
    review_items = [i for i in c["items"] if i["title"] == "Gameplay | 3"]
    assert review_items[0]["can_review"] is True and review_items[0]["can_upload"] is False


def test_clips_when_nothing_is_happening_and_when_uploads_are_paused():
    import json

    from stream_clipper.queue_db import KEY_MAKING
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
    from stream_clipper.uploader import KEY_LIMIT_REASON, KEY_LIMIT_UNTIL

    q = UploadQueue(paths.queue_db())
    q.mark_retry(add(q, "a.mp4", "Clip A"), NOW + 3600, "limit", "LIMIT", count_attempt=False)
    add(q, "b.mp4", "Clip B")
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
    assert {i["step"] for i in c["items"]} == {"Approved · waiting to upload"}
    assert api.resume_uploads()["ok"] is False      # nothing to resume


def test_project_quota_pause_says_when_it_resets():
    from stream_clipper.uploader import KEY_LIMIT_REASON, KEY_LIMIT_UNTIL

    q = UploadQueue(paths.queue_db())
    q.set_state(KEY_LIMIT_UNTIL, str(NOW + 3600))
    q.set_state(KEY_LIMIT_REASON, "quotaExceeded")
    q.close()
    assert "Google project's uploads for today are used up" in make_api().clips()["now"][0]["text"]


def test_today_shows_uploads_left_and_where_every_short_is():
    from stream_clipper.uploader import KEY_LIMIT_REASON, KEY_LIMIT_UNTIL
    from stream_clipper.youtube import project_key
    from stream_clipper.youtube_quota import PACIFIC, YouTubeQuotaMeter

    approved_with_times()                 # 2 coming up, 1 already public, 1 to review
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
    assert (today["waiting_upload"], today["review"], today["scheduled"]) == (3, 1, 2)

    q = UploadQueue(paths.queue_db())
    q.set_state(KEY_LIMIT_UNTIL, str(NOW + 3600))
    q.set_state(KEY_LIMIT_REASON, "quotaExceeded")    # YouTube said none are left
    q.close()
    assert api.dashboard()["today"]["uploads_left"] == 0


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
    from stream_clipper.queue_db import DONE
    from stream_clipper.youtube import UploadResult

    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"x")
    q = UploadQueue(paths.queue_db())
    jid = add(q, clip, "Clip A", privacy="unlisted")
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
    from stream_clipper.queue_db import DONE
    from stream_clipper.youtube import UploadResult

    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"x")
    q = UploadQueue(paths.queue_db())
    jid = add(q, clip, "Clip A")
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
    from stream_clipper.queue_db import UPLOADING

    q = UploadQueue(paths.queue_db())
    busy = add(q, "a.mp4", "A")
    q.claim_next(NOW)
    done = add(q, "b.mp4", "B")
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
    from stream_clipper.uploader import KEY_AUTH_PAUSED, KEY_LIMIT_UNTIL

    q = UploadQueue(paths.queue_db())
    jid = add(q, "a.mp4", "A")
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
    from stream_clipper.run_lock import single_instance

    q = UploadQueue(paths.queue_db())
    jid = add(q, "a.mp4", "A")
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


    q = UploadQueue(paths.queue_db())
    jid = add(q, "a.mp4", "A")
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


# ------------------------------------------------------------ owner's notice (1.8)
def notice_api(monkeypatch, *answers):
    from stream_clipper import shortlark_service

    answers = list(answers)
    asked = []

    def fetch(timeout=10):
        asked.append(1)
        return answers.pop(0)

    monkeypatch.setattr(shortlark_service, "fetch_status", fetch)
    times = [NOW]
    api = DesktopApi(clock=lambda: times[0], opener=print, file_opener=print)
    api._start_thread = lambda target: target()     # read the notice at once in tests
    return api, asked, times


def test_dashboard_shows_the_owners_notice_and_rereads_it_every_10_minutes(monkeypatch):
    api, asked, times = notice_api(
        monkeypatch,
        {"ai_titles": True, "ai_edits": True, "message": "Back at 18:00 UTC."},
        {"ai_titles": True, "ai_edits": True, "message": ""})
    assert api.dashboard()["notice"] == {"text": "Back at 18:00 UTC."}
    times[0] = NOW + 300
    assert api.dashboard()["notice"] == {"text": "Back at 18:00 UTC."}
    assert len(asked) == 1
    times[0] = NOW + 601
    assert api.dashboard()["notice"] is None
    assert len(asked) == 2


def test_dashboard_says_when_ai_titles_are_switched_off(monkeypatch):
    api, _asked, _t = notice_api(monkeypatch, {"ai_titles": False, "ai_edits": True, "message": ""})
    assert "AI titles are switched off" in api.dashboard()["notice"]["text"]


def test_dashboard_keeps_the_last_notice_when_the_website_is_down(monkeypatch):
    api, _asked, times = notice_api(
        monkeypatch, {"ai_titles": True, "ai_edits": True, "message": "Hi"}, None)
    api.dashboard()
    times[0] = NOW + 700
    assert api.dashboard()["notice"] == {"text": "Hi"}
