"""Command line interface. Run with no arguments for a menu."""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from dataclasses import fields
from pathlib import Path
from typing import Any

from stream_clipper import __version__, paths
from stream_clipper.config import SECTIONS, Config, ConfigError, load_config
from stream_clipper.log import get_logger, setup_logging

log = get_logger("cli")
SECRET_KEYS = {"obs.password", "youtube.ai_api_key"}


def _load(args: argparse.Namespace) -> Config:
    cfg = load_config(getattr(args, "config", None))
    setup_logging(cfg.general.log_level, paths.log_dir() / "stream-clipper.log")
    return cfg


# ---------------------------------------------------------------------------
def cmd_setup(args: argparse.Namespace) -> int:
    from stream_clipper.setup_wizard import run_wizard

    setup_logging("WARNING", paths.log_dir() / "stream-clipper.log")
    return run_wizard()


def cmd_doctor(args: argparse.Namespace) -> int:
    from stream_clipper.doctor import print_report, run_checks

    cfg = _load(args)
    print(f"Shortlark {__version__} doctor\n")
    return print_report(run_checks(cfg, check_youtube_online=not args.offline))


def cmd_run(args: argparse.Namespace) -> int:
    from stream_clipper.clipper import ClipError
    from stream_clipper.engine import wait_for_engine

    cfg = _load(args)
    stop = threading.Event()

    def _sig(*_a: object) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _sig)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _sig)
    try:
        engine = wait_for_engine(cfg, stop)
    except (ClipError, OSError) as exc:
        print(f"Cannot start: {exc}")
        return 1
    if engine is None:
        return 0
    engine.start()
    try:
        while not stop.wait(0.5):
            pass
    finally:
        print("\nStopping (finishing the current clip)...")
        engine.stop()
    return 0


def cmd_sources(args: argparse.Namespace) -> int:
    from stream_clipper.geometry import ItemTransform, map_source_box
    from stream_clipper.obs import ObsError, ObsSession

    cfg = _load(args)
    obs = ObsSession.from_config(cfg)
    try:
        scene, items = obs.scene_sources()
    except ObsError as exc:
        print(exc)
        return 1
    print(f"Live scene: {scene}\n")
    c = obs.client()
    try:
        for it in items:
            mark = "*" if it.get("sourceName") == cfg.obs.facecam_source else " "
            vis = "shown " if it.get("sceneItemEnabled", True) else "hidden"
            resp = c.get_scene_item_transform(it["scene"], it["sceneItemId"])
            t = ItemTransform.from_obs(getattr(resp, "scene_item_transform", {}) or {})
            b = map_source_box(t)
            where = f"x={b.x:.0f} y={b.y:.0f} {b.w:.0f}x{b.h:.0f}" if b else "no size"
            mirror = " mirrored" if t.scale_x < 0 or t.scale_y < 0 else ""
            print(f" {mark} [{vis}] {it['label']:<40} {where}{mirror}")
    finally:
        c.disconnect()
    print(f"\n* = your facecam source ('{cfg.obs.facecam_source}'). Positions are in "
          "the item's own scene; nested scenes are mapped when clipping.")
    snap = obs.snapshot()
    print(f"Snapshot now: {snap.describe()}")
    return 0


def cmd_youtube_login(args: argparse.Namespace) -> int:
    from stream_clipper.youtube import ClientSecretError, YouTubeError, login

    cfg = _load(args)
    if args.scheduler:
        if not cfg.scheduler_uses_separate_project:
            print(
                "A separate scheduler OAuth client is not configured. Set "
                "youtube.scheduler_client_secret_file or "
                "STREAMCLIPPER_YOUTUBE_SCHEDULER_CLIENT_SECRET_FILE first."
            )
            return 1
        try:
            login(
                cfg.scheduler_client_secret_path(), cfg.scheduler_token_path(),
                cfg.youtube.expected_channel, open_browser=not args.no_browser,
                role="Shorts scheduling",
            )
        except (ClientSecretError, YouTubeError) as exc:
            print(exc)
            return 1
        return 0

    try:
        login(cfg.client_secret_path(), cfg.token_path(), cfg.youtube.expected_channel,
              open_browser=not args.no_browser)
    except (ClientSecretError, YouTubeError) as exc:
        print(exc)
        return 1
    from stream_clipper.queue_db import UploadQueue
    from stream_clipper.uploader import KEY_AUTH_PAUSED

    q = UploadQueue(paths.queue_db())
    if q.get_state(KEY_AUTH_PAUSED):
        q.set_state(KEY_AUTH_PAUSED, None)
        print("Uploads that were waiting for login will resume.")
    q.close()
    return 0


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


