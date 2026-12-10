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
    assert cfg.youtube.shorts_max_videos == 0  # no cap: every due Short
    assert cfg.youtube.ai_model == "gemini-3.5-flash-lite"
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
        "STREAMCLIPPER_YOUTUBE_SHORTS_CUTOFF_DATE": "2025-08-15",
        "STREAMCLIPPER_YOUTUBE_SHORTS_MAX_VIDEOS": "0",
        "STREAMCLIPPER_CLIP_FALLBACK_FACECAM": "1350, 750, 550, 310",
        "STREAMCLIPPER_YOUTUBE_SCENE_GAMES": '{"Main": "Valorant"}',
    })
    assert cfg.clip.audio_tracks == [1, 2]
    assert cfg.youtube.tags == ["a", "b c"]
    assert cfg.youtube.enabled is False
    assert cfg.youtube.shorts_cutoff_date == "2025-08-15"
    assert cfg.youtube.shorts_max_videos == 0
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
        '[youtube]\nshorts_cutoff_date = "not-a-date"\n'
        'shorts_max_videos = -1\nshorts_gap_hours = 0\n'
        'ai_provider = "unknown"\nshorts_window_start = "22:00"\n'
        'shorts_window_end = "10:00"\n',
    )
    with pytest.raises(ConfigError) as ei:
        load_config(config, environ={})
    text = "\n".join(ei.value.problems)
    assert "shorts_cutoff_date" in text
    assert "shorts_max_videos" in text
    assert "shorts_gap_hours" in text
    assert "ai_provider" in text
    assert "shorts_window_start" in text


def test_reserved_env_not_flagged():
    load_config(environ={"STREAMCLIPPER_HOME": "x"})


def test_cwd_config_is_found():
    write(Path.cwd() / "config.toml", "[clip]\ncrf = 30\n")
    assert load_config(environ={}).clip.crf == 30


def test_settings_from_newer_versions_are_ignored(tmp_path):
    # Shortlark 1.6 and the AI Shorts builds write these into the shared .env/config.toml.
    toml = write(tmp_path / "c.toml",
                 '[youtube]\nai_titles = true\ndry_run = false\n'
                 '[ai_shorts]\nenabled = true\ncaption_style = "bold"\n')
    load_config(toml, environ={
        "STREAMCLIPPER_YOUTUBE_AI_TITLES": "true",
        "STREAMCLIPPER_YOUTUBE_DRY_RUN": "false",
        "STREAMCLIPPER_AI_SHORTS_ENABLED": "true",
        "STREAMCLIPPER_AI_SHORTS_WHISPER_MODEL": "small",
    })


def test_misspelt_settings_are_still_reported():
    with pytest.raises(ConfigError) as e:
        load_config(environ={"STREAMCLIPPER_YOUTUBE_AI_TITELS": "true"})
    assert "Unknown variable STREAMCLIPPER_YOUTUBE_AI_TITELS" in str(e.value)
