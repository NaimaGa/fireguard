"""The agent's tools. Every argument is checked here, in code.

There is on purpose no tool that lowers a level, silences the siren, acknowledges an
event, disables a camera, changes settings or contacts the fire service.
"""

from __future__ import annotations

import base64
import json
import math
import re
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from app.agent.memory import Memory, clock
from app.engine import FIRE, SMOKE, Level

MAX_MESSAGE = 600
UPDATE_EVERY_S = 30.0
LABEL_WITHIN_S = 3600.0

# Words that must never go out, with the correction for the agent.
_PROBLEMS = [
    # "It is safe", "there is no fire", "put the fire out". "Go to a safe place" is allowed.
    (re.compile(
        r"\b(is|are|it's|you're|all|now) safe\b|\bno (danger|fire|risk)\b|\bfalse alarm, ignore\b"
        r"|\b(extinguish|put out) (the|this|that|it)\b"
        r"|\bwaa (meel )?(ammaan|amaan|nabad|badbaado)|\b(ammaan|amaan|nabad|badbaado) (ayay |ayuu )?(tahay|yihiin|yahay)\b"
        r"|\bkhatar ma jirto\b|\bdab ma jiro\b|\b(dami|damiya|bakhtii|bakhtiiya) dabka\b", re.IGNORECASE),
     "Never say that a place is safe or that there is no fire, and never tell anyone to put out a fire. "
     "Say what you see and what is uncertain."),
    # An invented emergency number costs time when every second counts.
    (re.compile(r"\b(wac|waca|call|dial|phone|ring)\b[^.!?\n]{0,40}\b\d{3,}\b|\b(999|911|112)\b", re.IGNORECASE),
     "Never give a phone number: you do not know the local one. Write only: wac dab-damiska / call the fire service."),
    (re.compile(r"\bkhan+iis\w*", re.IGNORECASE),
     "This is an insulting word, not smoke. Smoke is: qiiq. Black smoke is: qiiq madow."),
]


def problem(text: str) -> Optional[str]:
    """Why this text must not be sent, or None."""
    return next((why for pattern, why in _PROBLEMS if pattern.search(text)), None)


class ToolError(Exception):
    """Shown to the agent, so that it can correct itself."""


@dataclass
class Context:
    """What the current job is about. Decides which pictures and events may be used."""

    trigger: str
    event_id: Optional[int] = None
    camera_id: Optional[int] = None
    chat: Optional[str] = None          # channel, when a person is waiting for an answer
    recheck_set: bool = False
    updates: int = 0


@dataclass
class ToolResult:
    text: str
    images: list[bytes] = field(default_factory=list)

    def blocks(self) -> list[dict]:
        return [{"type": "text", "text": self.text}] + [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.b64encode(image).decode()}} for image in self.images]


def _tool(name: str, description: str, **properties) -> dict:
    required = [k for k, v in properties.items() if not v.pop("optional", False)]
    if "reason" not in properties:
        properties["reason"] = {"type": "string", "description": "Why you use this tool now, in a few words. Shown in the log."}
        required.append("reason")
    return {"name": name, "description": description, "input_schema": {
        "type": "object", "properties": properties, "required": required, "additionalProperties": False}}


CAMERA = {"type": "integer", "description": "Camera id"}
EVENT = {"type": "integer", "description": "Event id"}


