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
    shorts_cutoff: str = ""
    shorts_max_videos: str = ""
    shorts_window_enabled: bool = True
    shorts_window_start: str = ""
    shorts_window_end: str = ""
    shorts_gap_hours: str = ""
    ai_provider: str = ""
    ai_model: str = ""
    ai_api_key: str = ""
    # AI Shorts. None = not on this form (the tray dashboard): keep the saved value.
    ai_shorts_enabled: bool | None = None
    ai_shorts_live: bool | None = None    # process during the stream instead of after it
    ai_shorts_review: bool | None = None  # review each Short before it is uploaded
    ai_shorts_gap_hours: str | None = None
    ai_shorts_window_start: str | None = None
    ai_shorts_window_end: str | None = None
    ai_shorts_mic_track: str | None = None
    ai_shorts_game_track: str | None = None
    ai_shorts_captions: bool | None = None
    ai_shorts_hook: bool | None = None
    ai_shorts_output_dir: str | None = None   # "" = the default folder on the Desktop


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
        shorts_cutoff=cfg.youtube.shorts_cutoff_date,
        shorts_max_videos=str(cfg.youtube.shorts_max_videos),
        shorts_window_enabled=cfg.youtube.shorts_window_enabled,
        shorts_window_start=cfg.youtube.shorts_window_start,
        shorts_window_end=cfg.youtube.shorts_window_end,
        shorts_gap_hours=str(cfg.youtube.shorts_gap_hours),
        ai_provider=cfg.youtube.ai_provider,
        ai_model=cfg.youtube.ai_model,
        ai_shorts_enabled=cfg.ai_shorts.enabled,
        ai_shorts_live=cfg.ai_shorts.process_when == "live",
        ai_shorts_review=cfg.ai_shorts.review_before_upload,
        ai_shorts_gap_hours=str(cfg.ai_shorts.gap_hours),
        ai_shorts_window_start=cfg.ai_shorts.window_start,
        ai_shorts_window_end=cfg.ai_shorts.window_end,
        ai_shorts_mic_track=str(cfg.ai_shorts.mic_track),
        ai_shorts_game_track=str(cfg.ai_shorts.game_track),
        ai_shorts_captions=cfg.ai_shorts.captions,
        ai_shorts_hook=cfg.ai_shorts.hook,
        ai_shorts_output_dir=cfg.ai_shorts.output_dir,
    )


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
    try:
        cfg.youtube.shorts_max_videos = int(form.shorts_max_videos.strip())
    except ValueError:
        raise ConfigError(["Maximum videos per run must be a whole number."]) from None
    cfg.youtube.shorts_cutoff_date = form.shorts_cutoff.strip()
    cfg.youtube.shorts_window_enabled = form.shorts_window_enabled
    cfg.youtube.shorts_window_start = form.shorts_window_start.strip()
    cfg.youtube.shorts_window_end = form.shorts_window_end.strip()
    cfg.youtube.ai_provider = form.ai_provider.strip()
    cfg.youtube.ai_model = form.ai_model.strip()
    if form.ai_api_key.strip():
        cfg.youtube.ai_api_key = form.ai_api_key.strip()
    _apply_ai_shorts(cfg, form)
    problems = validate(cfg)
    if problems:
        raise ConfigError(problems)
    return cfg


