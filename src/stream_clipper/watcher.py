"""Watch OBS's recording folder for new replay files.

- Files present at startup are ignored.
- The OBS snapshot is taken the moment a new file is first seen (not when it finishes
  writing), so switching scenes right after pressing the hotkey doesn't change the layout.
- A file is handed over only once its size has been stable for `stable_seconds`.
- A second replay that appears within `debounce_seconds` of the previous one is skipped
  (double-press), and tiny files are skipped as broken.

Polling (not filesystem events) is used on purpose: it is simple, works on network and
external drives, and OBS writes replays in one burst anyway.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from stream_clipper.log import get_logger
from stream_clipper.obs import ObsSnapshot

log = get_logger("watcher")


@dataclass
class _Pending:
    path: Path
    first_seen: float
    snapshot: ObsSnapshot | None
    last_size: int = -1
    stable_since: float = 0.0


@dataclass
class WatchStats:
    accepted: int = 0
    skipped_debounce: int = 0
    skipped_small: int = 0
    skipped_timeout: int = 0
    events: list[str] = field(default_factory=list)


class ReplayWatcher:
    def __init__(
        self,
        folder: Path,
        patterns: list[str],
        on_replay: Callable[[Path, ObsSnapshot | None], None],
        snapshot: Callable[[], ObsSnapshot] | None = None,
        *,
        stable_seconds: float = 2.0,
        debounce_seconds: float = 5.0,
        min_bytes: int = 256 * 1024,
        max_wait_seconds: float = 180.0,
        poll_seconds: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.folder = Path(folder)
        self.patterns = patterns
        self.on_replay = on_replay
        self.snapshot = snapshot
        self.stable_seconds = stable_seconds
        self.debounce_seconds = debounce_seconds
        self.min_bytes = min_bytes
        self.max_wait_seconds = max_wait_seconds
        self.poll_seconds = poll_seconds
        self.clock = clock
        self.stats = WatchStats()
        self._seen: set[str] = set()
        self._stems: set[str] = set()
        self._pending: dict[str, _Pending] = {}
        self._last_accepted_seen: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._primed = False

    # ---- core logic (testable without threads) -------------------------------
    def _list(self) -> list[Path]:
        if not self.folder.is_dir():
            return []
        out: dict[str, Path] = {}
        for pat in self.patterns:
            for p in self.folder.glob(pat):
                if p.is_file() and not p.name.endswith(".part"):
                    out[str(p)] = p
        return list(out.values())

    @staticmethod
    def _stem(p: Path) -> str:
        return p.stem.lower()

    def prime(self) -> int:
        """Remember what is already there so it is never processed."""
        files = self._list()
        self._seen.update(str(p) for p in files)
        self._stems.update(self._stem(p) for p in files)
        self._primed = True
        log.info("Watching %s (%d existing replay(s) ignored)", self.folder, len(files))
        return len(files)

    def poll_once(self) -> list[Path]:
        if not self._primed:
            self.prime()
            return []
        now = self.clock()
        handed: list[Path] = []
        for p in self._list():
            key = str(p)
            if key in self._seen:
                continue
            self._seen.add(key)
            if self._stem(p) in self._stems:
                # OBS "Automatically remux to mp4" writes a twin of the same replay
                log.info("Ignoring %s (same replay as a file already handled)", p.name)
                continue
            self._stems.add(self._stem(p))
            snap = None
            if self.snapshot is not None:
                try:
                    snap = self.snapshot()
                    log.info("New replay %s; OBS: %s", p.name, snap.describe())
                except Exception as exc:  # snapshot() should not raise, but be safe
                    log.warning("OBS snapshot failed: %s", exc)
            else:
                log.info("New replay %s", p.name)
            self._pending[key] = _Pending(p, now, snap)

        for key, pend in list(self._pending.items()):
            try:
                size = pend.path.stat().st_size
            except OSError:
                # vanished; if OBS remuxed it, follow the twin (same name, other extension)
                twin = self._twin(pend.path)
                if twin is None:
                    del self._pending[key]
                    continue
                log.info("%s was replaced by %s (remux); using that.", pend.path.name, twin.name)
                del self._pending[key]
                self._seen.add(str(twin))
                key = str(twin)
                self._pending[key] = pend = _Pending(twin, pend.first_seen, pend.snapshot)
                continue
            if now - pend.first_seen > self.max_wait_seconds:
                self._skip(key, "never finished writing", "timeout")
                continue
            if size != pend.last_size:
                pend.last_size, pend.stable_since = size, now
                continue
            if now - pend.stable_since < self.stable_seconds:
                continue
            if not self._readable(pend.path):
                continue
            del self._pending[key]
            if size < self.min_bytes:
                self._skip(key, f"too small ({size} bytes), probably broken", "small")
                continue
            if (self._last_accepted_seen is not None and self.debounce_seconds > 0
                    and pend.first_seen - self._last_accepted_seen < self.debounce_seconds):
                self._skip(key, "saved again within a few seconds (double-press)", "debounce")
                continue
            self._last_accepted_seen = pend.first_seen
            self.stats.accepted += 1
            handed.append(pend.path)
            try:
                self.on_replay(pend.path, pend.snapshot)
            except Exception as exc:
                log.error("Handling %s failed: %s", pend.path.name, exc)
        return handed

    def _skip(self, key: str, why: str, kind: str) -> None:
        self._pending.pop(key, None)
        name = Path(key).name
        log.warning("Skipping %s: %s", name, why)
        self.stats.events.append(f"{name}: {why}")
        if kind == "debounce":
            self.stats.skipped_debounce += 1
        elif kind == "small":
            self.stats.skipped_small += 1
        else:
            self.stats.skipped_timeout += 1

    def _twin(self, path: Path) -> Path | None:
        for p in self._list():
            if p != path and self._stem(p) == self._stem(path):
                return p
        return None

    @staticmethod
    def _readable(path: Path) -> bool:
        try:
            with open(path, "rb") as fh:
                fh.read(1)
            return True
        except OSError:
            return False

    # ---- thread ---------------------------------------------------------------
    def start(self) -> None:
        self.prime()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="replay-watcher", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as exc:
                log.error("Watcher error: %s", exc)
            self._stop.wait(self.poll_seconds)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
