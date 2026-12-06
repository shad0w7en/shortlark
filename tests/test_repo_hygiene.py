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
    script = ROOT / "packaging" / "Shortlark.iss"
    setup = {}
    for line in script.read_text().splitlines():
        if line == "[Tasks]":
            break
        if line.startswith(("LicenseFile=", "OutputDir=")):
            key, value = line.split("=", 1)
            setup[key] = value

    assert (script.parent / setup["LicenseFile"]).resolve() == (ROOT / "LICENSE").resolve()
    assert (script.parent / setup["OutputDir"]).resolve() == ROOT.resolve()


def test_installer_ships_what_the_release_builds_and_removes_old_names():
    import re
    import tomllib

    script = (ROOT / "packaging" / "Shortlark.iss").read_text()
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    built = set(re.findall(r"--name (\w+)", workflow))
    shipped = set(re.findall(r'Source: "\.\.\\dist\\(\w+)\.exe"', script))
    assert shipped == {"Shortlark", "ShortlarkCLI", "ShortlarkTray"}
    assert built == shipped | {"ShortlarkSpeech"}

    # AI Shorts speech recognition: a folder-style helper in {app}\speech, built after the
    # three main programs so its libraries never end up inside them
    assert workflow.index("--name ShortlarkSpeech") > workflow.index("--name ShortlarkTray")
    assert workflow.index('pip install ".[captions]"') > workflow.index("--name ShortlarkTray")
    assert "--onedir --console --name ShortlarkSpeech" in workflow
    assert "ShortlarkSpeech.exe --smoke-test" in workflow
    assert r'Source: "..\dist\ShortlarkSpeech\*"; DestDir: "{app}\speech"' in script
    assert r'Type: filesandordirs; Name: "{app}\speech"' in script   # no mixed old files
    assert r'Copy-Item dist\ShortlarkSpeech "$name\speech" -Recurse' in workflow
    assert "AppId={{32B6C7CF-7A29-4F96-A24F-62CE16310715}" in script  # upgrades in place
    for old in ("StreamClipperGUI.exe", "StreamClipper.exe", "StreamClipperTray.exe",
                "Stream Clipper.lnk"):
        assert old in script.split("[InstallDelete]")[1].split("[Files]")[0]

    code = script.split("[Code]")[1]                 # WebView2 check, never blocking
    assert "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" in code and "'pv'" in code
    assert "Abort" not in code and "InitializeSetup" not in code

    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["scripts"]
    assert scripts["shortlark"] == scripts["stream-clipper"] == "stream_clipper.cli:main"


def test_guide_screenshots_exist_and_ship_with_the_release():
    import re

    guide = (ROOT / "docs" / "GETTING_STARTED_FOR_STREAMERS.md").read_text(encoding="utf-8")
    used = set(re.findall(r"\]\(images/([\w-]+\.png)\)", guide))
    on_disk = {p.name for p in (ROOT / "docs" / "images").glob("*.png")}
    assert used and used == on_disk

    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    script = (ROOT / "packaging" / "Shortlark.iss").read_text()
    assert r"Copy-Item docs\images" in workflow
    assert r'Source: "..\docs\images\*"' in script


def test_release_notes_come_from_the_changelog_for_this_version():
    from stream_clipper import __version__

    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{__version__}] - " in changelog
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    assert "body_path: release-notes.md" in workflow
    assert "does not match the app version" in workflow


def test_the_logo_is_used_by_the_app_the_exes_and_the_installer():
    from stream_clipper import paths
    from stream_clipper.gui import make_icon

    assert paths.icon_file("ico").is_file() and paths.icon_file("png").is_file()
    assert (ROOT / "src" / "stream_clipper" / "data" / "ui" / "logo.png").is_file()
    watching, stopped = make_icon(True), make_icon(False)
    assert watching.size == stopped.size == (64, 64)
    r, g, b, _ = stopped.convert("RGBA").getpixel((32, 32))
    assert r == g == b                                  # grey while not watching

    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    assert workflow.count(r"--icon src\stream_clipper\data\shortlark.ico") == 4  # every exe
    script = (ROOT / "packaging" / "Shortlark.iss").read_text()
    assert r"SetupIconFile=..\src\stream_clipper\data\shortlark.ico" in script


def test_installer_lines_starting_with_hash_are_only_preprocessor_directives():
    # Inno's preprocessor reads every line starting with '#' as a directive; a Pascal
    # string continuation like `#13#10 + '...'` there aborts the whole build.
    script = (ROOT / "packaging" / "Shortlark.iss").read_text(encoding="utf-8")
    for number, line in enumerate(script.splitlines(), 1):
        if line.lstrip().startswith("#"):
            assert line.lstrip().split()[0] in {"#define", "#ifndef", "#ifdef", "#endif"}, number
