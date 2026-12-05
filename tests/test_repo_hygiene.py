from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_scanner():
    spec = importlib.util.spec_from_file_location("secret_scan", ROOT / "scripts" /
                                                  "secret_scan.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_secret_scan_finds_secrets(tmp_path):
    scanner = load_scanner()
    (tmp_path / "client_secret_123.json").write_text("{}")
    (tmp_path / "token.json").write_text("{}")
    (tmp_path / ".env").write_text("x=1")
    fake_key = "AIza" + "B" * 35
    fake_secret = "GOCSPX-" + "a" * 28
    (tmp_path / "code.py").write_text(f'KEY = "{fake_key}"\nS = "{fake_secret}"\n')
    pw_line = "STREAMCLIPPER_OBS_" + 'PASSWORD="hunter22"\n'
    (tmp_path / "ok.env.txt").write_text(pw_line)
    (tmp_path / "fine.py").write_text(f'K = "{fake_key}"  # secret-scan: allow\n')
    problems = scanner.scan(sorted(tmp_path.iterdir()))
    text = "\n".join(problems)
    assert "client_secret_123.json" in text and "token.json" in text
    assert ".env: this file" in text
    assert "Google API key" in text and "Google OAuth client secret" in text
    assert "OBS password" in text
    assert "fine.py" not in text


def test_repo_is_clean():
    scanner = load_scanner()
    files = [p for p in ROOT.rglob("*") if p.is_file()]
    assert scanner.scan(files) == []


def test_gitignore_covers_secrets():
    gi = (ROOT / ".gitignore").read_text()
    for needle in ["client_secret*.json", "token.json", ".env", "*.mkv", "*.mp4"]:
        assert needle in gi


def test_root_example_config_matches_packaged_one():
    packaged = ROOT / "src" / "stream_clipper" / "data" / "config.example.toml"
    assert (ROOT / "config.example.toml").read_text() == packaged.read_text()


def test_windows_installer_paths_resolve_from_repository_root():
    script = ROOT / "packaging" / "StreamClipper.iss"
    setup = {}
    for line in script.read_text().splitlines():
        if line == "[Tasks]":
            break
        if line.startswith(("LicenseFile=", "OutputDir=")):
            key, value = line.split("=", 1)
            setup[key] = value

    assert (script.parent / setup["LicenseFile"]).resolve() == (ROOT / "LICENSE").resolve()
    assert (script.parent / setup["OutputDir"]).resolve() == ROOT.resolve()
