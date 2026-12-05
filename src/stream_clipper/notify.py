"""Windows toast notifications (winotify). Elsewhere, or if anything fails, just log."""

from __future__ import annotations

import sys
from pathlib import Path

from stream_clipper import APP_NAME
from stream_clipper.log import get_logger

log = get_logger("notify")


class Notifier:
    def __init__(self, enabled: bool = True):
        self.enabled = enabled and sys.platform == "win32"
        self.sent: list[tuple[str, str]] = []  # handy for tests and the tray menu

    def notify(self, title: str, message: str, open_path: Path | None = None) -> None:
        self.sent.append((title, message))
        log.info("%s: %s", title, message)
        if not self.enabled:
            return
        try:
            from winotify import Notification

            from stream_clipper.paths import icon_file

            toast = Notification(app_id=APP_NAME, title=title, msg=message[:250],
                                 icon=str(icon_file("png").resolve()))
            if open_path is not None:
                toast.add_actions(label="Open folder", launch=open_path.parent.resolve().as_uri())
            toast.show()
        except Exception as exc:  # never let a toast break clipping
            log.debug("Toast failed: %s", exc)
