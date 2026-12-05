"""Updating yt-dlp from PyPI without a new Shortlark release (fake PyPI, no network)."""

from __future__ import annotations

import hashlib
import io
import json
import sys
import zipfile

import pytest

from stream_clipper import paths, ytdlp_update
from stream_clipper.ytdlp_update import UpdateError

PYPI = "https://pypi.org/pypi/yt-dlp/json"


def wheel(version: str, extra: dict[str, str] | None = None, init: str = "") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("yt_dlp/__init__.py", init or f"__version__ = '{version}'\n")
        archive.writestr("yt_dlp/version.py", f"__version__ = '{version}'\n")
        archive.writestr(f"yt_dlp-{version}.dist-info/METADATA", "Name: yt-dlp\n")
        for name, text in (extra or {}).items():
            archive.writestr(name, text)
    return buffer.getvalue()


class FakePyPI:
    def __init__(self, version: str, data: bytes, sha256: str | None = None,
                 requires_python: str = ">=3.10"):
        self.version, self.data, self.requests = version, data, []
        self.sha256 = sha256 or hashlib.sha256(data).hexdigest()
        self.requires_python = requires_python

    def __call__(self, url: str) -> bytes:
        self.requests.append(url)
        if url == PYPI:
            name = f"yt_dlp-{self.version}-py3-none-any.whl"
            return json.dumps({"info": {"version": self.version}, "urls": [
                {"packagetype": "sdist", "filename": f"yt_dlp-{self.version}.tar.gz",
                 "url": "https://files.example/sdist", "digests": {"sha256": "x"},
                 "yanked": False, "requires_python": self.requires_python},
                {"packagetype": "bdist_wheel", "filename": name,
                 "url": "https://files.example/wheel", "digests": {"sha256": self.sha256},
                 "yanked": False, "requires_python": self.requires_python},
            ]}).encode()
        assert url == "https://files.example/wheel"
        return self.data


@pytest.fixture
def bundled(monkeypatch):
    monkeypatch.setattr(ytdlp_update, "bundled_version", lambda: "2026.11.23")


def test_check_finds_a_newer_wheel(bundled):
    pypi = FakePyPI("2026.12.1", wheel("2026.12.1"))
    found = ytdlp_update.check(pypi)

    assert found.newer and found.latest == "2026.12.1" and found.current == "2026.11.23"
    assert found.url == "https://files.example/wheel"
    assert pypi.requests == [PYPI]
    assert not ytdlp_update.check(FakePyPI("2026.11.23", b"")).newer


def test_install_checks_the_hash_and_keeps_only_yt_dlp(bundled):
    old = FakePyPI("2026.12.1", wheel("2026.12.1"))
    ytdlp_update.install(old, ytdlp_update.check(old))
    new = FakePyPI("2026.12.9", wheel("2026.12.9"))
    assert ytdlp_update.install(new, ytdlp_update.check(new)) == "2026.12.9"

    folder = paths.app_dir() / "yt-dlp"
    assert ytdlp_update.active_version() == "2026.12.9"
    assert (folder / "2026.12.9" / "yt_dlp" / "version.py").is_file()
    assert not (folder / "2026.12.9" / "yt_dlp-2026.12.9.dist-info").exists()
    assert not (folder / "2026.12.1").exists()                  # older download removed
    assert ytdlp_update.status() == {"version": "2026.12.9", "downloaded": True}


def test_a_damaged_or_unsafe_download_is_refused(bundled):
    damaged = FakePyPI("2026.12.1", wheel("2026.12.1"), sha256="0" * 64)
    with pytest.raises(UpdateError, match="damaged"):
        ytdlp_update.install(damaged, ytdlp_update.check(damaged))

    unsafe = FakePyPI("2026.12.1", wheel("2026.12.1", {"yt_dlp/../../evil.py": "x"}))
    with pytest.raises(UpdateError, match="unexpected file"):
        ytdlp_update.install(unsafe, ytdlp_update.check(unsafe))

    too_new = FakePyPI("2026.12.1", wheel("2026.12.1"), requires_python=">=3.99")
    with pytest.raises(UpdateError, match="newer Shortlark"):
        ytdlp_update.install(too_new, ytdlp_update.check(too_new))

    assert ytdlp_update.active_version() is None
    assert ytdlp_update.status() == {"version": "2026.11.23", "downloaded": False}


def test_a_newer_built_in_version_wins_after_an_app_update(monkeypatch):
    monkeypatch.setattr(ytdlp_update, "bundled_version", lambda: "2026.11.23")
    pypi = FakePyPI("2026.12.1", wheel("2026.12.1"))
    ytdlp_update.install(pypi, ytdlp_update.check(pypi))
    assert ytdlp_update.download_to_use() is not None

    monkeypatch.setattr(ytdlp_update, "bundled_version", lambda: "2027.1.5")
    assert ytdlp_update.download_to_use() is None
    assert ytdlp_update.status() == {"version": "2027.1.5", "downloaded": False}


def test_a_broken_download_falls_back_to_the_built_in_copy(monkeypatch):
    monkeypatch.setattr(ytdlp_update, "bundled_version", lambda: "2000.1.1")
    pypi = FakePyPI("2026.12.1", wheel("2026.12.1", init="raise RuntimeError('broken')\n"))
    ytdlp_update.install(pypi, ytdlp_update.check(pypi))
    monkeypatch.setattr(sys, "path", list(sys.path))
    for name in [n for n in sys.modules if n == "yt_dlp" or n.startswith("yt_dlp.")]:
        monkeypatch.delitem(sys.modules, name)

    module = ytdlp_update.import_yt_dlp()

    assert hasattr(module, "YoutubeDL")                         # the real, built-in one
    assert ytdlp_update.active_version() is None
    assert not any("yt-dlp" in entry for entry in sys.path)


def test_use_built_in_removes_the_download(bundled):
    pypi = FakePyPI("2026.12.1", wheel("2026.12.1"))
    ytdlp_update.install(pypi, ytdlp_update.check(pypi))
    ytdlp_update.use_built_in()
    assert ytdlp_update.active_version() is None
    assert not (paths.app_dir() / "yt-dlp" / "2026.12.1").exists()


def test_only_secure_addresses_are_fetched():
    with pytest.raises(UpdateError, match="not secure"):
        ytdlp_update.fetch_url("http://pypi.org/pypi/yt-dlp/json")
