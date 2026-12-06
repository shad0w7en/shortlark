"""Local speech-to-text with word timestamps (faster-whisper). Audio never leaves the PC.

GPU: CTranslate2 (faster-whisper's engine) needs only NVIDIA's cuBLAS for CUDA 12
(cublas64_12.dll and cublasLt64_12.dll, checked Dec 2026 with ctranslate2 4.9.2; cuDNN is
not needed). Those DLLs are looked for in the app's GPU folder (gpu_dir), in a pip-installed
nvidia-cublas-cu12 package, then on PATH. Without them, or if the GPU fails, transcription
runs on the CPU.

Audio is decoded by FFmpeg (the chosen OBS tracks, mixed) and handed over as samples, so
faster-whisper's own decoder (PyAV) is never used.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from stream_clipper import paths
from stream_clipper.ffmpeg import CREATE_NO_WINDOW, FfmpegError, chosen_tracks
from stream_clipper.log import get_logger

log = get_logger("transcribe")

SAMPLE_RATE = 16000
CUBLAS_DLLS = ("cublas64_12.dll", "cublasLt64_12.dll")


class TranscribeError(Exception):
    pass


@dataclass(frozen=True)
class Word:
    start: float
    end: float
    text: str
    probability: float = 1.0


@dataclass
class Transcript:
    words: list[Word] = field(default_factory=list)
    language: str = ""
    device: str = ""
    model: str = ""
    seconds: float = 0.0  # how long transcription took

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def speech_seconds(self) -> float:
        return sum(max(0.0, w.end - w.start) for w in self.words)

    def to_json(self) -> dict[str, Any]:
        return {"language": self.language, "device": self.device, "model": self.model,
                "seconds": round(self.seconds, 2),
                "words": [[round(w.start, 3), round(w.end, 3), w.text, round(w.probability, 3)]
                          for w in self.words]}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Transcript:
        words = [Word(float(a), float(b), str(t), float(p)) for a, b, t, p in data.get("words", [])]
        return cls(words, str(data.get("language", "")), str(data.get("device", "")),
                   str(data.get("model", "")), float(data.get("seconds", 0.0)))


def available() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return True


# ---------------------------------------------------------------- GPU libraries
def gpu_dir() -> Path:
    """Where the app keeps the cuBLAS DLLs it downloads (outside the roaming profile)."""
    base = os.environ.get("LOCALAPPDATA")
    if paths.home_overridden() or not base:
        return paths.app_dir() / "gpu"
    return Path(base) / "Shortlark" / "gpu"


def cuda_dirs() -> list[Path]:
    """Folders holding cuBLAS, best first."""
    found = []
    candidates = [gpu_dir(), Path(sys.prefix) / "Lib" / "site-packages" / "nvidia" / "cublas" /
                  "bin"]
    for folder in candidates:
        if all((folder / dll).is_file() for dll in CUBLAS_DLLS):
            found.append(folder)
    return found


_path_prepared = False


def prepare_cuda() -> bool:
    """Put cuBLAS on PATH (CTranslate2 loads it by name). True if it was found."""
    global _path_prepared
    dirs = cuda_dirs()
    if dirs and not _path_prepared:
        os.environ["PATH"] = os.pathsep.join([*map(str, dirs), os.environ.get("PATH", "")])
        _path_prepared = True
    return bool(dirs)


def choose_device(preference: str) -> tuple[str, str]:
    """(device, compute_type). int8 weights keep VRAM low (about half of float16)."""
    if preference == "cpu":
        return "cpu", "int8"
    try:
        import ctranslate2

        gpus = ctranslate2.get_cuda_device_count()
    except Exception:  # missing driver or library
        gpus = 0
    if gpus and prepare_cuda():
        return "cuda", "int8_float16"
    if preference == "cuda":
        log.warning("step=transcribe source=gpu A GPU was asked for, but %s. Using the CPU.",
                    "no NVIDIA GPU was found" if not gpus else "its cuBLAS files are missing")
    return "cpu", "int8"


# ---------------------------------------------------------------- audio
def audio_command(ffmpeg: Path, src: Path, tracks: list[int], audio_streams: int,
                  start: float = 0.0, length: float = 0.0) -> list[str]:
    """FFmpeg command printing the chosen OBS tracks as 16 kHz mono float samples."""
    chosen = chosen_tracks(tracks, max(audio_streams, 1))
    cmd = [str(ffmpeg), "-hide_banner", "-nostdin", "-loglevel", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src)]
    if length > 0:
        cmd += ["-t", f"{length:.3f}"]
    if len(chosen) > 1:
        ins = "".join(f"[0:a:{t - 1}]" for t in chosen)
        cmd += ["-filter_complex", f"{ins}amix=inputs={len(chosen)}:normalize=0[a]",
                "-map", "[a]"]
    else:
        cmd += ["-map", f"0:a:{chosen[0] - 1}"]
    return [*cmd, "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"]


def read_samples(cmd: list[str], timeout: float = 600) -> bytes:
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout,
                              creationflags=CREATE_NO_WINDOW)
    except FileNotFoundError:
        raise FfmpegError(f"Could not run {cmd[0]}. Is FFmpeg installed?") from None
    except subprocess.TimeoutExpired:
        raise FfmpegError("FFmpeg took too long reading the audio and was stopped.") from None
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
        raise FfmpegError("FFmpeg could not read the audio: " + " ".join(tail))
    return proc.stdout


# ---------------------------------------------------------------- transcriber
ModelFactory = Callable[[str, str, str, int], Any]


def _whisper_model(name: str, device: str, compute_type: str, cpu_threads: int) -> Any:
    from faster_whisper import WhisperModel

    return WhisperModel(name, device=device, compute_type=compute_type,
                        cpu_threads=cpu_threads, download_root=str(paths.app_dir() / "models"))


def _gpu_failure(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(k in text for k in ("cublas", "cuda", "out of memory", "cudnn"))


class Transcriber:
    """Keeps the model loaded between Shorts. `cpu_threads` limits CPU use (live mode)."""

    def __init__(self, model: str, device: str = "auto", language: str = "",
                 cpu_threads: int = 0, model_factory: ModelFactory = _whisper_model,
                 clock: Callable[[], float] = time.monotonic):
        self.model_name, self.preference, self.language = model, device, language
        self.cpu_threads = cpu_threads
        self.model_factory = model_factory
        self.clock = clock
        self._model: Any = None
        self.device = ""

    def _load(self, device: str, compute_type: str) -> None:
        log.info("step=transcribe source=%s Loading speech model %s (%s).", device,
                 self.model_name, compute_type)
        self._model = self.model_factory(self.model_name, device, compute_type,
                                         self.cpu_threads)
        self.device = device

    def transcribe(self, samples: Any) -> Transcript:
        """`samples`: 16 kHz mono float32 (numpy array). Falls back to the CPU once if the
        GPU fails (missing library, out of memory)."""
        started = self.clock()
        if self._model is None:
            self._load(*choose_device(self.preference))
        try:
            words, language = self._run(samples)
        except Exception as exc:
            if self.device != "cuda" or not _gpu_failure(exc):
                raise TranscribeError(f"Speech recognition failed: {exc}") from None
            log.warning("step=transcribe source=cuda The GPU could not transcribe (%s); "
                        "using the CPU instead.", exc)
            self._load("cpu", "int8")
            try:
                words, language = self._run(samples)
            except Exception as exc2:
                raise TranscribeError(f"Speech recognition failed: {exc2}") from None
        return Transcript(words, language, self.device, self.model_name,
                          self.clock() - started)

    def _run(self, samples: Any) -> tuple[list[Word], str]:
        segments, info = self._model.transcribe(
            samples, language=self.language or None, word_timestamps=True, vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500}, beam_size=5,
            condition_on_previous_text=False)
        words = []
        for seg in segments:  # a generator: the work happens while iterating
            for w in seg.words or []:
                text = w.word.strip()
                if text and w.end >= w.start:
                    words.append(Word(float(w.start), float(w.end), text,
                                      float(getattr(w, "probability", 1.0))))
        return words, str(getattr(info, "language", "") or "")


def transcribe_file(transcriber: Transcriber, ffmpeg: Path, src: Path, tracks: list[int],
                    audio_streams: int) -> Transcript:
    """Transcribe the chosen tracks of a whole replay. No audio track = no words."""
    if audio_streams == 0:
        return Transcript(model=transcriber.model_name)
    import numpy as np

    raw = read_samples(audio_command(ffmpeg, src, tracks, audio_streams))
    samples = np.frombuffer(raw, dtype=np.float32)
    if samples.size < SAMPLE_RATE // 2:
        return Transcript(model=transcriber.model_name)
    return transcriber.transcribe(samples)