def cmd_clip(args: argparse.Namespace) -> int:
    from stream_clipper.clipper import ClipError, Clipper
    from stream_clipper.obs import ObsSession
    from stream_clipper.queue_db import UploadQueue

    cfg = _load(args)
    src = Path(args.file)
    if not src.is_file():
        print(f"No such file: {src}")
        return 1
    snap = None if args.no_obs else ObsSession.from_config(cfg).snapshot()
    if snap is not None:
        print(f"OBS: {snap.describe()}")
    q = UploadQueue(paths.queue_db())
    try:
        clipper = Clipper(cfg, q)
        out_dir = Path(args.output) if args.output else cfg.output_dir_for(src.parent)
        res = clipper.process(src, snap, out_dir, upload=args.upload)
    except ClipError as exc:
        print(exc)
        return 1
    finally:
        q.close()
    print(f"Saved {res.output} ({res.plan.kind}: {res.plan.reason})")
    if res.job_id:
        print(f"Queued upload #{res.job_id}: {res.title} (uploads happen in 'run')")
    return 0


def cmd_queue(args: argparse.Namespace) -> int:
    from stream_clipper.queue_db import UploadQueue
    from stream_clipper.titles import build_metadata

    cfg = _load(args)
    q = UploadQueue(paths.queue_db())
    try:
        if args.action == "list":
            jobs = q.list(args.status)
            if not jobs:
                print("Queue is empty.")
            for j in jobs:
                extra = f" https://youtu.be/{j.video_id}" if j.video_id else ""
                err = f"\n      last error: {j.last_error}" if j.last_error and \
                    j.status != "done" else ""
                print(f"#{j.id:<4} {j.status:<9} tries={j.attempts:<2} {j.title}{extra}"
                      f"\n      {j.clip_path}{err}")
            c = q.counts()
            print(f"\n{c['pending']} pending, {c['done']} done, {c['failed']} failed")
        elif args.action == "retry":
            from stream_clipper.uploader import KEY_AUTH_PAUSED, KEY_LIMIT_UNTIL

            n = q.retry(args.id)
            if args.now:
                q.set_state(KEY_LIMIT_UNTIL, None)
                q.set_state(KEY_AUTH_PAUSED, None)
            print(f"{n} job(s) will be retried.")
        elif args.action == "add":
            from datetime import datetime

            p = Path(args.file)
            if not p.is_file():
                print(f"No such file: {p}")
                return 1
            when = datetime.fromtimestamp(p.stat().st_mtime, cfg.tz)
            meta = build_metadata(cfg.youtube, when, args.scene)
            title = args.title or meta.title
            jid = q.add(p.resolve(), title, meta.description, meta.tags, cfg.youtube.privacy)
            print(f"Queued #{jid}: {title}")
        elif args.action == "clear":
            n = q.clear(args.which)
            print(f"Removed {n} {args.which} job(s) from the queue (clip files untouched).")
    finally:
        q.close()
    return 0


def cmd_config(args: argparse.Namespace) -> int:
    cfg = _load(args)
    print(f"Config file: {cfg.config_file or '(none, using defaults)'}")
    print(f"App folder:  {paths.app_dir()}\n")
    for section in SECTIONS:
        obj = getattr(cfg, section)
        print(f"[{section}]")
        for f in fields(obj):
            key = f"{section}.{f.name}"
            val = getattr(obj, f.name)
            shown = ("********" if val else '""') if key in SECRET_KEYS else repr(val)
            print(f"  {f.name} = {shown}    # {cfg.sources.get(key, 'default')}")
    return 0


def cmd_tray(args: argparse.Namespace) -> int:
    from stream_clipper.gui import main as tray_main

    return tray_main([] if not getattr(args, "config", None) else ["--config", args.config])


# ---------------------------------------------------------------------------
MENU = [
    ("Run (watch for replays and upload)", ["run"]),
    ("Doctor (check everything)", ["doctor"]),
    ("Setup wizard", ["setup"]),
    ("Show OBS sources in the live scene", ["sources"]),
    ("Log in to YouTube", ["youtube-login"]),
    ("Show upload queue", ["queue", "list"]),
    ("Retry failed uploads", ["queue", "retry"]),
    ("Show effective settings", ["config"]),
    ("Tray app", ["tray"]),
]


