"""Local transcription: fake whisper model, no downloads, no GPU needed."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from stream_clipper import transcribe as tr


def _word(start, end, text, p=0.9):
    return SimpleNamespace(start=start, end=end, word=text, probability=p)


class FakeModel:
    def __init__(self, device, fail=None):
        self.device, self.fail, self.calls = device, fail, []

    def transcribe(self, samples, **kw):
        self.calls.append(kw)
        if self.fail:
            raise RuntimeError(self.fail)
        segs = [SimpleNamespace(words=[_word(0.5, 0.9, " Bhai"), _word(0.9, 1.2, " kya"),
                                       _word(1.2, 1.1, " bad"), _word(1.3, 1.6, "  ")]),
                SimpleNamespace(words=[_word(2.0, 2.4, " shot!")])]
        return iter(segs), SimpleNamespace(language="hi")


def factory(models, fail_on=None):
    def make(name, device, compute_type, threads):
        m = FakeModel(device, fail_on if device == fail_on else None)
        models.append((name, device, compute_type, threads, m))
        return m
    return make


@pytest.fixture
def cpu_only(monkeypatch):
    monkeypatch.setattr(tr, "choose_device", lambda pref: ("cpu", "int8"))


def test_words_have_timestamps_and_bad_ones_are_dropped(cpu_only):
    models = []
    t = tr.Transcriber("large-v3-turbo", model_factory=factory(models), language="")
    out = t.transcribe([0.0] * 10)
    assert [w.text for w in out.words] == ["Bhai", "kya", "shot!"]
    assert out.words[0] == tr.Word(0.5, 0.9, "Bhai", 0.9)
    assert out.language == "hi" and out.device == "cpu" and out.model == "large-v3-turbo"
    kw = models[0][4].calls[0]
    assert kw["word_timestamps"] is True and kw["vad_filter"] is True
    assert kw["language"] is None


def test_model_is_loaded_once(cpu_only):
    models = []
    t = tr.Transcriber("small", model_factory=factory(models))
    t.transcribe([0.0])
    t.transcribe([0.0])
    assert len(models) == 1


def test_gpu_failure_falls_back_to_cpu(monkeypatch):
    monkeypatch.setattr(tr, "choose_device", lambda pref: ("cuda", "int8_float16"))
    models = []
    t = tr.Transcriber("turbo", model_factory=factory(models, fail_on="cuda"))  # GPU fails
    out = t.transcribe([0.0])
    assert [m[1] for m in models] == ["cuda", "cpu"]
    assert out.device == "cpu" and len(out.words) == 3


def test_other_failures_are_reported_plainly(cpu_only):
    t = tr.Transcriber("turbo", model_factory=lambda *a: FakeModel("cpu", "bad audio"))
    with pytest.raises(tr.TranscribeError, match="Speech recognition failed: bad audio"):
        t.transcribe([0.0])


def test_transcript_round_trips_through_json():
    t = tr.Transcript([tr.Word(0.1234, 0.5, "hello", 0.87654)], "en", "cuda", "turbo", 3.21)
    back = tr.Transcript.from_json(t.to_json())
    assert back.words == [tr.Word(0.123, 0.5, "hello", 0.877)]
    assert (back.language, back.device, back.model) == ("en", "cuda", "turbo")
    assert back.text == "hello" and back.speech_seconds == pytest.approx(0.377)


@pytest.mark.parametrize(("tracks", "streams", "expect"), [
    ([1], 2, ["-map", "0:a:0"]),
    ([2], 2, ["-map", "0:a:1"]),
    ([], 2, ["-filter_complex", "[0:a:0][0:a:1]amix=inputs=2:normalize=0[a]", "-map", "[a]"]),
])
def test_audio_command_picks_obs_tracks(tracks, streams, expect):
    cmd = tr.audio_command(Path("ffmpeg"), Path("r.mkv"), tracks, streams)
    joined = " ".join(cmd)
    assert " ".join(expect) in joined
    assert cmd[-7:] == ["-ac", "1", "-ar", "16000", "-f", "f32le", "-"]


def test_no_audio_track_means_no_words(cpu_only):
    t = tr.Transcriber("turbo", model_factory=lambda *a: pytest.fail("no model needed"))
    out = tr.transcribe_file(t, Path("ffmpeg"), Path("r.mkv"), [1], 0)
    assert out.words == []


def test_cuda_dirs_need_both_cublas_files(monkeypatch, tmp_path):
    folder = tmp_path / "gpu"
    folder.mkdir()
    monkeypatch.setattr(tr, "gpu_dir", lambda: folder)
    monkeypatch.setattr(tr.sys, "prefix", str(tmp_path / "noprefix"))
    (folder / "cublas64_12.dll").write_bytes(b"x")
    assert tr.cuda_dirs() == []
    (folder / "cublasLt64_12.dll").write_bytes(b"x")
    assert tr.cuda_dirs() == [folder]


def test_gpu_folder_stays_inside_a_dev_home(isolated):
    assert tr.gpu_dir() == isolated / "gpu"


def test_cpu_is_used_when_asked():
    assert tr.choose_device("cpu") == ("cpu", "int8")
