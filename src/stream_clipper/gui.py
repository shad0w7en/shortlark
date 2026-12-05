"""System tray app for non-technical users (pip install "stream-clipper[gui]").

A small icon next to the clock with: Start/Stop, Open clips folder, Check setup (doctor),
Upload queue, Retry failed uploads, Log in to YouTube, Edit settings, Open log, Quit.
Toasts tell you when a Short is ready. The icon turns green while watching.
"""

from __future__ import annotations

import argparse
import io
import os
import queue
import shutil
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable
from contextlib import redirect_stdout
from pathlib import Path

from stream_clipper import APP_NAME, __version__, paths
from stream_clipper.config import Config, ConfigError, example_toml, load_config, validate
from stream_clipper.log import get_logger, setup_logging

log = get_logger("gui")


def _format_shorts_history(store, video_id: str | None = None) -> str:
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


def open_path(p: Path) -> None:
    if sys.platform == "win32":
        os.startfile(str(p))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])
    else:
        subprocess.Popen(["xdg-open", str(p)])


def make_icon(active: bool):
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((10, 2, 54, 62), radius=10,
                        fill=(46, 160, 67, 255) if active else (110, 110, 110, 255))
    d.polygon([(25, 20), (25, 44), (44, 32)], fill=(255, 255, 255, 255))
    return img


class TrayApp:
    def __init__(self, config_path: str | None = None):
        import pystray

        self.pystray = pystray
        self.config_path = config_path
        self.engine = None
        self._starting: threading.Event | None = None
        self.status = "Stopped"
        self._ui: queue.Queue[Callable[[], None]] = queue.Queue()
        self.icon = pystray.Icon("stream-clipper", make_icon(False), APP_NAME, self._menu())

    # ---- helpers ------------------------------------------------------------
    def _cfg(self) -> Config | None:
        try:
            cfg = load_config(self.config_path)
            setup_logging(cfg.general.log_level, paths.log_dir() / "stream-clipper.log",
                          console=False)
            return cfg
        except ConfigError as exc:
            self.show_text("Settings problem", str(exc))
            return None

    def _set_status(self, text: str, active: bool | None = None) -> None:
        self.status = text
        try:
            self.icon.title = f"{APP_NAME}: {text}"[:120]
            if active is not None:
                self.icon.icon = make_icon(active)
            self.icon.update_menu()
        except Exception as exc:  # some backends can't update menus; never crash for it
            log.debug("Tray update failed: %s", exc)

    def _menu(self):
        Item, Menu = self.pystray.MenuItem, self.pystray.Menu
        return Menu(
            Item(lambda _i: f"{APP_NAME} {__version__}: {self.status}", None, enabled=False),
            Menu.SEPARATOR,
            Item(lambda _i: "Stop watching" if self.engine else "Start watching",
                 self.toggle, default=True),
            Item("Open clips folder", self.open_clips),
            Menu.SEPARATOR,
            Item("Check setup (doctor)", self.doctor),
            Item("Upload queue", self.show_queue),
            Item("Retry failed uploads", self.retry_failed),
            Item("Log in to YouTube", self.youtube_login),
            Menu.SEPARATOR,
            Item("Edit settings", self.edit_settings),
            Item("Open log", lambda: open_path(paths.log_dir() / "stream-clipper.log")),
            Item("Quit", self.quit),
            Menu.SEPARATOR,
            Item("Created by YT/Shadow7en", None, enabled=False),
        )

    def show_text(self, title: str, text: str) -> None:
        def build() -> None:
            import tkinter as tk
            from tkinter import scrolledtext

            win = tk.Toplevel(self.root)
            win.title(f"{APP_NAME} - {title}")
            win.geometry("760x460")
            box = scrolledtext.ScrolledText(win, wrap="word", font=("Consolas", 10))
            box.insert("1.0", text)
            box.configure(state="disabled")
            box.pack(fill="both", expand=True)
            tk.Button(win, text="Close", command=win.destroy).pack(pady=6)
            win.lift()
            win.focus_force()
        self._ui.put(build)

    def _background(self, fn: Callable[[], None]) -> None:
        threading.Thread(target=fn, daemon=True).start()

    # ---- actions --------------------------------------------------------------
    def toggle(self, *_a: object) -> None:
        if self.engine is None and self._starting is not None and not self._starting.is_set() \
                and self.status in ("Starting...", "Waiting for OBS..."):
            self._starting.set()  # cancel waiting for OBS
            return
        if self.engine:
            self._set_status("Stopping...")
            eng, self.engine = self.engine, None
            self._background(lambda: (eng.stop(), self._set_status("Stopped", False)))
            return
        self._background(self._start)

    def _start(self) -> None:
        from stream_clipper.clipper import ClipError
        from stream_clipper.engine import wait_for_engine

        cfg = self._cfg()
        if cfg is None:
            return
        self._set_status("Starting...")
        self._starting = threading.Event()
        try:
            eng = wait_for_engine(cfg, self._starting,
                                  on_wait=lambda _m: self._set_status("Waiting for OBS..."))
            if eng is None:
                self._set_status("Stopped", False)
                return
            eng.start()
        except (ClipError, OSError) as exc:
            self._set_status("Stopped", False)
            self.show_text("Could not start", f"{exc}\n\nTry 'Check setup (doctor)'.")
            return
        self.engine = eng
        self._set_status(f"Watching {eng.replay_dir}", True)

    def open_clips(self, *_a: object) -> None:
        if self.engine:
            open_path(self.engine.output_dir)
            return
        cfg = self._cfg()
        if cfg and (cfg.paths.output_dir or cfg.paths.replay_dir):
            out = cfg.output_dir_for(Path(cfg.paths.replay_dir or "."))
            out.mkdir(parents=True, exist_ok=True)
            open_path(out)
        else:
            self.show_text("Clips folder", "Start watching first so the folder is known.")

    def doctor(self, *_a: object) -> None:
        def work() -> None:
            from stream_clipper.doctor import print_report, run_checks

            cfg = self._cfg()
            if cfg is None:
                return
            buf = io.StringIO()
            with redirect_stdout(buf):
                print_report(run_checks(cfg))
            self.show_text("Setup check", buf.getvalue())
        self._background(work)

    def show_queue(self, *_a: object) -> None:
        from stream_clipper.cli import main as cli_main

        buf = io.StringIO()
        with redirect_stdout(buf):
            cli_main(["queue", "list"])
        self.show_text("Upload queue", buf.getvalue())

    def retry_failed(self, *_a: object) -> None:
        from stream_clipper.queue_db import UploadQueue

        q = UploadQueue(paths.queue_db())
        n = q.retry()
        q.close()
        if self.engine:
            self.engine.uploader.wake()
        self.icon.notify(f"{n} upload(s) will be retried.", APP_NAME)

    def youtube_login(self, *_a: object) -> None:
        def work() -> None:
            from stream_clipper.youtube import login

            cfg = self._cfg()
            if cfg is None:
                return
            buf = io.StringIO()
            try:
                with redirect_stdout(buf):
                    login(cfg.client_secret_path(), cfg.token_path(),
                          cfg.youtube.expected_channel)
            except Exception as exc:
                buf.write(f"\nLogin failed: {exc}")
            self.show_text("YouTube login", buf.getvalue())
        self._background(work)

    def edit_settings(self, *_a: object) -> None:
        target = paths.default_config_file()
        if not target.exists():
            target.write_text(example_toml(), encoding="utf-8")
        open_path(target)

    def quit(self, *_a: object) -> None:
        if self._starting is not None:
            self._starting.set()
        if self.engine:
            self.engine.stop()
        self.icon.stop()
        self._ui.put(self.root.quit)

    # ---- main loop ------------------------------------------------------------
    def _pump(self) -> None:
        while True:
            try:
                fn = self._ui.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception as exc:  # pragma: no cover
                log.error("UI error: %s", exc)
        self.root.after(150, self._pump)

    def run(self, autostart: bool = True) -> None:
        import tkinter as tk

        self.root = tk.Tk()
        self.root.withdraw()
        self.icon.run_detached()
        if autostart:
            self._background(self._start)
        self.root.after(150, self._pump)
        self.root.mainloop()


