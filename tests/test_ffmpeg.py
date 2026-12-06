"""Real FFmpeg runs on generated 1920x1080 replays."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from conftest import make_replay, needs_ffmpeg
from stream_clipper import paths
from stream_clipper.captions import Segment, split_long, write_srt
from stream_clipper.clipper import ClipError, Clipper, output_name
from stream_clipper.config import ClipConfig, Config
from stream_clipper.ffmpeg import (
    audio_args,
    build_command,
    clip_window,
    encode,
    find_ffmpeg,
    find_ffprobe,
    has_encoder,
    probe,
)
from stream_clipper.layout import plan_layout
from stream_clipper.obs import ObsSnapshot, take_snapshot
from stream_clipper.queue_db import UploadQueue

pytestmark = [needs_ffmpeg, pytest.mark.ffmpeg]


def tools():
    ff = find_ffmpeg()
    return ff, find_ffprobe(ff)


def test_find_bundled_ffmpeg_and_ffprobe(monkeypatch, tmp_path):
    suffix = ".exe" if sys.platform == "win32" else ""
    ffmpeg = tmp_path / f"ffmpeg{suffix}"
    ffprobe = tmp_path / f"ffprobe{suffix}"
    ffmpeg.touch()
    ffprobe.touch()
    monkeypatch.setattr("stream_clipper.ffmpeg.sys._MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr("stream_clipper.ffmpeg.shutil.which", lambda _name: None)
    monkeypatch.setattr("stream_clipper.ffmpeg._winget_dirs", lambda: [])

    assert find_ffmpeg() == ffmpeg
    assert find_ffprobe(ffmpeg) == ffprobe


def test_clip_window():
    assert clip_window(30, ClipConfig()) == (0, 30)
    assert clip_window(30, ClipConfig(length_seconds=10)) == (20, 10)
    assert clip_window(300, ClipConfig()) == (120, 180)  # Shorts cap
    assert clip_window(5, ClipConfig(length_seconds=10)) == (0, 5)


def test_audio_selection():
    assert audio_args(ClipConfig(), 2) == ([], "0:a:0")
    assert audio_args(ClipConfig(audio_tracks=[2]), 2) == ([], "0:a:1")
    parts, label = audio_args(ClipConfig(audio_tracks=[]), 3)
    assert label == "[a]" and "amix=inputs=3" in parts[0]
    assert audio_args(ClipConfig(audio_tracks=[5]), 2) == ([], "0:a:0")  # missing -> track 1
    assert audio_args(ClipConfig(), 0) == ([], None)


def test_encoder_present():
    ff, _ = tools()
    assert has_encoder(ff, "libx264")
    assert not has_encoder(ff, "definitely_not_an_encoder")


def _check_output(fp: Path, out: Path, duration: float):
    info = probe(fp, out)
    assert (info.width, info.height) == (1080, 1920)
    assert abs(info.duration - duration) < 0.3
    return info


@pytest.mark.parametrize("scene,kind", [("Gameplay", "stacked"), ("Talking", "single"),
                                        ("Mirrored", "stacked"), ("Offcanvas", "stacked")])
def test_encode_layouts(tmp_path, replay_file, fake_obs, scene, kind):
    ff, fp = tools()
    info = probe(fp, replay_file)
    snap = take_snapshot(lambda: fake_obs(scene), "Dslr")
    plan = plan_layout(snap, info.width, info.height, ClipConfig())
    assert plan.kind == kind
    out = encode(ff, replay_file, tmp_path / "out.mp4", plan, ClipConfig(), info)
    o = _check_output(fp, out, 4.0)
    assert o.audio_streams == 1
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.parametrize(("aspect_ratio", "dimensions"),
                         [("9:16", (1080, 1920)), ("1:1", (1080, 1080))])
def test_encode_blur_and_mixed_audio(tmp_path, replay_file, aspect_ratio, dimensions):
    ff, fp = tools()
    info = probe(fp, replay_file)
    cfg = ClipConfig(layout="blur", aspect_ratio=aspect_ratio, audio_tracks=[], length_seconds=2)
    out = encode(ff, replay_file, tmp_path / "blur.mp4", plan_layout(None, 1920, 1080, cfg),
                 cfg, info)
    encoded = probe(fp, out)
    assert (encoded.width, encoded.height) == dimensions
    assert encoded.audio_streams == 1
    assert abs(encoded.duration - 2.0) < 0.3


def test_encode_square_output_preserves_audio(tmp_path, replay_file, fake_obs):
    ff, fp = tools()
    info = probe(fp, replay_file)
    cfg = ClipConfig(aspect_ratio="1:1", gameplay_ratio=0.55)
    snap = take_snapshot(lambda: fake_obs("Gameplay"), "Dslr")
    plan = plan_layout(snap, info.width, info.height, cfg)
    out = encode(ff, replay_file, tmp_path / "square.mp4", plan, cfg, info)
    encoded = probe(fp, out)
    assert (encoded.width, encoded.height) == (1080, 1080)
    assert encoded.audio_streams == 1


def test_scaled_recording(tmp_path, fake_obs):
    ff, fp = tools()
    src = make_replay(tmp_path / "Replay small.mkv", seconds=2, size="1280x720", tracks=0)
    info = probe(fp, src)
    snap = take_snapshot(lambda: fake_obs("Gameplay"), "Dslr")
    plan = plan_layout(snap, info.width, info.height, ClipConfig())
    out = encode(ff, src, tmp_path / "s.mp4", plan, ClipConfig(), info)
    o = _check_output(fp, out, 2.0)
    assert o.audio_streams == 0


def test_failed_encode_leaves_no_part_file(tmp_path, replay_file):
    ff, fp = tools()
    info = probe(fp, replay_file)
    plan = plan_layout(None, 1920, 1080, ClipConfig())
    out_dir = tmp_path / "out"
    with pytest.raises(Exception):  # noqa: B017
        encode(ff, replay_file, out_dir / "x.mp4", plan, ClipConfig(encoder="nope_enc"), info)
    assert not list(out_dir.iterdir())


def test_build_command_shape(replay_file):
    ff, fp = tools()
    info = probe(fp, replay_file)
    plan = plan_layout(None, 1920, 1080, ClipConfig())
    cmd = build_command(ff, replay_file, Path("o.mp4.part"), plan,
                        ClipConfig(length_seconds=1), info)
    assert float(cmd[cmd.index("-ss") + 1]) == pytest.approx(info.duration - 1)
    assert cmd[cmd.index("-t") + 1] == "1.000"
    assert "-preset" in cmd and cmd[cmd.index("-preset") + 1] == "veryfast"
    assert cmd[cmd.index("-f") + 1] == "mp4" and cmd[-1] == "o.mp4.part"


def test_captions_burned_in(tmp_path, replay_file):
    ff, fp = tools()
    srt = write_srt(split_long([Segment(0.0, 2.0, "one two three four five six seven eight")]),
                    tmp_path / "captions.srt")
    assert srt.read_text().count("-->") == 2
    info = probe(fp, replay_file)
    plan = plan_layout(None, 1920, 1080, ClipConfig())
    out = encode(ff, replay_file, tmp_path / "c.mp4", plan, ClipConfig(), info, srt)
    _check_output(fp, out, 4.0)


# ---- the whole Clipper ---------------------------------------------------------
def test_clipper_end_to_end_queues_upload(tmp_path, replay_file, fake_obs):
    src = tmp_path / replay_file.name
    shutil.copy(replay_file, src)
    cfg = Config()
    cfg.clip.delete_source_after_clip = True
    q = UploadQueue(paths.queue_db())
    snap = take_snapshot(lambda: fake_obs("Gameplay"), "Dslr")
    res = Clipper(cfg, q).process(src, snap, tmp_path / "Shorts")
    assert res.output.name == "Short 2026-11-30 22-15-03.mp4"
    assert res.plan.kind == "stacked"
    job = q.get(res.job_id)
    assert job.title.startswith("Gameplay | ") and job.privacy == "unlisted"
    assert not src.exists()  # source deleted after clipping
    # same name again gets a numbered file
    shutil.copy(replay_file, src)
    res2 = Clipper(cfg, None).process(src, snap, tmp_path / "Shorts", upload=False)
    assert res2.output.name == "Short 2026-11-30 22-15-03 (2).mp4" and res2.job_id is None


def test_clipper_rejects_corrupt_file(tmp_path):
    bad = tmp_path / "Replay bad.mkv"
    bad.write_bytes(b"\x1a\x45\xdf\xa3" + b"garbage" * 1000)
    with pytest.raises(ClipError) as ei:
        Clipper(Config()).process(bad, ObsSnapshot(ok=False, error="x"), tmp_path)
    assert "corrupt" in str(ei.value)


def test_output_name():
    from datetime import datetime

    assert output_name(Path("Replay 2026-11-30 22-15-03.mkv"), datetime(2026, 1, 1)) == \
        "Short 2026-11-30 22-15-03.mp4"
    assert output_name(Path("Replay.mkv"), datetime(2026, 1, 2, 3, 4, 5)) == \
        "Short 2026-01-02 03-04-05.mp4"


def test_layout_can_take_a_joined_stream_and_an_ass_file():
    from stream_clipper.ffmpeg import video_filter
    from stream_clipper.geometry import IntBox
    from stream_clipper.layout import LayoutPlan

    stacked = LayoutPlan("stacked", "t", 1152, 768, IntBox(0, 0, 640, 682), IntBox(0, 0, 320, 228))
    graph = video_filter(stacked, ClipConfig(), source="vc", ass="c.ass")
    assert graph.startswith("[vc]split=2[gsrc][csrc];[gsrc]crop=") and "[csrc]crop=" in graph
    assert "[0:v]" not in graph and graph.endswith(",ass=filename=c.ass,format=yuv420p[v]")
    default = video_filter(stacked, ClipConfig())
    assert default.startswith("[0:v]crop=") and "split" not in default
