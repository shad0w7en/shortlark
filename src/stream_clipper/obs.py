"""Talk to OBS over WebSocket v5 (obsws-python) and take layout snapshots.

All errors come back as plain sentences (ObsError); obsws-python's own traceback logging
is silenced in log.silence_third_party().
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from stream_clipper.geometry import Box, ItemTransform, map_source_box, visible_fraction
from stream_clipper.log import get_logger, silence_third_party

log = get_logger("obs")

MIN_VISIBLE_PX = 16  # a cam smaller than this on either side counts as hidden


class ObsError(Exception):
    """A plain-language OBS problem."""


class ObsLike(Protocol):  # the subset of obsws_python.ReqClient we use
    def get_version(self) -> Any: ...
    def get_video_settings(self) -> Any: ...
    def get_current_program_scene(self) -> Any: ...
    def get_scene_list(self) -> Any: ...
    def get_scene_item_list(self, name: str) -> Any: ...
    def get_group_scene_item_list(self, name: str) -> Any: ...
    def get_scene_item_transform(self, scene_name: str, item_id: int) -> Any: ...
    def get_record_directory(self) -> Any: ...
    def get_replay_buffer_status(self) -> Any: ...
    def get_stream_status(self) -> Any: ...
    def get_record_status(self) -> Any: ...
    def get_profile_parameter(self, category: str, name: str) -> Any: ...
    def get_input_list(self, kind: str | None = None) -> Any: ...
    def disconnect(self) -> None: ...


def explain(exc: BaseException, host: str = "localhost", port: int = 4455) -> str:
    """Turn any OBS/websocket exception into one plain sentence."""
    name = type(exc).__name__
    text = str(exc)
    if isinstance(exc, ConnectionRefusedError) or "refused" in text.lower():
        return (f"OBS is not reachable at {host}:{port}. Is OBS running, and is "
                "Tools > WebSocket Server Settings > Enable WebSocket server ticked?")
    if "timed out" in text.lower() or "Timeout" in name:
        return f"OBS at {host}:{port} did not answer in time."
    if "auth" in text.lower() or "4009" in text or "Authentication" in text:
        return "OBS rejected the WebSocket password. Check STREAMCLIPPER_OBS_PASSWORD in .env."
    if name == "OBSSDKRequestError":
        code = getattr(exc, "code", "?")
        req = getattr(exc, "req_name", "request")
        if code == 600:
            return f"OBS says the requested item was not found ({req})."
        return f"OBS refused {req} (code {code})."
    if isinstance(exc, OSError):
        return f"Could not connect to OBS at {host}:{port}: {exc.strerror or text}."
    return f"OBS error: {text or name}"


def connect(host: str, port: int, password: str, timeout: float) -> ObsLike:
    silence_third_party()
    try:
        import obsws_python as obs
    except ImportError as exc:  # pragma: no cover
        raise ObsError("The obsws-python package is not installed.") from exc
    try:
        return obs.ReqClient(host=host, port=port, password=password, timeout=timeout)
    except Exception as exc:
        raise ObsError(explain(exc, host, port)) from None


def _get(resp: Any, *names: str, default: Any = None) -> Any:
    for n in names:
        if isinstance(resp, dict) and n in resp:
            return resp[n]
        if hasattr(resp, n):
            return getattr(resp, n)
    return default


@dataclass
class FoundItem:
    scene: str
    item_id: int
    box: Box | None  # in canvas coordinates, NOT clamped
    enabled: bool
    path: list[str] = field(default_factory=list)


@dataclass
class CamPlace:
    """Where the facecam shows in one scene (canvas pixels, clamped to the canvas)."""
    scene: str
    box: Box
    coverage: float


@dataclass
class ObsSnapshot:
    ok: bool
    error: str | None = None
    canvas_w: int = 1920
    canvas_h: int = 1080
    output_w: int = 1920
    output_h: int = 1080
    scene: str | None = None
    facecam: Box | None = None  # visible part, clamped to canvas
    facecam_raw: Box | None = None  # before clamping (may be off-canvas)
    facecam_visible: bool = False
    coverage: float = 0.0
    taken_at: float = field(default_factory=time.time)
    # AI Shorts: the cam in every scene, because switching scenes mid-replay moves it
    places: list[CamPlace] = field(default_factory=list)

    def describe(self) -> str:
        if not self.ok:
            return f"OBS unavailable ({self.error})"
        if not self.facecam_visible or self.facecam is None:
            return f"scene '{self.scene}': facecam hidden"
        b = self.facecam
        return (f"scene '{self.scene}': facecam at x={b.x:.0f} y={b.y:.0f} "
                f"{b.w:.0f}x{b.h:.0f} ({self.coverage:.0%} of canvas)")


def _items(client: ObsLike, scene: str, is_group: bool) -> list[dict[str, Any]]:
    resp = client.get_group_scene_item_list(scene) if is_group else \
        client.get_scene_item_list(scene)
    return list(_get(resp, "scene_items", "sceneItems", default=[]) or [])


def _transform(client: ObsLike, scene: str, item_id: int) -> ItemTransform:
    resp = client.get_scene_item_transform(scene, item_id)
    t = _get(resp, "scene_item_transform", "sceneItemTransform", default={}) or {}
    return ItemTransform.from_obs(t)


def find_source(
    client: ObsLike, scene: str, source_name: str, *, is_group: bool = False, depth: int = 0,
    parent_enabled: bool = True, path: list[str] | None = None,
) -> list[FoundItem]:
    """Find every instance of `source_name` in `scene`, including inside groups and nested
    scenes (up to 4 levels). Boxes are in this scene's coordinate space."""
    if depth > 4:
        return []
    path = [*(path or []), scene]
    found: list[FoundItem] = []
    for item in _items(client, scene, is_group):
        name = item.get("sourceName")
        item_id = int(item.get("sceneItemId", 0))
        enabled = bool(item.get("sceneItemEnabled", True)) and parent_enabled
        if name == source_name:
            t = _transform(client, scene, item_id)
            found.append(FoundItem(scene, item_id, map_source_box(t), enabled, path))
            continue
        child_is_group = bool(item.get("isGroup"))
        is_scene = item.get("sourceType") == "OBS_SOURCE_TYPE_SCENE" or child_is_group
        if not is_scene or not name:
            continue
        children = find_source(client, name, source_name, is_group=child_is_group,
                               depth=depth + 1, parent_enabled=enabled, path=path)
        if not children:
            continue
        t = _transform(client, scene, item_id)
        for ch in children:
            ch.box = map_source_box(t, ch.box) if ch.box is not None else None
            found.append(ch)
    return found


