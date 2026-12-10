"""Single-run lock, the shared scheduler runner, `shorts` commands and daily automation."""

from __future__ import annotations

import subprocess
import sys

import pytest

from stream_clipper import automation, cli, paths, shorts_scheduler, youtube
from stream_clipper.config import Config
from stream_clipper.notify import Notifier
from stream_clipper.run_lock import AlreadyRunning, single_instance
from stream_clipper.shorts_runner import run_scheduler
from stream_clipper.shorts_scheduler import AIConfigError, ScheduleRun
from stream_clipper.shorts_scheduler_queue import ShortsSchedulerQueue


def test_only_one_scheduler_run_at_a_time(tmp_path):
    lock = tmp_path / "s.lock"
    with (single_instance(lock), pytest.raises(AlreadyRunning, match="already running"),
          single_instance(lock)):
        pass
    with single_instance(lock):  # released afterwards
        pass


@pytest.fixture
def fake_youtube(monkeypatch):
    monkeypatch.setattr(youtube, "load_credentials", lambda *_a, **_k: object())
    monkeypatch.setattr(youtube, "YouTubeClient", lambda _creds: object())


def run_with(monkeypatch, outcome) -> tuple[int, Notifier]:
    def fake_run(*_args, **_kwargs):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(shorts_scheduler, "run_schedule_job", fake_run)
    notifier = Notifier(False)
    return run_scheduler(Config(), apply=True, notifier=notifier), notifier


def test_runner_refuses_a_second_run(monkeypatch, fake_youtube, capsys):
    with single_instance(paths.shorts_scheduler_lock()):
        code, _ = run_with(monkeypatch, ScheduleRun())
    assert code == 1 and "already running" in capsys.readouterr().out


def test_expired_sign_in_is_explained_and_notified(monkeypatch, fake_youtube, capsys):
    error = youtube.YouTubeError(youtube.AUTH, "invalid_grant", "Google refused the login.")
    code, notifier = run_with(monkeypatch, error)
    assert code == 1
    assert notifier.sent[0][0] == "YouTube sign-in expired"
    assert "sign-in problem" in capsys.readouterr().out


def test_quota_message_is_about_the_scheduler_not_uploads(monkeypatch, fake_youtube, capsys):
    error = youtube.YouTubeError(youtube.LIMIT, "quotaExceeded",
                                 "Uploads will resume after midnight Pacific Time.")
    code, notifier = run_with(monkeypatch, error)
    out = capsys.readouterr().out
    assert code == 1 and "Shorts scheduler can continue after" in out
    assert "Uploads will resume" not in out and notifier.sent == []


def test_ai_problem_and_manual_review_are_notified(monkeypatch, fake_youtube):
    code, notifier = run_with(monkeypatch, AIConfigError("Gemini rejected the AI key."))
    assert code == 1 and notifier.sent[0][0] == "Shorts scheduler needs attention"

    code, notifier = run_with(monkeypatch, ScheduleRun(review_ids=["a", "b"]))
    assert code == 0 and notifier.sent[0][0] == "2 Shorts need review"


def _store_with_jobs():
    store = ShortsSchedulerQueue(paths.shorts_scheduler_db())
    store.discover([
        {"id": vid, "snippet": {"publishedAt": f"2026-12-0{n}T10:00:00Z", "title": f"T {vid}"}}
        for n, vid in enumerate(["review1", "waiting1", "done1"], start=1)
    ], now=100)
    store.mark_manual_review("review1", "No captions 48 hours after upload.", 101)
    store.mark_retry("waiting1", 9e9, "Captions not ready", 0, 1, "w", 101, status="waiting")
    store.mark_scheduled("done1", "2026-12-07T04:30:00Z", 101)
    return store


def test_shorts_list_and_retry_commands(capsys):
    _store_with_jobs().close()

    assert cli.main(["shorts", "list"]) == 0
    out = capsys.readouterr().out
    assert "review1" in out and "needs review" in out and "No captions 48 hours" in out
    assert "scheduled" in out

    assert cli.main(["shorts", "retry", "review1", "done1"]) == 0
    out = capsys.readouterr().out
    assert "Queued for retry: review1." in out and "done1: not retried; it is scheduled" in out

    assert cli.main(["shorts", "retry", "--all"]) == 0
    assert "waiting1" in capsys.readouterr().out


