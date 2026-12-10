"""Shortlark 1.6 uses the same app folder and upgrades queue.sqlite3 (new columns, clips
held for approval as 'review', 'discarded'). 1.4 must still open it, never upload a held
or discarded clip by itself, and leave the database as 1.6 expects it."""

from __future__ import annotations

import sqlite3

from stream_clipper import paths
from stream_clipper.queue_db import DISCARDED, PENDING, REVIEW, UploadQueue
from test_desktop_api import NOW, fake_youtube, make_api, wait_for_task

NEW_COLUMNS = (("publish_at", "TEXT"), ("draft_status", "TEXT NOT NULL DEFAULT 'none'"),
               ("draft_error", "TEXT"), ("approved_at", "REAL"))


def upgrade_like_16() -> dict[str, int]:
    """Make the queue the way Shortlark 1.6 leaves it."""
    q = UploadQueue(paths.queue_db())
    ids = {"held": q.add("held.mp4", "Held by 1.6"), "gone": q.add("gone.mp4", "Discarded"),
           "waiting": q.add("waiting.mp4", "Approved, waiting")}
    q.close()
    db = sqlite3.connect(paths.queue_db())
    for name, ddl in NEW_COLUMNS:
        db.execute(f"ALTER TABLE uploads ADD COLUMN {name} {ddl}")
    db.execute("UPDATE uploads SET status=?, publish_at='2026-12-20T04:30:00Z' WHERE id=?",
               (REVIEW, ids["held"]))
    db.execute("UPDATE uploads SET status=? WHERE id=?", (DISCARDED, ids["gone"]))
    db.execute("PRAGMA user_version=1")
    db.commit()
    db.close()
    return ids


def test_a_queue_upgraded_by_16_opens_and_lists_every_clip():
    ids = upgrade_like_16()
    q = UploadQueue(paths.queue_db())
    try:
        assert {j.id: j.status for j in q.list()} == {
            ids["held"]: REVIEW, ids["gone"]: DISCARDED, ids["waiting"]: PENDING}
        assert q.get(ids["held"]).title == "Held by 1.6"
        assert len(q.recent(8)) == 3
        counts = q.counts()
        assert (counts[REVIEW], counts[DISCARDED], counts[PENDING]) == (1, 1, 1)
    finally:
        q.close()


def test_held_and_discarded_clips_are_never_uploaded_by_themselves():
    ids = upgrade_like_16()
    q = UploadQueue(paths.queue_db())
    try:
        assert q.claim_next(now=NOW).id == ids["waiting"]
        assert q.claim_next(now=NOW) is None
        q.recover()
        assert q.upload_now(None, NOW) == 1                 # "all" leaves held clips alone
        assert q.get(ids["held"]).status == REVIEW
        assert q.upload_now(ids["gone"], NOW) == 0          # discarded: never
        assert q.upload_now(ids["held"], NOW) == 1          # the user said OK for this one
        assert q.get(ids["held"]).status == PENDING
    finally:
        q.close()


def test_opening_in_14_keeps_the_database_as_16_left_it():
    upgrade_like_16()
    UploadQueue(paths.queue_db()).close()
    db = sqlite3.connect(paths.queue_db())
    try:
        columns = {row[1] for row in db.execute("PRAGMA table_info(uploads)")}
        assert {name for name, _ in NEW_COLUMNS} <= columns
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        db.close()


def test_dashboard_shows_held_and_discarded_clips():
    ids = upgrade_like_16()
    items = {i["job_id"]: i for i in make_api().clips()["items"]}
    held, gone = items[ids["held"]], items[ids["gone"]]
    assert held["step"].startswith("Waiting for your OK (from Shortlark 1.6)")
    assert held["level"] == "warn" and held["can_upload"] is True
    assert gone["step"].startswith("Discarded") and gone["can_upload"] is False


def test_upload_all_includes_clips_held_by_16_but_never_discarded_ones():
    ids = upgrade_like_16()
    q = UploadQueue(paths.queue_db())
    try:
        assert q.upload_now(None, NOW, include_held=True) == 2
        assert q.get(ids["held"]).status == PENDING
        assert q.get(ids["waiting"]).status == PENDING
        assert q.get(ids["gone"]).status == DISCARDED
    finally:
        q.close()


def test_dashboard_upload_all_uploads_held_clips_too(monkeypatch):
    from stream_clipper.queue_db import DONE
    from stream_clipper.youtube import UploadResult

    ids = upgrade_like_16()
    for name in ("held.mp4", "waiting.mp4"):
        paths.queue_db().parent.joinpath(name).write_bytes(b"x")
    db = sqlite3.connect(paths.queue_db())
    for key in ("held", "waiting"):
        db.execute("UPDATE uploads SET clip_path=? WHERE id=?",
                   (str(paths.queue_db().parent / f"{key}.mp4"), ids[key]))
    db.commit()
    db.close()
    fake = fake_youtube(monkeypatch, [UploadResult("v1", "unlisted"),
                                      UploadResult("v2", "unlisted")])
    api = make_api()
    assert api.clips()["to_upload"] == 2                 # held + waiting, not discarded
    assert api.upload_all()["ok"] is True
    wait_for_task(api, "upload")
    q = UploadQueue(paths.queue_db())
    try:
        assert q.get(ids["held"]).status == DONE and q.get(ids["waiting"]).status == DONE
        assert q.get(ids["gone"]).status == DISCARDED
    finally:
        q.close()
    assert len(fake.calls) == 2
    assert api.clips()["to_upload"] == 0
