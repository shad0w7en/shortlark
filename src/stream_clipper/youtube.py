"""YouTube Data API v3: OAuth (installed-app flow), uploads and error classification.

Facts checked against Google's official docs (Dec 2026):
- videos.insert has its own "Video Uploads" quota bucket: 100 calls/day by default, 1 unit
  per call. Other methods share a 10,000-unit/day quota, reset at midnight Pacific Time.
- The per-channel daily upload limit (error uploadLimitExceeded) is separate from API
  quota. Verifying the channel's phone number raises it ("higher daily limit").
- Google's upload guide says unverified projects aren't restricted to private for public or
  unlisted uploads and don't need an API Compliance Audit for those uploads.
- Shortlark asks only for youtube.upload (videos.insert, including status.publishAt for a
  scheduled Short) and youtube.readonly (channels.list mine=true, to show which channel is
  signed in). It never edits or deletes existing videos and never reads captions.
- status.publishAt can only be set when privacyStatus is private.
- An OAuth consent screen in "Testing" with external users gets refresh tokens that expire
  after 7 days (error invalid_grant). Publishing the app to "In production" fixes that.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from stream_clipper.log import get_logger
from stream_clipper.paths import queue_db
from stream_clipper.youtube_quota import YouTubeQuotaMeter, YouTubeQuotaUsage

log = get_logger("youtube")

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
# Asked for by 1.5 and earlier. A saved sign-in with any of these must be replaced.
RETIRED_SCOPES = {
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/youtube",
}
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
CHANNEL_REFRESH_DAYS = 30   # the channel name kept on this PC is re-checked or dropped

LIMIT, AUTH, TRANSIENT, PERMANENT = "LIMIT", "AUTH", "TRANSIENT", "PERMANENT"

LIMIT_REASONS = {"uploadLimitExceeded", "quotaExceeded", "dailyLimitExceeded"}
AUTH_REASONS = {"authError", "invalidCredentials", "insufficientPermissions",
                "youtubeSignupRequired", "forbidden", "unauthorized"}
TRANSIENT_REASONS = {"backendError", "internalError", "rateLimitExceeded",
                     "userRateLimitExceeded", "serviceUnavailable", "processingFailure"}

LOGIN_COMMAND = "shortlark youtube-login"
TESTING_MODE_HELP = (
    "Google refused to refresh your YouTube login (invalid_grant). The usual cause is an OAuth "
    "consent screen left in 'Testing' mode, where logins expire after 7 days. Fix it once in "
    "Google Cloud Console > Google Auth Platform > Audience > Publish app (to 'In production'), "
    "then run:  shortlark youtube-login"
)


class YouTubeError(Exception):
    def __init__(self, kind: str, reason: str, message: str,
                 retry_after: float | None = None):
        self.kind, self.reason, self.retry_after = kind, reason, retry_after
        super().__init__(message)


class ClientSecretError(Exception):
    pass


# ---------------------------------------------------------------------------
# client_secret.json
# ---------------------------------------------------------------------------
def check_client_secret(path: Path) -> dict[str, Any]:
    """Make sure the file is a *Desktop app* OAuth client. Explain plainly if not."""
    if not path.is_file():
        raise ClientSecretError(
            f"No client_secret.json at {path}. In Google Cloud Console create an OAuth client "
            "of type 'Desktop app', download its JSON and save it there "
            "(run 'shortlark setup' to be guided).")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ClientSecretError(f"{path.name} is not valid JSON. Download it again.") from None
    if not isinstance(data, dict):
        raise ClientSecretError(f"{path.name} does not look like a Google OAuth client file.")
    if "installed" in data:
        inner = data["installed"]
        missing = [k for k in ("client_id", "client_secret", "auth_uri", "token_uri")
                   if k not in inner]
        if missing:
            raise ClientSecretError(f"{path.name} is missing {', '.join(missing)}. "
                                    "Download it again from Google Cloud Console.")
        return data
    if "web" in data:
        raise ClientSecretError(
            f"{path.name} is for a 'Web application' OAuth client. Shortlark needs a "
            "'Desktop app' client (its JSON starts with {\"installed\": ...}). In Google Cloud "
            "Console > Credentials > Create credentials > OAuth client ID, choose Application "
            "type 'Desktop app', then download that JSON instead.")
    if data.get("type") == "service_account":
        raise ClientSecretError(
            f"{path.name} is a service-account key. Service accounts cannot upload to a "
            "YouTube channel. Create an OAuth client of type 'Desktop app' instead. "
            "(Also: delete this key file if you don't need it; it is a secret.)")
    raise ClientSecretError(
        f"{path.name} is not a Desktop app OAuth client. Its JSON should start with "
        "{\"installed\": ...}.")


# ---------------------------------------------------------------------------
# token storage
# ---------------------------------------------------------------------------
def _restrict_permissions(path: Path) -> None:
    """chmod 600. On Windows chmod only toggles read-only, so also strip inherited ACLs
    so only the current user can read the file (best effort)."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if sys.platform == "win32":
        user = os.environ.get("USERNAME")
        if user:
            try:
                subprocess.run(
                    ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
                    capture_output=True, timeout=15, creationflags=0x08000000)
            except (OSError, subprocess.SubprocessError):
                pass


