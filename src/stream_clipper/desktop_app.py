"""The Shortlark window: the HTML pages in data/ui shown with pywebview (Edge WebView2).

Every action goes through desktop_api.DesktopApi. If WebView2 or pywebview is missing,
gui.gui_main falls back to the older Tkinter dashboard so the app always opens.
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

from stream_clipper import APP_NAME, paths
from stream_clipper.desktop_api import DesktopApi
from stream_clipper.log import get_logger, setup_logging

log = get_logger("desktop")
UI_INDEX = Path(__file__).parent / "data" / "ui" / "index.html"


def bundle_problems() -> list[str]:
    """What the window needs that is missing from this install (the release smoke test)."""
    problems = [f"missing ui/{name}" for name in ("index.html", "app.js", "app.css")
                if not (UI_INDEX.parent / name).is_file()]
    try:
        import webview
    except ImportError as exc:
        return [*problems, f"pywebview: {exc}"]
    if sys.platform == "win32":
        core = Path(webview.__file__).parent / "lib" / "Microsoft.Web.WebView2.Core.dll"
        if not core.is_file():
            problems.append("missing Microsoft.Web.WebView2.Core.dll")
        try:
            import clr  # noqa: F401 - pythonnet, which pywebview uses for WebView2
        except Exception as exc:
            problems.append(f"pythonnet: {exc}")
    return problems


def start_up_chores(config_path: str | None = None) -> None:
    """Remove what older versions left (daily task, scheduler data, yt-dlp), forget old
    finished clips, and re-check or forget a channel name older than 30 days."""
    from stream_clipper import legacy, youtube
    from stream_clipper.config import load_config
    from stream_clipper.queue_db import UploadQueue

    try:
        legacy.clean_up()
        with UploadQueue(paths.queue_db()) as uploads:
            uploads.purge_old()
        from stream_clipper.ai_jobs import open_existing

        ai_jobs = open_existing(paths.queue_db())
        if ai_jobs is not None:
            try:
                ai_jobs.purge_old()
            finally:
                ai_jobs.close()
        cfg = load_config(config_path)

        def lookup() -> dict[str, str]:
            return youtube.YouTubeClient(youtube.load_credentials(cfg.token_path())).channel()
        youtube.forget_stale_channel(cfg.token_path(), time.time(), lookup)
    except Exception as exc:  # never stop the window opening
        log.warning("step=startup Could not finish start-up chores: %s", exc)


def run(config_path: str | None = None) -> None:
    """Open the window and block until it is closed. Raises if WebView2 is unavailable."""
    import webview

    setup_logging("INFO", paths.log_dir() / "stream-clipper.log", console=False)
    api = DesktopApi(config_path)
    window = webview.create_window(
        APP_NAME, url=str(UI_INDEX), js_api=api,
        width=1200, height=820, min_size=(860, 600), text_select=True,
    )
    api.attach(window)
    window.events.closed += api.shutdown
    threading.Thread(target=start_up_chores, args=(config_path,), name="start-up-chores",
                     daemon=True).start()
    log.info("step=desktop Opening the %s window.", APP_NAME)
    webview.start(gui="edgechromium", storage_path=str(paths.app_dir() / "webview"),
                  icon=str(paths.icon_file("ico")))  # also when run from source
