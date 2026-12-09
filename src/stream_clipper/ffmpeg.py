"""FFmpeg helpers: locate binaries, probe files, build and run the encode."""

from __future__ import annotations

import itertools
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from stream_clipper.config import ClipConfig
from stream_clipper.layout import LayoutPlan

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


class FfmpegError(Exception):
    pass


def _winget_dirs() -> list[Path]:
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return []
    base = Path(local) / "Microsoft" / "WinGet"
    dirs = [base / "Links"]
    pkgs = base / "Packages"
    if pkgs.is_dir():
        for d in pkgs.glob("Gyan.FFmpeg*"):
            dirs.extend(p.parent for p in d.glob("*/bin/ffmpeg.exe"))
    return dirs


def find_ffmpeg(configured: str = "") -> Path | None:
    if configured:
        p = Path(configured)
        if p.is_dir():
            p = p / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
        return p if p.is_file() else None
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        bundled = Path(bundle_dir) / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
        if bundled.is_file():
            return bundled
    found = shutil.which("ffmpeg")
    if found:
        return Path(found)
    for d in _winget_dirs():
        exe = d / "ffmpeg.exe"
        if exe.is_file():
            return exe
    return None


def find_ffprobe(ffmpeg: Path) -> Path | None:
    name = "ffprobe.exe" if ffmpeg.suffix.lower() == ".exe" else "ffprobe"
    sibling = ffmpeg.with_name(name)
    if sibling.is_file():
        return sibling
    found = shutil.which("ffprobe")
    return Path(found) if found else None


def run(cmd: list[str], cwd: Path | None = None, timeout: float | None = None,
        creationflags: int = CREATE_NO_WINDOW) -> str:
    try:
        proc = subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, creationflags=creationflags,
        )
    except FileNotFoundError:
        raise FfmpegError(f"Could not run {cmd[0]}. Is FFmpeg installed?") from None
    except subprocess.TimeoutExpired:
        raise FfmpegError(f"{Path(cmd[0]).name} took too long and was stopped.") from None
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or "").strip().splitlines()[-6:])
        raise FfmpegError(f"{Path(cmd[0]).name} failed (exit {proc.returncode}):\n{tail}")
    return proc.stdout


def run_bytes(cmd: list[str], timeout: float = 600) -> bytes:
    """Run FFmpeg and return what it writes to stdout (raw samples)."""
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


@dataclass
class ProbeInfo:
    duration: float
    width: int
    height: int
    audio_streams: int
    fps: float


def probe(ffprobe: Path, path: Path) -> ProbeInfo:
    out = run([str(ffprobe), "-v", "error", "-print_format", "json", "-show_format",
               "-show_streams", str(path)], timeout=60)
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        raise FfmpegError(f"ffprobe returned nothing useful for {path.name}") from None
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise FfmpegError(f"{path.name} has no video stream (corrupt or not a recording)")
    dur = data.get("format", {}).get("duration") or video.get("duration") or 0
    rate = video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1"
    try:
        num, den = rate.split("/")
        fps = float(num) / float(den) if float(den) else 0.0
    except (ValueError, ZeroDivisionError):
        fps = 0.0
    return ProbeInfo(
        duration=float(dur),
        width=int(video.get("width", 0)),
        height=int(video.get("height", 0)),
        audio_streams=sum(1 for s in streams if s.get("codec_type") == "audio"),
        fps=fps,
    )


def has_encoder(ffmpeg: Path, encoder: str) -> bool:
    try:
        out = run([str(ffmpeg), "-hide_banner", "-encoders"], timeout=30)
    except FfmpegError:
        return False
    return any(line.split()[1:2] == [encoder] for line in out.splitlines() if line.strip())


def version(ffmpeg: Path) -> str:
    out = run([str(ffmpeg), "-hide_banner", "-version"], timeout=30)
    return out.splitlines()[0] if out else "unknown"


def clip_window(duration: float, cfg: ClipConfig) -> tuple[float, float]:
    """(start, length) in seconds: the last N seconds, never more than max_seconds."""
    want = duration if cfg.length_seconds <= 0 else min(cfg.length_seconds, duration)
    want = min(want, cfg.max_seconds)
    return max(0.0, duration - want), want


def pan_expression(points: tuple[tuple[float, int], ...]) -> str:
    """FFmpeg expression for a crop edge that glides between points (time in seconds, x in
    pixels) with an eased start and stop (smoothstep), holding still before the first,
    after the last and between two equal points. Commas are escaped for use inside a
    filter graph."""
    expr = str(points[-1][1])
    for (ta, xa), (tb, xb) in reversed(list(itertools.pairwise(points))):
        if xa == xb:
            expr = f"if(lt(t,{tb:.3f}),{xa},{expr})"
            continue
        span = max(tb - ta, 1e-3)
        u = f"((t-{ta:.3f})/{span:.3f})"
        expr = f"if(lt(t,{tb:.3f}),{xa}+({xb - xa})*{u}*{u}*(3-2*{u}),{expr})"
    t0, x0 = points[0]
    return f"if(lt(t,{t0:.3f}),{x0},{expr})".replace(",", r"\,")


