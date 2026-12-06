"""Face finding for AI Shorts framing (YuNet decoding; the real model on a blank picture)."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from stream_clipper import faces

np = pytest.importorskip("numpy")


def outputs(hits: dict[int, list[tuple[int, float, tuple[float, float, float, float]]]]):
    """Fake YuNet outputs: per stride, (cell index, score, (dx, dy, log w, log h))."""
    out = {}
    for s in faces.STRIDES:
        n = (faces.SIZE // s) ** 2
        out[f"cls_{s}"] = np.zeros((1, n, 1), np.float32)
        out[f"obj_{s}"] = np.ones((1, n, 1), np.float32)
        out[f"bbox_{s}"] = np.zeros((1, n, 4), np.float32)
        for i, score, box in hits.get(s, []):
            out[f"cls_{s}"][0, i, 0] = score * score    # score = sqrt(cls * obj)
            out[f"bbox_{s}"][0, i] = box
    return out


def test_decode_places_a_face_like_opencv():
    # stride 16 has 40 cells a row: cell 81 is row 2, column 1
    found = faces.decode(outputs({16: [(81, 0.9, (0.5, 0.5, math.log(4), math.log(2)))]}))
    (x, y, w, h, score), = found
    assert (w, h) == pytest.approx((64, 32))
    assert (x + w / 2, y + h / 2) == pytest.approx(((1 + 0.5) * 16, (2 + 0.5) * 16))
    assert score == pytest.approx(0.9)


def test_decode_drops_weak_hits_and_overlaps():
    box = (0.0, 0.0, math.log(4), math.log(4))
    found = faces.decode(outputs({8: [(500, 0.95, box), (501, 0.9, box), (3000, 0.6, box)],
                                  32: [(10, 0.8, box)]}))
    assert [round(f[4], 2) for f in found] == [0.95, 0.8]   # 501 overlaps 500; 3000 too weak


def test_pictures_are_scaled_to_fit_and_padded():
    assert faces.fit(1920, 1080) == (640, 360)
    assert faces.fit(1080, 1920) == (360, 640)
    cmd = faces.frames_command(Path("ffmpeg"), Path("r.mkv"), 1920, 1080)
    assert "fps=2.0,scale=640:360,pad=640:640:0:0" in cmd and cmd[-1] == "-"


def test_track_round_trips_through_json():
    track = faces.FaceTrack(2.0, [[faces.Face(0.1, 0.2, 0.3, 0.4, 0.9)], []])
    back = faces.FaceTrack.from_json(track.to_json())
    assert back == track and back.at(1) == 0.5 and back.samples[0][0].cx == pytest.approx(0.25)


def test_the_bundled_model_loads_and_finds_nothing_in_a_blank_picture():
    pytest.importorskip("onnxruntime")
    assert faces.MODEL.is_file() and faces.MODEL.stat().st_size > 200_000
    finder = faces.FaceFinder()
    assert finder.find(np.full((640, 640, 3), 128, np.uint8)) == []


def test_find_faces_turns_pixels_into_fractions(monkeypatch):
    class Finder:
        def find(self, picture):
            assert picture.shape == (640, 640, 3)
            return [(64.0, 36.0, 128.0, 72.0, 0.9)]
    monkeypatch.setattr(faces, "_frames", lambda cmd: iter([bytes(640 * 640 * 3)] * 3))
    track = faces.find_faces(Path("ffmpeg"), Path("r.mkv"), 1920, 1080, Finder())
    assert len(track.samples) == 3
    f = track.samples[0][0]
    assert (f.x, f.y, f.w, f.h) == pytest.approx((0.1, 0.1, 0.2, 0.2))
