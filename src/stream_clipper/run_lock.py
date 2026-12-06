"""One Shorts scheduler run at a time across the app, the command line and the daily task.

Uses an OS file lock, which Windows and other systems release automatically if the process
ends or crashes, so a stale lock never blocks the next run.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class AlreadyRunning(Exception):
    pass


@contextmanager
def single_instance(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")  # noqa: SIM115 - held open for the lock's lifetime
    try:
        try:
            _lock(handle)
        except OSError:
            raise AlreadyRunning(
                "The Shorts scheduler is already running (in the app or the daily task). "
                "Nothing was changed. Wait for it to finish, then press Run now again. If "
                "YouTube's quota ran out, it ends on its own within about a minute."
            ) from None
        try:
            yield
        finally:
            _unlock(handle)
    finally:
        handle.close()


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
