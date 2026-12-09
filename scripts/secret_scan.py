#!/usr/bin/env python3
"""Fail if anything that looks like a secret is about to be committed.

Usage:
  python scripts/secret_scan.py            # scan files tracked/staged by git (or all files)
  python scripts/secret_scan.py PATH ...   # scan specific files or folders

Exit code 1 if something is found. Run it before 'git push'; CI runs it too.
Add the comment 'secret-scan: allow' on a line to ignore a deliberate false positive.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

FORBIDDEN_NAMES = [
    re.compile(r"(^|/)client_secret[^/]*\.json$", re.I),
    re.compile(r"(^|/)token\.json$", re.I),
    re.compile(r"(^|/)google_client\.json$", re.I),
    re.compile(r"(^|/)\.env$"),
    re.compile(r"(^|/)\.env\.[^/]*$"),
    re.compile(r"(^|/)[^/]*\.(pem|p12|pfx|key)$", re.I),
    re.compile(r"(^|/)queue\.sqlite3$"),
]
ALLOWED_NAMES = {".env.example"}

PATTERNS = {
    "Google OAuth client secret": re.compile(r"GOCSPX-[A-Za-z0-9_\-]{20,}"),
    "Google API key": re.compile(r"AIza[0-9A-Za-z_\-]{35}"),
    "Google OAuth access token": re.compile(r"ya29\.[0-9A-Za-z_\-]{20,}"),
    "Google refresh token": re.compile(r"\b1//0[0-9A-Za-z_\-]{30,}"),
    "Private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |)PRIVATE KEY-----"),
    "GitHub token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}"),
    "Filled-in OBS password": re.compile(
        r"STREAMCLIPPER_OBS_PASSWORD\s*=\s*['\"]?(?!['\"]?\s*$)(?!your)[^\s'\"#]{4,}"),
}
SKIP_DIRS = {".git", ".venv", "venv", "build", "dist", "__pycache__", ".pytest_cache",
             ".ruff_cache", "node_modules"}
SKIP_SUFFIXES = {".png", ".jpg", ".ico", ".mp4", ".mkv", ".zip", ".exe", ".pyc", ".sqlite3",
                 ".onnx"}


def candidate_files(args: list[str]) -> list[Path]:
    if args:
        out: list[Path] = []
        for a in args:
            p = Path(a)
            out.extend(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else out.append(p)
        return out
    try:
        res = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                             capture_output=True, text=True, check=True)
        return [Path(x) for x in res.stdout.splitlines() if x]
    except (OSError, subprocess.CalledProcessError):
        return [p for p in Path(".").rglob("*") if p.is_file()]


def scan(files: list[Path]) -> list[str]:
    problems: list[str] = []
    for f in files:
        rel = f.as_posix()
        if any(part in SKIP_DIRS for part in f.parts):
            continue
        if f.name not in ALLOWED_NAMES and any(rx.search(rel) for rx in FORBIDDEN_NAMES):
            problems.append(f"{rel}: this file must never be committed")
            continue
        if f.suffix.lower() in SKIP_SUFFIXES or not f.is_file():
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if "secret-scan: allow" in line:
                continue
            for label, rx in PATTERNS.items():
                if rx.search(line):
                    problems.append(f"{rel}:{n}: looks like a {label}")
    return problems


def main(argv: list[str] | None = None) -> int:
    problems = scan(candidate_files(sys.argv[1:] if argv is None else argv))
    if problems:
        print("Possible secrets found:\n  " + "\n  ".join(problems))
        print("\nMove secrets to %APPDATA%\\StreamClipper (see README) and try again.")
        return 1
    print("Secret scan: nothing found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
