from __future__ import annotations

from pathlib import Path

import pytest

from stream_clipper import paths
from stream_clipper.config import ConfigError, example_toml, load_config


def write(p: Path, text: str) -> Path:
    p.write_text(text, encoding="utf-8")
    return p


def test_defaults_without_files():
    cfg = load_config(environ={})
    assert cfg.obs.facecam_source == "Dslr"
    assert cfg.clip.length_seconds == 0
    assert cfg.clip.gameplay_ratio == 0.6
    assert cfg.clip.aspect_ratio == "9:16"
    assert cfg.clip.audio_tracks == [1]
    assert cfg.youtube.privacy == "unlisted"
    assert cfg.youtube.ai_titles is True
    assert cfg.general.timezone == "Asia/Calcutta"
    assert cfg.tz.key == "Asia/Calcutta"


def test_example_config_is_valid(tmp_path):
    cfg = load_config(write(tmp_path / "c.toml", example_toml()), environ={})
    assert cfg.youtube.expected_channel == ""
    assert cfg.sources["obs.facecam_source"] == "config.toml"


def test_old_separate_scheduler_client_settings_still_load_and_are_ignored(tmp_path):
    toml = write(tmp_path / "c.toml", '[youtube]\nscheduler_client_secret_file = "s.json"\n'
                 'scheduler_token_file = "t.json"\n')
    cfg = load_config(toml, environ={
        "STREAMCLIPPER_YOUTUBE_SCHEDULER_CLIENT_SECRET_FILE": "s.json",
        "STREAMCLIPPER_YOUTUBE_SCHEDULER_TOKEN_FILE": "t.json",
    })
    assert not hasattr(cfg.youtube, "scheduler_client_secret_file")
    assert cfg.token_path().name == "token.json"  # one sign-in for uploads and scheduling


def test_settings_retired_in_1_6_still_load_and_are_ignored(tmp_path):
    toml = write(tmp_path / "c.toml", '[youtube]\nshorts_cutoff_date = "2026-01-01"\n'
                 'shorts_max_videos = 0\nshorts_transcript_sources = ["yt-dlp"]\n'
                 'shorts_max_attempts = 3\nshorts_caption_wait_hours = 48.0\n'
                 'ai_provider = "gemini"\nai_model = "x"\nai_api_key = ""\n'
                 'ai_min_interval_seconds = 4.0\n')
    cfg = load_config(toml, environ={
        "STREAMCLIPPER_YOUTUBE_SHORTS_CUTOFF_DATE": "2026-01-01",
        "STREAMCLIPPER_YOUTUBE_SHORTS_MAX_VIDEOS": "0",
        "STREAMCLIPPER_YOUTUBE_AI_API_KEY": "old-key",
    })
    for gone in ("shorts_cutoff_date", "shorts_transcript_sources", "ai_api_key"):
        assert not hasattr(cfg.youtube, gone)


def test_precedence_env_over_dotenv_over_toml(tmp_path):
    toml = write(tmp_path / "c.toml", '[obs]\nport = 1111\nhost = "tomlhost"\n'
                 '[clip]\ncrf = 18\n')
    env = write(tmp_path / ".env", "STREAMCLIPPER_OBS_PORT=2222\nSTREAMCLIPPER_CLIP_CRF=19\n")
    cfg = load_config(toml, env, environ={"STREAMCLIPPER_OBS_PORT": "3333"})
    assert cfg.obs.port == 3333 and cfg.sources["obs.port"] == "environment"
    assert cfg.clip.crf == 19 and cfg.sources["clip.crf"] == ".env"
    assert cfg.obs.host == "tomlhost" and cfg.sources["obs.host"] == "config.toml"
    assert cfg.sources["obs.timeout"] == "default"


def test_appdata_env_file_is_read():
    write(paths.env_file(), 'STREAMCLIPPER_OBS_PASSWORD="s3cret"\n')  # secret-scan: allow
    cfg = load_config(environ={})
    assert cfg.obs.password == "s3cret"


def test_gui_settings_persist_in_user_env_file(tmp_path):
    from stream_clipper.setup_wizard import write_env

    env_file = tmp_path / ".env"
    write_env({"STREAMCLIPPER_CLIP_ASPECT_RATIO": "1:1",
               "STREAMCLIPPER_CLIP_GAMEPLAY_RATIO": "0.55"}, env_file)
    cfg = load_config(env_file=env_file, environ={})
    assert cfg.clip.aspect_ratio == "1:1"
    assert cfg.clip.gameplay_ratio == 0.55


def test_env_value_types():
    cfg = load_config(environ={
        "STREAMCLIPPER_CLIP_AUDIO_TRACKS": "1,2",
        "STREAMCLIPPER_YOUTUBE_TAGS": '["a", "b c"]',
        "STREAMCLIPPER_YOUTUBE_ENABLED": "no",
        "STREAMCLIPPER_YOUTUBE_AI_TITLES": "off",
        "STREAMCLIPPER_CLIP_FALLBACK_FACECAM": "1350, 750, 550, 310",
        "STREAMCLIPPER_YOUTUBE_SCENE_GAMES": '{"Main": "Valorant"}',
    })
    assert cfg.clip.audio_tracks == [1, 2]
    assert cfg.youtube.tags == ["a", "b c"]
    assert cfg.youtube.enabled is False
    assert cfg.youtube.ai_titles is False
    assert cfg.clip.fallback_facecam == [1350, 750, 550, 310]
    assert cfg.youtube.scene_games == {"Main": "Valorant"}


