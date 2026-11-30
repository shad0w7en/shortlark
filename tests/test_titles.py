from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from stream_clipper.config import YouTubeConfig
from stream_clipper.titles import TITLE_MAX, build_metadata

WHEN = datetime(2026, 11, 30, 22, 15, tzinfo=ZoneInfo("Asia/Calcutta"))


def test_default_title_has_local_time_and_scene():
    m = build_metadata(YouTubeConfig(), WHEN, "Valorant Main")
    assert m.title == "Valorant Main | 30 Nov 2026 10:15 PM #Shorts"
    assert "IST" in m.description and "10:15 PM" in m.description
    assert "Valorant Main" in m.tags


def test_scene_game_mapping_and_hooks_rotate():
    cfg = YouTubeConfig(title_template="{hook} {game} #{n}", scene_games={"Main": "Valorant"},
                        title_hooks=["No way", "Clutch!"])
    assert build_metadata(cfg, WHEN, "Main", 1).title == "No way Valorant #1"
    assert build_metadata(cfg, WHEN, "Main", 2).title == "Clutch! Valorant #2"
    assert build_metadata(cfg, WHEN, "Main", 3).title.startswith("No way")


def test_limits_and_forbidden_chars():
    cfg = YouTubeConfig(title_template="<b>" + "word " * 40, tags=["x" * 300, "y" * 300, "x" * 300])
    m = build_metadata(cfg, WHEN, None)
    assert len(m.title) <= TITLE_MAX and "<" not in m.title and ">" not in m.title
    assert sum(len(t) for t in m.tags) <= 500
    assert len(m.tags) == 1  # duplicate dropped, second too long


def test_unknown_placeholder_is_left_alone():
    m = build_metadata(YouTubeConfig(title_template="{game} {oops}"), WHEN, "S")
    assert m.title == "S {oops}"


def test_empty_scene_fallbacks():
    assert build_metadata(YouTubeConfig(title_template="{game}"), WHEN, None).title == "Stream"
    cfg = YouTubeConfig(title_template="{game}", default_game="Just Chatting")
    assert build_metadata(cfg, WHEN, "Unmapped").title == "Just Chatting"
