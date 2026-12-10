"""Where Shortlark keeps its per-user files.

Secrets (client_secret.json, token.json, .env) live in the app folder, never in the repo:
  Windows: %APPDATA%\\ShortlarkPersonal
  Other:   $XDG_CONFIG_HOME/shortlark-personal (default ~/.config/shortlark-personal)
Set STREAMCLIPPER_HOME to override (the tests do this).

Shortlark Personal (1.4.2+) has its own folder, so the public Shortlark (1.6+), which uses
%APPDATA%\\StreamClipper, can never change it. The first time the personal folder is made,
the settings, sign-in and queue are COPIED from the old shared folder; the old folder is only
ever read.
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

HOME_ENV = "STREAMCLIPPER_HOME"
FOLDER_WINDOWS, FOLDER_OTHER = "ShortlarkPersonal", "shortlark-personal"
OLD_FOLDER_WINDOWS, OLD_FOLDER_OTHER = "StreamClipper", "stream-clipper"
# Copied once from the old shared folder. Databases go through SQLite's backup API so a
# copy taken while another Shortlark has them open is still complete (WAL included).
COPY_FILES = ("config.toml", ".env", "client_secret.json", "token.json")
COPY_DATABASES = ("queue.sqlite3", "shorts-scheduler.sqlite3")
TEXT_WITH_PATHS = ("config.toml", ".env")

log = logging.getLogger("stream_clipper.paths")
_checked: set[Path] = set()


def _base() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming"))
    return Path(os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config"))


def old_shared_dir() -> Path:
    """The folder 1.4.1 and earlier shared with the public Shortlark. Read only."""
    return _base() / (OLD_FOLDER_WINDOWS if sys.platform == "win32" else OLD_FOLDER_OTHER)


def app_dir(create: bool = True) -> Path:
    override = os.environ.get(HOME_ENV)
    if override:
        path = Path(override)
    else:
        path = _base() / (FOLDER_WINDOWS if sys.platform == "win32" else FOLDER_OTHER)
    if create:
        path.mkdir(parents=True, exist_ok=True)
        if not override and path not in _checked:
            _checked.add(path)
            copy_from_old_folder(old_shared_dir(), path)
    return path


def copy_from_old_folder(old: Path, new: Path) -> list[str]:
    """First start of Shortlark Personal: copy settings, sign-in and queue from the old
    shared folder. Only when the new folder has no settings or sign-in yet; never
    overwrites a file and never writes to `old`. Returns the names copied."""
    if not old.is_dir() or old.resolve() == new.resolve():
        return []
    if (new / "config.toml").exists() or (new / ".env").exists() or \
            (new / "token.json").exists():
        return []
    copied: list[str] = []
    for name in COPY_FILES:
        src, dst = old / name, new / name
        if src.is_file() and not dst.exists():
            try:
                if name in TEXT_WITH_PATHS:
                    text = src.read_text(encoding="utf-8-sig")
                    dst.write_text(_point_at(text, old, new), encoding="utf-8")
                else:
                    shutil.copy2(src, dst)
                copied.append(name)
            except (OSError, UnicodeDecodeError) as exc:
                log.warning("Could not copy %s from %s: %s", name, old, exc)
    for name in COPY_DATABASES:
        src, dst = old / name, new / name
        if src.is_file() and not dst.exists():
            try:
                # closing(): a sqlite3 connection's own "with" commits but never closes.
                with closing(sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)) as a, \
                        closing(sqlite3.connect(dst)) as b:
                    a.backup(b)
                copied.append(name)
            except sqlite3.Error as exc:
                log.warning("Could not copy %s from %s: %s", name, old, exc)
                dst.unlink(missing_ok=True)
    if copied:
        log.warning("Shortlark Personal: copied %s from %s to %s (the old folder is left as "
                    "it is).", ", ".join(copied), old, new)
    return copied


def _point_at(text: str, old: Path, new: Path) -> str:
    """Settings that name a file in the old folder now name the copy in the new one."""
    pairs = [(str(old).replace("\\", "\\\\"), str(new).replace("\\", "\\\\")),  # TOML escapes
             (str(old), str(new)), (old.as_posix(), new.as_posix())]
    for before, after in pairs:
        text = text.replace(before, after)
    return text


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


def queue_db() -> Path:
    return app_dir() / "queue.sqlite3"


def shorts_scheduler_db() -> Path:
    return app_dir() / "shorts-scheduler.sqlite3"


def shorts_scheduler_lock() -> Path:
    return app_dir() / "shorts-scheduler.lock"


def uploader_lock() -> Path:
    """Held by whichever app (tray, window or command line) is uploading clips."""
    return app_dir() / "uploader.lock"


def icon_file(kind: str) -> Path:
    """Shortlark's logo shipped with the app: "ico" (Windows icon) or "png" (256 px)."""
    return Path(__file__).parent / "data" / f"shortlark.{kind}"
