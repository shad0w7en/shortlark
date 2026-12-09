"""`shortlark setup`: a guided first-run wizard.

1. Finds FFmpeg, offering to install it with winget if missing.
2. Connects to OBS (asks for the WebSocket password locally, hidden as you type).
3. Reads OBS's Recording Path so replays are found automatically.
4. Lets you pick the facecam source from a list.
5. Copies your client_secret.json into %APPDATA%\\StreamClipper and offers YouTube login.
6. Writes everything to %APPDATA%\\StreamClipper\\.env (and config.toml if you have none).
"""

from __future__ import annotations

import getpass
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from dotenv import dotenv_values

from stream_clipper import paths
from stream_clipper.config import example_toml
from stream_clipper.ffmpeg import find_ffmpeg
from stream_clipper.obs import ObsError, ObsSession
from stream_clipper.youtube import ClientSecretError, check_client_secret, login

Ask = Callable[[str], str]

WINGET_CMD = ["winget", "install", "--id", "Gyan.FFmpeg", "-e", "--source", "winget",
              "--accept-source-agreements", "--accept-package-agreements"]


def _ask(prompt: str, default: str = "", ask: Ask = input) -> str:
    suffix = f" [{default}]" if default else ""
    val = ask(f"{prompt}{suffix}: ").strip()
    return val or default


def _yes(prompt: str, default: bool = True, ask: Ask = input) -> bool:
    d = "Y/n" if default else "y/N"
    val = ask(f"{prompt} ({d}): ").strip().lower()
    return default if not val else val.startswith("y")


def write_env(updates: dict[str, str], path: Path | None = None) -> Path:
    """Merge into the .env file, keeping keys we don't touch. Values are quoted."""
    path = path or paths.env_file()
    current = {k: v for k, v in dotenv_values(path).items() if v is not None} \
        if path.is_file() else {}
    current.update({k: v for k, v in updates.items() if v is not None})
    lines = ["# Shortlark settings for this PC. Contains secrets: do not share or commit."]
    for k in sorted(current):
        v = current[k].replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'{k}="{v}"')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path


def ensure_ffmpeg(ask: Ask = input) -> Path | None:
    ff = find_ffmpeg()
    if ff:
        print(f"  FFmpeg found: {ff}")
        return ff
    print("  FFmpeg is not installed.")
    if sys.platform == "win32" and shutil.which("winget"):
        if _yes("  Install it now with winget (Gyan.FFmpeg)?", True, ask):
            print("  Running: " + " ".join(WINGET_CMD))
            subprocess.run(WINGET_CMD, check=False)
            ff = find_ffmpeg()
            if ff:
                print(f"  Installed: {ff}")
                return ff
            print("  Installed, but this window can't see it yet. Close this window, open a "
                  "new one and run 'shortlark setup' again.")
            return None
    print("  Install FFmpeg (https://ffmpeg.org/download.html or 'winget install Gyan.FFmpeg')"
          " and run setup again.")
    return None


def pick(options: list[str], prompt: str, default: str = "", ask: Ask = input) -> str:
    for i, o in enumerate(options, 1):
        mark = "  (current)" if o == default else ""
        print(f"    {i:2d}. {o}{mark}")
    while True:
        raw = _ask(prompt, default, ask)
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1]
        if raw in options:
            return raw
        if raw and _yes(f"  '{raw}' is not in the list. Use it anyway?", False, ask):
            return raw
        print("  Please type a number from the list.")


