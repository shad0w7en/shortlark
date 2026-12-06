"""The one-time NVIDIA GPU file download, with a fake download (no network)."""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

import pytest

from stream_clipper import gpu_pack, transcribe


def wheel_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


GOOD = wheel_bytes({"nvidia/cublas/bin/cublas64_12.dll": b"blas",
                    "nvidia/cublas/bin/cublasLt64_12.dll": b"blaslt",
                    "nvidia/cublas/bin/nvblas64_12.dll": b"not wanted"})


class FakeDownload:
    def __init__(self, data: bytes = GOOD, error: Exception | None = None):
        self.data, self.error, self.calls = data, error, []

    def __call__(self, url: str, target: Path, max_bytes: int) -> str:
        self.calls.append((url, max_bytes))
        if self.error:
            raise self.error
        target.write_bytes(self.data)
        return hashlib.sha256(self.data).hexdigest()


@pytest.fixture(autouse=True)
def only_the_app_folder(monkeypatch):
    """The dev venv has NVIDIA's pip package; look only in the app's own GPU folder."""
    def dirs():
        folder = transcribe.gpu_dir()
        return [folder] if all((folder / d).is_file() for d in transcribe.CUBLAS_DLLS) else []
    monkeypatch.setattr(gpu_pack, "cuda_dirs", dirs)


def test_install_keeps_only_the_two_dlls():
    fake = FakeDownload()
    folder = gpu_pack.install(fake, sha256=hashlib.sha256(GOOD).hexdigest(), size=len(GOOD))
    assert folder == transcribe.gpu_dir()
    assert sorted(p.name for p in folder.iterdir()) == ["cublas64_12.dll",
                                                        "cublasLt64_12.dll"]
    assert (folder / "cublasLt64_12.dll").read_bytes() == b"blaslt"
    assert fake.calls == [(gpu_pack.URL, len(GOOD) + 1024)]


def test_the_pinned_download_is_nvidias_windows_wheel():
    assert gpu_pack.URL.startswith("https://files.pythonhosted.org/")
    assert gpu_pack.URL.endswith(f"nvidia_cublas_cu12-{gpu_pack.VERSION}-py3-none-win_amd64.whl")
    assert len(gpu_pack.SHA256) == 64


def test_a_damaged_download_is_not_used():
    with pytest.raises(gpu_pack.GpuPackError, match="damaged"):
        gpu_pack.install(FakeDownload(), sha256="0" * 64)
    assert not list(transcribe.gpu_dir().iterdir())          # nothing left behind


def test_a_download_without_the_dlls_is_not_used():
    data = wheel_bytes({"nvidia/cublas/bin/cublas64_12.dll": b"only one"})
    with pytest.raises(gpu_pack.GpuPackError, match="expected files"):
        gpu_pack.install(FakeDownload(data), sha256=hashlib.sha256(data).hexdigest())
    assert not (transcribe.gpu_dir() / "cublasLt64_12.dll").exists()


def test_ensure_downloads_once_then_uses_the_files(monkeypatch):
    fake = FakeDownload()
    monkeypatch.setattr(gpu_pack, "SHA256", hashlib.sha256(GOOD).hexdigest())
    monkeypatch.setattr(gpu_pack.install, "__defaults__",
                        (gpu_pack.download_file, gpu_pack.URL, gpu_pack.SHA256, gpu_pack.SIZE))
    assert gpu_pack.ensure(fake) and gpu_pack.ensure(fake)
    assert len(fake.calls) == 1


def test_a_failed_download_waits_a_day_before_trying_again():
    now = [1_000_000.0]
    fake = FakeDownload(error=OSError("connection reset"))
    assert gpu_pack.ensure(fake, clock=lambda: now[0]) is False
    now[0] += 3600
    assert gpu_pack.ensure(fake, clock=lambda: now[0]) is False      # too soon: not tried
    assert len(fake.calls) == 1
    now[0] += gpu_pack.RETRY_SECONDS
    assert gpu_pack.ensure(fake, clock=lambda: now[0]) is False
    assert len(fake.calls) == 2


def test_only_secure_addresses_are_downloaded(tmp_path):
    with pytest.raises(gpu_pack.GpuPackError, match="not secure"):
        gpu_pack.download_file("http://example.invalid/x.whl", tmp_path / "x", 10)
