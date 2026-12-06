from __future__ import annotations

from stream_clipper.config import ClipConfig
from stream_clipper.geometry import Box
from stream_clipper.layout import output_dimensions, panel_heights, plan_layout
from stream_clipper.obs import ObsSnapshot, take_snapshot


def snap_for(fake_obs, scene: str) -> ObsSnapshot:
    return take_snapshot(lambda: fake_obs(scene), "Dslr")


def test_panel_heights_60_40():
    assert panel_heights(0.6) == (1152, 768)
    assert sum(panel_heights(0.65)) == 1920
    assert panel_heights(0.6, 1080) == (648, 432)
    assert output_dimensions("9:16") == (1080, 1920)
    assert output_dimensions("1:1") == (1080, 1080)


def test_stacked_layout_crops(fake_obs):
    p = plan_layout(snap_for(fake_obs, "Gameplay"), 1920, 1080, ClipConfig())
    assert p.kind == "stacked"
    assert (p.top_h, p.bottom_h) == (1152, 768)
    g, f = p.gameplay, p.facecam
    # gameplay: full-height centre crop at 1080:1152
    assert g.h == 1080 and abs(g.w / g.h - 1080 / 1152) < 0.01
    assert abs((g.x + g.w / 2) - 960) <= 2
    # facecam: inside the cam box, aspect 1080:768, even numbers
    assert f.x >= 1350 and f.x + f.w <= 1900 and f.y >= 750 and f.y + f.h <= 1059
    assert abs(f.w / f.h - 1080 / 768) < 0.02
    assert all(v % 2 == 0 for v in (f.x, f.y, f.w, f.h, g.x, g.y, g.w, g.h))


def test_fullscreen_cam_gives_single(fake_obs):
    p = plan_layout(snap_for(fake_obs, "Talking"), 1920, 1080, ClipConfig())
    assert p.kind == "single"
    assert p.single.h == 1080 and p.single.w == 606
    assert abs(p.single.x + p.single.w / 2 - 960) <= 2


def test_hidden_cam_without_fallback_is_centre_crop(fake_obs):
    p = plan_layout(snap_for(fake_obs, "Hidden"), 1920, 1080, ClipConfig())
    assert p.kind == "single" and "hidden" in p.reason


def test_hidden_cam_uses_configured_fallback(fake_obs):
    cfg = ClipConfig(fallback_facecam=[1350, 750, 550, 310])
    p = plan_layout(snap_for(fake_obs, "Hidden"), 1920, 1080, cfg)
    assert p.kind == "stacked" and "fallback" in p.reason
    assert p.facecam.x >= 1350


def test_obs_unreachable_uses_fallback():
    snap = ObsSnapshot(ok=False, error="OBS is not reachable")
    p = plan_layout(snap, 1920, 1080, ClipConfig(fallback_facecam=[0, 0, 400, 300]))
    assert p.kind == "stacked" and "not reachable" in p.reason
    p2 = plan_layout(None, 1920, 1080, ClipConfig())
    assert p2.kind == "single"


def test_scaled_output_rescales_cam_box(fake_obs):
    # canvas 1920x1080 recorded at 1280x720: the cam box must shrink by 2/3
    p = plan_layout(snap_for(fake_obs, "Gameplay"), 1280, 720, ClipConfig())
    assert p.kind == "stacked"
    assert 900 <= p.facecam.x <= 1000 and p.facecam.x + p.facecam.w <= 1268


def test_forced_layouts(fake_obs):
    s = snap_for(fake_obs, "Gameplay")
    assert plan_layout(s, 1920, 1080, ClipConfig(layout="blur")).kind == "blur"
    assert plan_layout(s, 1920, 1080, ClipConfig(layout="single")).kind == "single"


def test_square_stacked_layout_uses_configured_split(fake_obs):
    cfg = ClipConfig(aspect_ratio="1:1", gameplay_ratio=0.55)
    p = plan_layout(snap_for(fake_obs, "Gameplay"), 1920, 1080, cfg)
    assert p.kind == "stacked"
    assert (p.output_w, p.output_h) == (1080, 1080)
    assert (p.top_h, p.bottom_h) == (594, 486)
    assert sum((p.top_h, p.bottom_h)) == p.output_h


def test_threshold_is_configurable(fake_obs):
    s = snap_for(fake_obs, "Centered")  # 25% coverage
    assert plan_layout(s, 1920, 1080, ClipConfig()).kind == "stacked"
    assert plan_layout(s, 1920, 1080, ClipConfig(fullscreen_threshold=0.2)).kind == "single"


def test_zoom_shrinks_gameplay_crop(fake_obs):
    s = snap_for(fake_obs, "Gameplay")
    p1 = plan_layout(s, 1920, 1080, ClipConfig())
    p2 = plan_layout(s, 1920, 1080, ClipConfig(gameplay_zoom=1.5))
    assert p2.gameplay.h < p1.gameplay.h


def test_tiny_box_outside_video_falls_back():
    snap = ObsSnapshot(ok=True, scene="X", facecam=Box(1915, 1075, 4, 4), facecam_visible=True,
                       coverage=0.00001)
    assert plan_layout(snap, 1920, 1080, ClipConfig()).kind == "single"


# ---- AI Shorts: frame around the face ---------------------------------------------------
def test_full_screen_cam_is_cropped_around_the_face(fake_obs):
    snap = take_snapshot(lambda: fake_obs("Talking"), "Dslr")
    plan = plan_layout(snap, 1920, 1080, ClipConfig(), face_x=0.25)
    s = plan.single
    assert s.x <= 0.25 * 1920 - 80 and s.x + s.w >= 0.25 * 1920 + 80   # face well inside
    assert abs((s.x + s.w / 2) - 480) <= 2
    edge = plan_layout(snap, 1920, 1080, ClipConfig(), face_x=0.02)
    assert edge.single.x == 0                                          # never off the picture


def test_stacked_cam_panel_leans_towards_the_face(fake_obs):
    snap = take_snapshot(lambda: fake_obs("Gameplay"), "Dslr")
    plain = plan_layout(snap, 1920, 1080, ClipConfig())
    left = plan_layout(snap, 1920, 1080, ClipConfig(), face_x=(1350 + 60) / 1920)
    assert left.facecam.x < plain.facecam.x and left.facecam.w == plain.facecam.w
    assert left.facecam.x >= 1350                                      # stays inside the cam
    assert left.gameplay == plain.gameplay


def test_no_face_means_the_layout_is_unchanged(fake_obs):
    for scene in ("Gameplay", "Talking"):
        snap = take_snapshot(lambda s=scene: fake_obs(s), "Dslr")
        assert plan_layout(snap, 1920, 1080, ClipConfig(), face_x=None) == \
            plan_layout(snap, 1920, 1080, ClipConfig())
