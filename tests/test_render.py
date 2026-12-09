"""One-pass render: cuts, layout, captions off the facecam, hook text."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from conftest import make_replay, needs_ffmpeg
from stream_clipper import render
from stream_clipper.config import ClipConfig
from stream_clipper.ffmpeg import find_ffprobe, probe
from stream_clipper.geometry import IntBox
from stream_clipper.layout import LayoutPlan
from stream_clipper.transcribe import Word

STACKED = LayoutPlan("stacked", "cam", 1152, 768, IntBox(454, 0, 1012, 1080),
                     IntBox(1300, 700, 600, 426))
SINGLE = LayoutPlan("single", "centre crop", single=IntBox(656, 0, 608, 1080))


def test_output_time_skips_cut_parts():
    segs = [(2.0, 5.0), (8.0, 10.0)]
    assert render.to_output_time(2.0, segs) == 0.0
    assert render.to_output_time(4.0, segs) == 2.0
    assert render.to_output_time(6.0, segs) is None
    assert render.to_output_time(9.0, segs) == 4.0
    assert render.to_output_time(10.0, segs) is None


def test_retime_drops_cut_words_and_clips_at_cuts():
    words = [Word(1.0, 1.5, "gone"), Word(4.5, 6.0, "edge"), Word(8.5, 9.0, "ok")]
    out = render.retime(words, [(2.0, 5.0), (8.0, 10.0)])
    assert [(w.text, w.start, w.end) for w in out] == [("edge", 2.5, 3.0), ("ok", 3.5, 4.0)]


def test_caption_lines_break_on_pauses_and_length():
    words = [Word(i * 0.3, i * 0.3 + 0.25, t) for i, t in enumerate(
        ["bhai", "ye", "dekho", "kya", "hua"])] + [Word(5, 5.2, "GG")]
    lines = render.caption_lines(words)
    assert [[w.text for w in line] for line in lines] == [["bhai", "ye", "dekho", "kya"],
                                                          ["hua"], ["GG"]]


def test_captions_sit_above_the_facecam_panel():
    where = render.placement(STACKED)
    assert where.caption_margin == STACKED.bottom_h + 40      # baseline above the cam panel
    doc = render.ass_document([Word(0.5, 0.8, "hi")], "", STACKED, 10)
    style = next(line for line in doc.splitlines() if line.startswith("Style: Caption"))
    assert style.endswith(f",2,40,40,{STACKED.bottom_h + 40},1")  # bottom-centre, margin


def test_each_word_is_highlighted_in_turn():
    doc = render.ass_document([Word(0, 0.4, "Bhai"), Word(0.5, 0.9, "kya")], "", STACKED, 5)
    events = [line for line in doc.splitlines() if line.startswith("Dialogue: 0")]
    assert len(events) == 2
    assert f"{{\\c{render.HIGHLIGHT}}}Bhai" in events[0] and events[0].endswith(" kya")
    assert events[0].split(",")[1:3] == ["0:00:00.00", "0:00:00.50"]
    assert f"{{\\c{render.HIGHLIGHT}}}kya" in events[1]


def test_hook_shows_first_and_text_cannot_style_itself():
    doc = render.ass_document([Word(0, 1, "{\\fs200}big")], "Ye {dekho}\\N", SINGLE, 1.5)
    hook = next(line for line in doc.splitlines() if line.startswith("Dialogue: 1"))
    assert hook.split(",")[1:3] == ["0:00:00.00", "0:00:01.50"]
    assert hook.endswith("Ye (dekho)/N")
    assert "{\\fs200}" not in doc and "(/fs200)big" in doc


def test_a_long_hook_is_split_into_lines_that_fit_the_screen():
    """'APNA HI NADE BHOOL GAYA' ran off both sides of a real Short: WrapStyle 2 never wraps."""
    doc = render.ass_document([], "APNA HI NADE BHOOL GAYA", SINGLE, 5)
    hook = next(line for line in doc.splitlines() if line.startswith("Dialogue: 1"))
    lines = hook.split(",,", 1)[1].split(",", 4)[-1].split("\\N")
    assert lines == ["APNA HI NADE", "BHOOL GAYA"]
    assert all(len(x) <= render.hook_chars_per_line(SINGLE) for x in lines)
    longest = "W" * 40                               # one long word still shows, on its own
    assert render.hook_lines(f"OK {longest}", 14) == ["OK", longest]


def test_command_cuts_joins_and_lays_out_once(tmp_path):
    from stream_clipper.ffmpeg import ProbeInfo

    info = ProbeInfo(60.0, 1920, 1080, 2, 60)
    cmd = render.build_command(tmp_path / "ffmpeg", tmp_path / "r.mkv", tmp_path / "o.part",
                               STACKED, ClipConfig(), info, [(10.0, 20.0), (25.0, 30.0)],
                               "short.ass")
    assert cmd[cmd.index("-ss") + 1] == "10.000"
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "[vs0]trim=start=0.000:end=10.000" in graph
    assert "[vs1]trim=start=15.000:end=20.000" in graph
    assert "[0:a:0]asplit=2[as0][as1]" in graph
    assert "[v0][a0][v1][a1]concat=n=2:v=1:a=1[vc][ac]" in graph
    assert "[vc]split=2[gsrc][csrc]" in graph and "ass=filename=short.ass" in graph
    assert cmd.count("-i") == 1 and "[ac]" in cmd


@needs_ffmpeg
@pytest.mark.parametrize("plan", [STACKED, SINGLE], ids=["stacked", "single"])
def test_real_render_has_the_right_length_and_size(tmp_path, plan):
    ffmpeg = shutil.which("ffmpeg")
    src = make_replay(tmp_path / "Replay.mkv", seconds=8)
    info = probe(find_ffprobe(Path(ffmpeg)), src)
    dst = tmp_path / "out" / "Short.mp4"
    words = [Word(1.2, 1.6, "Bhai"), Word(1.7, 2.0, "dekho"), Word(6.5, 7.0, "GG")]
    render.render(ffmpeg, src, dst, plan, ClipConfig(preset="ultrafast"), info,
                  [(1.0, 3.0), (6.0, 8.0)], words, "Clutch!", tmp_path)
    out = probe(find_ffprobe(Path(ffmpeg)), dst)
    assert (out.width, out.height) == (1080, 1920)
    assert out.duration == pytest.approx(4.0, abs=0.15) and out.audio_streams == 1
    assert not dst.with_name(dst.name + ".part").exists()
    assert (tmp_path / "short.ass").is_file()


@needs_ffmpeg
def test_render_without_audio_or_captions(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    src = make_replay(tmp_path / "Replay.mkv", seconds=4, tracks=0)
    info = probe(find_ffprobe(Path(ffmpeg)), src)
    dst = tmp_path / "Short.mp4"
    render.render(ffmpeg, src, dst, SINGLE, ClipConfig(preset="ultrafast"), info,
                  [(0.0, 4.0)], [], "", tmp_path)
    out = probe(find_ffprobe(Path(ffmpeg)), dst)
    assert out.audio_streams == 0 and out.duration == pytest.approx(4.0, abs=0.15)
    assert not (tmp_path / "short.ass").exists()


def test_each_piece_can_have_its_own_layout(tmp_path):
    """The cam moved (scene switch): lay out each piece, then join them."""
    from stream_clipper.ffmpeg import ProbeInfo

    info = ProbeInfo(60.0, 1920, 1080, 2, 60)
    cmd = render.build_command(tmp_path / "ffmpeg", tmp_path / "r.mkv", tmp_path / "o.part",
                               STACKED, ClipConfig(), info, [(10.0, 20.0), (20.0, 30.0)],
                               "short.ass", layouts=[STACKED, SINGLE])
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert "[v0]split=2[p0gsrc][p0csrc]" in graph and "vstack=inputs=2[l0]" in graph
    assert "[v1]crop=608:1080:656:0" in graph and "setsar=1[l1]" in graph
    assert "[l0][a0][l1][a1]concat=n=2:v=1:a=1[vc][ac]" in graph
    assert graph.endswith("[vc]null,ass=filename=short.ass,format=yuv420p[v]")
    assert graph.count("[v]") == 1


def test_captions_move_with_the_layout():
    words = [Word(0.5, 0.9, "upar"), Word(6.0, 6.4, "neeche")]
    doc = render.ass_document(words, "", STACKED, 10,
                              layout_at=lambda t: STACKED if t < 5 else SINGLE)
    first, second = [line for line in doc.splitlines() if line.startswith("Dialogue: 0")]
    assert first.split(",")[7] == str(render.placement(STACKED).caption_margin)
    assert second.split(",")[7] == str(render.placement(SINGLE).caption_margin)


@needs_ffmpeg
def test_real_render_with_a_layout_change(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    src = make_replay(tmp_path / "Replay.mkv", seconds=6)
    info = probe(find_ffprobe(Path(ffmpeg)), src)
    dst = tmp_path / "Short.mp4"
    render.render(ffmpeg, src, dst, STACKED, ClipConfig(preset="ultrafast"), info,
                  [(0.0, 3.0), (3.0, 6.0)], [Word(4.0, 4.5, "GG")], "Hook", tmp_path,
                  layouts=[STACKED, SINGLE])
    out = probe(find_ffprobe(Path(ffmpeg)), dst)
    assert (out.width, out.height) == (1080, 1920)
    assert out.duration == pytest.approx(6.0, abs=0.15)


def test_nothing_to_render_is_an_error(tmp_path):
    from stream_clipper.ffmpeg import FfmpegError, ProbeInfo

    with pytest.raises(FfmpegError, match="Nothing to render"):
        render.render("ffmpeg", tmp_path / "r.mkv", tmp_path / "o.mp4", SINGLE, ClipConfig(),
                      ProbeInfo(4, 1920, 1080, 1, 30), [], [], "", tmp_path)


def test_ffmpeg_missing_is_reported(tmp_path):
    from stream_clipper.ffmpeg import FfmpegError, ProbeInfo

    with pytest.raises(FfmpegError, match="Could not run"):
        render.render(str(tmp_path / "nope.exe"), tmp_path / "r.mkv", tmp_path / "o.mp4",
                      SINGLE, ClipConfig(), ProbeInfo(4, 1920, 1080, 1, 30), [(0, 4)], [],
                      "", tmp_path)


def test_a_moving_crop_follows_the_points():
    from stream_clipper.ffmpeg import layout_graph, pan_expression

    expr = pan_expression(((0.0, 100), (2.0, 300), (5.0, 300)))
    assert expr.count(r"\,") == expr.count(",")                 # every comma escaped
    plain = expr.replace(r"\,", ",")

    def at(t):  # the same maths FFmpeg does, for this simple expression
        return eval(plain.replace("if(", "_if(").replace("lt(", "_lt("),
                    {"_if": lambda c, a, b: a if c else b, "_lt": lambda a, b: a < b, "t": t})
    assert [at(t) for t in (-1, 0, 1, 2, 4, 9)] == [100, 100, 200, 300, 300, 300]
    moving = LayoutPlan("single", "face", single=IntBox(656, 0, 606, 1080),
                        pan=((0.0, 100), (2.0, 300)))
    assert layout_graph(moving, "v0").startswith(r"[v0]crop=606:1080:if(lt(t\,0.000)")


@needs_ffmpeg
def test_real_render_with_a_moving_crop(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    src = make_replay(tmp_path / "Replay.mkv", seconds=4)
    info = probe(find_ffprobe(Path(ffmpeg)), src)
    moving = LayoutPlan("single", "face", single=IntBox(100, 0, 606, 1080),
                        pan=((0.0, 100), (3.0, 1200)))
    dst = tmp_path / "Short.mp4"
    render.render(ffmpeg, src, dst, STACKED, ClipConfig(preset="ultrafast"), info,
                  [(0.0, 2.0), (2.0, 4.0)], [], "", tmp_path, layouts=[STACKED, moving])
    out = probe(find_ffprobe(Path(ffmpeg)), dst)
    assert (out.width, out.height) == (1080, 1920)


# --- zoom punch-ins and caption looks ---------------------------------------------------

def _zoom_at(expr: str, t: float) -> float:
    plain = expr.replace(r"\,", ",").replace("it", "_t")
    return eval(plain, {"min": min, "clip": lambda x, a, b: max(a, min(x, b)),
                        "_t": t})


def test_a_punch_in_eases_up_holds_and_eases_back():
    from stream_clipper.ffmpeg import ZOOM_AMOUNT, zoom_expression

    expr = zoom_expression(((1.0, 3.0),))
    assert expr.count(r"\,") == expr.count(",")
    assert _zoom_at(expr, 0.5) == 1.0 and _zoom_at(expr, 3.5) == 1.0
    assert _zoom_at(expr, 2.0) == pytest.approx(1 + ZOOM_AMOUNT)
    assert 1.0 < _zoom_at(expr, 1.1) < _zoom_at(expr, 1.2) < 1 + ZOOM_AMOUNT   # eased in
    assert 1.0 < _zoom_at(expr, 2.9) < 1 + ZOOM_AMOUNT                         # eased out


def test_zooms_move_onto_the_short_and_into_each_piece():
    segs = [(2.0, 5.0), (8.0, 10.0)]
    assert render.output_zooms([(3.0, 4.0), (4.5, 6.0), (6.0, 7.0), (8.5, 9.5)], segs) == [
        (1.0, 2.0), (2.5, 3.0), (3.5, 4.5)]     # cut one dropped, one stops at the cut
    assert render.piece_zooms([(1.0, 2.0), (3.5, 4.5)], 3.0, 5.0) == ((0.5, 1.5),)


def test_zooms_punch_in_on_the_gameplay_panel_only(tmp_path):
    from stream_clipper.ffmpeg import ProbeInfo

    info = ProbeInfo(60.0, 1920, 1080, 2, 60)
    cmd = render.build_command(tmp_path / "ffmpeg", tmp_path / "r.mkv", tmp_path / "o.part",
                               STACKED, ClipConfig(), info, [(10.0, 20.0), (20.0, 30.0)],
                               None, layouts=[STACKED, SINGLE], zooms=[(2.0, 3.5), (12.0, 13.0)])
    graph = cmd[cmd.index("-filter_complex") + 1]
    top = graph[graph.index("[p0gsrc]crop"):graph.index("[p0top]")]
    bottom = graph[graph.index("[p0csrc]crop"):graph.index("[p0bot]")]
    assert "zoompan" in top and "s=1080x1152:fps=60" in top and "zoompan" not in bottom
    single = graph[graph.index("[v1]crop"):graph.index("[l1]")]
    assert "zoompan" in single and "2.000" in single      # 12 s in the Short is 2 s in piece 2


@pytest.mark.parametrize("style", ["bold", "clean", "boxed"])
def test_each_caption_look_writes_its_own_style(style):
    doc = render.ass_document([Word(0.5, 0.9, "GG")], "", SINGLE, 5, caption_style=style)
    line = next(x for x in doc.splitlines() if x.startswith("Style: Caption"))
    look = render.CAPTION_LOOKS[style]
    fields = line.split(",")
    assert fields[15] == str(look.border_style) and fields[16] == str(look.outline)
    assert look.highlight in doc


def test_an_unknown_caption_look_falls_back_to_bold():
    assert render.ass_document([], "", SINGLE, 5, caption_style="neon") == \
        render.ass_document([], "", SINGLE, 5, caption_style="bold")


@needs_ffmpeg
def test_real_render_with_zooms_and_a_moving_crop_keeps_its_length(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    src = make_replay(tmp_path / "Replay.mkv", seconds=6)
    info = probe(find_ffprobe(Path(ffmpeg)), src)
    moving = LayoutPlan("single", "face", single=IntBox(100, 0, 606, 1080),
                        pan=((0.0, 100), (1.0, 100), (2.0, 1200)))
    dst = tmp_path / "Short.mp4"
    render.render(ffmpeg, src, dst, STACKED, ClipConfig(preset="ultrafast"), info,
                  [(0.0, 3.0), (3.0, 6.0)], [Word(4.0, 4.5, "GG")], "", tmp_path,
                  layouts=[STACKED, moving], zooms=[(1.0, 2.5), (3.5, 5.0)],
                  caption_style="boxed")
    out = probe(find_ffprobe(Path(ffmpeg)), dst)
    assert (out.width, out.height) == (1080, 1920)
    assert out.duration == pytest.approx(6.0, abs=0.15)
