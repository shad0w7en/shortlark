"""Replay file + OBS snapshot -> finished Short, waiting in Review for the user's approval."""

from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from stream_clipper import captions
from stream_clipper.config import Config
from stream_clipper.ffmpeg import (
    FfmpegError,
    ProbeInfo,
    clip_window,
    encode,
    find_ffmpeg,
    find_ffprobe,
    probe,
)
from stream_clipper.layout import LayoutPlan, plan_layout
from stream_clipper.log import get_logger
from stream_clipper.obs import ObsSnapshot
from stream_clipper.queue_db import DRAFT_NONE, DRAFT_WAITING, UploadQueue
from stream_clipper.titles import build_metadata

log = get_logger("clipper")

MIN_DURATION = 1.0


class ClipError(Exception):
    pass


@dataclass
class ClipResult:
    output: Path
    plan: LayoutPlan
    info: ProbeInfo
    seconds: float
    job_id: int | None = None
    title: str | None = None


def output_name(replay: Path, when: datetime) -> str:
    stem = re.sub(r"^Replay\s*", "", replay.stem).strip()
    if not stem:
        stem = when.strftime("%Y-%m-%d %H-%M-%S")
    return f"Short {stem}.mp4"


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for i in range(2, 1000):
        cand = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not cand.exists():
            return cand
    raise ClipError(f"Too many files named like {path.name}")


class Clipper:
    def __init__(self, cfg: Config, queue: UploadQueue | None = None):
        self.cfg = cfg
        self.queue = queue
        ff = find_ffmpeg(cfg.paths.ffmpeg)
        if ff is None:
            raise ClipError("FFmpeg was not found. Run 'shortlark setup' to install it "
                            "(winget install Gyan.FFmpeg), or set paths.ffmpeg.")
        fp = find_ffprobe(ff)
        if fp is None:
            raise ClipError(f"ffprobe was not found next to {ff}.")
        self.ffmpeg, self.ffprobe = ff, fp
        self._count_day: str | None = None
        self._count = 0

    def _next_number(self, when: datetime) -> int:
        day = when.strftime("%Y-%m-%d")
        if day != self._count_day:
            self._count_day, self._count = day, 0
        self._count += 1
        return self._count

    def process(self, replay: Path, snapshot: ObsSnapshot | None, output_dir: Path,
                upload: bool | None = None) -> ClipResult:
        cfg = self.cfg
        if not replay.exists():
            twins = [p for p in replay.parent.glob(f"{replay.stem}.*") if p.suffix.lower() in
                     (".mp4", ".mkv", ".mov", ".flv")]
            if not twins:
                raise ClipError(f"{replay.name} disappeared before it could be clipped.")
            log.info("%s was remuxed; using %s", replay.name, twins[0].name)
            replay = twins[0]
        try:
            info = probe(self.ffprobe, replay)
        except FfmpegError as exc:
            raise ClipError(f"{replay.name} looks corrupt or unfinished: {exc}") from None
        if info.duration < MIN_DURATION or info.width <= 0 or info.height <= 0:
            raise ClipError(f"{replay.name} is too short or has no picture "
                            f"({info.duration:.1f}s, {info.width}x{info.height}).")
        plan = plan_layout(snapshot, info.width, info.height, cfg.clip)
        log.info("Layout for %s: %s (%s)", replay.name, plan.kind, plan.reason)
        when = datetime.fromtimestamp(snapshot.taken_at if snapshot else replay.stat().st_mtime,
                                      cfg.tz)
        dst = unique_path(output_dir / output_name(replay, when))
        start, length = clip_window(info.duration, cfg.clip)

        workdir = Path(tempfile.mkdtemp(prefix="streamclipper-"))
        try:
            subs = None
            if cfg.clip.captions:
                subs = captions.make_captions(self.ffmpeg, replay, start, length, workdir,
                                              cfg.clip.captions_model,
                                              cfg.clip.captions_language,
                                              tracks=cfg.clip.audio_tracks,
                                              audio_streams=info.audio_streams)
            encode(self.ffmpeg, replay, dst, plan, cfg.clip, info, subs)
        except FfmpegError as exc:
            raise ClipError(f"Encoding {replay.name} failed: {exc}") from None
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        log.info("Saved %s (%.1fs)", dst.name, length)

        result = ClipResult(dst, plan, info, length)
        do_upload = cfg.youtube.enabled if upload is None else upload
        if do_upload and self.queue is not None:
            meta = build_metadata(cfg.youtube, when, snapshot.scene if snapshot else None,
                                  self._next_number(when))
            draft = DRAFT_WAITING if cfg.youtube.ai_titles else DRAFT_NONE
            result.job_id = self.queue.add(dst, meta.title, meta.description, meta.tags,
                                           cfg.youtube.privacy, draft_status=draft)
            result.title = meta.title
            log.info("Short #%d is ready for review (nothing is uploaded until you approve "
                     "it): %s", result.job_id, meta.title)

        if cfg.clip.delete_source_after_clip:
            try:
                replay.unlink()
                log.info("Deleted source replay %s", replay.name)
            except OSError as exc:
                log.warning("Could not delete %s: %s", replay.name, exc)
        return result
