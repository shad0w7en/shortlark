from __future__ import annotations

from pathlib import Path

from stream_clipper.obs import ObsSnapshot
from stream_clipper.watcher import ReplayWatcher


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def make(tmp_path: Path, **kw):
    got: list[tuple[Path, ObsSnapshot | None]] = []
    snaps: list[float] = []
    clock = Clock()

    def snapshot() -> ObsSnapshot:
        snaps.append(clock.t)
        return ObsSnapshot(ok=True, scene=f"scene@{clock.t}")

    opts = {"stable_seconds": 2, "debounce_seconds": 5, "min_bytes": 10}
    opts.update(kw)
    w = ReplayWatcher(tmp_path, ["Replay *.mkv"], lambda p, s: got.append((p, s)), snapshot,
                      clock=clock, **opts)
    return w, got, snaps, clock


def write(p: Path, n: int) -> Path:
    p.write_bytes(b"x" * n)
    return p


def tick(w, clock, seconds: float = 1.0, times: int = 1) -> None:
    for _ in range(times):
        clock.t += seconds
        w.poll_once()


def test_existing_files_ignored(tmp_path):
    write(tmp_path / "Replay old.mkv", 100)
    w, got, _s, clock = make(tmp_path)
    w.prime()
    tick(w, clock, times=5)
    assert got == []


def test_new_file_handed_over_once_when_stable(tmp_path):
    w, got, snaps, clock = make(tmp_path)
    w.prime()
    write(tmp_path / "Replay a.mkv", 100)
    tick(w, clock)  # seen, snapshot taken now
    assert snaps == [1.0]
    tick(w, clock)  # size recorded
    assert got == []
    tick(w, clock, times=3)
    assert len(got) == 1
    path, snap = got[0]
    assert path.name == "Replay a.mkv"
    assert snap.scene == "scene@1.0"  # snapshot from when the file appeared
    tick(w, clock, times=5)
    assert len(got) == 1


def test_waits_while_file_grows(tmp_path):
    w, got, _s, clock = make(tmp_path)
    w.prime()
    f = write(tmp_path / "Replay a.mkv", 100)
    for size in (200, 300, 400, 500):
        tick(w, clock)
        write(f, size)
    assert got == []
    tick(w, clock, times=4)
    assert len(got) == 1


def test_double_press_skipped(tmp_path):
    w, got, _s, clock = make(tmp_path)
    w.prime()
    write(tmp_path / "Replay a.mkv", 100)
    tick(w, clock)
    write(tmp_path / "Replay b.mkv", 100)  # 1s later
    tick(w, clock, times=5)
    assert [p.name for p, _ in got] == ["Replay a.mkv"]
    assert w.stats.skipped_debounce == 1
    clock.t += 10
    write(tmp_path / "Replay c.mkv", 100)
    tick(w, clock, times=5)
    assert [p.name for p, _ in got] == ["Replay a.mkv", "Replay c.mkv"]


def test_tiny_file_skipped(tmp_path):
    w, got, _s, clock = make(tmp_path, min_bytes=1000)
    w.prime()
    write(tmp_path / "Replay a.mkv", 10)
    tick(w, clock, times=5)
    assert got == [] and w.stats.skipped_small == 1


def test_never_stable_times_out(tmp_path):
    w, got, _s, clock = make(tmp_path, max_wait_seconds=5)
    w.prime()
    f = write(tmp_path / "Replay a.mkv", 100)
    for i in range(10):
        tick(w, clock)
        write(f, 200 + i)
    assert got == [] and w.stats.skipped_timeout == 1


def test_other_files_and_part_files_ignored(tmp_path):
    w, got, _s, clock = make(tmp_path)
    w.prime()
    write(tmp_path / "Recording.mkv", 100)
    write(tmp_path / "Replay x.mkv.part", 100)
    tick(w, clock, times=5)
    assert got == []


def test_callback_error_does_not_stop_watcher(tmp_path):
    clock = Clock()
    calls = []

    def bad(p, s):
        calls.append(p)
        raise RuntimeError("boom")

    w = ReplayWatcher(tmp_path, ["Replay *.mkv"], bad, None, stable_seconds=0,
                      debounce_seconds=0, min_bytes=1, clock=clock)
    w.prime()
    write(tmp_path / "Replay a.mkv", 10)
    tick(w, clock, times=3)
    write(tmp_path / "Replay b.mkv", 10)
    tick(w, clock, times=3)
    assert len(calls) == 2


def test_thread_start_stop(tmp_path):
    import time

    got = []
    w = ReplayWatcher(tmp_path, ["Replay *.mkv"], lambda p, s: got.append(p), None,
                      stable_seconds=0.1, debounce_seconds=0, min_bytes=1, poll_seconds=0.05)
    w.start()
    try:
        write(tmp_path / "Replay t.mkv", 50)
        for _ in range(60):
            if got:
                break
            time.sleep(0.05)
    finally:
        w.stop()
    assert len(got) == 1


def test_remux_twin_is_ignored(tmp_path):
    w, got, _s, clock = make(tmp_path)
    w.prime()
    write(tmp_path / "Replay a.mkv", 100)
    tick(w, clock, times=4)
    w.patterns = ["Replay *.mkv", "Replay *.mp4"]
    write(tmp_path / "Replay a.mp4", 100)  # OBS auto-remux output
    tick(w, clock, times=4)
    assert [p.name for p, _ in got] == ["Replay a.mkv"]


def test_follows_twin_when_original_vanishes(tmp_path):
    w, got, _s, clock = make(tmp_path)
    w.patterns = ["Replay *.mkv", "Replay *.mp4"]
    w.prime()
    mkv = write(tmp_path / "Replay b.mkv", 100)
    tick(w, clock)
    write(tmp_path / "Replay b.mp4", 100)
    mkv.unlink()  # remux finished and removed the original before it was stable
    tick(w, clock, times=5)
    assert [p.name for p, _ in got] == ["Replay b.mp4"]
    assert got[0][1].scene == "scene@1.0"  # still the snapshot from the first sighting
