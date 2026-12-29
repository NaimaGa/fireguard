"""The running system: cameras from the database, events and snapshots into it.

Alarm decisions stay in the engine. If the disk or the database fails here, the
levels, the siren state and the live status keep working.
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import cv2

from app.agent.loop import Agent
from app.alerts import Alerts
from app.camera import Camera, Frame, Health, parse_source, safe_source
from app.db import Database
from app.detector import ModelNotReady
from app.engine import Box, CameraEngine, Detection, EngineConfig, EngineEvent, EventKind, Level, Sound
from app.monitor import Monitor
from app.video import draw, jpeg, narrow

log = logging.getLogger("fireguard.service")

MAX_CAMERAS = 4
SNAPSHOT_EVERY_S = 2.0
MAX_SNAPSHOTS = 60
CAMERA_NOTICE_AFTER_S = 15.0    # a short break is not worth a message
CAMERA_NOTICE_AGAIN_S = 600.0   # for a camera that comes and goes
DAY_S = 86400

# Engine values that a user may change, with the allowed range.
ENGINE_SETTINGS: dict[str, tuple[float, float]] = {
    "smoke_confidence": (0.10, 0.90),
    "fire_confidence": (0.10, 0.90),
    "watch_window_s": (1, 30),
    "watch_ratio": (0.05, 1),
    "smoke_warning_window_s": (1, 60),
    "smoke_warning_ratio": (0.05, 1),
    "fire_warning_window_s": (1, 60),
    "fire_warning_ratio": (0.05, 1),
    "fire_alarm_window_s": (1, 60),
    "fire_alarm_ratio": (0.05, 1),
    "smoke_sustained_s": (5, 300),
    "growth_ratio": (0.1, 5),
    "growth_window_s": (3, 60),
    "clear_s": (5, 300),
    "reminder_s": (15, 600),
    "next_contact_s": (15, 600),
}
OTHER_SETTINGS = {"language": "so", "retention_days": 30, "agent_enabled": True, "local_sound": True, "site_name": ""}


class NotFound(LookupError):
    pass


class Conflict(RuntimeError):
    pass


class _NoModel:
    min_confidence = 0.25

    def __init__(self, error: str) -> None:
        self.error = error

    def detect(self, _image):
        raise ModelNotReady(self.error)


class _OpenEvent:
    def __init__(self, event_id: int, started_at: float, confidence: float) -> None:
        self.id = event_id
        self.started_at = started_at
        self.confidence = confidence
        self.snapshots = 0
        self.last_snapshot = 0.0


class Service:
    def __init__(
        self,
        db: Database,
        data_dir: Path,
        load_detector: Callable[[], object],
        make_camera: Callable[[str], Camera] = Camera,
        analyze_fps: float = 5.0,
        telegram=None,
        llm=None,
        agent_runs_per_hour: int = 60,
    ) -> None:
        self.db = db
        self.snapshots_dir = data_dir / "snapshots"
        self.alerts = Alerts(db, telegram, self.snapshots_dir)
        self.alerts.acknowledge = self.acknowledge_from_telegram
        self.alerts.on_message = self.on_telegram_message
        self.alerts.on_label = self.label_event
        self.agent = Agent(self, llm, agent_runs_per_hour)
        self._person = threading.local()  # who is acknowledging, on this thread
        self._camera_trouble: dict[int, dict] = {}
        self._load_detector = load_detector
        self._make_camera = make_camera
        self._lock = threading.RLock()
        self._cameras: dict[int, dict] = {}
        self._open: dict[int, _OpenEvent] = {}
        self._changed: list[Callable[[], None]] = []
        self._local_sound_on = True
        self._stop = threading.Event()
        self._keeper: Optional[threading.Thread] = None
        self.model_error = "The model is not loaded yet."
        self.monitor = Monitor(_NoModel(self.model_error), self._on_event, self._on_health, analyze_fps)

    # -- start and stop

    def start(self) -> None:
        self.db.close_open_events(time.time())
        self._local_sound_on = self.db.setting("local_sound", True)
        self.agent.enabled = self.db.setting("agent_enabled", True)
        self.alerts.start()
        self.agent.start()
        self.load_model()
        for row in self.db.cameras():
            self._cameras[row["id"]] = row
            if row["enabled"]:
                self._watch(row)
        self.monitor.start()
        self._keeper = threading.Thread(target=self._keep, name="keeper", daemon=True)
        self._keeper.start()

    def stop(self) -> None:
        self._stop.set()
        self.monitor.stop()
        if self._keeper:
            self._keeper.join(timeout=5)
        self.agent.stop()
        self.alerts.stop()

    def load_model(self) -> str:
        """Returns the error, or an empty string. Without a model nothing is "NORMAL"."""
        try:
            detector = self._load_detector()
            self.model_error = ""
        except ModelNotReady as error:
            self.model_error = str(error)
            log.error("model not ready: %s", error)
            detector = _NoModel(self.model_error)
        self.monitor.set_detector(detector)
        self._apply_engine_settings()
        self._notify()
        return self.model_error

    def on_change(self, listener: Callable[[], None]) -> None:
        self._changed.append(listener)

    def _notify(self) -> None:
        for listener in self._changed:
            try:
                listener()
            except Exception:
                log.exception("change listener failed")

    # -- cameras

    def camera_rows(self) -> list[dict]:
        return [self._public_camera(row) for row in self.db.cameras()]

    @staticmethod
    def _public_camera(row: dict) -> dict:
        """The address without its password. That never leaves this computer."""
        shown = safe_source(row["source"])
        return {**{k: row[k] for k in ("id", "name", "location", "enabled", "ignore_zones")},
                "source": shown, "source_has_secret": shown != row["source"]}

    def add_camera(self, name: str, location: str, source: str, enabled: bool = True, ignore_zones=()) -> dict:
        source = str(parse_source(source))
        with self._lock:
            if len(self._cameras) >= MAX_CAMERAS:
                raise Conflict(f"at most {MAX_CAMERAS} cameras")
            self._refuse_same_webcam(source, None)
            camera_id = self.db.add_camera(name, location, source, enabled, list(ignore_zones))
            row = self._cameras[camera_id] = self.db.camera(camera_id)
            if enabled:
                self._watch(row)
        self._notify()
        return self._public_camera(row)

    def update_camera(self, camera_id: int, changes: dict) -> dict:
        with self._lock:
            old = self._camera(camera_id)
            changes = dict(changes)
            if "source" in changes:
                if changes["source"].strip() == safe_source(old["source"]):
                    del changes["source"]  # the browser sent back what it was shown
                else:
                    changes["source"] = str(parse_source(changes["source"]))
                    self._refuse_same_webcam(changes["source"], camera_id)
            restart = any(k in changes and changes[k] != old[k] for k in ("source", "enabled"))
            if restart:
                self._refuse_during_alert(camera_id)
            self.db.update_camera(camera_id, **changes)
            row = self._cameras[camera_id] = self.db.camera(camera_id)
            if restart:
                self._unwatch(camera_id)
                if row["enabled"]:
                    self._watch(row)
            elif row["enabled"]:
                self.monitor.engine(camera_id).set_ignore_zones(self._zones(row))
        self._notify()
        return self._public_camera(row)

    def remove_camera(self, camera_id: int) -> None:
        with self._lock:
            self._camera(camera_id)
            self._refuse_during_alert(camera_id)
            self._unwatch(camera_id)
            self.db.remove_camera(camera_id)
            del self._cameras[camera_id]
            self._camera_trouble.pop(camera_id, None)
        self._notify()

    def _camera(self, camera_id: int) -> dict:
        if camera_id not in self._cameras:
            raise NotFound("no such camera")
        return self._cameras[camera_id]

    def _refuse_same_webcam(self, source: str, camera_id: Optional[int]) -> None:
        if source.isdigit() and any(r["source"] == source and i != camera_id for i, r in self._cameras.items()):
            raise Conflict(f"webcam {source} is already used by another camera")

    def _refuse_during_alert(self, camera_id: int) -> None:
        """Changing the camera would throw away an alert that nobody has seen yet."""
        if self.monitor.watches(camera_id):
            engine = self.monitor.engine(camera_id)
            if engine.level >= Level.WARNING and not engine.acknowledged:
                raise Conflict("acknowledge the alert on this camera first")

    @staticmethod
    def _zones(row: dict) -> list[Box]:
        return [Box(z["x1"], z["y1"], z["x2"], z["y2"]) for z in row["ignore_zones"]]

    def _watch(self, row: dict) -> None:
        engine = CameraEngine(self.engine_config(), self._zones(row))
        self.monitor.add(row["id"], self._make_camera(row["source"]), engine)

    def _unwatch(self, camera_id: int) -> None:
        if self.monitor.watches(camera_id):
            self.monitor.remove(camera_id)
        event = self._open.pop(camera_id, None)
        if event:
            self.db.update_event(event.id, ended_at=time.time(), max_confidence=event.confidence)

    # -- settings

    def engine_config(self) -> EngineConfig:
        return EngineConfig(**self.db.setting("engine", {}))

    def settings(self) -> dict:
        config = self.engine_config()
        return {
            "engine": {name: getattr(config, name) for name in ENGINE_SETTINGS},
            "engine_defaults": {name: getattr(EngineConfig(), name) for name in ENGINE_SETTINGS},
            "engine_limits": ENGINE_SETTINGS,
            **{key: self.db.setting(key, default) for key, default in OTHER_SETTINGS.items()},
        }

    def update_settings(self, changes: dict) -> dict:
        changes = dict(changes)
        engine = changes.pop("engine", None)
        if engine:
            for name, value in engine.items():
                if name not in ENGINE_SETTINGS:
                    raise ValueError(f"unknown setting: {name}")
                low, high = ENGINE_SETTINGS[name]
                if not low <= value <= high:
                    raise ValueError(f"{name} must be between {low:g} and {high:g}")
            merged = {**self.db.setting("engine", {}), **engine}
            EngineConfig(**merged)
            self.db.set_setting("engine", merged)
            self._apply_engine_settings()
        for key, value in changes.items():
            if key not in OTHER_SETTINGS:
                raise ValueError(f"unknown setting: {key}")
            self.db.set_setting(key, value)
            if key == "local_sound":
                self._local_sound_on = value
            if key == "agent_enabled":
                self.agent.enabled = value
        self.alerts.reload()
        self._notify()
        return self.settings()

    def _apply_engine_settings(self) -> None:
        """New thresholds count from now on. They never lower a level that is active."""
        config = self.engine_config()
        self.monitor.set_engine_config(config)
        # The model must report everything that the engine wants to judge.
        self.monitor.detector.min_confidence = min(0.25, config.smoke_confidence, config.fire_confidence)

    # -- alerts

    def acknowledge(self, camera_id: int, seen_level: Optional[Level] = None, by: str = "dashboard") -> bool:
        self._camera(camera_id)
        self._person.name = by
        return self.monitor.watches(camera_id) and self.monitor.acknowledge(camera_id, seen_level)

    def acknowledge_from_telegram(self, camera_id: int, event_id: int, seen_level: Level, by: str) -> str:
        """The button under a message. Returns the answer: done, already, higher or ended."""
        with self._lock:
            current = self._open.get(camera_id)
            if camera_id not in self._cameras or not self.monitor.watches(camera_id):
                return "ended"
            if event_id and (current is None or current.id != event_id):
                return "ended"  # a button from an old incident must not silence a new one
        if self.acknowledge(camera_id, seen_level, by):
            return "done"
        engine = self.monitor.engine(camera_id)
        if engine.level > seen_level and not engine.acknowledged:
            return "higher"
        return "already" if engine.level >= Level.WARNING else "ended"

    # -- for the agent. It can only add messages, questions and proposals.

    def open_event_ids(self) -> dict[int, int]:
        with self._lock:
            return {camera_id: event.id for camera_id, event in self._open.items()}

    def open_event(self, event_id: int) -> Optional[dict]:
        """The live state of the camera with this open event, or None."""
        return next((c for c in self.state()["cameras"] if c["event_id"] == event_id), None)

    def send_from_agent(self, camera: dict, message: str) -> int:
        """In an ALARM to everyone, before that to the people who were already alerted."""
        image = self.live_image(camera["id"])
        people = None if camera["level"] == "ALARM" else self.monitor.engine(camera["id"]).contact_rank + 1
        text = f"{self.alerts.texts('agent.prefix')} {camera['name']}, {camera['location'] or '-'}\n\n{message}"
        return self.alerts.send_text(text, camera["id"], camera["event_id"], camera["level"],
                                     photo=image[1] if image else None, people=people)

    def ask_for_label(self, event: dict, question: str) -> int:
        return self.alerts.send_text(f"{self.alerts.texts('agent.prefix')} {event['camera_name']}\n\n{question}",
                                     event["camera_id"], event["id"], event["highest_level"], people=1, label=True)

    def answer_person(self, channel: str, text: str) -> None:
        self.agent.memory.add_chat(channel, "agent", "FireGuard", text)
        if channel.startswith("contact:"):
            self.alerts.send_text(text, kind="answer", contact_id=int(channel.split(":")[1]))
        self._notify()

    def basic_answer(self) -> str:
        return f"{self.status_text()}\n\n{self.alerts.texts('agent.basic')}"

    def on_telegram_message(self, contact: dict, text: str) -> None:
        self.ask_agent(f"contact:{contact['id']}", contact["name"], text)

    def ask_agent(self, channel: str, name: str, text: str) -> None:
        if text.strip().startswith("/") or not self.agent.on_message(channel, name, text):
            self.answer_person(channel, self.basic_answer())
        self._notify()

    def check_proposal(self, change) -> dict:
        """Returns a clean proposal, or raises ValueError. Nothing is changed here."""
        if not isinstance(change, dict) or not (change.keys() == {"setting", "value"} or change.keys() == {"ignore_zone"}):
            raise ValueError("change must have setting and value, or ignore_zone")
        if "setting" in change:
            name, value = change["setting"], change["value"]
            if name not in ENGINE_SETTINGS:
                raise ValueError(f"unknown setting; possible: {', '.join(ENGINE_SETTINGS)}")
            low, high = ENGINE_SETTINGS[name]
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise ValueError(f"{name} must be between {low:g} and {high:g}")
            return {"setting": name, "value": value, "current": getattr(self.engine_config(), name)}
        zone = change["ignore_zone"]
        if (not isinstance(zone, dict) or zone.keys() != {"x1", "y1", "x2", "y2"}
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1 for v in zone.values())
                or not Box(zone["x1"], zone["y1"], zone["x2"], zone["y2"]).is_valid()):
            raise ValueError("ignore_zone needs x1 < x2 and y1 < y2 from 0 to 1")
        return {"ignore_zone": zone}

    def decide_proposal(self, proposal_id: int, approve: bool) -> None:
        """Only a logged-in person gets here."""
        proposal = next((p for p in self.agent.memory.proposals() if p["id"] == proposal_id), None)
        if proposal is None:
            raise NotFound("no such proposal")
        if approve:
            change = proposal["change"]
            if "setting" in change:
                self.update_settings({"engine": {change["setting"]: change["value"]}})
            else:
                camera = self._camera(proposal["camera_id"])
                self.update_camera(camera["id"], {"ignore_zones": [*camera["ignore_zones"], change["ignore_zone"]]})
        self.agent.memory.close_proposal(proposal_id, "approved" if approve else "rejected")

    def label_event(self, event_id: int, label: Optional[str]) -> dict:
        if self.db.event(event_id) is None:
            raise NotFound("no such event")
        self.db.update_event(event_id, label=label)
        return self.db.event(event_id)

    def set_contacts(self, contacts: list[dict]) -> list[dict]:
        saved = self.db.replace_contacts(contacts)
        self.alerts.reload()
        return saved

    def status_text(self) -> str:
        """The basic answer, made without the agent."""
        texts = self.alerts.texts
        lines = [f"{c['name']}: {texts('status.' + c['label'])}" + (f" ({texts.server(c['reason'])})" if c["reason"] else "")
                 for c in self.state()["cameras"]]
        return "\n".join([f"FireGuard AI, {time.strftime('%H:%M:%S')}", *(lines or [texts("live.empty")])])

    def _on_health(self, camera_id: int, _state) -> None:
        self._notify()

    def _on_event(self, camera_id: int, event: EngineEvent, frame: Optional[Frame],
                  detections: tuple[Detection, ...]) -> None:
        self._notify()  # first the screens, then the disk
        now = time.time() - (time.monotonic() - event.time)
        by = getattr(self._person, "name", "") if event.kind == EventKind.ACKNOWLEDGED else ""
        with self._lock:
            row = self._cameras.get(camera_id)
            if row is None or not self.monitor.watches(camera_id):
                return  # removed a moment ago
            before = self._open.get(camera_id)
            try:
                self._record(camera_id, event, frame, detections, now, by)
            except Exception:
                log.exception("could not save an event; the alerts go out anyway")
            current = self._open.get(camera_id)
        event_id = (current or before).id if current or before else None
        self.alerts.on_event(event, row, current.id if current else None, current.started_at if current else now,
                             self._alert_photo(event, frame, detections), by)
        self.agent.on_event(event, row, event_id)
        self._notify()

    @staticmethod
    def _alert_photo(event: EngineEvent, frame: Optional[Frame], detections: tuple[Detection, ...]) -> Optional[bytes]:
        """A small picture, so that it also arrives over a slow connection."""
        if frame is None or event.kind not in (EventKind.LEVEL_RAISED, EventKind.NEXT_CONTACT, EventKind.REMINDER):
            return None
        return jpeg(draw(narrow(frame.image, 800), detections, event.level), 80)

    def _record(self, camera_id: int, event: EngineEvent, frame: Optional[Frame],
                detections: tuple[Detection, ...], now: float, by: str) -> None:
        current = self._open.get(camera_id)
        if event.kind == EventKind.LEVEL_RAISED:
            confidence = max((d.confidence for d in detections), default=0.0)
            if current is None:
                event_id = self.db.add_event(camera_id, event.level.name, now, confidence)
                current = self._open[camera_id] = _OpenEvent(event_id, now, confidence)
            else:
                # A higher level needs a new acknowledgment.
                self.db.update_event(current.id, highest_level=event.level.name, acknowledged_at=None,
                                     acknowledged_by=None)
            self._save_snapshot(camera_id, current, frame, detections, event.level, main=True)
        elif current is None:
            return
        elif event.kind == EventKind.ACKNOWLEDGED:
            self.db.update_event(current.id, acknowledged_at=now, acknowledged_by=by)
        elif event.kind == EventKind.CLOSED:
            del self._open[camera_id]
            self.db.update_event(current.id, ended_at=now, max_confidence=current.confidence)

    def _save_snapshot(self, camera_id: int, event: _OpenEvent, frame: Optional[Frame],
                       detections: tuple[Detection, ...], level: Level, main: bool = False) -> None:
        if frame is None:
            return
        event.last_snapshot = time.monotonic()
        event.snapshots += 1
        path = self.snapshots_dir / str(event.id) / f"{event.snapshots:03d}_{level.name}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(jpeg(draw(frame.image, detections, level), 85))  # cv2.imwrite fails on some Windows user names
        if main:
            self.db.update_event(event.id, snapshot_path=f"{event.id}/{path.name}")

    def snapshots(self, event_id: int) -> list[str]:
        return sorted(p.name for p in (self.snapshots_dir / str(event_id)).glob("*.jpg"))

    # -- housekeeping, once a second

    def _keep(self) -> None:
        next_cleanup = 0.0
        while not self._stop.wait(1.0):
            try:
                self._follow_open_events()
                self._follow_cameras()
                self.agent.check_recovery()
                if time.monotonic() >= next_cleanup:
                    next_cleanup = time.monotonic() + 3600
                    self.cleanup()
            except Exception:
                log.exception("housekeeping failed")

    def _follow_open_events(self) -> None:
        with self._lock:
            for camera_id, event in list(self._open.items()):
                engine = self.monitor.engine(camera_id)
                incident = engine.incident
                if incident is None:  # its end was missed, for example when the disk was full
                    del self._open[camera_id]
                    self.db.update_event(event.id, ended_at=time.time(), max_confidence=event.confidence)
                    continue
                event.confidence = max(event.confidence, incident.max_confidence)
                frame, detections = self.monitor.analyzed(camera_id)
                due = time.monotonic() - event.last_snapshot >= SNAPSHOT_EVERY_S
                if detections and due and event.snapshots < MAX_SNAPSHOTS:
                    self._save_snapshot(camera_id, event, frame, detections, engine.level)

    def _follow_cameras(self) -> None:
        """Tell the contacts when a camera stops seeing, and when it sees again."""
        now = time.monotonic()
        for camera_id, row in list(self._cameras.items()):
            if not self.monitor.watches(camera_id):
                self._camera_trouble.pop(camera_id, None)
                continue
            status = self.monitor.status(camera_id)
            trouble = self._camera_trouble.setdefault(camera_id, {"since": None, "told": False, "last": -1e9})
            texts = self.alerts.texts
            values = {"camera": row["name"], "location": row["location"] or "-", "time": time.strftime("%H:%M:%S")}
            if status.health in (Health.OFFLINE, Health.BLOCKED):
                trouble["since"] = trouble["since"] or now
                if (not trouble["told"] and now - trouble["since"] >= CAMERA_NOTICE_AFTER_S
                        and now - trouble["last"] >= CAMERA_NOTICE_AGAIN_S):
                    trouble.update(told=True, last=now)
                    text = texts(f"telegram.camera.{status.health.value}", reason=texts.server(status.health_reason), **values)
                    # During an alert everyone must know that nobody is watching there now.
                    self.alerts.send_text(text, camera_id, kind="camera", people=None if status.level >= Level.WARNING else 1)
                    if status.health == Health.OFFLINE:
                        self.agent.on_camera_offline(row, status.health_reason)
            elif status.health == Health.OK:
                if trouble["told"]:
                    self.alerts.send_text(texts("telegram.camera.back", **values), camera_id, kind="camera", people=1)
                trouble.update(since=None, told=False)

    def cleanup(self) -> int:
        """Delete finished events and their pictures after the chosen number of days."""
        days = self.db.setting("retention_days", OTHER_SETTINGS["retention_days"])
        ids = self.db.delete_events_before(time.time() - days * DAY_S)
        for event_id in ids:
            shutil.rmtree(self.snapshots_dir / str(event_id), ignore_errors=True)
        return len(ids)

    # -- live state

    def wanted_sound(self) -> Sound:
        """For the computer's own speaker. Reads only the engines, never the database."""
        if not self._local_sound_on:
            return Sound.NONE
        sounds = self.monitor.sounds()
        return next((s for s in (Sound.SIREN, Sound.BEEP) if s in sounds), Sound.NONE)

    def state(self) -> dict:
        with self._lock:
            rows = list(self._cameras.values())
            open_events = dict(self._open)
        cameras = [self._camera_state(row, open_events.get(row["id"])) for row in rows]
        sounds = {c["sound"] for c in cameras}
        return {
            "time": time.time(),
            "model": {"ready": not self.model_error, "error": self.model_error},
            "sound": next((s.value for s in (Sound.SIREN, Sound.BEEP) if s.value in sounds), Sound.NONE.value),
            "cameras": cameras,
            "telegram": self.alerts.connection,
            "agent": self.agent.status,
        }

    def _camera_state(self, row: dict, event: Optional[_OpenEvent]) -> dict:
        base = {k: row[k] for k in ("id", "name", "location", "enabled", "ignore_zones")}
        try:
            status = self.monitor.status(row["id"])
            sound = self.monitor.engine(row["id"]).sound
        except KeyError:
            return {**base, "label": "DISABLED", "level": "NORMAL", "health": "", "reason": "", "monitoring": False,
                    "acknowledged": False, "sound": "none", "fps": 0.0, "detections": [], "event_id": None, "since": None}
        label = status.label
        if self.model_error and status.level == Level.NORMAL and status.health in (Health.OK, Health.CONNECTING):
            label = "NO MODEL"
        return {
            **base, "label": label, "level": status.level.name, "health": status.health.value,
            "reason": status.health_reason, "monitoring": status.monitoring, "acknowledged": status.acknowledged,
            "sound": sound.value, "fps": round(status.analyzed_fps, 1),
            "event_id": event.id if event else None, "since": event.started_at if event else None,
            "detections": self._public_detections(status.detections),
        }

    @staticmethod
    def _public_detections(detections) -> list[dict]:
        return [{"label": d.label, "confidence": round(d.confidence, 2),
                 "box": [round(v, 4) for v in (d.box.x1, d.box.y1, d.box.x2, d.box.y2)]} for d in detections]

    def detections(self, camera_id: int) -> list[dict]:
        """What the model sees now, for a page that draws the boxes itself."""
        self._camera(camera_id)
        return self._public_detections(self.monitor.status(camera_id).detections) if self.monitor.watches(camera_id) else []

    def live_image(self, camera_id: int, after: int = -1, boxes: bool = True,
                   width: int = 800) -> Optional[tuple[int, bytes]]:
        """The newest picture as (frame number, JPEG), or None if there is no newer one."""
        self._camera(camera_id)
        try:
            status, frame = self.monitor.status(camera_id), self.monitor.frame(camera_id)
        except KeyError:
            return None
        if frame is None or frame.seq == after or status.health == Health.OFFLINE:
            return None
        image = narrow(frame.image, width)
        if boxes:
            image = draw(image, status.detections, status.level)
        return frame.seq, jpeg(image, 75)
