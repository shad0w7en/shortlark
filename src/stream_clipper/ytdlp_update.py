"""Update yt-dlp without a new Shortlark release.

YouTube changes often and yt-dlp ships fixes every few weeks. The app bundles one yt-dlp;
this downloads a newer one from PyPI into the app folder and uses it instead. If the
download will not load, Shortlark forgets it and goes back to the bundled copy.

PyPI JSON API (docs.pypi.org/api/json, checked Dec 2026): GET /pypi/<project>/json gives
info.version and `urls`, the files of the latest release, each with packagetype, filename,
url, digests.sha256, yanked and requires_python.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.metadata
import io
import json
import re
import shutil
import sys
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import ModuleType

from stream_clipper import __version__, paths
from stream_clipper.log import get_logger

log = get_logger("ytdlp_update")
PYPI_URL = "https://pypi.org/pypi/yt-dlp/json"
MAX_DOWNLOAD = 60 * 1024 * 1024
Fetch = Callable[[str], bytes]


class UpdateError(Exception):
    """Shown to the user as is: what happened and what to do."""


@dataclass(frozen=True)
class Found:
    latest: str
    current: str
    url: str
    sha256: str
    requires_python: str

    @property
    def newer(self) -> bool:
        return _key(self.latest) > _key(self.current)


def fetch_url(url: str) -> bytes:
    import urllib.request

    if not url.startswith("https://"):
        raise UpdateError("The yt-dlp download address was not secure, so it was not used.")
    request = urllib.request.Request(url, headers={"User-Agent": f"Shortlark/{__version__}"})
    with urllib.request.urlopen(request, timeout=60) as response:
        data = response.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise UpdateError("The yt-dlp download was unexpectedly large, so it was not used.")
    return data


def _key(version: str | None) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version or ""))


def _folder() -> Path:
    return paths.app_dir() / "yt-dlp"


def bundled_version() -> str | None:
    """The yt-dlp that came with this Shortlark (the download holds no package metadata)."""
    try:
        return importlib.metadata.version("yt-dlp")
    except importlib.metadata.PackageNotFoundError:
        return None


def active_version() -> str | None:
    """The downloaded version that is switched on, if its files are all there."""
    try:
        version = (_folder() / "active.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    ok = re.fullmatch(r"[\d.]+", version) and \
        (_folder() / version / "yt_dlp" / "__init__.py").is_file()
    return version if ok else None


def download_to_use() -> Path | None:
    """The downloaded copy's folder, when it is newer than the bundled yt-dlp."""
    version = active_version()
    if version and _key(version) > _key(bundled_version()):
        return _folder() / version
    return None


def status() -> dict[str, object]:
    chosen = download_to_use()
    if chosen is not None:
        return {"version": chosen.name, "downloaded": True}
    return {"version": bundled_version() or "not installed", "downloaded": False}


def check(fetch: Fetch = fetch_url) -> Found:
    log.info("step=ytdlp-update source=pypi Checking for a newer yt-dlp.")
    try:
        data = json.loads(fetch(PYPI_URL))
        latest = data["info"]["version"]
        wheel = next(f for f in data["urls"] if f.get("packagetype") == "bdist_wheel"
                     and f["filename"].endswith("-py3-none-any.whl") and not f.get("yanked"))
    except UpdateError:
        raise
    except Exception as exc:
        log.warning("step=ytdlp-update source=pypi Check failed: %s", exc)
        raise UpdateError("Could not check for a yt-dlp update. Check your internet "
                          "connection and try again later.") from exc
    current = str(status()["version"])
    return Found(latest, current, wheel["url"], wheel["digests"]["sha256"],
                 wheel.get("requires_python") or "")


def _python_ok(requires: str) -> bool:
    for clause in requires.split(","):
        match = re.fullmatch(r"\s*>=\s*(\d+)\.(\d+)\s*", clause)
        if match and sys.version_info[:2] < (int(match[1]), int(match[2])):
            return False
    return True


def install(fetch: Fetch, found: Found) -> str:
    """Download, check and switch on `found`. Returns the version now in use."""
    if not _python_ok(found.requires_python):
        raise UpdateError(f"yt-dlp {found.latest} needs a newer Shortlark. Install the "
                          "latest Shortlark release to get it.")
    log.info("step=ytdlp-update source=pypi Downloading yt-dlp %s.", found.latest)
    data = fetch(found.url)
    if hashlib.sha256(data).hexdigest() != found.sha256.lower():
        log.warning("step=ytdlp-update source=pypi Download hash did not match.")
        raise UpdateError("The yt-dlp download was damaged, so it was not used. Try again.")

    target = _folder() / found.latest
    partial = _folder() / f"{found.latest}.partial"
    shutil.rmtree(partial, ignore_errors=True)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for member in archive.infolist():
                parts = PurePosixPath(member.filename).parts
                if ".." in parts or member.filename.startswith("/") or "\\" in member.filename:
                    raise UpdateError("The yt-dlp download had an unexpected file, so it "
                                      "was not used.")
                if parts and parts[0] == "yt_dlp" and not member.is_dir():
                    destination = partial.joinpath(*parts)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(archive.read(member))
    except zipfile.BadZipFile as exc:
        shutil.rmtree(partial, ignore_errors=True)
        raise UpdateError("The yt-dlp download was damaged, so it was not used.") from exc
    except UpdateError:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    if not (partial / "yt_dlp" / "__init__.py").is_file():
        shutil.rmtree(partial, ignore_errors=True)
        raise UpdateError("The yt-dlp download was incomplete, so it was not used.")

    shutil.rmtree(target, ignore_errors=True)
    partial.rename(target)
    (_folder() / "active.txt").write_text(found.latest, encoding="utf-8")
    for old in _folder().iterdir():
        if old.is_dir() and old != target:
            shutil.rmtree(old, ignore_errors=True)
    log.info("step=ytdlp-update Installed yt-dlp %s; it is used from the next run.",
             found.latest)
    return found.latest


def use_built_in() -> None:
    """Forget any downloaded yt-dlp; the bundled one is used from the next run."""
    shutil.rmtree(_folder(), ignore_errors=True)
    log.info("step=ytdlp-update Switched back to the yt-dlp built into Shortlark.")


def import_yt_dlp() -> ModuleType:
    """Import yt-dlp, preferring a newer download; fall back if the download is broken."""
    chosen = download_to_use()
    if chosen is None or "yt_dlp" in sys.modules:
        return importlib.import_module("yt_dlp")
    sys.path.insert(0, str(chosen))
    try:
        return importlib.import_module("yt_dlp")
    except Exception as exc:
        log.warning("step=ytdlp-update Downloaded yt-dlp %s would not load (%s); using the "
                    "built-in copy instead.", chosen.name, exc)
        sys.path.remove(str(chosen))
        for name in [n for n in sys.modules if n == "yt_dlp" or n.startswith("yt_dlp.")]:
            del sys.modules[name]
        use_built_in()
        return importlib.import_module("yt_dlp")
