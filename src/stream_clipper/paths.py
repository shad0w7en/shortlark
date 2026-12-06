"""Where Shortlark keeps its per-user files.

Secrets (client_secret.json, token.json, .env) live in the app folder, never in the repo:
  Windows: %APPDATA%\\StreamClipper
  Other:   $XDG_CONFIG_HOME/stream-clipper (default ~/.config/stream-clipper)
Set STREAMCLIPPER_HOME to override (the tests do this).

Development mode (STREAMCLIPPER_DEV=1, see scripts/dev.ps1) needs its own
STREAMCLIPPER_HOME, so a development copy can never read or change the real app's files.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

HOME_ENV = "STREAMCLIPPER_HOME"
DEV_ENV = "STREAMCLIPPER_DEV"


def desktop_dir() -> Path:
    """The user's Desktop folder (it may have been moved, e.g. into OneDrive)."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        # CSIDL_DESKTOPDIRECTORY = 0x10: the real folder, wherever Windows keeps it
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    return Path.home() / "Desktop"


def dev_mode() -> bool:
    """True for a development copy: dry-run uploads by default, its own replay folder, and
    no changes to the Windows task."""
    return os.environ.get(DEV_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def home_overridden() -> bool:
    return bool(os.environ.get(HOME_ENV))


def app_dir(create: bool = True) -> Path:
    override = os.environ.get(HOME_ENV)
    if dev_mode() and not override:
        raise RuntimeError(
            "Development mode needs its own app folder: set STREAMCLIPPER_HOME to a "
            "separate folder (scripts/dev.ps1 does this), so the real app's data is "
            "never used.")
    if override:
        path = Path(override)
    elif sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        path = Path(base) / "StreamClipper"
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        path = Path(base) / "stream-clipper"
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def log_dir() -> Path:
    path = app_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def env_file() -> Path:
    return app_dir() / ".env"


def default_config_file() -> Path:
    return app_dir() / "config.toml"


def default_client_secret() -> Path:
    return app_dir() / "client_secret.json"


def default_token_file() -> Path:
    return app_dir() / "token.json"


def default_scheduler_client_secret() -> Path:
    return app_dir() / "shorts-scheduler-client-secret.json"


def default_scheduler_token_file() -> Path:
    return app_dir() / "shorts-scheduler-token.json"


def queue_db() -> Path:
    return app_dir() / "queue.sqlite3"


def shorts_scheduler_db() -> Path:
    return app_dir() / "shorts-scheduler.sqlite3"


def shorts_scheduler_lock() -> Path:
    return app_dir() / "shorts-scheduler.lock"


def icon_file(kind: str) -> Path:
    """Shortlark's logo shipped with the app: "ico" (Windows icon) or "png" (256 px)."""
    return Path(__file__).parent / "data" / f"shortlark.{kind}"
