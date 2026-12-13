"""Hand controls in the window: every Short, the upload queue and pausing uploads."""

from __future__ import annotations

from tests.test_desktop_api import make_api

from stream_clipper import paths
from stream_clipper.queue_db import (
    DISCARDED,
    KEY_USER_PAUSED,
    PENDING,
    REVIEW,
    UploadQueue,
)
from stream_clipper.queue_db import (
    DONE as UP_DONE,
)
from stream_clipper.queue_db import (
    FAILED as UP_FAILED,
)


def test_history_filters_searches_and_offers_the_right_controls(tmp_path):
    with UploadQueue(paths.queue_db()) as q:
        a = q.add(tmp_path / "a.mp4", "Ace round")
        b = q.add(tmp_path / "b.mp4", "Clutch 1v3", status=PENDING)
        c = q.add(tmp_path / "c.mp4", "50% luck_shot", status=UP_FAILED)
        d = q.add(tmp_path / "d.mp4", "Old one", status=UP_DONE)
    api = make_api()
    every = api.history()
    assert [i["job_id"] for i in every["items"]] == [d, c, b, a]
    assert every["counts"]["failed"] == 1
    assert [i["job_id"] for i in api.history("review")["items"]] == [a]
    assert [i["job_id"] for i in api.history("", "clutch")["items"]] == [b]
    assert [i["job_id"] for i in api.history("", "50%")["items"]] == [c]     # % is literal
    assert [i["job_id"] for i in api.history("", "luck_")["items"]] == [c]  # so is _
    failed = api.history("failed")["items"][0]["can"]
    assert failed["remove"] and failed["back_to_review"] and failed["upload_now"]
    done = api.history("done")["items"][0]["can"]
    assert not any(done[k] for k in ("remove", "back_to_review", "upload_now"))
    assert api.history("nonsense")["items"]                                 # all, not an error


def test_approved_or_failed_clips_can_go_back_to_review(tmp_path):
    with UploadQueue(paths.queue_db()) as q:
        pending = q.add(tmp_path / "a.mp4", "a", status=PENDING)
        failed = q.add(tmp_path / "b.mp4", "b", status=UP_FAILED)
        done = q.add(tmp_path / "c.mp4", "c", status=UP_DONE)
    api = make_api()
    assert api.clip_action(pending, "back_to_review")["ok"]
    assert api.clip_action(failed, "back_to_review")["ok"]
    assert not api.clip_action(done, "back_to_review")["ok"]       # uploaded stays uploaded
    with UploadQueue(paths.queue_db()) as q:
        assert [q.get(i).status for i in (pending, failed, done)] == [REVIEW, REVIEW, UP_DONE]


def test_only_failed_clips_can_be_removed(tmp_path):
    with UploadQueue(paths.queue_db()) as q:
        failed = q.add(tmp_path / "a.mp4", "a", status=UP_FAILED)
        pending = q.add(tmp_path / "b.mp4", "b", status=PENDING)
    api = make_api()
    assert api.clip_action(failed, "remove")["ok"]
    assert not api.clip_action(pending, "remove")["ok"]
    assert not api.clip_action(failed, "explode")["ok"]
    with UploadQueue(paths.queue_db()) as q:
        assert (q.get(failed).status, q.get(pending).status) == (DISCARDED, PENDING)


def test_a_discarded_clip_can_come_back_to_review_while_its_file_is_there(tmp_path):
    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"x")
    with UploadQueue(paths.queue_db()) as q:
        kept = q.add(clip, "a", status=DISCARDED)
        gone = q.add(tmp_path / "gone.mp4", "b", status=DISCARDED)
    api = make_api()
    can = {i["job_id"]: i["can"] for i in api.history("discarded")["items"]}
    assert can[kept]["back_to_review"] and not can[gone]["back_to_review"]
    assert api.clip_action(kept, "back_to_review")["ok"]
    with UploadQueue(paths.queue_db()) as q:
        assert q.get(kept).status == REVIEW


def test_delete_forgets_any_clip_but_one_uploading_and_deletes_the_file_only_when_asked(
        tmp_path):
    from stream_clipper.queue_db import UPLOADING

    files = [tmp_path / f"{n}.mp4" for n in "abc"]
    for f in files:
        f.write_bytes(b"x")
    with UploadQueue(paths.queue_db()) as q:
        done = q.add(files[0], "a", status=UP_DONE)
        review = q.add(files[1], "b", status=REVIEW)
        busy = q.add(files[2], "c", status=UPLOADING)
    api = make_api()
    can = {i["job_id"]: i["can"]["delete"] for i in api.history()["items"]}
    assert can == {done: True, review: True, busy: False}
    r = api.clip_action(done, "delete")
    assert r["ok"] and files[0].is_file()                       # file kept unless asked
    assert api.clip_action(review, "delete", True)["ok"] and not files[1].exists()
    assert not api.clip_action(busy, "delete", True)["ok"] and files[2].is_file()
    with UploadQueue(paths.queue_db()) as q:
        assert (q.get(done), q.get(review), q.get(busy).status) == (None, None, UPLOADING)


def test_delete_never_removes_a_file_that_is_not_a_made_short(tmp_path):
    replay = tmp_path / "replay.mkv"
    replay.write_bytes(b"x")
    with UploadQueue(paths.queue_db()) as q:
        job = q.add(replay, "a", status=REVIEW)
    assert make_api().clip_action(job, "delete", True)["ok"]
    assert replay.is_file()


def test_pausing_uploads_by_hand_stops_the_uploader_and_shows_why(tmp_path):
    from stream_clipper.config import YouTubeConfig
    from stream_clipper.notify import Notifier
    from stream_clipper.uploader import UploadWorker

    api = make_api()
    with UploadQueue(paths.queue_db()) as q:
        q.add(tmp_path / "a.mp4", "a", status=PENDING)
    api.pause_uploads(True)
    with UploadQueue(paths.queue_db()) as q:
        assert q.get_state(KEY_USER_PAUSED) == "1"
        worker = UploadWorker(q, lambda: None, YouTubeConfig(), Notifier(False))
        assert worker.process_one() == "paused"
    status = api.status()
    assert status["uploads"]["paused_by_you"] and status["uploads"]["text"] == "Paused by you"
    assert any(n.get("action") == "unpause_uploads" for n in api.clips()["now"])
    api.pause_uploads(False)
    assert not api.status()["uploads"]["paused_by_you"]


def test_upload_now_while_paused_by_hand_says_so(tmp_path):
    with UploadQueue(paths.queue_db()) as q:
        job = q.add(tmp_path / "a.mp4", "a", status=PENDING)
    api = make_api()
    api.pause_uploads(True)
    r = api.clip_action(job, "upload_now")
    assert not r["ok"] and "Resume uploads" in r["message"]
