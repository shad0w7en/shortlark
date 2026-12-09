from __future__ import annotations

from stream_clipper import paths
from stream_clipper.queue_db import DONE, FAILED, PENDING, UPLOADING, UploadQueue


def q() -> UploadQueue:
    return UploadQueue(paths.queue_db())


def test_add_claim_done():
    qu = q()
    jid = qu.add("C:/clips/a.mp4", "Title", "Desc", ["x"], "private", status="pending")
    job = qu.claim_next(now=100)
    assert job.id == jid and job.status == UPLOADING and job.tags == ["x"]
    assert qu.claim_next(now=100) is None  # already taken
    qu.mark_done(jid, "abc123", "private")
    assert qu.get(jid).status == DONE and qu.get(jid).video_id == "abc123"


def test_survives_restart_and_recovers_inflight():
    qu = q()
    jid = qu.add("a.mp4", "T", status="pending")
    qu.claim_next(now=0)
    qu.close()  # simulated crash while uploading
    qu2 = q()
    assert qu2.get(jid).status == UPLOADING
    assert qu2.recover() == 1
    assert qu2.get(jid).status == PENDING


def test_retry_schedule_respected():
    qu = q()
    jid = qu.add("a.mp4", "T", status="pending")
    qu.claim_next(now=0)
    qu.mark_retry(jid, when=500, error="boom", kind="TRANSIENT")
    assert qu.claim_next(now=499) is None
    assert qu.next_due_at() == 500
    job = qu.claim_next(now=500)
    assert job.attempts == 1 and job.last_error == "boom"


def test_limit_retry_does_not_count_attempt():
    qu = q()
    jid = qu.add("a.mp4", "T", status="pending")
    qu.claim_next(now=0)
    qu.mark_retry(jid, when=0, error="limit", kind="LIMIT", count_attempt=False)
    assert qu.get(jid).attempts == 0


def test_retry_failed_and_clear():
    qu = q()
    a = qu.add("a.mp4", "A", status="pending")
    b = qu.add("b.mp4", "B", status="pending")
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
    jid = mine.add("a.mp4", "T", status="pending")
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
    jid = qu.add("a.mp4", "T", status="pending")
    qu.claim_next(now=0)                      # uploading right now
    assert qu.retry(jid) == 0
    assert qu.get(jid).status == UPLOADING


def test_upload_now_makes_waiting_and_failed_clips_due_but_leaves_the_rest_alone():
    qu = q()
    waiting = qu.add("a.mp4", "A", status="pending")
    qu.claim_next(now=0)
    qu.mark_retry(waiting, when=9_999, error="backendError", kind="TRANSIENT")
    failed = qu.add("b.mp4", "B", status="pending")
    qu.claim_next(now=0)
    qu.mark_failed(failed, "gave up", "TRANSIENT (gave up)")
    uploading = qu.add("c.mp4", "C", status="pending")
    qu.claim_next(now=0)
    done = qu.add("d.mp4", "D", status="pending")
    qu.claim_next(now=0)
    qu.mark_done(done, "vid")

    assert qu.upload_now(uploading, now=100) == 0
    assert qu.upload_now(done, now=100) == 0
    assert qu.upload_now(failed, now=100) == 1
    assert qu.get(failed).status == PENDING and qu.get(failed).attempts == 0
    assert qu.get(waiting).next_attempt_at == 9_999         # only the one asked for

    assert qu.upload_now(None, now=100) == 2                # both waiting clips
    assert qu.get(waiting).next_attempt_at == 100 and qu.get(waiting).attempts == 1
    assert qu.get(uploading).status == UPLOADING and qu.get(done).status == DONE


# ---------------------------------------------------------------- review (1.6)
def test_a_new_clip_waits_for_review_and_is_never_uploaded_before_approval():
    from stream_clipper.queue_db import REVIEW

    qu = q()
    jid = qu.add("a.mp4", "Template", "d", ["x"], "unlisted")
    assert qu.get(jid).status == REVIEW
    assert qu.claim_next(now=10**12) is None
    assert qu.upload_now(None, now=0) == 0 and qu.retry(jid) == 0


def test_approval_sets_exactly_the_approved_values_once():
    from stream_clipper.queue_db import PENDING

    qu = q()
    jid = qu.add("a.mp4", "Template", "old", ["x"], "unlisted")
    assert qu.approve(jid, "Mine", "New #a", ["y"], "private", "2026-12-24T13:00:00Z", 5.0)
    job = qu.claim_next(now=10)
    assert (job.id, job.title, job.description, job.tags, job.privacy, job.publish_at) == (
        jid, "Mine", "New #a", ["y"], "private", "2026-12-24T13:00:00Z")
    assert qu.get(jid).approved_at == 5.0
    assert not qu.approve(jid, "Again", "", [], "public", None)     # not in review any more
    assert qu.get(jid).status != PENDING or qu.get(jid).title == "Mine"


def test_discard_and_drafts_only_change_clips_in_review():
    from stream_clipper.queue_db import DISCARDED, DRAFT_READY, DRAFT_WAITING

    qu = q()
    a = qu.add("a.mp4", "A", draft_status=DRAFT_WAITING)
    b = qu.add("b.mp4", "B")
    assert [j.id for j in qu.drafts_waiting()] == [a]
    assert qu.set_draft(a, DRAFT_READY, None, "AI title", "AI text")
    assert qu.get(a).title == "AI title" and qu.drafts_waiting() == []
    qu.approve(b, "B", "", [], "unlisted", None)
    assert not qu.set_draft(b, DRAFT_READY, None, "Changed", "x")    # approved: untouched
    assert qu.get(b).title == "B"
    assert qu.discard(a) and qu.get(a).status == DISCARDED
    assert not qu.discard(b)


def test_clips_queued_by_an_older_version_go_to_review(tmp_path):
    import sqlite3

    from stream_clipper.queue_db import DONE, REVIEW, SCHEMA

    path = tmp_path / "old.sqlite3"
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    for status in ("pending", "uploading", "done"):
        db.execute("INSERT INTO uploads (clip_path, title, status, created_at, updated_at) "
                   "VALUES ('a.mp4', 't', ?, 0, 0)", (status,))
    db.commit()
    db.close()

    qu = UploadQueue(path)
    assert [j.status for j in qu.list()] == [REVIEW, REVIEW, DONE]
    assert qu.list()[0].draft_status == "none" and qu.list()[0].publish_at is None
    qu.close()
    qu = UploadQueue(path)            # migrates once only
    jid = qu.add("b.mp4", "t", status="pending")
    qu.close()
    assert UploadQueue(path).get(jid).status == "pending"


def test_old_finished_clips_are_forgotten_and_youtube_data_can_be_deleted():
    import time

    qu = q()
    old = qu.add("a.mp4", "Old", status="pending")
    qu.mark_done(old, "vidOld")
    keep = qu.add("b.mp4", "Waiting")
    assert qu.purge_old(now=time.time() + 29 * 86400) == 0
    assert qu.purge_old(now=time.time() + 31 * 86400) == 1
    assert qu.get(old) is None and qu.get(keep) is not None

    done = qu.add("c.mp4", "Done", status="pending")
    qu.mark_done(done, "vidC", "unlisted")
    failed = qu.add("d.mp4", "Failed", status="pending")
    qu.mark_failed(failed, "x", "PERMANENT")
    assert qu.forget_youtube_data() == 1
    assert qu.get(done) is None and qu.get(keep) is not None
    assert qu.get(failed).video_id is None
    assert qu.publish_times() == []