def run_wizard(ask: Ask = input, secret_ask: Ask = getpass.getpass) -> int:
    env: dict[str, str] = {}
    existing = {k: v for k, v in dotenv_values(paths.env_file()).items() if v} \
        if paths.env_file().is_file() else {}
    print("\n=== Shortlark setup ===")
    print(f"Settings and secrets are stored in {paths.app_dir()}\n")

    print("Step 1/5: FFmpeg")
    ensure_ffmpeg(ask)

    print("\nStep 2/5: OBS WebSocket (OBS > Tools > WebSocket Server Settings)")
    host = _ask("  OBS host", existing.get("STREAMCLIPPER_OBS_HOST", "localhost"), ask)
    port = _ask("  OBS port", existing.get("STREAMCLIPPER_OBS_PORT", "4455"), ask)
    pw = secret_ask("  OBS WebSocket password (hidden; Enter to keep current/none): ")
    password = pw if pw else existing.get("STREAMCLIPPER_OBS_PASSWORD", "")
    env.update({"STREAMCLIPPER_OBS_HOST": host, "STREAMCLIPPER_OBS_PORT": port,
                "STREAMCLIPPER_OBS_PASSWORD": password})
    session = ObsSession(host, int(port), password, 3.0, "")
    obs_ok = False
    try:
        print(f"  Connected: {session.version()}")
        obs_ok = True
    except ObsError as exc:
        print(f"  {exc}")
        print("  You can finish setup now and fix OBS later; 'shortlark doctor' re-checks.")

    print("\nStep 3/5: Replay folder")
    replay_dir = existing.get("STREAMCLIPPER_PATHS_REPLAY_DIR", "")
    rec = None
    if obs_ok:
        try:
            rec = session.record_directory()
            print(f"  OBS Recording Path: {rec}")
        except ObsError as exc:
            print(f"  {exc}")
    if rec and _yes("  Watch this folder for replays?", True, ask):
        replay_dir = ""  # empty = always follow OBS's current Recording Path
        print("  OK. Shortlark will follow OBS's Recording Path automatically.")
    else:
        replay_dir = _ask("  Folder where OBS saves replays", replay_dir or rec or "", ask)
    env["STREAMCLIPPER_PATHS_REPLAY_DIR"] = replay_dir

    print("\nStep 4/5: Facecam source")
    current_cam = existing.get("STREAMCLIPPER_OBS_FACECAM_SOURCE", "Dslr")
    cam = current_cam
    if obs_ok:
        try:
            scene, items = session.scene_sources()
            names = sorted({it.get("sourceName") for it in items if it.get("sourceName")})
            others = [n for n in session.input_names() if n not in names]
            options = names + others
            print(f"  Sources in the live scene '{scene}' first, then all other inputs:")
            cam = pick(options, "  Facecam source number", current_cam, ask)
        except ObsError as exc:
            print(f"  {exc}")
            cam = _ask("  Facecam source name", current_cam, ask)
    else:
        cam = _ask("  Facecam source name", current_cam, ask)
    env["STREAMCLIPPER_OBS_FACECAM_SOURCE"] = cam

    print("\nStep 5/5: YouTube")
    from stream_clipper.shortlark_service import builtin_client

    target = builtin_client() or paths.default_client_secret()
    if builtin_client():
        print("  This version signs in through Shortlark's own Google app.")
    elif target.is_file():
        print(f"  client_secret.json already at {target}")
    else:
        print("  You need a Google OAuth client of type 'Desktop app' (see README > YouTube "
              "setup). Download its JSON file.")
        src = _ask("  Path to the downloaded client_secret JSON (Enter to skip)", "", ask)
        if src:
            src_path = Path(src.strip('"'))
            try:
                check_client_secret(src_path)
                shutil.copy2(src_path, target)
                target.chmod(0o600)
                print(f"  Copied to {target}")
            except (ClientSecretError, OSError) as exc:
                print(f"  {exc}")
    env_path = write_env(env)
    print(f"\nSaved settings to {env_path}")
    cfg_file = paths.default_config_file()
    if not cfg_file.exists() and not (Path.cwd() / "config.toml").exists():
        cfg_file.write_text(example_toml(), encoding="utf-8")
        print(f"Wrote a starter config to {cfg_file} (edit titles, layout, privacy there).")

    if target.is_file() and _yes("\nLog in to YouTube now?", True, ask):
        try:
            login(target, paths.default_token_file(), expected_channel="")
        except Exception as exc:
            print(f"  YouTube login did not finish: {exc}")
            print("  Try again later with: shortlark youtube-login")

    print("\nDone. Next: run 'shortlark doctor', then 'shortlark run'.")
    return 0