def _best_cam(client: ObsLike, scene: str, facecam_source: str, cw: int,
              ch: int) -> tuple[Box, Box, float] | None:
    """(box before clamping, box clamped to the canvas, share of the canvas) of the most
    visible enabled facecam in `scene`, or None."""
    items = find_source(client, scene, facecam_source)
    best: Box | None = None
    best_area = 0.0
    for f in items:
        if f.enabled and f.box is not None:
            frac = visible_fraction(f.box, cw, ch)
            if frac > best_area:
                best, best_area = f.box, frac
    if best is None:
        return None
    clamped = best.intersect(Box(0, 0, cw, ch))
    if clamped is None or clamped.w < MIN_VISIBLE_PX or clamped.h < MIN_VISIBLE_PX:
        return None
    return best, clamped, best_area


def _all_places(client: ObsLike, facecam_source: str, cw: int, ch: int) -> list[CamPlace]:
    places = []
    scenes = _get(client.get_scene_list(), "scenes", default=[]) or []
    for entry in scenes:
        name = entry.get("sceneName") if isinstance(entry, dict) else None
        if not name:
            continue
        try:
            found = _best_cam(client, name, facecam_source, cw, ch)
        except Exception as exc:  # one odd scene must not spoil the snapshot
            log.info("step=snapshot source=obs Skipped scene %r: %s", name, explain(exc))
            continue
        if found is not None:
            places.append(CamPlace(name, found[1], found[2]))
    return places


def take_snapshot(client_factory: Callable[[], ObsLike], facecam_source: str,
                  all_scenes: bool = False) -> ObsSnapshot:
    """Ask OBS where the facecam is right now (and, with `all_scenes`, in every scene).
    Never raises; check `.ok`."""
    started = time.time()
    try:
        client = client_factory()
    except ObsError as exc:
        return ObsSnapshot(ok=False, error=str(exc), taken_at=started)
    except Exception as exc:
        return ObsSnapshot(ok=False, error=explain(exc), taken_at=started)
    try:
        vs = client.get_video_settings()
        cw = int(_get(vs, "base_width", "baseWidth", default=1920))
        ch = int(_get(vs, "base_height", "baseHeight", default=1080))
        ow = int(_get(vs, "output_width", "outputWidth", default=cw))
        oh = int(_get(vs, "output_height", "outputHeight", default=ch))
        sc = client.get_current_program_scene()
        scene = _get(sc, "current_program_scene_name", "scene_name", "currentProgramSceneName")
        snap = ObsSnapshot(ok=True, canvas_w=cw, canvas_h=ch, output_w=ow, output_h=oh,
                           scene=scene, taken_at=started)
        found = _best_cam(client, scene, facecam_source, cw, ch)
        if found is not None:
            snap.facecam_raw, snap.facecam, snap.coverage = found
            snap.facecam_visible = True
        if all_scenes:
            try:
                snap.places = _all_places(client, facecam_source, cw, ch)
            except Exception as exc:
                log.info("step=snapshot source=obs Could not list scenes: %s", explain(exc))
        return snap
    except Exception as exc:
        return ObsSnapshot(ok=False, error=explain(exc), taken_at=started)
    finally:
        try:
            client.disconnect()
        except Exception:
            pass


