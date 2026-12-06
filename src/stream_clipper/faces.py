"""Find faces in a replay, so AI Shorts know where the streamer's cam is and can frame it.

Model: YuNet, face_detection_yunet_2023mar.onnx (227 KB, MIT licence, see
data/models/YUNET-LICENSE.txt) from OpenCV's model zoo (github.com/opencv/opencv_zoo,
models/face_detection_yunet, checked Dec 2026), run on the CPU with onnxruntime. Input:
1x3x640x640, BGR, 0-255. Outputs per stride 8/16/32: cls, obj, bbox and kps. Decoding
follows OpenCV's FaceDetectorYN: score = sqrt(cls * obj), centre = (grid cell + offset) *
stride, size = exp(w, h) * stride. Frames are scaled to fit 640 pixels and padded at the
bottom and right, so positions are fractions of the picture.

Needs numpy and onnxruntime (the speech recognition libraries); imported lazily.
"""

from __future__ import annotations

import math
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stream_clipper.log import get_logger

log = get_logger("faces")
MODEL = Path(__file__).parent / "data" / "models" / "face_detection_yunet_2023mar.onnx"
SIZE = 640
STRIDES = (8, 16, 32)
MIN_SCORE = 0.75   # real faces score about 0.85-0.95; smoke and textures about 0.6
NMS_IOU = 0.3
SAMPLE_FPS = 2.0
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class Face:
    """A face, as fractions of the picture's width and height."""
    x: float
    y: float
    w: float
    h: float
    score: float

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


@dataclass
class FaceTrack:
    """Faces found in samples taken `fps` times a second from the start of the replay."""
    fps: float
    samples: list[list[Face]]

    def at(self, i: int) -> float:
        return i / self.fps

    def to_json(self) -> dict[str, Any]:
        return {"fps": self.fps, "samples": [[[round(f.x, 4), round(f.y, 4), round(f.w, 4),
                                                round(f.h, 4), round(f.score, 3)] for f in s]
                                              for s in self.samples]}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> FaceTrack:
        return cls(float(data["fps"]), [[Face(*map(float, f)) for f in s]
                                        for s in data.get("samples", [])])


def fit(width: int, height: int) -> tuple[int, int]:
    """The picture's size once scaled to fit SIZE (even numbers, for FFmpeg)."""
    if width >= height:
        return SIZE, max(2, round(SIZE * height / width / 2) * 2)
    return max(2, round(SIZE * width / height / 2) * 2), SIZE


def _iou(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def decode(outputs: dict[str, Any], min_score: float = MIN_SCORE) -> list[tuple[float, ...]]:
    """(x, y, w, h, score) boxes in 640x640 input pixels, best first, overlaps removed."""
    import numpy as np

    found = []
    for s in STRIDES:
        cols = SIZE // s
        cls = np.clip(outputs[f"cls_{s}"][0, :, 0], 0, 1)
        obj = np.clip(outputs[f"obj_{s}"][0, :, 0], 0, 1)
        score = np.sqrt(cls * obj)
        for i in np.nonzero(score >= min_score)[0]:
            b = outputs[f"bbox_{s}"][0, i]
            cx, cy = (i % cols + float(b[0])) * s, (i // cols + float(b[1])) * s
            w, h = math.exp(float(b[2])) * s, math.exp(float(b[3])) * s
            found.append((cx - w / 2, cy - h / 2, w, h, float(score[i])))
    found.sort(key=lambda f: -f[4])
    kept: list[tuple[float, ...]] = []
    for f in found:
        if all(_iou(f, k) < NMS_IOU for k in kept):
            kept.append(f)
    return kept


class FaceFinder:
    """Loads the model once; `find` takes one 640x640 BGR picture."""

    def __init__(self, model: Path = MODEL, threads: int = 2):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = threads   # small model: leave the CPU for the game
        self.session = ort.InferenceSession(str(model), options,
                                            providers=["CPUExecutionProvider"])
        self.names = [o.name for o in self.session.get_outputs()]

    def find(self, picture: Any) -> list[tuple[float, ...]]:
        import numpy as np

        batch = picture.transpose(2, 0, 1)[None].astype(np.float32)
        return decode(dict(zip(self.names, self.session.run(None, {"input": batch}),
                               strict=True)))


def frames_command(ffmpeg: Path, src: Path, width: int, height: int,
                   fps: float = SAMPLE_FPS) -> list[str]:
    fw, fh = fit(width, height)
    return [str(ffmpeg), "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(src),
            "-an", "-vf", f"fps={fps},scale={fw}:{fh},pad={SIZE}:{SIZE}:0:0",
            "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]


def _frames(cmd: list[str]) -> Iterator[bytes]:
    size = SIZE * SIZE * 3
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=NO_WINDOW)
    assert proc.stdout is not None
    try:
        while len(chunk := proc.stdout.read(size)) == size:
            yield chunk
    finally:
        proc.stdout.close()
        proc.kill()
        proc.wait()


def find_faces(ffmpeg: Path, src: Path, width: int, height: int,
               finder: FaceFinder | None = None, fps: float = SAMPLE_FPS) -> FaceTrack:
    """Faces in the whole replay, sampled `fps` times a second."""
    import numpy as np

    finder = finder or FaceFinder()
    fw, fh = fit(width, height)
    samples = []
    for raw in _frames(frames_command(ffmpeg, src, width, height, fps)):
        picture = np.frombuffer(raw, np.uint8).reshape(SIZE, SIZE, 3)
        samples.append([Face(x / fw, y / fh, w / fw, h / fh, score)
                        for x, y, w, h, score in finder.find(picture)])
    log.info("step=faces source=yunet %s: %d samples, %d with a face.", src.name,
             len(samples), sum(1 for s in samples if s))
    return FaceTrack(fps, samples)
