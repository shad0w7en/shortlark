"""The Shortlark window: the HTML pages in data/ui shown with pywebview (Edge WebView2).

Every action goes through desktop_api.DesktopApi. If WebView2 or pywebview is missing,
gui.gui_main falls back to the older Tkinter dashboard so the app always opens.
"""

from __future__ import annotations

from pathlib import Path

from stream_clipper import APP_NAME, paths
from stream_clipper.desktop_api import DesktopApi
from stream_clipper.log import get_logger, setup_logging

log = get_logger("desktop")
UI_INDEX = Path(__file__).parent / "data" / "ui" / "index.html"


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
    log.info("step=desktop Opening the %s window.", APP_NAME)
    webview.start(gui="edgechromium", storage_path=str(paths.app_dir() / "webview"))
