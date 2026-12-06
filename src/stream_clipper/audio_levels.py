"""How loud each part of a replay is, per OBS track, so cuts never remove game action.

With a mic-only track and a game-only track (ai_shorts.mic_track / game_track), a moment
counts as quiet only when both are quiet. Without them, the whole mix must be quiet, so game
sound alone keeps a moment in the Short.
"""

from __future__ import annotations

import math
from array import array
from dataclasses import dataclass
from pathlib import Path

from stream_clipper.ffmpeg import run_bytes, track_map_args

WINDOW = 0.25  # seconds per loudness value
RATE = 8000    # enough for loudness; keeps the data small
FLOOR_DB = -90.0


@dataclass
class Levels:
    window: float
    voice: list[float]               # your mic (or the whole mix)
    game: list[float] | None = None  # game-only track, when there is one

    @property
    def duration(self) -> float:
        return len(self.voice) * self.window

    @property
    def same_sound(self) -> bool:
        """True when the 'game' track is the same sound as the voice: in OBS every source
        still goes to every track, so there is no mic-only track."""
        return bool(self.voice) and self.game == self.voice

    def quiet(self, i: int, quiet_db: float) -> bool:
        voice = self.voice[i] if i < len(self.voice) else FLOOR_DB
        if voice >= quiet_db:
            return False
        return self.game is None or (self.game[i] if i < len(self.game) else FLOOR_DB) < quiet_db

    def per_second(self) -> dict[str, list[int]]:
        """Loudest value in each second, rounded (what the AI sees)."""
        step = max(1, round(1 / self.window))

        def squash(values: list[float]) -> list[int]:
            return [round(max(values[i:i + step])) for i in range(0, len(values), step)]

        out = {"voice": squash(self.voice)}
        if self.game is not None:
            out["game"] = squash(self.game)
        return out

    def to_json(self) -> dict:
        return {"window": self.window, "voice": [round(v, 1) for v in self.voice],
                "game": None if self.game is None else [round(v, 1) for v in self.game]}

    @classmethod
    def from_json(cls, data: dict) -> Levels:
        return cls(float(data["window"]), [float(v) for v in data["voice"]],
                   None if data.get("game") is None else [float(v) for v in data["game"]])


def db_windows(raw: bytes, rate: int = RATE, window: float = WINDOW) -> list[float]:
    """RMS level (dBFS) of each window of 16-bit mono samples."""
    samples = array("h")
    samples.frombytes(raw[: len(raw) - len(raw) % 2])
    size = max(1, round(rate * window))
    out = []
    for start in range(0, len(samples), size):
        chunk = samples[start:start + size]
        mean_square = sum(x * x for x in chunk) / len(chunk)
        rms = math.sqrt(mean_square) / 32768
        out.append(max(FLOOR_DB, 20 * math.log10(rms)) if rms > 0 else FLOOR_DB)
    return out


def level_command(ffmpeg: Path, src: Path, tracks: list[int], audio_streams: int) -> list[str]:
    cmd = [str(ffmpeg), "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(src)]
    cmd += track_map_args(tracks, audio_streams)
    return [*cmd, "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]


def measure(ffmpeg: Path, src: Path, audio_streams: int, voice_tracks: list[int],
            game_track: int = 0) -> Levels:
    """Loudness of the voice tracks and (if it exists in the file) the game track."""
    if audio_streams == 0:
        return Levels(WINDOW, [])
    voice = db_windows(run_bytes(level_command(ffmpeg, src, voice_tracks, audio_streams)))
    game = None
    if game_track and game_track <= audio_streams:
        game = db_windows(run_bytes(level_command(ffmpeg, src, [game_track], audio_streams)))
    return Levels(WINDOW, voice, game)
