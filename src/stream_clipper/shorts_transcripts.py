"""Original-language auto captions with yt-dlp (subtitles only, no cookies)."""

from __future__ import annotations

import html
import re
import tempfile
from pathlib import Path

from stream_clipper.shorts_errors import SchedulerError, TranscriptRateLimitError

YT_DLP_REQUEST_INTERVAL_SECONDS = 20
BOT_CHECK = re.compile(
    r"\b429\b|too many requests|not a bot|sign in to confirm", re.IGNORECASE,
)


def clean_transcript(raw: str) -> str:
    lines: list[str] = []
    for line in raw.lstrip("\ufeff").splitlines():
        line = line.strip()
        if not line or line == "WEBVTT" or line.isdigit():
            continue
        if "-->" in line or line.startswith(("NOTE", "Kind:", "Language:")):
            continue
        if re.fullmatch(r"\d\d:\d\d:\d\d\.\d{3},\d\d:\d\d:\d\d\.\d{3}", line):
            continue
        line = re.sub(r"<[^>]*>", "", line)
        line = html.unescape(line).strip()
        if line and (not lines or line != lines[-1]):
            lines.append(line)
    return " ".join(lines)


def _read_subtitle_transcript(output: Path) -> tuple[str, str] | None:
    """Return the original-language auto caption ("<lang>-orig"), never a translation."""
    tracks: list[tuple[str, Path]] = []
    for path in sorted(output.glob("*.vtt")):
        tag = path.name.rsplit(".", 1)[0].split(".")[-1]
        if tag.endswith("-orig"):
            tracks.append((tag.removesuffix("-orig"), path))
    tracks.sort(key=lambda track: track[0].split("-")[0] not in {"hi", "en"})
    for language, path in tracks:
        text = clean_transcript(path.read_text(encoding="utf-8-sig"))
        if text:
            return text, language
    return None


def _yt_dlp_transcript(video_id: str) -> tuple[str, str] | None:
    """Download subtitles only (no video, no cookies) for one video."""
    from stream_clipper.ytdlp_update import import_yt_dlp

    try:
        yt_dlp = import_yt_dlp()  # a newer downloaded copy when there is one
    except ImportError as exc:
        raise SchedulerError(
            "yt-dlp is required for transcript fallback; reinstall Shortlark's "
            "project dependencies."
        ) from exc

    with tempfile.TemporaryDirectory(prefix="stream-clipper-subs-") as tmp:
        output = Path(tmp)
        options = {
            "ignoreconfig": True,
            "skip_download": True,
            "writeautomaticsub": True,
            "writesubtitles": False,
            # Only the original-language ASR track. Plain "hi"/"en" can be machine
            # translations, which YouTube rate-limits much harder (yt-dlp issue #13831).
            "subtitleslangs": [".*-orig"],
            "subtitlesformat": "vtt",
            "outtmpl": {
                "default": str(output / "%(id)s.%(ext)s"),
                "subtitle": str(output / "%(id)s.%(ext)s"),
            },
            "sleep_interval_requests": YT_DLP_REQUEST_INTERVAL_SECONDS,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
        }
        try:
            with yt_dlp.YoutubeDL(options) as downloader:
                downloader.download([f"https://www.youtube.com/watch?v={video_id}"])
        except Exception as exc:
            if BOT_CHECK.search(str(exc)):
                kind = "HTTP 429" if re.search(r"429|too many", str(exc), re.I) \
                    else "a bot check"
                raise TranscriptRateLimitError(
                    f"YouTube blocked yt-dlp subtitle requests ({kind}).",
                    transcript=_read_subtitle_transcript(output),
                ) from exc
            raise
        return _read_subtitle_transcript(output)
