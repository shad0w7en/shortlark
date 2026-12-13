"""What the window shows and lets you control by hand: every Short and where it is, the
upload queue, and pausing uploads. Mixed into DesktopApi, so the page reaches these as
window.pywebview.api.*.

Rules kept here: nothing uploads without the user's approval, nothing on YouTube is changed,
and a clip that is uploading or uploaded is never touched.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from stream_clipper.log import get_logger

log = get_logger("desktop")

STATUSES = ("review", "pending", "uploading", "done", "failed", "discarded")


def _when(value: float | str | None) -> str:
    from stream_clipper.desktop_api import _when as when

    return when(value)


class ControlApi:
    """Needs DesktopApi's _uploads, _clock, _engine, _safe_cfg, _watch_status, open_clip
    and upload_now."""

    # ------------------------------------------------------------ every Short
    def history(self, status: str = "", query: str = "", limit: int = 200) -> dict[str, Any]:
        from stream_clipper.desktop_api import _clip_step, _json_state
        from stream_clipper.queue_db import KEY_UPLOAD_PROGRESS

        status = status if status in STATUSES else ""
        now = self._clock()
        with self._uploads() as uploads:
            jobs = uploads.history(status, str(query or "")[:100], max(1, min(int(limit), 500)))
            counts = uploads.counts()
            progress = _json_state(uploads.get_state(KEY_UPLOAD_PROGRESS)) or {}
        items = []
        for job in jobs:
            percent = int(progress.get("percent", 0)) if progress.get("job_id") == job.id \
                else None
            step, level = _clip_step(job, percent, now)
            file_exists = Path(job.clip_path).is_file()
            items.append({
                "job_id": job.id, "title": job.title, "status": job.status, "step": step,
                "level": level, "made": _when(job.created_at), "updated": _when(job.updated_at),
                "file_name": Path(job.clip_path).name,
                "file_exists": file_exists,
                "privacy": job.final_privacy or job.privacy,
                "publish_at": _when(job.publish_at) if job.publish_at else "",
                "attempts": job.attempts, "error": job.last_error or "",
                "video_id": job.video_id or "",
                "can": {
                    "review": job.status == "review",
                    "upload_now": job.status in ("pending", "failed"),
                    "back_to_review": job.status in ("pending", "failed") or (
                        job.status == "discarded" and file_exists),
                    "remove": job.status == "failed",
                    "delete": job.status != "uploading",
                    "studio": bool(job.video_id),
                },
            })
        return {"items": items, "counts": counts}

    def clip_action(self, job_id: int, action: str, delete_file: bool = False
                    ) -> dict[str, Any]:
        """Hand controls for one clip in the upload list."""
        job_id = int(job_id)
        if action == "upload_now":
            return self.upload_now(job_id)
        if action == "watch":
            return self.open_clip(job_id)
        if action == "delete":
            return self._delete_clip(job_id, bool(delete_file))
        with self._uploads() as uploads:
            if action == "back_to_review":
                ok = uploads.back_to_review(job_id)
                message = ("Back in Review. It won't upload until you approve it again."
                           if ok else "Only a clip waiting to upload, one that failed or one "
                           "you discarded can go back to Review.")
            elif action == "remove":
                ok = uploads.discard(job_id, also_failed=True)
                message = ("Removed from the list. Nothing was uploaded; the file is kept."
                           if ok else "Only a clip that failed to upload can be removed.")
            else:
                return {"ok": False, "message": "Unknown action."}
        if ok:
            log.info("step=%s job=%s Done by the user.", action, job_id)
        return {"ok": ok, "message": message}

    def _delete_clip(self, job_id: int, delete_file: bool) -> dict[str, Any]:
        """Forget a clip from the list and, when asked, delete the Short's own .mp4.
        Never the replay it came from, and never anything on YouTube."""
        with self._uploads() as uploads:
            job = uploads.delete(job_id)
        if job is None:
            return {"ok": False, "message": "It can't be deleted while it is uploading. "
                    "Try again when the upload has finished."}
        note = " The video on YouTube is not touched." if job.video_id else ""
        clip = Path(job.clip_path)
        file_note = " The file is kept."
        if delete_file and clip.suffix.lower() == ".mp4" and clip.is_file():
            try:
                clip.unlink()
                file_note = " The file was deleted."
            except OSError as exc:
                file_note = f" The file could not be deleted ({exc.strerror or exc})."
        log.info("step=delete job=%s Deleted by the user (file %s).", job_id,
                 "deleted" if file_note == " The file was deleted." else "kept")
        return {"ok": True, "message": f"Deleted from the list.{file_note}{note}"}

    def pause_uploads(self, paused: bool) -> dict[str, Any]:
        from stream_clipper.queue_db import KEY_USER_PAUSED

        with self._uploads() as uploads:
            uploads.set_state(KEY_USER_PAUSED, "1" if paused else None)
        log.info("step=pause Uploads %s by the user.", "paused" if paused else "resumed")
        if not paused and self._engine is not None:
            self._engine.uploader.wake()
        return {"ok": True, "message": "Uploads paused. Approved Shorts wait until you resume."
                if paused else "Uploads resumed."}

    # ------------------------------------------------------------ status
    def status(self) -> dict[str, Any]:
        """Everything that is going on, for the status panel."""
        from stream_clipper.desktop_api import _json_state
        from stream_clipper.queue_db import KEY_UPLOAD_PROGRESS, KEY_USER_PAUSED
        from stream_clipper.uploader import (
            KEY_AUTH_PAUSED,
            KEY_LIMIT_REASON,
            KEY_LIMIT_UNTIL,
            limit_reason_text,
        )

        now = self._clock()
        cfg = self._safe_cfg()
        with self._uploads() as uploads:
            counts = uploads.counts()
            state = {k: uploads.get_state(k) for k in (
                KEY_USER_PAUSED, KEY_AUTH_PAUSED, KEY_LIMIT_UNTIL, KEY_LIMIT_REASON,
                KEY_UPLOAD_PROGRESS)}
        limit_until = float(state[KEY_LIMIT_UNTIL] or 0)
        if state[KEY_USER_PAUSED]:
            uploads_text, uploads_level = "Paused by you", "warn"
        elif state[KEY_AUTH_PAUSED]:
            uploads_text, uploads_level = "Paused: sign in to YouTube again", "bad"
        elif limit_until > now:
            uploads_text = (f"Paused until {_when(limit_until)}: "
                            f"{limit_reason_text(state[KEY_LIMIT_REASON])}")
            uploads_level = "warn"
        elif not cfg.youtube.enabled:
            uploads_text, uploads_level = "Turned off in Settings", "warn"
        else:
            uploads_text, uploads_level = "Ready", "good"
        return {
            "clipper": {"on": self._engine is not None, "text": self._watch_status},
            "uploads": {"text": uploads_text, "level": uploads_level,
                        "paused_by_you": bool(state[KEY_USER_PAUSED]),
                        "progress": _json_state(state[KEY_UPLOAD_PROGRESS]),
                        "counts": counts},
        }
