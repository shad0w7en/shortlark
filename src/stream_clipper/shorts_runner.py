"""Run the Shorts scheduler once, for the command line, the desktop app and the daily task.

Takes the single-run lock, opens the YouTube client and the job queue, explains problems in
plain English and sends a Windows notification for failures, expired sign-in and Shorts
that need manual review.
"""

from __future__ import annotations

import sqlite3
import time

from stream_clipper import paths
from stream_clipper.config import Config, dry_run_active
from stream_clipper.log import get_logger
from stream_clipper.notify import Notifier
from stream_clipper.run_lock import AlreadyRunning, single_instance

log = get_logger("shorts_runner")
QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded"}


def scheduler_login_command(cfg: Config) -> str:
    return ("shortlark youtube-login --scheduler"
            if cfg.scheduler_uses_separate_project else "shortlark youtube-login")


def run_scheduler(
    cfg: Config,
    apply: bool,
    max_videos: int | None = None,
    notifier: Notifier | None = None,
    video_ids: list[str] | None = None,
) -> int:
    """Run once and return an exit code (0 = no failures). `video_ids` limits the run."""
    notifier = notifier or Notifier(cfg.general.notifications)
    if apply and dry_run_active(cfg.youtube):
        log.warning("step=run source=dry-run Dry run is on (youtube.dry_run), so this run "
                    "only previews: no Short is changed on YouTube.")
        print("Dry run is on: previewing only, nothing on YouTube is changed.")
        apply = False
    try:
        with single_instance(paths.shorts_scheduler_lock()):
            return _run(cfg, apply, max_videos, notifier, video_ids)
    except AlreadyRunning as exc:
        log.warning("step=run %s", exc)
        print(exc)
        return 1


def _run(cfg: Config, apply: bool, max_videos: int | None, notifier: Notifier,
         video_ids: list[str] | None = None) -> int:
    from stream_clipper import shorts_scheduler, youtube
    from stream_clipper.cli import _print_youtube_quota_usage
    from stream_clipper.shorts_scheduler_queue import ShortsSchedulerQueue

    client = None
    job_queue = None
    log.info("step=run Shorts scheduler started (%s).", "apply" if apply else "preview")
    try:
        client = youtube.YouTubeClient(youtube.load_credentials(
            cfg.scheduler_token_path(), login_command=scheduler_login_command(cfg),
        ))
        job_queue = ShortsSchedulerQueue(paths.shorts_scheduler_db())
        result = shorts_scheduler.run_schedule_job(
            cfg.youtube, client, job_queue=job_queue, apply=apply, max_videos=max_videos,
            video_ids=video_ids,
        )
    except youtube.YouTubeError as exc:
        if exc.kind == youtube.AUTH:
            message = f"YouTube sign-in problem: {exc}"
            notifier.notify("YouTube sign-in expired",
                            "Sign in to YouTube again in Shortlark. Shorts scheduling "
                            "is paused until you do.")
        elif exc.reason in QUOTA_REASONS:
            resume = shorts_scheduler._local(shorts_scheduler.next_pacific_midnight(time.time()))
            message = ("YouTube's daily API quota for this project is used up. The Shorts "
                       f"scheduler can continue after {resume} (midnight Pacific Time); "
                       "nothing else needs doing.")
        else:
            message = f"Shorts scheduler could not run: {exc}"
            notifier.notify("Shorts scheduler failed", str(exc))
        return _failed(message, client, _print_youtube_quota_usage)
    except shorts_scheduler.AIConfigError as exc:
        notifier.notify("Shorts scheduler needs attention", str(exc))
        return _failed(f"Shorts scheduler stopped: {exc}", client, _print_youtube_quota_usage)
    except (shorts_scheduler.SchedulerError, OSError, sqlite3.Error) as exc:
        notifier.notify("Shorts scheduler failed", str(exc))
        return _failed(f"Shorts scheduler could not run: {exc}", client,
                       _print_youtube_quota_usage)
    finally:
        if job_queue is not None:
            job_queue.close()
    _print_youtube_quota_usage(client)
    if getattr(result, "review_ids", None):
        count = len(result.review_ids)
        notifier.notify(
            f"{count} Short{'s' if count != 1 else ''} need{'' if count != 1 else 's'} review",
            "Open Shortlark, or run: shortlark shorts list --status manual_review",
        )
    log.info("step=run Shorts scheduler finished.")
    return 1 if result.failed else 0


def _failed(message: str, client, print_quota) -> int:
    log.error("step=run %s", message)
    print(message)
    if client is not None:
        print_quota(client)
    return 1
