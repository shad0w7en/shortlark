"""The daily Shorts run started by Windows Task Scheduler, with no window.

Windowless programs (pythonw.exe, Shortlark.exe) have no console, so sys.stdout and
sys.stderr are None. Printed output goes nowhere; everything that matters is in the log.
"""

from __future__ import annotations

import os
import sys


def run_daily_shorts() -> int:
    if sys.stdout is None or sys.stderr is None:
        sink = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115 - lives for the run
        sys.stdout = sys.stdout or sink
        sys.stderr = sys.stderr or sink
    from stream_clipper import cli

    return cli.main(["schedule-shorts", "--apply"])


if __name__ == "__main__":
    raise SystemExit(run_daily_shorts())
