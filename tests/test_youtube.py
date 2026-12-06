from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httplib2
import pytest
from googleapiclient.errors import HttpError

from stream_clipper import youtube as yt
from stream_clipper.youtube import (
    AUTH,
    LIMIT,
    PERMANENT,
    TRANSIENT,
    ClientSecretError,
    check_client_secret,
    classify,
    next_pacific_midnight,
)


def http_error(status: int, reason: str, message: str = "msg") -> HttpError:
    content = json.dumps({"error": {"code": status, "message": message,
                                    "errors": [{"reason": reason, "message": message}]}})
    return HttpError(httplib2.Response({"status": status}), content.encode())


@pytest.mark.parametrize("status,reason,kind", [
    (400, "uploadLimitExceeded", LIMIT),
    (403, "quotaExceeded", LIMIT),
    (401, "authError", AUTH),
    (403, "insufficientPermissions", AUTH),
    (403, "youtubeSignupRequired", AUTH),
    (500, "backendError", TRANSIENT),
    (503, "", TRANSIENT),
    (429, "rateLimitExceeded", TRANSIENT),
    (400, "invalidTitle", PERMANENT),
    (400, "invalidTags", PERMANENT),
    (403, "forbiddenPrivacySetting", PERMANENT),
])
def test_classify_http(status, reason, kind):
    err = classify(http_error(status, reason))
    assert err.kind == kind
    assert err.reason == (reason or str(status))


def test_upload_limit_message_mentions_phone_verification():
    assert "phone" in str(classify(http_error(400, "uploadLimitExceeded")))


def test_classify_refresh_error_testing_mode():
    from google.auth.exceptions import RefreshError

    err = classify(RefreshError("invalid_grant: Token has been expired or revoked."))
    assert err.kind == AUTH and "7 days" in str(err) and "In production" in str(err)


def test_classify_network_and_missing_file():
    assert classify(ConnectionResetError("reset")).kind == TRANSIENT
    assert classify(TimeoutError()).kind == TRANSIENT
    assert classify(FileNotFoundError(2, "nope", "x.mp4")).kind == PERMANENT


def test_next_pacific_midnight():
    pt = ZoneInfo("America/Los_Angeles")
    now = datetime(2026, 11, 30, 15, 0, tzinfo=pt).timestamp()
    nxt = datetime.fromtimestamp(next_pacific_midnight(now), pt)
    assert (nxt.day, nxt.hour, nxt.minute) == (1, 0, 5)


# ---- client_secret.json checks --------------------------------------------------
def secret(tmp_path: Path, data) -> Path:
    p = tmp_path / "client_secret.json"
    p.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")
    return p


INSTALLED = {"installed": {"client_id": "id.apps.googleusercontent.com",
                           "client_secret": "fake-for-tests", "auth_uri": "https://a",
                           "token_uri": "https://t", "redirect_uris": ["http://localhost"]}}


def test_desktop_client_ok(tmp_path):
    assert "installed" in check_client_secret(secret(tmp_path, INSTALLED))


@pytest.mark.parametrize("data,needle", [
    ({"web": {"client_id": "x"}}, "Web application"),
    ({"type": "service_account"}, "service-account"),
    ({"something": 1}, "Desktop app"),
    ("{not json", "not valid JSON"),
    ({"installed": {"client_id": "x"}}, "missing"),
])
def test_wrong_client_types_explained(tmp_path, data, needle):
    with pytest.raises(ClientSecretError) as ei:
        check_client_secret(secret(tmp_path, data))
    assert needle in str(ei.value)


def test_missing_client_secret(tmp_path):
    with pytest.raises(ClientSecretError) as ei:
        check_client_secret(tmp_path / "nope.json")
    assert "Desktop app" in str(ei.value)


# ---- token storage ---------------------------------------------------------------
class FakeCreds:
    def to_json(self) -> str:
        return json.dumps({"token": "t", "refresh_token": "r", "client_id": "c",
                           "client_secret": "s", "scopes": yt.SCOPES})


