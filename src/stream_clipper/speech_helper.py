"""Speech recognition in its own program, for the installed app.

The installed Shortlark is three single-file .exe programs, which unpack themselves on every
start. Speech recognition needs about 265 MB of libraries, so it is a separate folder-style
program, speech\\ShortlarkSpeech.exe, started only while a Short is being made. The main
programs stay small and quick to start, a GPU crash cannot take the app down, and the memory
is given back after each Short. A copy run from source uses transcribe.Transcriber directly.

The two sides talk through two small JSON files: a request (model, device, language, CPU
threads, ffmpeg, replay, tracks) and a result (the transcript, or a plain-English problem).
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from stream_clipper.log import get_logger
from stream_clipper.transcribe import TranscribeError, Transcript

log = get_logger("speech")
HELPER_NAME = "ShortlarkSpeech.exe"
# The first Short downloads the speech model (about 1.6 GB) and, with an NVIDIA GPU, the GPU
# files (about 0.5 GB), so allow plenty of time.
TIMEOUT_SECONDS = 3 * 3600
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def helper_path() -> Path | None:
    """The helper beside the installed app; None when running from source."""
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).parent / "speech" / HELPER_NAME


class HelperTranscriber:
    """Same use as transcribe.Transcriber, but each replay is done by the helper program."""

    def __init__(self, helper: Path, model: str, device: str = "auto", language: str = "",
                 cpu_threads: int = 0, run: Callable[..., Any] = subprocess.run,
                 timeout: float = TIMEOUT_SECONDS):
        self.helper, self.model_name, self.device = helper, model, device
        self.language, self.cpu_threads = language, cpu_threads
        self.run, self.timeout = run, timeout

    def run_file(self, ffmpeg: Path, src: Path, tracks: list[int],
                 audio_streams: int) -> Transcript:
        if not self.helper.is_file():
            raise ImportError(f"{HELPER_NAME} is missing")   # shown as "not installed"
        with tempfile.TemporaryDirectory(prefix="shortlark-speech-") as tmp:
            request, result_file = Path(tmp) / "request.json", Path(tmp) / "result.json"
            request.write_text(json.dumps({
                "model": self.model_name, "device": self.device, "language": self.language,
                "cpu_threads": self.cpu_threads, "ffmpeg": str(ffmpeg), "src": str(src),
                "tracks": list(tracks), "audio_streams": audio_streams}), encoding="utf-8")
            log.info("step=transcribe source=speech-helper Starting %s for %s.", HELPER_NAME,
                     src.name)
            try:
                proc = self.run([str(self.helper), str(request), str(result_file)],
                                capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=self.timeout, creationflags=NO_WINDOW)
            except subprocess.TimeoutExpired:
                raise TranscribeError("Speech recognition took too long and was stopped. "
                                      "It will be tried again.") from None
            except OSError as exc:
                raise TranscribeError(f"Speech recognition could not start: {exc}") from None
            for line in (proc.stderr or "").splitlines()[-100:]:
                if line.strip():
                    log.info("step=transcribe source=speech-helper %s", line.strip())
            try:
                result = json.loads(result_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                result = {}
        if not isinstance(result, dict) or not result.get("ok") or \
                not isinstance(result.get("transcript"), dict):
            message = result.get("message") if isinstance(result, dict) else None
            raise TranscribeError(message or "Speech recognition stopped unexpectedly "
                                  f"(code {proc.returncode}). It will be tried again.")
        return Transcript.from_json(result["transcript"])

    def transcribe(self, samples: Any) -> Transcript:  # pragma: no cover - not used
        raise TranscribeError("The speech helper works on whole replays only.")


# ---------------------------------------------------------------- the helper program
def _gpus() -> int:
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count())
    except Exception:  # missing driver or library
        return 0


def smoke_test() -> int:
    """Release check: every speech library and the voice-detection model were packed."""
    try:
        import av  # noqa: F401
        import ctranslate2
        import faster_whisper
        import onnxruntime  # noqa: F401
        from faster_whisper.utils import get_assets_path

        vad = list(Path(get_assets_path()).glob("*.onnx"))
    except Exception as exc:
        print(f"Speech helper is incomplete: {exc}", file=sys.stderr)
        return 1
    if not vad:
        print("Speech helper is incomplete: the voice-detection model is missing.",
              file=sys.stderr)
        return 1
    print(f"ShortlarkSpeech ok: faster-whisper {faster_whisper.__version__}, "
          f"ctranslate2 {ctranslate2.__version__}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """ShortlarkSpeech.exe <request.json> <result.json>   (or --smoke-test)"""
    from stream_clipper import gpu_pack, transcribe
    from stream_clipper.log import setup_logging

    args = sys.argv[1:] if argv is None else argv
    if args == ["--smoke-test"]:
        return smoke_test()
    if len(args) != 2:
        print(f"Usage: {HELPER_NAME} <request.json> <result.json>. Shortlark starts this "
              "program itself; there is no need to run it.", file=sys.stderr)
        return 2
    setup_logging("INFO")   # to stderr; the app copies it into its own log
    result_file = Path(args[1])
    try:
        req = json.loads(Path(args[0]).read_text(encoding="utf-8"))
        if req["device"] != "cpu" and _gpus():
            gpu_pack.ensure()   # once; without it the CPU is used
        transcriber = transcribe.Transcriber(req["model"], req["device"], req["language"],
                                             int(req["cpu_threads"]))
        text = transcribe.transcribe_file(transcriber, Path(req["ffmpeg"]), Path(req["src"]),
                                          [int(t) for t in req["tracks"]],
                                          int(req["audio_streams"]))
        result, code = {"ok": True, "transcript": text.to_json()}, 0
    except Exception as exc:
        message = str(exc) if isinstance(exc, TranscribeError) else \
            f"Speech recognition failed: {exc}"
        log.error("step=transcribe source=speech-helper %s", message)
        result, code = {"ok": False, "message": message}, 1
    result_file.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return code
