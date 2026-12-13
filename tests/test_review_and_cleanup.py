"""Review checks, suggested publish times, AI drafts in the background and removing what
older versions left behind."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from stream_clipper import ai_titles, automation, legacy, paths
from stream_clipper.queue_db import DRAFT_FAILED, DRAFT_READY, DRAFT_WAITING, UploadQueue
from stream_clipper.review import ReviewError, check_approval

NOW = datetime(2026, 12, 6, 4, 0, tzinfo=UTC).timestamp()
IST = ZoneInfo("Asia/Kolkata")


def test_a_local_publish_time_is_sent_to_youtube_in_utc():
    *_rest, privacy, when = check_approval("T", "", "", "schedule", "2026-12-07 18:30", NOW, IST)
    assert (privacy, when) == ("private", "2026-12-07T13:00:00Z")
    *_rest, privacy, when = check_approval("T", "", "", "unlisted", "2026-12-07 18:30", NOW, IST)
    assert (privacy, when) == ("unlisted", None)


def test_tags_are_split_and_deduplicated_and_limited():
    _t, _d, tags, *_ = check_approval("T", "", "a, b c,,A", "public", "", NOW, IST)
    assert tags == ["a", "b c"]
    with pytest.raises(ReviewError, match="tags are too long"):
        check_approval("T", "", ",".join(f"tag{i:03}" for i in range(100)), "public", "",
                       NOW, IST)
    with pytest.raises(ReviewError, match="like 2026-12-24"):
        check_approval("T", "", "", "schedule", "tomorrow", NOW, IST)


class FakeWriterService:
    def __init__(self, *answers):
        self.answers = list(answers)

    def __call__(self, audio, token_provider, sleep):
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_the_draft_writer_fills_review_and_never_touches_an_approved_short(monkeypatch):
    monkeypatch.setattr(ai_titles, "extract_audio", lambda ffmpeg, clip, workdir: b"ogg")
    monkeypatch.setattr(ai_titles, "write_draft", FakeWriterService(
        ai_titles.Draft("AI title", "AI text #a #b #c", 9),
        ai_titles.LimitedError("Used today's 10 AI titles.", 3600)))
    notes = []
    with UploadQueue(paths.queue_db()) as q:
        a = q.add("a.mp4", "Template A", draft_status=DRAFT_WAITING)
        b = q.add("b.mp4", "Template B", draft_status=DRAFT_WAITING)
        c = q.add("c.mp4", "Template C", draft_status=DRAFT_WAITING)
        q.approve(c, "Mine", "", [], "unlisted", None)
        writer = ai_titles.DraftWriter(q, Path("ffmpeg"), lambda: lambda: "tok",
                                       notify=lambda title, text: notes.append(title))
        assert writer.run_pending() == 2
        assert (q.get(a).title, q.get(a).draft_status) == ("AI title", DRAFT_READY)
        assert q.get(b).title == "Template B" and q.get(b).draft_status == DRAFT_FAILED
        assert "ask again later" in q.get(b).draft_error
        assert q.get(c).title == "Mine"
    assert notes == ["Short ready for review"]



def test_write_all_asks_once_per_short_and_stops_when_the_day_is_used(monkeypatch):
    monkeypatch.setattr(ai_titles, "extract_audio", lambda ffmpeg, clip, workdir: b"ogg")
    service = FakeWriterService(
        ai_titles.Draft("AI one", "x #a #b #c", 9),
        ai_titles.LimitedError("Used today's 10 AI titles.", 3600))
    monkeypatch.setattr(ai_titles, "write_draft", service)
    notes = []
    with UploadQueue(paths.queue_db()) as q:
        plain = [q.add(f"{n}.mp4", f"Template {n}") for n in "abcd"]
        done = q.add("e.mp4", "Template e")
        q.set_draft(done, DRAFT_READY, None, "Already AI", "")
        approved = q.add("f.mp4", "Template f")
        q.approve(approved, "Mine", "", [], "unlisted", None)
        writer = ai_titles.DraftWriter(q, Path("ffmpeg"), lambda: lambda: "tok",
                                       notify=lambda title, text: notes.append(title))

        assert writer.request_all() == plain
        assert writer.run_pending() == 2
        assert q.get(plain[0]).title == "AI one"
        for rest in plain[1:]:
            assert q.get(rest).draft_status == DRAFT_FAILED
            assert "ask again later" in q.get(rest).draft_error
        assert service.answers == []                      # asked twice, not four times
        assert q.get(done).title == "Already AI" and q.get(approved).title == "Mine"
        assert notes == []                                # no toast for each one
        assert q.request_all_drafts() == plain[1:]        # failed ones can be asked again


def test_old_daily_task_scheduler_data_and_yt_dlp_are_removed():
    calls = []

    def schtasks(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    home = paths.app_dir()
    (home / "shorts-scheduler.sqlite3").write_text("old")
    (home / "yt-dlp" / "2026.1.1").mkdir(parents=True)
    (home / "queue.sqlite3").write_text("keep")
    automation_runner = automation._schtasks
    try:
        automation._schtasks = lambda args, runner: schtasks(args)
        removed = legacy.clean_up()
    finally:
        automation._schtasks = automation_runner

    assert removed == ["daily task", "shorts-scheduler.sqlite3", "yt-dlp"]
    assert [a[:2] for a in calls] == [["/Query", "/TN"], ["/Delete", "/TN"]]
    assert not (home / "yt-dlp").exists() and (home / "queue.sqlite3").exists()
    assert legacy.clean_up() == []        # safe to repeat


def test_the_old_daily_task_command_only_cleans_up(monkeypatch):
    from stream_clipper import gui

    ran = []
    monkeypatch.setattr(legacy, "clean_up", lambda: ran.append(1) or [])
    assert gui.gui_main(["--run-shorts"]) == 0 and ran == [1]


def test_installer_removes_the_old_daily_task():
    root = Path(__file__).resolve().parents[1]
    script = (root / "packaging" / "Shortlark.iss").read_text(encoding="utf-8")
    assert '/Delete /TN ""Shortlark Shorts"" /F' in script
    workflow = (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "yt_dlp" not in workflow
    assert "yt-dlp" not in (root / "pyproject.toml").read_text(encoding="utf-8")