ZOOM_AMOUNT = 0.15    # a punch-in goes from 1.0 to 1.15
ZOOM_RAMP = 0.25      # seconds to ease in and out of a punch-in


def zoom_expression(spans: tuple[tuple[float, float], ...], amount: float = ZOOM_AMOUNT,
                    ramp: float = ZOOM_RAMP) -> str:
    """zoompan zoom factor over the input time `it`: 1 outside the spans, easing up to
    1 + amount at the start of each span and back down at its end. Commas escaped."""
    terms = []
    for a, b in spans:
        r = max(min(ramp, (b - a) / 2), 0.01)
        u = f"min(clip((it-{a:.3f})/{r:.3f},0,1),clip(({b:.3f}-it)/{r:.3f},0,1))"
        terms.append(f"{u}*{u}*(3-2*{u})")
    return f"1+{amount}*({'+'.join(terms)})".replace(",", r"\,")


def zoom_filter(spans: tuple[tuple[float, float], ...], w: int, h: int, fps: float) -> str:
    """A smooth punch-in on a w x h picture during each span (picture time), or "" for no
    spans. The fps filter first keeps zoompan at one frame out per frame in."""
    if not spans:
        return ""
    rate = f"{fps:.3f}".rstrip("0").rstrip(".") if fps > 0 else "30"
    return (f",fps={rate},zoompan=z={zoom_expression(spans)}:"
            f"x=iw/2-(iw/zoom/2):y=ih/2-(ih/zoom/2):d=1:s={w}x{h}:fps={rate}")


def layout_graph(plan: LayoutPlan, source: str = "0:v", tag: str = "",
                 zooms: tuple[tuple[float, float], ...] = (), fps: float = 0.0) -> str:
    """The layout part of the filter graph: [source] in, the laid-out picture out (no output
    label, so the caller adds what follows). `tag` keeps inner labels unique when several
    layouts share one graph. `zooms` (picture time) punch in on the gameplay: the top
    panel of a stacked layout (the cam stays as it is), otherwise the whole picture, on
    top of any moving crop."""
    split = ""
    top_in = bottom_in = f"[{source}]"
    if source != "0:v":  # a filter output can only be used once
        split = f"[{source}]split=2[{tag}gsrc][{tag}csrc];"
        top_in, bottom_in = f"[{tag}gsrc]", f"[{tag}csrc]"
    if plan.kind == "stacked":
        assert plan.gameplay and plan.facecam
        return split + (
            f"{top_in}{plan.gameplay.as_crop()},scale={plan.output_w}:{plan.top_h}:flags=lanczos,"
            f"setsar=1{zoom_filter(zooms, plan.output_w, plan.top_h, fps)}[{tag}top];"
            f"{bottom_in}{plan.facecam.as_crop()},scale={plan.output_w}:{plan.bottom_h}:flags=lanczos,"
            f"setsar=1[{tag}bot];"
            f"[{tag}top][{tag}bot]vstack=inputs=2"
        )
    if plan.kind == "single":
        assert plan.single
        crop = plan.single.as_crop()
        if plan.pan:
            s = plan.single
            crop = f"crop={s.w}:{s.h}:{pan_expression(plan.pan)}:{s.y}"
        return (f"[{source}]{crop},scale={plan.output_w}:{plan.output_h}:"
                "flags=lanczos,setsar=1" + zoom_filter(zooms, plan.output_w, plan.output_h, fps))
    if plan.kind == "blur":
        background_h = round(270 * plan.output_h / plan.output_w)
        return (
            f"[{source}]split=2[{tag}bgsrc][{tag}fgsrc];"
            f"[{tag}bgsrc]scale=270:{background_h}:force_original_aspect_ratio=increase,"
            f"crop=270:{background_h},boxblur=10:2,"
            f"scale={plan.output_w}:{plan.output_h},setsar=1[{tag}bg];"
            f"[{tag}fgsrc]scale={plan.output_w}:{plan.output_h}:force_original_aspect_ratio=decrease,"
            f"setsar=1[{tag}fg];"
            f"[{tag}bg][{tag}fg]overlay=(W-w)/2:(H-h)/2"
            + zoom_filter(zooms, plan.output_w, plan.output_h, fps)
        )
    raise ValueError(plan.kind)  # pragma: no cover


