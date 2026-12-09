from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from stream_clipper.log import LOGGER_NAME, teardown_logging

FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None or shutil.which("ffprobe") is None,
                                  reason="ffmpeg/ffprobe not installed")


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Every test gets its own app folder and cwd, no STREAMCLIPPER_* env vars, and
    a clean logger afterwards so handlers never leak between tests."""
    for key in list(os.environ):
        if key.startswith("STREAMCLIPPER_"):
            monkeypatch.delenv(key, raising=False)
    home = tmp_path / "apphome"
    monkeypatch.setenv("STREAMCLIPPER_HOME", str(home))
    monkeypatch.setitem(sys.modules, "winotify", None)  # never show real toasts in tests
    monkeypatch.setattr("stream_clipper.run_lock._sleep", lambda _seconds: None)  # no real waits
    # A developer's own copy of Shortlark's Google client must not change test results.
    monkeypatch.setattr("stream_clipper.shortlark_service.BUILTIN_CLIENT_FILE",
                        tmp_path / "no-builtin-client.json")
    monkeypatch.delenv("SHORTLARK_SERVICE_URL", raising=False)
    # Never query or change the real Windows Task Scheduler.
    monkeypatch.setattr("stream_clipper.automation._schtasks", lambda _args, _runner: None)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    yield home
    teardown_logging()
    lg = logging.getLogger(LOGGER_NAME)
    assert not [h for h in lg.handlers if getattr(h, "_stream_clipper_handler", False)]


# ---------------------------------------------------------------------------
# Fake OBS with real numbers: 1920x1080 canvas, "Dslr" capture card 1920x1080 scaled 0.286
# ---------------------------------------------------------------------------
CAM = {"sourceWidth": 1920.0, "sourceHeight": 1080.0, "scaleX": 0.286, "scaleY": 0.286,
       "rotation": 0.0, "alignment": 5, "boundsType": "OBS_BOUNDS_NONE", "boundsAlignment": 0,
       "boundsWidth": 0.0, "boundsHeight": 0.0, "cropLeft": 0, "cropRight": 0, "cropTop": 0,
       "cropBottom": 0, "cropToBounds": False}
GAME = {**CAM, "scaleX": 1.0, "scaleY": 1.0, "positionX": 0.0, "positionY": 0.0}


def cam(**kw: Any) -> dict[str, Any]:
    return {**CAM, **kw}


def item(name: str, item_id: int, enabled: bool = True, **kw: Any) -> dict[str, Any]:
    return {"sourceName": name, "sceneItemId": item_id, "sceneItemEnabled": enabled,
            "isGroup": kw.pop("isGroup", False), "sourceType": kw.pop(
                "sourceType", "OBS_SOURCE_TYPE_INPUT"), "inputKind": "dshow_input", **kw}


SCENES: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {
    "Gameplay": [(item("Game Capture", 1), GAME),
                 (item("Dslr", 2), cam(positionX=1350.0, positionY=750.0))],
    "Mirrored": [(item("Game Capture", 1), GAME),
                 (item("Dslr", 2), cam(positionX=1900.0, positionY=750.0, scaleX=-0.286))],
    "Offcanvas": [(item("Dslr", 2), cam(positionX=1500.0, positionY=900.0))],
    "Talking": [(item("Dslr", 2), cam(positionX=0.0, positionY=0.0, scaleX=1.0, scaleY=1.0))],
    "Centered": [(item("Dslr", 2), cam(positionX=960.0, positionY=540.0, alignment=0,
                                       scaleX=0.5, scaleY=0.5))],
    "BottomRight": [(item("Dslr", 2), cam(positionX=1920.0, positionY=1080.0, alignment=10))],
    "MirroredRight": [(item("Dslr", 2), cam(positionX=1300.0, positionY=750.0, alignment=6,
                                            scaleX=-0.286))],
    "Hidden": [(item("Game Capture", 1), GAME), (item("Dslr", 2, enabled=False),
                                                 cam(positionX=1350.0, positionY=750.0))],
    "NoCam": [(item("Game Capture", 1), GAME)],
    "Cropped": [(item("Dslr", 2), cam(positionX=100.0, positionY=100.0, cropLeft=240,
                                      cropRight=240))],
    "Rotated180": [(item("Dslr", 2), cam(positionX=1900.0, positionY=1060.0, rotation=180.0))],
    "Bounded": [(item("Dslr", 2), cam(positionX=1400.0, positionY=700.0, scaleX=1.0,
                                      scaleY=1.0, boundsType="OBS_BOUNDS_SCALE_INNER",
                                      boundsWidth=500.0, boundsHeight=360.0,
                                      boundsAlignment=0))],
    "Nested": [(item("Game Capture", 1), GAME),
               (item("Cam Scene", 3, sourceType="OBS_SOURCE_TYPE_SCENE"),
                {**GAME, "positionX": 960.0, "scaleX": 0.5, "scaleY": 0.5})],
    "Cam Scene": [(item("Dslr", 7), cam(positionX=100.0, positionY=100.0))],
    "Grouped": [(item("Game Capture", 1), GAME),
                (item("CamGroup", 4, isGroup=True, sourceType="OBS_SOURCE_TYPE_SCENE"),
                 {**GAME, "sourceWidth": 600.0, "sourceHeight": 340.0, "positionX": 40.0,
                  "positionY": 700.0})],
    "CamGroup": [(item("Dslr", 9), cam(positionX=10.0, positionY=10.0))],
    "NestedHidden": [(item("Cam Scene", 3, enabled=False,
                           sourceType="OBS_SOURCE_TYPE_SCENE"), GAME)],
}


class FakeObs:
    """Mimics obsws_python.ReqClient responses (snake_case attributes)."""

    def __init__(self, scene: str = "Gameplay", record_dir: str = "C:/Videos",
                 replay_active: bool = True, rb_seconds: str = "30", fail: Exception | None = None,
                 streaming: bool = False, recording: bool = False):
        self.scene = scene
        self.streaming, self.recording = streaming, recording
        self.record_dir = record_dir
        self.replay_active = replay_active
        self.rb_seconds = rb_seconds
        self.fail = fail
        self.calls: list[str] = []
        self.disconnected = False

    def _check(self, name: str) -> None:
        self.calls.append(name)
        if self.fail is not None:
            raise self.fail

    def get_version(self):
        self._check("version")
        return SimpleNamespace(obs_version="31.0.0", obs_web_socket_version="5.5.0")

    def get_video_settings(self):
        self._check("video")
        return SimpleNamespace(base_width=1920, base_height=1080, output_width=1920,
                               output_height=1080, fps_numerator=60, fps_denominator=1)

    def get_current_program_scene(self):
        self._check("scene")
        return SimpleNamespace(current_program_scene_name=self.scene, scene_name=self.scene)

    def get_scene_list(self):
        self._check("scene_list")
        return SimpleNamespace(scenes=[{"sceneName": n, "sceneIndex": i}
                                       for i, n in enumerate(SCENES)])

    def _list(self, name: str):
        if name not in SCENES:
            from obsws_python.error import OBSSDKRequestError
            raise OBSSDKRequestError("GetSceneItemList", 600, "No source was found")
        return SimpleNamespace(scene_items=[dict(it) for it, _t in SCENES[name]])

    def get_scene_item_list(self, name: str):
        self._check("items")
        return self._list(name)

    def get_group_scene_item_list(self, name: str):
        self._check("group_items")
        return self._list(name)

    def get_scene_item_transform(self, scene_name: str, item_id: int):
        self._check("transform")
        for it, t in SCENES[scene_name]:
            if it["sceneItemId"] == item_id:
                return SimpleNamespace(scene_item_transform=dict(t))
        raise KeyError(item_id)

    def get_record_directory(self):
        self._check("record_dir")
        return SimpleNamespace(record_directory=self.record_dir)

    def get_replay_buffer_status(self):
        self._check("rb_status")
        return SimpleNamespace(output_active=self.replay_active)

    def get_stream_status(self):
        self._check("stream_status")
        return SimpleNamespace(output_active=self.streaming)

    def get_record_status(self):
        self._check("record_status")
        return SimpleNamespace(output_active=self.recording)

    def get_profile_parameter(self, category: str, name: str):
        self._check("profile")
        if (category, name) == ("Output", "Mode"):
            return SimpleNamespace(parameter_value="Advanced", default_parameter_value="Simple")
        if (category, name) == ("AdvOut", "RecRBTime"):
            return SimpleNamespace(parameter_value=self.rb_seconds)
        return SimpleNamespace(parameter_value=None)

    def get_input_list(self, kind: str | None = None):
        self._check("inputs")
        return SimpleNamespace(inputs=[{"inputName": "Dslr"}, {"inputName": "Game Capture"},
                                       {"inputName": "Mic"}])

    def disconnect(self) -> None:
        self.disconnected = True


@pytest.fixture
def fake_obs():
    return FakeObs


# ---------------------------------------------------------------------------
# Real media made with FFmpeg
# ---------------------------------------------------------------------------
def make_replay(path: Path, seconds: float = 4, size: str = "1920x1080", tracks: int = 2,
                fps: int = 30) -> Path:
    assert FFMPEG
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
           f"testsrc2=size={size}:rate={fps}:duration={seconds}"]
    for i in range(tracks):
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={440 * (i + 1)}:duration={seconds}"]
    cmd += ["-map", "0:v"]
    for i in range(tracks):
        cmd += ["-map", f"{i + 1}:a"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if tracks:
        cmd += ["-c:a", "aac"]
    cmd += [str(path)]
    subprocess.run(cmd, check=True)
    return path


@pytest.fixture(scope="session")
def replay_file(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if FFMPEG is None:
        pytest.skip("ffmpeg not installed")
    d = tmp_path_factory.mktemp("media")
    return make_replay(d / "Replay 2026-11-30 22-15-03.mkv")
