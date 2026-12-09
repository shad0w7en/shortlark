"""Render an AI Short in one pass from the original replay.

Cuts and joins the kept parts, lays them out (gameplay over facecam, or a single crop),
burns in word-by-word highlighted captions and the hook text, and encodes once.

Captions come in three looks (CAPTION_LOOKS: bold, clean, boxed). Zoom punch-ins ease the
gameplay from 1.0 to about 1.15 and back at the plan's moments, on top of any moving crop.

Captions never cover the facecam: in the stacked layout they sit at the bottom of the
gameplay panel, just above the cam. The hook sits at the top of the frame.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from stream_clipper.config import ClipConfig
from stream_clipper.ffmpeg import (
    CREATE_NO_WINDOW,
    FfmpegError,
    ProbeInfo,
    audio_args,
    encoder_args,
    finish_filter,
    layout_graph,
    run,
    video_filter,
)
from stream_clipper.layout import LayoutPlan
from stream_clipper.transcribe import Word

BELOW_NORMAL_PRIORITY = 0x00004000 if os.name == "nt" else 0
MAX_WORDS_PER_LINE = 4
MAX_CHARS_PER_LINE = 24
LINE_GAP = 0.6           # a pause this long starts a new caption line
HOOK_SECONDS = 2.5
HIGHLIGHT = "&H0000E5FF&"  # ASS colours are &HBBGGRR: warm yellow
Span = tuple[float, float]


@dataclass(frozen=True)
class CaptionLook:
    bold: bool
    border_style: int      # 1: outline and shadow, 3: a box behind the text
    outline: int           # outline width, or the box padding with border_style 3
    shadow: int
    back: str              # shadow or box colour (&HAABBGGRR, AA 00 = solid)
    highlight: str         # the word being spoken
    size: float = 1.0      # times the normal caption size


CAPTION_LOOKS = {
    "bold": CaptionLook(True, 1, 6, 2, "&H80000000", HIGHLIGHT),
    "clean": CaptionLook(False, 1, 3, 1, "&HA0000000", "&H0080E0FF&", 0.92),
    "boxed": CaptionLook(True, 3, 14, 0, "&H50000000", HIGHLIGHT, 0.9),
}


# ------------------------------------------------------------------ timeline
def to_output_time(t: float, segments: list[Span]) -> float | None:
    """Where replay time `t` lands in the Short, or None if it was cut."""
    done = 0.0
    for a, b in segments:
        if a <= t < b:
            return done + t - a
        done += b - a
    return None


def retime(words: list[Word], segments: list[Span]) -> list[Word]:
    """Words moved onto the Short's timeline; words that were cut are dropped."""
    out = []
    for w in words:
        start = to_output_time(w.start, segments)
        if start is None:
            continue
        seg_end = next(b for a, b in segments if a <= w.start < b)
        end = start + min(w.end, seg_end) - w.start
        out.append(Word(start, max(end, start + 0.05), w.text, w.probability))
    return out


# ------------------------------------------------------------------ captions (ASS)
def caption_lines(words: list[Word]) -> list[list[Word]]:
    lines: list[list[Word]] = []
    for w in words:
        line = lines[-1] if lines else None
        if (line and len(line) < MAX_WORDS_PER_LINE and w.start - line[-1].end < LINE_GAP
                and len(" ".join(x.text for x in line)) + 1 + len(w.text) <= MAX_CHARS_PER_LINE):
            line.append(w)
        else:
            lines.append([w])
    return lines


