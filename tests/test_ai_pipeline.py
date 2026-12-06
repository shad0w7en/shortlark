"""AI Shorts worker end to end with a fake clock, transcriber, AI and YouTube."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from conftest import FakeObs, make_replay, needs_ffmpeg
from stream_clipper import ai_jobs, ai_pipeline
from stream_clipper.ai_jobs import AiJobs
from stream_clipper.config import Config
from stream_clipper.ffmpeg import find_ffprobe
from stream_clipper.notify import Notifier
from stream_clipper.obs import take_snapshot
from stream_clipper.publish_slots import AI_SHORTS, PublishSlots
from stream_clipper.queue_db import UploadQueue
from stream_clipper.shorts_errors import AIConfigError, SchedulerError
from stream_clipper.transcribe import Transcript, Word
from stream_clipper.uploader import KEY_LIMIT_UNTIL
from stream_clipper.youtube import LIMIT, PERMANENT, TRANSIENT, UploadResult, YouTubeError

IST = ZoneInfo("Asia/Kolkata")
START = datetime(2026, 12, 6, 14, 0, tzinfo=IST).timestamp()

AI_REPLY = {"keep": [{"start": 0.5, "end": 5.5}], "hook": "Ye dekho!",
            "title": "Crazy clutch", "description": "What a round.",
            "hashtags": ["#valorant", "#clutch", "#shorts"]}


class Clock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now


class FakeTranscriber:
    model_name = "fake"

    def __init__(self, words):
        self.words, self.calls = words, 0

    def transcribe(self, samples):
        self.calls += 1
        return Transcript(list(self.words), "hi", "cpu", "fake", 0.1)


class FakeAI:
    def __init__(self, replies):
        self.replies, self.calls, self.checked = list(replies), 0, 0

    def check_model(self):
        self.checked += 1

    def ask_json(self, system, user):
        self.calls += 1
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply


class FakeYT:
    def __init__(self):
        self.uploads, self.updates, self.sessions = [], [], {}
        self.fail_upload: Exception | None = None
        self.crash_after_session = False
        self.session_state = ("gone", None)
        self.channel = []
        self.update_error: Exception | None = None

    def upload(self, path, title, description, tags, privacy, session_uri=None,
               start_offset=0, on_session=None, **kw):
        if not session_uri and on_session:
            on_session("https://upload/session-1")
        if self.crash_after_session:
            self.crash_after_session = False
            raise ConnectionError("PC lost power")
        if self.fail_upload:
            raise self.fail_upload
        self.uploads.append(dict(path=path, title=title, description=description, tags=tags,
                                 privacy=privacy, session=session_uri, offset=start_offset))
        return UploadResult("vid1", "private", {"privacyStatus": "private",
                                                "license": "youtube"})

    def upload_status(self, uri, size):
        return self.session_state

    def uploaded_videos(self):
        return self.channel

    def set_publish_time(self, video_id, status, publish_at):
        if self.update_error:
            err, self.update_error = self.update_error, None
            raise err
        self.updates.append((video_id, status, publish_at))
        return {"status": {"privacyStatus": "private", "publishAt": publish_at.isoformat()}}


WORDS = [Word(1.0, 1.4, "bhai"), Word(1.5, 2.0, "dekho"), Word(4.0, 4.5, "clutch")]


@pytest.fixture
def rig(tmp_path, isolated):
    clock = Clock()
    cfg = Config()
    cfg.ai_shorts.enabled = True
    cfg.clip.preset = "ultrafast"
    cfg.general.notifications = False
    replays = tmp_path / "replays"
    replays.mkdir()
    queue = UploadQueue(isolated / "queue.sqlite3")
    jobs = AiJobs(isolated / "queue.sqlite3")
    yt, ai = FakeYT(), FakeAI([AI_REPLY])
    transcriber = FakeTranscriber(WORDS)
    busy = {"value": False}
    notifier = Notifier(False)
    ffmpeg = Path(shutil.which("ffmpeg") or "ffmpeg")

    def build(**kw):
        return ai_pipeline.AiShortsWorker(
            cfg, jobs, queue, isolated / "shorts-scheduler.sqlite3", ffmpeg,
            find_ffprobe(ffmpeg) or ffmpeg, tmp_path / "out",
            transcriber_factory=lambda live: transcriber, ai_factory=lambda: ai,
            youtube_factory=lambda: yt, paused=lambda: None, obs_busy=lambda: busy["value"],
            notifier=notifier, clock=clock, rng=lambda: 0.0, **kw)

    def add_replay(name="Replay 2026-12-06 13-59-00.mkv", seconds=6):
        path = make_replay(replays / name, seconds=seconds)
        snap = take_snapshot(lambda: FakeObs("Gameplay"), "Dslr")
        return jobs.add(path, snap, "Valorant", clock()), path

    rig = SimpleNamespace(clock=clock, cfg=cfg, jobs=jobs, queue=queue, yt=yt, ai=ai,
                          transcriber=transcriber, busy=busy, notifier=notifier, build=build,
                          add_replay=add_replay, home=isolated)
    yield rig
    jobs.close()
    queue.close()


def run_all(worker, clock, limit=20, step_seconds=0.0):
    results = []
    for _ in range(limit):
        due = worker.jobs.next_due_at()
        if due is not None and due > clock.now:
            clock.now = due
        r = worker.process_one()
        results.append(r)
        clock.now += step_seconds
        if r in ("idle", "gated"):
            break
    return results


@needs_ffmpeg
def test_happy_path_makes_one_private_scheduled_short(rig):
    job_id, replay = rig.add_replay()
    worker = rig.build()
    run_all(worker, rig.clock)
    job = rig.jobs.get(job_id)
    assert job["status"] == ai_jobs.DONE and job["step"] == "scheduled"
    assert len(rig.yt.uploads) == 1
    up = rig.yt.uploads[0]
    assert up["privacy"] == "private" and up["title"] == "Crazy clutch"
    assert "Scheduled with Shortlark" in up["description"]
    assert [t.lower() for t in up["tags"]].count("valorant") == 1
    (video_id, status, publish_at), = rig.yt.updates
    assert video_id == "vid1" and status["license"] == "youtube"
    assert publish_at >= datetime.fromtimestamp(START, IST) + timedelta(minutes=30)
    assert job["publish_at"] == publish_at.isoformat()
    with PublishSlots(rig.home / "shorts-scheduler.sqlite3") as slots:
        assert slots.get(AI_SHORTS, str(job_id))["state"] == "confirmed"
        assert slots.video_ids() == {"vid1"}
    assert replay.exists()                       # delete_source_after_clip is off
    out = Path(job["output_path"])
    assert out.is_file() and out.name == "Short 2026-12-06 13-59-00.mp4"
    assert rig.ai.checked == 1 and rig.transcriber.calls == 1
    steps = [e["event"] for e in rig.jobs.events(job_id)]
    assert steps[:5] == ["saved", "transcribed", "planned", "rendered", "upload_session"]
    assert steps[-1] == "scheduled"
    assert rig.notifier.sent[-1][:1] == ("Short scheduled", )


@needs_ffmpeg
def test_source_is_deleted_only_after_the_render(rig):
    rig.cfg.clip.delete_source_after_clip = True
    job_id, replay = rig.add_replay()
    worker = rig.build()
    worker.process_one()                 # transcribe
    worker.process_one()                 # plan
    assert replay.exists()
    worker.process_one()                 # render
    assert not replay.exists() and Path(rig.jobs.get(job_id)["output_path"]).is_file()


@needs_ffmpeg
def test_render_failure_keeps_the_source(rig, monkeypatch):
    rig.cfg.clip.delete_source_after_clip = True
    job_id, replay = rig.add_replay()
    worker = rig.build()
    worker.process_one()
    worker.process_one()
    monkeypatch.setattr(ai_pipeline.render, "render", lambda *a, **k: (_ for _ in ()).throw(
        ai_pipeline.FfmpegError("disk full")))
    assert worker.process_one() == "problem"
    assert replay.exists() and rig.jobs.get(job_id)["step"] == "planned"


@needs_ffmpeg
def test_waits_while_obs_streams_or_records(rig):
    job_id, _ = rig.add_replay()
    rig.busy["value"] = True
    worker = rig.build()
    assert worker.process_one() == "gated"
    assert rig.jobs.get(job_id)["step"] == "saved" and rig.transcriber.calls == 0
    rig.busy["value"] = False
    assert worker.process_one() == "progress"


@needs_ffmpeg
def test_live_mode_works_during_the_stream(rig):
    rig.cfg.ai_shorts.process_when = "live"
    rig.add_replay()
    rig.busy["value"] = True
    worker = rig.build()
    assert worker.process_one() == "progress"


@needs_ffmpeg
def test_crash_mid_upload_resumes_without_a_second_upload(rig):
    job_id, _ = rig.add_replay()
    worker = rig.build()
    for _ in range(3):
        worker.process_one()
    rig.yt.crash_after_session = True
    assert worker.process_one() == "problem"          # power lost after the session began
    job = rig.jobs.get(job_id)
    assert job["upload_session"] == "https://upload/session-1" and job["video_id"] is None
    # restart: a new worker; YouTube says the session finished
    rig.jobs.recover()
    rig.yt.session_state = ("done", {"id": "vid1", "status": {"privacyStatus": "private"}})
    run_all(rig.build(), rig.clock)
    assert rig.yt.uploads == []                       # never uploaded twice
    assert rig.jobs.get(job_id)["status"] == ai_jobs.DONE


@needs_ffmpeg
def test_partial_upload_continues_the_same_session(rig):
    _job_id, _ = rig.add_replay()
    worker = rig.build()
    for _ in range(3):
        worker.process_one()
    rig.yt.crash_after_session = True
    worker.process_one()
    rig.yt.session_state = ("partial", 4096)
    run_all(worker, rig.clock)
    assert [(u["session"], u["offset"]) for u in rig.yt.uploads] == [
        ("https://upload/session-1", 4096)]


@needs_ffmpeg
def test_unclear_upload_is_held_until_the_user_says_upload_again(rig):
    job_id, _ = rig.add_replay()
    worker = rig.build()
    for _ in range(3):
        worker.process_one()
    rig.yt.crash_after_session = True
    worker.process_one()
    rig.yt.session_state = ("gone", None)
    run_all(worker, rig.clock)
    job = rig.jobs.get(job_id)
    assert job["status"] == ai_jobs.HELD and job["error_kind"] == ai_jobs.UNCLEAR_UPLOAD
    assert rig.yt.uploads == [] and "YouTube Studio" in job["last_error"]
    assert rig.jobs.upload_again(job_id)
    run_all(worker, rig.clock)
    assert len(rig.yt.uploads) == 1 and rig.jobs.get(job_id)["status"] == ai_jobs.DONE


@needs_ffmpeg
def test_unclear_upload_found_on_the_channel_is_adopted(rig):
    job_id, _ = rig.add_replay()
    worker = rig.build()
    for _ in range(3):
        worker.process_one()
    rig.yt.crash_after_session = True
    worker.process_one()
    published = datetime.fromtimestamp(rig.clock.now, IST).isoformat()
    rig.yt.channel = [{"id": "vidX", "snippet": {"title": "Crazy clutch",
                                                 "publishedAt": published},
                       "status": {"privacyStatus": "private"}}]
    run_all(worker, rig.clock)
    assert rig.yt.uploads == [] and rig.jobs.get(job_id)["video_id"] == "vidX"


@needs_ffmpeg
def test_ai_unavailable_retries_with_backoff_then_holds(rig):
    rig.ai.replies = [SchedulerError("Could not reach Gemini API")]
    job_id, _ = rig.add_replay()
    worker = rig.build()
    worker.process_one()                          # transcribe
    times = []
    for _ in range(rig.cfg.ai_shorts.max_attempts):
        before = rig.clock.now
        worker.process_one()
        job = rig.jobs.get(job_id)
        if job["status"] == ai_jobs.WAITING:
            times.append(job["next_attempt_at"] - before)
            rig.clock.now = job["next_attempt_at"]
    assert times == [60, 120, 240, 480]           # doubling backoff (jitter fixed at 0)
    job = rig.jobs.get(job_id)
    assert job["status"] == ai_jobs.HELD and "gave up after 5 attempts" in job["last_error"]
    assert rig.notifier.sent[-1][0] == "Short needs you"
    assert rig.jobs.retry(job_id) and rig.jobs.get(job_id)["attempts"] == 0


@needs_ffmpeg
def test_bad_ai_key_holds_at_once(rig):
    rig.ai.replies = [AIConfigError("No AI key is set.")]
    job_id, _ = rig.add_replay()
    worker = rig.build()
    worker.process_one()
    worker.process_one()
    assert rig.jobs.get(job_id)["status"] == ai_jobs.HELD


@needs_ffmpeg
def test_no_speech_uses_the_template_title_without_ai(rig):
    rig.transcriber.words = []
    _job_id, _ = rig.add_replay()
    run_all(rig.build(), rig.clock)
    assert rig.ai.calls == 0
    assert rig.yt.uploads[0]["title"].startswith("Valorant | ") or \
        rig.yt.uploads[0]["title"].startswith("Gameplay | ")


@needs_ffmpeg
def test_quota_pauses_uploads_without_counting_an_attempt(rig):
    rig.yt.fail_upload = YouTubeError(LIMIT, "quotaExceeded", "The API project's daily "
                                      "quota is used up.")
    job_id, _ = rig.add_replay()
    worker = rig.build()
    for _ in range(4):
        worker.process_one()
    job = rig.jobs.get(job_id)
    assert job["status"] == ai_jobs.WAITING and job["attempts"] == 0
    assert float(rig.queue.get_state(KEY_LIMIT_UNTIL)) == job["next_attempt_at"]


@needs_ffmpeg
def test_project_upload_quota_pauses_until_midnight_whatever_youtube_wrote(rig):
    # Since 1.4.0 YouTube's "Video Uploads per day" reply becomes quotaExceeded with a
    # message that doesn't say "quota"; the reason code decides, not the words.
    from stream_clipper.uploader import KEY_LIMIT_REASON
    from stream_clipper.youtube import next_pacific_midnight

    rig.yt.fail_upload = YouTubeError(LIMIT, "quotaExceeded", "This Google project's uploads "
                                      "for today are used up.")
    rig.add_replay()
    worker = rig.build()
    for _ in range(4):
        worker.process_one()
    assert rig.queue.get_state(KEY_LIMIT_REASON) == "quotaExceeded"
    assert float(rig.queue.get_state(KEY_LIMIT_UNTIL)) == next_pacific_midnight(worker.clock())


@needs_ffmpeg
def test_channel_upload_limit_pauses_for_the_set_hours(rig):
    from stream_clipper.uploader import KEY_LIMIT_REASON

    rig.yt.fail_upload = YouTubeError(LIMIT, "uploadLimitExceeded", "Channel limit reached.")
    rig.add_replay()
    worker = rig.build()
    for _ in range(4):
        worker.process_one()
    assert rig.queue.get_state(KEY_LIMIT_REASON) == "uploadLimitExceeded"
    assert float(rig.queue.get_state(KEY_LIMIT_UNTIL)) == worker.clock() + 6 * 3600


@needs_ffmpeg
def test_paused_uploads_leave_the_short_waiting(rig):
    job_id, _ = rig.add_replay()
    worker = rig.build()
    worker.paused = lambda: "upload limit reached"
    for _ in range(3):
        worker.process_one()
    assert worker.process_one() == "paused"
    assert rig.jobs.get(job_id)["step"] == "rendered" and rig.yt.uploads == []


@needs_ffmpeg
def test_passed_publish_time_is_replaced_never_published_now(rig):
    job_id, _ = rig.add_replay()
    worker = rig.build()
    for _ in range(4):
        worker.process_one()                      # uploaded; slot booked for 14:30
    booked = rig.jobs.get(job_id)["publish_at"]
    rig.clock.now += 3 * 3600                     # PC asleep for three hours
    worker.process_one()
    (_, _, publish_at), = rig.yt.updates
    assert publish_at.isoformat() != booked
    assert publish_at >= datetime.fromtimestamp(rig.clock.now, IST) + timedelta(minutes=30)


@needs_ffmpeg
def test_invalid_publish_time_from_youtube_picks_a_new_one(rig):
    job_id, _ = rig.add_replay()
    worker = rig.build()
    rig.yt.update_error = YouTubeError(PERMANENT, "invalidPublishAt", "bad time")
    run_all(worker, rig.clock)
    assert rig.jobs.get(job_id)["status"] == ai_jobs.DONE and len(rig.yt.updates) == 1


@needs_ffmpeg
def test_youtube_refusal_holds_for_the_user(rig):
    rig.yt.fail_upload = YouTubeError(PERMANENT, "invalidTitle", "bad title")
    job_id, _ = rig.add_replay()
    run_all(rig.build(), rig.clock)
    assert rig.jobs.get(job_id)["status"] == ai_jobs.HELD


@needs_ffmpeg
def test_network_trouble_retries(rig):
    rig.yt.fail_upload = YouTubeError(TRANSIENT, "backendError", "try later")
    job_id, _ = rig.add_replay()
    worker = rig.build()
    for _ in range(4):
        worker.process_one()
    job = rig.jobs.get(job_id)
    assert job["status"] == ai_jobs.WAITING and job["attempts"] == 1
    rig.yt.fail_upload = None
    rig.yt.session_state = ("partial", 0)      # YouTube still has the session
    run_all(worker, rig.clock)
    assert rig.jobs.get(job_id)["status"] == ai_jobs.DONE
    assert [u["session"] for u in rig.yt.uploads] == ["https://upload/session-1"]


@needs_ffmpeg
def test_review_before_upload_waits_for_approval(rig):
    rig.cfg.ai_shorts.review_before_upload = True
    job_id, _ = rig.add_replay()
    worker = rig.build()
    run_all(worker, rig.clock)
    assert rig.jobs.get(job_id)["status"] == ai_jobs.REVIEW and rig.yt.uploads == []
    assert rig.jobs.approve(job_id)
    run_all(worker, rig.clock)
    assert len(rig.yt.uploads) == 1


@needs_ffmpeg
def test_dry_run_contacts_nothing_and_keeps_no_booking(rig):
    job_id, _ = rig.add_replay()
    worker = rig.build(dry_run=True)
    worker.youtube_factory = lambda: pytest.fail("no YouTube in a dry run")
    run_all(worker, rig.clock)
    job = rig.jobs.get(job_id)
    assert job["status"] == ai_jobs.DONE and job["publish_at"]
    with PublishSlots(rig.home / "shorts-scheduler.sqlite3") as slots:
        assert slots.get(AI_SHORTS, str(job_id)) is None


def test_missing_replay_fails_plainly(rig, tmp_path):
    job_id = rig.jobs.add(tmp_path / "Replay gone.mkv", None, "", rig.clock())
    worker = rig.build()
    assert worker.process_one() == "problem"
    job = rig.jobs.get(job_id)
    assert job["status"] == ai_jobs.FAILED and "gone" in job["last_error"]


def test_same_replay_is_saved_once(rig, tmp_path):
    assert rig.jobs.add(tmp_path / "Replay 1.mkv", None, "", rig.clock()) is not None
    assert rig.jobs.add(tmp_path / "Replay 1.mkv", None, "", rig.clock()) is None


def test_snapshot_survives_a_restart(rig, tmp_path):
    snap = take_snapshot(lambda: FakeObs("Gameplay"), "Dslr")
    job_id = rig.jobs.add(tmp_path / "Replay 2.mkv", snap, "Valorant", rig.clock())
    back = ai_jobs.snapshot_from_json(rig.jobs.get(job_id)["snapshot"])
    assert back == snap and back.facecam.w == snap.facecam.w


def test_working_jobs_are_recovered(rig, tmp_path):
    job_id = rig.jobs.add(tmp_path / "Replay 3.mkv", None, "", rig.clock())
    rig.jobs.claim_next(rig.clock())
    assert rig.jobs.get(job_id)["status"] == ai_jobs.WORKING
    assert rig.jobs.recover() == 1 and rig.jobs.get(job_id)["status"] == ai_jobs.WAITING


def test_unknown_fields_cannot_be_written(rig, tmp_path):
    job_id = rig.jobs.add(tmp_path / "Replay 4.mkv", None, "", rig.clock())
    with pytest.raises(ValueError):
        rig.jobs.update(job_id, **{"status=1; DROP TABLE ai_jobs; --": 1})


def test_ai_jobs_tables_do_not_disturb_the_upload_queue(rig, tmp_path):
    clip = tmp_path / "c.mp4"
    clip.write_bytes(b"x")
    upload_id = rig.queue.add(clip, "t")
    assert rig.queue.get(upload_id).title == "t"
    assert json.loads(json.dumps(rig.jobs.counts())) == {}


def test_nothing_due_does_not_ask_obs(rig):
    worker = rig.build()
    worker.obs_busy = lambda: pytest.fail("OBS asked with nothing to do")
    assert worker.process_one() == "idle"


@needs_ffmpeg
def test_missing_speech_recognition_holds_with_a_plain_message(rig):
    job_id, _ = rig.add_replay()
    worker = rig.build()

    def broken(_live):
        raise ImportError("No module named 'faster_whisper'")
    worker.transcriber_factory = broken
    worker.process_one()
    job = rig.jobs.get(job_id)
    assert job["status"] == ai_jobs.HELD and "not installed" in job["last_error"]


@needs_ffmpeg
def test_paused_reason_is_shown_on_the_job(rig):
    job_id, _ = rig.add_replay()
    worker = rig.build()
    worker.paused = lambda: "YouTube uploads are turned off."
    for _ in range(4):
        worker.process_one()
    assert rig.jobs.get(job_id)["last_error"] == "YouTube uploads are turned off."


@needs_ffmpeg
def test_mic_and_game_tracks_with_the_same_sound_get_a_plain_note(rig, monkeypatch):
    from stream_clipper.audio_levels import Levels

    rig.cfg.ai_shorts.mic_track, rig.cfg.ai_shorts.game_track = 2, 3
    monkeypatch.setattr(ai_pipeline.audio_levels, "measure",
                        lambda *a, **k: Levels(0.25, [-20.0] * 8, [-20.0] * 8))
    first, _ = rig.add_replay()
    second, _ = rig.add_replay("Replay 2026-12-06 14-00-00.mkv")
    run_all(rig.build(), rig.clock)
    for job_id in (first, second):
        assert rig.jobs.get(job_id)["status"] == ai_jobs.DONE        # still carries on
        notes = [e["details"] for e in rig.jobs.events(job_id) if e["event"] == "note"]
        assert any("tracks 2 and 3 have the same sound" in n
                   and "Advanced Audio Properties" in n for n in notes)
    told = [m for m in rig.notifier.sent if m[0] == "Check your OBS audio tracks"]
    assert len(told) == 1                          # once per run, not once per Short


@needs_ffmpeg
def test_faces_are_found_once_and_saved_with_the_job(rig):
    from stream_clipper.faces import Face, FaceTrack

    calls = []

    def finder(replay, info):
        calls.append((replay.name, info.width))
        return FaceTrack(2.0, [[Face(0.4, 0.2, 0.2, 0.35, 0.9)], []])
    job_id, _ = rig.add_replay()
    rig.build(face_finder=finder).process_one()
    job = rig.jobs.get(job_id)
    assert job["step"] == "transcribed" and len(calls) == 1
    assert FaceTrack.from_json(json.loads(job["faces"])).samples[0][0].score == 0.9


@needs_ffmpeg
@pytest.mark.parametrize("problem", [ImportError("no onnxruntime"), RuntimeError("bad frame")])
def test_face_finding_problems_never_stop_the_short(rig, problem):
    def finder(replay, info):
        raise problem
    job_id, _ = rig.add_replay()
    run_all(rig.build(face_finder=finder), rig.clock)
    job = rig.jobs.get(job_id)
    assert job["status"] == ai_jobs.DONE and job["faces"] is None


def _switching_job(rig):
    """A replay where the streamer switches from the corner cam to the full-screen cam at
    3 s (AI keeps 0.5-5.5 s)."""
    from stream_clipper.ai_jobs import snapshot_to_json
    from stream_clipper.faces import Face, FaceTrack
    from stream_clipper.geometry import Box
    from stream_clipper.obs import CamPlace, ObsSnapshot

    corner = CamPlace("Right Mid", Box(1438, 466, 482, 359), 0.083)
    full = CamPlace("Talking", Box(0, 0, 1920, 1080), 1.0)
    snap = ObsSnapshot(True, scene="Talking", facecam=full.box, facecam_visible=True,
                       coverage=1.0, places=[corner, full])
    cam_face, big = Face(0.81, 0.48, 0.06, 0.12, 0.9), Face(0.22, 0.2, 0.16, 0.38, 0.93)
    track = FaceTrack(2.0, [[cam_face]] * 6 + [[big]] * 6)
    job_id, _ = rig.add_replay()
    rig.jobs.update(job_id, snapshot=snapshot_to_json(snap))
    return job_id, track


@needs_ffmpeg
def test_the_short_follows_the_cam_when_the_scene_changes(rig, monkeypatch):
    from stream_clipper import render

    job_id, track = _switching_job(rig)
    seen = {}

    def fake_render(ffmpeg, src, dst, plan, cfg, info, segments, words, hook, workdir,
                    low_priority=False, layouts=None):
        seen.update(segments=segments, layouts=layouts)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(b"mp4")
        return dst
    monkeypatch.setattr(render, "render", fake_render)
    worker = rig.build(face_finder=lambda replay, info: track)
    for _ in range(3):
        worker.process_one()
    assert rig.jobs.get(job_id)["step"] == "rendered"
    assert seen["segments"] == [(0.5, 2.75), (2.75, 5.5)]
    corner, full = seen["layouts"]
    assert corner.kind == "stacked" and full.kind == "single"
    assert abs((full.single.x + full.single.w / 2) / 1920 - 0.30) < 0.01  # on the face
    notes = [e["details"] for e in rig.jobs.events(job_id) if e["event"] == "layout"]
    assert notes and "Right Mid" in notes[0] and "Talking" in notes[0]


@needs_ffmpeg
def test_one_layout_all_through_renders_as_before(rig, monkeypatch):
    from stream_clipper import render

    seen = {}

    def fake_render(*args, layouts=None, **kw):
        seen.update(segments=args[6], layouts=layouts)
        args[2].parent.mkdir(parents=True, exist_ok=True)
        args[2].write_bytes(b"mp4")
        return args[2]
    monkeypatch.setattr(render, "render", fake_render)
    rig.add_replay()
    worker = rig.build()
    for _ in range(3):
        worker.process_one()
    assert seen == {"segments": [(0.5, 5.5)], "layouts": None}


def test_the_camera_path_is_timed_from_each_piece():
    from stream_clipper.geometry import IntBox
    from stream_clipper.layout import LayoutPlan

    lay = LayoutPlan("single", "face", single=IntBox(600, 0, 606, 1080))
    pan = ((0.0, 0.3), (4.0, 0.3), (6.0, 0.6), (9.0, 0.6))
    moving = ai_pipeline.with_pan(lay, pan, 3.0, 8.0, 1920)
    assert moving.pan == ((-3.0, 272), (1.0, 272), (3.0, 848), (6.0, 848))
    still = ai_pipeline.with_pan(lay, pan, 0.0, 3.5, 1920)
    assert still.pan == () and still.single.x == 272
