"""AI Shorts worker end to end with a fake clock, transcriber and shortlark.in.

The worker transcribes, plans, renders and hands ONE Short to Review. It never talks to
YouTube: uploading is for Review and the uploader, after the user approves.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from conftest import FakeObs, make_replay, needs_ffmpeg
from stream_clipper import ai_jobs, ai_pipeline, ai_titles
from stream_clipper import shortlark_service as service
from stream_clipper.ai_jobs import AiJobs
from stream_clipper.ai_titles import AIConfigError, AIError, LimitedError
from stream_clipper.config import Config
from stream_clipper.ffmpeg import find_ffprobe
from stream_clipper.notify import Notifier
from stream_clipper.obs import take_snapshot
from stream_clipper.queue_db import REVIEW, UploadQueue
from stream_clipper.transcribe import Transcript, Word

IST = ZoneInfo("Asia/Kolkata")
START = datetime(2026, 12, 6, 14, 0, tzinfo=IST).timestamp()

AI_REPLY = {"keep": [{"start": 0.5, "end": 5.5}], "hook": "Ye dekho!",
            "title": "Crazy clutch", "description": "What a round.",
            "hashtags": ["#valorant", "#clutch", "#shorts"],
            "zooms": [{"at": 1.0, "seconds": 1.5}], "remainingToday": 9}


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


class FakeShortlark:
    """Stands in for ask_shortlark: records each request, answers or raises."""

    def __init__(self, replies):
        self.replies, self.requests = list(replies), []

    def __call__(self, path, body, token_provider, what, sleep=None, timeout=60):
        self.requests.append((path, body, token_provider()))
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply


WORDS = [Word(1.0, 1.4, "bhai"), Word(1.5, 2.0, "dekho"), Word(4.0, 4.5, "clutch")]


@pytest.fixture
def rig(tmp_path, isolated, monkeypatch):
    clock = Clock()
    cfg = Config()
    cfg.ai_shorts.enabled = True
    cfg.clip.preset = "ultrafast"
    cfg.general.notifications = False
    replays = tmp_path / "replays"
    replays.mkdir()
    queue = UploadQueue(isolated / "queue.sqlite3")
    jobs = AiJobs(isolated / "queue.sqlite3")
    ai = FakeShortlark([AI_REPLY])
    monkeypatch.setattr(ai_pipeline, "ask_shortlark", ai)
    transcriber = FakeTranscriber(WORDS)
    busy = {"value": False}
    notifier = Notifier(False)
    ffmpeg = Path(shutil.which("ffmpeg") or "ffmpeg")

    def build(**kw):
        return ai_pipeline.AiShortsWorker(
            cfg, jobs, queue, ffmpeg, find_ffprobe(ffmpeg) or ffmpeg, tmp_path / "out",
            transcriber_factory=lambda live: transcriber,
            token_provider_factory=lambda: (lambda: "yt-token"),
            obs_busy=lambda: busy["value"], notifier=notifier, clock=clock,
            rng=lambda: 0.0, sleep=lambda s: None, **kw)

    def add_replay(name="Replay 2026-12-06 13-59-00.mkv", seconds=6):
        path = make_replay(replays / name, seconds=seconds)
        snap = take_snapshot(lambda: FakeObs("Gameplay"), "Dslr")
        return jobs.add(path, snap, "Valorant", clock()), path

    rig = SimpleNamespace(clock=clock, cfg=cfg, jobs=jobs, queue=queue, ai=ai,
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
def test_happy_path_hands_one_short_to_review(rig):
    job_id, replay = rig.add_replay()
    worker = rig.build()
    run_all(worker, rig.clock)
    job = rig.jobs.get(job_id)
    assert job["status"] == ai_jobs.DONE and job["step"] == "rendered"
    (item,) = rig.queue.list(REVIEW)
    assert item.ai_job_id == job_id and item.clip_path == job["output_path"]
    assert item.title == "Crazy clutch"
    assert item.description.endswith("#valorant #clutch #shorts")
    assert "Scheduled with Shortlark" not in item.description     # nothing added
    assert [t.lower() for t in item.tags].count("valorant") == 1
    assert item.publish_at is None and item.video_id is None       # the user decides
    ((path, body, token),) = rig.ai.requests
    assert path == "/api/v1/ai/edit-plan" and token == "yt-token"
    assert body["game"] == "Valorant" and body["transcript_phrases"]
    assert replay.exists()                       # kept for "Make the edit again"
    out = Path(job["output_path"])
    assert out.is_file() and out.name == "Short 2026-12-06 13-59-00.mp4"
    plan = json.loads(job["plan"])
    assert plan["zooms"] == [[1.0, 2.5]]
    steps = [e["event"] for e in rig.jobs.events(job_id)]
    assert steps == ["saved", "transcribed", "planned", "rendered", "rendered"]
    assert rig.notifier.sent[-1][0] == "Short ready to review"


@needs_ffmpeg
def test_the_handoff_happens_once_even_after_a_crash(rig):
    job_id, _ = rig.add_replay()
    worker = rig.build()
    for _ in range(3):
        worker.process_one()                     # transcribe, plan, render
    job = rig.jobs.get(job_id)
    rig.queue.add(job["output_path"], "t", ai_job_id=job_id)   # added, then a crash
    worker.process_one()
    assert len(rig.queue.list(REVIEW)) == 1 and rig.jobs.get(job_id)["status"] == ai_jobs.DONE


@needs_ffmpeg
def test_a_missing_render_is_made_again_before_review(rig):
    job_id, _ = rig.add_replay()
    worker = rig.build()
    for _ in range(3):
        worker.process_one()
    Path(rig.jobs.get(job_id)["output_path"]).unlink()
    run_all(worker, rig.clock)
    assert rig.jobs.get(job_id)["status"] == ai_jobs.DONE
    assert Path(rig.queue.list(REVIEW)[0].clip_path).is_file()


@needs_ffmpeg
def test_make_the_edit_again_plans_and_renders_again(rig):
    job_id, _ = rig.add_replay()
    worker = rig.build()
    run_all(worker, rig.clock)
    first = rig.queue.list(REVIEW)[0]
    rig.ai.replies = [{**AI_REPLY, "title": "Second try"}]
    assert rig.jobs.remake(job_id)
    rig.queue.discard(first.id)
    run_all(worker, rig.clock)
    (item,) = rig.queue.list(REVIEW)
    assert item.title == "Second try" and item.id != first.id
    assert rig.transcriber.calls == 1                       # the transcript is kept
    assert len(rig.ai.requests) == 2


@needs_ffmpeg
def test_source_is_deleted_only_once_the_short_leaves_review(rig):
    rig.cfg.clip.delete_source_after_clip = True
    _job_id, replay = rig.add_replay()
    worker = rig.build()
    run_all(worker, rig.clock)
    assert worker.tidy() == 0 and replay.exists()         # still in Review
    item = rig.queue.list(REVIEW)[0]
    rig.queue.approve(item.id, item.title, item.description, item.tags, "private", None)
    assert worker.tidy() == 1 and not replay.exists()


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
    assert rig.queue.get_state(ai_pipeline.KEY_AI_GATED) == "1"
    assert rig.jobs.get(job_id)["step"] == "saved" and rig.transcriber.calls == 0
    rig.busy["value"] = False
    assert worker.process_one() == "progress"
    assert rig.queue.get_state(ai_pipeline.KEY_AI_GATED) is None


@needs_ffmpeg
def test_live_mode_works_during_the_stream(rig):
    rig.cfg.ai_shorts.process_when = "live"
    rig.add_replay()
    rig.busy["value"] = True
    worker = rig.build()
    assert worker.process_one() == "progress"


@needs_ffmpeg
def test_ai_unavailable_retries_with_backoff_then_holds(rig):
    rig.ai.replies = [AIError("Could not reach Shortlark (timed out).")]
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
    assert rig.queue.list(REVIEW) == []
    assert rig.jobs.retry(job_id) and rig.jobs.get(job_id)["attempts"] == 0


@needs_ffmpeg
def test_a_refused_sign_in_holds_at_once(rig):
    rig.ai.replies = [AIConfigError("Shortlark couldn't confirm your YouTube sign-in for the "
                                    "AI edit: expired. Sign in to YouTube again in Settings.")]
    job_id, _ = rig.add_replay()
    worker = rig.build()
    worker.process_one()
    worker.process_one()
    job = rig.jobs.get(job_id)
    assert job["status"] == ai_jobs.HELD and "Sign in to YouTube again" in job["last_error"]


@needs_ffmpeg
def test_not_signed_in_yet_waits_without_counting_an_attempt(rig):
    rig.ai.replies = [AIConfigError("Shortlark couldn't use your YouTube sign-in: no token")]
    job_id, _ = rig.add_replay()
    worker = rig.build()
    worker.process_one()
    worker.process_one()
    job = rig.jobs.get(job_id)
    assert job["status"] == ai_jobs.WAITING and job["attempts"] == 0
    assert job["next_attempt_at"] == rig.clock.now + ai_pipeline.SIGN_IN_WAIT
    assert "sign in to YouTube" in job["last_error"]


@needs_ffmpeg
def test_the_daily_ai_limit_waits_for_retry_after(rig):
    rig.ai.replies = [LimitedError("Daily limit reached.", retry_after=7200)]
    job_id, _ = rig.add_replay()
    worker = rig.build()
    worker.process_one()
    worker.process_one()
    job = rig.jobs.get(job_id)
    assert job["status"] == ai_jobs.WAITING and job["attempts"] == 0
    assert job["next_attempt_at"] == rig.clock.now + 7200 and job["error_kind"] == "ai_limit"


@needs_ffmpeg
def test_no_speech_uses_the_template_title_without_ai(rig):
    rig.transcriber.words = []
    _job_id, _ = rig.add_replay()
    run_all(rig.build(), rig.clock)
    assert rig.ai.requests == []
    title = rig.queue.list(REVIEW)[0].title
    assert title.startswith("Valorant | ") or title.startswith("Gameplay | ")


@needs_ffmpeg
def test_caption_style_and_zoom_settings_reach_the_render(rig, monkeypatch):
    from stream_clipper import render

    seen = {}

    def fake_render(*args, zooms=None, caption_style="bold", **kw):
        seen.update(zooms=zooms, style=caption_style)
        args[2].parent.mkdir(parents=True, exist_ok=True)
        args[2].write_bytes(b"mp4")
        return args[2]
    monkeypatch.setattr(render, "render", fake_render)
    rig.cfg.ai_shorts.caption_style = "boxed"
    rig.add_replay()
    worker = rig.build()
    for _ in range(3):
        worker.process_one()
    assert seen == {"zooms": [(1.0, 2.5)], "style": "boxed"}
    rig.cfg.ai_shorts.zooms = False
    rig.add_replay("Replay 2026-12-06 14-01-00.mkv")
    for _ in range(4):
        worker.process_one()
    assert seen["zooms"] == []


def test_the_real_request_maps_service_errors(monkeypatch):
    """ask_shortlark against fake HTTP answers, with the contract's error envelope."""
    answers = []

    def post(path, token, body, timeout):
        answers.append(path)
        status, payload, retry = replies.pop(0)
        return service.ServiceResponse(status, payload, retry)
    monkeypatch.setattr(ai_titles.service, "post", post)
    err = {"error": {"code": "quota_exceeded", "message": "Daily limit reached."}}
    replies = [(429, err, 3600.0)]
    with pytest.raises(LimitedError) as limit:
        ai_titles.ask_shortlark("/api/v1/ai/edit-plan", {}, lambda: "t", "the AI edit",
                                sleep=lambda s: None)
    assert limit.value.retry_after == 3600.0
    replies = [(401, {"error": {"code": "unauthorized", "message": "Token expired."}}, None)]
    with pytest.raises(AIConfigError):
        ai_titles.ask_shortlark("/api/v1/ai/edit-plan", {}, lambda: "t", "the AI edit")
    replies = [(503, {}, 1.0), (200, AI_REPLY, None)]
    assert ai_titles.ask_shortlark("/api/v1/ai/edit-plan", {}, lambda: "t", "the AI edit",
                                   sleep=lambda s: None) == AI_REPLY
    assert set(answers) == {"/api/v1/ai/edit-plan"}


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
                    low_priority=False, layouts=None, zooms=None, caption_style="bold"):
        seen.update(segments=segments, layouts=layouts, zooms=zooms, style=caption_style)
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

    def fake_render(*args, layouts=None, zooms=None, **kw):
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


