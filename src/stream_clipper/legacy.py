"""Clean up what versions 1.3-1.5 left behind, once, when 1.6 or later starts.

* The daily Windows task that scheduled Shorts without asking: removed.
* shorts-scheduler.sqlite3, which held video IDs, captions and titles read from YouTube:
  deleted, so no YouTube data is kept from that feature.
* The yt-dlp copy downloaded by "Check for update": deleted. Shortlark no longer reads
  anything from YouTube pages.
Safe to repeat; never raises.
"""

from __future__ import annotations

import shutil
import subprocess

from stream_clipper import automation, paths
from stream_clipper.log import get_logger

log = get_logger("legacy")
OLD_FILES = ("shorts-scheduler.sqlite3", "shorts-scheduler.sqlite3-wal",
             "shorts-scheduler.sqlite3-shm", "shorts-scheduler.lock")
OLD_FOLDERS = ("yt-dlp",)


def clean_up(runner: automation.Runner = subprocess.run) -> list[str]:
    """Returns what was removed, for the log and tests."""
    removed: list[str] = []
    try:
        if automation.remove_old_task(runner):
            removed.append("daily task")
    except Exception as exc:
        log.warning("step=cleanup Could not remove the old daily task: %s", exc)
    home = paths.app_dir()
    for name in OLD_FILES:
        try:
            (home / name).unlink()
            removed.append(name)
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.warning("step=cleanup Could not delete %s: %s", name, exc)
    for name in OLD_FOLDERS:
        folder = home / name
        if folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
            if not folder.exists():
                removed.append(name)
    if removed:
        log.info("step=cleanup Removed what older versions left: %s.", ", ".join(removed))
    return removed