def _apply_ai_shorts(cfg: Config, form: SettingsForm) -> None:
    a = cfg.ai_shorts
    try:
        if form.ai_shorts_gap_hours is not None:
            a.gap_hours = float(str(form.ai_shorts_gap_hours).strip())
    except ValueError:
        raise ConfigError(["AI Shorts: hours between Shorts must be a number."]) from None
    try:
        if form.ai_shorts_mic_track is not None:
            a.mic_track = int(str(form.ai_shorts_mic_track).strip())
        if form.ai_shorts_game_track is not None:
            a.game_track = int(str(form.ai_shorts_game_track).strip())
    except ValueError:
        raise ConfigError(["AI Shorts: audio tracks must be whole numbers."]) from None
    if form.ai_shorts_enabled is not None:
        a.enabled = bool(form.ai_shorts_enabled)
    if form.ai_shorts_output_dir is not None:
        a.output_dir = str(form.ai_shorts_output_dir).strip()
    if form.ai_shorts_live is not None:
        a.process_when = "live" if form.ai_shorts_live else "after_stream"
    if form.ai_shorts_review is not None:
        a.review_before_upload = bool(form.ai_shorts_review)
    if form.ai_shorts_window_start is not None:
        a.window_start = form.ai_shorts_window_start.strip()
    if form.ai_shorts_window_end is not None:
        a.window_end = form.ai_shorts_window_end.strip()
    if form.ai_shorts_captions is not None:
        a.captions = bool(form.ai_shorts_captions)
    if form.ai_shorts_hook is not None:
        a.hook = bool(form.ai_shorts_hook)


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
        "STREAMCLIPPER_YOUTUBE_SHORTS_CUTOFF_DATE":
            cfg.youtube.shorts_cutoff_date,
        "STREAMCLIPPER_YOUTUBE_SHORTS_MAX_VIDEOS":
            str(cfg.youtube.shorts_max_videos),
        "STREAMCLIPPER_YOUTUBE_SHORTS_WINDOW_ENABLED":
            str(cfg.youtube.shorts_window_enabled).lower(),
        "STREAMCLIPPER_YOUTUBE_SHORTS_WINDOW_START":
            cfg.youtube.shorts_window_start,
        "STREAMCLIPPER_YOUTUBE_SHORTS_WINDOW_END":
            cfg.youtube.shorts_window_end,
        "STREAMCLIPPER_YOUTUBE_SHORTS_GAP_HOURS":
            str(cfg.youtube.shorts_gap_hours),
        "STREAMCLIPPER_YOUTUBE_AI_PROVIDER": cfg.youtube.ai_provider,
        "STREAMCLIPPER_YOUTUBE_AI_MODEL": cfg.youtube.ai_model,
    }
    if cfg.ai_shorts.enabled or _env_has_ai_shorts():
        updates |= _ai_shorts_env(cfg)
    if oauth_override:
        updates["STREAMCLIPPER_YOUTUBE_CLIENT_SECRET_FILE"] = \
            str(paths.default_client_secret())
    if form.password:
        updates["STREAMCLIPPER_OBS_PASSWORD"] = form.password
    if form.ai_api_key.strip():
        updates["STREAMCLIPPER_YOUTUBE_AI_API_KEY"] = form.ai_api_key.strip()
    return updates


AI_SHORTS_ENV = "STREAMCLIPPER_AI_SHORTS_"


def _env_has_ai_shorts() -> bool:
    """AI Shorts lines are only written once the feature is used, so a .env saved with it
    off still works if the user goes back to v1.3.0 (which rejects unknown names)."""
    from dotenv import dotenv_values

    env = paths.env_file()
    return env.is_file() and any(k.startswith(AI_SHORTS_ENV) for k in dotenv_values(env))


def _ai_shorts_env(cfg: Config) -> dict[str, str]:
    a = cfg.ai_shorts
    return {
        "STREAMCLIPPER_AI_SHORTS_ENABLED": str(a.enabled).lower(),
        "STREAMCLIPPER_AI_SHORTS_PROCESS_WHEN": a.process_when,
        "STREAMCLIPPER_AI_SHORTS_REVIEW_BEFORE_UPLOAD": str(a.review_before_upload).lower(),
        "STREAMCLIPPER_AI_SHORTS_GAP_HOURS": str(a.gap_hours),
        "STREAMCLIPPER_AI_SHORTS_WINDOW_START": a.window_start,
        "STREAMCLIPPER_AI_SHORTS_WINDOW_END": a.window_end,
        "STREAMCLIPPER_AI_SHORTS_MIC_TRACK": str(a.mic_track),
        "STREAMCLIPPER_AI_SHORTS_GAME_TRACK": str(a.game_track),
        "STREAMCLIPPER_AI_SHORTS_CAPTIONS": str(a.captions).lower(),
        "STREAMCLIPPER_AI_SHORTS_HOOK": str(a.hook).lower(),
        "STREAMCLIPPER_AI_SHORTS_OUTPUT_DIR": a.output_dir,
    }


# ----------------------------------------------------------------- checks and login
def doctor_report(cfg: Config) -> str:
    from stream_clipper.doctor import print_report, run_checks

    buf = io.StringIO()
    with redirect_stdout(buf):
        print_report(run_checks(cfg))
    return buf.getvalue()


