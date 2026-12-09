"""What the desktop app's buttons do, without any GUI code.

The Tkinter dashboard and tray call these, and so will the next desktop app. Each function
does one job, raises the same errors the dashboard already handled, and returns plain text
or values for the screen to show.
"""

from __future__ import annotations

import io
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stream_clipper import paths
from stream_clipper.config import Config, ConfigError, validate
from stream_clipper.log import get_logger

log = get_logger("app_actions")


# --------------------------------------------------------------------------- files
def open_path(p: Path) -> None:
    if sys.platform == "win32":
        os.startfile(str(p))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])
    else:
        subprocess.Popen(["xdg-open", str(p)])


def import_client_secret(source: Path, target: Path) -> None:
    """Check a Google Desktop OAuth JSON and keep a private copy at `target`.
    Raises ClientSecretError or OSError."""
    from stream_clipper.youtube import check_client_secret

    check_client_secret(source)
    if source.resolve() != target.resolve():
        shutil.copy2(source, target)
        target.chmod(0o600)


def clips_folder(cfg: Config) -> Path:
    """The folder new Shorts are written to, made if needed. Raises OSError with advice
    when the replay folder is unknown and OBS is not running."""
    if cfg.paths.replay_dir:
        replay_dir = Path(cfg.paths.replay_dir)
    else:
        from stream_clipper.obs import ObsError, ObsSession
        try:
            replay_dir = Path(ObsSession.from_config(cfg).record_directory())
        except ObsError as exc:
            raise OSError("Start OBS or choose a replay folder in Setup and "
                          "settings before opening the clips folder.") from exc
    return cfg.output_dir_for(replay_dir)


# ------------------------------------------------------------------------ settings
@dataclass
class SettingsForm:
    """The values on the settings screen, as the user typed them."""

    host: str = ""
    port: str = ""
    password: str = ""
    facecam: str = ""
    replay_dir: str = ""
    ffmpeg: str = ""
    aspect: str = "9:16"
    split: float = 60.0                 # gameplay share in percent
    shorts_window_enabled: bool = True
    shorts_window_start: str = ""
    shorts_window_end: str = ""
    shorts_gap_hours: str = ""
    ai_titles: bool = True
    # AI Shorts: replays edited after the stream, then shown in Review
    ai_shorts_enabled: bool = False
    ai_process_when: str = "after_stream"
    ai_captions: bool = True
    ai_caption_style: str = "bold"
    ai_hook: bool = True
    ai_zooms: bool = True
    ai_language: str = "hi"
    ai_mic_track: str = "0"
    ai_game_track: str = "0"

AI_BOOLS = ("ai_shorts_enabled", "ai_captions", "ai_hook", "ai_zooms")


def form_from_config(cfg: Config) -> SettingsForm:
    """Fill the settings screen from saved settings. Secrets are never shown."""
    return SettingsForm(
        host=cfg.obs.host,
        port=str(cfg.obs.port),
        facecam=cfg.obs.facecam_source,
        replay_dir=cfg.paths.replay_dir,
        ffmpeg=cfg.paths.ffmpeg,
        aspect=cfg.clip.aspect_ratio,
        split=cfg.clip.gameplay_ratio * 100,
        shorts_window_enabled=cfg.youtube.shorts_window_enabled,
        shorts_window_start=cfg.youtube.shorts_window_start,
        shorts_window_end=cfg.youtube.shorts_window_end,
        shorts_gap_hours=str(cfg.youtube.shorts_gap_hours),
        ai_titles=cfg.youtube.ai_titles,
        ai_shorts_enabled=cfg.ai_shorts.enabled,
        ai_process_when=cfg.ai_shorts.process_when,
        ai_captions=cfg.ai_shorts.captions,
        ai_caption_style=cfg.ai_shorts.caption_style,
        ai_hook=cfg.ai_shorts.hook,
        ai_zooms=cfg.ai_shorts.zooms,
        ai_language=cfg.ai_shorts.language,
        ai_mic_track=str(cfg.ai_shorts.mic_track),
        ai_game_track=str(cfg.ai_shorts.game_track),
    )


def _truthy(value: object) -> bool:
    return value is True or str(value).strip().lower() in {"1", "true", "yes", "on"}


