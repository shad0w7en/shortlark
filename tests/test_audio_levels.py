"""Loudness per OBS track: quiet only when the mic AND the game are quiet."""

from __future__ import annotations

import shutil
import subprocess
from array import array

import pytest

from conftest import needs_ffmpeg
from stream_clipper import audio_levels as al
from stream_clipper.ffmpeg import find_ffmpeg


def pcm(values: list[int]) -> bytes:
    return array("h", values).tobytes()


def test_db_windows_measures_each_window():
    size = round(al.RATE * al.WINDOW)
    raw = pcm([0] * size + [32767, -32767] * (size // 2) + [16384, -16384] * (size // 2))
    silent, full, half = al.db_windows(raw)
    assert silent == al.FLOOR_DB
    assert full == pytest.approx(0.0, abs=0.01)
    assert half == pytest.approx(-6.02, abs=0.05)


def test_odd_trailing_byte_is_ignored():
    assert al.db_windows(pcm([1000] * 10) + b"\x01") == pytest.approx([-30.3], abs=0.1)


def test_quiet_needs_mic_and_game_quiet():
    lv = al.Levels(0.25, voice=[-60, -60, -20], game=[-60, -10, -60])
    assert [lv.quiet(i, -45) for i in range(3)] == [True, False, False]


def test_without_a_game_track_the_mix_decides():
    lv = al.Levels(0.25, voice=[-60, -30])
    assert [lv.quiet(i, -45) for i in range(2)] == [True, False]


def test_per_second_keeps_the_loudest_moment():
    lv = al.Levels(0.25, voice=[-60, -50, -10, -70, -40], game=[-20] * 5)
    assert lv.per_second() == {"voice": [-10, -40], "game": [-20, -20]}
    assert lv.duration == 1.25


def test_levels_round_trip_through_json():
    lv = al.Levels(0.25, [-12.345, -90.0], [-30.0, -31.0])
    assert al.Levels.from_json(lv.to_json()).voice == [-12.3, -90.0]
    assert al.Levels.from_json(al.Levels(0.25, [-1.0]).to_json()).game is None


def test_no_audio_means_no_levels():
    assert al.measure(find_ffmpeg() or "ffmpeg", "x.mkv", 0, [1]).voice == []


@needs_ffmpeg
def test_measure_reads_voice_and_game_tracks(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    src = tmp_path / "two-tracks.mkv"
    # track 1 (voice): 1 s of talking-level tone, then 1 s silence; track 2 (game): loud
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "sine=frequency=300:duration=1,apad=whole_dur=2",
                    "-f", "lavfi", "-i", "sine=frequency=500:duration=2",
                    "-map", "0:a", "-map", "1:a", "-c:a", "pcm_s16le", str(src)], check=True)
    lv = al.measure(ffmpeg, src, 2, voice_tracks=[1], game_track=2)
    assert len(lv.voice) == 8 and lv.game is not None and len(lv.game) == 8
    assert all(v > -30 for v in lv.voice[:4]) and all(v == al.FLOOR_DB for v in lv.voice[5:])
    assert all(g > -30 for g in lv.game)
    assert not any(lv.quiet(i, -45) for i in range(8))   # game still loud: never quiet
    only_voice = al.measure(ffmpeg, src, 2, voice_tracks=[1])
    assert only_voice.game is None and only_voice.quiet(7, -45)


def test_same_sound_on_mic_and_game_tracks_is_noticed():
    """OBS sends every source to every track by default, so both tracks hold the full mix."""
    assert al.Levels(0.25, [-20.0, -50.0], [-20.0, -50.0]).same_sound
    assert not al.Levels(0.25, [-20.0, -50.0], [-20.0, -30.0]).same_sound
    assert not al.Levels(0.25, [-20.0, -50.0]).same_sound
    assert not al.Levels(0.25, [], []).same_sound