def youtube_login(cfg: Config) -> tuple[str, dict[str, Any]]:
    """Browser sign-in, used for uploads and scheduling.
    Returns the printed guidance and the chosen channel; raises on failure."""
    from stream_clipper.youtube import login

    buf = io.StringIO()
    with redirect_stdout(buf):
        channel = login(cfg.client_secret_path(), cfg.token_path(),
                        cfg.youtube.expected_channel)
    return buf.getvalue(), channel


def resume_uploads(now: float) -> bool:
    """Lift an upload pause and try waiting clips and AI Shorts now (Try uploads now, or a
    new sign-in). If YouTube still refuses, they pause again. True if anything waited."""
    from stream_clipper.ai_jobs import open_existing
    from stream_clipper.queue_db import UploadQueue
    from stream_clipper.uploader import resume_paused_uploads

    uploads = UploadQueue(paths.queue_db())
    try:
        resumed = resume_paused_uploads(uploads, now)
    finally:
        uploads.close()
    jobs = open_existing(paths.queue_db())
    if jobs is not None:
        try:
            resumed = jobs.resume_upload_waits(now) > 0 or resumed
        finally:
            jobs.close()
    return resumed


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


# -------------------------------------------------------------------- Shorts scheduler
def run_shorts_scheduler(cfg: Config, apply: bool) -> str:
    """Run the scheduler once and return everything it printed. Never raises."""
    output = io.StringIO()
    try:
        from stream_clipper.shorts_runner import run_scheduler

        with redirect_stdout(output):
            run_scheduler(cfg, apply=apply)
    except Exception as exc:
        log.exception("Shorts scheduler failed in the desktop UI")
        output.write(f"\nShorts scheduler could not run: {exc}\n")
    return output.getvalue().strip() or "Scheduler finished without output."


def format_shorts_history(store, video_id: str | None = None) -> str:
    from datetime import UTC, datetime

    counts = store.counts()
    lines = [
        "Queue order: new Shorts first, prepared jobs next, retries last.",
        "Retries continue when there are no new due Shorts.",
    ]
    if counts:
        lines.append(
            "Counts: " + ", ".join(
                f"{status}={count}" for status, count in sorted(counts.items())
            )
        )
    if video_id:
        job = store.get_job(video_id)
        if job is None:
            return "\n".join([*lines, f"No saved scheduler history for {video_id}."])
        jobs = [job]
    else:
        jobs = store.jobs(limit=1000)
        if not jobs:
            return "\n".join([*lines, "No Shorts scheduler jobs have been recorded."])

    for job in jobs:
        lines.append(
            f"\n{job['video_id']}  {job['status']}  "
            f"empty_attempts={job['empty_attempts']}  "
            f"retry_attempts={job['retry_attempts']}"
        )
        if job["publish_at"]:
            lines.append(f"  publish_at: {job['publish_at']}")
        if job["transcript_source"]:
            lines.append(f"  transcript_source: {job['transcript_source']}")
        if job["last_error"]:
            lines.append(f"  last_error: {job['last_error']}")
        events = store.events(job["video_id"], limit=1000 if video_id else 5)
        for event in events:
            occurred = datetime.fromtimestamp(
                event["occurred_at"], UTC,
            ).astimezone().isoformat(timespec="seconds")
            detail = f" - {event['details']}" if event["details"] else ""
            lines.append(f"  {occurred}  {event['event']}{detail}")
    return "\n".join(lines)


def shorts_history_text(video_id: str | None = None) -> str:
    """History of one Short or all of them, or a plain error message. Never raises."""
    from stream_clipper.shorts_scheduler_queue import ShortsSchedulerQueue

    store = None
    try:
        store = ShortsSchedulerQueue(paths.shorts_scheduler_db())
        return format_shorts_history(store, video_id)
    except (OSError, sqlite3.Error) as exc:
        return f"Could not read Shorts scheduler history: {exc}"
    finally:
        if store is not None:
            store.close()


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
        summary = (f"{counts['pending']} pending, {counts['uploading']} uploading, "
                   f"{counts['done']} done, {counts['failed']} failed")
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
        return (f"Upload queue: {counts['pending']} pending, {counts['uploading']} uploading, "
                f"{counts['failed']} failed")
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
