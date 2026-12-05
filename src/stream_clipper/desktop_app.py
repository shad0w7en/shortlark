"""The Shortlark window: the HTML pages in data/ui shown with pywebview (Edge WebView2).

Every action goes through desktop_api.DesktopApi. If WebView2 or pywebview is missing,
gui.gui_main falls back to the older Tkinter dashboard so the app always opens.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

from stream_clipper import APP_NAME, automation, paths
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


def _update_daily_task() -> None:
    """Older versions made a daily task that opened a console window; fix it quietly."""
    try:
        if automation.refresh():
            log.info("step=automation Updated the daily task to run without a window.")
    except Exception as exc:  # never stop the window opening
        log.warning("step=automation Could not check the daily task: %s", exc)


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
    threading.Thread(target=_update_daily_task, name="update-daily-task", daemon=True).start()
    log.info("step=desktop Opening the %s window.", APP_NAME)
    webview.start(gui="edgechromium", storage_path=str(paths.app_dir() / "webview"),
                  icon=str(paths.icon_file("ico")))  # also when run from source
