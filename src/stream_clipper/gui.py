"""System tray app for non-technical users (pip install "stream-clipper[gui]").

A small icon next to the clock with: Start/Stop, Review Shorts (opens the Shortlark window),
Open clips folder, Check setup (doctor), Upload queue, Retry failed uploads, Log in to
YouTube, Edit settings, Open log, Quit. Toasts tell you when a Short is ready for review;
nothing uploads until you approve it. The icon turns green while watching.
"""

from __future__ import annotations

import argparse
import io
import queue
import sqlite3
import sys
import threading
from collections.abc import Callable
from contextlib import redirect_stdout
from pathlib import Path

from stream_clipper import APP_NAME, __version__, app_actions, paths
from stream_clipper.app_actions import open_path
from stream_clipper.config import Config, ConfigError, example_toml, load_config
from stream_clipper.log import get_logger, setup_logging

log = get_logger("gui")


def make_icon(active: bool):
    """The tray icon: the Shortlark logo in colour while watching OBS, grey when stopped."""
    from PIL import Image, ImageOps

    img = Image.open(paths.icon_file("png")).convert("RGBA").resize((64, 64), Image.LANCZOS)
    if active:
        return img
    grey = ImageOps.grayscale(img).convert("RGBA")
    grey.putalpha(img.getchannel("A"))
    return grey


APP_USER_MODEL_ID = "Shadow7en.Shortlark"


