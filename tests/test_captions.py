"""Burned-in captions (the optional clip.captions setting)."""

from __future__ import annotations

from pathlib import Path

from stream_clipper import captions


def _cmd(tracks: list[int], streams: int) -> list[str]:
    return captions.audio_command(Path("ffmpeg"), Path("r.mkv"), 1.0, 5.0, tracks, streams,
                                  Path("a.wav"))


def test_caption_audio_uses_the_chosen_obs_track():
    cmd = _cmd([2], 2)
    assert cmd[cmd.index("-map") + 1] == "0:a:1"


def test_caption_audio_mixes_several_chosen_tracks():
    cmd = _cmd([1, 2], 3)
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert graph.startswith("[0:a:0][0:a:1]amix=inputs=2")
    assert cmd[cmd.index("-map") + 1] == "[a]"


def test_caption_audio_mixes_every_track_when_none_chosen():
    cmd = _cmd([], 2)
    assert "[0:a:0][0:a:1]amix=inputs=2" in cmd[cmd.index("-filter_complex") + 1]


def test_caption_audio_keeps_v1_3_default():
    cmd = _cmd([1], 2)
    assert cmd[cmd.index("-map") + 1] == "0:a:0" and "-filter_complex" not in cmd
    assert cmd[-1] == "a.wav" and "-ar" in cmd and "16000" in cmd


def test_make_captions_passes_tracks_through(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(captions, "available", lambda: True)

    def fake_transcribe(ffmpeg, src, start, length, workdir, model, language, tracks=None,
                        audio_streams=1):
        seen.update(tracks=tracks, streams=audio_streams)
        return [captions.Segment(0, 1, "hello there")]

    monkeypatch.setattr(captions, "transcribe", fake_transcribe)
    out = captions.make_captions(Path("ffmpeg"), Path("r.mkv"), 0, 5, tmp_path, "small", "",
                                 tracks=[2], audio_streams=2)
    assert out is not None and out.read_text(encoding="utf-8").count("hello there") == 1
    assert seen == {"tracks": [2], "streams": 2}