def menu() -> int:
    print(f"Shortlark {__version__}")
    if not paths.env_file().exists() and not paths.default_config_file().exists():
        print("Looks like the first run. Choose 3 (Setup wizard) to get started.")
    for i, (label, _) in enumerate(MENU, 1):
        print(f"  {i}. {label}")
    print("  0. Quit")
    try:
        choice = input("Choose: ").strip()
    except (EOFError, KeyboardInterrupt):
        return 0
    if not choice.isdigit() or not 0 <= int(choice) <= len(MENU):
        print("Please type a number from the menu.")
        return 1
    if choice == "0":
        return 0
    rc = main(MENU[int(choice) - 1][1])
    if getattr(sys, "frozen", False):  # keep a double-clicked .exe window open
        input("\nPress Enter to close.")
    return rc


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="shortlark",
                                description="OBS replay buffer -> vertical YouTube Shorts.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--config", help="path to config.toml")
    sub = p.add_subparsers(dest="command")

    sub.add_parser("setup", help="guided setup wizard").set_defaults(func=cmd_setup)
    d = sub.add_parser("doctor", help="check FFmpeg, OBS, folders, YouTube and the queue")
    d.add_argument("--offline", action="store_true", help="don't contact YouTube")
    d.set_defaults(func=cmd_doctor)
    sub.add_parser("run", help="watch for replays, clip and upload").set_defaults(func=cmd_run)
    sub.add_parser("sources", help="list sources in the live OBS scene").set_defaults(
        func=cmd_sources)
    yl = sub.add_parser("youtube-login", help="log in and choose the channel")
    yl.add_argument("--no-browser", action="store_true", help="print the URL instead")
    yl.add_argument(
        "--scheduler", action="store_true",
        help="log in with the separate Shorts scheduler OAuth project",
    )
    yl.set_defaults(func=cmd_youtube_login)

    ss = sub.add_parser(
        "schedule-shorts",
        help="preview metadata and schedule eligible unlisted Shorts (use --apply to write)",
    )
    ss.add_argument("--apply", action="store_true",
                    help="write title, description and publish schedule to YouTube")
    ss.add_argument(
        "--max-videos", type=int,
        help="optional per-run cap; 0 means process all eligible Shorts",
    )
    ss.add_argument(
        "--video", action="append", metavar="VIDEO_ID",
        help="only handle this Short (repeat for more); uses its saved preview text",
    )
    ss.add_argument(
        "--history", nargs="?", const="", metavar="VIDEO_ID",
        help="show scheduler job status; include a video ID to show its event history",
    )
    ss.set_defaults(func=cmd_schedule_shorts)

    sh = sub.add_parser("shorts", help="list, retry, skip or remove scheduler jobs; "
                                       "turn daily automation on or off")
    shs = sh.add_subparsers(dest="action", required=True)
    shl = shs.add_parser("list", help="show every Short in the scheduler queue")
    shl.add_argument("--status", choices=["queued", "ready", "retry", "waiting", "scheduled",
                                          "manual_review", "skipped"])
    shr = shs.add_parser("retry", help="retry waiting or failed Shorts now")
    shr.add_argument("video_ids", nargs="*", metavar="VIDEO_ID")
    shr.add_argument("--all", action="store_true", help="every waiting or failed Short")
    shs.add_parser("skip", help="leave one Short alone").add_argument("video_id")
    shs.add_parser("remove", help="forget one Short and its history").add_argument("video_id")
    sha = shs.add_parser("automation", help="daily automatic scheduling")
    sha.add_argument("state", choices=["on", "off", "status"])
    sha.add_argument("--time", default="09:00", help="daily start time, HH:MM (default 09:00)")
    sh.set_defaults(func=cmd_shorts)

    c = sub.add_parser("clip", help="make a Short from one file")
    c.add_argument("file")
    c.add_argument("--no-obs", action="store_true", help="don't ask OBS for the layout")
    c.add_argument("--output", help="output folder")
    up = c.add_mutually_exclusive_group()
    up.add_argument("--upload", dest="upload", action="store_true", default=None,
                    help="queue for upload")
    up.add_argument("--no-upload", dest="upload", action="store_false", help="don't upload")
    c.set_defaults(func=cmd_clip)

    q = sub.add_parser("queue", help="manage the upload queue")
    qs = q.add_subparsers(dest="action", required=True)
    ql = qs.add_parser("list")
    ql.add_argument("--status", choices=["pending", "uploading", "done", "failed"])
    qr = qs.add_parser("retry", help="retry failed jobs (or one job id)")
    qr.add_argument("id", nargs="?", type=int)
    qr.add_argument("--now", action="store_true", help="also lift limit/login pauses")
    qa = qs.add_parser("add", help="queue an existing video file")
    qa.add_argument("file")
    qa.add_argument("--title")
    qa.add_argument("--scene", help="scene name used for {scene}/{game}")
    qc = qs.add_parser("clear", help="remove finished jobs from the list")
    qc.add_argument("which", nargs="?", default="done",
                    choices=["done", "failed", "pending", "all"])
    q.set_defaults(func=cmd_queue)

    sub.add_parser("config", help="show effective settings and where each came from") \
        .set_defaults(func=cmd_config)
    sub.add_parser("tray", help="system tray app").set_defaults(func=cmd_tray)
    return p


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdout, sys.stderr):  # channel names with emoji on a cp1252 console
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
    if not argv:
        return menu()
    args = build_parser().parse_args(argv)
    if not getattr(args, "func", None):
        build_parser().print_help()
        return 0
    try:
        return int(args.func(args) or 0)
    except ConfigError as exc:
        print(exc)
        print("\nFix these and run again ('shortlark config' shows current values).")
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
