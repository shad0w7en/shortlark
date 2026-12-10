"""1.6.2 renames the app folder from StreamClipper to Shortlark, once."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from stream_clipper import paths


def old_folder(tmp_path: Path) -> Path:
    old = tmp_path / "StreamClipper"
    (old / "logs").mkdir(parents=True)
    (old / "logs" / "stream-clipper.log").write_text("old log\n", encoding="utf-8")
    (old / "token.json").write_text('{"refresh_token": "x"}', encoding="utf-8")
    (old / ".env").write_text(
        f'STREAMCLIPPER_YOUTUBE_TOKEN_FILE="{old / "token.json"}"\n', encoding="utf-8")
    (old / "config.toml").write_text(
        f'[youtube]\nclient_secret_file = "{str(old / "c.json").replace(chr(92), chr(92) * 2)}"\n',
        encoding="utf-8")
    db = sqlite3.connect(old / "queue.sqlite3")
    db.execute("CREATE TABLE uploads (id INTEGER PRIMARY KEY, title TEXT)")
    db.execute("INSERT INTO uploads (title) VALUES ('Clip A')")
    db.commit()
    db.close()
    return old


def test_old_folder_is_moved_and_its_paths_follow(tmp_path):
    old, new = old_folder(tmp_path), tmp_path / "Shortlark"
    assert paths.move_old_folder(old, new) == "moved"
    assert not old.exists()
    assert (new / "token.json").is_file() and (new / "logs" / "stream-clipper.log").is_file()
    assert str(new / "token.json") in (new / ".env").read_text(encoding="utf-8")
    assert "StreamClipper" not in (new / ".env").read_text(encoding="utf-8")
    assert "StreamClipper" not in (new / "config.toml").read_text(encoding="utf-8")


def test_nothing_happens_twice_or_without_an_old_folder(tmp_path):
    old, new = old_folder(tmp_path), tmp_path / "Shortlark"
    new.mkdir()
    (new / "config.toml").write_text("", encoding="utf-8")
    assert paths.move_old_folder(old, new) == ""              # new folder already in use
    assert (old / "token.json").is_file()
    assert paths.move_old_folder(tmp_path / "missing", tmp_path / "x") == ""


def test_an_empty_new_folder_does_not_stop_the_move(tmp_path):
    old, new = old_folder(tmp_path), tmp_path / "Shortlark"
    new.mkdir()
    assert paths.move_old_folder(old, new) == "moved"
    assert (new / "queue.sqlite3").is_file()


def test_folder_in_use_is_copied_and_the_old_sign_in_removed(tmp_path, monkeypatch):
    old, new = old_folder(tmp_path), tmp_path / "Shortlark"
    (old / "uploader.lock").write_text("", encoding="utf-8")

    real_rename = Path.rename

    def busy(self, target):
        if self == old:
            raise PermissionError("in use")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", busy)
    assert paths.move_old_folder(old, new) == "copied"
    assert (new / "token.json").is_file() and not (old / "token.json").exists()
    assert not (new / "uploader.lock").exists()
    db = sqlite3.connect(new / "queue.sqlite3")
    assert db.execute("SELECT title FROM uploads").fetchall() == [("Clip A",)]
    db.close()
    assert str(new / "token.json") in (new / ".env").read_text(encoding="utf-8")


def test_app_dir_uses_the_new_name(monkeypatch, tmp_path):
    monkeypatch.delenv(paths.HOME_ENV)
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    old = paths.old_dir()
    old.mkdir()
    (old / "token.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(paths, "_checked", set())
    home = paths.app_dir()
    assert home.name in ("Shortlark", "shortlark")
    assert (home / "token.json").is_file() and not old.exists()


def test_paths_written_in_other_letter_case_follow_too(tmp_path):
    old, new = old_folder(tmp_path), tmp_path / "Shortlark"
    line = f'STREAMCLIPPER_YOUTUBE_TOKEN_FILE="{str(old).upper()}\\token.json"\n'
    (old / ".env").write_text(line, encoding="utf-8")
    paths.move_old_folder(old, new)
    text = (new / ".env").read_text(encoding="utf-8")
    assert str(new) in text and "STREAMCLIPPER\\" not in text


def test_a_copy_appears_all_at_once_and_a_second_copier_backs_off(tmp_path, monkeypatch):
    old, new = old_folder(tmp_path), tmp_path / "Shortlark"
    real_rename = Path.rename

    def old_in_use(self, target):
        if self == old:
            raise PermissionError("in use")
        assert not new.exists()                  # nothing half-copied was ever visible
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", old_in_use)
    assert paths.move_old_folder(old, new) == "copied"
    assert (new / "token.json").is_file() and not (old / "token.json").exists()
    assert not list(tmp_path.glob("*.copying-*"))


def test_when_another_shortlark_finishes_the_copy_first_its_copy_is_kept(tmp_path,
                                                                         monkeypatch):
    old, new = old_folder(tmp_path), tmp_path / "Shortlark"
    real_rename = Path.rename

    def other_wins(self, target):
        if self == old:
            raise PermissionError("in use")
        new.mkdir()
        (new / "theirs.txt").write_text("", encoding="utf-8")   # the other copy landed
        raise FileExistsError(str(new))

    monkeypatch.setattr(Path, "rename", other_wins)
    assert paths.move_old_folder(old, new) == ""
    assert [p.name for p in new.iterdir()] == ["theirs.txt"]
    assert not list(tmp_path.glob("*.copying-*"))
    assert (old / "token.json").is_file()          # the winner deletes it, not us
    monkeypatch.setattr(Path, "rename", real_rename)