def _ass_time(t: float) -> str:
    cs = max(0, round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def ass_text(text: str) -> str:
    """Plain text that ASS will not read as styling commands."""
    return text.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ")


@dataclass(frozen=True)
class Placement:
    caption_margin: int  # pixels from the bottom edge to the caption baseline
    hook_margin: int     # pixels from the top edge


def placement(plan: LayoutPlan) -> Placement:
    h = plan.output_h
    if plan.kind == "stacked":  # just above the facecam panel, inside the gameplay
        return Placement(plan.bottom_h + 40, round(h * 0.06))
    return Placement(round(h * 0.24), round(h * 0.10))  # above YouTube's bottom buttons


# Bold capitals in Arial are at most about 0.7 of the font size wide; the subtitle header
# turns automatic wrapping off (WrapStyle 2), so the hook is split into lines here.
HOOK_CHAR_WIDTH = 0.7
HOOK_SIDE_MARGIN = 60
HOOK_BOX = 18


def caption_size(plan: LayoutPlan) -> int:
    return round(plan.output_w * 0.075)


def hook_chars_per_line(plan: LayoutPlan) -> int:
    usable = plan.output_w - 2 * (HOOK_SIDE_MARGIN + HOOK_BOX)
    return max(8, int(usable / (round(caption_size(plan) * 1.1) * HOOK_CHAR_WIDTH)))


def hook_lines(hook: str, per_line: int) -> list[str]:
    """Whole words per line, each line at most `per_line` characters (a longer word alone)."""
    lines: list[str] = []
    for word in hook.split():
        if lines and len(lines[-1]) + 1 + len(word) <= per_line:
            lines[-1] += " " + word
        else:
            lines.append(word)
    return lines


def ass_document(words: list[Word], hook: str, plan: LayoutPlan, duration: float,
                 hook_seconds: float = HOOK_SECONDS,
                 layout_at: Callable[[float], LayoutPlan] | None = None,
                 caption_style: str = "bold") -> str:
    """Captions and hook. With `layout_at` (the layout changes during the Short), each
    caption sits where the layout on screen at that moment leaves room. `caption_style`
    picks a look from CAPTION_LOOKS (an unknown name gets bold)."""
    w, h = plan.output_w, plan.output_h
    where = placement(plan)
    size = caption_size(plan)
    look = CAPTION_LOOKS.get(caption_style, CAPTION_LOOKS["bold"])
    head = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Caption,Arial,{round(size * look.size)},&H00FFFFFF,&H00FFFFFF,&H00000000,"
        f"{look.back},{-1 if look.bold else 0},0,0,0,100,100,0,0,{look.border_style},"
        f"{look.outline},{look.shadow},2,40,40,{where.caption_margin},1",
        f"Style: Hook,Arial,{round(size * 1.1)},&H00FFFFFF,&H00FFFFFF,&H00000000,&HA0000000,"
        f"-1,0,0,0,100,100,0,0,3,{HOOK_BOX},0,8,{HOOK_SIDE_MARGIN},{HOOK_SIDE_MARGIN},"
        f"{where.hook_margin},1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    events = []
    if hook:
        events.append(f"Dialogue: 1,{_ass_time(0)},{_ass_time(min(hook_seconds, duration))},"
                      "Hook,,0,0,0,,"
                      + r"\N".join(hook_lines(ass_text(hook), hook_chars_per_line(plan))))
    for line in caption_lines(words):
        for i, word in enumerate(line):
            end = line[i + 1].start if i + 1 < len(line) else word.end
            parts = [(f"{{\\c{look.highlight}}}{ass_text(x.text)}{{\\c&H00FFFFFF&}}" if x is word
                      else ass_text(x.text)) for x in line]
            margin = placement(layout_at(word.start)).caption_margin if layout_at else 0
            events.append(f"Dialogue: 0,{_ass_time(word.start)},{_ass_time(max(end, word.end))},"
                          f"Caption,,0,0,{margin},,{' '.join(parts)}")
    return "\n".join([*head, *events, ""])


# ------------------------------------------------------------------ FFmpeg
def build_command(ffmpeg: Path, src: Path, dst_part: Path, plan: LayoutPlan, cfg: ClipConfig,
                  info: ProbeInfo, segments: list[Span], ass_name: str | None,
                  layouts: list[LayoutPlan] | None = None,
                  zooms: list[Span] | None = None) -> list[str]:
    """One FFmpeg run. With `layouts` (one per segment) each piece is laid out on its own
    before the pieces are joined, so the layout can change when the cam moves. `zooms`
    are punch-ins in the Short's time."""
    zooms = zooms or []
    fps = cfg.fps if cfg.fps > 0 else info.fps
    offset = segments[0][0]  # seek near the first kept part; times are then relative to it
    parts: list[str] = []
    afilters, amap = audio_args(cfg, info.audio_streams)
    has_audio = amap is not None
    n = len(segments)
    if has_audio:
        parts += afilters
        source = amap if amap.startswith("[") else f"[{amap}]"
        parts.append(f"{source}asplit={n}" + "".join(f"[as{i}]" for i in range(n)))
    parts.append("[0:v]split=" + str(n) + "".join(f"[vs{i}]" for i in range(n)))
    joined = ""
    done = 0.0
    for i, (a, b) in enumerate(segments):
        here = piece_zooms(zooms, done, done + b - a)
        done += b - a
        a, b = a - offset, b - offset
        parts.append(f"[vs{i}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{i}]")
        if layouts is not None:
            parts.append(layout_graph(layouts[i], f"v{i}", tag=f"p{i}", zooms=here, fps=fps)
                         + f"[l{i}]")
            joined += f"[l{i}]"
        else:
            joined += f"[v{i}]"
        if has_audio:
            parts.append(f"[as{i}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[a{i}]")
            joined += f"[a{i}]"
    parts.append(f"{joined}concat=n={n}:v=1:a={1 if has_audio else 0}[vc]"
                 + ("[ac]" if has_audio else ""))
    if layouts is not None:
        parts.append("[vc]null" + finish_filter(cfg, ass_name))
    else:
        parts.append(video_filter(plan, cfg, source="vc", ass=ass_name,
                                  zooms=tuple(zooms), fps=fps))
    cmd = [str(ffmpeg), "-hide_banner", "-nostdin", "-y", "-loglevel", "error"]
    if offset > 0:
        cmd += ["-ss", f"{offset:.3f}"]
    cmd += ["-i", str(src), "-filter_complex", ";".join(parts), "-map", "[v]"]
    if has_audio:
        cmd += ["-map", "[ac]", "-c:a", "aac", "-b:a", cfg.audio_bitrate, "-ar", "48000"]
    else:
        cmd += ["-an"]
    cmd += encoder_args(cfg)
    return [*cmd, "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-f", "mp4", str(dst_part)]


def piece_zooms(zooms: list[Span], start: float, end: float) -> tuple[Span, ...]:
    """The punch-ins (Short time) that fall in one piece, in the piece's own time."""
    return tuple((round(max(a, start) - start, 3), round(min(b, end) - start, 3))
                 for a, b in zooms if min(b, end) - max(a, start) >= 0.3)


def output_zooms(zooms: list[Span], segments: list[Span]) -> list[Span]:
    """Punch-ins moved from replay time onto the Short's timeline; a punch-in stops where
    its part of the replay ends, and one that was cut is dropped."""
    out = []
    for a, b in zooms:
        start = to_output_time(a, segments)
        if start is None:
            continue
        seg_end = next(e for s, e in segments if s <= a < e)
        end = start + min(b, seg_end) - a
        if end - start >= 0.3:
            out.append((round(start, 3), round(end, 3)))
    return out


def _layout_at(segments: list[Span], layouts: list[LayoutPlan]
               ) -> Callable[[float], LayoutPlan]:
    """The layout on screen at a time in the Short."""
    starts, done = [], 0.0
    for (a, b), layout in zip(segments, layouts, strict=True):
        starts.append((done, layout))
        done += b - a

    def at(t: float) -> LayoutPlan:
        return next((lay for start, lay in reversed(starts) if start <= t + 1e-6),
                    starts[0][1])
    return at


def render(ffmpeg: Path, src: Path, dst: Path, plan: LayoutPlan, cfg: ClipConfig,
           info: ProbeInfo, segments: list[Span], words: list[Word], hook: str,
           workdir: Path, low_priority: bool = False,
           layouts: list[LayoutPlan] | None = None, zooms: list[Span] | None = None,
           caption_style: str = "bold") -> Path:
    """Write the Short to `dst` (through a .part file and a rename, so a half-written file
    is never mistaken for a finished one)."""
    if not segments:
        raise FfmpegError("Nothing to render: the edit plan kept no part of the replay.")
    total = sum(b - a for a, b in segments)
    ass_name = None
    shown = retime(words, segments)
    if shown or hook:
        ass_name = "short.ass"
        (workdir / ass_name).write_text(
            ass_document(shown, hook, plan, total,
                         layout_at=_layout_at(segments, layouts) if layouts else None,
                         caption_style=caption_style),
            encoding="utf-8")
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.name + ".part")
    cmd = build_command(ffmpeg, src.resolve(), part.resolve(), plan, cfg, info, segments,
                        ass_name, layouts, output_zooms(zooms or [], segments))
    flags = CREATE_NO_WINDOW | (BELOW_NORMAL_PRIORITY if low_priority else 0)
    try:
        run(cmd, cwd=workdir, timeout=max(600.0, info.duration * 10), creationflags=flags)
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