def test_retry_explains_an_active_yt_dlp_cooldown(capsys):
    store = _store_with_jobs()
    store.note_ytdlp_failure(9e9 - 3600, 86_400, 3600, reason="HTTP 429")
    store.close()

    cli.main(["shorts", "retry", "review1"])

    assert "yt-dlp is cooling down" in capsys.readouterr().out


def test_shorts_skip_and_remove_commands(capsys):
    _store_with_jobs().close()

    assert cli.main(["shorts", "skip", "waiting1"]) == 0
    assert cli.main(["shorts", "skip", "done1"]) == 1
    assert cli.main(["shorts", "remove", "review1"]) == 0
    assert cli.main(["shorts", "remove", "review1"]) == 1
    with ShortsSchedulerQueue(paths.shorts_scheduler_db()) as store:
        assert store.get_job("waiting1")["status"] == "skipped"
        assert store.get_job("review1") is None


# --------------------------------------------------------------- automation
class FakeSchtasks:
    def __init__(self, exists=False, fail=False):
        self.calls: list[list[str]] = []
        self.xml = ""
        self.exists, self.fail = exists, fail

    def __call__(self, args, **kwargs):
        self.calls.append(args[1:])
        if "/XML" in args:
            from pathlib import Path

            raw = Path(args[args.index("/XML") + 1]).read_bytes()
            assert raw[:2] in (b"\xff\xfe", b"\xfe\xff")  # UTF-16 with BOM
            self.xml = raw.decode("utf-16")
        code = 1 if self.fail or ("/Query" in args and not self.exists) else 0
        return subprocess.CompletedProcess(args, code, "", "Access is denied." if code else "")


def test_daily_task_catches_up_and_never_overlaps():
    xml = automation.task_xml(r"C:\App\ShortlarkCLI.exe", "schedule-shorts --apply", "09:00",
                              r"C:\Users\me\AppData\Roaming\StreamClipper", r"PC\me")
    assert "<StartWhenAvailable>true</StartWhenAvailable>" in xml
    assert "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>" in xml
    assert "<DaysInterval>1</DaysInterval>" in xml and "T09:00:00</StartBoundary>" in xml
    assert "<Arguments>schedule-shorts --apply</Arguments>" in xml
    assert "<LogonType>InteractiveToken</LogonType>" in xml


def test_enable_creates_task_from_xml_and_disable_removes_it():
    fake = FakeSchtasks()
    automation.enable("08:30", runner=fake)
    assert fake.calls[0][:3] == ["/Create", "/TN", "Shortlark Personal Shorts"]
    assert "T08:30:00" in fake.xml and "stream_clipper.background" in fake.xml

    automation.disable(runner=fake)  # not created in the fake: nothing to delete
    assert not any(call[0] == "/Delete" for call in fake.calls)
    fake.exists = True
    automation.disable(runner=fake)
    assert fake.calls[-1][0] == "/Delete"


def test_automation_errors_are_plain_english():
    with pytest.raises(automation.AutomationError, match="24-hour time"):
        automation.enable("9am", runner=FakeSchtasks())
    with pytest.raises(automation.AutomationError, match="could not create the daily task"):
        automation.enable("09:00", runner=FakeSchtasks(fail=True))


def test_automation_command(monkeypatch, capsys):
    fake = FakeSchtasks()
    monkeypatch.setattr(automation, "enable", lambda t: fake.calls.append(["on", t]))
    monkeypatch.setattr(automation, "is_enabled", lambda: True)

    assert cli.main(["shorts", "automation", "on", "--time", "07:15"]) == 0
    assert fake.calls == [["on", "07:15"]] and "ON" in capsys.readouterr().out
    assert cli.main(["shorts", "automation", "status"]) == 0
    assert "ON." in capsys.readouterr().out