def config_from_form(cfg: Config, form: SettingsForm) -> Config:
    """Apply the form to `cfg` and validate it. Raises ConfigError in plain English."""
    try:
        cfg.obs.host = form.host.strip()
        cfg.obs.port = int(form.port.strip())
        cfg.obs.facecam_source = form.facecam.strip()
        cfg.paths.replay_dir = form.replay_dir.strip()
        cfg.paths.ffmpeg = form.ffmpeg.strip()
        cfg.clip.aspect_ratio = form.aspect
        cfg.clip.gameplay_ratio = form.split / 100
    except ValueError as exc:
        raise ConfigError([f"OBS port must be a whole number: {exc}"]) from None
    try:
        cfg.youtube.shorts_gap_hours = float(form.shorts_gap_hours.strip())
    except ValueError:
        raise ConfigError(["Hours between Shorts must be a number."]) from None
    cfg.youtube.shorts_window_enabled = form.shorts_window_enabled
    cfg.youtube.shorts_window_start = form.shorts_window_start.strip()
    cfg.youtube.shorts_window_end = form.shorts_window_end.strip()
    cfg.youtube.ai_titles = _truthy(form.ai_titles)
    a = cfg.ai_shorts
    a.enabled = _truthy(form.ai_shorts_enabled)
    a.captions = _truthy(form.ai_captions)
    a.hook = _truthy(form.ai_hook)
    a.zooms = _truthy(form.ai_zooms)
    a.process_when = str(form.ai_process_when).strip()
    a.caption_style = str(form.ai_caption_style).strip()
    a.language = str(form.ai_language).strip()
    try:
        a.mic_track = int(str(form.ai_mic_track).strip() or 0)
        a.game_track = int(str(form.ai_game_track).strip() or 0)
    except ValueError:
        raise ConfigError(["The OBS track numbers for AI Shorts must be whole numbers "
                           "(0 means none)."]) from None
    problems = validate(cfg)
    if problems:
        raise ConfigError(problems)
    return cfg


def settings_env_updates(cfg: Config, form: SettingsForm,
                         oauth_override: bool = False) -> dict[str, str]:
    """The .env lines to write for a validated config. Blank secrets keep the saved ones."""
    updates = {
        "STREAMCLIPPER_OBS_HOST": cfg.obs.host,
        "STREAMCLIPPER_OBS_PORT": str(cfg.obs.port),
        "STREAMCLIPPER_OBS_FACECAM_SOURCE": cfg.obs.facecam_source,
        "STREAMCLIPPER_PATHS_REPLAY_DIR": cfg.paths.replay_dir,
        "STREAMCLIPPER_PATHS_FFMPEG": cfg.paths.ffmpeg,
        "STREAMCLIPPER_CLIP_ASPECT_RATIO": cfg.clip.aspect_ratio,
        "STREAMCLIPPER_CLIP_GAMEPLAY_RATIO": f"{cfg.clip.gameplay_ratio:.2f}",
        "STREAMCLIPPER_YOUTUBE_SHORTS_WINDOW_ENABLED":
            str(cfg.youtube.shorts_window_enabled).lower(),
        "STREAMCLIPPER_YOUTUBE_SHORTS_WINDOW_START":
            cfg.youtube.shorts_window_start,
        "STREAMCLIPPER_YOUTUBE_SHORTS_WINDOW_END":
            cfg.youtube.shorts_window_end,
        "STREAMCLIPPER_YOUTUBE_SHORTS_GAP_HOURS":
            str(cfg.youtube.shorts_gap_hours),
        "STREAMCLIPPER_YOUTUBE_AI_TITLES": str(cfg.youtube.ai_titles).lower(),
        "STREAMCLIPPER_AI_SHORTS_ENABLED": str(cfg.ai_shorts.enabled).lower(),
        "STREAMCLIPPER_AI_SHORTS_PROCESS_WHEN": cfg.ai_shorts.process_when,
        "STREAMCLIPPER_AI_SHORTS_CAPTIONS": str(cfg.ai_shorts.captions).lower(),
        "STREAMCLIPPER_AI_SHORTS_CAPTION_STYLE": cfg.ai_shorts.caption_style,
        "STREAMCLIPPER_AI_SHORTS_HOOK": str(cfg.ai_shorts.hook).lower(),
        "STREAMCLIPPER_AI_SHORTS_ZOOMS": str(cfg.ai_shorts.zooms).lower(),
        "STREAMCLIPPER_AI_SHORTS_LANGUAGE": cfg.ai_shorts.language,
        "STREAMCLIPPER_AI_SHORTS_MIC_TRACK": str(cfg.ai_shorts.mic_track),
        "STREAMCLIPPER_AI_SHORTS_GAME_TRACK": str(cfg.ai_shorts.game_track),
    }
    if oauth_override:
        updates["STREAMCLIPPER_YOUTUBE_CLIENT_SECRET_FILE"] = \
            str(paths.default_client_secret())
    if form.password:
        updates["STREAMCLIPPER_OBS_PASSWORD"] = form.password
    return updates


# ----------------------------------------------------------------- checks and login
def doctor_report(cfg: Config) -> str:
    from stream_clipper.doctor import print_report, run_checks

    buf = io.StringIO()
    with redirect_stdout(buf):
        print_report(run_checks(cfg))
    return buf.getvalue()


def youtube_login(cfg: Config) -> tuple[str, dict[str, Any]]:
    """Browser sign-in, used for uploads.
    Returns the printed guidance and the chosen channel; raises on failure."""
    from stream_clipper.youtube import login

    buf = io.StringIO()
    with redirect_stdout(buf):
        channel = login(cfg.client_secret_path(), cfg.token_path(),
                        cfg.youtube.expected_channel)
    return buf.getvalue(), channel


