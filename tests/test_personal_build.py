"""Shortlark Personal: its own folder, task, names and installer, apart from the public app."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from stream_clipper import APP_NAME, automation, paths

ROOT = Path(__file__).resolve().parents[1]


def _old_folder(tmp_path: Path) -> Path:
    old = tmp_path / "Roaming" / "StreamClipper"
    old.mkdir(parents=True)
    (old / "config.toml").write_text(
        '[youtube]\ntoken_file = "' + str(old / "token.json").replace("\\", "\\\\") + '"\n',
        encoding="utf-8")
    (old / ".env").write_text(
        f"STREAMCLIPPER_YOUTUBE_CLIENT_SECRET_FILE={old / 'client_secret.json'}\n",
        encoding="utf-8")
    (old / "client_secret.json").write_text('{"installed": {}}', encoding="utf-8")
    (old / "token.json").write_text('{"token": "x"}', encoding="utf-8")
    with sqlite3.connect(old / "queue.sqlite3") as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE uploads (id INTEGER PRIMARY KEY, title TEXT)")
        db.execute("INSERT INTO uploads (title) VALUES ('kept')")
    return old


def _snapshot(folder: Path) -> dict[str, bytes]:
    """Every data file. SQLite's -shm index is shared memory that any reader updates (as
    the public app's own reads do), so it is left out."""
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())
            if p.is_file() and not p.name.endswith("-shm")}


def test_first_start_copies_settings_sign_in_and_queue(tmp_path: Path):
    old = _old_folder(tmp_path)
    before = _snapshot(old)
    new = tmp_path / "Roaming" / "ShortlarkPersonal"
    new.mkdir()

    copied = paths.copy_from_old_folder(old, new)

    assert set(copied) == {"config.toml", ".env", "client_secret.json", "token.json",
                           "queue.sqlite3"}
    with closing(sqlite3.connect(new / "queue.sqlite3")) as db:
        assert db.execute("SELECT title FROM uploads").fetchall() == [("kept",)]
    # Both databases are closed again: the copy can be moved or deleted at once.
    (new / "queue.sqlite3").rename(new / "moved.sqlite3")
    # Settings that named files in the old folder now name the copies.
    assert str(new / "client_secret.json") in (new / ".env").read_text(encoding="utf-8")
    toml = (new / "config.toml").read_text(encoding="utf-8")
    assert "ShortlarkPersonal" in toml and "StreamClipper" not in toml
    assert _snapshot(old) == before            # the old folder is never written to


def test_never_copies_over_an_existing_personal_setup(tmp_path: Path):
    old = _old_folder(tmp_path)
    new = tmp_path / "Roaming" / "ShortlarkPersonal"
    new.mkdir()
    (new / "token.json").write_text('{"token": "mine"}', encoding="utf-8")

    assert paths.copy_from_old_folder(old, new) == []
    assert (new / "token.json").read_text(encoding="utf-8") == '{"token": "mine"}'
    assert not (new / "queue.sqlite3").exists()


def test_nothing_to_copy_without_an_old_folder(tmp_path: Path):
    new = tmp_path / "new"
    new.mkdir()
    assert paths.copy_from_old_folder(tmp_path / "missing", new) == []


def test_default_folder_is_the_personal_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(paths.HOME_ENV)
    monkeypatch.setattr(paths.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    old = _old_folder(tmp_path)
    paths._checked.clear()

    folder = paths.app_dir()

    assert folder == tmp_path / "Roaming" / "ShortlarkPersonal"
    assert (folder / "token.json").is_file()       # copied on first start
    assert paths.old_shared_dir() == old


def test_home_override_never_copies(tmp_path: Path):
    _old_folder(tmp_path)
    assert not (paths.app_dir() / "token.json").exists()


def test_own_names_apart_from_the_public_app():
    assert APP_NAME == "Shortlark Personal"
    assert automation.TASK_NAME == "Shortlark Personal Shorts"
    assert automation.TASK_NAME != "Shortlark Shorts"   # 1.6+ deletes that one


def test_installer_and_release_are_separate_and_never_latest():
    iss = (ROOT / "packaging" / "Shortlark.iss").read_text(encoding="utf-8")
    assert "32B6C7CF-7A29-4F96-A24F-62CE16310715" not in iss   # the public app's AppId
    assert '#define AppName "Shortlark Personal"' in iss
    assert "Programs\\Shortlark Personal" in iss
    assert "OutputBaseFilename=ShortlarkPersonal-" in iss
    assert "schtasks" not in iss.lower()
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "prerelease: true" in workflow
    assert "make_latest: false" in workflow
    assert "ShortlarkPersonal-$env:PACKAGE_LABEL-windows-portable" in workflow
