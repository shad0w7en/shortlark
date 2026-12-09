"""The GUI-free actions behind the desktop app's buttons."""

from __future__ import annotations

import json

import pytest

from stream_clipper import app_actions, paths
from stream_clipper.config import Config, ConfigError


def test_settings_form_round_trip_writes_the_same_settings_without_secrets():
    cfg = Config()
    cfg.obs.port = 4460
    cfg.youtube.ai_titles = False
    form = app_actions.form_from_config(cfg)

    saved = app_actions.config_from_form(Config(), form)
    updates = app_actions.settings_env_updates(saved, form)

    assert saved.obs.port == 4460 and saved.youtube.ai_titles is False
    assert updates["STREAMCLIPPER_OBS_PORT"] == "4460"
    assert updates["STREAMCLIPPER_YOUTUBE_AI_TITLES"] == "false"
    assert updates["STREAMCLIPPER_CLIP_GAMEPLAY_RATIO"] == f"{cfg.clip.gameplay_ratio:.2f}"
    # Blank password and key fields keep the saved secrets: nothing is written for them.
    assert "STREAMCLIPPER_OBS_PASSWORD" not in updates
    assert "STREAMCLIPPER_YOUTUBE_AI_API_KEY" not in updates
    assert "STREAMCLIPPER_YOUTUBE_CLIENT_SECRET_FILE" not in updates


def test_typed_secrets_and_new_oauth_files_are_saved():
    form = app_actions.form_from_config(Config())
    form.password = "obs-pass"
    cfg = app_actions.config_from_form(Config(), form)

    updates = app_actions.settings_env_updates(cfg, form, oauth_override=True)

    assert updates["STREAMCLIPPER_OBS_PASSWORD"] == "obs-pass"
    assert updates["STREAMCLIPPER_YOUTUBE_CLIENT_SECRET_FILE"] == \
        str(paths.default_client_secret())


@pytest.mark.parametrize(("field", "value", "message"), [
    ("port", "forty", "OBS port must be a whole number"),
    ("shorts_gap_hours", "two", "Hours between Shorts must be a number."),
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
        "0 to review · upload queue: 0 waiting, 0 uploading, 0 failed"
    assert app_actions.upload_queue_text().endswith("The upload queue is empty.")
    assert app_actions.retry_failed_uploads() == 0


# ------------------------------------------------------------------- delete my data
def _signed_in_token(cfg: Config) -> None:
    path = cfg.token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"token": "ya29.a", "refresh_token": "1//r",
                                "client_id": "c", "client_secret": "s",
                                "scopes": ["https://www.googleapis.com/auth/youtube.upload"]}),
                    encoding="utf-8")


def test_delete_my_data_removes_everything_shortlark_keeps_but_nothing_on_youtube(monkeypatch):
    from stream_clipper import youtube
    from stream_clipper.queue_db import UploadQueue

    cfg = Config()
    _signed_in_token(cfg)
    with UploadQueue(paths.queue_db()) as q:
        done = q.add("a.mp4", "Uploaded", status="pending")
        q.mark_done(done, "vid1", "unlisted")
        waiting = q.add("b.mp4", "In review")
    monkeypatch.setattr(youtube, "load_credentials", lambda path: object())

    class Client:
        def __init__(self, creds):
            pass

        def access_token(self):
            return "ya29.fresh"

    monkeypatch.setattr(youtube, "YouTubeClient", Client)
    revoked, asked = [], []
    text = app_actions.delete_my_data(
        cfg, revoke_post=lambda url, body: revoked.append((url, body)) or 200,
        service_delete=lambda token: asked.append(token) or True)

    assert asked == ["ya29.fresh"]
    assert revoked == [("https://oauth2.googleapis.com/revoke", b"token=1%2F%2Fr")]
    assert not cfg.token_path().exists()
    with UploadQueue(paths.queue_db()) as q:
        assert q.get(done) is None and q.get(waiting) is not None
    assert "shortlark.in deleted" in text and "Nothing on YouTube was changed" in text


def test_delete_my_data_still_deletes_locally_when_shortlark_is_unreachable(monkeypatch):
    from stream_clipper import youtube

    cfg = Config()
    _signed_in_token(cfg)

    def offline(path):
        raise youtube.YouTubeError(youtube.TRANSIENT, "network", "offline")

    monkeypatch.setattr(youtube, "load_credentials", offline)
    text = app_actions.delete_my_data(cfg, revoke_post=lambda url, body: 400)

    assert not cfg.token_path().exists()
    assert "could not be reached" in text and "within 30 days" in text
    assert "myaccount.google.com" in text


def test_dashboard_loads_and_saves_settings_through_the_actions(monkeypatch):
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
        app.ai_titles.set(False)
        cfg = app.save_settings(show_message=False)

        assert cfg is not None and cfg.obs.port == 4471
        assert cfg.youtube.ai_titles is False
        assert 'STREAMCLIPPER_OBS_PORT="4471"' in paths.env_file().read_text()
        app._load_settings()
        assert app.port.get() == "4471"
    finally:
        root.destroy()
