"""Connect cameras, the shared detector and one engine per camera.

One analysis thread visits the cameras in turn and always takes the newest frame, so
no delay builds up when the computer is slow; the analyzed FPS drops instead.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Optional

from app.camera import Camera, CameraState, Frame, Health
from app.engine import CameraEngine, Detection, EngineConfig, EngineEvent, Level, Sound
from app.video import jpeg, narrow

log = logging.getLogger("fireguard.monitor")

ANALYZE_FPS = 5.0
TICK_S = 1.0
HISTORY_S = 300        # detections kept in memory for the agent
PICTURES = 60          # one small picture per second


@dataclass(frozen=True)
class CameraStatus:
    camera_id: int
    level: Level
    health: Health
    health_reason: str
    monitoring: bool          # False = never show a green NORMAL
    acknowledged: bool
    analyzed_fps: float
    detections: tuple[Detection, ...]

    @property
    def label(self) -> str:
        """The one word to show. Danger first, then camera problems, then NORMAL."""
        if self.level > Level.NORMAL:
            return self.level.name
        if self.health in (Health.OFFLINE, Health.BLOCKED):
            return f"CAMERA {self.health.name}"
        return "NORMAL" if self.monitoring else "STARTING"


def _copy(items: deque) -> list:
    while True:
        try:
            return list(items)
        except RuntimeError:  # the analysis thread added something at this moment
            continue


class _Watched:
    def __init__(self, camera: Camera, engine: CameraEngine) -> None:
        self.camera = camera
        self.engine = engine
        self.seq = 0
        self.next_at = 0.0
        self.frame: Optional[Frame] = None
        self.detections: tuple[Detection, ...] = ()
        self.analyzed: deque[float] = deque(maxlen=200)
        self.history: deque[tuple[float, tuple[Detection, ...]]] = deque()   # Unix time
        self.pictures: deque[tuple[float, bytes]] = deque(maxlen=PICTURES)
        self.health: Optional[CameraState] = None
        self.failing = False


class Monitor:
    def __init__(
        self,
        detector,
        on_event: Callable[[int, EngineEvent, Optional[Frame], tuple[Detection, ...]], None] = lambda *_: None,
        on_health: Callable[[int, CameraState], None] = lambda *_: None,
        fps: float = ANALYZE_FPS,
    ) -> None:
        """The callbacks run on the analysis thread and must return quickly."""
        self.detector = detector
        self._on_event = on_event
        self._on_health = on_health
        self._gap = 1.0 / fps
        self._cameras: dict[int, _Watched] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # -- control

    def add(self, camera_id: int, camera: Camera, engine: Optional[CameraEngine] = None) -> CameraEngine:
        watched = _Watched(camera, engine or CameraEngine())
        with self._lock:
            if camera_id in self._cameras:
                raise ValueError(f"camera {camera_id} is already watched")
            self._cameras[camera_id] = watched
        camera.start()
        return watched.engine

    def remove(self, camera_id: int) -> None:
        with self._lock:
            watched = self._cameras.pop(camera_id)
        watched.camera.stop()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="analysis", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        for _, watched in self._items():
            watched.camera.stop()

    def acknowledge(self, camera_id: int, seen_level: Optional[Level] = None) -> bool:
        watched = self._cameras[camera_id]
        events = watched.engine.acknowledge(time.monotonic(), seen_level)
        self._report(camera_id, watched, events)
        return bool(events)

    def set_detector(self, detector) -> None:
        self.detector = detector

    def set_engine_config(self, config: EngineConfig) -> None:
        for _, watched in self._items():
            watched.engine.config = config

    def raise_level(self, camera_id: int, level: Level, reason: str) -> None:
        """For the agent. The engine refuses anything that is not a higher level."""
        watched = self._cameras[camera_id]
        self._report(camera_id, watched, watched.engine.raise_level(time.monotonic(), level, reason))

    # -- state

    def history(self, camera_id: int) -> list[tuple[float, tuple[Detection, ...]]]:
        return _copy(self._cameras[camera_id].history)

    def pictures(self, camera_id: int) -> list[tuple[float, bytes]]:
        return _copy(self._cameras[camera_id].pictures)

    def watches(self, camera_id: int) -> bool:
        return camera_id in self._cameras

    def engine(self, camera_id: int) -> CameraEngine:
        return self._cameras[camera_id].engine

    def sounds(self) -> set[Sound]:
        return {watched.engine.sound for _, watched in self._items()}

    def analyzed(self, camera_id: int) -> tuple[Optional[Frame], tuple[Detection, ...]]:
        """The last analyzed frame and what was found in it."""
        watched = self._cameras[camera_id]
        return watched.frame, watched.detections

    def status(self, camera_id: int) -> CameraStatus:
        watched, now = self._cameras[camera_id], time.monotonic()
        state = watched.camera.state(now)
        recent = sum(t > now - 5.0 for t in list(watched.analyzed))
        monitoring = state.health == Health.OK and watched.engine.is_monitoring(now)
        return CameraStatus(
            camera_id, watched.engine.level, state.health, state.reason, monitoring,
            watched.engine.acknowledged, recent / 5.0, watched.detections if recent else (),
        )

    def frame(self, camera_id: int) -> Optional[Frame]:
        """The newest camera frame, for the live view."""
        return self._cameras[camera_id].camera.newest()

    # -- analysis thread

    def _items(self) -> list[tuple[int, _Watched]]:
        with self._lock:
            return list(self._cameras.items())

    def _run(self) -> None:
        next_tick = 0.0
        while not self._stop.is_set():
            worked = False
            for camera_id, watched in self._items():
                now = time.monotonic()
                if now >= watched.next_at:
                    worked |= self._analyze(camera_id, watched, now)
                if self._stop.is_set():
                    return
            now = time.monotonic()
            if now >= next_tick:
                next_tick = now + TICK_S
                for camera_id, watched in self._items():
                    self._tick(camera_id, watched, now)
            if not worked:
                self._stop.wait(0.01)

    def _analyze(self, camera_id: int, watched: _Watched, now: float) -> bool:
        """One camera's problem must never stop the others."""
        frame = watched.camera.newest(watched.seq)
        if frame is None:
            return False
        watched.seq = frame.seq
        watched.next_at = max(watched.next_at + self._gap, now)
        try:
            detections = tuple(self.detector.detect(frame.image))
            events = watched.engine.update(time.monotonic(), detections)
        except Exception:
            # No engine update: after 4 s is_monitoring() turns False and green goes away.
            if not watched.failing:
                log.exception("analysis failed for camera %s", camera_id)
            watched.failing = True
            return True
        watched.failing = False
        watched.frame, watched.detections = frame, detections
        watched.analyzed.append(time.monotonic())
        self._report(camera_id, watched, events)
        self._remember(watched, frame, detections)
        return True

    @staticmethod
    def _remember(watched: _Watched, frame: Frame, detections: tuple[Detection, ...]) -> None:
        now = time.time()
        watched.history.append((now, detections))
        while watched.history[0][0] < now - HISTORY_S:
            watched.history.popleft()
        if not watched.pictures or now - watched.pictures[-1][0] >= 1.0:
            watched.pictures.append((now, jpeg(narrow(frame.image, 640), 75)))

    def _tick(self, camera_id: int, watched: _Watched, now: float) -> None:
        try:
            self._report(camera_id, watched, watched.engine.tick(now))
            if watched.camera.replace_if_stuck(now):
                log.warning("camera %s did not answer; its reader was restarted", camera_id)
            state = watched.camera.state(now)
            if state != watched.health:
                watched.health = state
                self._on_health(camera_id, state)
        except Exception:
            log.exception("check failed for camera %s", camera_id)

    def _report(self, camera_id: int, watched: _Watched, events: list[EngineEvent]) -> None:
        for event in events:
            try:
                self._on_event(camera_id, event, watched.frame, watched.detections)
            except Exception:
                log.exception("event handler failed for camera %s", camera_id)
