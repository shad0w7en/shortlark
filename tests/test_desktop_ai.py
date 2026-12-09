"""AI Shorts in the window: settings, the edits being made, and AI items in Review."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime

from stream_clipper import paths
from stream_clipper.ai_jobs import DONE, HELD, AiJobs
from stream_clipper.ai_pipeline import KEY_AI_GATED, KEY_AI_WORKING
from stream_clipper.config import load_config
from stream_clipper.desktop_api import DesktopApi
from stream_clipper.queue_db import DISCARDED, REVIEW, UploadQueue

NOW = datetime(2026, 12, 6, 8, 0, tzinfo=UTC).timestamp()


def make_api() -> DesktopApi:
    return DesktopApi(clock=lambda: NOW, opener=print, file_opener=print)


def _tables() -> set[str]:
    db = paths.queue_db()
    if not db.is_file():
        return set()
    con = sqlite3.connect(str(db))
    try:
        return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        con.close()


def test_ai_shorts_settings_round_trip():
    api = make_api()
    result = api.save_settings({"ai_shorts_enabled": True, "ai_process_when": "live",
                                "ai_caption_style": "boxed", "ai_zooms": False,
                                "ai_hook": "false", "ai_mic_track": "2",
                                "ai_game_track": "3", "ai_language": "en"})
    assert result["ok"], result
    a = load_config().ai_shorts
    assert (a.enabled, a.process_when, a.caption_style, a.zooms, a.hook) == \
        (True, "live", "boxed", False, False)
    assert (a.mic_track, a.game_track, a.language, a.captions) == (2, 3, "en", True)
    form = api.settings()["form"]
    assert form["ai_shorts_enabled"] is True and form["ai_caption_style"] == "boxed"
    assert api.save_settings({"ai_shorts_enabled": False})["ok"]
    assert load_config().ai_shorts.enabled is False


def test_bad_ai_shorts_values_are_refused_in_plain_words():
    api = make_api()
    r = api.save_settings({"ai_caption_style": "neon"})
    assert not r["ok"] and "caption_style" in r["message"]
    r = api.save_settings({"ai_mic_track": "two"})
    assert not r["ok"] and "track" in r["message"]


def test_review_with_the_feature_never_used_writes_nothing():
    assert make_api().review()["ai_shorts"] == []
    assert "ai_jobs" not in _tables()


def _jobs(tmp_path, n=4):
    jobs = AiJobs(paths.queue_db())
    ids = []
    for i in range(n):
        replay = tmp_path / f"Replay {i}.mkv"
        replay.write_bytes(b"x")
        ids.append(jobs.add(replay, None, "Valorant", NOW - 600 + i))
    return jobs, ids


def _in_review(tmp_path, jobs, job_id, plan=None):
    clip = tmp_path / f"Short {job_id}.mp4"
    clip.write_bytes(b"mp4")
    plan = plan or {"segments": [[0, 20.4]], "title": "Clutch", "description": "d",
                    "hook": "Ye dekho", "used_ai": True, "zooms": [[1, 2], [5, 6]]}
    jobs.update(job_id, step="rendered", status=DONE, output_path=str(clip),
                transcript=json.dumps({"words": [], "language": "hi"}),
                plan=json.dumps(plan))
    with UploadQueue(paths.queue_db()) as q:
        return q.add(clip, "Clutch", "d #shorts", ["valorant"], ai_job_id=job_id)


def test_ai_items_in_review_carry_the_marker_and_what_was_done(tmp_path):
    jobs, (first, second, *_rest) = _jobs(tmp_path)
    _in_review(tmp_path, jobs, first)
    _in_review(tmp_path, jobs, second, {"segments": [[0, 30]], "title": "Valorant | 06 Dec",
                                        "description": "d", "used_ai": False})
    jobs.close()
    with UploadQueue(paths.queue_db()) as q:
        q.add(tmp_path / "plain.mp4", "Plain clip")
    items = {i["title"] if not i["ai_edit"] else i["ai_job_id"]: i
             for i in make_api().review()["items"]}
    assert items[first]["ai_note"] == "Edited to 20 s · captions · hook · 2 zooms"
    assert items[second]["ai_note"].startswith("No speech found")
    assert items["Plain clip"]["ai_edit"] is False and items["Plain clip"]["ai_note"] == ""
    assert all(i["suggested_publish_at"] for i in items.values())


def test_edits_being_made_show_plain_words_and_retry(tmp_path):
    jobs, (waiting, editing, held, done) = _jobs(tmp_path)
    jobs.update(held, step="transcribed", status=HELD,
                last_error="Shortlark couldn't do the AI edit: bad reply (gave up after 5 "
                           "attempts)")
    _in_review(tmp_path, jobs, done)
    jobs.close()
    with UploadQueue(paths.queue_db()) as q:
        q.set_state(KEY_AI_WORKING, json.dumps({"job": editing, "step": "render",
                                                "name": "Replay 1.mkv", "since": NOW}))
        q.set_state(KEY_AI_GATED, "1")
    api = make_api()
    api._engine = object()                       # the clipper is on
    rows = {r["id"]: r for r in api.review()["ai_shorts"]}
    assert set(rows) == {waiting, editing, held}            # the one in Review is not here
    assert rows[waiting]["text"] == "Waiting for the stream to end"
    assert rows[editing]["text"] == "Editing… Making the video"
    assert rows[editing]["level"] == "busy"
    assert rows[held]["can_retry"] and "gave up" in rows[held]["text"]
    assert make_api().review()["ai_shorts"][0]["text"].startswith("Waiting: it is edited")
    assert api.ai_retry(held)["ok"] and not api.ai_retry(held)["ok"]


def test_make_the_edit_again_discards_the_item_and_resets_the_job(tmp_path):
    jobs, (job_id, *_rest) = _jobs(tmp_path)
    item = _in_review(tmp_path, jobs, job_id)
    jobs.close()
    r = make_api().remake(item)
    assert r["ok"] and "comes back to Review" in r["message"]
    with UploadQueue(paths.queue_db()) as q:
        assert q.get(item).status == DISCARDED
    jobs = AiJobs(paths.queue_db())
    job = jobs.get(job_id)
    assert (job["step"], job["status"], job["plan"]) == ("transcribed", "waiting", None)
    assert jobs.events(job_id)[-1]["event"] == "remake"
    jobs.close()
    assert not make_api().remake(item)["ok"]                  # not in Review any more


def test_make_the_edit_again_needs_the_replay_and_an_ai_item(tmp_path):
    jobs, (job_id, *_rest) = _jobs(tmp_path)
    item = _in_review(tmp_path, jobs, job_id)
    jobs.close()
    (tmp_path / "Replay 0.mkv").unlink()
    r = make_api().remake(item)
    assert not r["ok"] and "replay" in r["message"]
    with UploadQueue(paths.queue_db()) as q:
        assert q.get(item).status == REVIEW                     # left as it was
        plain = q.add(tmp_path / "plain.mp4", "Plain")
    assert not make_api().remake(plain)["ok"]


def test_delete_my_data_forgets_finished_ai_edits(tmp_path):
    from stream_clipper import app_actions
    from stream_clipper.config import Config

    jobs, (job_id, working, *_rest) = _jobs(tmp_path)
    _in_review(tmp_path, jobs, job_id)
    jobs.update(working, video_id="old-test-build", publish_at="2026-12-07T10:00:00Z")
    jobs.close()
    text = app_actions.delete_my_data(Config())               # not signed in
    assert "Forgot 1 finished AI Shorts edit" in text
    jobs = AiJobs(paths.queue_db())
    assert jobs.get(job_id) is None
    assert jobs.get(working)["video_id"] is None and jobs.get(working)["publish_at"] is None
    jobs.close()


def test_finished_jobs_are_forgotten_after_30_days(tmp_path):
    jobs, (old, recent, waiting, _x) = _jobs(tmp_path)
    jobs.update(old, NOW - 31 * 86400, status=DONE)
    jobs.update(recent, NOW - 5 * 86400, status=DONE)
    assert jobs.purge_old(NOW) == 1
    assert jobs.get(old) is None and jobs.get(recent) and jobs.get(waiting)
    assert jobs.events(old) == []
    jobs.close()
