"""Shorts scheduler commands: schedule-shorts, shorts list/retry/skip/remove/overview/automation."""

from __future__ import annotations

import argparse
from typing import Any

from stream_clipper import paths


def _load(args: argparse.Namespace) -> Any:
    from stream_clipper import cli  # cli imports this module, so import it when called

    return cli._load(args)


def cmd_schedule_shorts(args: argparse.Namespace) -> int:
    import sqlite3

    from stream_clipper.shorts_scheduler_queue import ShortsSchedulerQueue

    if args.history is not None:
        store = None
        try:
            _load(args)
            store = ShortsSchedulerQueue(paths.shorts_scheduler_db())
            if args.history:
                job = store.get_job(args.history)
                if job is None:
                    print(f"No scheduler history for {args.history}.")
                    return 1
                print(
                    f"{job['video_id']}  {job['status']}  "
                    f"published={job['published_at']}  "
                    f"retry_attempts={job['retry_attempts']}  "
                    f"empty_attempts={job['empty_attempts']}"
                )
                if job["publish_at"]:
                    print(f"  publish_at: {job['publish_at']}")
                if job["last_error"]:
                    print(f"  last_error: {job['last_error']}")
                events = store.events(args.history, limit=1000)
            else:
                jobs = store.jobs(limit=1000)
                if not jobs:
                    print("Shorts scheduler history is empty.")
                for job in jobs:
                    detail = f"  {job['last_error']}" if job["last_error"] else ""
                    print(
                        f"{job['video_id']:<14} {job['status']:<14} "
                        f"empty={job['empty_attempts']} retry={job['retry_attempts']}"
                        f"{detail}"
                    )
                events = []
            from datetime import UTC, datetime

            for event in events:
                occurred = datetime.fromtimestamp(
                    event["occurred_at"], UTC,
                ).astimezone().isoformat(timespec="seconds")
                suffix = f" - {event['details']}" if event["details"] else ""
                print(f"{occurred}  {event['event']}{suffix}")
        except (OSError, sqlite3.Error) as exc:
            print(f"Shorts scheduler history could not be read: {exc}")
            return 1
        finally:
            if store is not None:
                store.close()
        return 0

    from stream_clipper.shorts_runner import run_scheduler

    cfg = _load(args)
    if args.max_videos is not None and args.max_videos < 0:
        print("--max-videos must be 0 (unlimited) or more.")
        return 2
    return run_scheduler(cfg, apply=args.apply, max_videos=args.max_videos,
                         video_ids=args.video)


STATUS_WORDS = {
    "queued": "new", "ready": "ready", "retry": "will retry", "waiting": "waiting",
    "scheduled": "scheduled", "manual_review": "needs review", "skipped": "skipped",
}


def _when(timestamp: float | None) -> str:
    from datetime import datetime

    if not timestamp:
        return "-"
    return datetime.fromtimestamp(timestamp).strftime("%d %b %H:%M")


