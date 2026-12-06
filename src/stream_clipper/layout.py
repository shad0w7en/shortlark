"""Decide how a replay becomes a vertical or square clip, given an OBS snapshot."""

from __future__ import annotations

from dataclasses import dataclass

from stream_clipper.config import ClipConfig
from stream_clipper.geometry import Box, IntBox, even_box
from stream_clipper.obs import ObsSnapshot

OUT_W, OUT_H = 1080, 1920


@dataclass(frozen=True)
class LayoutPlan:
    kind: str  # "stacked" | "single" | "blur"
    reason: str
    top_h: int = 0
    bottom_h: int = 0
    gameplay: IntBox | None = None  # stacked: top panel source crop
    facecam: IntBox | None = None  # stacked: bottom panel source crop
    single: IntBox | None = None  # single: the selected aspect-ratio crop
    output_w: int = OUT_W
    output_h: int = OUT_H
    # single only (AI Shorts, full-screen cam): the crop's left edge moves over time,
    # (seconds from the start of this piece, x in video pixels); empty = still
    pan: tuple[tuple[float, int], ...] = ()


def _even(n: float) -> int:
    i = round(n)
    return i - (i % 2)


def output_dimensions(aspect_ratio: str = "9:16") -> tuple[int, int]:
    """Return even output dimensions with a fixed 1080-pixel long edge."""
    if aspect_ratio == "9:16":
        return OUT_W, OUT_H
    if aspect_ratio == "1:1":
        return OUT_W, OUT_W
    raise ValueError(f"Unsupported output aspect ratio: {aspect_ratio}")


def panel_heights(ratio: float, output_h: int = OUT_H) -> tuple[int, int]:
    top = _even(output_h * ratio)
    return top, output_h - top


def aspect_crop(region: Box, aspect: float) -> Box:
    """Largest box of the given aspect (w/h) centred inside region."""
    if region.w / region.h > aspect:
        w = region.h * aspect
        return Box(region.cx - w / 2, region.y, w, region.h)
    h = region.w / aspect
    return Box(region.x, region.cy - h / 2, region.w, h)


def aspect_crop_at(region: Box, aspect: float, cx: float) -> Box:
    """Like aspect_crop, but a crop that trims the sides is centred on `cx` (kept inside)."""
    box = aspect_crop(region, aspect)
    if box.w >= region.w:
        return box
    x = min(max(cx - box.w / 2, region.x), region.x + region.w - box.w)
    return Box(x, box.y, box.w, box.h)


def centre_crop_9x16(vw: int, vh: int, centre_x: float | None = None,
                      aspect: float = 9 / 16) -> IntBox:
    h = vh
    w = h * aspect
    if w > vw:
        w = vw
        h = w / aspect
    cx = vw / 2 if centre_x is None else centre_x
    x = min(max(cx - w / 2, 0), vw - w)
    return even_box(Box(x, (vh - h) / 2, w, h), vw, vh)


def plan_layout(snap: ObsSnapshot | None, vw: int, vh: int, cfg: ClipConfig,
                face_x: float | None = None) -> LayoutPlan:
    """Pick the layout and compute crops in *video* pixels (the replay may be scaled from
    the canvas, so the facecam box is rescaled from canvas to video size). `face_x` (AI
    Shorts: where the face is, as a share of the width) centres the cam crop on the face."""
    output_w, output_h = output_dimensions(cfg.aspect_ratio)
    aspect = output_w / output_h
    if cfg.layout == "blur":
        return LayoutPlan("blur", "layout = blur", output_w=output_w, output_h=output_h)
    if cfg.layout == "single":
        return LayoutPlan("single", "layout = single",
                          single=centre_crop_9x16(vw, vh, aspect=aspect),
                          output_w=output_w, output_h=output_h)

    cam_canvas: Box | None = None
    canvas_w, canvas_h = (snap.canvas_w, snap.canvas_h) if snap and snap.ok else (vw, vh)
    reason = ""
    if snap is not None and snap.ok and snap.facecam_visible and snap.facecam is not None:
        if snap.coverage >= cfg.fullscreen_threshold:
            fx = vw / canvas_w
            return LayoutPlan(
                "single",
                f"facecam covers {snap.coverage:.0%} of the screen",
                single=centre_crop_9x16(
                    vw, vh, snap.facecam.cx * fx if face_x is None else face_x * vw, aspect),
                output_w=output_w, output_h=output_h,
            )
        cam_canvas = snap.facecam
        reason = f"facecam found in scene '{snap.scene}'"
    else:
        why = (snap.error if snap is not None and not snap.ok
               else "facecam hidden in the live scene" if snap is not None
               else "no OBS snapshot")
        if cfg.fallback_facecam:
            x, y, w, h = cfg.fallback_facecam
            cam_canvas = Box(x, y, w, h)
            reason = f"fallback facecam crop ({why})"
        else:
            return LayoutPlan("single", f"centre crop ({why})",
                              single=centre_crop_9x16(vw, vh, aspect=aspect),
                              output_w=output_w, output_h=output_h)

    fx, fy = vw / canvas_w, vh / canvas_h
    cam_video = cam_canvas.scaled(fx, fy).intersect(Box(0, 0, vw, vh))
    if cam_video is None or cam_video.w < 8 or cam_video.h < 8:
        return LayoutPlan("single", "facecam box is outside the video",
                          single=centre_crop_9x16(vw, vh, aspect=aspect),
                          output_w=output_w, output_h=output_h)
    top_h, bottom_h = panel_heights(cfg.gameplay_ratio, output_h)
    # gameplay: centre crop of the whole frame at the top panel's aspect
    full = Box(0, 0, vw, vh)
    zoomed = Box(vw / 2 - vw / cfg.gameplay_zoom / 2, vh / 2 - vh / cfg.gameplay_zoom / 2,
                 vw / cfg.gameplay_zoom, vh / cfg.gameplay_zoom)
    gameplay = even_box(aspect_crop(zoomed.intersect(full) or full, output_w / top_h), vw, vh)
    cam_aspect = output_w / bottom_h
    cam_crop = aspect_crop(cam_video, cam_aspect) if face_x is None else \
        aspect_crop_at(cam_video, cam_aspect, face_x * vw)
    facecam = even_box(cam_crop, vw, vh)
    return LayoutPlan("stacked", reason, top_h, bottom_h, gameplay, facecam,
                      output_w=output_w, output_h=output_h)