def test_save_token_is_private(tmp_path):
    p = tmp_path / "token.json"
    yt.save_token(FakeCreds(), p, {"channel_title": "Example Gaming Channel"})
    assert yt.token_meta(p)["channel_title"] == "Example Gaming Channel"
    if sys.platform != "win32":
        assert (os.stat(p).st_mode & 0o777) == 0o600


def test_load_credentials_without_token(tmp_path):
    with pytest.raises(yt.YouTubeError) as ei:
        yt.load_credentials(
            tmp_path / "token.json",
            login_command="shortlark youtube-login --scheduler",
        )
    assert ei.value.kind == AUTH and "youtube-login" in str(ei.value)
    assert "--scheduler" in str(ei.value)


def test_youtube_edit_scope_is_requested():
    assert "https://www.googleapis.com/auth/youtube.force-ssl" in yt.SCOPES


def test_quota_tracking_separates_oauth_clients(monkeypatch, tmp_path):
    import googleapiclient.discovery

    project_keys = []

    class FakeMeter:
        def __init__(self, _db_path, project_key):
            project_keys.append(project_key)

    monkeypatch.setattr(yt, "YouTubeQuotaMeter", FakeMeter)
    monkeypatch.setattr(yt, "queue_db", lambda: tmp_path / "quota.sqlite3")
    monkeypatch.setattr(googleapiclient.discovery, "build", lambda *_args, **_kwargs: object())

    yt.YouTubeClient(SimpleNamespace(client_id="upload-project-client"))
    yt.YouTubeClient(SimpleNamespace(client_id="scheduler-project-client"))

    assert len(project_keys) == 2 and project_keys[0] != project_keys[1]


@pytest.mark.parametrize("reason", ["quotaExceeded", "dailyLimitExceeded"])
def test_client_tracks_server_reported_project_quota_exhaustion(reason):
    client = yt.YouTubeClient.__new__(yt.YouTubeClient)
    client._project_quota_exceeded = False

    error = client._classify_api_error(http_error(403, reason))

    assert error.reason == reason
    assert client.project_quota_exceeded


def test_upload_reports_progress_after_each_chunk(tmp_path):
    clip = tmp_path / "Short.mp4"
    clip.write_bytes(b"x" * 100)

    class Request:
        def __init__(self):
            self.chunks = [(SimpleNamespace(progress=lambda: 0.5), None),
                           (None, {"id": "vid1", "status": {"privacyStatus": "unlisted"}})]

        def next_chunk(self, num_retries=0):
            return self.chunks.pop(0)

    videos = SimpleNamespace(insert=lambda **kw: Request())
    client = yt.YouTubeClient.__new__(yt.YouTubeClient)
    client._yt = SimpleNamespace(videos=lambda: videos)
    seen = []

    result = client.upload(clip, "t", "d", [], "unlisted", progress=seen.append)

    assert result.video_id == "vid1" and seen == [0.5, 1.0]


def test_daily_upload_quota_sent_as_rate_limit_is_a_daily_limit():
    # What YouTube sent on 2026-12-06 when a project's 100 uploads for the day were used.
    message = ("Quota exceeded for quota metric 'Video Uploads' and limit 'Video Uploads per "
               "day' of service 'youtube.googleapis.com' for consumer 'project_number:1'.")
    err = classify(http_error(429, "rateLimitExceeded", message))
    assert (err.kind, err.reason) == (LIMIT, "quotaExceeded")
    assert "uploads for today" in str(err) and "midnight Pacific Time" in str(err)


def test_per_minute_rate_limit_stays_temporary():
    message = "Quota exceeded for quota metric 'Queries' and limit 'Queries per minute'."
    assert classify(http_error(429, "rateLimitExceeded", message)).kind == TRANSIENT