def save_token(creds: Any, path: Path, extra: dict[str, Any] | None = None) -> None:
    data = json.loads(creds.to_json())
    if extra:
        data["_stream_clipper"] = extra
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    _restrict_permissions(tmp)
    os.replace(tmp, path)
    _restrict_permissions(path)


def token_meta(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("_stream_clipper", {})
    except (OSError, json.JSONDecodeError):
        return {}


def _token_data(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def has_retired_scope(path: Path) -> bool:
    """True for a sign-in saved by 1.5 or earlier, which allowed editing videos."""
    scopes = _token_data(path).get("scopes") or []
    if isinstance(scopes, str):
        scopes = scopes.split()
    return any(scope in RETIRED_SCOPES for scope in scopes)


def revoke(token: str, post: Callable[[str, bytes], int] | None = None) -> bool:
    """Ask Google to withdraw Shortlark's access (the whole grant behind this token).
    Best effort; returns whether Google confirmed it."""
    import urllib.error
    import urllib.parse
    import urllib.request

    body = urllib.parse.urlencode({"token": token}).encode("ascii")

    def default_post(url: str, data: bytes) -> int:
        request = urllib.request.Request(
            url, data=data, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code

    try:
        status = (post or default_post)(REVOKE_URL, body)
    except OSError as exc:
        log.warning("Could not reach Google to withdraw the sign-in: %s", exc)
        return False
    if status == 200:
        log.info("Google withdrew Shortlark's access to the channel.")
        return True
    log.warning("Google did not withdraw the sign-in (HTTP %s); it may already be gone.",
                status)
    return False


def revoke_saved_token(path: Path, post: Callable[[str, bytes], int] | None = None) -> bool:
    """Revoke the sign-in saved at `path` (refresh token, else access token)."""
    data = _token_data(path)
    token = data.get("refresh_token") or data.get("token")
    return bool(token) and revoke(str(token), post)


def forget_stale_channel(path: Path, now: float,
                         lookup: Callable[[], dict[str, str]] | None = None) -> None:
    """Keep the channel name saved with the sign-in no longer than CHANNEL_REFRESH_DAYS:
    check it again with YouTube (`lookup`), or drop it if that isn't possible."""
    if not path.is_file():
        return
    meta = token_meta(path)
    checked = float(meta.get("channel_checked_at") or meta.get("logged_in_at") or 0)
    if not meta.get("channel_title") or now - checked < CHANNEL_REFRESH_DAYS * 86400:
        return
    data = _token_data(path)
    channel = None
    if lookup is not None:
        try:
            channel = lookup()
        except Exception as exc:
            log.info("Could not re-check the channel name (%s); forgetting it.", exc)
    if channel:
        meta.update(channel_id=channel["id"], channel_title=channel["title"],
                    channel_checked_at=now)
    else:
        for key in ("channel_id", "channel_title", "channel_checked_at"):
            meta.pop(key, None)
    data["_stream_clipper"] = meta
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    _restrict_permissions(tmp)
    os.replace(tmp, path)
    _restrict_permissions(path)


def load_credentials(token_path: Path, refresh: bool = True) -> Any:
    """Load saved credentials, refreshing if needed. Raises YouTubeError(AUTH)."""
    from google.auth.exceptions import RefreshError, TransportError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not token_path.is_file():
        raise YouTubeError(AUTH, "noToken", f"Not logged in to YouTube. Run:  {LOGIN_COMMAND}")
    if has_retired_scope(token_path):
        raise YouTubeError(AUTH, "oldSignIn", "Shortlark now asks for less access to your "
                           "channel. Sign in to YouTube once more (Settings > Sign in to "
                           f"YouTube, or run:  {LOGIN_COMMAND}).")
    try:
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    except (ValueError, json.JSONDecodeError):
        raise YouTubeError(AUTH, "badToken", "The saved YouTube login is unreadable. Run:  "
                           f"{LOGIN_COMMAND}") from None
    if refresh and (not creds.valid) and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            if "invalid_grant" in str(exc):
                raise YouTubeError(AUTH, "invalid_grant", TESTING_MODE_HELP) from None
            raise YouTubeError(AUTH, "refresh", f"YouTube login could not be refreshed: {exc}. "
                               f"Run:  {LOGIN_COMMAND}") from None
        except TransportError as exc:
            raise YouTubeError(TRANSIENT, "network",
                               f"No connection to Google: {exc}") from None
        meta = token_meta(token_path)
        save_token(creds, token_path, meta or None)
    if not creds.valid and not creds.refresh_token:
        raise YouTubeError(AUTH, "expired", "YouTube login expired. Run:  "
                           f"{LOGIN_COMMAND}")
    return creds


def login(client_secret: Path, token_path: Path, expected_channel: str = "",
          open_browser: bool = True) -> dict[str, str]:
    """Run the browser login with the account/brand-account chooser, save the token
    (chmod 600) and return the chosen channel."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    check_client_secret(client_secret)
    if token_path.is_file():
        # Withdraw the old sign-in first, so Google no longer holds any wider access an
        # earlier version asked for. The new sign-in below replaces it.
        revoke_saved_token(token_path)
    flow = InstalledAppFlow.from_client_secrets_file(str(client_secret), SCOPES)
    print("A browser window will open. Pick your Google account, then the CHANNEL you want "
          "(for a brand account like 'Shadow7eN Reacts', choose it on the channel screen).")
    creds = flow.run_local_server(
        host="localhost", port=0, open_browser=open_browser,
        prompt="consent select_account", access_type="offline",
        authorization_prompt_message="If no browser opened, visit this URL:\n{url}\n",
        success_message="Shortlark is logged in. You can close this tab.",
    )
    token_info = getattr(getattr(flow, "oauth2session", None), "token", {}) or {}
    extra: dict[str, Any] = {"logged_in_at": time.time()}
    rt_expires = token_info.get("refresh_token_expires_in")
    if rt_expires:
        extra["refresh_token_expires_at"] = time.time() + float(rt_expires)
    client = YouTubeClient(creds)
    channel = client.channel()
    extra["channel_id"], extra["channel_title"] = channel["id"], channel["title"]
    extra["channel_checked_at"] = time.time()
    save_token(creds, token_path, extra)
    print("Logged in. Uploads will go to channel: "
          f"{channel['title']} ({channel['id']})")
    print(f"Login saved to {token_path} (readable only by you).")
    if expected_channel and channel["title"].strip().lower() != expected_channel.strip().lower():
        print(f"WARNING: expected channel '{expected_channel}' but you picked "
              f"'{channel['title']}'. Run youtube-login again and choose the brand account on "
              "the channel screen.")
    if rt_expires:
        days = float(rt_expires) / 86400
        print(f"NOTE: Google says this login expires in about {days:.0f} days. That happens "
              "when the OAuth consent screen is in 'Testing' mode. Publish the app to "
              "'In production' in Google Cloud Console to keep logins from expiring.")
    return channel


# ---------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------
@dataclass
class UploadResult:
    video_id: str
    privacy: str | None


def project_key(client_id: str) -> str:
    """How the local quota meter tells Google projects apart (no secret is stored)."""
    return sha256(client_id.encode("utf-8")).hexdigest() if client_id else "unknown"


def quota_usage_today(token_path: Path, now: float) -> YouTubeQuotaUsage | None:
    """This app's own count of today's YouTube use for the signed-in project, or None
    before sign-in. YouTube does not tell apps how much quota is left."""
    try:
        client_id = json.loads(token_path.read_text(encoding="utf-8")).get("client_id")
    except (OSError, ValueError, AttributeError):
        return None
    if not client_id:
        return None
    from stream_clipper.youtube_quota import PACIFIC

    meter = YouTubeQuotaMeter(queue_db(), project_key(client_id),
                              clock=lambda: datetime.fromtimestamp(now, PACIFIC))
    return meter.snapshot()


class YouTubeClient:
    def __init__(self, creds: Any):
        from googleapiclient.discovery import build

        self._yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
        self._creds = creds
        self._project_quota_exceeded = False
        try:
            self._quota_meter = YouTubeQuotaMeter(
                queue_db(), project_key(getattr(creds, "client_id", "") or ""))
        except (OSError, sqlite3.Error) as exc:
            self._quota_meter = None
            log.warning("Could not initialize YouTube API quota tracking: %s", exc)

    def access_token(self) -> str:
        """A current access token, refreshed when needed, for requests to shortlark.in.
        It is sent only as an Authorization header and never logged."""
        from google.auth.exceptions import RefreshError, TransportError
        from google.auth.transport.requests import Request

        creds = self._creds
        if not creds.valid:
            try:
                creds.refresh(Request())
            except RefreshError:
                raise YouTubeError(AUTH, "refresh", "YouTube login could not be refreshed. "
                                   f"Run:  {LOGIN_COMMAND}") from None
            except TransportError as exc:
                raise YouTubeError(TRANSIENT, "network",
                                   f"No connection to Google: {exc}") from None
        return str(creds.token)

    def _record_quota(self, method: str, units: int) -> None:
        meter = getattr(self, "_quota_meter", None)
        if meter is not None:
            try:
                meter.record(method, units)
            except (OSError, sqlite3.Error) as exc:
                log.warning("Could not record YouTube API quota estimate: %s", exc)

    def quota_usage(self) -> YouTubeQuotaUsage | None:
        meter = getattr(self, "_quota_meter", None)
        if meter is None:
            return None
        try:
            return meter.snapshot()
        except (OSError, sqlite3.Error) as exc:
            log.warning("Could not read YouTube API quota estimate: %s", exc)
            return None

    @property
    def project_quota_exceeded(self) -> bool:
        return getattr(self, "_project_quota_exceeded", False)

    def _classify_api_error(self, exc: Exception) -> YouTubeError:
        error = classify(exc)
        if error.reason in {"quotaExceeded", "dailyLimitExceeded"}:
            self._project_quota_exceeded = True
        return error

    def channel(self) -> dict[str, str]:
        try:
            self._record_quota("channels.list", 1)
            resp = self._yt.channels().list(part="snippet", mine=True).execute()
        except Exception as exc:
            raise self._classify_api_error(exc) from None
        items = resp.get("items") or []
        if not items:
            raise YouTubeError(PERMANENT, "noChannel",
                               "This Google account has no YouTube channel. Log in again and "
                               "pick the channel (brand account) on the chooser screen.")
        return {"id": items[0]["id"], "title": items[0]["snippet"]["title"]}

    def upload(self, path: Path, title: str, description: str, tags: list[str],
               privacy: str, category_id: str = "20", made_for_kids: bool = False,
               notify_subscribers: bool = False,
               progress: Callable[[float], None] | None = None,
               publish_at: str | None = None) -> UploadResult:
        """Resumable upload in 8 MB chunks; `progress` gets 0.0-1.0 after each chunk.
        With `publish_at` (RFC 3339, UTC) the Short is uploaded private and YouTube makes it
        public at that time."""
        from googleapiclient.http import MediaFileUpload

        if not path.is_file():
            raise YouTubeError(PERMANENT, "fileMissing", f"Clip file is gone: {path}")
        body = {
            "snippet": {"title": title, "description": description, "tags": tags,
                        "categoryId": category_id},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": made_for_kids},
        }
        if publish_at:
            body["status"].update(privacyStatus="private", publishAt=publish_at)
        media = MediaFileUpload(str(path), mimetype="video/mp4", chunksize=8 * 1024 * 1024,
                                resumable=True)
        try:
            self._record_quota("videos.insert", 0)
            req = self._yt.videos().insert(part="snippet,status", body=body, media_body=media,
                                           notifySubscribers=notify_subscribers)
            resp = None
            while resp is None:
                status, resp = req.next_chunk(num_retries=3)
                if progress is not None:
                    progress(1.0 if resp is not None else status.progress() if status else 0.0)
        except Exception as exc:
            raise self._classify_api_error(exc) from None
        return UploadResult(resp["id"], (resp.get("status") or {}).get("privacyStatus"))


# ---------------------------------------------------------------------------
# error classification
# ---------------------------------------------------------------------------
def _http_reason(exc: Any) -> tuple[int, str, str]:
    status = int(getattr(getattr(exc, "resp", None), "status", 0) or 0)
    reason, message = "", ""
    content = getattr(exc, "content", b"") or b""
    try:
        data = json.loads(content.decode("utf-8") if isinstance(content, bytes) else content)
        err = data.get("error", {}) if isinstance(data, dict) else {}
        if isinstance(err, dict):
            message = err.get("message", "")
            errors = err.get("errors") or []
            if errors:
                reason = errors[0].get("reason", "")
            if not reason:
                for d in err.get("details") or []:
                    reason = d.get("reason") or reason
            if not reason and err.get("status"):
                reason = err["status"]
        elif isinstance(err, str):
            reason = err
    except (ValueError, AttributeError, UnicodeDecodeError):
        pass
    return status, reason, message


def _retry_after(exc: Any) -> float | None:
    """Seconds from a Retry-After header (the date form is ignored)."""
    resp = getattr(exc, "resp", None)
    try:
        value = resp.get("retry-after") if resp is not None else None
        return max(0.0, float(value)) if value else None
    except (TypeError, ValueError, AttributeError):
        return None


def classify(exc: BaseException) -> YouTubeError:
    if isinstance(exc, YouTubeError):
        return exc
    name = type(exc).__name__
    if name in ("HttpError", "ResumableUploadError"):
        status, reason, message = _http_reason(exc)
        msg = f"YouTube said {status} {reason}: {message}".strip()
        if reason == "rateLimitExceeded" and "Video Uploads per day" in message:
            # The project's daily videos.insert allowance; it only resets at midnight PT.
            return YouTubeError(LIMIT, "quotaExceeded", (
                "This Google project's uploads for today are used up. Uploads resume "
                "automatically after midnight Pacific Time."))
        if reason in LIMIT_REASONS:
            if reason == "uploadLimitExceeded":
                msg = ("YouTube's daily upload limit for this channel is reached. Uploads will "
                       "pause and resume automatically. Verifying your channel's phone number "
                       "in YouTube Studio raises this limit.")
            else:
                msg = ("The API project's daily quota is used up. Uploads will resume after "
                       "midnight Pacific Time.")
            return YouTubeError(LIMIT, reason, msg)
        if status == 401 or reason in AUTH_REASONS:
            return YouTubeError(AUTH, reason or str(status),
                                f"{msg}. Run:  shortlark youtube-login")
        if status in (429, 500, 502, 503, 504) or reason in TRANSIENT_REASONS:
            return YouTubeError(TRANSIENT, reason or str(status), msg, _retry_after(exc))
        return YouTubeError(PERMANENT, reason or str(status), msg)
    if name == "RefreshError":
        if "invalid_grant" in str(exc):
            return YouTubeError(AUTH, "invalid_grant", TESTING_MODE_HELP)
        return YouTubeError(AUTH, "refresh", f"YouTube login problem: {exc}")
    if isinstance(exc, FileNotFoundError):
        return YouTubeError(PERMANENT, "fileMissing", f"Clip file is gone: {exc.filename}")
    if isinstance(exc, ConnectionError | TimeoutError | OSError) or name in (
        "TransportError", "ServerNotFoundError", "HttpLib2Error", "SSLError",
        "RemoteDisconnected", "IncompleteRead",
    ):
        return YouTubeError(TRANSIENT, "network", f"Network problem: {exc or name}")
    return YouTubeError(TRANSIENT, name, f"Unexpected upload error ({name}): {exc}")


def next_pacific_midnight(now: float) -> float:
    pt = ZoneInfo("America/Los_Angeles")
    local = datetime.fromtimestamp(now, pt)
    nxt = (local + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    return nxt.timestamp()
