from __future__ import annotations

import pytest

from conftest import SCENES
from stream_clipper.geometry import Box, ItemTransform, even_box, map_source_box, visible_fraction
from stream_clipper.obs import take_snapshot

W, H = 549.12, 308.88  # 1920x1080 * 0.286


def box_of(scene: str, idx: int = -1) -> Box:
    t = ItemTransform.from_obs(SCENES[scene][idx][1])
    b = map_source_box(t)
    assert b is not None
    return b


def approx_box(b: Box, x: float, y: float, w: float, h: float) -> None:
    assert (b.x, b.y, b.w, b.h) == pytest.approx((x, y, w, h), abs=0.01)


def test_top_left_aligned_cam():
    approx_box(box_of("Gameplay"), 1350, 750, W, H)


def test_mirrored_left_aligned_grows_left():
    approx_box(box_of("Mirrored"), 1900 - W, 750, W, H)


def test_mirrored_right_aligned_grows_right():
    approx_box(box_of("MirroredRight"), 1300, 750, W, H)


def test_centre_alignment():
    approx_box(box_of("Centered"), 480, 270, 960, 540)


def test_bottom_right_alignment():
    approx_box(box_of("BottomRight"), 1920 - W, 1080 - H, W, H)


def test_crop_reduces_size():
    approx_box(box_of("Cropped"), 100, 100, 1440 * 0.286, H)


def test_rotation_180_turns_around_position():
    approx_box(box_of("Rotated180"), 1900 - W, 1060 - H, W, H)


def test_bounds_scale_inner_centres_content():
    # 1920x1080 fitted into 500x360 -> 500x281.25, centred vertically in the bounds box
    approx_box(box_of("Bounded"), 1400, 700 + (360 - 281.25) / 2, 500, 281.25)


def test_offcanvas_is_trimmed_by_visible_fraction():
    b = box_of("Offcanvas")
    clipped = b.intersect(Box(0, 0, 1920, 1080))
    assert clipped is not None
    approx_box(clipped, 1500, 900, 420, 180)
    assert visible_fraction(b, 1920, 1080) == pytest.approx(420 * 180 / (1920 * 1080))


def test_fully_cropped_item_is_invisible():
    t = ItemTransform(source_width=100, source_height=100, crop_left=60, crop_right=60)
    assert map_source_box(t) is None


@pytest.mark.parametrize("box", [Box(1350.4, 750.6, 549.12, 308.88), Box(-20, -5, 300, 200),
                                 Box(1700.3, 900.7, 549, 309), Box(0, 0, 1920, 1080)])
def test_even_box_is_even_and_inside(box: Box):
    e = even_box(box, 1920, 1080)
    assert e.x % 2 == 0 and e.y % 2 == 0 and e.w % 2 == 0 and e.h % 2 == 0
    assert e.x >= 0 and e.y >= 0 and e.x + e.w <= 1920 and e.y + e.h <= 1080
    assert e.w >= 2 and e.h >= 2


def test_from_obs_tolerates_missing_and_bad_fields():
    t = ItemTransform.from_obs({"positionX": "oops", "sourceWidth": 100, "sourceHeight": 50})
    assert t.position_x == 0 and t.alignment == 5 and t.scale_x == 1.0


# ---- snapshots through the fake OBS client -----------------------------------
def snap(fake_obs, scene: str, **kw):
    return take_snapshot(lambda: fake_obs(scene, **kw), "Dslr")


def test_snapshot_gameplay(fake_obs):
    s = snap(fake_obs, "Gameplay")
    assert s.ok and s.facecam_visible and s.scene == "Gameplay"
    approx_box(s.facecam, 1350, 750, W, H)
    assert s.coverage == pytest.approx((W * H) / (1920 * 1080), rel=1e-3)


def test_snapshot_offcanvas_trimmed(fake_obs):
    s = snap(fake_obs, "Offcanvas")
    approx_box(s.facecam, 1500, 900, 420, 180)
    approx_box(s.facecam_raw, 1500, 900, W, H)


