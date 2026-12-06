"""Configuration: defaults < config.toml < .env < real environment variables.

Every setting has an environment name STREAMCLIPPER_<SECTION>_<KEY>, e.g.
STREAMCLIPPER_OBS_PASSWORD or STREAMCLIPPER_CLIP_GAMEPLAY_RATIO.
Validation collects every problem and reports them together.
"""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, field, fields
from datetime import date, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import dotenv_values

from stream_clipper import paths

ENV_PREFIX = "STREAMCLIPPER_"
RESERVED_ENV = {"STREAMCLIPPER_HOME", "STREAMCLIPPER_CONFIG", "STREAMCLIPPER_DEV"}


class ConfigError(Exception):
    """Raised with a list of every problem found."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("Configuration problems:\n" + "\n".join(f"  - {p}" for p in problems))


@dataclass
class ObsConfig:
    host: str = "localhost"
    port: int = 4455
    password: str = ""
    facecam_source: str = "Dslr"
    timeout: float = 3.0


@dataclass
class PathsConfig:
    replay_dir: str = ""  # empty = ask OBS for its Recording Path
    output_dir: str = ""  # empty = <replay_dir>/Shorts
    replay_patterns: list[str] = field(default_factory=lambda: ["Replay *.mkv", "Replay *.mp4"])
    ffmpeg: str = ""  # empty = find on PATH / winget


@dataclass
class WatchConfig:
    poll_seconds: float = 1.0
    stable_seconds: float = 2.0
    max_wait_seconds: float = 180.0
    debounce_seconds: float = 5.0
    min_bytes: int = 256 * 1024


@dataclass
class ClipConfig:
    length_seconds: float = 0.0  # 0 = whole replay
    max_seconds: float = 180.0  # YouTube Shorts limit
    layout: str = "auto"  # auto | stacked | single | blur
    aspect_ratio: str = "9:16"
    gameplay_ratio: float = 0.6
    fullscreen_threshold: float = 0.5
    gameplay_zoom: float = 1.0
    fallback_facecam: list[int] = field(default_factory=list)  # [x, y, w, h] canvas px
    audio_tracks: list[int] = field(default_factory=lambda: [1])  # [] = mix all tracks
    encoder: str = "libx264"
    preset: str = "veryfast"
    crf: int = 21
    audio_bitrate: str = "160k"
    fps: int = 0  # 0 = keep source fps
    delete_source_after_clip: bool = False
    captions: bool = False
    captions_model: str = "small"
    captions_language: str = ""


@dataclass
class YouTubeConfig:
    enabled: bool = True
    privacy: str = "unlisted"
    category_id: str = "20"  # Gaming
    title_template: str = "{game} | {date} {time} #Shorts"
    description_template: str = "Clipped live on {date} at {time} ({tz}).\n\n#Shorts"
    tags: list[str] = field(default_factory=lambda: ["shorts", "gaming", "live"])
    title_hooks: list[str] = field(default_factory=list)
    scene_games: dict[str, str] = field(default_factory=dict)
    default_game: str = ""
    expected_channel: str = ""
    made_for_kids: bool = False
    notify_subscribers: bool = False
    delete_clip_after_upload: bool = False
    max_attempts: int = 10
    limit_pause_hours: float = 6.0
    client_secret_file: str = ""
    token_file: str = ""
    scheduler_client_secret_file: str = ""
    scheduler_token_file: str = ""
    shorts_cutoff_date: str = "2026-01-01"
    shorts_max_videos: int = 10
    shorts_window_enabled: bool = True
    shorts_window_start: str = "10:00"
    shorts_window_end: str = "22:00"
    shorts_gap_hours: float = 2.0
    shorts_transcript_sources: list[str] = field(
        default_factory=lambda: ["yt-dlp", "youtube_api"])
    shorts_max_attempts: int = 3
    shorts_caption_wait_hours: float = 48.0
    ai_provider: str = "gemini"
    ai_model: str = "gemini-3.5-flash-lite"
    ai_api_key: str = ""
    ai_min_interval_seconds: float = 4.0
    dry_run: str = "auto"  # auto = on only in development (STREAMCLIPPER_DEV=1); on | off


@dataclass
class GeneralConfig:
    timezone: str = "Asia/Calcutta"
    notifications: bool = True
    log_level: str = "INFO"


AI_SHORTS_FOLDER = "Shortlark AI Shorts"


@dataclass
class AiShortsConfig:
    """AI Shorts: transcribe locally, AI edit plan, one render, private upload with a
    publish time. Off by default; when off, replays are handled exactly as before."""
    enabled: bool = False
    process_when: str = "after_stream"  # after_stream | live
    review_before_upload: bool = False
    gap_hours: float = 1.0
    window_start: str = "10:00"  # Asia/Kolkata
    window_end: str = "22:00"
    min_lead_minutes: int = 30  # a publish time is at least this far ahead
    whisper_model: str = "large-v3-turbo"
    whisper_device: str = "auto"  # auto | cuda | cpu
    language: str = "hi"  # Hindi + English speech; "en" for English only, "" = detect
    mic_track: int = 0  # OBS track with only your mic; 0 = use clip.audio_tracks
    game_track: int = 0  # OBS track with only game audio; 0 = none
    quiet_db: float = -45.0  # audio below this (dBFS) counts as quiet
    silence_seconds: float = 1.5  # shortest quiet pause that is cut
    captions: bool = True
    hook: bool = True
    max_attempts: int = 5
    output_dir: str = ""  # empty = Desktop\Shortlark AI Shorts (apart from the clipper's)


SECTIONS: dict[str, type] = {
    "obs": ObsConfig,
    "paths": PathsConfig,
    "watch": WatchConfig,
    "clip": ClipConfig,
    "youtube": YouTubeConfig,
    "general": GeneralConfig,
    "ai_shorts": AiShortsConfig,
}


@dataclass
class Config:
    obs: ObsConfig = field(default_factory=ObsConfig)
    paths: PathsConfig = field(default_factory=PathsConfig)
    watch: WatchConfig = field(default_factory=WatchConfig)
    clip: ClipConfig = field(default_factory=ClipConfig)
    youtube: YouTubeConfig = field(default_factory=YouTubeConfig)
    general: GeneralConfig = field(default_factory=GeneralConfig)
    ai_shorts: AiShortsConfig = field(default_factory=AiShortsConfig)
    sources: dict[str, str] = field(default_factory=dict)  # "clip.crf" -> "toml" etc.
    config_file: Path | None = None

    # ---- resolved helpers -------------------------------------------------
    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.general.timezone)

    def client_secret_path(self) -> Path:
        return Path(self.youtube.client_secret_file or paths.default_client_secret())

    def token_path(self) -> Path:
        return Path(self.youtube.token_file or paths.default_token_file())

    @property
    def scheduler_uses_separate_project(self) -> bool:
        return bool(self.youtube.scheduler_client_secret_file.strip())

    def scheduler_client_secret_path(self) -> Path:
        return Path(
            self.youtube.scheduler_client_secret_file
            or self.youtube.client_secret_file
            or paths.default_client_secret()
        )

    def scheduler_token_path(self) -> Path:
        if self.scheduler_uses_separate_project:
            return Path(
                self.youtube.scheduler_token_file or paths.default_scheduler_token_file()
            )
        return self.token_path()

    def output_dir_for(self, replay_dir: Path) -> Path:
        return Path(self.paths.output_dir) if self.paths.output_dir else replay_dir / "Shorts"

    def ai_shorts_dir(self) -> Path:
        """Where finished AI Shorts go: their own folder, never mixed with the clipper's.
        A copy with its own app folder (development, tests) keeps them inside it."""
        if self.ai_shorts.output_dir:
            return Path(self.ai_shorts.output_dir)
        if paths.home_overridden():
            return paths.app_dir() / "AI Shorts"
        return paths.desktop_dir() / AI_SHORTS_FOLDER


def dry_run_active(youtube: YouTubeConfig) -> bool:
    """Dry run: no uploads and no YouTube changes; what would be sent is only logged."""
    if youtube.dry_run == "auto":
        return paths.dev_mode()
    return youtube.dry_run == "on"


def env_name(section: str, key: str) -> str:
    return f"{ENV_PREFIX}{section.upper()}_{key.upper()}"


def _type_of(dc: type, name: str) -> Any:
    for f in fields(dc):
        if f.name == name:
            return f.type
    raise KeyError(name)


def _coerce(value: Any, type_name: str) -> Any:
    """Convert a toml/env value to the field type. Raises ValueError with a plain reason."""
    t = str(type_name)
    if t == "bool":
        if isinstance(value, bool):
            return value
        s = str(value).strip().lower()
        if s in {"1", "true", "yes", "on"}:
            return True
        if s in {"0", "false", "no", "off"}:
            return False
        raise ValueError(f"expected true/false, got {value!r}")
    if t == "int":
        if isinstance(value, bool):
            raise ValueError(f"expected a whole number, got {value!r}")
        if isinstance(value, float) and value.is_integer():
            return int(value)
        try:
            return int(str(value).strip())
        except ValueError:
            raise ValueError(f"expected a whole number, got {value!r}") from None
    if t == "float":
        if isinstance(value, bool):
            raise ValueError(f"expected a number, got {value!r}")
        try:
            return float(str(value).strip()) if not isinstance(value, int | float) else float(value)
        except ValueError:
            raise ValueError(f"expected a number, got {value!r}") from None
    if t == "str":
        if isinstance(value, dict | list):
            raise ValueError(f"expected text, got {type(value).__name__}")
        return str(value)
    if t.startswith("list["):
        inner = t[5:-1]
        if isinstance(value, str):
            s = value.strip()
            if s.startswith("["):
                value = json.loads(s)
            else:
                value = [p.strip() for p in s.split(",") if p.strip()]
        if not isinstance(value, list):
            raise ValueError(f"expected a list, got {value!r}")
        return [_coerce(v, inner) for v in value]
    if t.startswith("dict["):
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                raise ValueError("expected a JSON object like {\"Scene\": \"Game\"}") from None
        if not isinstance(value, dict):
            raise ValueError(f"expected a table, got {value!r}")
        return {str(k): str(v) for k, v in value.items()}
    raise ValueError(f"unsupported type {t}")


def find_config_file(explicit: str | os.PathLike | None = None) -> Path | None:
    if explicit:
        return Path(explicit)
    env = os.environ.get("STREAMCLIPPER_CONFIG")
    if env:
        return Path(env)
    for candidate in (Path.cwd() / "config.toml", paths.default_config_file()):
        if candidate.is_file():
            return candidate
    return None


def load_config(
    config_file: str | os.PathLike | None = None,
    env_file: str | os.PathLike | None = None,
    environ: dict[str, str] | None = None,
) -> Config:
    """Load and validate. Raises ConfigError listing every problem."""
    problems: list[str] = []
    environ = dict(os.environ) if environ is None else environ

    # ---- layer 1: toml ----------------------------------------------------
    toml_data: dict[str, Any] = {}
    cfg_path = find_config_file(config_file)
    if cfg_path is not None:
        if not cfg_path.is_file():
            problems.append(f"Config file not found: {cfg_path}")
        else:
            try:
                with open(cfg_path, "rb") as fh:
                    toml_data = tomllib.load(fh)
            except tomllib.TOMLDecodeError as exc:
                problems.append(f"{cfg_path.name} is not valid TOML: {exc}")

    # ---- layer 2: .env (not written into os.environ) ----------------------
    dotenv_data: dict[str, str] = {}
    env_paths = [Path(env_file)] if env_file else [Path.cwd() / ".env", paths.env_file()]
    for p in env_paths:  # later files win
        if p.is_file():
            dotenv_data.update({k: v for k, v in dotenv_values(p).items() if v is not None})

    cfg = Config(config_file=cfg_path)
    known_env: set[str] = set()

    for section, dc in SECTIONS.items():
        target = getattr(cfg, section)
        sec_toml = toml_data.get(section, {})
        if not isinstance(sec_toml, dict):
            problems.append(f"[{section}] in config.toml must be a table")
            sec_toml = {}
        valid_keys = {f.name for f in fields(dc)}
        for key in sec_toml:
            if key not in valid_keys:
                problems.append(
                    f"Unknown setting '{section}.{key}' in config.toml "
                    f"(valid: {', '.join(sorted(valid_keys))})"
                )
        for f in fields(dc):
            name = env_name(section, f.name)
            known_env.add(name)
            raw, source = None, "default"
            if f.name in sec_toml:
                raw, source = sec_toml[f.name], "config.toml"
            if name in dotenv_data:
                raw, source = dotenv_data[name], ".env"
            if name in environ:
                raw, source = environ[name], "environment"
            if source == "default":
                cfg.sources[f"{section}.{f.name}"] = source
                continue
            try:
                setattr(target, f.name, _coerce(raw, _type_of(dc, f.name)))
                cfg.sources[f"{section}.{f.name}"] = source
            except (ValueError, json.JSONDecodeError) as exc:
                problems.append(f"{section}.{f.name} (from {source}, {name}): {exc}")

    for key in toml_data:
        if key not in SECTIONS:
            problems.append(f"Unknown section [{key}] in config.toml")
    for key in list(environ) + list(dotenv_data):
        if key.startswith(ENV_PREFIX) and key not in known_env and key not in RESERVED_ENV:
            problems.append(f"Unknown variable {key} (check the spelling)")

    problems.extend(validate(cfg))
    if problems:
        raise ConfigError(sorted(set(problems), key=problems.index))
    return cfg


def validate(cfg: Config) -> list[str]:
    p: list[str] = []
    o, w, c, y, g = cfg.obs, cfg.watch, cfg.clip, cfg.youtube, cfg.general
    if not 1 <= o.port <= 65535:
        p.append(f"obs.port must be 1-65535, got {o.port}")
    if o.timeout <= 0:
        p.append("obs.timeout must be more than 0")
    if not o.facecam_source.strip():
        p.append("obs.facecam_source must not be empty")
    if not cfg.paths.replay_patterns:
        p.append("paths.replay_patterns needs at least one pattern, e.g. 'Replay *.mkv'")
    if w.poll_seconds <= 0:
        p.append("watch.poll_seconds must be more than 0")
    if w.stable_seconds < 0:
        p.append("watch.stable_seconds must be 0 or more")
    if w.debounce_seconds < 0:
        p.append("watch.debounce_seconds must be 0 or more")
    if w.min_bytes < 0:
        p.append("watch.min_bytes must be 0 or more")
    if c.length_seconds < 0:
        p.append("clip.length_seconds must be 0 (whole replay) or more")
    if c.max_seconds <= 0:
        p.append("clip.max_seconds must be more than 0")
    elif c.max_seconds > 180:
        p.append("clip.max_seconds above 180 will not be treated as a Short by YouTube")
    if c.layout not in {"auto", "stacked", "single", "blur"}:
        p.append(f"clip.layout must be auto, stacked, single or blur, got {c.layout!r}")
    if c.aspect_ratio not in {"9:16", "1:1"}:
        p.append(f"clip.aspect_ratio must be 9:16 or 1:1, got {c.aspect_ratio!r}")
    if not 0.2 <= c.gameplay_ratio <= 0.8:
        p.append(f"clip.gameplay_ratio must be between 0.2 and 0.8, got {c.gameplay_ratio}")
    if not 0 < c.fullscreen_threshold <= 1:
        p.append("clip.fullscreen_threshold must be between 0 and 1")
    if c.gameplay_zoom < 1:
        p.append("clip.gameplay_zoom must be 1.0 or more")
    if c.fallback_facecam and (
        len(c.fallback_facecam) != 4 or c.fallback_facecam[2] <= 0 or c.fallback_facecam[3] <= 0
    ):
        p.append("clip.fallback_facecam must be [x, y, width, height] with positive size, or []")
    if any(t < 1 for t in c.audio_tracks):
        p.append("clip.audio_tracks are numbered from 1 (OBS track 1 = 1)")
    if not 0 <= c.crf <= 51:
        p.append("clip.crf must be 0-51")
    if c.fps < 0:
        p.append("clip.fps must be 0 (keep source) or more")
    if y.privacy not in {"private", "unlisted", "public"}:
        p.append(f"youtube.privacy must be private, unlisted or public, got {y.privacy!r}")
    if y.max_attempts < 1:
        p.append("youtube.max_attempts must be at least 1")
    if y.limit_pause_hours <= 0:
        p.append("youtube.limit_pause_hours must be more than 0")
    if y.scheduler_token_file and not y.scheduler_client_secret_file:
        p.append(
            "youtube.scheduler_token_file requires youtube.scheduler_client_secret_file"
        )
    if y.shorts_max_videos < 0:
        p.append("youtube.shorts_max_videos must be 0 (unlimited) or more")
    if y.shorts_gap_hours <= 0:
        p.append("youtube.shorts_gap_hours must be more than 0")
    sources = y.shorts_transcript_sources
    if (not sources or len(set(sources)) != len(sources)
            or not set(sources) <= {"yt-dlp", "youtube_api"}):
        p.append("youtube.shorts_transcript_sources must list yt-dlp and/or youtube_api "
                 "once each, in the order to try them")
    if y.shorts_max_attempts < 1:
        p.append("youtube.shorts_max_attempts must be at least 1")
    if y.shorts_caption_wait_hours <= 0:
        p.append("youtube.shorts_caption_wait_hours must be more than 0")
    if y.ai_min_interval_seconds < 0:
        p.append("youtube.ai_min_interval_seconds must be 0 or more")
    if y.dry_run not in {"auto", "on", "off"}:
        p.append(f"youtube.dry_run must be auto, on or off, got {y.dry_run!r}")
    if y.ai_provider not in {"gemini", "claude", "gpt"}:
        p.append("youtube.ai_provider must be gemini, claude or gpt")
    if not y.ai_model.strip():
        p.append("youtube.ai_model must not be empty")
    try:
        date.fromisoformat(y.shorts_cutoff_date)
    except ValueError:
        p.append("youtube.shorts_cutoff_date must be an ISO date (YYYY-MM-DD)")
    try:
        start = time.fromisoformat(y.shorts_window_start)
        end = time.fromisoformat(y.shorts_window_end)
        if (start.isoformat(timespec="minutes") != y.shorts_window_start
                or end.isoformat(timespec="minutes") != y.shorts_window_end):
            p.append("youtube.shorts_window_start and shorts_window_end must use HH:MM")
        if y.shorts_window_enabled and start >= end:
            p.append("youtube.shorts_window_start must be earlier than shorts_window_end")
    except ValueError:
        p.append("youtube.shorts_window_start and shorts_window_end must use HH:MM")
    if not y.title_template.strip():
        p.append("youtube.title_template must not be empty")
    try:
        ZoneInfo(g.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        p.append(f"general.timezone {g.timezone!r} is not a known time zone (try Asia/Kolkata)")
    p.extend(_validate_ai_shorts(cfg.ai_shorts))
    if g.log_level.upper() not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        p.append("general.log_level must be DEBUG, INFO, WARNING or ERROR")
    return p


def _validate_ai_shorts(a: AiShortsConfig) -> list[str]:
    p: list[str] = []
    if a.process_when not in {"after_stream", "live"}:
        p.append("ai_shorts.process_when must be after_stream or live")
    if not 0.25 <= a.gap_hours <= 24:
        p.append("ai_shorts.gap_hours must be between 0.25 and 24")
    try:
        start, end = time.fromisoformat(a.window_start), time.fromisoformat(a.window_end)
        if start >= end:
            p.append("ai_shorts.window_start must be earlier than window_end")
    except ValueError:
        p.append("ai_shorts.window_start and window_end must use HH:MM")
    if not 15 <= a.min_lead_minutes <= 24 * 60:
        p.append("ai_shorts.min_lead_minutes must be between 15 and 1440")
    if not a.whisper_model.strip():
        p.append("ai_shorts.whisper_model must not be empty")
    if a.whisper_device not in {"auto", "cuda", "cpu"}:
        p.append("ai_shorts.whisper_device must be auto, cuda or cpu")
    if a.mic_track < 0 or a.game_track < 0 or max(a.mic_track, a.game_track) > 6:
        p.append("ai_shorts.mic_track and game_track are OBS tracks 1-6, or 0 for none")
    if a.mic_track and a.mic_track == a.game_track:
        p.append("ai_shorts.mic_track and game_track must be different OBS tracks")
    if not -90 <= a.quiet_db <= -10:
        p.append("ai_shorts.quiet_db must be between -90 and -10")
    if not 0.5 <= a.silence_seconds <= 10:
        p.append("ai_shorts.silence_seconds must be between 0.5 and 10")
    if a.max_attempts < 1:
        p.append("ai_shorts.max_attempts must be at least 1")
    return p


def example_toml() -> str:
    """The commented example config shipped as config.example.toml."""
    return (Path(__file__).parent / "data" / "config.example.toml").read_text(encoding="utf-8")
