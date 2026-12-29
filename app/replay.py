"""The online demo: play the recorded video when a person opens the dashboard, then switch it off.

So a sleeping server that wakes up, or a visit by a search engine, never sends an alert. When the
video ends, the alarm is acknowledged by "demo", the incident is closed, so nobody gets reminders, and the agent writes
its report.
Not used with real cameras: there only a person may acknowledge.
"""

from __future__ import annotations

import logging
import threading
import time

from app.camera import Health
from app.engine import EngineEvent, EventKind, Level

log = logging.getLogger(__name__)


class Replay:
    def __init__(self, service, camera_id: int) -> None:
        self._service, self._camera_id = service, camera_id
        self._stopped = threading.Event()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="demo replay", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()

    def play(self) -> None:
        with self._lock:
            row = next((r for r in self._service.db.cameras() if r["id"] == self._camera_id), None)
            if row and not row["enabled"]:
                self._service.update_camera(self._camera_id, {"enabled": True})

    def _run(self) -> None:
        while not self._stopped.wait(1):
            try:
                self._finish_if_ended()
            except Exception:
                log.exception("demo replay")

    def _finish_if_ended(self) -> None:
        with self._lock:
            monitor = self._service.monitor
            if not monitor.watches(self._camera_id):
                return
            status = monitor.status(self._camera_id)
            if status.health == Health.OFFLINE and status.health_reason == "video ended":
                camera = next(c for c in self._service.state()["cameras"] if c["id"] == self._camera_id)
                self._service.acknowledge(self._camera_id, by="demo")
                self._service.update_camera(self._camera_id, {"enabled": False})
                ended = EngineEvent(EventKind.CLOSED, time.monotonic(), Level.NORMAL, status.level, "video ended")
                self._service.agent.on_event(ended, camera, camera["event_id"])
