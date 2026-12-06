"""One Shorts scheduler run at a time across the app, the command line and the daily task.

Uses an OS file lock, which Windows and other systems release automatically if the process
ends or crashes, so a stale lock never blocks the next run.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

_sleep = time.sleep
TRIES = 3            # the window checks the lock for an instant; don't fail on that
TRY_GAP_SECONDS = 0.1


class AlreadyRunning(Exception):
    pass


@contextmanager
def single_instance(path: Path, wait: Callable[[float], None] | None = None,
                    tries: int = TRIES) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")  # noqa: SIM115 - held open for the lock's lifetime
    try:
        for attempt in range(tries):
            try:
                _lock(handle)
                break
            except OSError:
                if attempt + 1 < tries:
                    (wait or _sleep)(TRY_GAP_SECONDS)
        else:
            raise AlreadyRunning(
                "The Shorts scheduler is already running (in the app or the daily task). "
                "Nothing was changed. Wait for it to finish, then press Run now again. If "
                "YouTube's quota ran out, it ends on its own within about a minute."
            )
        try:
            yield
        finally:
            _unlock(handle)
    finally:
        handle.close()


def is_running(path: Path) -> bool:
    """Whether a run holds the lock right now. Checks for an instant only."""
    try:
        with single_instance(path, tries=1):
            return False
    except AlreadyRunning:
        return True


if sys.platform == "win32":
    import msvcrt

    def _lock(handle) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(handle) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
else:  # pragma: no cover - development on other systems
    import fcntl

    def _lock(handle) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(handle) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