class DashboardApp:
    """A small desktop dashboard for first-run setup and everyday controls."""

    def __init__(self, root):
        import tkinter as tk
        from tkinter import ttk

        self.tk, self.ttk = tk, ttk
        self.root = root
        self.root.title(f"{APP_NAME} - Setup and status")
        self.root.geometry("900x820")
        self.root.minsize(760, 700)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.config_path = paths.default_config_file()
        self.engine = None
        self._starting: threading.Event | None = None
        self._oauth_override = False
        self._scheduler_oauth_override = False
        self._ui: queue.Queue[Callable[[], None]] = queue.Queue()
        self.status = tk.StringVar(value="Not watching")
        self.queue_status = tk.StringVar(value="Upload queue: checking…")
        self.host = tk.StringVar()
        self.port = tk.StringVar()
        self.password = tk.StringVar()
        self.facecam = tk.StringVar()
        self.replay_dir = tk.StringVar()
        self.ffmpeg = tk.StringVar()
        self.oauth_path = tk.StringVar()
        self.scheduler_oauth_path = tk.StringVar()
        self.aspect = tk.StringVar(value="9:16")
        self.split = tk.DoubleVar(value=60)
        self.shorts_cutoff = tk.StringVar()
        self.shorts_max_videos = tk.StringVar()
        self.shorts_window_enabled = tk.BooleanVar(value=True)
        self.shorts_window_start = tk.StringVar()
        self.shorts_window_end = tk.StringVar()
        self.shorts_gap_hours = tk.StringVar()
        self.ai_provider = tk.StringVar()
        self.ai_model = tk.StringVar()
        self.ai_api_key = tk.StringVar()
        self.ai_key_status = tk.StringVar()
        self.scheduler_status = tk.StringVar(value="Ready to preview.")
        self._scheduler_running = False
        self._build()
        self._load_settings()
        self._pump()
        self._refresh_queue()

    def _build(self) -> None:
        tk, ttk = self.tk, self.ttk
        tabs = ttk.Notebook(self.root)
        tabs.pack(fill="both", expand=True)
        outer = ttk.Frame(tabs, padding=16)
        scheduler = ttk.Frame(tabs, padding=16)
        tabs.add(outer, text="Clipper")
        tabs.add(scheduler, text="Schedule Shorts")
        header = ttk.Frame(outer)
        header.pack(fill="x")
        ttk.Label(header, text="Stream Clipper", font=("Segoe UI", 20, "bold")).pack(
            side="left", anchor="w"
        )
        ttk.Label(header, text="Created by YT/Shadow7en").pack(side="right", anchor="e")
        ttk.Label(
            outer,
            text=("Save a replay in OBS to make a clip. OBS and YouTube sign-in are required. "
                  "FFmpeg is included in the Windows release."),
            wraplength=740,
        ).pack(anchor="w", pady=(3, 12))

        settings = ttk.LabelFrame(outer, text="Setup and settings", padding=10)
        settings.pack(fill="x")
        settings.columnconfigure(1, weight=1)

        def entry_row(row: int, label: str, variable, button: str | None = None,
                      command=None, show: str | None = None,
                      state: str = "normal") -> None:
            ttk.Label(settings, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8),
                                                 pady=4)
            field = ttk.Entry(settings, textvariable=variable, show=show, state=state)
            field.grid(row=row, column=1, sticky="ew", pady=4)
            if button:
                ttk.Button(settings, text=button, command=command).grid(
                    row=row, column=2, padx=(8, 0), pady=4
                )

        entry_row(0, "OBS computer", self.host)
        entry_row(1, "OBS WebSocket port", self.port)
        entry_row(2, "OBS password (leave blank to keep saved password)", self.password,
                  show="*")
        entry_row(3, "Facecam source name in OBS", self.facecam)
        entry_row(4, "Replay folder (blank follows OBS Recording Path)", self.replay_dir,
                  "Browse…", self._browse_replay)
        entry_row(5, "FFmpeg executable (blank searches common locations)", self.ffmpeg,
                  "Browse…", self._browse_ffmpeg)
        entry_row(6, "Google Desktop OAuth JSON", self.oauth_path, "Choose file…",
                  self._browse_oauth, state="readonly")

        layout = ttk.LabelFrame(outer, text="Video layout", padding=10)
        layout.pack(fill="x", pady=(10, 0))
        layout.columnconfigure(1, weight=1)
        ttk.Label(layout, text="Output shape").grid(row=0, column=0, sticky="w")
        ratio = ttk.Combobox(layout, textvariable=self.aspect, state="readonly",
                             values=("9:16", "1:1"), width=10)
        ratio.grid(row=0, column=1, sticky="w", padx=8)
        ratio.bind("<<ComboboxSelected>>", lambda _event: self._draw_preview())
        ttk.Label(layout, text="9:16 is the default for Shorts. Square videos may not be "
                              "recognized as Shorts.").grid(row=1, column=0, columnspan=2,
                                                            sticky="w", pady=(4, 8))
        ttk.Label(layout, text="Gameplay on top (%)").grid(row=2, column=0, sticky="w")
        scale = tk.Scale(layout, from_=20, to=80, orient="horizontal", resolution=1,
                         variable=self.split, command=lambda _value: self._draw_preview(),
                         showvalue=True)
        scale.grid(row=2, column=1, sticky="ew", padx=8)
        ttk.Label(layout, text="Applies to stacked clips only. Each panel is cropped to fill "
                              "its shape; video is not stretched.").grid(
            row=3, column=0, columnspan=2, sticky="w"
        )
        self.preview = tk.Canvas(layout, width=160, height=210, background="white",
                                 highlightthickness=1, highlightbackground="#999")
        self.preview.grid(row=0, column=2, rowspan=4, padx=(12, 0), sticky="n")

        actions = ttk.Frame(outer)
        actions.pack(fill="x", pady=(10, 4))
        ttk.Button(actions, text="Save settings", command=self.save_settings).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(actions, text="Check setup", command=self.check_setup).pack(
            side="left", padx=6
        )
        ttk.Button(actions, text="Log in to YouTube", command=self.youtube_login).pack(
            side="left", padx=6
        )
        ttk.Button(actions, text="Install FFmpeg (winget)", command=self.install_ffmpeg).pack(
            side="left", padx=6
        )

        controls = ttk.LabelFrame(outer, text="Watching and uploads", padding=10)
        controls.pack(fill="x", pady=(8, 0))
        self.watch_button = ttk.Button(controls, text="Start watching", command=self.toggle)
        self.watch_button.pack(side="left", padx=(0, 8))
        ttk.Button(controls, text="Open clips folder", command=self.open_clips).pack(
            side="left", padx=8
        )
        ttk.Button(controls, text="View upload queue", command=self.show_queue).pack(
            side="left", padx=8
        )
        ttk.Button(controls, text="Retry failed uploads", command=self.retry_failed).pack(
            side="left", padx=8
        )
        ttk.Label(outer, textvariable=self.status, font=("Segoe UI", 10, "bold")).pack(
            anchor="w", pady=(10, 2)
        )
        ttk.Label(outer, textvariable=self.queue_status).pack(anchor="w")
        ttk.Label(outer, text=f"Settings and private login files are kept in {paths.app_dir()}",
                  wraplength=740).pack(anchor="w", pady=(10, 0))
        self._draw_preview()
        self._build_scheduler_tab(scheduler)

    def _build_scheduler_tab(self, parent) -> None:
        from tkinter import scrolledtext

        ttk = self.ttk
        ttk.Label(parent, text="YouTube Shorts scheduler",
                  font=("Segoe UI", 18, "bold")).pack(anchor="w")
        ttk.Label(
            parent,
            text=("Preview is safe and makes no YouTube changes. Apply updates eligible unlisted "
                  "Shorts with AI-generated titles/descriptions, then schedules them as private. "
                  "New Shorts are processed before retries; retries continue when no new jobs "
                  "are due."),
            wraplength=820,
        ).pack(anchor="w", pady=(4, 12))

        credentials = ttk.LabelFrame(parent, text="Scheduler YouTube API project (optional)",
                                     padding=12)
        credentials.pack(fill="x", pady=(0, 10))
        credentials.columnconfigure(1, weight=1)
        ttk.Label(credentials, text="Separate Desktop OAuth client JSON").grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=5
        )
        ttk.Entry(credentials, textvariable=self.scheduler_oauth_path, state="readonly").grid(
            row=0, column=1, sticky="ew", pady=5
        )
        ttk.Button(credentials, text="Choose file…",
                   command=self._browse_scheduler_oauth).grid(
            row=0, column=2, padx=(8, 0), pady=5
        )
        ttk.Label(
            credentials,
            text=("Leave blank to reuse the upload project's YouTube login and quota. "
                  "When selected, scheduling uses this project's own login and quota; "
                  "choose the same channel as the upload login."),
            wraplength=760,
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 4))

        settings = ttk.LabelFrame(parent, text="Schedule and AI settings", padding=12)
        settings.pack(fill="x")
        settings.columnconfigure(1, weight=1)

        def entry_row(row: int, label: str, variable, show: str | None = None) -> None:
            ttk.Label(settings, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10),
                                                pady=5)
            ttk.Entry(settings, textvariable=variable, show=show).grid(
                row=row, column=1, sticky="ew", pady=5
            )

        entry_row(0, "Only videos uploaded after (YYYY-MM-DD)", self.shorts_cutoff)
        ttk.Label(settings, text="AI provider").grid(row=1, column=0, sticky="w",
                                                    padx=(0, 10), pady=5)
        ttk.Combobox(settings, textvariable=self.ai_provider, state="readonly",
                     values=("gemini", "claude", "gpt"), width=18).grid(
            row=1, column=1, sticky="w", pady=5
        )
        entry_row(2, "AI model", self.ai_model)
        entry_row(3, "AI API key (blank keeps the saved key)", self.ai_api_key, show="*")
        ttk.Label(settings, textvariable=self.ai_key_status).grid(
            row=4, column=1, sticky="w", pady=(0, 6)
        )
        ttk.Label(
            settings,
            text=("This is your AI provider key, not your YouTube login. Keys are saved only "
                  "in your Windows user settings."),
            wraplength=760,
        ).grid(row=5, column=0, columnspan=2, sticky="w", pady=(0, 8))

        ttk.Checkbutton(
            settings, text="Use a daily publishing window",
            variable=self.shorts_window_enabled,
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Label(settings, text="Window start (Asia/Kolkata)").grid(
            row=7, column=0, sticky="w", padx=(0, 10), pady=5
        )
        ttk.Entry(settings, textvariable=self.shorts_window_start, width=12).grid(
            row=7, column=1, sticky="w", pady=5
        )
        ttk.Label(settings, text="Window end (Asia/Kolkata)").grid(
            row=8, column=0, sticky="w", padx=(0, 10), pady=5
        )
        ttk.Entry(settings, textvariable=self.shorts_window_end, width=12).grid(
            row=8, column=1, sticky="w", pady=5
        )
        ttk.Label(settings, text="Hours between scheduled Shorts").grid(
            row=9, column=0, sticky="w", padx=(0, 10), pady=5
        )
        ttk.Entry(settings, textvariable=self.shorts_gap_hours, width=12).grid(
            row=9, column=1, sticky="w", pady=5
        )
        ttk.Label(settings, text="Maximum videos per run (0 = unlimited)").grid(
            row=10, column=0, sticky="w", padx=(0, 10), pady=5
        )
        ttk.Entry(settings, textvariable=self.shorts_max_videos, width=12).grid(
            row=10, column=1, sticky="w", pady=5
        )

        actions = ttk.Frame(parent)
        actions.pack(fill="x", pady=(10, 6))
        ttk.Button(actions, text="Save scheduler settings",
                   command=self.save_settings).pack(side="left", padx=(0, 8))
        ttk.Button(actions, text="Sign in to YouTube",
                   command=self.youtube_login).pack(side="left", padx=8)
        ttk.Button(actions, text="Sign in to scheduler project",
                   command=self.youtube_scheduler_login).pack(side="left", padx=8)
        ttk.Button(actions, text="View job history",
                   command=self.show_shorts_history).pack(side="left", padx=8)
        self.preview_schedule_button = ttk.Button(
            actions, text="Preview", command=lambda: self.run_shorts_scheduler(apply=False)
        )
        self.preview_schedule_button.pack(side="right", padx=(8, 0))
        self.apply_schedule_button = ttk.Button(
            actions, text="Apply schedule", command=lambda: self.run_shorts_scheduler(apply=True)
        )
        self.apply_schedule_button.pack(side="right")
        ttk.Label(parent, textvariable=self.scheduler_status).pack(anchor="w", pady=(0, 6))
        self.scheduler_output = scrolledtext.ScrolledText(
            parent, wrap="word", height=16, font=("Consolas", 10), state="disabled",
        )
        self.scheduler_output.pack(fill="both", expand=True)

    def _load_settings(self) -> None:
        try:
            cfg = self._cfg()
        except ConfigError as exc:
            self._show_text("Settings need attention", str(exc))
            cfg = Config()
        self.host.set(cfg.obs.host)
        self.port.set(str(cfg.obs.port))
        self.facecam.set(cfg.obs.facecam_source)
        self.replay_dir.set(cfg.paths.replay_dir)
        self.ffmpeg.set(cfg.paths.ffmpeg)
        self.aspect.set(cfg.clip.aspect_ratio)
        self.split.set(cfg.clip.gameplay_ratio * 100)
        self.shorts_cutoff.set(cfg.youtube.shorts_cutoff_date)
        self.shorts_max_videos.set(str(cfg.youtube.shorts_max_videos))
        self.shorts_window_enabled.set(cfg.youtube.shorts_window_enabled)
        self.shorts_window_start.set(cfg.youtube.shorts_window_start)
        self.shorts_window_end.set(cfg.youtube.shorts_window_end)
        self.shorts_gap_hours.set(str(cfg.youtube.shorts_gap_hours))
        self.ai_provider.set(cfg.youtube.ai_provider)
        self.ai_model.set(cfg.youtube.ai_model)
        self.ai_key_status.set(
            "An AI key is saved on this PC." if cfg.youtube.ai_api_key else "No AI key saved yet."
        )
        secret = cfg.client_secret_path()
        self.oauth_path.set(str(secret) if secret.is_file() else "")
        scheduler_secret = cfg.youtube.scheduler_client_secret_file
        self.scheduler_oauth_path.set(scheduler_secret)

    def _draw_preview(self) -> None:
        canvas = self.preview
        canvas.delete("all")
        is_square = self.aspect.get() == "1:1"
        x0, y0 = (22, 38) if is_square else (48, 16)
        width, height = (116, 116) if is_square else (68, 136)
        y_split = y0 + height * self.split.get() / 100
        canvas.create_rectangle(x0, y0, x0 + width, y_split, fill="#293b55", outline="")
        canvas.create_rectangle(x0, y_split, x0 + width, y0 + height, fill="#d79c73",
                                outline="")
        canvas.create_rectangle(x0, y0, x0 + width, y0 + height, outline="#111", width=2)
        canvas.create_text(x0 + width / 2, (y0 + y_split) / 2,
                           text=f"Gameplay {self.split.get():.0f}%", fill="white")
        canvas.create_text(x0 + width / 2, (y_split + y0 + height) / 2,
                           text=f"Facecam {100 - self.split.get():.0f}%")
        canvas.create_text(80, 190, text="Preview")

    def _cfg(self) -> Config:
        if self.config_path.is_file():
            return load_config(self.config_path)
        return load_config()

    def _candidate(self) -> Config:
        cfg = self._cfg()
        try:
            cfg.obs.host = self.host.get().strip()
            cfg.obs.port = int(self.port.get().strip())
            cfg.obs.facecam_source = self.facecam.get().strip()
            cfg.paths.replay_dir = self.replay_dir.get().strip()
            cfg.paths.ffmpeg = self.ffmpeg.get().strip()
            cfg.clip.aspect_ratio = self.aspect.get()
            cfg.clip.gameplay_ratio = self.split.get() / 100
        except ValueError as exc:
            raise ConfigError([f"OBS port must be a whole number: {exc}"]) from None
        try:
            cfg.youtube.shorts_gap_hours = float(self.shorts_gap_hours.get().strip())
        except ValueError:
            raise ConfigError(["Hours between Shorts must be a number."]) from None
        try:
            cfg.youtube.shorts_max_videos = int(self.shorts_max_videos.get().strip())
        except ValueError:
            raise ConfigError(["Maximum videos per run must be a whole number."]) from None
        cfg.youtube.shorts_cutoff_date = self.shorts_cutoff.get().strip()
        cfg.youtube.shorts_window_enabled = self.shorts_window_enabled.get()
        cfg.youtube.shorts_window_start = self.shorts_window_start.get().strip()
        cfg.youtube.shorts_window_end = self.shorts_window_end.get().strip()
        cfg.youtube.ai_provider = self.ai_provider.get().strip()
        cfg.youtube.ai_model = self.ai_model.get().strip()
        cfg.youtube.scheduler_client_secret_file = self.scheduler_oauth_path.get().strip()
        if self.ai_api_key.get().strip():
            cfg.youtube.ai_api_key = self.ai_api_key.get().strip()
        problems = validate(cfg)
        if problems:
            raise ConfigError(problems)
        return cfg

    def save_settings(self, show_message: bool = True) -> Config | None:
        from stream_clipper.setup_wizard import write_env

        try:
            cfg = self._candidate()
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
            if self._oauth_override:
                updates["STREAMCLIPPER_YOUTUBE_CLIENT_SECRET_FILE"] = \
                    str(paths.default_client_secret())
            if self._scheduler_oauth_override:
                updates["STREAMCLIPPER_YOUTUBE_SCHEDULER_CLIENT_SECRET_FILE"] = \
                    str(paths.default_scheduler_client_secret())
            if self.password.get():
                updates["STREAMCLIPPER_OBS_PASSWORD"] = self.password.get()
            if self.ai_api_key.get().strip():
                updates["STREAMCLIPPER_YOUTUBE_AI_API_KEY"] = self.ai_api_key.get().strip()
            write_env(updates)
            self.password.set("")
            self.ai_api_key.set("")
            self.ai_key_status.set(
                "An AI key is saved on this PC." if cfg.youtube.ai_api_key else "No AI key saved."
            )
            if show_message:
                self._show_info("Settings saved",
                                f"Your settings were saved in {paths.app_dir()}.")
            return self._cfg()
        except (ConfigError, OSError) as exc:
            self._show_error("Could not save settings", str(exc))
            return None

    def run_shorts_scheduler(self, apply: bool) -> None:
        from tkinter import messagebox

        if self._scheduler_running:
            return
        if apply and not messagebox.askyesno(
            "Apply YouTube schedule",
            "This will update titles and descriptions, set eligible videos to private, and "
            "schedule them for publication. Continue?",
            icon="warning",
            parent=self.root,
        ):
            return
        cfg = self.save_settings(show_message=False)
        if cfg is None:
            return
        self._scheduler_running = True
        self.preview_schedule_button.configure(state="disabled")
        self.apply_schedule_button.configure(state="disabled")
        self.scheduler_status.set("Running scheduler…")
        self.scheduler_output.configure(state="normal")
        self.scheduler_output.delete("1.0", "end")
        self.scheduler_output.insert("end", "Connecting to YouTube and checking eligible Shorts…\n")
        self.scheduler_output.configure(state="disabled")

        def work() -> None:
            output = io.StringIO()
            client = None
            job_queue = None
            try:
                from stream_clipper.shorts_scheduler import run_schedule_job
                from stream_clipper.shorts_scheduler_queue import ShortsSchedulerQueue
                from stream_clipper.youtube import YouTubeClient, load_credentials

                job_queue = ShortsSchedulerQueue(paths.shorts_scheduler_db())
                with redirect_stdout(output):
                    scheduler_login = (
                        "stream-clipper youtube-login --scheduler"
                        if cfg.scheduler_uses_separate_project
                        else "stream-clipper youtube-login"
                    )
                    client = YouTubeClient(load_credentials(
                        cfg.scheduler_token_path(), login_command=scheduler_login,
                    ))
                    run_schedule_job(
                        cfg.youtube, client, job_queue=job_queue, apply=apply,
                    )
                    from stream_clipper.cli import _print_youtube_quota_usage
                    _print_youtube_quota_usage(client)
            except Exception as exc:
                log.exception("Shorts scheduler failed in the desktop UI")
                output.write(f"\nShorts scheduler could not run: {exc}\n")
                if client is not None:
                    with redirect_stdout(output):
                        from stream_clipper.cli import _print_youtube_quota_usage
                        _print_youtube_quota_usage(client)
            finally:
                if job_queue is not None:
                    job_queue.close()
            result = output.getvalue().strip() or "Scheduler finished without output."
            self._ui.put(lambda text=result: self._finish_shorts_scheduler(text))

        self._background(work)

    def show_shorts_history(self) -> None:
        from tkinter import simpledialog

        video_id = simpledialog.askstring(
            "Shorts scheduler history",
            "Video ID to inspect (leave blank to list all jobs):",
            parent=self.root,
        )
        if video_id is None:
            return
        video_id = video_id.strip() or None

        def work() -> None:
            import sqlite3

            from stream_clipper.shorts_scheduler_queue import ShortsSchedulerQueue

            store = None
            try:
                store = ShortsSchedulerQueue(paths.shorts_scheduler_db())
                text = _format_shorts_history(store, video_id)
            except (OSError, sqlite3.Error) as exc:
                text = f"Could not read Shorts scheduler history: {exc}"
            finally:
                if store is not None:
                    store.close()
            title = "Shorts scheduler history"
            if video_id:
                title += f" - {video_id}"
            self._ui.put(lambda: self._show_text(title, text))

        self._background(work)

    def _finish_shorts_scheduler(self, output: str) -> None:
        self._scheduler_running = False
        self.preview_schedule_button.configure(state="normal")
        self.apply_schedule_button.configure(state="normal")
        self.scheduler_status.set("Finished. Review the output below.")
        self.scheduler_output.configure(state="normal")
        self.scheduler_output.delete("1.0", "end")
        self.scheduler_output.insert("end", output + "\n")
        self.scheduler_output.configure(state="disabled")

    def _browse_replay(self) -> None:
        from tkinter import filedialog

        folder = filedialog.askdirectory(parent=self.root, title="Choose the OBS replay folder")
        if folder:
            self.replay_dir.set(folder)

    def _browse_ffmpeg(self) -> None:
        from tkinter import filedialog

        path = filedialog.askopenfilename(parent=self.root, title="Choose FFmpeg",
                                          filetypes=[("FFmpeg", "ffmpeg.exe"),
                                                     ("All files", "*.*")])
        if path:
            self.ffmpeg.set(path)

    def _browse_oauth(self) -> None:
        from tkinter import filedialog

        from stream_clipper.youtube import ClientSecretError, check_client_secret

        path = filedialog.askopenfilename(
            parent=self.root, title="Choose your Google Desktop OAuth JSON",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        source = Path(path)
        target = paths.default_client_secret()
        try:
            check_client_secret(source)
            if source.resolve() != target.resolve():
                shutil.copy2(source, target)
                target.chmod(0o600)
            self.oauth_path.set(str(target))
            self._oauth_override = True
            self._show_info("OAuth client ready", "A private copy was saved to your Windows "
                            "app-data folder. It is not included in the release ZIP.")
        except (ClientSecretError, OSError) as exc:
            self._show_error("Could not use that OAuth file", str(exc))

    def _browse_scheduler_oauth(self) -> None:
        from tkinter import filedialog

        from stream_clipper.youtube import ClientSecretError, check_client_secret

        path = filedialog.askopenfilename(
            parent=self.root, title="Choose the separate scheduler Google Desktop OAuth JSON",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        source = Path(path)
        target = paths.default_scheduler_client_secret()
        try:
            check_client_secret(source)
            if source.resolve() != target.resolve():
                shutil.copy2(source, target)
                target.chmod(0o600)
            self.scheduler_oauth_path.set(str(target))
            self._scheduler_oauth_override = True
            self._show_info(
                "Scheduler OAuth client ready",
                "A private copy was saved to your Windows app-data folder. It is not "
                "included in the release ZIP.",
            )
        except (ClientSecretError, OSError) as exc:
            self._show_error("Could not use that scheduler OAuth file", str(exc))

    def _show_info(self, title: str, text: str) -> None:
        from tkinter import messagebox
        messagebox.showinfo(title, text, parent=self.root)

    def _show_error(self, title: str, text: str) -> None:
        from tkinter import messagebox
        messagebox.showerror(title, text, parent=self.root)

    def _show_text(self, title: str, text: str) -> None:
        def build() -> None:
            from tkinter import scrolledtext, ttk

            win = self.tk.Toplevel(self.root)
            win.title(f"{APP_NAME} - {title}")
            win.geometry("740x440")
            box = scrolledtext.ScrolledText(win, wrap="word", font=("Segoe UI", 10))
            box.insert("1.0", text)
            box.configure(state="disabled")
            box.pack(fill="both", expand=True, padx=10, pady=10)
            ttk.Button(win, text="Close", command=win.destroy).pack(pady=(0, 10))
            win.lift()
        self._ui.put(build)

    def _background(self, fn: Callable[[], None]) -> None:
        threading.Thread(target=fn, daemon=True).start()

    def _pump(self) -> None:
        while True:
            try:
                fn = self._ui.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                log.exception("Dashboard update failed")
        self.root.after(150, self._pump)

    def _set_status(self, text: str) -> None:
        self._ui.put(lambda: self._apply_status(text))

    def _apply_status(self, text: str) -> None:
        self.status.set(text)
        stopping = text == "Stopping…"
        active = self.engine is not None or text in ("Starting…", "Waiting for OBS…",
                                                      "Stopping…")
        self.watch_button.configure(text="Stop watching" if active else "Start watching")
        self.watch_button.configure(state="disabled" if stopping else "normal")

    def toggle(self) -> None:
        if self.engine is None and self._starting is not None \
                and not self._starting.is_set() and self.status.get() in (
                    "Starting…", "Waiting for OBS…"
                ):
            self._starting.set()
            self._apply_status("Stopping…")
            return
        if self.engine is not None:
            eng, self.engine = self.engine, None
            self._apply_status("Stopping…")

            def stop() -> None:
                try:
                    eng.stop()
                except Exception as exc:
                    log.exception("Could not stop the watcher cleanly")
                    self._ui.put(lambda error=str(exc): self._show_error(
                        "Could not stop watching", error
                    ))
                finally:
                    self._set_status("Not watching")

            self._background(stop)
            return
        if self.save_settings(show_message=False) is None:
            return
        self._starting = threading.Event()
        self.status.set("Starting…")
        self.watch_button.configure(text="Stop watching")
        self._background(self._start)

    def _start(self) -> None:
        from stream_clipper.clipper import ClipError
        from stream_clipper.engine import wait_for_engine

        try:
            cfg = self._cfg()
            eng = wait_for_engine(cfg, self._starting,
                                  on_wait=lambda _message: self._set_status("Waiting for OBS…"))
            if eng is None:
                self._set_status("Not watching")
                return
            eng.start()
            self.engine = eng
            self._set_status(f"Watching for replay saves in {eng.replay_dir}")
        except (ConfigError, ClipError, OSError) as exc:
            self.engine = None
            self._set_status("Not watching")
            self._ui.put(lambda error=str(exc): self._show_error(
                "Could not start watching", error
            ))

    def check_setup(self) -> None:
        if self.save_settings(show_message=False) is None:
            return

        def work() -> None:
            from stream_clipper.doctor import print_report, run_checks

            try:
                cfg = self._cfg()
                buf = io.StringIO()
                with redirect_stdout(buf):
                    print_report(run_checks(cfg))
                self._show_text("Setup check", buf.getvalue())
            except (ConfigError, OSError) as exc:
                self._ui.put(lambda error=str(exc): self._show_error(
                    "Could not check setup", error
                ))
        self._background(work)

    def youtube_login(self) -> None:
        from stream_clipper.youtube import ClientSecretError, YouTubeError, login

        if self.save_settings(show_message=False) is None:
            return

        def work() -> None:
            cfg = self._cfg()
            buf = io.StringIO()
            try:
                with redirect_stdout(buf):
                    channel = login(cfg.client_secret_path(), cfg.token_path(),
                                    cfg.youtube.expected_channel)
                self._show_text("YouTube login complete",
                                buf.getvalue() + f"\nSelected channel: {channel['title']}")
                self._ui.put(self._refresh_queue)
            except (ClientSecretError, YouTubeError, OSError, ValueError) as exc:
                self._ui.put(lambda error=str(exc): self._show_error(
                    "YouTube login did not finish", error
                ))
            except Exception as exc:
                log.exception("Unexpected YouTube login failure")
                self._ui.put(lambda error=str(exc): self._show_error(
                    "YouTube login did not finish", error
                ))
        self._background(work)

    def youtube_scheduler_login(self) -> None:
        from stream_clipper.youtube import ClientSecretError, YouTubeError, login

        cfg = self.save_settings(show_message=False)
        if cfg is None:
            return
        if not cfg.scheduler_uses_separate_project:
            self._show_error(
                "Scheduler project not configured",
                "Choose a Desktop OAuth JSON from a separate Google Cloud project first. "
                "Without it, the scheduler uses the upload project's YouTube login.",
            )
            return

        def work() -> None:
            cfg = self._cfg()
            if cfg is None:
                return
            buf = io.StringIO()
            try:
                with redirect_stdout(buf):
                    channel = login(
                        cfg.scheduler_client_secret_path(), cfg.scheduler_token_path(),
                        cfg.youtube.expected_channel, role="Shorts scheduling",
                    )
                self._show_text(
                    "Scheduler YouTube login complete",
                    buf.getvalue() + f"\nSelected channel: {channel['title']}",
                )
            except (ClientSecretError, YouTubeError, OSError, ValueError) as exc:
                self._ui.put(lambda error=str(exc): self._show_error(
                    "Scheduler YouTube login did not finish", error
                ))
            except Exception as exc:
                log.exception("Unexpected scheduler YouTube login failure")
                self._ui.put(lambda error=str(exc): self._show_error(
                    "Scheduler YouTube login did not finish", error
                ))

        self._background(work)

    def install_ffmpeg(self) -> None:
        from tkinter import messagebox

        from stream_clipper.ffmpeg import find_ffmpeg
        from stream_clipper.setup_wizard import WINGET_CMD

        if find_ffmpeg(self.ffmpeg.get().strip()):
            self._show_info("FFmpeg is ready", "FFmpeg was found. Use Check setup for a full "
                            "report.")
            return
        if not shutil.which("winget"):
            self._show_error("FFmpeg not found", "Install FFmpeg separately from ffmpeg.org, "
                             "then restart Stream Clipper or choose ffmpeg.exe above.")
            return
        if not messagebox.askyesno("Install FFmpeg", "Stream Clipper does not include FFmpeg. "
                                   "Install it separately now using Windows winget?",
                                   parent=self.root):
            return

        def work() -> None:
            try:
                result = subprocess.run(WINGET_CMD, check=False,
                                        creationflags=0x08000000 if sys.platform == "win32" else 0)
                if result.returncode != 0:
                    self._ui.put(lambda: self._show_error("FFmpeg install failed",
                                                          "winget did not complete successfully. "
                                                          "Install FFmpeg manually, then check "
                                                          "setup again."))
                else:
                    self._ui.put(lambda: self._show_info("FFmpeg installation finished",
                                                          "Restart Stream Clipper, then select "
                                                          "Check setup."))
            except OSError as exc:
                self._ui.put(lambda error=str(exc): self._show_error(
                    "Could not start winget", error
                ))
        self._background(work)

    def open_clips(self) -> None:
        try:
            if self.engine is not None:
                folder = self.engine.output_dir
            else:
                cfg = self._cfg()
                if cfg.paths.replay_dir:
                    replay_dir = Path(cfg.paths.replay_dir)
                else:
                    from stream_clipper.obs import ObsError, ObsSession
                    try:
                        replay_dir = Path(ObsSession.from_config(cfg).record_directory())
                    except ObsError as exc:
                        raise OSError("Start OBS or choose a replay folder in Setup and "
                                      "settings before opening the clips folder.") from exc
                folder = cfg.output_dir_for(replay_dir)
            folder.mkdir(parents=True, exist_ok=True)
            open_path(folder)
        except (ConfigError, OSError) as exc:
            self._show_error("Could not open clips folder", str(exc))

    def show_queue(self) -> None:
        from stream_clipper.queue_db import UploadQueue

        try:
            q = UploadQueue(paths.queue_db())
            try:
                jobs = q.list()
                lines = [f"#{j.id}  {j.status}  {j.title}\n    {j.clip_path}"
                         for j in jobs]
                counts = q.counts()
                summary = (f"{counts['pending']} pending, {counts['uploading']} uploading, "
                           f"{counts['done']} done, {counts['failed']} failed")
                self._show_text("Upload queue", summary + "\n\n" +
                                ("\n\n".join(lines) if lines else "The upload queue is empty."))
            finally:
                q.close()
        except (OSError, sqlite3.Error) as exc:
            self._show_error("Could not read upload queue", str(exc))

    def retry_failed(self) -> None:
        from stream_clipper.queue_db import UploadQueue

        try:
            q = UploadQueue(paths.queue_db())
            try:
                count = q.retry()
            finally:
                q.close()
            if self.engine is not None:
                self.engine.uploader.wake()
            self._show_info("Upload queue", f"{count} failed upload(s) will be retried.")
            self._refresh_queue()
        except (OSError, sqlite3.Error) as exc:
            self._show_error("Could not retry uploads", str(exc))

    def _refresh_queue(self) -> None:
        from stream_clipper.queue_db import UploadQueue

        try:
            q = UploadQueue(paths.queue_db())
            try:
                counts = q.counts()
            finally:
                q.close()
            self.queue_status.set(
                f"Upload queue: {counts['pending']} pending, {counts['uploading']} uploading, "
                f"{counts['failed']} failed"
            )
        except (OSError, sqlite3.Error) as exc:
            self.queue_status.set(f"Upload queue unavailable: {exc}")
        self.root.after(5000, self._refresh_queue)

    def close(self) -> None:
        if self._starting is not None:
            self._starting.set()
        eng, self.engine = self.engine, None
        if eng is not None:
            self._background(eng.stop)
        self.root.destroy()


def gui_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="StreamClipperGUI")
    parser.add_argument("--smoke-test", action="store_true",
                        help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.smoke_test:
        import tkinter as tk

        from stream_clipper.config import Config, validate

        if validate(Config()):
            return 1
        tk.Tcl()
        if getattr(sys, "frozen", False):
            from stream_clipper.ffmpeg import FfmpegError, find_ffmpeg, version

            ffmpeg = find_ffmpeg()
            if ffmpeg is None:
                return 1
            try:
                version(ffmpeg)
            except FfmpegError:
                return 1
        return 0
    import tkinter as tk

    root = tk.Tk()
    DashboardApp(root)
    root.mainloop()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="stream-clipper-tray")
    p.add_argument("--config")
    p.add_argument("--no-autostart", action="store_true")
    args = p.parse_args(argv)
    try:
        app = TrayApp(args.config)
    except ImportError:
        print('The tray app needs extra packages: pip install "stream-clipper[gui]"')
        return 1
    app.run(autostart=not args.no_autostart)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
