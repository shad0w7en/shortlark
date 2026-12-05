"""Where Shortlark keeps its per-user files.

Secrets (client_secret.json, token.json, .env) live in the app folder, never in the repo:
  Windows: %APPDATA%\\StreamClipper
  Other:   $XDG_CONFIG_HOME/stream-clipper (default ~/.config/stream-clipper)
Set STREAMCLIPPER_HOME to override (the tests do this).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

HOME_ENV = "STREAMCLIPPER_HOME"


def app_dir(create: bool = True) -> Path:
    override = os.environ.get(HOME_ENV)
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
