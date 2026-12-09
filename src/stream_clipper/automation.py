"""Removes the daily "Shortlark Shorts" task that versions 1.3-1.5 could add to Windows
Task Scheduler. From 1.6 nothing is scheduled or published without the user approving each
Short, so the task is deleted wherever it is found."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable

TASK_NAME = "Shortlark Shorts"
Runner = Callable[..., subprocess.CompletedProcess]


def _schtasks(args: list[str], runner: Runner) -> subprocess.CompletedProcess | None:
    if sys.platform != "win32" and runner is subprocess.run:
        return None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return runner(["schtasks", *args], capture_output=True, text=True, creationflags=flags)


def old_task_exists(runner: Runner = subprocess.run) -> bool:
    result = _schtasks(["/Query", "/TN", TASK_NAME], runner)
    return result is not None and result.returncode == 0


def remove_old_task(runner: Runner = subprocess.run) -> bool:
    """Delete the old daily task. Returns True if one was removed."""
    if not old_task_exists(runner):
        return False
    result = _schtasks(["/Delete", "/TN", TASK_NAME, "/F"], runner)
    return result is not None and result.returncode == 0
