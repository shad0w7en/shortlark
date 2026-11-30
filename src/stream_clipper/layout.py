"""Decide how a replay becomes a 1080x1920 Short, given an OBS snapshot."""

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
    single: IntBox | None = None  # single: the 9:16 crop


def _even(n: float) -> int:
    i = round(n)
    return i - (i % 2)


def panel_heights(ratio: float) -> tuple[int, int]:
    top = _even(OUT_H * ratio)
    return top, OUT_H - top


def aspect_crop(region: Box, aspect: float) -> Box:
    """Largest box of the given aspect (w/h) centred inside region."""
    if region.w / region.h > aspect:
        w = region.h * aspect
        return Box(region.cx - w / 2, region.y, w, region.h)
    h = region.w / aspect
    return Box(region.x, region.cy - h / 2, region.w, h)


def centre_crop_9x16(vw: int, vh: int, centre_x: float | None = None) -> IntBox:
    h = vh
    w = h * 9 / 16
    if w > vw:
        w = vw
        h = w * 16 / 9
    cx = vw / 2 if centre_x is None else centre_x
    x = min(max(cx - w / 2, 0), vw - w)
    return even_box(Box(x, (vh - h) / 2, w, h), vw, vh)


def plan_layout(snap: ObsSnapshot | None, vw: int, vh: int, cfg: ClipConfig) -> LayoutPlan:
    """Pick the layout and compute crops in *video* pixels (the replay may be scaled from
    the canvas, so the facecam box is rescaled from canvas to video size)."""
    if cfg.layout == "blur":
        return LayoutPlan("blur", "layout = blur")
    if cfg.layout == "single":
        return LayoutPlan("single", "layout = single", single=centre_crop_9x16(vw, vh))

    cam_canvas: Box | None = None
    canvas_w, canvas_h = (snap.canvas_w, snap.canvas_h) if snap and snap.ok else (vw, vh)
    reason = ""
    if snap is not None and snap.ok and snap.facecam_visible and snap.facecam is not None:
        if snap.coverage >= cfg.fullscreen_threshold:
            fx = vw / canvas_w
            return LayoutPlan(
                "single",
                f"facecam covers {snap.coverage:.0%} of the screen",
                single=centre_crop_9x16(vw, vh, snap.facecam.cx * fx),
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
            return LayoutPlan("single", f"centre crop ({why})", single=centre_crop_9x16(vw, vh))

    fx, fy = vw / canvas_w, vh / canvas_h
    cam_video = cam_canvas.scaled(fx, fy).intersect(Box(0, 0, vw, vh))
    if cam_video is None or cam_video.w < 8 or cam_video.h < 8:
        return LayoutPlan("single", "facecam box is outside the video",
                          single=centre_crop_9x16(vw, vh))
    top_h, bottom_h = panel_heights(cfg.gameplay_ratio)
    # gameplay: centre crop of the whole frame at the top panel's aspect
    full = Box(0, 0, vw, vh)
    zoomed = Box(vw / 2 - vw / cfg.gameplay_zoom / 2, vh / 2 - vh / cfg.gameplay_zoom / 2,
                 vw / cfg.gameplay_zoom, vh / cfg.gameplay_zoom)
    gameplay = even_box(aspect_crop(zoomed.intersect(full) or full, OUT_W / top_h), vw, vh)
    facecam = even_box(aspect_crop(cam_video, OUT_W / bottom_h), vw, vh)
    return LayoutPlan("stacked", reason, top_h, bottom_h, gameplay, facecam)
