from __future__ import annotations

import json
from pathlib import Path

import httplib2
from googleapiclient.errors import HttpError

from stream_clipper import paths
from stream_clipper.config import YouTubeConfig
from stream_clipper.notify import Notifier
from stream_clipper.queue_db import DONE, FAILED, PENDING, UploadQueue
from stream_clipper.uploader import (
    BACKOFF_CAP,
    KEY_AUTH_PAUSED,
    KEY_LIMIT_REASON,
    KEY_LIMIT_UNTIL,
    SHORTLARK_LIMIT,
    UploadWorker,
    backoff_seconds,
    limit_reason_text,
)
from stream_clipper.youtube import UploadResult


def http_error(status: int, reason: str) -> HttpError:
    body = json.dumps({"error": {"code": status, "message": reason,
                                 "errors": [{"reason": reason}]}}).encode()
    return HttpError(httplib2.Response({"status": status}), body)


class FakeYT:
    def __init__(self, script: list):
        self.script = list(script)
        self.calls: list[dict] = []

    def upload(self, path, title, description, tags, privacy, **kw):
        self.calls.append({"path": path, "title": title, "privacy": privacy, **kw})
        step = self.script.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step


class Clock:
    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def setup(tmp_path: Path, script: list, **cfg_kw):
    clip = tmp_path / "Short.mp4"
    clip.write_bytes(b"x" * 100)
    q = UploadQueue(paths.queue_db())
    jid = q.add(clip, "My clip", "d", ["t"], "private", status="pending")
    fake = FakeYT(script)
    clock = Clock()
    token = tmp_path / "token.json"
    token.write_text("{}")
    w = UploadWorker(q, lambda: fake, YouTubeConfig(**cfg_kw), Notifier(False), token, clock)
    w.jitter, w.sleep = (lambda: 0.0), (lambda _s: None)  # no randomness, no real waits
    return w, q, jid, fake, clock, clip, token


def test_backoff_doubles_and_caps():
    assert [backoff_seconds(i) for i in (1, 2, 3)] == [60, 120, 240]
    assert backoff_seconds(30) == BACKOFF_CAP == 6 * 3600


def test_success_and_delete_clip(tmp_path):
    w, q, jid, fake, _c, clip, _t = setup(
        tmp_path, [UploadResult("vid1", "private")], delete_clip_after_upload=True)
    assert w.process_one() == "done"
    assert q.get(jid).status == DONE and q.get(jid).video_id == "vid1"
    assert not clip.exists()
    assert fake.calls[0]["category_id"] == "20"
    assert w.notifier.sent[-1][0] == "Short uploaded"


def test_clip_kept_by_default(tmp_path):
    w, _q, _jid, _f, _c, clip, _t = setup(tmp_path, [UploadResult("v", "private")])
    w.process_one()
    assert clip.exists()


def test_privacy_mismatch_is_reported(tmp_path):
    w, q, jid, _f, _c, _clip, _t = setup(tmp_path, [UploadResult("v", "private")])
    q.get(jid)
    q._db.execute("UPDATE uploads SET privacy='public' WHERE id=?", (jid,))
    q._db.commit()
    w.process_one()
    assert q.get(jid).final_privacy == "private"
    assert "instead of 'public'" in w.notifier.sent[-1][1]


def test_transient_backoff_then_success(tmp_path):
    w, q, jid, _f, clock, _clip, _t = setup(
        tmp_path, [http_error(503, "backendError"), ConnectionResetError("reset"),
                   UploadResult("v", "private")])
    assert w.process_one() == "retry"
    assert q.get(jid).next_attempt_at == clock.t + 60
    assert w.process_one() == "idle"  # not due yet
    clock.t += 60
    assert w.process_one() == "retry"
    assert q.get(jid).next_attempt_at == clock.t + 120
    clock.t += 120
    assert w.process_one() == "done"


def test_transient_gives_up_after_max_attempts(tmp_path):
    w, q, jid, _f, clock, _clip, _t = setup(
        tmp_path, [http_error(500, "backendError")] * 3, max_attempts=3)
    for _ in range(2):
        assert w.process_one() == "retry"
        clock.t += BACKOFF_CAP
    assert w.process_one() == "failed"
    assert q.get(jid).status == FAILED and q.get(jid).attempts == 3


