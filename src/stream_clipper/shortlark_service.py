"""Shortlark's own services, used from version 1.5.

* The Google sign-in uses Shortlark's published Desktop OAuth client. Its JSON is written
  into ``data/google_client.json`` by the release build from a GitHub secret, so it is not
  in the public source. Google treats a desktop app's client secret as not confidential;
  keeping it out of the repo only stops casual reuse of the shared quota.
* AI drafts of titles come from https://shortlark.in, which holds the AI key. The app never
  has one. It sends the clip's sound, never anything read from YouTube.
* After each upload the app tells shortlark.in, so the owner can see usage per channel.
* "Delete my data" asks shortlark.in to delete what it keeps about the channel at once.
* Before each upload the app asks whether the channel is under its daily upload limit, if
  the owner set one (1.8). No answer means go ahead: the website never holds Shorts back.
* The Dashboard shows the owner's notice from shortlark.in (1.8), read without any sign-in.

Every request to shortlark.in carries the user's short-lived YouTube access token, which the
server checks with Google (it must be issued to Shortlark's client). Nothing else
identifies the user.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stream_clipper.log import get_logger

log = get_logger("shortlark_service")

DEFAULT_SERVICE_URL = "https://shortlark.in"
SERVICE_URL_ENV = "SHORTLARK_SERVICE_URL"  # for development against a local server
BUILTIN_CLIENT_FILE = Path(__file__).parent / "data" / "google_client.json"
USER_AGENT = "Shortlark-desktop"


def service_url() -> str:
    """https://shortlark.in, or a local server when SHORTLARK_SERVICE_URL says so.
    Only https, or http to this PC, so a token is never sent in the clear."""
    url = os.environ.get(SERVICE_URL_ENV, "").strip().rstrip("/")
    if url.startswith("https://") or url.startswith(("http://localhost", "http://127.0.0.1")):
        return url
    return DEFAULT_SERVICE_URL


def builtin_client() -> Path | None:
    """Shortlark's Desktop OAuth client file, when this build has one."""
    return BUILTIN_CLIENT_FILE if BUILTIN_CLIENT_FILE.is_file() else None


def client_id_of(path: Path) -> str:
    """The client_id inside a Google client file or a saved token.json, or ""."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    inner = data.get("installed")
    if isinstance(inner, dict):
        data = inner
    value = data.get("client_id")
    return value if isinstance(value, str) else ""


@dataclass(frozen=True)
class ServiceResponse:
    status: int
    body: dict[str, Any]
    retry_after: float | None

    @property
    def error_code(self) -> str:
        error = self.body.get("error")
        return str(error.get("code", "")) if isinstance(error, dict) else ""

    @property
    def error_message(self) -> str:
        error = self.body.get("error")
        return str(error.get("message", "")) if isinstance(error, dict) else ""


class ServiceUnreachable(Exception):
    pass


def _retry_after(value: str | None) -> float | None:
    try:
        return max(0.0, float(value)) if value else None
    except ValueError:
        return None


def post(path: str, token: str, body: dict[str, Any], timeout: float) -> ServiceResponse:
    """POST JSON to shortlark.in. Returns the response for any HTTP status; raises
    ServiceUnreachable only when there is no answer at all."""
    request = urllib.request.Request(
        service_url() + path,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw, status, headers = response.read(), response.status, response.headers
    except urllib.error.HTTPError as exc:
        raw, status, headers = exc.read(), exc.code, exc.headers
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ServiceUnreachable(str(exc)) from None
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, ValueError):
        parsed = {}
    return ServiceResponse(
        status=status,
        body=parsed if isinstance(parsed, dict) else {},
        retry_after=_retry_after(headers.get("Retry-After") if headers else None),
    )


UPLOAD_CHECK_MAX_WAIT = 24 * 3600.0
MAX_NOTICE_CHARS = 300


def upload_check(token: str) -> tuple[str, float] | None:
    """Ask shortlark.in whether this channel may upload now. Returns None to go ahead, or
    (message, seconds to wait) when the channel's upload limit for today is reached.
    Every other answer, and no answer at all, goes ahead."""
    try:
        response = post("/api/v1/usage/upload-check", token, {}, timeout=10)
    except ServiceUnreachable as exc:
        log.info("step=upload_check source=shortlark.in Not reached (%s); uploading anyway.",
                 exc)
        return None
    if response.status == 429 and response.error_code == "quota_exceeded":
        wait = min(response.retry_after or 3600.0, UPLOAD_CHECK_MAX_WAIT)
        message = response.error_message or "This channel's uploads for today are used up."
        return message, max(60.0, wait)
    if response.status != 200:
        log.debug("step=upload_check Upload check not answered (HTTP %s); uploading anyway.",
                  response.status)
    return None


def fetch_status(timeout: float = 10) -> dict[str, Any] | None:
    """The owner's switches and notice: {"ai_titles", "ai_edits", "message"}, or None
    when shortlark.in can't be reached or answers something else. Sends nothing about the
    user: no sign-in, no channel."""
    request = urllib.request.Request(service_url() + "/api/v1/status",
                                     headers={"User-Agent": USER_AGENT}, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError, ValueError) as exc:
        log.debug("step=status Could not read shortlark.in's status: %s", exc)
        return None
    if not isinstance(body, dict):
        return None
    message = body.get("message")
    return {"ai_titles": body.get("aiTitles") is not False,
            "ai_edits": body.get("aiEdits") is not False,
            "message": message.strip()[:MAX_NOTICE_CHARS] if isinstance(message, str) else ""}


def report_upload(token_provider: Callable[[], str]) -> None:
    """Tell shortlark.in one more Short was uploaded. Best effort: never raises, and an
    upload never fails or waits long because of it."""
    try:
        response = post("/api/v1/usage/upload", token_provider(), {}, timeout=10)
        if response.status != 200:
            log.debug("Upload report not counted (HTTP %s).", response.status)
    except Exception as exc:
        log.debug("Upload report not sent: %s", exc)


def delete_channel_data(token: str) -> bool:
    """Ask shortlark.in to delete the channel's name and usage counts now. Returns whether
    it confirmed. Raises ServiceUnreachable when there is no answer."""
    response = post("/api/v1/data/delete", token, {}, timeout=20)
    if response.status == 200 and response.body.get("deleted") is True:
        log.info("shortlark.in deleted the data it kept about this channel.")
        return True
    log.warning("shortlark.in did not confirm the deletion (HTTP %s): %s", response.status,
                response.error_message)
    return False