def cmd_shorts(args: argparse.Namespace) -> int:
    import time
    from datetime import datetime

    from stream_clipper.shorts_scheduler_queue import (
        YTDLP_COOLDOWN_REASON_KEY,
        ShortsSchedulerQueue,
    )

    if args.action == "automation":
        return _cmd_automation(args)
    if args.action == "overview":
        return _cmd_overview(args)
    _load(args)
    with ShortsSchedulerQueue(paths.shorts_scheduler_db()) as store:
        if args.action == "list":
            jobs = store.jobs(limit=10_000, status=args.status)
            if not jobs:
                print("No Shorts in the scheduler queue" + (
                    f" with status {args.status}." if args.status else "."))
                return 0
            print(f"{'VIDEO':<13} {'STATUS':<13} {'TRIES':<6} {'NEXT TRY':<13} "
                  f"{'PUBLISH':<13} TITLE / LAST ERROR")
            for job in jobs:
                publish = "-"
                if job["publish_at"]:
                    publish = datetime.fromisoformat(
                        job["publish_at"].replace("Z", "+00:00"),
                    ).astimezone().strftime("%d %b %H:%M")
                due = job["next_attempt_at"] if job["status"] in {"retry", "waiting"} else 0
                title = job["title"] or job["video_title"] or ""
                print(f"{job['video_id']:<13} {STATUS_WORDS.get(job['status'], job['status']):<13} "
                      f"{job['retry_attempts']:<6} {_when(due):<13} {publish:<13} {title[:50]}")
                if job["last_error"] and job["status"] not in {"scheduled", "ready"}:
                    print(f"{'':<13} {job['last_error'][:110]}")
            counts = store.counts()
            print("\n" + ", ".join(f"{STATUS_WORDS.get(k, k)}: {v}"
                                   for k, v in sorted(counts.items())))
            return 0
        if args.action == "retry":
            if not args.all and not args.video_ids:
                print("Give one or more video IDs, or --all.")
                return 2
            queued = store.request_manual_retry(None if args.all else args.video_ids)
            for video_id in args.video_ids or []:
                if video_id not in queued:
                    job = store.get_job(video_id)
                    state = STATUS_WORDS.get(job["status"], job["status"]) if job else None
                    print(f"{video_id}: " + (f"not retried; it is {state}." if job
                                             else "not in the scheduler queue."))
            if not queued:
                print("Nothing to retry.")
                return 1 if args.video_ids else 0
            print(f"Queued for retry: {', '.join(queued)}.")
            print("They run after any new Shorts, without waiting for their backoff.")
            next_allowed = store.ytdlp_next_allowed()
            if next_allowed > time.time() + 20:
                reason = store.get_state(YTDLP_COOLDOWN_REASON_KEY) or "an earlier block"
                print(f"Note: yt-dlp is cooling down until {_when(next_allowed)} after "
                      f"{reason}. Until then transcripts come from the YouTube API, or the "
                      "retry waits.")
            print("Run `shortlark schedule-shorts --apply` to process them now, or let "
                  "the daily task do it. The run explains any wait (20 s gap, cooldown, "
                  "quota).")
            return 0
        if args.action == "skip":
            if store.skip(args.video_id):
                print(f"{args.video_id} will be left alone. `shorts retry {args.video_id}` "
                      "undoes this.")
                return 0
            print(f"{args.video_id} is not in the queue or is already scheduled.")
            return 1
        if args.action == "remove":
            if store.remove(args.video_id):
                print(f"Removed {args.video_id} and its history. If it is still an eligible "
                      "unlisted Short, the next run treats it as new.")
                return 0
            print(f"{args.video_id} is not in the scheduler queue.")
            return 1
    return 2


def _cmd_overview(args: argparse.Namespace) -> int:
    """Read the channel from YouTube (or the saved copy) and print what is where."""
    from stream_clipper.app_actions import shorts_overview_text

    print(shorts_overview_text(_load(args), refresh=not args.cached))
    return 0


def _cmd_automation(args: argparse.Namespace) -> int:
    from stream_clipper import automation

    try:
        if args.state == "on":
            automation.enable(args.time)
            print(f"Automatic scheduling is ON: every day at {args.time} (or as soon as the "
                  "PC is on, if that time was missed) Shortlark schedules your new "
                  "unlisted Shorts on YouTube.")
        elif args.state == "off":
            automation.disable()
            print("Automatic scheduling is OFF. Nothing changes on YouTube unless you run "
                  "the scheduler yourself.")
        else:
            print("Automatic scheduling is " + ("ON." if automation.is_enabled() else "OFF."))
    except automation.AutomationError as exc:
        print(exc)
        return 1
    return 0


def _print_youtube_quota_usage(client: Any) -> None:
    quota_exceeded = getattr(client, "project_quota_exceeded", False)
    get_usage = getattr(client, "quota_usage", None)
    usage = get_usage() if get_usage is not None else None
    if quota_exceeded:
        print(
            "YouTube reported quotaExceeded: the project's applicable daily quota is "
            "exhausted (0 remaining for requests using that quota)."
        )
    if usage is None:
        return
    from stream_clipper.youtube_quota import (
        DEFAULT_DAILY_QUOTA_UNITS,
        DEFAULT_DAILY_UPLOAD_CALLS,
    )

    print(
        f"App-local YouTube API tracking for {usage.quota_day} Pacific Time: "
        f"{usage.units_used:,}/{DEFAULT_DAILY_QUOTA_UNITS:,} default units recorded "
        "by this app (not the project total)."
    )
    if usage.calls_by_method:
        details = ", ".join(
            f"{method} {usage.calls_by_method[method]} call(s)/"
            f"{usage.units_by_method[method]:,} units"
            for method in sorted(usage.calls_by_method)
        )
        print(f"  By method: {details}")
    if usage.video_upload_calls:
        print(
            f"  Video uploads: {usage.video_upload_calls}/"
            f"{DEFAULT_DAILY_UPLOAD_CALLS} calls in the separate default upload bucket."
        )
    print(
        "  Project-wide remaining quota is unknown locally; tracking excludes other apps "
        "and usage before local tracking. Check Google Cloud Console for the project total."
    )
