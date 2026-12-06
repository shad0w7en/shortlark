"""The installed app's speech helper program (ShortlarkSpeech.exe), with a fake program."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from stream_clipper import speech_helper, transcribe
from stream_clipper.transcribe import TranscribeError, Transcript, Word

TEXT = Transcript([Word(1.0, 1.5, "bhai", 0.9)], "hi", "cuda", "large-v3-turbo", 2.0)


def fake_program(result: dict | None, code: int = 0, stderr: str = "", seen=None):
    def run(cmd, **kw):
        if seen is not None:
            seen.append((cmd, json.loads(Path(cmd[1]).read_text(encoding="utf-8")), kw))
        if result is not None:
            Path(cmd[2]).write_text(json.dumps(result), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, code, "", stderr)
    return run


@pytest.fixture
def helper(tmp_path) -> Path:
    exe = tmp_path / "speech" / "ShortlarkSpeech.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"MZ")
    return exe


def test_running_from_source_uses_no_helper():
    assert speech_helper.helper_path() is None


def test_the_installed_app_finds_the_helper_beside_it(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Shortlark.exe"))
    assert speech_helper.helper_path() == tmp_path / "speech" / "ShortlarkSpeech.exe"


def test_a_replay_is_transcribed_by_the_helper(helper, tmp_path, caplog):
    seen = []
    t = speech_helper.HelperTranscriber(helper, "large-v3-turbo", "auto", "hi", 0,
                                        run=fake_program({"ok": True,
                                                          "transcript": TEXT.to_json()},
                                                         stderr="Loading speech model\n",
                                                         seen=seen))
    caplog.set_level("INFO", "stream_clipper")
    out = transcribe.transcribe_file(t, Path("ffmpeg.exe"), tmp_path / "Replay.mkv", [2], 3)
    assert out.text == "bhai" and out.device == "cuda" and out.language == "hi"
    cmd, request, kw = seen[0]
    assert cmd[0] == str(helper)
    assert request == {"model": "large-v3-turbo", "device": "auto", "language": "hi",
                       "cpu_threads": 0, "ffmpeg": "ffmpeg.exe",
                       "src": str(tmp_path / "Replay.mkv"), "tracks": [2], "audio_streams": 3}
    assert kw["timeout"] == speech_helper.TIMEOUT_SECONDS and kw["capture_output"]
    assert "source=speech-helper Loading speech model" in caplog.text
    assert not list(Path(cmd[1]).parent.glob("*"))       # the request files are cleaned up


def test_no_audio_tracks_does_not_start_the_helper(helper):
    t = speech_helper.HelperTranscriber(helper, "m", run=lambda *a, **k: 1 / 0)
    assert transcribe.transcribe_file(t, Path("f"), Path("r.mkv"), [1], 0).words == []


def test_a_missing_helper_counts_as_not_installed(tmp_path):
    t = speech_helper.HelperTranscriber(tmp_path / "nope.exe", "m")
    with pytest.raises(ImportError):
        t.run_file(Path("f"), Path("r.mkv"), [1], 1)


@pytest.mark.parametrize(("result", "code", "words"), [
    ({"ok": False, "message": "Speech recognition failed: out of memory"}, 1, "out of memory"),
    (None, 3221225477, "code 3221225477"),            # crashed without writing a result
    ({"ok": True}, 0, "stopped unexpectedly"),         # no transcript
])
def test_helper_problems_become_plain_transcribe_errors(helper, result, code, words):
    t = speech_helper.HelperTranscriber(helper, "m", run=fake_program(result, code))
    with pytest.raises(TranscribeError, match=words):
        t.run_file(Path("f"), Path("r.mkv"), [1], 1)


def test_a_stuck_helper_is_stopped(helper):
    def run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])
    with pytest.raises(TranscribeError, match="took too long"):
        speech_helper.HelperTranscriber(helper, "m", run=run).run_file(
            Path("f"), Path("r.mkv"), [1], 1)


# ---------------------------------------------------------------- the helper program itself
def _request(tmp_path, device="auto") -> tuple[Path, Path]:
    req, out = tmp_path / "request.json", tmp_path / "result.json"
    req.write_text(json.dumps({"model": "large-v3-turbo", "device": device, "language": "hi",
                               "cpu_threads": 0, "ffmpeg": "ffmpeg.exe", "src": "r.mkv",
                               "tracks": [2], "audio_streams": 3}), encoding="utf-8")
    return req, out


def test_helper_program_writes_the_transcript(tmp_path, monkeypatch):
    from stream_clipper import gpu_pack

    made, ensured = [], []
    monkeypatch.setattr(speech_helper, "_gpus", lambda: 1)
    monkeypatch.setattr(gpu_pack, "ensure", lambda: ensured.append(1) or True)
    monkeypatch.setattr(transcribe, "Transcriber", lambda *a: made.append(a) or "model")
    monkeypatch.setattr(transcribe, "transcribe_file", lambda t, ff, src, tracks, n: TEXT)
    req, out = _request(tmp_path)
    assert speech_helper.main([str(req), str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8")) == {"ok": True,
                                                           "transcript": TEXT.to_json()}
    assert made == [("large-v3-turbo", "auto", "hi", 0)] and ensured == [1]


@pytest.mark.parametrize(("device", "gpus"), [("cpu", 1), ("auto", 0)])
def test_helper_program_skips_the_gpu_download_without_need(tmp_path, monkeypatch, device,
                                                           gpus):
    from stream_clipper import gpu_pack

    monkeypatch.setattr(speech_helper, "_gpus", lambda: gpus)
    monkeypatch.setattr(gpu_pack, "ensure", lambda: 1 / 0)
    monkeypatch.setattr(transcribe, "Transcriber", lambda *a: "model")
    monkeypatch.setattr(transcribe, "transcribe_file", lambda *a: TEXT)
    req, out = _request(tmp_path, device)
    assert speech_helper.main([str(req), str(out)]) == 0


def test_helper_program_reports_a_failure_in_plain_words(tmp_path, monkeypatch):
    monkeypatch.setattr(speech_helper, "_gpus", lambda: 0)

    def broken(*a):
        raise RuntimeError("model file is damaged")
    monkeypatch.setattr(transcribe, "Transcriber", broken)
    req, out = _request(tmp_path)
    assert speech_helper.main([str(req), str(out)]) == 1
    assert json.loads(out.read_text(encoding="utf-8")) == {
        "ok": False, "message": "Speech recognition failed: model file is damaged"}


def test_smoke_test_checks_the_speech_libraries(capsys):
    pytest.importorskip("faster_whisper")
    assert speech_helper.main(["--smoke-test"]) == 0
    assert "ShortlarkSpeech ok" in capsys.readouterr().out


def test_helper_program_explains_itself_when_started_by_hand(capsys):
    assert speech_helper.main([]) == 2
    assert "Shortlark starts this program itself" in capsys.readouterr().err


def test_the_engine_uses_the_helper_in_the_installed_app(tmp_path, monkeypatch):
    from stream_clipper.config import Config
    from stream_clipper.engine import ai_shorts_worker
    from stream_clipper.notify import Notifier
    from stream_clipper.queue_db import UploadQueue

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Shortlark.exe"))
    cfg = Config()
    cfg.ai_shorts.enabled = True
    queue = UploadQueue(tmp_path / "q.sqlite3")
    worker = ai_shorts_worker(cfg, queue, Path("ffmpeg"), Path("ffprobe"), tmp_path,
                              obs=SimpleNamespace(busy=lambda: False),
                              notifier=Notifier(False), uploader=None)
    after, live = worker.transcriber_factory(False), worker.transcriber_factory(True)
    assert isinstance(after, speech_helper.HelperTranscriber)
    assert after.helper == tmp_path / "speech" / "ShortlarkSpeech.exe"
    assert (after.device, after.cpu_threads, after.language) == ("auto", 0, "hi")
    assert (live.device, live.cpu_threads) == ("cpu", 2)
    assert worker.face_finder.__qualname__.startswith("helper_faces")
    worker.jobs.close()
    queue.close()


def test_the_helper_finds_faces_too(helper, tmp_path):
    from stream_clipper.faces import Face, FaceTrack

    track = FaceTrack(2.0, [[Face(0.1, 0.2, 0.3, 0.4, 0.9)]])
    seen = []
    run = fake_program({"ok": True, "faces": track.to_json()}, seen=seen)
    got = speech_helper.helper_faces(helper, run=run)(tmp_path / "r.mkv",
                                                      SimpleNamespace(width=1920, height=1080))
    assert got == track
    assert seen[0][1] == {"task": "faces", "ffmpeg": seen[0][1]["ffmpeg"],
                          "src": str(tmp_path / "r.mkv"), "width": 1920, "height": 1080}


def test_helper_program_faces_task(tmp_path, monkeypatch):
    from stream_clipper import faces

    track = faces.FaceTrack(2.0, [[]])
    monkeypatch.setattr(faces, "find_faces", lambda ff, src, w, h: track)
    req, out = tmp_path / "request.json", tmp_path / "result.json"
    req.write_text(json.dumps({"task": "faces", "ffmpeg": "ffmpeg.exe", "src": "r.mkv",
                               "width": 1920, "height": 1080}), encoding="utf-8")
    assert speech_helper.main([str(req), str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8")) == {"ok": True,
                                                           "faces": track.to_json()}


def test_an_old_jobs_table_gets_the_faces_column(tmp_path):
    import sqlite3

    from stream_clipper.ai_jobs import AiJobs

    db = tmp_path / "q.sqlite3"
    jobs = AiJobs(db)
    jobs.close()
    con = sqlite3.connect(db)
    con.execute("ALTER TABLE ai_jobs DROP COLUMN faces")    # as made by the first version
    con.commit()
    con.close()
    jobs = AiJobs(db)
    job_id = jobs.add(tmp_path / "Replay.mkv", None, "")
    jobs.update(job_id, faces="{}")
    assert jobs.get(job_id)["faces"] == "{}"
    jobs.close()