def video_filter(plan: LayoutPlan, cfg: ClipConfig, subtitles: str | None = None,
                 source: str = "0:v", ass: str | None = None,
                 zooms: tuple[tuple[float, float], ...] = (), fps: float = 0.0) -> str:
    """The layout filter graph ending in [v]. `source` is the picture to lay out (the
    replay, or a cut-and-joined stream); `ass` burns in an ASS subtitle file."""
    graph = layout_graph(plan, source, zooms=zooms, fps=fps)
    if subtitles:
        style = ("FontName=Arial,FontSize=13,Bold=1,PrimaryColour=&H00FFFFFF,"
                 "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=0,"
                 "Alignment=2,MarginV=70")
        graph += f",subtitles=filename={subtitles}:force_style='{style}'"
    return graph + finish_filter(cfg, ass)


def finish_filter(cfg: ClipConfig, ass: str | None = None) -> str:
    """Burned-in ASS subtitles, frame rate and pixel format, ending in [v]."""
    fps = f",fps={cfg.fps}" if cfg.fps > 0 else ""
    return (f",ass=filename={ass}" if ass else "") + f"{fps},format=yuv420p[v]"


def chosen_tracks(tracks: list[int], audio_streams: int) -> list[int]:
    """OBS track numbers (from 1) to use that exist in the file. An empty setting means
    every track; if none of the chosen tracks exist, track 1."""
    if audio_streams == 0:
        return []
    chosen = [t for t in (tracks or range(1, audio_streams + 1)) if t <= audio_streams]
    return chosen or [1]


def track_map_args(tracks: list[int], audio_streams: int) -> list[str]:
    """FFmpeg arguments selecting the chosen OBS tracks of input 0, mixed into one if
    several (for analysis and speech recognition; at least track 1)."""
    chosen = chosen_tracks(tracks, max(audio_streams, 1))
    if len(chosen) == 1:
        return ["-map", f"0:a:{chosen[0] - 1}"]
    ins = "".join(f"[0:a:{t - 1}]" for t in chosen)
    return ["-filter_complex", f"{ins}amix=inputs={len(chosen)}:normalize=0[a]", "-map", "[a]"]


def audio_args(cfg: ClipConfig, audio_streams: int) -> tuple[list[str], str | None]:
    """Returns (extra filter_complex parts, map label/spec) for the chosen audio tracks."""
    tracks = chosen_tracks(cfg.audio_tracks, audio_streams)
    if not tracks:
        return [], None
    if len(tracks) == 1:
        return [], f"0:a:{tracks[0] - 1}"
    ins = "".join(f"[0:a:{t - 1}]" for t in tracks)
    return [f"{ins}amix=inputs={len(tracks)}:normalize=0:duration=longest[a]"], "[a]"


def encoder_args(cfg: ClipConfig) -> list[str]:
    if cfg.encoder == "libx264":
        return ["-c:v", "libx264", "-preset", cfg.preset, "-crf", str(cfg.crf),
                "-profile:v", "high"]
    if cfg.encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", str(cfg.crf),
                "-b:v", "0"]
    return ["-c:v", cfg.encoder]


def build_command(
    ffmpeg: Path, src: Path, dst_part: Path, plan: LayoutPlan, cfg: ClipConfig,
    info: ProbeInfo, subtitles: str | None = None,
) -> list[str]:
    start, length = clip_window(info.duration, cfg)
    vf = video_filter(plan, cfg, subtitles)
    afilters, amap = audio_args(cfg, info.audio_streams)
    cmd = [str(ffmpeg), "-hide_banner", "-nostdin", "-y", "-loglevel", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src), "-t", f"{length:.3f}"]
    cmd += ["-filter_complex", ";".join([vf, *afilters]), "-map", "[v]"]
    if amap:
        cmd += ["-map", amap, "-c:a", "aac", "-b:a", cfg.audio_bitrate, "-ar", "48000"]
    else:
        cmd += ["-an"]
    cmd += encoder_args(cfg)
    cmd += ["-pix_fmt", "yuv420p", "-movflags", "+faststart", "-f", "mp4", str(dst_part)]
    return cmd


def encode(
    ffmpeg: Path, src: Path, dst: Path, plan: LayoutPlan, cfg: ClipConfig, info: ProbeInfo,
    subtitles_file: Path | None = None,
) -> Path:
    """Encode to dst via a .part file and an atomic rename."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.name + ".part")
    cwd = None
    subs = None
    if subtitles_file is not None:
        # the subtitles filter needs escaping for Windows paths; run inside its folder
        cwd = subtitles_file.parent
        subs = subtitles_file.name
    cmd = build_command(ffmpeg, src.resolve(), part.resolve(), plan, cfg, info, subs)
    try:
        run(cmd, cwd=cwd, timeout=max(600.0, info.duration * 10))
        if not part.is_file() or part.stat().st_size == 0:
            raise FfmpegError("FFmpeg finished but wrote no output")
        os.replace(part, dst)
    finally:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass
    return dst