def test_all_problems_reported_at_once(tmp_path):
    toml = write(tmp_path / "c.toml", '[obs]\nport = 99999\nfacecam = "x"\n'
                 '[clip]\nlayout = "sideways"\naspect_ratio = "wide"\ngameplay_ratio = 0.95\n'
                 '[youtube]\nprivacy = "secret"\n[general]\ntimezone = "Mars/Base"\n'
                 '[bogus]\n')
    with pytest.raises(ConfigError) as ei:
        load_config(toml, environ={"STREAMCLIPPER_CLIP_CRF": "abc",
                                   "STREAMCLIPPER_OBS_PASWORD": "typo"})
    text = "\n".join(ei.value.problems)
    for needle in ["obs.port", "Unknown setting 'obs.facecam'", "clip.layout",
                   "aspect_ratio", "gameplay_ratio", "youtube.privacy", "Mars/Base", "[bogus]",
                   "clip.crf", "STREAMCLIPPER_OBS_PASWORD"]:
        assert needle in text, needle
    assert len(ei.value.problems) >= 9


def test_invalid_toml_is_reported(tmp_path):
    with pytest.raises(ConfigError) as ei:
        load_config(write(tmp_path / "c.toml", "[obs\nport=1"), environ={})
    assert "not valid TOML" in ei.value.problems[0]


def test_scheduler_settings_are_validated(tmp_path):
    config = write(
        tmp_path / "c.toml",
        '[youtube]\nshorts_gap_hours = 0\nshorts_window_start = "22:00"\n'
        'shorts_window_end = "10:00"\n',
    )
    with pytest.raises(ConfigError) as ei:
        load_config(config, environ={})
    text = "\n".join(ei.value.problems)
    assert "shorts_gap_hours" in text
    assert "shorts_window_start" in text


def test_reserved_env_not_flagged():
    load_config(environ={"STREAMCLIPPER_HOME": "x"})


def test_cwd_config_is_found():
    write(Path.cwd() / "config.toml", "[clip]\ncrf = 30\n")
    assert load_config(environ={}).clip.crf == 30


def test_ai_shorts_is_off_by_default_and_has_safe_defaults():
    cfg = load_config()
    a = cfg.ai_shorts
    assert a.enabled is False and a.process_when == "after_stream"
    assert (a.captions, a.hook, a.zooms, a.caption_style) == (True, True, True, "bold")


def test_retired_ai_shorts_settings_still_load(tmp_path):
    """Test builds had their own review, schedule and publish window; Review and its
    suggested times replace them, so the old keys are read and ignored."""
    (tmp_path / "config.toml").write_text(
        "[ai_shorts]\nenabled = true\nreview_before_upload = false\ngap_hours = 2\n"
        "window_start = '09:00'\nwindow_end = '23:00'\nmin_lead_minutes = 45\n",
        encoding="utf-8")
    cfg = load_config(tmp_path / "config.toml")
    assert cfg.ai_shorts.enabled is True
    assert not hasattr(cfg.ai_shorts, "review_before_upload")


def test_ai_shorts_listens_for_hindi_by_default():
    """On real Hinglish replays, language detection picked English and Whisper translated
    the speech, so captions did not match what was said. Hindi writes down the real words
    (in Devanagari, which the AI turns into Roman letters)."""
    assert load_config().ai_shorts.language == "hi"


def test_ai_shorts_settings_load_from_env_and_toml(tmp_path, monkeypatch):
    (tmp_path / "config.toml").write_text(
        "[ai_shorts]\nenabled = true\ncaption_style = 'boxed'\nmic_track = 2\n",
        encoding="utf-8")
    monkeypatch.setenv("STREAMCLIPPER_AI_SHORTS_GAME_TRACK", "3")
    cfg = load_config(tmp_path / "config.toml")
    assert cfg.ai_shorts.enabled is True and cfg.ai_shorts.caption_style == "boxed"
    assert (cfg.ai_shorts.mic_track, cfg.ai_shorts.game_track) == (2, 3)
    assert cfg.sources["ai_shorts.game_track"] == "environment"


@pytest.mark.parametrize(("key", "value", "words"), [
    ("process_when", "sometimes", "process_when"),
    ("caption_style", "neon", "caption_style"),
    ("whisper_device", "tpu", "whisper_device"),
    ("game_track", 9, "OBS tracks"),
    ("quiet_db", 0.0, "quiet_db"),
    ("silence_seconds", 0.1, "silence_seconds"),
])
def test_ai_shorts_settings_are_checked(key, value, words):
    from stream_clipper.config import Config, validate

    cfg = Config()
    setattr(cfg.ai_shorts, key, value)
    assert any(words in p for p in validate(cfg)), validate(cfg)


def test_mic_and_game_must_be_different_tracks():
    from stream_clipper.config import Config, validate

    cfg = Config()
    cfg.ai_shorts.mic_track = cfg.ai_shorts.game_track = 2
    assert any("different" in p for p in validate(cfg))


def test_ai_shorts_have_their_own_folder_on_the_desktop(monkeypatch, tmp_path):
    """Kept apart from the clipper's Shorts folder; the user can choose another folder."""
    from stream_clipper import paths

    monkeypatch.setattr(paths, "desktop_dir", lambda: tmp_path / "Desktop")
    monkeypatch.delenv("STREAMCLIPPER_HOME")
    monkeypatch.setattr(paths, "app_dir", lambda create=True: tmp_path / "app")
    from stream_clipper.config import Config

    cfg = Config()
    assert cfg.ai_shorts_dir() == tmp_path / "Desktop" / "Shortlark AI Shorts"
    cfg.ai_shorts.output_dir = str(tmp_path / "Mine")
    assert cfg.ai_shorts_dir() == tmp_path / "Mine"


def test_a_dev_copy_keeps_ai_shorts_in_its_own_folder(isolated):
    from stream_clipper.config import Config

    assert Config().ai_shorts_dir() == isolated / "AI Shorts"   # never the real Desktop