def definitions() -> list[dict]:
    seconds = lambda text: {"type": "integer", "description": text}  # noqa: E731
    message = lambda text: {"type": "string", "description": text}   # noqa: E731
    return [
        _tool("get_snapshot", "Look at the newest frame of a camera.", camera_id=dict(CAMERA)),
        _tool("get_recent_frames", "Compare up to 5 frames, oldest first, to see whether smoke or fire is spreading.",
              camera_id=dict(CAMERA), seconds=seconds("How far back, 2 to 60")),
        _tool("get_detections", "What the detection model found over time: share of frames, confidence and size.",
              camera_id=dict(CAMERA), seconds=seconds("How far back, 5 to 300")),
        _tool("get_camera_status", "Health and level of all cameras."),
        _tool("get_event_history", "Past events of a camera with human labels, reports and your notes.", camera_id=dict(CAMERA)),
        _tool("raise_level", "Raise an open event to WARNING or ALARM. A level can never be lowered.",
              event_id=dict(EVENT), level={"type": "string", "enum": ["WARNING", "ALARM"]},
              reason=message("What you see that justifies it")),
        _tool("send_update", "Send a clear follow-up with a snapshot to the contacts. At most one per event every 30 seconds.",
              event_id=dict(EVENT), message=message(f"At most {MAX_MESSAGE} characters, in the contacts' language")),
        _tool("ask_human", "Ask the contacts for confirmation, for example: Ma qof baa wax karinaya? Not during an ALARM. "
                           "For an event that has ended, buttons for real fire or false alarm are added.",
              event_id=dict(EVENT), question=message("One short question")),
        _tool("schedule_recheck", "Look at an open event again later.",
              event_id=dict(EVENT), seconds=seconds("5 to 600")),
        _tool("save_note", "Remember a pattern about a camera, such as steam at a certain hour.",
              camera_id=dict(CAMERA), note=message("At most 300 characters")),
        _tool("propose_setting", "Suggest a change that a person must approve. Give a setting with a value, or an ignore zone.",
              camera_id=dict(CAMERA),
              change={"type": "object", "description": 'Either {"setting": name, "value": number} or '
                      '{"ignore_zone": {"x1", "y1", "x2", "y2"}} with fractions of the picture from 0 to 1',
                      "properties": {"setting": {"type": "string"}, "value": {"type": "number"},
                                     "ignore_zone": {"type": "object", "properties": {
                                         k: {"type": "number"} for k in ("x1", "y1", "x2", "y2")}}}},
              reason=message("Why this helps, for the person who decides")),
        _tool("write_report", "Save the incident report. The timeline, alerts and response are added from the records.",
              event_id=dict(EVENT), summary=message("What was visible, how it developed, what you did, what is uncertain")),
    ]


