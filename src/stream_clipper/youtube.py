"""YouTube Data API v3: OAuth (installed-app flow), uploads and error classification.

Facts checked against Google's official docs (Dec 2026):
- videos.insert has its own "Video Uploads" quota bucket: 100 calls/day by default, 1 unit
  per call. Other methods share a 10,000-unit/day quota, reset at midnight Pacific Time.
- The per-channel daily upload limit (error uploadLimitExceeded) is separate from API
  quota. Verifying the channel's phone number raises it ("higher daily limit").
- Google's upload guide says unverified projects aren't restricted to private for public or
  unlisted uploads and don't need an API Compliance Audit for those uploads.
- Caption listing/download and video updates require the youtube.force-ssl OAuth scope.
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
    "https://www.googleapis.com/auth/youtube.force-ssl",
]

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
    def __init__(self, kind: str, reason: str, message: str):
        self.kind, self.reason = kind, reason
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


def load_credentials(token_path: Path, refresh: bool = True) -> Any:
    """Load saved credentials, refreshing if needed. Raises YouTubeError(AUTH)."""
    from google.auth.exceptions import RefreshError, TransportError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not token_path.is_file():
        raise YouTubeError(AUTH, "noToken", f"Not logged in to YouTube. Run:  {LOGIN_COMMAND}")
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
    save_token(creds, token_path, extra)
    print("Logged in. Uploads and scheduling will use channel: "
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
    status: dict[str, Any] | None = None  # the video's status as YouTube returned it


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

    def uploaded_videos(self) -> list[dict[str, Any]]:
        """Return the authenticated channel's uploads with owner-only video details."""
        try:
            self._record_quota("channels.list", 1)
            response = self._yt.channels().list(
                part="contentDetails", mine=True).execute()
            items = response.get("items") or []
            if not items:
                raise YouTubeError(PERMANENT, "noChannel",
                                   "This Google account has no YouTube channel.")
            playlist_id = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
            ids: list[str] = []
            page_token = None
            while True:
                self._record_quota("playlistItems.list", 1)
                page = self._yt.playlistItems().list(
                    part="contentDetails", playlistId=playlist_id, maxResults=50,
                    pageToken=page_token).execute()
                ids.extend(item["contentDetails"]["videoId"]
                           for item in page.get("items") or [])
                page_token = page.get("nextPageToken")
                if not page_token:
                    break
            videos: list[dict[str, Any]] = []
            for start in range(0, len(ids), 50):
                self._record_quota("videos.list", 1)
                page = self._yt.videos().list(
                    part="snippet,status,contentDetails,fileDetails",
                    id=",".join(ids[start:start + 50])).execute()
                videos.extend(page.get("items") or [])
            return videos
        except Exception as exc:
            raise self._classify_api_error(exc) from None

    def auto_transcript(self, video_id: str) -> tuple[str, str] | None:
        """Download a serving, autogenerated caption track through the Data API."""
        try:
            self._record_quota("captions.list", 50)
            response = self._yt.captions().list(
                part="id,snippet", videoId=video_id).execute()
            tracks = [
                item for item in response.get("items") or []
                # The docs spell it "ASR"; compare without case so "asr" also matches.
                if str((item.get("snippet") or {}).get("trackKind", "")).upper() == "ASR"
                and str((item.get("snippet") or {}).get("status", "serving")).lower()
                == "serving"
            ]
            if not tracks:
                return None
            tracks.sort(key=lambda item: (
                (item.get("snippet") or {}).get("language", "").split("-")[0]
                not in {"hi", "en"},
                (item.get("snippet") or {}).get("language", ""),
            ))
            track = tracks[0]
            self._record_quota("captions.download", 200)
            body = self._yt.captions().download(id=track["id"], tfmt="vtt").execute()
            text = body.decode("utf-8-sig", errors="replace") if isinstance(body, bytes) \
                else str(body)
            return text, (track.get("snippet") or {}).get("language", "")
        except Exception as exc:
            raise self._classify_api_error(exc) from None

    def update_video(self, resource: dict[str, Any]) -> dict[str, Any]:
        try:
            self._record_quota("videos.update", 50)
            return self._yt.videos().update(
                part="snippet,status", body=resource).execute()
        except Exception as exc:
            raise self._classify_api_error(exc) from None

    def upload(self, path: Path, title: str, description: str, tags: list[str],
               privacy: str, category_id: str = "20", made_for_kids: bool = False,
               notify_subscribers: bool = False,
               progress: Callable[[float], None] | None = None,
               session_uri: str | None = None, start_offset: int = 0,
               on_session: Callable[[str], None] | None = None) -> UploadResult:
        """Resumable upload in 8 MB chunks; `progress` gets 0.0-1.0 after each chunk.

        `on_session` receives the upload session's address once YouTube has created it, so
        it can be saved; passing it back as `session_uri` (with `start_offset` from
        upload_status) continues that upload instead of starting a second video."""
        from googleapiclient.http import MediaFileUpload

        if not path.is_file():
            raise YouTubeError(PERMANENT, "fileMissing", f"Clip file is gone: {path}")
        body = {
            "snippet": {"title": title, "description": description, "tags": tags,
                        "categoryId": category_id},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": made_for_kids},
        }
        media = MediaFileUpload(str(path), mimetype="video/mp4", chunksize=8 * 1024 * 1024,
                                resumable=True)
        try:
            self._record_quota("videos.insert", 0)
            req = self._yt.videos().insert(part="snippet,status", body=body, media_body=media,
                                           notifySubscribers=notify_subscribers)
            if session_uri:
                req.resumable_uri = session_uri
                req.resumable_progress = start_offset
            told = bool(session_uri)
            resp = None
            while resp is None:
                status, resp = req.next_chunk(num_retries=3)
                uri = getattr(req, "resumable_uri", None)
                if on_session is not None and uri and not told:
                    on_session(uri)
                    told = True
                if progress is not None:
                    progress(1.0 if resp is not None else status.progress() if status else 0.0)
        except Exception as exc:
            raise self._classify_api_error(exc) from None
        return UploadResult(resp["id"], (resp.get("status") or {}).get("privacyStatus"),
                            resp.get("status"))

    def upload_status(self, session_uri: str, size: int) -> tuple[str, Any]:
        """Ask an upload session how far it got: ("done", video resource),
        ("partial", next byte to send) or ("gone", None) if YouTube no longer knows it."""
        from google.auth.transport.requests import AuthorizedSession

        try:
            reply = AuthorizedSession(self._creds).put(
                session_uri, data=b"", timeout=60,
                headers={"Content-Range": f"bytes */{size}", "Content-Length": "0"})
        except Exception as exc:
            raise self._classify_api_error(exc) from None
        if reply.status_code in (200, 201):
            return "done", reply.json()
        if reply.status_code == 308:
            got = reply.headers.get("Range", "")
            return "partial", int(got.rsplit("-", 1)[1]) + 1 if "-" in got else 0
        if reply.status_code in (404, 410):
            return "gone", None
        kind = TRANSIENT if reply.status_code in (429, 500, 502, 503, 504) else PERMANENT
        raise YouTubeError(kind, str(reply.status_code),
                           f"YouTube did not say how far the upload got (HTTP "
                           f"{reply.status_code}).")

    def set_publish_time(self, video_id: str, status: dict[str, Any] | None,
                         publish_at: datetime) -> dict[str, Any]:
        """Make an uploaded video private with a scheduled publish time. Only the status
        part is sent; its other writable settings are kept from `status`."""
        keep = ("license", "embeddable", "publicStatsViewable", "selfDeclaredMadeForKids",
                "containsSyntheticMedia")
        new_status = {k: v for k, v in (status or {}).items() if k in keep}
        new_status["privacyStatus"] = "private"
        new_status["publishAt"] = publish_at.astimezone(ZoneInfo("UTC")).isoformat().replace(
            "+00:00", "Z")
        try:
            self._record_quota("videos.update", 50)
            return self._yt.videos().update(
                part="status", body={"id": video_id, "status": new_status}).execute()
        except Exception as exc:
            raise self._classify_api_error(exc) from None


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
            return YouTubeError(TRANSIENT, reason or str(status), msg)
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