def test_permanent_fails_immediately(tmp_path):
    w, q, jid, _f, _c, _clip, _t = setup(tmp_path, [http_error(400, "invalidTitle")])
    assert w.process_one() == "failed"
    assert q.get(jid).error_kind == "PERMANENT"


def test_upload_limit_pauses_everything_and_resumes(tmp_path):
    w, q, jid, _f, clock, _clip, _t = setup(
        tmp_path, [http_error(400, "uploadLimitExceeded"), UploadResult("v", "private")],
        limit_pause_hours=6)
    q.add(tmp_path / "Short.mp4", "second", status="pending")
    assert w.process_one() == "retry"
    assert float(q.get_state(KEY_LIMIT_UNTIL)) == clock.t + 6 * 3600
    assert q.get(jid).attempts == 0 and q.get(jid).status == PENDING
    assert w.process_one() == "paused"  # second job also waits
    assert "upload limit" in w.paused_reason()
    clock.t += 6 * 3600 + 1
    assert w.process_one() == "done"
    assert q.get_state(KEY_LIMIT_UNTIL) is None


def test_quota_exceeded_waits_for_pacific_midnight(tmp_path):
    w, q, _jid, _f, clock, _clip, _t = setup(tmp_path, [http_error(403, "quotaExceeded")])
    w.process_one()
    until = float(q.get_state(KEY_LIMIT_UNTIL))
    assert clock.t < until <= clock.t + 25 * 3600


def test_auth_pauses_until_token_changes(tmp_path):
    import os

    w, q, jid, _f, _clock, _clip, token = setup(
        tmp_path, [http_error(401, "authError"), UploadResult("v", "private")])
    assert w.process_one() == "retry"
    assert q.get_state(KEY_AUTH_PAUSED) == "1"
    assert w.process_one() == "paused"
    assert w.notifier.sent[-1][0] == "YouTube login needed"
    st = token.stat()
    os.utime(token, (st.st_atime, st.st_mtime + 10))  # youtube-login rewrote the token
    assert w.process_one() == "done"
    assert q.get(jid).status == DONE


def test_missing_file_is_permanent(tmp_path):
    from stream_clipper.youtube import YouTubeError

    w, q, jid, _f, _c, clip, _t = setup(
        tmp_path, [YouTubeError("PERMANENT", "fileMissing", "Clip file is gone")])
    clip.unlink()
    assert w.process_one() == "failed"
    assert "gone" in q.get(jid).last_error


def test_worker_thread_drains_queue(tmp_path):
    import time

    w, q, jid, _f, _c, _clip, _t = setup(tmp_path, [UploadResult("v", "private")])
    w.clock = time.time
    w.start()
    try:
        for _ in range(50):
            if q.get(jid).status == DONE:
                break
            time.sleep(0.05)
    finally:
        w.stop()
    assert q.get(jid).status == DONE


def test_upload_progress_is_shared_while_uploading_and_cleared_after(tmp_path):
    from stream_clipper.queue_db import KEY_UPLOAD_PROGRESS

    w, q, jid, fake, _c, _clip, _t = setup(tmp_path, [UploadResult("vid1", "unlisted")])
    seen = []

    def upload(path, title, description, tags, privacy, progress=None, **kw):
        seen.append(json.loads(q.get_state(KEY_UPLOAD_PROGRESS)))     # 0% at the start
        progress(0.456)
        seen.append(json.loads(q.get_state(KEY_UPLOAD_PROGRESS)))
        return UploadResult("vid1", "unlisted")

    fake.upload = upload
    assert w.process_one() == "done"

    assert seen == [{"job_id": jid, "percent": 0}, {"job_id": jid, "percent": 45}]
    assert q.get_state(KEY_UPLOAD_PROGRESS) is None


def test_upload_progress_is_cleared_when_the_upload_fails(tmp_path):
    from stream_clipper.queue_db import KEY_UPLOAD_PROGRESS

    w, q, *_ = setup(tmp_path, [http_error(500, "backendError")])
    assert w.process_one() == "retry"
    assert q.get_state(KEY_UPLOAD_PROGRESS) is None


