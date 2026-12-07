from __future__ import annotations

from stream_clipper import paths
from stream_clipper.queue_db import DONE, FAILED, PENDING, UPLOADING, UploadQueue


def q() -> UploadQueue:
    return UploadQueue(paths.queue_db())


def test_add_claim_done():
    qu = q()
    jid = qu.add("C:/clips/a.mp4", "Title", "Desc", ["x"], "private")
    job = qu.claim_next(now=100)
    assert job.id == jid and job.status == UPLOADING and job.tags == ["x"]
    assert qu.claim_next(now=100) is None  # already taken
    qu.mark_done(jid, "abc123", "private")
    assert qu.get(jid).status == DONE and qu.get(jid).video_id == "abc123"


def test_survives_restart_and_recovers_inflight():
    qu = q()
    jid = qu.add("a.mp4", "T")
    qu.claim_next(now=0)
    qu.close()  # simulated crash while uploading
    qu2 = q()
    assert qu2.get(jid).status == UPLOADING
    assert qu2.recover() == 1
    assert qu2.get(jid).status == PENDING


def test_retry_schedule_respected():
    qu = q()
    jid = qu.add("a.mp4", "T")
    qu.claim_next(now=0)
    qu.mark_retry(jid, when=500, error="boom", kind="TRANSIENT")
    assert qu.claim_next(now=499) is None
    assert qu.next_due_at() == 500
    job = qu.claim_next(now=500)
    assert job.attempts == 1 and job.last_error == "boom"


def test_limit_retry_does_not_count_attempt():
    qu = q()
    jid = qu.add("a.mp4", "T")
    qu.claim_next(now=0)
    qu.mark_retry(jid, when=0, error="limit", kind="LIMIT", count_attempt=False)
    assert qu.get(jid).attempts == 0


def test_retry_failed_and_clear():
    qu = q()
    a = qu.add("a.mp4", "A")
    b = qu.add("b.mp4", "B")
    qu.claim_next(now=0)
    qu.mark_failed(a, "bad title", "PERMANENT")
    assert qu.counts()[FAILED] == 1
    assert qu.retry() == 1
    assert qu.get(a).status == PENDING and qu.get(a).attempts == 0
    qu.mark_done(b, "vid")
    assert qu.retry(b) == 0  # done jobs are not re-uploaded
    assert qu.clear("done") == 1
    assert [j.id for j in qu.list()] == [a]
    assert qu.clear("all") == 1


def test_state_keys():
    qu = q()
    qu.set_state("k", "v")
    assert qu.get_state("k") == "v"
    qu.set_state("k", None)
    assert qu.get_state("k") is None


def test_two_apps_never_claim_the_same_clip():
    """The tray app and the window share one database. If the other one takes the clip
    between this one looking and marking, this one must not upload it too."""
    mine, other = q(), q()
    jid = mine.add("a.mp4", "T")
    real = mine._db

    class OtherAppWinsTheRace:
        def __getattr__(self, name):
            return getattr(real, name)

        def execute(self, sql, params=()):
            cur = real.execute(sql, params)
            if sql.startswith("SELECT * FROM uploads WHERE status="):
                rows = cur.fetchall()
                other.claim_next(now=0)          # the other app marks it first
                return iter_rows(rows)
            return cur

    class iter_rows(list):
        def fetchone(self):
            return self[0] if self else None

    mine._db = OtherAppWinsTheRace()
    assert mine.claim_next(now=0) is None
    mine._db = real
    assert mine.get(jid).status == UPLOADING


def test_retrying_one_clip_leaves_an_upload_in_progress_alone():
    qu = q()
    jid = qu.add("a.mp4", "T")
    qu.claim_next(now=0)                      # uploading right now
    assert qu.retry(jid) == 0
    assert qu.get(jid).status == UPLOADING
