"""`shortlark doctor`: check everything and say what to fix, in plain words."""

from __future__ import annotations

import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from stream_clipper import paths
from stream_clipper.config import Config
from stream_clipper.ffmpeg import find_ffmpeg, find_ffprobe, has_encoder, version
from stream_clipper.obs import ObsError, ObsSession
from stream_clipper.queue_db import UploadQueue
from stream_clipper.uploader import KEY_AUTH_PAUSED, KEY_LIMIT_REASON, KEY_LIMIT_UNTIL
from stream_clipper.youtube import (
    ClientSecretError,
    YouTubeClient,
    YouTubeError,
    check_client_secret,
    load_credentials,
    token_meta,
)

OK, WARN, FAIL = "OK", "WARN", "FAIL"


@dataclass
class Check:
    name: str
    status: str
    detail: str

    def line(self) -> str:
        tag = {OK: "[ OK ]", WARN: "[WARN]", FAIL: "[FAIL]"}[self.status]
        return f"{tag} {self.name}: {self.detail}"


def _writable(folder: Path) -> bool:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=folder, prefix=".sc-write-test-")
        os.close(fd)
        os.unlink(name)
        return True
    except OSError:
        return False


def run_checks(cfg: Config, obs: ObsSession | None = None, check_youtube_online: bool = True,
               queue: UploadQueue | None = None) -> list[Check]:
    checks: list[Check] = []
    add = checks.append

    # FFmpeg + encoder
    ff = find_ffmpeg(cfg.paths.ffmpeg)
    if ff is None:
        add(Check("FFmpeg", FAIL, "not found. Run 'shortlark setup' (installs it with "
                  "winget) or set paths.ffmpeg."))
    else:
        add(Check("FFmpeg", OK, f"{ff} ({version(ff)[:60]})"))
        if find_ffprobe(ff) is None:
            add(Check("ffprobe", FAIL, f"not found next to {ff}"))
        enc_ok = has_encoder(ff, cfg.clip.encoder)
        enc_text = "available" if enc_ok else "is NOT available in this FFmpeg build"
        add(Check("Encoder", OK if enc_ok else FAIL, f"{cfg.clip.encoder} {enc_text}"))

    # Folders
    add(Check("App folder", OK if _writable(paths.app_dir()) else FAIL, str(paths.app_dir())))

    # OBS
    obs = obs or ObsSession.from_config(cfg)
    replay_dir: Path | None = Path(cfg.paths.replay_dir) if cfg.paths.replay_dir else None
    try:
        add(Check("OBS connection", OK, obs.version()))
        obs_ok = True
    except ObsError as exc:
        add(Check("OBS connection", FAIL, str(exc)))
        obs_ok = False
    if obs_ok:
        if replay_dir is None:
            try:
                replay_dir = Path(obs.record_directory())
            except ObsError as exc:
                add(Check("Recording Path", FAIL, str(exc)))
        snap = obs.snapshot()
        if not snap.ok:
            add(Check("Facecam", FAIL, snap.error or "unknown error"))
        elif snap.facecam_visible:
            layout = f"single {cfg.clip.aspect_ratio}" if snap.coverage >= \
                cfg.clip.fullscreen_threshold \
                else "stacked"
            add(Check("Facecam", OK, f"{snap.describe()} -> {layout} layout"))
        else:
            fb = "the fallback crop" if cfg.clip.fallback_facecam else "a centre crop"
            add(Check("Facecam", WARN,
                      f"'{cfg.obs.facecam_source}' is not visible in live scene "
                      f"'{snap.scene}'. Clips from this scene will use {fb}. Use "
                      "'shortlark sources' to see the exact source names."))
        try:
            active = obs.replay_buffer_active()
            add(Check("Replay buffer", OK if active else WARN,
                      "running" if active else "NOT running. Click 'Start Replay Buffer' in "
                      "OBS (or tick 'Automatically start replay buffer when streaming')."))
        except ObsError as exc:
            add(Check("Replay buffer", WARN, str(exc)))
        rb = obs.replay_buffer_seconds()
        if rb:
            eff = rb if cfg.clip.length_seconds <= 0 else min(rb, cfg.clip.length_seconds)
            if eff > cfg.clip.max_seconds:
                add(Check("Clip length", WARN,
                          f"replay buffer is {rb}s; clips are capped at "
                          f"{cfg.clip.max_seconds:.0f}s (the Shorts limit), keeping the "
                          "last part."))
            else:
                add(Check("Clip length", OK, f"replay buffer {rb}s -> clips of about {eff:.0f}s"))
        else:
            add(Check("Clip length", WARN, "could not read the replay buffer length from OBS"))

    if replay_dir is not None:
        if replay_dir.is_dir():
            add(Check("Replay folder", OK, str(replay_dir)))
        else:
            add(Check("Replay folder", FAIL, f"{replay_dir} does not exist"))
        out = cfg.output_dir_for(replay_dir)
        add(Check("Output folder", OK if _writable(out) else FAIL, str(out)))
    elif not obs_ok:
        add(Check("Replay folder", WARN, "unknown until OBS is reachable (or set "
                  "paths.replay_dir)"))

    # YouTube
    if not cfg.youtube.enabled:
        add(Check("YouTube", WARN, "uploads are turned off (youtube.enabled = false)"))
    else:
        try:
            check_client_secret(cfg.client_secret_path())
            add(Check("client_secret.json", OK,
                      f"Desktop app client at {cfg.client_secret_path()}"))
        except ClientSecretError as exc:
            add(Check("client_secret.json", FAIL, str(exc)))
        tp = cfg.token_path()
        meta = token_meta(tp)
        from stream_clipper.shortlark_service import client_id_of

        expected_client = client_id_of(cfg.client_secret_path())
        if not tp.is_file():
            add(Check("YouTube login", FAIL, "not logged in. Run: shortlark youtube-login"))
        elif expected_client and client_id_of(tp) != expected_client:
            add(Check("YouTube login", FAIL, "made with a different Google app (an earlier "
                      "version). Run: shortlark youtube-login"))
        elif check_youtube_online:
            try:
                ch = YouTubeClient(load_credentials(tp)).channel()
                st = OK
                detail = f"channel '{ch['title']}'"
                exp = cfg.youtube.expected_channel
                if exp and ch["title"].strip().lower() != exp.strip().lower():
                    st, detail = WARN, detail + f" but expected '{exp}'. Run youtube-login again."
                add(Check("YouTube login", st, detail))
            except YouTubeError as exc:
                add(Check("YouTube login", FAIL, str(exc)))
        else:
            add(Check("YouTube login", OK, f"token saved ({meta.get('channel_title', '?')})"))
        exp_at = meta.get("refresh_token_expires_at")
        if exp_at:
            days = (float(exp_at) - time.time()) / 86400
            add(Check("Login expiry", WARN,
                      f"this login expires in {max(days, 0):.1f} days (OAuth app in 'Testing' "
                      "mode). Publish the app to 'In production' to stop this."))

    # Queue
    own_queue = queue is None
    q = queue or UploadQueue(paths.queue_db())
    try:
        c = q.counts()
        detail = (f"{c['pending']} pending, {c['uploading']} uploading, {c['done']} done, "
                  f"{c['failed']} failed")
        st = WARN if c["failed"] else OK
        until = q.get_state(KEY_LIMIT_UNTIL)
        if until and float(until) > time.time():
            st = WARN
            detail += (f"; paused ({q.get_state(KEY_LIMIT_REASON)}) for another "
                       f"{(float(until) - time.time()) / 3600:.1f} h")
        if q.get_state(KEY_AUTH_PAUSED):
            st = WARN
            detail += "; paused until you run youtube-login"
        add(Check("Upload queue", st, detail))
    finally:
        if own_queue:
            q.close()
    return checks


def print_report(checks: list[Check]) -> int:
    for c in checks:
        print(c.line())
    fails = sum(c.status == FAIL for c in checks)
    warns = sum(c.status == WARN for c in checks)
    print()
    if fails:
        print(f"{fails} problem(s) to fix, {warns} warning(s).")
        return 1
    print(f"All good{f' ({warns} warning(s))' if warns else ''}.")
    return 0