def test_resume_lifts_a_limit_pause_and_tries_the_waiting_clip_at_once(tmp_path):
    from stream_clipper.uploader import resume_paused_uploads

    w, q, jid, _f, clock, _clip, _t = setup(
        tmp_path, [http_error(400, "uploadLimitExceeded"), UploadResult("v", "private")])
    assert w.process_one() == "retry"
    assert w.process_one() == "paused"

    assert resume_paused_uploads(q, clock()) is True
    assert w.process_one() == "done"            # if YouTube still refused, it pauses again
    assert q.get(jid).attempts == 0
    assert resume_paused_uploads(q, clock()) is False   # nothing was paused


def test_resume_also_lifts_a_sign_in_pause(tmp_path):
    from stream_clipper.uploader import resume_paused_uploads

    w, q, _jid, _f, clock, _clip, _t = setup(
        tmp_path, [http_error(401, "authError"), UploadResult("v", "private")])
    assert w.process_one() == "retry"
    assert resume_paused_uploads(q, clock()) is True
    assert w.process_one() == "done"


def test_an_upload_in_another_app_is_not_reset_or_repeated(tmp_path):
    """The tray app is uploading a clip while the window starts uploading too: the
    window must not treat that clip as left over from a crash and upload it again."""
    from stream_clipper.queue_db import UPLOADING
    from stream_clipper.run_lock import single_instance

    w, q, jid, fake, _c, _clip, _t = setup(tmp_path, [UploadResult("v", "private")])
    q.claim_next(now=0)                                     # the other app's upload
    with single_instance(paths.uploader_lock()):            # ... holds the uploader lock
        assert w.run_once() == "busy"
    assert q.get(jid).status == UPLOADING
    assert fake.calls == []


def test_a_clip_left_uploading_by_a_crash_is_uploaded_on_the_next_start(tmp_path):
    w, q, jid, fake, _c, _clip, _t = setup(tmp_path, [UploadResult("v", "private")])
    q.claim_next(now=0)                                     # the app crashed mid-upload
    assert w.run_once() == "idle"
    assert q.get(jid).status == DONE and len(fake.calls) == 1


def test_run_once_uploads_every_due_clip_then_stops(tmp_path):
    w, q, jid, _fake, _c, clip, _t = setup(
        tmp_path, [UploadResult("v1", "private"), UploadResult("v2", "private")])
    second = q.add(clip, "Second", "d", [], "private", status="pending")
    assert w.run_once() == "idle"
    assert q.get(jid).status == DONE and q.get(second).status == DONE


def test_run_once_stops_when_uploads_are_paused(tmp_path):
    w, q, jid, fake, _c, _clip, _t = setup(tmp_path, [http_error(400, "uploadLimitExceeded")])
    assert w.run_once() == "paused"
    assert q.get(jid).status == PENDING and len(fake.calls) == 1


def test_worker_thread_waits_for_the_other_app_then_takes_over(tmp_path):
    import time

    from stream_clipper.run_lock import single_instance

    w, q, jid, _f, _c, _clip, _t = setup(tmp_path, [UploadResult("v", "private")])
    w.clock = time.time
    q.claim_next(now=0)                                     # other app's upload ...
    try:
        with single_instance(paths.uploader_lock()):
            w.start()
            time.sleep(0.2)
            assert q.get(jid).status != DONE                # ... is left alone
        w.wake()                                            # the other app closed
        for _ in range(50):
            if q.get(jid).status == DONE:
                break
            time.sleep(0.05)
    finally:
        w.stop()
    assert q.get(jid).status == DONE


def test_a_scheduled_short_is_uploaded_private_with_its_publish_time(tmp_path):
    clip = tmp_path / "S.mp4"
    clip.write_bytes(b"x")
    q = UploadQueue(paths.queue_db())
    jid = q.add(clip, "Template", "d", [], "unlisted")
    q.approve(jid, "Approved title", "Approved text", ["a"], "private", "2026-12-24T13:00:00Z")
    fake = FakeYT([UploadResult("vid", "private")])
    w = UploadWorker(q, lambda: fake, YouTubeConfig(), Notifier(False), tmp_path / "t.json",
                     Clock())
    assert w.process_one() == "done"
    [call] = fake.calls
    assert call["title"] == "Approved title" and call["privacy"] == "private"
    assert call["publish_at"] == "2026-12-24T13:00:00Z"


