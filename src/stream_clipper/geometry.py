"""Turn OBS scene-item transforms into pixel boxes on the canvas.

OBS places an item like this (libobs update_item_transform):
  1. the source is cropped (cropLeft/Right/Top/Bottom) -> size cx x cy
  2. the alignment point is chosen: left=1, right=2, top=4, bottom=8, neither = centre
  3. the item is scaled around that point (negative scale = mirrored), rotated, and the
     alignment point is put at (positionX, positionY).
So with a negative scaleX a left-aligned item grows to the LEFT of its position.

With a bounding box (boundsType != OBS_BOUNDS_NONE) the alignment applies to the bounds
box, and boundsAlignment places the scaled content inside it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

ALIGN_LEFT = 1
ALIGN_RIGHT = 2
ALIGN_TOP = 4
ALIGN_BOTTOM = 8


@dataclass(frozen=True)
class Box:
    x: float
    y: float
    w: float
    h: float

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h

    @property
    def area(self) -> float:
        return max(0.0, self.w) * max(0.0, self.h)

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    def intersect(self, other: Box) -> Box | None:
        x0, y0 = max(self.x, other.x), max(self.y, other.y)
        x1, y1 = min(self.right, other.right), min(self.bottom, other.bottom)
        if x1 <= x0 or y1 <= y0:
            return None
        return Box(x0, y0, x1 - x0, y1 - y0)

    def scaled(self, fx: float, fy: float) -> Box:
        return Box(self.x * fx, self.y * fy, self.w * fx, self.h * fy)

    def corners(self) -> list[tuple[float, float]]:
        return [(self.x, self.y), (self.right, self.y), (self.right, self.bottom),
                (self.x, self.bottom)]

    @staticmethod
    def around(points: list[tuple[float, float]]) -> Box:
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        return Box(min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))


@dataclass(frozen=True)
class IntBox:
    """Even-numbered integer box, safe for FFmpeg crop with yuv420p."""

    x: int
    y: int
    w: int
    h: int

    def as_crop(self) -> str:
        return f"crop={self.w}:{self.h}:{self.x}:{self.y}"


def even_box(box: Box, max_w: int, max_h: int) -> IntBox:
    """Clamp to [0,max] and snap to even numbers: the start rounds to the nearest even
    pixel, the size rounds down to even, then the box is pushed back inside if needed."""
    x0 = max(0.0, box.x)
    y0 = max(0.0, box.y)
    x1 = min(float(max_w), box.right)
    y1 = min(float(max_h), box.bottom)
    max_we, max_he = max_w - max_w % 2, max_h - max_h % 2
    wi = min(max_we, max(2, 2 * math.floor((x1 - x0) / 2 + 1e-6)))
    hi = min(max_he, max(2, 2 * math.floor((y1 - y0) / 2 + 1e-6)))
    xi = 2 * round(x0 / 2)
    yi = 2 * round(y0 / 2)
    xi = max(0, min(xi, max_w - wi))
    yi = max(0, min(yi, max_h - hi))
    xi -= xi % 2
    yi -= yi % 2
    return IntBox(xi, yi, wi, hi)


def _align_factors(alignment: int) -> tuple[float, float]:
    ax = 0.0 if alignment & ALIGN_LEFT else 1.0 if alignment & ALIGN_RIGHT else 0.5
    ay = 0.0 if alignment & ALIGN_TOP else 1.0 if alignment & ALIGN_BOTTOM else 0.5
    return ax, ay


@dataclass(frozen=True)
class ItemTransform:
    position_x: float = 0.0
    position_y: float = 0.0
    rotation: float = 0.0
    scale_x: float = 1.0
    scale_y: float = 1.0
    source_width: float = 0.0
    source_height: float = 0.0
    alignment: int = ALIGN_LEFT | ALIGN_TOP
    bounds_type: str = "OBS_BOUNDS_NONE"
    bounds_alignment: int = 0
    bounds_width: float = 0.0
    bounds_height: float = 0.0
    crop_left: float = 0.0
    crop_right: float = 0.0
    crop_top: float = 0.0
    crop_bottom: float = 0.0
    crop_to_bounds: bool = False

    @classmethod
    def from_obs(cls, t: dict[str, Any]) -> ItemTransform:
        """Build from an obs-websocket v5 sceneItemTransform dict."""

        def num(key: str, default: float = 0.0) -> float:
            v = t.get(key, default)
            try:
                return float(v)
            except (TypeError, ValueError):
                return default

        return cls(
            position_x=num("positionX"),
            position_y=num("positionY"),
            rotation=num("rotation"),
            scale_x=num("scaleX", 1.0),
            scale_y=num("scaleY", 1.0),
            source_width=num("sourceWidth"),
            source_height=num("sourceHeight"),
            alignment=int(num("alignment", 5)),
            bounds_type=str(t.get("boundsType") or "OBS_BOUNDS_NONE"),
            bounds_alignment=int(num("boundsAlignment", 0)),
            bounds_width=num("boundsWidth"),
            bounds_height=num("boundsHeight"),
            crop_left=num("cropLeft"),
            crop_right=num("cropRight"),
            crop_top=num("cropTop"),
            crop_bottom=num("cropBottom"),
            crop_to_bounds=bool(t.get("cropToBounds", False)),
        )

    @property
    def cropped_w(self) -> float:
        return max(0.0, self.source_width - self.crop_left - self.crop_right)

    @property
    def cropped_h(self) -> float:
        return max(0.0, self.source_height - self.crop_top - self.crop_bottom)

    @property
    def has_bounds(self) -> bool:
        return self.bounds_type not in ("", "OBS_BOUNDS_NONE") and self.bounds_width > 0 \
            and self.bounds_height > 0


def _local_params(t: ItemTransform) -> tuple[float, float, float, float, float, float] | None:
    """Return (sx, sy, ox, oy, clip_w, clip_h) so that a point (u, v) in the cropped source
    maps to local (u*sx + ox, v*sy + oy) before rotation, relative to the position."""
    cx, cy = t.cropped_w, t.cropped_h
    if cx <= 0 or cy <= 0:
        return None
    ax, ay = _align_factors(t.alignment)
    if not t.has_bounds:
        sx, sy = t.scale_x, t.scale_y
        return sx, sy, -ax * cx * sx, -ay * cy * sy, 0.0, 0.0
    # --- bounding box mode (mirrors libobs calculate_bounds_data) ---
    bw, bh = t.bounds_width, t.bounds_height
    sx, sy = t.scale_x or 1.0, t.scale_y or 1.0
    width, height = cx * abs(sx), cy * abs(sy)
    btype = t.bounds_type
    if btype == "OBS_BOUNDS_MAX_ONLY":
        btype = "OBS_BOUNDS_SCALE_INNER" if (width > bw or height > bh) else "OBS_BOUNDS_NONE_INNER"
    if btype in ("OBS_BOUNDS_SCALE_INNER", "OBS_BOUNDS_SCALE_OUTER"):
        use_width = (bw / bh) < (width / height)
        if btype == "OBS_BOUNDS_SCALE_OUTER":
            use_width = not use_width
        mul = bw / width if use_width else bh / height
        sx, sy = sx * mul, sy * mul
    elif btype == "OBS_BOUNDS_SCALE_TO_WIDTH":
        mul = bw / width
        sx, sy = sx * mul, sy * mul
    elif btype == "OBS_BOUNDS_SCALE_TO_HEIGHT":
        mul = bh / height
        sx, sy = sx * mul, sy * mul
    elif btype == "OBS_BOUNDS_STRETCH":
        sx = math.copysign(bw / cx, sx)
        sy = math.copysign(bh / cy, sy)
    bax, bay = _align_factors(t.bounds_alignment)
    width_diff = bw - cx * sx
    height_diff = bh - cy * sy
    ox = width_diff * bax - ax * bw
    oy = height_diff * bay - ay * bh
    return sx, sy, ox, oy, bw, bh


def _rotate(x: float, y: float, deg: float) -> tuple[float, float]:
    if not deg:
        return x, y
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return x * c - y * s, x * s + y * c


def map_source_box(t: ItemTransform, region: Box | None = None) -> Box | None:
    """Map a box given in the item's *uncropped source* coordinates onto the parent
    canvas. `region=None` means the whole source. Returns the axis-aligned box, or None if
    nothing is visible (fully cropped away)."""
    params = _local_params(t)
    if params is None:
        return None
    sx, sy, ox, oy, clip_w, clip_h = params
    visible_src = Box(t.crop_left, t.crop_top, t.cropped_w, t.cropped_h)
    reg = visible_src if region is None else region.intersect(visible_src)
    if reg is None:
        return None
    # into cropped-source coordinates
    u0, v0 = reg.x - t.crop_left, reg.y - t.crop_top
    u1, v1 = u0 + reg.w, v0 + reg.h
    lx = sorted((u0 * sx + ox, u1 * sx + ox))
    ly = sorted((v0 * sy + oy, v1 * sy + oy))
    local = Box(lx[0], ly[0], lx[1] - lx[0], ly[1] - ly[0])
    if t.has_bounds and t.crop_to_bounds:
        ax, ay = _align_factors(t.alignment)
        bounds_local = Box(-ax * clip_w, -ay * clip_h, clip_w, clip_h)
        local = local.intersect(bounds_local)
        if local is None:
            return None
    pts = [_rotate(px, py, t.rotation) for px, py in local.corners()]
    pts = [(px + t.position_x, py + t.position_y) for px, py in pts]
    return Box.around(pts)


def visible_fraction(box: Box | None, canvas_w: float, canvas_h: float) -> float:
    if box is None or canvas_w <= 0 or canvas_h <= 0:
        return 0.0
    clipped = box.intersect(Box(0, 0, canvas_w, canvas_h))
    return 0.0 if clipped is None else clipped.area / (canvas_w * canvas_h)


def clamp_to_canvas(box: Box | None, canvas_w: float, canvas_h: float) -> Box | None:
    if box is None:
        return None
    return box.intersect(Box(0, 0, canvas_w, canvas_h))