def test_jobs_from_old_test_builds_go_to_the_one_review_list(rig, tmp_path):
    """Test builds before 1.6 had their own review and uploaded from ai_jobs. Those jobs
    now wait to be handed to Review; nothing uploads from ai_jobs."""
    own_review = rig.jobs.add(tmp_path / "Replay a.mkv", None, "", rig.clock())
    to_upload = rig.jobs.add(tmp_path / "Replay b.mkv", None, "", rig.clock())
    half_sent = rig.jobs.add(tmp_path / "Replay c.mkv", None, "", rig.clock())
    uploaded = rig.jobs.add(tmp_path / "Replay d.mkv", None, "", rig.clock())
    rig.jobs.update(own_review, step="rendered", status="review")
    rig.jobs.update(to_upload, step="rendered", status="waiting", next_attempt_at=9e9)
    rig.jobs.update(half_sent, step="rendered", status="held", upload_session="https://u/1")
    rig.jobs.update(uploaded, step="uploaded", status="waiting", video_id="v1")
    again = AiJobs(rig.home / "queue.sqlite3")
    try:
        for job_id in (own_review, to_upload):
            job = again.get(job_id)
            assert (job["step"], job["status"], job["next_attempt_at"]) == \
                ("rendered", "waiting", 0)
        assert again.get(half_sent)["status"] == "held"      # the user decides (Retry)
        assert again.get(uploaded)["status"] == "done"       # never uploaded again
    finally:
        again.close()