def test_upload_is_recorded_even_if_the_database_is_briefly_busy(tmp_path):
    """YouTube has the video: a busy database must not leave the clip 'uploading', or
    the next start puts it back to pending and uploads it a second time."""
    import sqlite3

    w, q, jid, fake, _c, _clip, _t = setup(tmp_path, [UploadResult("vid1", "private")])
    w.sleep = lambda _s: None
    real, fails = q.mark_done, [sqlite3.OperationalError("database is locked")] * 2

    def flaky(*a, **kw):
        if fails:
            raise fails.pop()
        return real(*a, **kw)

    q.mark_done = flaky
    assert w.process_one() == "done"
    assert q.get(jid).status == DONE and q.get(jid).video_id == "vid1"
    assert len(fake.calls) == 1


def test_clearing_progress_cannot_lose_a_finished_upload(tmp_path):
    import sqlite3

    w, q, jid, _f, _c, _clip, _t = setup(tmp_path, [UploadResult("vid1", "private")])
    real = q.set_state

    def flaky(key, value):
        if key == "upload.progress" and value is None:
            raise sqlite3.OperationalError("database is locked")
        return real(key, value)

    q.set_state = flaky
    assert w.process_one() == "done"
    assert q.get(jid).video_id == "vid1"


def test_backoff_has_jitter_and_honours_retry_after(tmp_path):
    w, q, jid, _f, clock, _clip, _t = setup(tmp_path, [http_error(503, "backendError")])
    w.jitter = lambda: 1.0  # the most jitter: +20 %
    assert w.process_one() == "retry"
    assert q.get(jid).next_attempt_at == clock.t + 72

    err = HttpError(httplib2.Response({"status": 429, "retry-after": "900"}),
                    json.dumps({"error": {"errors": [{"reason": "rateLimitExceeded"}]}})
                    .encode())
    w2, q2, jid2, _f2, clock2, _c2, _t2 = setup(tmp_path, [err])
    w2.jitter = lambda: 0.0
    assert w2.process_one() == "retry"
    assert q2.get(jid2).next_attempt_at == clock2.t + 900


# ------------------------------------------------------- shortlark.in upload limit (1.8)
class SignedInYT(FakeYT):
    """A client that can give shortlark.in a token, like the real one."""

    def access_token(self) -> str:
        return "ya29.token"


def with_check(tmp_path, monkeypatch, answer, script):
    from stream_clipper import shortlark_service

    asked = []

    def check(token):
        asked.append(token)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(shortlark_service, "upload_check", check)
    w, q, jid, _fake, clock, _clip, _token = setup(tmp_path, [])
    fake = SignedInYT(script)
    w.client_factory = lambda: fake
    return w, q, jid, fake, clock, asked


def test_shortlark_limit_pauses_uploads_until_its_time_without_uploading(tmp_path, monkeypatch):
    w, q, jid, fake, clock, asked = with_check(
        tmp_path, monkeypatch, ("This channel has made its 5 uploads for today.", 3600.0), [])
    assert w.process_one() == "retry"
    assert asked == ["ya29.token"] and fake.calls == []
    job = q.get(jid)
    assert job.status == PENDING and job.attempts == 0
    assert job.next_attempt_at == clock.t + 3600
    assert float(q.get_state(KEY_LIMIT_UNTIL)) == clock.t + 3600
    assert q.get_state(KEY_LIMIT_REASON) == SHORTLARK_LIMIT
    assert w.process_one() == "paused"
    assert "Shortlark" in limit_reason_text(SHORTLARK_LIMIT)


def test_upload_goes_ahead_when_shortlark_allows_or_fails(tmp_path, monkeypatch):
    w, _q, _jid, fake, _clock, asked = with_check(
        tmp_path, monkeypatch, None, [UploadResult("vid1", "private")])
    assert w.process_one() == "done" and asked == ["ya29.token"]
    assert len(fake.calls) == 1

    (tmp_path / "b").mkdir()
    w2, q2, jid2, _fake2, _c2, _a2 = with_check(
        tmp_path / "b", monkeypatch, RuntimeError("boom"), [UploadResult("vid2", "private")])
    assert w2.process_one() == "done"
    assert q2.get(jid2).status == DONE