class ObsSession:
    """Short-lived connections built from config; one per snapshot keeps things robust
    when OBS restarts mid-stream."""

    def __init__(self, host: str, port: int, password: str, timeout: float,
                 facecam_source: str):
        self.host, self.port, self.password, self.timeout = host, port, password, timeout
        self.facecam_source = facecam_source

    @classmethod
    def from_config(cls, cfg: Any) -> ObsSession:
        o = cfg.obs
        return cls(o.host, o.port, o.password, o.timeout, o.facecam_source)

    def client(self) -> ObsLike:
        return connect(self.host, self.port, self.password, self.timeout)

    def snapshot(self, all_scenes: bool = False) -> ObsSnapshot:
        return take_snapshot(self.client, self.facecam_source, all_scenes)

    # ---- helpers for setup / doctor / sources -----------------------------
    def record_directory(self) -> str:
        c = self.client()
        try:
            return str(_get(c.get_record_directory(), "record_directory", "recordDirectory"))
        except Exception as exc:
            raise ObsError(explain(exc, self.host, self.port)) from None
        finally:
            c.disconnect()

    def replay_buffer_active(self) -> bool:
        c = self.client()
        try:
            return bool(_get(c.get_replay_buffer_status(), "output_active", "outputActive"))
        except Exception as exc:
            raise ObsError(explain(exc, self.host, self.port)) from None
        finally:
            c.disconnect()

    def busy(self) -> bool:
        """True while OBS is streaming or recording. OBS closed (or unreachable) counts as
        not busy, so queued AI Shorts are made once the stream is over."""
        try:
            c = self.client()
        except ObsError:
            return False
        try:
            streaming = _get(c.get_stream_status(), "output_active", "outputActive")
            recording = _get(c.get_record_status(), "output_active", "outputActive")
            return bool(streaming) or bool(recording)
        except Exception as exc:
            log.warning("step=obs_status source=obs Could not read OBS stream/record status "
                        "(%s); waiting as if live.", exc)
            return True                    # OBS is open but did not answer: stay safe
        finally:
            c.disconnect()

    def replay_buffer_seconds(self) -> int | None:
        """Read the replay buffer length from the current profile (Advanced or Simple)."""
        c = self.client()
        try:
            mode = _get(c.get_profile_parameter("Output", "Mode"), "parameter_value",
                        "parameterValue")
            category = "AdvOut" if str(mode).lower().startswith("adv") else "SimpleOutput"
            val = _get(c.get_profile_parameter(category, "RecRBTime"), "parameter_value",
                       "parameterValue")
            return int(val) if val not in (None, "") else None
        except Exception:
            return None
        finally:
            c.disconnect()

    def scene_sources(self) -> tuple[str, list[dict[str, Any]]]:
        """Live scene name and its items (with groups/nested scenes flattened)."""
        c = self.client()
        try:
            scene = _get(c.get_current_program_scene(), "current_program_scene_name",
                         "scene_name")
            out: list[dict[str, Any]] = []

            def walk(name: str, is_group: bool, prefix: str, depth: int) -> None:
                if depth > 4:
                    return
                for it in _items(c, name, is_group):
                    label = f"{prefix}{it.get('sourceName')}"
                    out.append({**it, "label": label, "scene": name})
                    if it.get("isGroup") or it.get("sourceType") == "OBS_SOURCE_TYPE_SCENE":
                        walk(it.get("sourceName"), bool(it.get("isGroup")), label + " / ",
                             depth + 1)

            walk(scene, False, "", 0)
            return scene, out
        except ObsError:
            raise
        except Exception as exc:
            raise ObsError(explain(exc, self.host, self.port)) from None
        finally:
            c.disconnect()

    def input_names(self) -> list[str]:
        c = self.client()
        try:
            inputs = _get(c.get_input_list(), "inputs", default=[]) or []
            return sorted({i.get("inputName") for i in inputs if i.get("inputName")})
        except Exception as exc:
            raise ObsError(explain(exc, self.host, self.port)) from None
        finally:
            c.disconnect()

    def version(self) -> str:
        c = self.client()
        try:
            v = c.get_version()
            return (f"OBS {_get(v, 'obs_version', 'obsVersion')}, "
                    f"WebSocket {_get(v, 'obs_web_socket_version', 'obsWebSocketVersion')}")
        except Exception as exc:
            raise ObsError(explain(exc, self.host, self.port)) from None
        finally:
            c.disconnect()
