"""Check the Google client file the release build packages. Prints nothing from the file."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

CLIENT_ID = re.compile(r"^[0-9]+-[a-z0-9]+\.apps\.googleusercontent\.com$")


def problem(path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return "is not valid JSON"
    inner = data.get("installed") if isinstance(data, dict) else None
    if not isinstance(inner, dict):
        return "is not a Desktop app client (no 'installed' section)"
    if not CLIENT_ID.match(str(inner.get("client_id", ""))):
        return "has no valid client_id"
    for key in ("client_secret", "auth_uri", "token_uri"):
        if not inner.get(key):
            return f"has no {key}"
    return ""


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else Path("src/stream_clipper/data/google_client.json")
    found = problem(path)
    if found:
        print(f"Google client file {found}.", file=sys.stderr)
        return 1
    print("Google client file looks right.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
