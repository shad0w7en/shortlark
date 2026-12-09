"""Following the cam through a replay: scene switches, full-screen cam, faces from the game."""

from __future__ import annotations

import itertools

import pytest

from stream_clipper.cam_track import (
    DEAD_ZONE,
    EASE_PEAK,
    MAX_PAN,
    MIN_GLIDE_SECONDS,
    cam_runs,
    camera_path,
)
from stream_clipper.faces import Face, FaceTrack
from stream_clipper.ffmpeg import pan_expression
from stream_clipper.geometry import Box
from stream_clipper.obs import CamPlace, ObsSnapshot

CORNER = CamPlace("Right Mid", Box(1438, 466, 482, 359), 482 * 359 / (1920 * 1080))
FULL = CamPlace("Talking", Box(0, 0, 1920, 1080), 1.0)
THRESHOLD = 0.6


def snap(scene=CORNER, places=(CORNER, FULL)) -> ObsSnapshot:
    return ObsSnapshot(True, scene=scene.scene, facecam=scene.box, facecam_visible=True,
                       coverage=scene.coverage, places=list(places))


CAM_FACE = Face(0.81, 0.48, 0.06, 0.12, 0.9)       # inside the corner cam
GAME_FACE = Face(0.40, 0.30, 0.04, 0.08, 0.95)     # a character in the game


def big(cx: float) -> Face:
    return Face(cx - 0.08, 0.2, 0.16, 0.38, 0.93)


def track(*samples: list[Face]) -> FaceTrack:
    return FaceTrack(2.0, [list(s) for s in samples])


def test_the_corner_cam_all_through():
    runs = cam_runs(snap(), track(*[[CAM_FACE, GAME_FACE]] * 20), 10.0, THRESHOLD)
    assert [(r.start, r.end, r.place.scene) for r in runs] == [(0.0, 10.0, "Right Mid")]
    assert runs[0].face_x == pytest.approx(0.84)


def test_a_switch_to_the_full_screen_cam_changes_the_layout_there():
    runs = cam_runs(snap(FULL), track(*[[CAM_FACE]] * 10, *[[big(0.5)]] * 10), 10.0,
                    THRESHOLD)
    assert [(r.start, r.end, r.place.scene) for r in runs] == [
        (0.0, 4.75, "Right Mid"), (4.75, 10.0, "Talking")]
    assert runs[1].face_x == pytest.approx(0.5)


def test_one_odd_moment_does_not_flicker_the_layout():
    samples = [[CAM_FACE]] * 9 + [[big(0.5)]] + [[CAM_FACE]] * 10
    runs = cam_runs(snap(), track(*samples), 10.0, THRESHOLD)
    assert [r.place.scene for r in runs] == ["Right Mid"]


def test_faces_from_the_game_and_missed_faces_keep_the_last_place():
    samples = [[CAM_FACE]] * 6 + [[GAME_FACE]] * 8 + [[]] * 6
    runs = cam_runs(snap(), track(*samples), 10.0, THRESHOLD)
    assert [(r.start, r.end, r.place.scene) for r in runs] == [(0.0, 10.0, "Right Mid")]


def test_the_camera_glides_after_the_face_in_a_full_screen_cam():
    runs = cam_runs(snap(FULL), track(*[[big(0.3)]] * 8, *[[big(0.62)]] * 12), 10.0,
                    THRESHOLD)
    (run,) = runs
    assert run.place.scene == "Talking" and run.pan[0] == (0.0, 0.3)
    xs = [x for _t, x in run.pan]
    assert xs == sorted(xs) and xs[-1] == pytest.approx(0.62)        # recentred on the face
    for (t0, a), (t1, b) in itertools.pairwise(run.pan):
        assert EASE_PEAK * (b - a) / (t1 - t0) <= MAX_PAN + 1e-6     # never a jump


def test_small_head_moves_keep_the_camera_still():
    xs = [0.5, 0.53, 0.48, 0.52, 0.5, 0.47, 0.51] * 3
    (run,) = cam_runs(snap(FULL), track(*[[big(x)] for x in xs]), 10.5, THRESHOLD)
    (still,) = {round(x, 3) for _t, x in run.pan}                   # one position
    assert still == pytest.approx(0.5, abs=0.02)
    assert len(run.pan) == 2                                         # start and end only


def test_the_corner_cam_needs_no_camera_path():
    (run,) = cam_runs(snap(), track(*[[CAM_FACE]] * 10), 5.0, THRESHOLD)
    assert run.pan == ()


