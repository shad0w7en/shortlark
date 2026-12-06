"""The GUI-free actions behind the desktop app's buttons."""

from __future__ import annotations

import json

import pytest

from stream_clipper import app_actions, paths
from stream_clipper.config import Config, ConfigError


def test_settings_form_round_trip_writes_the_same_settings_without_secrets():
    cfg = Config()
    cfg.obs.port = 4460
    cfg.youtube.shorts_max_videos = 0
    form = app_actions.form_from_config(cfg)

    saved = app_actions.config_from_form(Config(), form)
    updates = app_actions.settings_env_updates(saved, form)

    assert saved.obs.port == 4460 and saved.youtube.shorts_max_videos == 0
    assert updates["STREAMCLIPPER_OBS_PORT"] == "4460"
    assert updates["STREAMCLIPPER_YOUTUBE_SHORTS_MAX_VIDEOS"] == "0"
    assert updates["STREAMCLIPPER_CLIP_GAMEPLAY_RATIO"] == f"{cfg.clip.gameplay_ratio:.2f}"
    # Blank password and key fields keep the saved secrets: nothing is written for them.
    assert "STREAMCLIPPER_OBS_PASSWORD" not in updates
    assert "STREAMCLIPPER_YOUTUBE_AI_API_KEY" not in updates
    assert "STREAMCLIPPER_YOUTUBE_CLIENT_SECRET_FILE" not in updates


def test_typed_secrets_and_new_oauth_files_are_saved():
    form = app_actions.form_from_config(Config())
    form.password, form.ai_api_key = "obs-pass", "  key-123  "
    cfg = app_actions.config_from_form(Config(), form)

    updates = app_actions.settings_env_updates(cfg, form, oauth_override=True,
                                               scheduler_oauth_override=True)

    assert updates["STREAMCLIPPER_OBS_PASSWORD"] == "obs-pass"
    assert updates["STREAMCLIPPER_YOUTUBE_AI_API_KEY"] == "key-123"
    assert updates["STREAMCLIPPER_YOUTUBE_CLIENT_SECRET_FILE"] == \
        str(paths.default_client_secret())
    assert updates["STREAMCLIPPER_YOUTUBE_SCHEDULER_CLIENT_SECRET_FILE"] == \
        str(paths.default_scheduler_client_secret())


@pytest.mark.parametrize(("field", "value", "message"), [
    ("port", "forty", "OBS port must be a whole number"),
    ("shorts_gap_hours", "two", "Hours between Shorts must be a number."),
    ("shorts_max_videos", "ten", "Maximum videos per run must be a whole number."),
])
def test_bad_form_values_are_explained(field, value, message):
    form = app_actions.form_from_config(Config())
    setattr(form, field, value)
    with pytest.raises(ConfigError, match=message):
        app_actions.config_from_form(Config(), form)


def test_client_secret_is_checked_then_copied(tmp_path):
    source, target = tmp_path / "download.json", tmp_path / "app" / "client_secret.json"
    target.parent.mkdir()
    source.write_text(json.dumps({"installed": {
        "client_id": "id", "client_secret": "s", "redirect_uris": ["http://localhost"],
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
    }}))

    app_actions.import_client_secret(source, target)

    assert target.read_text() == source.read_text()


def test_web_client_secret_is_refused(tmp_path):
    from stream_clipper.youtube import ClientSecretError

    source = tmp_path / "web.json"
    source.write_text(json.dumps({"web": {"client_id": "id"}}))
    with pytest.raises(ClientSecretError):
        app_actions.import_client_secret(source, tmp_path / "copy.json")
    assert not (tmp_path / "copy.json").exists()


def test_upload_queue_texts_and_retry_on_an_empty_queue():
    assert app_actions.upload_queue_status() == \
        "Upload queue: 0 pending, 0 uploading, 0 failed"
    assert app_actions.upload_queue_text().endswith("The upload queue is empty.")
    assert app_actions.retry_failed_uploads() == 0


def test_shorts_history_text_on_an_empty_queue():
    assert "No Shorts scheduler jobs have been recorded." in app_actions.shorts_history_text()


def test_scheduler_errors_become_text_not_crashes(monkeypatch):
    from stream_clipper import shorts_runner

    def boom(_cfg, apply):
        print("partial output")
        raise RuntimeError("disk full")

    monkeypatch.setattr(shorts_runner, "run_scheduler", boom)
    text = app_actions.run_shorts_scheduler(Config(), apply=False)
    assert "partial output" in text and "Shorts scheduler could not run: disk full" in text


def test_dashboard_loads_and_saves_settings_through_the_actions(monkeypatch):
    monkeypatch.setenv("STREAMCLIPPER_YOUTUBE_SHORTS_HELP_LINE", "false")  # set elsewhere
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display for Tk")
    root.withdraw()
    from stream_clipper.gui import DashboardApp

    monkeypatch.setattr(DashboardApp, "_refresh_queue", lambda self: None)
    try:
        app = DashboardApp(root)
        app.port.set("4471")
        app.shorts_max_videos.set("0")
        cfg = app.save_settings(show_message=False)

        assert cfg is not None and cfg.obs.port == 4471
        assert cfg.youtube.shorts_max_videos == 0
        # the classic window has no switch for it, so it keeps the saved choice
        assert 'STREAMCLIPPER_YOUTUBE_SHORTS_HELP_LINE="false"' in paths.env_file().read_text()
        assert 'STREAMCLIPPER_OBS_PORT="4471"' in paths.env_file().read_text()
        app._load_settings()
        assert app.port.get() == "4471"
    finally:
        root.destroy()
