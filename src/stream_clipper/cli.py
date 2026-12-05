"""Command line interface. Run with no arguments for a menu."""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from dataclasses import fields
from pathlib import Path

from stream_clipper import __version__, paths
from stream_clipper.cli_shorts import (
    STATUS_WORDS,
    _cmd_automation,
    _print_youtube_quota_usage,
    _when,
    cmd_schedule_shorts,
    cmd_shorts,
)
from stream_clipper.config import SECTIONS, Config, ConfigError, load_config
from stream_clipper.log import get_logger, setup_logging

__all__ = ["STATUS_WORDS", "_cmd_automation", "_print_youtube_quota_usage", "_when",
           "cmd_schedule_shorts", "cmd_shorts", "main"]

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
