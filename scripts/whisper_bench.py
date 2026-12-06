"""Compare speech models on your own replays (development tool; nothing leaves the PC).

    python scripts/whisper_bench.py "D:/test-replays/Replay 1.mkv" ... --tracks 2 \
        --models large-v3-turbo large-v3 small --out bench-out

For each model and replay it reports transcription time (the first replay of each model
includes loading it), speed versus real time, peak GPU memory, how much of the text is
Devanagari (captions need Roman letters) and timestamp problems. It writes one
word-per-line .srt per replay and model: play the replay with it in VLC to judge timing by
eye. A model can also be a folder with a converted
(CTranslate2) model, e.g. a Hinglish fine-tune.
"""

from __future__ import annotations

import argparse
import itertools
import json
import re
import subprocess
import threading
import time
from pathlib import Path

from stream_clipper.ffmpeg import find_ffmpeg, find_ffprobe, probe
from stream_clipper.transcribe import Transcriber, transcribe_file

DEVANAGARI = re.compile(r"[\u0900-\u097F]")


class VramPeak:
    """Polls nvidia-smi twice a second; peak MiB in use above the starting level."""

    def __init__(self) -> None:
        self.start = self.peak = self._used()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._poll, daemon=True)

    @staticmethod
    def _used() -> int:
        try:
            out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used",
                                  "--format=csv,noheader,nounits"], capture_output=True,
                                 text=True, timeout=10).stdout
            return int(out.split()[0])
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            return 0

    def _poll(self) -> None:
        while not self._stop.wait(0.5):
            self.peak = max(self.peak, self._used())

    def __enter__(self) -> VramPeak:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()

    @property
    def extra(self) -> int:
        return max(0, self.peak - self.start)


def _ts(t: float) -> str:
    ms = round(t * 1000)
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def write_srt(words, path: Path) -> None:
    lines = []
    for i, w in enumerate(words, 1):
        lines += [str(i), f"{_ts(w.start)} --> {_ts(max(w.end, w.start + 0.05))}", w.text, ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def timing_problems(words) -> dict[str, int]:
    return {
        "zero_length": sum(1 for w in words if w.end - w.start < 0.02),
        "too_long": sum(1 for w in words if w.end - w.start > 2.0),
        "out_of_order": sum(1 for a, b in itertools.pairwise(words)
                            if b.start < a.start),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("replays", nargs="+", type=Path)
    ap.add_argument("--models", nargs="+", default=["large-v3-turbo", "large-v3", "small"])
    ap.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    ap.add_argument("--language", default="")
    ap.add_argument("--tracks", nargs="*", type=int, default=[1],
                    help="OBS tracks with your voice (default 1; none = all)")
    ap.add_argument("--out", type=Path, default=Path("bench-out"))
    args = ap.parse_args()

    ffmpeg = find_ffmpeg()
    ffprobe = find_ffprobe(ffmpeg) if ffmpeg else None
    if not ffmpeg or not ffprobe:
        raise SystemExit("FFmpeg and ffprobe are needed.")
    args.out.mkdir(parents=True, exist_ok=True)
    results = []
    for model in args.models:
        t = Transcriber(model, args.device, args.language)
        for replay in args.replays:
            info = probe(ffprobe, replay)
            with VramPeak() as vram:
                started = time.monotonic()
                out = transcribe_file(t, ffmpeg, replay, args.tracks, info.audio_streams)
                took = time.monotonic() - started
            text = out.text
            row = {
                "model": model, "replay": replay.name, "device": out.device,
                "language": out.language, "audio_s": round(info.duration, 1),
                "seconds": round(took, 1), "x_realtime": round(info.duration / took, 1)
                if took else None, "vram_extra_mib": vram.extra, "words": len(out.words),
                "devanagari_share": round(len(DEVANAGARI.findall(text)) / max(1, len(text)), 3),
                **timing_problems(out.words), "sample": text[:160],
            }
            results.append(row)
            stem = f"{replay.stem}.{Path(model).name}"
            write_srt(out.words, args.out / f"{stem}.srt")
            (args.out / f"{stem}.json").write_text(json.dumps(out.to_json(), ensure_ascii=False,
                                                              indent=1), encoding="utf-8")
            print(json.dumps(row, ensure_ascii=False))
    (args.out / "summary.json").write_text(json.dumps(results, ensure_ascii=False, indent=1),
                                           encoding="utf-8")
    print(f"Wrote {args.out / 'summary.json'} and one .srt per replay and model.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