def use_own_taskbar_button() -> None:
    """Give Shortlark its own taskbar button and icon. Without this, a run from source is
    grouped with python.exe and shows Python's icon."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        log.debug("Could not set the taskbar app ID.", exc_info=True)


def set_window_icon(root) -> None:
    """Show the Shortlark logo on a Tk window and its taskbar button."""
    try:
        root.iconbitmap(default=str(paths.icon_file("ico")))
    except Exception:  # not on Windows, or Tk cannot read it: keep the default icon
        log.debug("Could not set the window icon.", exc_info=True)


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
            Item("Review Shorts (open Shortlark)", self.open_window),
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

    def open_window(self, *_a: object) -> None:
        """Open the Shortlark window, where Shorts are reviewed and approved."""
        import subprocess

        if getattr(sys, "frozen", False):
            command = [str(Path(sys.executable).with_name("Shortlark.exe"))]
        else:
            command = [sys.executable, "-c",
                       "from stream_clipper.gui import gui_main; gui_main()"]
        try:
            subprocess.Popen(command)
        except OSError as exc:
            self.show_text("Could not open Shortlark", str(exc))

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
            cfg = self._cfg()
            if cfg is None:
                return
            self.show_text("Setup check", app_actions.doctor_report(cfg))
        self._background(work)

    def show_queue(self, *_a: object) -> None:
        from stream_clipper.cli import main as cli_main

        buf = io.StringIO()
        with redirect_stdout(buf):
            cli_main(["queue", "list"])
        self.show_text("Upload queue", buf.getvalue())

    def retry_failed(self, *_a: object) -> None:
        n = app_actions.retry_failed_uploads()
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
        set_window_icon(self.root)  # for its pop-up windows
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
        self._ui: queue.Queue[Callable[[], None]] = queue.Queue()
        self.status = tk.StringVar(value="Not watching")
        self.queue_status = tk.StringVar(value="Upload queue: checking…")
        self.host = tk.StringVar()
        self.port = tk.StringVar()
        self.password = tk.StringVar()
        self.facecam = tk.StringVar()
        self.replay_dir = tk.StringVar()
        self.ffmpeg = tk.StringVar()
        self.aspect = tk.StringVar(value="9:16")
        self.split = tk.DoubleVar(value=60)
        self.shorts_window_enabled = tk.BooleanVar(value=True)
        self.shorts_window_start = tk.StringVar()
        self.shorts_window_end = tk.StringVar()
        self.shorts_gap_hours = tk.StringVar()
        self.ai_titles = tk.BooleanVar(value=True)
        self.review_status = tk.StringVar(value="")
        self.r_title = tk.StringVar()
        self.r_tags = tk.StringVar()
        self.r_visibility = tk.StringVar(value="schedule")
        self.r_publish_at = tk.StringVar()
        self._review_ids: list[int] = []
        self._build()
        self._load_settings()
        self._pump()
        self._refresh_queue()

    def _build(self) -> None:
        tk, ttk = self.tk, self.ttk
        tabs = ttk.Notebook(self.root)
        tabs.pack(fill="both", expand=True)
        outer = ttk.Frame(tabs, padding=16)
        review_tab = ttk.Frame(tabs, padding=16)
        tabs.add(outer, text="Clipper")
        tabs.add(review_tab, text="Review Shorts")
        header = ttk.Frame(outer)
        header.pack(fill="x")
        ttk.Label(header, text="Shortlark", font=("Segoe UI", 20, "bold")).pack(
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
        self._build_review_tab(review_tab)

    def _build_review_tab(self, parent) -> None:
        """Nothing goes to YouTube until the user approves a Short here (or in the new
        window), with exactly the values shown."""
        tk, ttk = self.tk, self.ttk
        ttk.Label(parent, text="Review Shorts", font=("Segoe UI", 18, "bold")).pack(anchor="w")
        ttk.Label(parent, text=("Check each Short before it goes to YouTube. Nothing is "
                                "uploaded until you press Approve and upload."),
                  wraplength=820).pack(anchor="w", pady=(4, 10))
        prefs = ttk.LabelFrame(parent, text="Suggestions", padding=8)
        prefs.pack(fill="x", pady=(0, 10))
        ttk.Checkbutton(prefs, text=("Suggest AI titles (sends the clip's sound to shortlark.in, "
                                     "which uses Google's Gemini and doesn't keep it)"),
                        variable=self.ai_titles).grid(row=0, column=0, columnspan=6, sticky="w")
        ttk.Checkbutton(prefs, text="Suggest publish times only between (India time)",
                        variable=self.shorts_window_enabled).grid(row=1, column=0, sticky="w")
        ttk.Entry(prefs, textvariable=self.shorts_window_start, width=7).grid(row=1, column=1)
        ttk.Label(prefs, text="and").grid(row=1, column=2, padx=4)
        ttk.Entry(prefs, textvariable=self.shorts_window_end, width=7).grid(row=1, column=3)
        ttk.Label(prefs, text="hours apart").grid(row=1, column=4, padx=(10, 4))
        ttk.Entry(prefs, textvariable=self.shorts_gap_hours, width=5).grid(row=1, column=5)
        ttk.Button(prefs, text="Save", command=self.save_settings).grid(row=1, column=6,
                                                                        padx=(10, 0))
        body = ttk.Frame(parent)
        body.pack(fill="both", expand=True)
        self.review_list = tk.Listbox(body, width=34, exportselection=False)
        self.review_list.pack(side="left", fill="y")
        self.review_list.bind("<<ListboxSelect>>", lambda _e: self._show_review_item())
        form = ttk.Frame(body, padding=(12, 0, 0, 0))
        form.pack(side="left", fill="both", expand=True)
        form.columnconfigure(1, weight=1)
        ttk.Label(form, text="Title").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.r_title).grid(row=0, column=1, sticky="ew", pady=4)
        ttk.Label(form, text="Description").grid(row=1, column=0, sticky="nw", pady=4)
        self.r_description = tk.Text(form, height=8, wrap="word")
        self.r_description.grid(row=1, column=1, sticky="ew", pady=4)
        ttk.Label(form, text="Tags (comma separated)").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.r_tags).grid(row=2, column=1, sticky="ew", pady=4)
        ttk.Label(form, text="Who can see it").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Combobox(form, textvariable=self.r_visibility, state="readonly",
                     values=("schedule", "unlisted", "private", "public")).grid(
            row=3, column=1, sticky="w", pady=4)
        ttk.Label(form, text="Goes public at (YYYY-MM-DD HH:MM)").grid(
            row=4, column=0, sticky="w", pady=4)
        ttk.Entry(form, textvariable=self.r_publish_at, width=20).grid(
            row=4, column=1, sticky="w", pady=4)
        self.r_info = ttk.Label(form, text="", wraplength=520)
        self.r_info.grid(row=5, column=0, columnspan=2, sticky="w", pady=4)
        buttons = ttk.Frame(form)
        buttons.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Button(buttons, text="Watch clip", command=self._watch_review_item).pack(
            side="left", padx=(0, 8))
        ttk.Button(buttons, text="Discard", command=self._discard_review_item).pack(
            side="left", padx=8)
        ttk.Button(buttons, text="Approve and upload", command=self._approve_review_item).pack(
            side="right")
        ttk.Label(parent, textvariable=self.review_status, wraplength=820).pack(
            anchor="w", pady=(8, 0))
        self._refresh_review()

    def _review_items(self) -> list[dict]:
        import time

        from stream_clipper.queue_db import UploadQueue
        from stream_clipper.review import review_items

        try:
            cfg = self._cfg()
        except ConfigError:
            cfg = Config()
        with UploadQueue(paths.queue_db()) as uploads:
            return review_items(uploads, cfg, time.time())

    def _refresh_review(self) -> None:
        try:
            self._items = self._review_items()
        except (OSError, sqlite3.Error) as exc:
            self.review_status.set(f"Could not read the Shorts to review: {exc}")
            return
        self.review_list.delete(0, "end")
        for item in self._items:
            self.review_list.insert("end", f"#{item['job_id']}  {item['title']}")
        if not self._items:
            self.review_status.set("Nothing to review.")
            for var in (self.r_title, self.r_tags, self.r_publish_at):
                var.set("")
            self.r_description.delete("1.0", "end")
            self.r_info.configure(text="")
        else:
            self.review_list.selection_set(0)
            self._show_review_item()

    def _selected_item(self) -> dict | None:
        chosen = self.review_list.curselection()
        return self._items[chosen[0]] if chosen and chosen[0] < len(self._items) else None

    def _show_review_item(self) -> None:
        from datetime import datetime

        item = self._selected_item()
        if item is None:
            return
        self.r_title.set(item["title"])
        self.r_description.delete("1.0", "end")
        self.r_description.insert("1.0", item["description"])
        self.r_tags.set(item["tags"])
        self.r_visibility.set("schedule")
        suggested = datetime.fromisoformat(item["suggested_publish_at"].replace("Z", "+00:00"))
        try:
            suggested = suggested.astimezone(self._cfg().tz)
        except ConfigError:
            suggested = suggested.astimezone()
        self.r_publish_at.set(suggested.strftime("%Y-%m-%d %H:%M"))
        draft = {"ready": "Written by AI from the clip's sound. Check it.",
                 "failed": f"No AI title: {item['draft_error']}",
                 "writing": "The AI is still writing a title.",
                 "waiting": "The AI is still writing a title."}.get(item["draft"], "")
        self.r_info.configure(text=f"{item['file_name']} · {item['settings_line']}. {draft}")

    def _watch_review_item(self) -> None:
        item = self._selected_item()
        if item is None:
            return
        try:
            open_path(Path(item["clip"]))
        except OSError as exc:
            self._show_error("Could not play the clip", str(exc))

    def _discard_review_item(self) -> None:
        from tkinter import messagebox

        from stream_clipper.queue_db import UploadQueue

        item = self._selected_item()
        if item is None or not messagebox.askyesno(
                "Discard this Short?", "It won't be uploaded. The clip file is kept.",
                parent=self.root):
            return
        with UploadQueue(paths.queue_db()) as uploads:
            uploads.discard(item["job_id"])
        self.review_status.set("Discarded. Nothing was uploaded.")
        self._refresh_review()

    def _approve_review_item(self) -> None:
        import time

        from stream_clipper.queue_db import UploadQueue
        from stream_clipper.review import ReviewError, approve

        item = self._selected_item()
        if item is None:
            return
        try:
            cfg = self._cfg()
            with UploadQueue(paths.queue_db()) as uploads:
                message = approve(
                    uploads, item["job_id"], cfg, time.time(), title=self.r_title.get(),
                    description=self.r_description.get("1.0", "end").strip(),
                    tags=self.r_tags.get(), visibility=self.r_visibility.get(),
                    publish_at=self.r_publish_at.get())
        except (ReviewError, ConfigError) as exc:
            self._show_error("Not approved yet", str(exc))
            return
        if self.engine is not None:
            self.engine.uploader.wake()
            message += " Uploading now."
        else:
            message += " It uploads when you start watching (or from the tray app)."
        self.review_status.set(message)
        self._refresh_review()

    def _load_settings(self) -> None:
        try:
            cfg = self._cfg()
        except ConfigError as exc:
            self._show_text("Settings need attention", str(exc))
            cfg = Config()
        form = app_actions.form_from_config(cfg)
        for name in ("host", "port", "facecam", "replay_dir", "ffmpeg", "aspect", "split",
                     "shorts_window_enabled", "shorts_window_start", "shorts_window_end",
                     "shorts_gap_hours", "ai_titles"):
            getattr(self, name).set(getattr(form, name))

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

    def _form(self) -> app_actions.SettingsForm:
        return app_actions.SettingsForm(
            host=self.host.get(), port=self.port.get(), password=self.password.get(),
            facecam=self.facecam.get(), replay_dir=self.replay_dir.get(),
            ffmpeg=self.ffmpeg.get(), aspect=self.aspect.get(), split=self.split.get(),
            shorts_window_enabled=self.shorts_window_enabled.get(),
            shorts_window_start=self.shorts_window_start.get(),
            shorts_window_end=self.shorts_window_end.get(),
            shorts_gap_hours=self.shorts_gap_hours.get(),
            ai_titles=self.ai_titles.get(),
        )

    def save_settings(self, show_message: bool = True) -> Config | None:
        from stream_clipper.setup_wizard import write_env

        try:
            form = self._form()
            cfg = app_actions.config_from_form(self._cfg(), form)
            updates = app_actions.settings_env_updates(cfg, form, self._oauth_override)
            write_env(updates)
            self.password.set("")
            if show_message:
                self._show_info("Settings saved",
                                f"Your settings were saved in {paths.app_dir()}.")
            return self._cfg()
        except (ConfigError, OSError) as exc:
            self._show_error("Could not save settings", str(exc))
            return None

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
            try:
                cfg = self._cfg()
                self._show_text("Setup check", app_actions.doctor_report(cfg))
            except (ConfigError, OSError) as exc:
                self._ui.put(lambda error=str(exc): self._show_error(
                    "Could not check setup", error
                ))
        self._background(work)

    def youtube_login(self) -> None:
        from stream_clipper.youtube import ClientSecretError, YouTubeError

        if self.save_settings(show_message=False) is None:
            return

        def work() -> None:
            cfg = self._cfg()
            try:
                text, channel = app_actions.youtube_login(cfg)
                self._show_text("YouTube login complete",
                                text + f"\nSelected channel: {channel['title']}")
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

    def install_ffmpeg(self) -> None:
        from tkinter import messagebox

        if app_actions.ffmpeg_found(self.ffmpeg.get().strip()):
            self._show_info("FFmpeg is ready", "FFmpeg was found. Use Check setup for a full "
                            "report.")
            return
        if not app_actions.can_install_ffmpeg():
            self._show_error("FFmpeg not found", "Install FFmpeg separately from ffmpeg.org, "
                             "then restart Shortlark or choose ffmpeg.exe above.")
            return
        if not messagebox.askyesno("Install FFmpeg", "Shortlark does not include FFmpeg. "
                                   "Install it separately now using Windows winget?",
                                   parent=self.root):
            return

        def work() -> None:
            try:
                if not app_actions.install_ffmpeg():
                    self._ui.put(lambda: self._show_error("FFmpeg install failed",
                                                          "winget did not complete successfully. "
                                                          "Install FFmpeg manually, then check "
                                                          "setup again."))
                else:
                    self._ui.put(lambda: self._show_info("FFmpeg installation finished",
                                                          "Restart Shortlark, then select "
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
                folder = app_actions.clips_folder(self._cfg())
            folder.mkdir(parents=True, exist_ok=True)
            open_path(folder)
        except (ConfigError, OSError) as exc:
            self._show_error("Could not open clips folder", str(exc))

    def show_queue(self) -> None:
        try:
            self._show_text("Upload queue", app_actions.upload_queue_text())
        except (OSError, sqlite3.Error) as exc:
            self._show_error("Could not read upload queue", str(exc))

    def retry_failed(self) -> None:
        try:
            count = app_actions.retry_failed_uploads()
            if self.engine is not None:
                self.engine.uploader.wake()
            self._show_info("Upload queue", f"{count} failed upload(s) will be retried.")
            self._refresh_queue()
        except (OSError, sqlite3.Error) as exc:
            self._show_error("Could not retry uploads", str(exc))

    def _refresh_queue(self) -> None:
        self.queue_status.set(app_actions.upload_queue_status())
        self.root.after(5000, self._refresh_queue)

    def close(self) -> None:
        if self._starting is not None:
            self._starting.set()
        eng, self.engine = self.engine, None
        if eng is not None:
            self._background(eng.stop)
        self.root.destroy()


def gui_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="Shortlark")
    parser.add_argument("--smoke-test", action="store_true",
                        help=argparse.SUPPRESS)
    parser.add_argument("--classic", action="store_true",
                        help="open the older, simpler dashboard instead")
    parser.add_argument("--run-shorts", action="store_true",
                        help=argparse.SUPPRESS)  # the old daily task (1.3-1.5), no window
    args = parser.parse_args(argv)
    if args.run_shorts:
        # An old daily task started this. From 1.6 nothing is scheduled without the user's
        # approval: remove the task and do nothing on YouTube.
        from stream_clipper.legacy import clean_up

        clean_up()
        return 0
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
        from stream_clipper.desktop_app import bundle_problems

        return 2 if bundle_problems() else 0  # 2: the new window could not open
    use_own_taskbar_button()
    if not args.classic:
        try:
            from stream_clipper import desktop_app

            desktop_app.run()
            return 0
        except Exception:  # no WebView2 or pywebview: the classic dashboard still works
            log.exception("The new window could not open; using the classic dashboard.")
    import tkinter as tk

    root = tk.Tk()
    set_window_icon(root)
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
