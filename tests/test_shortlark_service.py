"""Shortlark's own services (1.5): built-in Google client, AI titles via shortlark.in,
upload reports, and asking 1.4 users to sign in again."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from stream_clipper import shortlark_service as service
from stream_clipper.config import Config
from stream_clipper.desktop_api import DesktopApi
from stream_clipper.shorts_errors import AIConfigError, LimitedError, SchedulerError
from stream_clipper.shorts_metadata import MetadataGenerator

ROOT = Path(__file__).resolve().parents[1]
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


def generator(fake: FakeService, monkeypatch,
              token: str = "ya29.token") -> tuple[MetadataGenerator, list[float]]:
    monkeypatch.setattr(service, "post", fake)
    sleeps: list[float] = []
    gen = MetadataGenerator("shortlark", "", "", min_interval_seconds=0,
                            sleep=sleeps.append, clock=lambda: 0.0,
                            token_provider=lambda: token)
    return gen, sleeps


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
    api = DesktopApi(clock=lambda: 0.0, opener=print,
                     schtasks=lambda *a, **k: subprocess.CompletedProcess(a, 1, "", ""))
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
def test_ai_titles_come_from_shortlark_with_the_youtube_token(monkeypatch):
    fake = FakeService(reply(200, {**GOOD, "remainingToday": 9}))
    gen, _ = generator(fake, monkeypatch)
    gen.check_model()  # nothing to check: shortlark.in picks the model

    result = gen.generate("x" * 20_000, "en-US<script>")

    assert result.title == GOOD["title"]
    assert "#valorant" in result.description
    [call] = fake.calls
    assert call["path"] == "/api/v1/ai/metadata" and call["token"] == "ya29.token"
    assert len(call["body"]["transcript"]) == 12_000
    assert call["body"]["language"] == "en-USscript"
    assert set(call["body"]) == {"transcript", "language"}  # nothing else leaves the PC


def test_daily_limit_makes_the_short_wait_until_tomorrow(monkeypatch):
    fake = FakeService(error(429, "quota_exceeded", "This channel has used today's 10 AI titles.",
                             retry_after=5 * 3600))
    gen, _ = generator(fake, monkeypatch)
    with pytest.raises(LimitedError) as caught:
        gen.generate("hello there", "en")
    assert caught.value.retry_after == 5 * 3600
    assert len(fake.calls) == 1  # no retries against a daily limit


def test_a_rejected_sign_in_stops_the_run_and_asks_to_sign_in_again(monkeypatch):
    fake = FakeService(error(401, "unauthorized", "Sign in to YouTube again."))
    gen, _ = generator(fake, monkeypatch)
    with pytest.raises(AIConfigError, match="Sign in to YouTube again"):
        gen.generate("hello there", "en")


def test_short_lived_problems_are_retried_with_the_servers_wait(monkeypatch):
    fake = FakeService(error(429, "rate_limited", "Slow down.", retry_after=7),
                       service.ServiceUnreachable("offline"),
                       reply(200, {**GOOD, "remainingToday": 3}))
    gen, sleeps = generator(fake, monkeypatch)
    assert gen.generate("hello there", "en").title == GOOD["title"]
    assert sleeps[0] == 7 and len(fake.calls) == 3


def test_a_paused_service_waits_instead_of_failing(monkeypatch):
    fake = FakeService(error(503, "unavailable", "AI titles are paused for now.", retry_after=3600))
    gen, _ = generator(fake, monkeypatch)
    with pytest.raises(LimitedError):
        gen.generate("hello there", "en")


def test_bad_ai_output_from_the_server_is_still_checked(monkeypatch):
    fake = FakeService(reply(200, {"title": "", "description": "no hashtags", "remainingToday": 1}))
    gen, _ = generator(fake, monkeypatch)
    with pytest.raises(SchedulerError):
        gen.generate("hello there", "en")


def test_without_a_sign_in_there_are_no_ai_titles(monkeypatch):
    monkeypatch.setattr(service, "post", FakeService())
    gen = MetadataGenerator("shortlark", "", "", token_provider=None)
    with pytest.raises(AIConfigError):
        gen.generate("hello there", "en")


def test_the_scheduler_always_uses_shortlark_and_ignores_old_ai_settings(monkeypatch):
    from stream_clipper import shorts_scheduler

    made: list[MetadataGenerator] = []
    monkeypatch.setattr(shorts_scheduler, "_Run",
                        lambda *a, **k: made.append(k["generator"]) or _Done())
    cfg = Config()
    cfg.youtube.ai_provider, cfg.youtube.ai_api_key = "gpt", "sk-old-key"

    class Client:
        def access_token(self) -> str:
            return "ya29.token"

    shorts_scheduler.run_schedule_job(cfg.youtube, Client())  # type: ignore[arg-type]
    assert made[0].provider == "shortlark" and made[0].api_key == ""
    assert made[0].token_provider is not None and made[0].token_provider() == "ya29.token"


class _Done:
    def run(self):
        return None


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