def test_snapshot_talking_is_fullscreen(fake_obs):
    s = snap(fake_obs, "Talking")
    assert s.coverage == pytest.approx(1.0)


def test_snapshot_hidden_cam(fake_obs):
    s = snap(fake_obs, "Hidden")
    assert s.ok and not s.facecam_visible and s.facecam is None


def test_snapshot_cam_missing_from_scene(fake_obs):
    s = snap(fake_obs, "NoCam")
    assert s.ok and not s.facecam_visible


def test_snapshot_nested_scene(fake_obs):
    s = snap(fake_obs, "Nested")
    approx_box(s.facecam, 960 + 50, 50, W / 2, H / 2)


def test_snapshot_nested_scene_hidden_parent(fake_obs):
    s = snap(fake_obs, "NestedHidden")
    assert s.ok and not s.facecam_visible


def test_snapshot_group(fake_obs):
    s = snap(fake_obs, "Grouped")
    approx_box(s.facecam, 50, 710, W, H)


def test_snapshot_obs_unreachable(fake_obs):
    s = snap(fake_obs, "Gameplay", fail=ConnectionRefusedError(111, "Connection refused"))
    assert not s.ok
    assert "not reachable" in s.error


def test_snapshot_connect_failure_is_plain_sentence():
    from stream_clipper.obs import ObsError

    def boom():
        raise ObsError("OBS is not reachable at localhost:4455.")

    s = take_snapshot(boom, "Dslr")
    assert not s.ok and s.error.startswith("OBS is not reachable")


def test_snapshot_disconnects(fake_obs):
    client = fake_obs("Gameplay")
    take_snapshot(lambda: client, "Dslr")
    assert client.disconnected


# ---- every scene's facecam place (AI Shorts: the cam moves when the scene changes) --------
def test_snapshot_can_record_the_cam_in_every_scene(fake_obs):
    s = take_snapshot(lambda: fake_obs("Gameplay"), "Dslr", all_scenes=True)
    assert s.ok and s.scene == "Gameplay"
    places = {p.scene: p for p in s.places}
    approx_box(places["Gameplay"].box, 1350, 750, W, H)
    assert places["Talking"].coverage == pytest.approx(1.0)            # full-screen cam
    assert places["Offcanvas"].box.right == 1920                        # clamped like facecam
    assert "NoCam" not in places and "Hidden" not in places             # no visible cam
    approx_box(places["Nested"].box, 960 + 50, 50, W / 2, H / 2)        # inside a nested scene


def test_snapshot_skips_other_scenes_unless_asked(fake_obs):
    client = fake_obs("Gameplay")
    s = take_snapshot(lambda: client, "Dslr")
    assert s.places == [] and "scene_list" not in client.calls


def test_a_scene_that_fails_does_not_spoil_the_snapshot(fake_obs, monkeypatch):
    client = fake_obs("Gameplay")
    real = client.get_scene_item_list

    def flaky(name):
        if name == "Talking":
            raise RuntimeError("busy")
        return real(name)
    client.get_scene_item_list = flaky
    s = take_snapshot(lambda: client, "Dslr", all_scenes=True)
    assert s.ok and s.facecam_visible and "Talking" not in {p.scene for p in s.places}
    assert "Gameplay" in {p.scene for p in s.places}


def test_places_survive_the_job_database(fake_obs):
    from stream_clipper.ai_jobs import snapshot_from_json, snapshot_to_json

    s = take_snapshot(lambda: fake_obs("Gameplay"), "Dslr", all_scenes=True)
    back = snapshot_from_json(snapshot_to_json(s))
    assert back.places == s.places and isinstance(back.places[0].box, Box)
    import json

    saved_before = json.loads(snapshot_to_json(s))
    del saved_before["places"]                       # a job saved by an older Shortlark
    assert snapshot_from_json(json.dumps(saved_before)).places == []
