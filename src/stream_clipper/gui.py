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
import subprocess
import sys
import threading
from collections.abc import Callable
from contextlib import redirect_stdout
from pathlib import Path

from stream_clipper import APP_NAME, __version__, paths
from stream_clipper.config import Config, ConfigError, example_toml, load_config
from stream_clipper.log import get_logger, setup_logging

log = get_logger("gui")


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
