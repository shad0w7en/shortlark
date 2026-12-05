"""Tray app (pystray dummy backend) and the YouTube client against a mocked HTTP layer."""

from __future__ import annotations

import json
import threading
import time

import pytest
from googleapiclient.discovery import build
from googleapiclient.http import HttpMockSequence

from stream_clipper.shorts_scheduler_queue import ShortsSchedulerQueue
from stream_clipper.youtube import LIMIT, YouTubeClient, YouTubeError


def mocked_client(responses) -> YouTubeClient:
    client = YouTubeClient.__new__(YouTubeClient)
    client._yt = build("youtube", "v3", http=HttpMockSequence(responses),
                       developerKey="test", static_discovery=True)
    return client


def test_upload_resumable_flow(tmp_path):
    clip = tmp_path / "Short.mp4"
    clip.write_bytes(b"\0" * 2048)
    client = mocked_client([
        ({"status": "200", "location": "https://upload.example/session"}, ""),
        ({"status": "200"}, json.dumps({"id": "vid42", "status": {"privacyStatus": "private"}})),
    ])
    res = client.upload(clip, "Title", "Desc", ["a"], "private")
    assert res.video_id == "vid42" and res.privacy == "private"


def test_upload_limit_error_classified(tmp_path):
    clip = tmp_path / "Short.mp4"
    clip.write_bytes(b"\0" * 10)
    body = json.dumps({"error": {"code": 400, "message": "limit",
                                 "errors": [{"reason": "uploadLimitExceeded"}]}})
    client = mocked_client([({"status": "400"}, body)])
    with pytest.raises(YouTubeError) as ei:
        client.upload(clip, "T", "D", [], "private")
    assert ei.value.kind == LIMIT


def test_channel_lookup():
    client = mocked_client([({"status": "200"}, json.dumps(
        {"items": [{"id": "UC123", "snippet": {"title": "Example Gaming Channel"}}]}))])
    assert client.channel() == {"id": "UC123", "title": "Example Gaming Channel"}


def test_channel_missing_explained():
    client = mocked_client([({"status": "200"}, json.dumps({"items": []}))])
    with pytest.raises(YouTubeError) as ei:
        client.channel()
    assert "brand account" in str(ei.value)


def test_gui_shorts_history_formats_retry_status_and_events(tmp_path):
    queue = ShortsSchedulerQueue(tmp_path / "shorts-scheduler.sqlite3")
    try:
        queue.discover(
            [{"id": "video123", "snippet": {"publishedAt": "2026-12-01T10:00:00Z"}}],
            now=100,
        )
        queue.mark_retry(
            "video123", 120, "No transcript returned.", 1, 1,
            "no_caption_retry_scheduled", now=101,
        )

        from stream_clipper.app_actions import format_shorts_history as _format_shorts_history

        text = _format_shorts_history(queue, "video123")
        all_jobs = _format_shorts_history(queue)

        assert "new Shorts first" in text
        assert "video123  retry" in text
        assert "empty_attempts=1" in text
        assert "no_caption_retry_scheduled" in text
        assert "retry=1" in all_jobs
    finally:
        queue.close()


def test_tray_menu_and_wait_for_obs(monkeypatch):
    monkeypatch.setenv("PYSTRAY_BACKEND", "dummy")  # must be set before pystray is imported
    pytest.importorskip("pystray")
    pytest.importorskip("PIL")
    monkeypatch.setenv("STREAMCLIPPER_OBS_PORT", "1")  # nothing listens there
    monkeypatch.setenv("STREAMCLIPPER_OBS_TIMEOUT", "0.1")
    from stream_clipper.gui import TrayApp

    app = TrayApp()
    labels = [i.text if isinstance(i.text, str) else i.text(i) for i in app.icon.menu.items]
    assert "Start watching" in labels and "Check setup (doctor)" in labels
    t = threading.Thread(target=app._start, daemon=True)
    t.start()
    for _ in range(50):
        if app.status == "Waiting for OBS...":
            break
        time.sleep(0.05)
    assert app.status == "Waiting for OBS..."
    app.toggle()  # cancels the wait
    t.join(10)
    assert app.status == "Stopped" and not t.is_alive()


@pytest.mark.parametrize("track_kind", ["ASR", "asr"])
def test_auto_transcript_accepts_asr_track_kind_in_any_case(track_kind):
    listing = {"items": [
        {"id": "manual", "snippet": {"trackKind": "standard", "language": "en",
                                     "status": "serving"}},
        {"id": "auto", "snippet": {"trackKind": track_kind, "language": "hi",
                                   "status": "serving"}},
    ]}
    vtt = "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nnamaste"
    client = mocked_client([
        ({"status": "200"}, json.dumps(listing)),
        ({"status": "200"}, vtt),
    ])

    assert client.auto_transcript("video") == (vtt, "hi")