def ffmpeg_found(path: str) -> bool:
    from stream_clipper.ffmpeg import find_ffmpeg

    return bool(find_ffmpeg(path))


def can_install_ffmpeg() -> bool:
    return bool(shutil.which("winget"))


def install_ffmpeg() -> bool:
    """Install FFmpeg with winget, without a console window. Raises OSError if winget
    cannot start; returns False if it ran but failed."""
    from stream_clipper.setup_wizard import WINGET_CMD

    result = subprocess.run(WINGET_CMD, check=False,
                            creationflags=0x08000000 if sys.platform == "win32" else 0)
    return result.returncode == 0


# ------------------------------------------------------------------- delete my data
GOOGLE_PERMISSIONS_URL = "https://myaccount.google.com/connections"
PRIVACY_EMAIL = "shadow7en@shortlark.in"


def delete_my_data(cfg: Config, revoke_post=None, service_delete=None) -> str:
    """Disconnect YouTube and delete the data Shortlark keeps, here and on shortlark.in.
    Returns what happened, in plain words. Videos and anything else on YouTube are not
    touched. `revoke_post` and `service_delete` exist for tests."""
    from stream_clipper import shortlark_service, youtube
    from stream_clipper.queue_db import UploadQueue

    token_path = cfg.token_path()
    lines: list[str] = []
    if token_path.is_file():
        server = "shortlark.in could not be reached"
        try:
            client = youtube.YouTubeClient(youtube.load_credentials(token_path))
            delete = service_delete or shortlark_service.delete_channel_data
            server = ("shortlark.in deleted your channel's name and usage counts"
                      if delete(client.access_token()) else
                      "shortlark.in did not confirm the deletion")
        except Exception as exc:
            log.warning("step=delete_data Could not ask shortlark.in to delete: %s", exc)
        lines.append(server + ".")
        revoked = youtube.revoke_saved_token(token_path, revoke_post)
        lines.append("Google withdrew Shortlark's access to your channel." if revoked else
                     "Google did not confirm withdrawing access; you can remove Shortlark "
                     f"at {GOOGLE_PERMISSIONS_URL}.")
        token_path.unlink(missing_ok=True)
        lines.append("Your YouTube sign-in was deleted from this PC.")
    else:
        lines.append("You were not signed in to YouTube on this PC.")
    q = UploadQueue(paths.queue_db())
    try:
        forgot = q.forget_youtube_data()
    finally:
        q.close()
    lines.append(f"Removed {forgot} uploaded Short(s) and their YouTube video IDs from "
                 "Shortlark's list. Your clip files are kept.")
    from stream_clipper.ai_jobs import open_existing

    jobs = open_existing(paths.queue_db())
    if jobs is not None:
        try:
            gone = jobs.forget()
        finally:
            jobs.close()
        lines.append(f"Forgot {gone} finished AI Shorts edit(s) (transcripts, titles and "
                     "history). Their video files are kept.")
    lines.append("Nothing on YouTube was changed or deleted: your videos, titles and "
                 "schedules stay as they are.")
    if not any("shortlark.in deleted" in line for line in lines):
        lines.append("Anything shortlark.in still keeps about your channel is deleted "
                     "automatically within 30 days. To have it deleted sooner, write to "
                     f"{PRIVACY_EMAIL}.")
    log.info("step=delete_data %s", " ".join(lines))
    return "\n".join(lines)


# ------------------------------------------------------------------------ upload queue
def upload_queue_text() -> str:
    """Every upload with its status. Raises OSError or sqlite3.Error."""
    from stream_clipper.queue_db import UploadQueue

    q = UploadQueue(paths.queue_db())
    try:
        jobs = q.list()
        lines = [f"#{j.id}  {j.status}  {j.title}\n    {j.clip_path}"
                 for j in jobs]
        counts = q.counts()
        summary = (f"{counts['review']} to review, {counts['pending']} approved and waiting, "
                   f"{counts['uploading']} uploading, {counts['done']} done, "
                   f"{counts['failed']} failed")
        return summary + "\n\n" + ("\n\n".join(lines) if lines else "The upload queue is empty.")
    finally:
        q.close()


def upload_queue_status() -> str:
    """One status line for the dashboard. Never raises."""
    from stream_clipper.queue_db import UploadQueue

    try:
        q = UploadQueue(paths.queue_db())
        try:
            counts = q.counts()
        finally:
            q.close()
        return (f"{counts['review']} to review · upload queue: {counts['pending']} waiting, "
                f"{counts['uploading']} uploading, {counts['failed']} failed")
    except (OSError, sqlite3.Error) as exc:
        return f"Upload queue unavailable: {exc}"


def retry_failed_uploads() -> int:
    """Put failed uploads back in the queue; returns how many. Raises OSError or
    sqlite3.Error."""
    from stream_clipper.queue_db import UploadQueue

    q = UploadQueue(paths.queue_db())
    try:
        return q.retry()
    finally:
        q.close()
