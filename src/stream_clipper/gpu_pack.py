"""NVIDIA GPU files for fast speech recognition, downloaded once on first use.

CTranslate2 4.9 (CUDA 12) needs cublas64_12.dll and cublasLt64_12.dll (see transcribe.py).
They are NVIDIA's own files, so Shortlark does not ship them: on a PC with an NVIDIA GPU the
speech helper downloads NVIDIA's nvidia-cublas-cu12 wheel from PyPI once and keeps only those
two DLLs in transcribe.gpu_dir(). The exact file and its SHA-256 are pinned below, so nothing
else is ever used. If the download fails, speech recognition uses the CPU and the download is
tried again a day later.

Pinned from the PyPI JSON API (pypi.org/pypi/nvidia-cublas-cu12/12.9.2.10/json, checked
Dec 2026): the win_amd64 wheel is 553,162,896 bytes.
"""

from __future__ import annotations

import hashlib
import shutil
import time
import zipfile
from collections.abc import Callable
from pathlib import Path

from stream_clipper import __version__
from stream_clipper.log import get_logger
from stream_clipper.transcribe import CUBLAS_DLLS, cuda_dirs, gpu_dir

log = get_logger("gpu_pack")
VERSION = "12.9.2.10"
URL = ("https://files.pythonhosted.org/packages/20/e2/"
       "fc9a0e985249d873150276d5afb02e39a66817fedbf1a385724393e505ed/"
       "nvidia_cublas_cu12-12.9.2.10-py3-none-win_amd64.whl")
SHA256 = "623f43027d40d44ceadf0043f002bd25cf353e8f13ce90b9a87057019f560661"
SIZE = 553_162_896
WHEEL_DIR = "nvidia/cublas/bin"
RETRY_SECONDS = 24 * 3600
FAILED_FILE = "last-failed.txt"
Download = Callable[[str, Path, int], str]   # (url, file, max bytes) -> sha256 hex


class GpuPackError(Exception):
    """A plain-English reason the GPU files could not be set up."""


def download_file(url: str, target: Path, max_bytes: int) -> str:
    """Stream `url` into `target` and return its SHA-256 (never held in memory)."""
    import urllib.request

    if not url.startswith("https://"):
        raise GpuPackError("The GPU download address was not secure, so it was not used.")
    request = urllib.request.Request(url, headers={"User-Agent": f"Shortlark/{__version__}"})
    digest, total = hashlib.sha256(), 0
    with urllib.request.urlopen(request, timeout=60) as response, target.open("wb") as out:
        while chunk := response.read(1024 * 1024):
            total += len(chunk)
            if total > max_bytes:
                raise GpuPackError("The GPU download was unexpectedly large, so it was not "
                                   "used.")
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest()


def install(download: Download = download_file, url: str = URL, sha256: str = SHA256,
            size: int = SIZE) -> Path:
    """Download the pinned wheel and keep only the two DLLs. Returns their folder."""
    folder = gpu_dir()
    folder.mkdir(parents=True, exist_ok=True)
    wheel = folder / "download.partial"
    log.info("step=gpu-pack source=pypi Downloading NVIDIA GPU files (cuBLAS %s, about "
             "%d MB). This happens once.", VERSION, size // 2**20)
    started = time.monotonic()
    try:
        try:
            digest = download(url, wheel, size + 1024)
        except GpuPackError:
            raise
        except OSError as exc:
            raise GpuPackError(f"The GPU download failed ({exc}). Check the internet "
                               "connection; it is tried again tomorrow.") from None
        if digest != sha256:
            raise GpuPackError("The GPU download was damaged, so it was not used. It is "
                               "tried again tomorrow.")
        try:
            with zipfile.ZipFile(wheel) as archive:
                for dll in CUBLAS_DLLS:
                    part = folder / f"{dll}.partial"
                    with archive.open(f"{WHEEL_DIR}/{dll}") as src, part.open("wb") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
                    part.replace(folder / dll)
        except (zipfile.BadZipFile, KeyError) as exc:
            raise GpuPackError("The GPU download did not hold the expected files, so it "
                               "was not used.") from exc
    finally:
        wheel.unlink(missing_ok=True)
        for dll in CUBLAS_DLLS:
            (folder / f"{dll}.partial").unlink(missing_ok=True)
    (folder / FAILED_FILE).unlink(missing_ok=True)
    log.info("step=gpu-pack Installed the NVIDIA GPU files in %.0f s.",
             time.monotonic() - started)
    return folder


def ensure(download: Download = download_file,
           clock: Callable[[], float] = time.time) -> bool:
    """True when the GPU files are ready. Downloads them at most once a day."""
    if cuda_dirs():
        return True
    failed = gpu_dir() / FAILED_FILE
    try:
        last = float(failed.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        last = 0.0
    if clock() - last < RETRY_SECONDS:
        log.info("step=gpu-pack The GPU download failed recently; using the CPU for now.")
        return False
    try:
        install(download)
    except (GpuPackError, OSError) as exc:
        log.warning("step=gpu-pack source=pypi %s Speech recognition uses the CPU for now.",
                    exc)
        try:
            failed.parent.mkdir(parents=True, exist_ok=True)
            failed.write_text(str(clock()), encoding="utf-8")
        except OSError:
            pass
        return False
    return bool(cuda_dirs())
