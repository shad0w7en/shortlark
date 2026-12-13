"""Shortlark's own services: built-in Google client, AI drafts via shortlark.in from the
clip's sound, upload reports, deleting the channel's data, and asking older sign-ins to
sign in again."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from stream_clipper import shortlark_service as service
from stream_clipper.ai_titles import AIConfigError, AIError, LimitedError, write_draft
from stream_clipper.config import Config
from stream_clipper.desktop_api import DesktopApi

ROOT = Path(__file__).resolve().parents[1]
REAL_FETCH_STATUS = service.fetch_status   # conftest swaps it for a fake in every test
CLIENT_ID = "123456789-abcdef.apps.googleusercontent.com"
GOOD = {"title": "Clutch 1v4 on Ascent",
        "description": "Last round, last bullet.\n\n#valorant #clutch #ace"}


def write_client(path: Path, client_id: str = CLIENT_ID) -> Path:
    path.write_text(json.dumps({"installed": {
        "client_id": client_id, "client_secret": "not-really-secret",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token"}}), encoding="utf-8")
    return path


class FakeService:
    """Stands in for service.post: answers from a list and records each request."""

    def __init__(self, *answers: service.ServiceResponse | Exception):
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, path: str, token: str, body: dict[str, Any], timeout: float):
        self.calls.append({"path": path, "token": token, "body": body})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def reply(status: int, body: dict[str, Any] | None = None,
          retry_after: float | None = None) -> service.ServiceResponse:
    return service.ServiceResponse(status, body or {}, retry_after)


def error(status: int, code: str, message: str, retry_after: float | None = None):
    return reply(status, {"error": {"code": code, "message": message}}, retry_after)


AUDIO = b"OggS fake opus bytes"


def draft(fake: FakeService, monkeypatch, audio: bytes = AUDIO,
          token: str = "ya29.token") -> tuple[Any, list[float]]:
    monkeypatch.setattr(service, "post", fake)
    sleeps: list[float] = []
    return write_draft(audio, lambda: token, sleep=sleeps.append), sleeps


# ------------------------------------------------------------------ service url
@pytest.mark.parametrize(("value", "expected"), [
    ("", "https://shortlark.in"),
    ("https://staging.example.com/", "https://staging.example.com"),
    ("http://localhost:3000", "http://localhost:3000"),
    ("http://127.0.0.1:3000", "http://127.0.0.1:3000"),
    ("http://evil.example.com", "https://shortlark.in"),  # never send a token in the clear
    ("ftp://shortlark.in", "https://shortlark.in"),
])
def test_service_url_allows_only_https_or_this_pc(monkeypatch, value, expected):
    monkeypatch.setenv(service.SERVICE_URL_ENV, value)
    assert service.service_url() == expected


# --------------------------------------------------------------- Google client
def test_builtin_client_is_used_instead_of_a_users_own_file(tmp_path, monkeypatch):
    builtin = write_client(tmp_path / "google_client.json")
    cfg = Config()
    own = write_client(tmp_path / "mine.json", "9-x.apps.googleusercontent.com")
    cfg.youtube.client_secret_file = str(own)
    assert cfg.client_secret_path() == Path(cfg.youtube.client_secret_file)

    monkeypatch.setattr(service, "BUILTIN_CLIENT_FILE", builtin)
    assert cfg.client_secret_path() == builtin


def test_client_id_of_reads_client_files_and_tokens_and_tolerates_junk(tmp_path):
    assert service.client_id_of(write_client(tmp_path / "c.json")) == CLIENT_ID
    token = tmp_path / "token.json"
    token.write_text(json.dumps({"client_id": CLIENT_ID, "refresh_token": "r"}), encoding="utf-8")
    assert service.client_id_of(token) == CLIENT_ID
    (tmp_path / "bad.json").write_text("not json", encoding="utf-8")
    assert service.client_id_of(tmp_path / "bad.json") == ""
    assert service.client_id_of(tmp_path / "missing.json") == ""


def test_a_sign_in_from_an_earlier_version_needs_signing_in_again(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "BUILTIN_CLIENT_FILE", write_client(tmp_path / "builtin.json"))
    api = DesktopApi(clock=lambda: 0.0, opener=print)
    token = Config().token_path()
    token.parent.mkdir(parents=True, exist_ok=True)
    assert api.needs_setup() is True  # not signed in at all

    own_client = {"client_id": "42-own.apps.googleusercontent.com"}
    token.write_text(json.dumps(own_client), encoding="utf-8")
    assert api.needs_setup() is True  # 1.4 sign-in through the user's own project
    assert api.settings()["signed_in"] is False

    token.write_text(json.dumps({"client_id": CLIENT_ID}), encoding="utf-8")
    assert api.needs_setup() is False  # no AI key needed any more
    assert api.settings()["signed_in"] is True


@pytest.mark.parametrize(("content", "ok"), [
    (None, True),
    ('{"web": {"client_id": "1-a.apps.googleusercontent.com"}}', False),
    ('{"installed": {"client_id": "nope"}}', False),
    ("not json", False),
])
def test_release_build_checks_the_client_file(tmp_path, content, ok):
    path = tmp_path / "google_client.json"
    if content is None:
        write_client(path)
    else:
        path.write_text(content, encoding="utf-8")
    script = ROOT / "scripts" / "check_google_client.py"
    result = subprocess.run([sys.executable, str(script), str(path)],
                            capture_output=True, text=True)
    assert (result.returncode == 0) is ok
    assert "not-really-secret" not in result.stdout + result.stderr


def test_the_client_file_is_never_committed():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "src/stream_clipper/data/google_client.json" in ignored


# ------------------------------------------------------------------- AI titles
def test_ai_drafts_send_only_the_clips_sound_with_the_youtube_token(monkeypatch):
    import base64

    fake = FakeService(reply(200, {**GOOD, "remainingToday": 9}))
    result, _ = draft(fake, monkeypatch)

    assert result.title == GOOD["title"] and result.remaining_today == 9
    [call] = fake.calls
    assert call["path"] == "/api/v1/ai/metadata" and call["token"] == "ya29.token"
    assert call["body"] == {"audio": {"data": base64.b64encode(AUDIO).decode(),
                                      "mimeType": "audio/ogg"}}   # nothing else leaves the PC


def test_sound_too_long_for_the_server_is_not_sent(monkeypatch):
    fake = FakeService()
    with pytest.raises(AIError, match="too long"):
        draft(fake, monkeypatch, audio=b"x" * 1_600_000)
    assert fake.calls == []


def test_daily_limit_says_so_without_retrying(monkeypatch):
    fake = FakeService(error(429, "quota_exceeded", "This channel has used today's 10 AI titles.",
                             retry_after=5 * 3600))
    with pytest.raises(LimitedError) as caught:
        draft(fake, monkeypatch)
    assert caught.value.retry_after == 5 * 3600
    assert len(fake.calls) == 1


def test_a_rejected_sign_in_asks_to_sign_in_again(monkeypatch):
    fake = FakeService(error(401, "unauthorized", "Sign in to YouTube again."))
    with pytest.raises(AIConfigError, match="Sign in to YouTube again"):
        draft(fake, monkeypatch)


def test_short_lived_problems_are_retried_with_the_servers_wait(monkeypatch):
    fake = FakeService(error(429, "rate_limited", "Slow down.", retry_after=7),
                       service.ServiceUnreachable("offline"),
                       reply(200, {**GOOD, "remainingToday": 3}))
    result, sleeps = draft(fake, monkeypatch)
    assert result.title == GOOD["title"]
    assert sleeps[0] == 7 and len(fake.calls) == 3


def test_a_paused_service_is_a_limit_not_a_failure(monkeypatch):
    fake = FakeService(error(503, "unavailable", "AI titles are paused for now.", retry_after=3600))
    with pytest.raises(LimitedError):
        draft(fake, monkeypatch)


def test_answers_are_kept_inside_youtubes_limits(monkeypatch):
    fake = FakeService(reply(200, {"title": "<b>" + "word " * 40, "description": "é" * 4000,
                                   "remainingToday": 1}))
    result, _ = draft(fake, monkeypatch)
    assert "<" not in result.title and len(result.title) <= 100
    assert len(result.description.encode("utf-8")) <= 5000
    with pytest.raises(AIError):
        draft(FakeService(reply(200, {"title": "", "description": "x"})), monkeypatch)


def test_without_a_sign_in_there_are_no_ai_drafts(monkeypatch):
    def no_token() -> str:
        raise RuntimeError("Not logged in")

    monkeypatch.setattr(service, "post", FakeService())
    with pytest.raises(AIConfigError):
        write_draft(AUDIO, no_token)


# ------------------------------------------------------------- delete my data
def test_deleting_channel_data_asks_shortlark_with_an_empty_body(monkeypatch):
    fake = FakeService(reply(200, {"deleted": True}), reply(503, {}))
    monkeypatch.setattr(service, "post", fake)
    assert service.delete_channel_data("ya29.token") is True
    assert fake.calls[0] == {"path": "/api/v1/data/delete", "token": "ya29.token", "body": {}}
    assert service.delete_channel_data("ya29.token") is False


# ------------------------------------------------------------- upload reports
def test_upload_report_never_raises(monkeypatch):
    monkeypatch.setattr(service, "post", FakeService(service.ServiceUnreachable("offline")))
    service.report_upload(lambda: "ya29.token")

    def broken_token() -> str:
        raise RuntimeError("refresh failed")

    service.report_upload(broken_token)


def test_upload_report_sends_nothing_about_the_video(monkeypatch):
    fake = FakeService(reply(200, {"uploadsToday": 1}))
    monkeypatch.setattr(service, "post", fake)
    service.report_upload(lambda: "ya29.token")
    assert fake.calls == [{"path": "/api/v1/usage/upload", "token": "ya29.token", "body": {}}]


# ------------------------------------------------------------- upload check (1.8)
def test_upload_check_goes_ahead_unless_the_limit_is_reached(monkeypatch):
    fake = FakeService(
        reply(200, {"uploadsToday": 2, "remainingToday": 3}),
        error(429, "quota_exceeded", "This channel has made its 5 uploads for today.", 7200),
        error(429, "rate_limited", "Too many requests.", 60),
        reply(404, {}),
        service.ServiceUnreachable("offline"),
    )
    monkeypatch.setattr(service, "post", fake)
    assert service.upload_check("ya29.token") is None
    assert service.upload_check("ya29.token") == (
        "This channel has made its 5 uploads for today.", 7200)
    assert service.upload_check("ya29.token") is None        # other refusals: go ahead
    assert service.upload_check("ya29.token") is None        # an older website: go ahead
    assert service.upload_check("ya29.token") is None        # no answer: go ahead
    assert fake.calls[0] == {"path": "/api/v1/usage/upload-check", "token": "ya29.token",
                             "body": {}}


def test_upload_check_waits_at_least_a_minute_and_at_most_a_day(monkeypatch):
    monkeypatch.setattr(service, "post", FakeService(
        error(429, "quota_exceeded", "", 5), error(429, "quota_exceeded", "", 999_999)))
    assert service.upload_check("t") == ("This channel's uploads for today are used up.", 60)
    assert service.upload_check("t")[1] == 24 * 3600


# ------------------------------------------------------------- notice (1.8)
class FakeHttp:
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self) -> bytes:
        return self.body


def test_status_reads_the_owners_notice_without_any_sign_in(monkeypatch):
    seen = []

    def urlopen(request, timeout):
        seen.append(request)
        return FakeHttp(json.dumps({"aiTitles": False, "aiEdits": True,
                                    "message": "  Back at 18:00 UTC. " + "x" * 400}).encode())

    monkeypatch.setattr(service.urllib.request, "urlopen", urlopen)
    status = REAL_FETCH_STATUS()
    assert status is not None
    assert status["ai_titles"] is False and status["ai_edits"] is True
    assert status["message"].startswith("Back at 18:00 UTC.") and len(status["message"]) == 300
    assert seen[0].full_url == "https://shortlark.in/api/v1/status"
    assert seen[0].get_method() == "GET"
    assert seen[0].get_header("Authorization") is None


@pytest.mark.parametrize("answer", [b"not json", b"[1, 2]", OSError("offline")])
def test_status_is_none_when_unreadable(monkeypatch, answer):
    def urlopen(request, timeout):
        if isinstance(answer, Exception):
            raise answer
        return FakeHttp(answer)

    monkeypatch.setattr(service.urllib.request, "urlopen", urlopen)
    assert REAL_FETCH_STATUS() is None
