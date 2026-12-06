"""Optional burned-in captions using faster-whisper (pip install "stream-clipper[captions]").

Runs locally on the CPU (or GPU if CUDA is set up). First use downloads the model
(~460 MB for "small"). If anything is missing, clipping continues without captions.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from stream_clipper.ffmpeg import chosen_tracks, run
from stream_clipper.log import get_logger

log = get_logger("captions")

MAX_WORDS_PER_LINE = 6


@dataclass
class Segment:
    start: float
    end: float
    text: str


def available() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return True


def _ts(seconds: float) -> str:
    ms = max(0, round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def split_long(segments: list[Segment], max_words: int = MAX_WORDS_PER_LINE) -> list[Segment]:
    """Short lines read better on a phone: split segments into chunks of a few words,
    sharing the time evenly."""
    out: list[Segment] = []
    for seg in segments:
        words = seg.text.split()
        if len(words) <= max_words:
            if words:
                out.append(Segment(seg.start, seg.end, " ".join(words)))
            continue
        chunks = [words[i:i + max_words] for i in range(0, len(words), max_words)]
        step = (seg.end - seg.start) / len(chunks)
        for i, ch in enumerate(chunks):
            out.append(Segment(seg.start + i * step, seg.start + (i + 1) * step, " ".join(ch)))
    return out


def write_srt(segments: list[Segment], path: Path) -> Path:
    lines: list[str] = []
    for i, seg in enumerate(segments, 1):
        lines += [str(i), f"{_ts(seg.start)} --> {_ts(seg.end)}", seg.text.strip(), ""]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def audio_command(ffmpeg: Path, src: Path, start: float, length: float, tracks: list[int],
                  audio_streams: int, wav: Path) -> list[str]:
    """FFmpeg command writing the chosen OBS audio tracks (clip.audio_tracks, mixed if
    several) as 16 kHz mono WAV for speech recognition."""
    chosen = chosen_tracks(tracks, max(audio_streams, 1))
    cmd = [str(ffmpeg), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
           "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{length:.3f}"]
    if len(chosen) > 1:
        ins = "".join(f"[0:a:{t - 1}]" for t in chosen)
        cmd += ["-filter_complex", f"{ins}amix=inputs={len(chosen)}:normalize=0[a]",
                "-map", "[a]"]
    else:
        cmd += ["-map", f"0:a:{chosen[0] - 1}"]
    return [*cmd, "-ac", "1", "-ar", "16000", str(wav)]


def transcribe(ffmpeg: Path, src: Path, start: float, length: float, workdir: Path,
               model_name: str = "small", language: str = "", tracks: list[int] | None = None,
               audio_streams: int = 1) -> list[Segment]:
    from faster_whisper import WhisperModel

    wav = workdir / "captions_audio.wav"
    run(audio_command(ffmpeg, src, start, length, [1] if tracks is None else tracks,
                      audio_streams, wav), timeout=600)
    model = WhisperModel(model_name, device="auto", compute_type="int8")
    segs, _info = model.transcribe(str(wav), language=language or None, vad_filter=True)
    result = [Segment(s.start, s.end, s.text) for s in segs]
    try:
        wav.unlink()
    except OSError:
        pass
    return result


def make_captions(ffmpeg: Path, src: Path, start: float, length: float, workdir: Path,
                  model_name: str, language: str, tracks: list[int] | None = None,
                  audio_streams: int = 1) -> Path | None:
    if not available():
        log.warning("Captions are on but faster-whisper is not installed: "
                    'pip install "stream-clipper[captions]". Continuing without captions.')
        return None
    try:
        segments = transcribe(ffmpeg, src, start, length, workdir, model_name, language,
                              tracks=tracks, audio_streams=audio_streams)
    except Exception as exc:
        log.warning("Captions failed (%s). Continuing without captions.", exc)
        return None
    if not segments:
        return None
    return write_srt(split_long(segments), workdir / "captions.srt")