def test_schedule_shorts_video_option_reaches_the_scheduler(monkeypatch, fake_youtube):
    from stream_clipper import cli

    seen = {}

    def fake_run(*_args, **kwargs):
        seen.update(kwargs)
        return ScheduleRun()

    monkeypatch.setattr(shorts_scheduler, "run_schedule_job", fake_run)
    monkeypatch.setattr(cli, "_load", lambda _args: Config())
    code = cli.main(["schedule-shorts", "--apply", "--video", "abc", "--video", "def"])
    assert code == 0
    assert seen["apply"] is True and seen["video_ids"] == ["abc", "def"]


def test_daily_run_time_is_read_back_from_the_task():
    xml = automation.task_xml("app.exe", "schedule-shorts --apply", "08:30", "C:/x", "me")

    def query(args, **kwargs):
        assert args[1:] == ["/Query", "/TN", automation.TASK_NAME, "/XML"]
        return subprocess.CompletedProcess(args, 0, xml, "")

    def missing(args, **kwargs):
        return subprocess.CompletedProcess(args, 1, "", "not found")

    assert automation.start_time(query) == "08:30"
    assert automation.start_time(missing) is None


def test_daily_task_runs_without_a_console_window(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "ShortlarkCLI.exe"))
    assert automation.task_command() == (str(tmp_path / "Shortlark.exe"), "--run-shorts")

    monkeypatch.setattr(sys, "frozen", False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
    (tmp_path / "pythonw.exe").write_bytes(b"")
    assert automation.task_command() == (str(tmp_path / "pythonw.exe"),
                                         "-m stream_clipper.background")


class TaskOnDisk:
    """A fake schtasks holding one task that /Query /XML returns and /Create replaces."""

    def __init__(self, xml: str | None):
        self.xml, self.created = xml, 0

    def __call__(self, args, **kwargs):
        if args[1] == "/Create":
            from pathlib import Path

            self.xml = Path(args[args.index("/XML") + 1]).read_bytes().decode("utf-16")
            self.created += 1
            return subprocess.CompletedProcess(args, 0, "", "")
        if self.xml is None:
            return subprocess.CompletedProcess(args, 1, "", "not found")
        return subprocess.CompletedProcess(args, 0, self.xml, "")


def test_older_daily_tasks_are_moved_to_the_windowless_command():
    command, arguments = automation.task_command()
    old = automation.task_xml(r"C:\old\python.exe", "-m stream_clipper schedule-shorts --apply",
                              "07:15", "C:/x", "me")
    task = TaskOnDisk(old)

    assert automation.refresh(task) is True
    assert f"<Command>{command}</Command>" in task.xml
    assert f"<Arguments>{arguments}</Arguments>" in task.xml and "T07:15:00" in task.xml
    assert automation.refresh(task) is False and task.created == 1   # already up to date
    assert automation.refresh(TaskOnDisk(None)) is False             # automation is off


def test_background_run_needs_no_console(monkeypatch):
    from stream_clipper import background, gui

    seen = []

    def fake_main(argv):
        print("goes nowhere")
        sys.stderr.write("also nowhere\n")
        seen.append(argv)
        return 3

    monkeypatch.setattr(cli, "main", fake_main)
    monkeypatch.setattr(sys, "stdout", None)   # what pythonw and windowed exes have
    monkeypatch.setattr(sys, "stderr", None)
    assert background.run_daily_shorts() == 3
    assert gui.gui_main(["--run-shorts"]) == 3
    assert seen == [["schedule-shorts", "--apply"]] * 2


def test_a_running_scheduler_can_be_seen_without_blocking_it(tmp_path):
    from stream_clipper.run_lock import is_running

    lock = tmp_path / "s.lock"
    assert is_running(lock) is False
    with single_instance(lock):
        assert is_running(lock) is True
    assert is_running(lock) is False
    with single_instance(lock):            # the check itself never kept the lock
        pass


def test_a_new_run_waits_a_moment_for_a_status_check_instead_of_failing(tmp_path):
    lock = tmp_path / "s.lock"
    check = single_instance(lock)
    check.__enter__()                       # the window is looking at the lock
    waits = []

    def wait(seconds):
        waits.append(seconds)
        check.__exit__(None, None, None)    # ...and lets go a moment later

    with single_instance(lock, wait=wait):
        pass
    assert waits == [0.1]