def test_without_faces_or_places_the_snapshot_decides():
    assert [(r.place.scene, r.face_x) for r in
            cam_runs(snap(), track(*[[]] * 10), 5.0, THRESHOLD)] == [("Right Mid", None)]
    assert cam_runs(None, track([CAM_FACE]), 5.0, THRESHOLD)[0].place is None
    assert cam_runs(snap(), None, 5.0, THRESHOLD)[0].place.scene == "Right Mid"
    old = snap(places=())                     # a job saved before places were recorded
    runs = cam_runs(old, track(*[[CAM_FACE]] * 10), 5.0, THRESHOLD)
    assert runs[0].place.scene == "Right Mid" and runs[0].face_x == pytest.approx(0.84)


# --- the crop path of a full-screen cam -------------------------------------------------

def _at(expr: str, t: float) -> float:
    """Evaluate a pan_expression the way FFmpeg does."""
    plain = expr.replace(r"\,", ",").replace("if(", "_if(").replace("lt(", "_lt(")
    return eval(plain, {"_if": lambda c, a, b: a if c else b,
                        "_lt": lambda a, b: a < b, "t": t})


def _samples(xs, fps=2.0):
    return [(i / fps, x) for i, x in enumerate(xs)]


def test_one_wrong_face_position_does_not_move_the_camera():
    xs = [0.5] * 6 + [0.9] + [0.5] * 6                  # a single bad detection
    path = camera_path(_samples(xs))
    assert {x for _t, x in path} == {0.5}


def test_moves_inside_the_dead_zone_are_ignored_and_larger_ones_are_followed():
    still = camera_path(_samples([0.5, 0.5 + DEAD_ZONE * 0.9] * 10))
    assert {x for _t, x in still} == {0.5}
    moved = camera_path(_samples([0.5] * 6 + [0.5 + DEAD_ZONE * 3] * 10))
    assert moved[-1][1] == pytest.approx(0.5 + DEAD_ZONE * 3)


def test_a_glide_eases_in_and_out_and_stays_under_the_speed_limit():
    path = camera_path(_samples([0.3] * 6 + [0.7] * 14))
    pixels = tuple((t, round(x * 1920)) for t, x in path)
    expr = pan_expression(pixels)
    (start, a), (end, b) = next(((p, q) for p, q in itertools.pairwise(pixels) if p[1] != q[1]))
    assert end - start >= MIN_GLIDE_SECONDS
    step = 1 / 30
    xs = [_at(expr, start + i * step) for i in range(round((end - start) / step) + 1)]
    speeds = [abs(q - p) / step for p, q in itertools.pairwise(xs)]
    assert max(speeds) <= MAX_PAN * 1920 * 1.05                  # never faster than the limit
    assert speeds[0] < max(speeds) / 4 and speeds[-1] < max(speeds) / 4   # eased ends
    assert xs == sorted(xs)                                       # no overshoot or wobble
    assert _at(expr, start - 1) == a and _at(expr, end + 5) == b  # holds before and after


def test_the_crop_stays_inside_the_picture():
    half = 0.16                                   # a 9:16 crop of a 16:9 picture, halved
    path = camera_path(_samples([0.02] * 6 + [0.99] * 20), half)
    assert all(half - 1e-9 <= x <= 1 - half + 1e-9 for _t, x in path)
    assert path[0][1] == pytest.approx(half) and path[-1][1] == pytest.approx(1 - half)
    # a face that moves along the edge does not move a crop that is already at the edge
    edge = camera_path(_samples([0.02, 0.05, 0.01, 0.08] * 6), half)
    assert {x for _t, x in edge} == {half}


def test_the_full_screen_crop_path_respects_the_crop_width():
    (run,) = cam_runs(snap(FULL), track(*[[big(0.05)]] * 20), 10.0, THRESHOLD,
                      crop_share=0.32)
    assert {x for _t, x in run.pan} == {0.16}


def test_a_scene_switch_is_a_hard_cut_and_each_part_keeps_its_own_layout():
    samples = [[CAM_FACE]] * 8 + [[big(0.3)]] * 8 + [[big(0.7)]] * 8 + [[CAM_FACE]] * 8
    runs = cam_runs(snap(), track(*samples), 16.0, THRESHOLD, crop_share=0.32)
    assert [r.place.scene for r in runs] == ["Right Mid", "Talking", "Right Mid"]
    corner, talking, back = runs
    assert corner.end == talking.start and talking.end == back.start      # cut, no blend
    assert corner.pan == () and back.pan == ()                           # stacked parts
    assert talking.pan[0][0] >= talking.start - 0.5                      # path of its own
    assert talking.pan[0][1] == pytest.approx(0.3) and talking.pan[-1][1] == pytest.approx(0.7)
