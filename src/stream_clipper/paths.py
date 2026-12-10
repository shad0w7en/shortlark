"""Where Shortlark keeps its per-user files.

Secrets (client_secret.json, token.json, .env) live in the app folder, never in the repo:
  Windows: %APPDATA%\\Shortlark
  Other:   $XDG_CONFIG_HOME/shortlark (default ~/.config/shortlark)
Set STREAMCLIPPER_HOME to override (the tests do this).

Versions up to 1.6.1 used %APPDATA%\\StreamClipper. The first time 1.6.2 or later starts,
that folder is MOVED to the new name (settings, sign-in, queue, logs), so the sign-in lives
in one place only and "Disconnect and delete my data" covers it. If the old folder is in
use, it is copied instead and the old copy of the sign-in (token.json) is deleted.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

HOME_ENV = "STREAMCLIPPER_HOME"
FOLDER_WINDOWS, FOLDER_OTHER = "Shortlark", "shortlark"
OLD_FOLDER_WINDOWS, OLD_FOLDER_OTHER = "StreamClipper", "stream-clipper"
DATABASES = ("queue.sqlite3",)
TEXT_WITH_PATHS = ("config.toml", ".env")
# Not worth copying when the old folder is in use: locks, SQLite side files (the databases
# are copied through SQLite instead) and the window's browser cache.
SKIP_ON_COPY = ("*.lock", "*.sqlite3", "*.sqlite3-wal", "*.sqlite3-shm", "webview")

log = logging.getLogger("stream_clipper.paths")
_checked: set[Path] = set()


def _base() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming"))
    return Path(os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config"))


def old_dir() -> Path:
    """Where Shortlark 1.6.1 and earlier kept everything."""
    return _base() / (OLD_FOLDER_WINDOWS if sys.platform == "win32" else OLD_FOLDER_OTHER)


def app_dir(create: bool = True) -> Path:
    override = os.environ.get(HOME_ENV)
    if override:
        path = Path(override)
    else:
        path = _base() / (FOLDER_WINDOWS if sys.platform == "win32" else FOLDER_OTHER)
        if create and path not in _checked:
            _checked.add(path)
            move_old_folder(old_dir(), path)
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def move_old_folder(old: Path, new: Path) -> str:
    """Move the old app folder to its new name, once. Returns "moved", "copied" or ""
    (nothing to do: no old folder, or the new one already has files). Never raises."""
    try:
        if not old.is_dir() or (new.exists() and any(new.iterdir())):
            return ""
        if new.exists():
            new.rmdir()                       # empty: made by something else first
        new.parent.mkdir(parents=True, exist_ok=True)
        try:
            old.rename(new)
            how = "moved"
        except OSError:                       # in use (an older Shortlark is running)
            # Copy beside it, then rename into place in one step: another Shortlark
            # starting at the same moment never sees a half-copied folder.
            part = new.with_name(f"{new.name}.copying-{os.getpid()}")
            _copy_folder(old, part)
            try:
                part.rename(new)
            except OSError:                   # the other one finished first: use its copy
                shutil.rmtree(part, ignore_errors=True)
                return ""
            (old / "token.json").unlink(missing_ok=True)   # one sign-in, in one place
            how = "copied"
        for name in TEXT_WITH_PATHS:
            _repoint(new / name, old, new)
        log.warning("Shortlark's folder is now %s (%s from %s).", new, how, old)
        return how
    except OSError as exc:
        log.warning("Could not move %s to %s: %s", old, new, exc)
        return ""


def _copy_folder(old: Path, new: Path) -> None:
    try:
        shutil.copytree(old, new, ignore=shutil.ignore_patterns(*SKIP_ON_COPY),
                        dirs_exist_ok=True)
    except shutil.Error as exc:               # some files were locked; the rest is copied
        log.warning("Some files in %s could not be copied: %s", old, exc)
    for name in DATABASES:
        src, dst = old / name, new / name
        if src.is_file():
            try:
                # closing(): a sqlite3 connection's own "with" commits but never closes.
                with closing(sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)) as a, \
                        closing(sqlite3.connect(dst)) as b:
                    a.backup(b)
            except sqlite3.Error as exc:
                log.warning("Could not copy %s: %s", name, exc)


def _repoint(file: Path, old: Path, new: Path) -> None:
    """Settings that name a file in the old folder now name it in the new one."""
    if not file.is_file():
        return
    try:
        text = file.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return
    # One pass, whole folder names only: the new folder's name may start with the old
    # one's (Shortlark -> Shortlark-AI), so a second pass must never see a replaced path.
    # Windows paths ignore case: C:\\Users\\...\\streamclipper is the same folder.
    forms = {str(old).replace("\\", "\\\\"): str(new).replace("\\", "\\\\"),
             str(old): str(new), old.as_posix(): new.as_posix()}
    lowered = {before.lower(): after for before, after in forms.items()}
    pattern = "|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True))
    changed = re.sub(f"(?:{pattern})(?![\\w-])", lambda m: lowered[m.group(0).lower()], text,
                     flags=re.IGNORECASE)
    if changed != text:
        file.write_text(changed, encoding="utf-8")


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


def uploader_lock() -> Path:
    """Held by whichever app (tray, window or command line) is uploading clips."""
    return app_dir() / "uploader.lock"


def icon_file(kind: str) -> Path:
    """Shortlark's logo shipped with the app: "ico" (Windows icon) or "png" (256 px)."""
    return Path(__file__).parent / "data" / f"shortlark.{kind}"