class Tools:
    def __init__(self, service, memory: Memory) -> None:
        self._service = service
        self._memory = memory
        self._last_update: dict[int, float] = {}
        self.schedule: Callable[[int, float], None] = lambda *_: None  # set by the loop
        self._specs = {tool["name"]: tool["input_schema"] for tool in definitions()}

    def run(self, name: str, arguments, context: Context) -> ToolResult:
        """Raises ToolError with a clear text when something is wrong."""
        if name not in self._specs:
            raise ToolError(f"There is no tool {name}. Tools: {', '.join(self._specs)}.")
        spec = self._specs[name]
        if not isinstance(arguments, dict):
            raise ToolError("The arguments must be an object.")
        missing = [k for k in spec["required"] if k not in arguments and k != "reason"]
        extra = [k for k in arguments if k not in spec["properties"]]
        if missing or extra:
            raise ToolError("; ".join(filter(None, (
                f"missing: {', '.join(missing)}" if missing else "", f"unknown: {', '.join(extra)}" if extra else ""))))
        values = {k: v for k, v in arguments.items() if k != "reason" or name in ("raise_level", "propose_setting")}
        return getattr(self, "_" + name)(context, **values)

    # -- checks

    @staticmethod
    def _whole(value, low: int, high: int, name: str) -> int:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value != int(value):
            raise ToolError(f"{name} must be a whole number.")
        if not low <= value <= high:
            raise ToolError(f"{name} must be from {low} to {high}.")
        return int(value)

    def _camera(self, camera_id) -> int:
        cameras = {c["id"]: c["name"] for c in self._service.state()["cameras"]}
        if isinstance(camera_id, bool) or camera_id not in cameras:
            raise ToolError(f"There is no camera {camera_id!r}. Camera ids: {sorted(cameras)}.")
        return camera_id

    def _open_event(self, event_id) -> dict:
        """The live state of the camera with this open event."""
        cameras = [c for c in self._service.state()["cameras"] if c["event_id"] is not None]
        for camera in cameras:
            if camera["event_id"] == event_id and not isinstance(event_id, bool):
                return camera
        raise ToolError(f"Event {event_id!r} is not open. Open events: {[c['event_id'] for c in cameras]}.")

    def _any_event(self, event_id) -> dict:
        event = None if isinstance(event_id, bool) or not isinstance(event_id, int) else self._service.db.event(event_id)
        if event is None:
            raise ToolError(f"There is no event {event_id!r}.")
        return event

    @staticmethod
    def _text(value, limit: int, name: str, checked: bool = True) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ToolError(f"{name} must be a text.")
        value = value.strip()
        if len(value) > limit:
            raise ToolError(f"{name} has {len(value)} characters; at most {limit}.")
        if checked and (why := problem(value)):
            raise ToolError(f"{name} was not sent. {why}")
        return value

    def _pictures_allowed(self, context: Context) -> None:
        if context.chat is None and (context.event_id is None or self._service.open_event(context.event_id) is None):
            raise ToolError("Pictures may be used only during an incident or when a person asks.")

    # -- looking

    def _get_snapshot(self, context: Context, camera_id) -> ToolResult:
        self._pictures_allowed(context)
        camera_id = self._camera(camera_id)
        image = self._service.live_image(camera_id, boxes=False, width=960)
        if image is None:
            raise ToolError("This camera gives no picture now. " + json.dumps(self._status(camera_id), ensure_ascii=False))
        return ToolResult(json.dumps(self._status(camera_id), ensure_ascii=False), [image[1]])

    def _get_recent_frames(self, context: Context, camera_id, seconds) -> ToolResult:
        self._pictures_allowed(context)
        camera_id, seconds = self._camera(camera_id), self._whole(seconds, 2, 60, "seconds")
        now = time.time()
        frames = [f for f in self._service.monitor.pictures(camera_id) if f[0] >= now - seconds]
        if not frames:
            raise ToolError("There are no frames from this time.")
        if len(frames) > 5:
            frames = [frames[round(i * (len(frames) - 1) / 4)] for i in range(5)]
        ages = ", ".join(f"{now - t:.0f} s ago" for t, _ in frames)
        return ToolResult(f"{len(frames)} frames, oldest first: {ages}", [image for _, image in frames])

    def _get_detections(self, _context: Context, camera_id, seconds) -> ToolResult:
        camera_id, seconds = self._camera(camera_id), self._whole(seconds, 5, 300, "seconds")
        now = time.time()
        history = [h for h in self._service.monitor.history(camera_id) if h[0] >= now - seconds]
        width = seconds / min(10, max(1, seconds // 5))
        periods = []
        for i in range(round(seconds / width)):
            start = now - seconds + i * width
            part = [found for t, found in history if start <= t < start + width]
            entry: dict = {"seconds_ago": f"{now - start:.0f} to {max(0, now - start - width):.0f}", "frames": len(part)}
            for label in (SMOKE, FIRE):
                hits = [[d for d in found if d.label == label] for found in part]
                hits = [h for h in hits if h]
                if hits:
                    entry[label] = {
                        "share_of_frames": round(len(hits) / len(part), 2),
                        "best_confidence": round(max(d.confidence for h in hits for d in h), 2),
                        "average_size": round(sum(sum(d.box.area for d in h) for h in hits) / len(hits), 4)}
            periods.append(entry)
        return ToolResult(json.dumps({"size": "fraction of the picture", "periods": periods}))

    def _status(self, camera_id: Optional[int] = None):
        rows = [{"camera_id": c["id"], "name": c["name"], "location": c["location"], "status": c["label"],
                 "level": c["level"], "problem": c["reason"] or None, "acknowledged": c["acknowledged"],
                 "open_event_id": c["event_id"], "event_started": clock(c["since"]),
                 "found_now": [f"{d['label']} {d['confidence']}" for d in c["detections"]]}
                for c in self._service.state()["cameras"]]
        return rows if camera_id is None else next(r for r in rows if r["camera_id"] == camera_id)

    def _get_camera_status(self, _context: Context) -> ToolResult:
        return ToolResult(json.dumps({"time": clock(time.time()), "cameras": self._status()}, ensure_ascii=False))

    def _get_event_history(self, _context: Context, camera_id) -> ToolResult:
        return ToolResult(json.dumps(self._memory.camera_history(self._camera(camera_id)), ensure_ascii=False))

    # -- acting

    def _raise_level(self, _context: Context, event_id, level, reason) -> ToolResult:
        camera = self._open_event(event_id)
        if level not in ("WARNING", "ALARM"):
            raise ToolError("level must be WARNING or ALARM. A level cannot be lowered.")
        reason = self._text(reason, 300, "reason", checked=False)
        try:
            self._service.monitor.raise_level(camera["id"], Level[level], reason)
        except ValueError as error:
            raise ToolError(f"Not raised: {error}.") from None
        return ToolResult(f"The level is now {level}. The siren or beep and the standard Telegram alerts have started.")

    def _send_update(self, context: Context, event_id, message) -> ToolResult:
        camera = self._open_event(event_id)
        message = self._text(message, MAX_MESSAGE, "message")
        if camera["level"] == "WATCH":  # not a warning yet: do not disturb people with it
            raise ToolError("Not sent: nobody is messaged at WATCH. If you see smoke or fire, or cannot rule it out, use raise_level.")
        waited = time.monotonic() - self._last_update.get(event_id, -1e9)
        if waited < UPDATE_EVERY_S:
            raise ToolError(f"The last update was {waited:.0f} s ago. Wait until {UPDATE_EVERY_S:.0f} s have passed, "
                            "so that people are not flooded.")
        count = self._service.send_from_agent(camera, message)
        if not count:
            raise ToolError("Not sent: Telegram is not set up or has no contacts. The dashboard and the siren still work.")
        self._last_update[event_id] = time.monotonic()
        context.updates += 1
        return ToolResult(f"Queued for {count} contact(s) with a snapshot. Delivery is not confirmed yet.")

    def _ask_human(self, _context: Context, event_id, question) -> ToolResult:
        question = self._text(question, 300, "question")
        event = self._any_event(event_id)
        if event["ended_at"] is None:
            camera = self._open_event(event_id)
            if camera["level"] == "ALARM":
                raise ToolError("Not sent: during an ALARM questions slow evacuation. Use send_update.")
            quiet = camera["level"] == "WATCH"
            count = 0 if quiet else self._service.send_from_agent(camera, question)
        else:
            if time.time() - event["ended_at"] > LABEL_WITHIN_S:
                raise ToolError("Not sent: this event ended more than an hour ago.")
            quiet = event["highest_level"] == "WATCH"
            count = 0 if quiet else self._service.ask_for_label(event, question)
        self._memory.add_chat("everyone", "agent", "FireGuard", question)
        if quiet:
            return ToolResult("Shown on the dashboard only: nobody is messaged at WATCH. If you see smoke or fire, "
                              "or cannot rule it out, use raise_level.")
        if not count:
            return ToolResult("Shown on the dashboard only: Telegram is not set up or has no contacts.")
        return ToolResult(f"Asked {count} contact(s) and shown on the dashboard. An answer will wake you.")

    def _schedule_recheck(self, context: Context, event_id, seconds) -> ToolResult:
        self._open_event(event_id)
        seconds = self._whole(seconds, 5, 600, "seconds")
        self.schedule(event_id, seconds)
        if event_id == context.event_id:
            context.recheck_set = True
        return ToolResult(f"You will be woken again in {seconds} s.")

    def _save_note(self, _context: Context, camera_id, note) -> ToolResult:
        self._memory.save_note(self._camera(camera_id), self._text(note, 300, "note", checked=False))
        return ToolResult("Saved.")

    def _propose_setting(self, _context: Context, camera_id, change, reason) -> ToolResult:
        camera_id = self._camera(camera_id)
        reason = self._text(reason, 300, "reason", checked=False)
        try:
            change = self._service.check_proposal(change)
        except ValueError as error:
            raise ToolError(f"Not proposed: {error}.") from None
        if not self._memory.add_proposal(camera_id, change, reason):
            raise ToolError("A similar proposal is already waiting for a person.")
        return ToolResult("Saved for a person to approve or reject. Nothing has changed.")

    def _write_report(self, _context: Context, event_id, summary) -> ToolResult:
        event = self._any_event(event_id)
        summary = self._text(summary, 1500, "summary", checked=False)
        alerts = [f"{clock(a['created_at'])} {a['kind']} {a['level']} to {a['contact'] or 'removed contact'}: {a['status']}"
                  for a in self._memory.alerts(event_id)]
        steps = [f"{clock(s['time'])} {s['tool']}: {s['reason']}" for s in self._memory.steps(event_id)
                 if s["tool"] in ("raise_level", "send_update", "ask_human")]
        lines = [
            f"Camera: {event['camera_name']}, {event['camera_location'] or '-'}",
            f"Started: {clock(event['started_at'])}",
            f"Highest level: {event['highest_level']} (best confidence {event['max_confidence']:.0%})",
            f"Acknowledged: {clock(event['acknowledged_at']) or 'nobody'}"
            + (f" by {event['acknowledged_by']}" if event["acknowledged_by"] else ""),
            f"Ended: {clock(event['ended_at']) or 'still open'}",
            f"Snapshots: {len(self._service.snapshots(event_id))}",
            "", summary, "",
            "Alerts:", *(alerts or ["none"]), "", "Agent actions:", *(steps or ["none"]),
        ]
        self._memory.save_report(event_id, "\n".join(lines))
        return ToolResult("Saved.")
