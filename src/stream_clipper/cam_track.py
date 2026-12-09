"""Where the streamer's cam is during a replay, so an AI Short can follow it.

Streamers switch OBS scenes and the cam moves with them (bottom right in one scene, full
screen in another). Saving a replay records the cam's place in every scene (see
obs.take_snapshot), and faces.py finds faces twice a second. Here the two are combined:

- A small cam place counts when a face of a plausible size sits inside it (a face from the
  game elsewhere on screen is ignored).
- A full-screen cam counts when no small place matched and a large face is visible.
- Moments with no answer keep the place before them (or after, at the very start); with no
  answer at all the scene at saving time is used.
- Changes shorter than MIN_RUN_SECONDS are ignored, so a missed face does not flicker the
  layout.
- In a full-screen cam the whole picture stays (no stacked split) and a 9:16 crop follows
  the face like a camera operator: it holds still for small head moves (DEAD_ZONE), then
  glides with an eased start and stop, never faster than MAX_PAN, so the face is not cut
  off and the picture does not jump. The only hard cuts are at scene changes.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass

from stream_clipper.faces import Face, FaceTrack
from stream_clipper.geometry import Box
from stream_clipper.obs import CamPlace, ObsSnapshot

MIN_RUN_SECONDS = 1.0
FACE_IN_CAM = (0.2, 1.1)    # face height / cam height for a face that belongs to the cam
FULL_FACE_MIN = 0.15        # face height / picture height for a full-screen cam
DEAD_ZONE = 0.04            # face moves smaller than this (share of the width) are ignored
MAX_PAN = 0.25              # fastest camera move, share of the width per second
MIN_GLIDE_SECONDS = 0.6     # even a small reframe takes this long
SMOOTH_SAMPLES = 5          # face positions are median-smoothed over this many samples
EASE_PEAK = 1.5             # an eased glide's top speed is 1.5 x its average speed


@dataclass(frozen=True)
class CamRun:
    start: float                # replay seconds
    end: float
    place: CamPlace | None      # None: no cam (layout from the OBS snapshot as before)
    face_x: float | None = None  # face centre, share of the picture width
    pan: tuple[tuple[float, float], ...] = ()  # full-screen cam: (replay s, centre) points


def _places(snap: ObsSnapshot | None) -> list[CamPlace]:
    if snap is None or not snap.ok:
        return []
    places = list(snap.places)
    if not places and snap.facecam_visible and snap.facecam is not None:
        places = [CamPlace(snap.scene or "", snap.facecam, snap.coverage)]
    unique: dict[tuple[float, ...], CamPlace] = {}
    for p in places:   # scenes that share a cam position are the same place
        unique.setdefault((round(p.box.x), round(p.box.y), round(p.box.w), round(p.box.h)), p)
    return list(unique.values())


def current_place(snap: ObsSnapshot | None) -> CamPlace | None:
    if snap is None or not snap.ok or not snap.facecam_visible or snap.facecam is None:
        return None
    return CamPlace(snap.scene or "", snap.facecam, snap.coverage)


def _share(box: Box, snap: ObsSnapshot) -> Box:
    return Box(box.x / snap.canvas_w, box.y / snap.canvas_h, box.w / snap.canvas_w,
               box.h / snap.canvas_h)


def _match(faces: list[Face], places: list[CamPlace], snap: ObsSnapshot,
           full_threshold: float) -> tuple[CamPlace, Face] | None:
    small = sorted((p for p in places if p.coverage < full_threshold),
                   key=lambda p: p.box.w * p.box.h)
    best: tuple[CamPlace, Face] | None = None
    for place in small:
        b = _share(place.box, snap)
        for f in faces:
            inside = b.x <= f.cx <= b.x + b.w and b.y <= f.cy <= b.y + b.h
            ratio = f.h / b.h if b.h else 0
            if inside and FACE_IN_CAM[0] <= ratio <= FACE_IN_CAM[1] and \
                    (best is None or f.score > best[1].score):
                best = (place, f)
    if best is not None:
        return best
    full = [p for p in places if p.coverage >= full_threshold]
    big = [f for f in faces if f.h >= FULL_FACE_MIN]
    if full and big:
        return max(full, key=lambda p: p.coverage), max(big, key=lambda f: f.h * f.score)
    return None


def _same(a: CamPlace | None, b: CamPlace | None) -> bool:
    return (a is None and b is None) or (a is not None and b is not None and a.box == b.box)


def cam_runs(snap: ObsSnapshot | None, track: FaceTrack | None, duration: float,
             full_threshold: float, crop_share: float = 0.0) -> list[CamRun]:
    """The cam's place through the replay, as runs that cover 0..duration. Runs split at
    scene changes, so the picture cuts there and nowhere else. `crop_share` is how much of
    the picture width a full-screen cam's 9:16 crop takes (the camera path keeps it inside
    the picture)."""
    now = current_place(snap)
    places = _places(snap)
    if snap is None or track is None or not track.samples or not places or duration <= 0:
        return [CamRun(0.0, duration, now)]
    found = [_match(s, places, snap, full_threshold) for s in track.samples]
    if not any(found):
        return [CamRun(0.0, duration, now)]
    first = next(f for f in found if f)
    labels: list[CamPlace] = []
    last = first[0]
    for f in found:
        if f:
            last = f[0]
        labels.append(last)
    # sample i stands for the time around i / fps; drop changes that are too short
    min_samples = max(1, round(MIN_RUN_SECONDS * track.fps))
    groups: list[list[int]] = []
    for i, place in enumerate(labels):
        if groups and _same(labels[groups[-1][0]], place):
            groups[-1].append(i)
        else:
            groups.append([i])
    merged: list[list[int]] = []
    for g in groups:
        if merged and (len(g) < min_samples or _same(labels[merged[-1][0]], labels[g[0]])):
            merged[-1].extend(g)
        else:
            merged.append(g)
    if len(merged) > 1 and len(merged[0]) < min_samples:
        merged[1] = merged[0] + merged[1]
        merged.pop(0)
    runs: list[CamRun] = []
    for g in merged:
        place = labels[g[0]]
        start = 0.0 if not runs else runs[-1].end
        end = duration if g is merged[-1] else min(duration, (g[-1] + 0.5) / track.fps)
        own = [(i, f[1] if (f := found[i]) and _same(f[0], place) else None) for i in g]
        runs.extend(_framed(start, end, place, own, track.fps,
                            place.coverage >= full_threshold, crop_share / 2))
    return [r for r in runs if r.end - r.start > 0.01]


def _framed(start: float, end: float, place: CamPlace, faces: list[tuple[int, Face | None]],
            fps: float, full: bool, half: float = 0.0) -> list[CamRun]:
    """One run, centred on the face; a full-screen cam also gets a smooth camera path."""
    seen = [(i / fps, f.cx) for i, f in faces if f is not None]
    if not seen:
        return [CamRun(start, end, place)]
    centre = statistics.median(x for _t, x in seen)
    if not full:
        return [CamRun(start, end, place, centre)]
    return [CamRun(start, end, place, centre, camera_path(seen, half))]


def camera_path(seen: list[tuple[float, float]], half: float = 0.0,
                ) -> tuple[tuple[float, float], ...]:
    """Where a calm camera operator would point, as (replay s, centre) hold points.

    The face positions are median-smoothed (so one bad detection is ignored) and kept far
    enough from the picture edges that a crop `half` a share wide each side stays inside the
    picture. The camera holds still while the face stays within DEAD_ZONE of the centre;
    when it leaves, the camera glides to the face's new place and holds again. A glide
    lasts long enough that its fastest moment stays under MAX_PAN, and at least
    MIN_GLIDE_SECONDS. Between two points the picture eases in and out (see
    ffmpeg.pan_expression), so there are no jumps and no jitter."""
    if not seen:
        return ()
    lo, hi = min(half, 0.5), max(1.0 - half, 0.5)
    xs = [min(max(x, lo), hi) for _t, x in seen]
    smooth = [statistics.median(xs[max(0, i - SMOOTH_SAMPLES // 2):i + SMOOTH_SAMPLES // 2 + 1])
              for i in range(len(xs))]
    times = [t for t, _x in seen]
    camera = smooth[0]
    path = [(times[0], camera)]
    busy_until = times[0]
    for t, target in zip(times[1:], smooth[1:], strict=True):
        if t < busy_until or abs(target - camera) <= DEAD_ZONE:
            continue
        glide = max(MIN_GLIDE_SECONDS, EASE_PEAK * abs(target - camera) / MAX_PAN)
        if path[-1][0] < t:
            path.append((t, camera))    # hold until now
        busy_until = t + glide
        camera = target
        path.append((busy_until, camera))
    if len(path) == 1 or path[-1][0] < times[-1]:
        path.append((max(times[-1], path[-1][0]), camera))
    kept = [path[0]]
    for i in range(1, len(path) - 1):   # three equal points in a row: drop the middle one
        if not (abs(kept[-1][1] - path[i][1]) < 1e-6 and abs(path[i + 1][1] - path[i][1]) < 1e-6):
            kept.append(path[i])
    kept.append(path[-1])
    return tuple((round(t, 3), round(x, 4)) for t, x in kept)
