"""Daily automatic Shorts scheduling with Windows Task Scheduler.

The task runs `schedule-shorts --apply` once a day as the signed-in user. Settings checked
against Microsoft's Task Scheduler schema docs (Dec 2026):
- StartWhenAvailable: start as soon as possible after a missed start (PC was off/asleep).
- MultipleInstancesPolicy IgnoreNew: never start a second copy while one is running.
  (The scheduler's own file lock also stops overlap with the app or the command line.)
- Battery conditions off, so laptops on battery still run it; 2 hour time limit.
"""

from __future__ import annotations

import getpass
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from xml.sax.saxutils import escape, unescape

from stream_clipper import paths

TASK_NAME = "Shortlark Personal Shorts"  # 1.6+ deletes "Shortlark Shorts"
Runner = Callable[..., subprocess.CompletedProcess]


class AutomationError(Exception):
    pass


def task_command() -> tuple[str, str]:
    """The program and arguments the daily task runs. Both are windowless, so no console
    window pops up each day; output goes to the log."""
    if getattr(sys, "frozen", False):  # installed app: the windowed exe beside this one
        return str(Path(sys.executable).with_name("Shortlark.exe")), "--run-shorts"
    windowless = Path(sys.executable).with_name("pythonw.exe")
    python = str(windowless) if windowless.is_file() else sys.executable
    return python, "-m stream_clipper.background"


def task_xml(command: str, arguments: str, start_time: str, working_dir: str,
             user: str, today: date | None = None) -> str:
    start = datetime.combine(today or date.today(),
                             datetime.strptime(start_time, "%H:%M").time())
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Shortlark Personal: schedule new unlisted YouTube Shorts.</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{start.isoformat(timespec="seconds")}</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <StartWhenAvailable>true</StartWhenAvailable>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT2H</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(command)}</Command>
      <Arguments>{escape(arguments)}</Arguments>
      <WorkingDirectory>{escape(working_dir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _schtasks(args: list[str], runner: Runner) -> subprocess.CompletedProcess:
    if sys.platform != "win32" and runner is subprocess.run:
        raise AutomationError("Daily automation is only available on Windows.")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return runner(["schtasks", *args], capture_output=True, text=True, creationflags=flags)


def enable(start_time: str = "09:00", runner: Runner = subprocess.run) -> None:
    try:
        datetime.strptime(start_time, "%H:%M")
    except ValueError:
        raise AutomationError("Use a 24-hour time like 09:00 for the daily run.") from None
    command, arguments = task_command()
    user = f"{os.environ.get('USERDOMAIN', '')}\\{getpass.getuser()}".lstrip("\\")
    xml = task_xml(command, arguments, start_time, str(paths.app_dir()), user)
    with tempfile.TemporaryDirectory(prefix="stream-clipper-task-") as folder:
        path = Path(folder) / "task.xml"
        path.write_text(xml, encoding="utf-16")
        result = _schtasks(["/Create", "/TN", TASK_NAME, "/XML", str(path), "/F"], runner)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise AutomationError(
            f"Windows could not create the daily task: {detail or 'unknown error'}. "
            "Try again, or turn automation on from the app."
        )


def disable(runner: Runner = subprocess.run) -> None:
    if not is_enabled(runner):
        return
    result = _schtasks(["/Delete", "/TN", TASK_NAME, "/F"], runner)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise AutomationError(f"Windows could not remove the daily task: {detail}")


def is_enabled(runner: Runner = subprocess.run) -> bool:
    return _schtasks(["/Query", "/TN", TASK_NAME], runner).returncode == 0


def start_time(runner: Runner = subprocess.run) -> str | None:
    """The daily run time (HH:MM) of the task, or None if there is no task."""
    match = re.search(r"<StartBoundary>[^<]*T(\d\d:\d\d)", _task_xml(runner) or "")
    return match.group(1) if match else None


def _task_xml(runner: Runner) -> str | None:
    result = _schtasks(["/Query", "/TN", TASK_NAME, "/XML"], runner)
    return (result.stdout or "") if result.returncode == 0 else None


def refresh(runner: Runner = subprocess.run) -> bool:
    """Point an existing daily task at this app's current command, keeping its time.

    Tasks made by older versions ran a console program (a window popped up each day), and
    an app that moved folders leaves a task pointing at the old place. True if updated.
    """
    xml = _task_xml(runner)
    if xml is None:
        return False
    found = []
    for tag in ("Command", "Arguments"):
        match = re.search(f"<{tag}>([^<]*)</{tag}>", xml)
        found.append(unescape(match.group(1)) if match else "")
    if tuple(found) == task_command():
        return False
    enable(start_time(runner) or "09:00", runner)
    return True
