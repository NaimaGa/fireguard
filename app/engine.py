"""FireGuard early-warning engine (the "reflex").

Decides the warning level of ONE camera from detections that persist over time.
Standard library only: no camera, model, web, database or LLM code belongs here.

How to use it (one engine per camera):

    engine = CameraEngine()
    events = engine.update(now, detections)   # for every ANALYZED frame, even empty ones
    events = engine.tick(now)                 # about once a second, also when frames stop

`now` is a monotonic time in seconds supplied by the caller, so tests can use a
fake clock. Every call returns the list of things that just happened; the caller
turns them into sounds, Telegram messages and database rows.

There is deliberately no method that lowers a level. A level only falls through
the rules in `_try_to_clear`.
"""

from __future__ import annotations

import math
import threading
from collections import deque
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import Iterable, Optional

SMOKE = "smoke"
FIRE = "fire"
CLASSES = (SMOKE, FIRE)

_EPS = 1e-6


class Level(IntEnum):
    NORMAL = 0
    WATCH = 1
    WARNING = 2
    ALARM = 3


class Sound(str, Enum):
    NONE = "none"
    BEEP = "beep"    # WARNING: the player makes one short beep
    SIREN = "siren"  # ALARM: continuous until acknowledged


class EventKind(str, Enum):
    LEVEL_RAISED = "level_raised"        # one message per level increase
    REMINDER = "reminder"                # ALARM still not acknowledged: all contacts
    NEXT_CONTACT = "next_contact"        # WARNING still not acknowledged: next contact
    ACKNOWLEDGED = "acknowledged"
    CLOSED = "closed"                    # incident over, back to NORMAL


@dataclass(frozen=True)
class Box:
    """Corners as fractions of the frame, 0.0 to 1.0."""

    x1: float
    y1: float
    x2: float
    y2: float

    def is_valid(self) -> bool:
        values = (self.x1, self.y1, self.x2, self.y2)
        return all(math.isfinite(v) for v in values) and self.x2 > self.x1 and self.y2 > self.y1

    @property
    def area(self) -> float:
        return max(0.0, self.x2 - self.x1) * max(0.0, self.y2 - self.y1)


@dataclass(frozen=True)
class Detection:
    label: str  # "smoke" or "fire"
    confidence: float
    box: Box


@dataclass(frozen=True)
class EngineConfig:
    """All thresholds. The defaults are the ones in the specification."""

    smoke_confidence: float = 0.35
    fire_confidence: float = 0.45

    watch_window_s: float = 3.0
    watch_ratio: float = 0.30

    smoke_warning_window_s: float = 5.0
    smoke_warning_ratio: float = 0.60
    fire_warning_window_s: float = 3.0
    fire_warning_ratio: float = 0.50

    fire_alarm_window_s: float = 5.0
    fire_alarm_ratio: float = 0.70
    smoke_sustained_s: float = 20.0
    growth_ratio: float = 0.50
    growth_window_s: float = 10.0

    clear_s: float = 15.0
    reminder_s: float = 60.0
    next_contact_s: float = 60.0

    # Not in the specification, needed to make it precise:
    min_frames: int = 5              # analyzed frames needed for any level above WATCH
    min_watch_hits: int = 2          # one frame alone never raises even WATCH
    proximity: float = 0.5           # "close" = gap up to half the larger box side...
    min_proximity: float = 0.05      # ...or 5% of the frame, whichever is larger
    sustained_grace_s: float = 5.0   # smoke below WARNING strength this long restarts the 20 s
    max_frame_gap_s: float = 4.0     # longer silence = the camera is not being monitored
    whole_picture: float = 0.75      # smoke over this share of the picture needs support: real smoke
    whole_support_s: float = 60.0    # starts in one part, or has flames. Without `whole_support_hits` of
    whole_support_hits: int = 5      # those in the last `whole_support_s` it raises WATCH at most
    ignore_zone_overlap: float = 0.90  # share of a box inside ignore zones to drop it

    def __post_init__(self) -> None:
        for name in (
            "smoke_confidence", "fire_confidence", "watch_ratio", "smoke_warning_ratio",
            "fire_warning_ratio", "fire_alarm_ratio", "ignore_zone_overlap", "whole_picture",
        ):
            if not 0.0 < getattr(self, name) <= 1.0:
                raise ValueError(f"{name} must be above 0 and at most 1")
        for name in (
            "watch_window_s", "smoke_warning_window_s", "fire_warning_window_s",
            "fire_alarm_window_s", "smoke_sustained_s", "growth_ratio", "growth_window_s",
            "clear_s", "reminder_s", "next_contact_s", "max_frame_gap_s", "whole_support_s",
        ):
            value = getattr(self, name)
            if not (math.isfinite(value) and value > 0):
                raise ValueError(f"{name} must be a positive number")
        for name in ("proximity", "min_proximity", "sustained_grace_s"):
            value = getattr(self, name)
            if not (math.isfinite(value) and value >= 0):
                raise ValueError(f"{name} must be zero or more")
        if self.min_frames < 2 or self.min_watch_hits < 2:
            raise ValueError("min_frames and min_watch_hits must be at least 2")

    @property
    def history_s(self) -> float:
        return max(
            self.watch_window_s, self.smoke_warning_window_s, self.fire_warning_window_s,
            self.fire_alarm_window_s, self.growth_window_s,
        )


@dataclass(frozen=True)
class EngineEvent:
    kind: EventKind
    time: float
    level: Level
    previous_level: Level
    reason: str = ""
    source: str = "engine"             # "engine", "agent" or "user"
    # Who to notify: None = all contacts, 0 = primary, 1 = next one, and so on.
    contact_rank: Optional[int] = None


@dataclass
class Incident:
    """One continuous incident, from leaving NORMAL until returning to it."""

    started_at: float
    highest_level: Level
    max_confidence: float = 0.0
    acknowledged_at: Optional[float] = None


@dataclass
class _Hit:
    seq: int
    time: float
    area: float
    supported: bool = True  # False: whole-picture smoke that came from nowhere


@dataclass
class _Track:
    """Hits of one class that stay in about the same place."""

    boxes: list[Box]  # boxes of the most recent hit
    hits: deque[_Hit] = field(default_factory=deque)


class CameraEngine:
    """Early-warning state of one camera. Safe to call from several threads."""

    def __init__(
        self,
        config: Optional[EngineConfig] = None,
        ignore_zones: Iterable[Box] = (),
    ) -> None:
        self.config = config or EngineConfig()
        self._lock = threading.RLock()
        self._zones: list[Box] = []
        self.set_ignore_zones(ignore_zones)

        self._now = -math.inf
        self._seq = 0
        self._frames: deque[tuple[int, float]] = deque()  # (sequence number, time)
        self._segment_start: Optional[float] = None       # start of unbroken monitoring
        self._tracks: dict[str, list[_Track]] = {name: [] for name in CLASSES}
        self._support: deque[float] = deque()  # times of flames and of smoke in one part of the picture

        self._level = Level.NORMAL
        self._incident: Optional[Incident] = None
        self._clear_since: Optional[float] = None
        self._warning_since: Optional[float] = None
        self._smoke_since: Optional[float] = None
        self._smoke_last_active: Optional[float] = None
        self._next_notice_at: Optional[float] = None
        self._contact_rank = 0

    # ---------------------------------------------------------------- state

    @property
    def level(self) -> Level:
        return self._level

    @property
    def incident(self) -> Optional[Incident]:
        return self._incident

    @property
    def acknowledged(self) -> bool:
        return self._incident is not None and self._incident.acknowledged_at is not None

    @property
    def contact_rank(self) -> int:
        """How far down the contact list the current WARNING has gone."""
        return self._contact_rank

    @property
    def sound(self) -> Sound:
        with self._lock:
            if self.acknowledged:
                return Sound.NONE
            if self._level == Level.ALARM:
                return Sound.SIREN
            if self._level == Level.WARNING:
                return Sound.BEEP
            return Sound.NONE

    def is_monitoring(self, now: float) -> bool:
        """False when frames are missing or too slow. Never show green then."""
        with self._lock:
            return len(self._frames) >= 2 and now - self._frames[-1][1] <= self.config.max_frame_gap_s

    def set_ignore_zones(self, zones: Iterable[Box]) -> None:
        zones = list(zones)
        if not all(zone.is_valid() for zone in zones):
            raise ValueError("an ignore zone needs x2 > x1 and y2 > y1")
        with self._lock:
            self._zones = zones

    # --------------------------------------------------------------- inputs

    def update(self, now: float, detections: Iterable[Detection]) -> list[EngineEvent]:
        """Process one analyzed frame. Call it for frames without detections too."""
        with self._lock:
            now = self._advance(now)
            self._add_frame(now)
            hit_seen = self._add_hits(now, detections)
            self._forget_old_history(now)

            if hit_seen:
                self._clear_since = None
            elif self._clear_since is None:
                self._clear_since = now

            events: list[EngineEvent] = []
            target, reason = self._evaluate(now)
            if target > self._level:
                events.append(self._raise(target, now, reason, "engine"))
            events += self._try_to_clear(now)
            events += self._due_notices(now)
            return events

    def tick(self, now: float) -> list[EngineEvent]:
        """Run reminder timers. A camera without frames can never become clear."""
        with self._lock:
            return self._due_notices(self._advance(now))

    def acknowledge(self, now: float, seen_level: Optional[Level] = None) -> list[EngineEvent]:
        """A human has seen the alert: stop the sound, keep detecting.

        Pass the level shown on the pressed button as `seen_level`. A late press on
        an old WARNING message then cannot silence a newer ALARM.
        Returns an empty list when there was nothing to acknowledge.
        """
        with self._lock:
            now = self._advance(now)
            if self._level < Level.WARNING or self.acknowledged:
                return []
            if seen_level is not None and seen_level < self._level:
                return []
            assert self._incident is not None
            self._incident.acknowledged_at = now
            self._next_notice_at = None
            return [EngineEvent(EventKind.ACKNOWLEDGED, now, self._level, self._level, source="user")]

    def raise_level(self, now: float, level: Level, reason: str) -> list[EngineEvent]:
        """Let the agent raise an open incident to WARNING or ALARM. Never lowers."""
        with self._lock:
            level = Level(level)
            if level < Level.WARNING:
                raise ValueError("the level can only be raised to WARNING or ALARM")
            if self._incident is None:
                raise ValueError("there is no open incident on this camera")
            if level <= self._level:
                raise ValueError(f"the level is already {self._level.name}")
            if not reason.strip():
                raise ValueError("a reason is required")
            return [self._raise(level, self._advance(now), reason.strip(), "agent")]

    # -------------------------------------------------------------- history

    def _advance(self, now: float) -> float:
        if not math.isfinite(now):
            raise ValueError("now must be a finite number")
        self._now = max(self._now, now)  # time never runs backwards
        return self._now

    def _add_frame(self, now: float) -> None:
        if self._frames and now - self._frames[-1][1] > self.config.max_frame_gap_s:
            # We were blind. Old evidence and the "clear" time no longer count,
            # but the current level stays.
            self._frames.clear()
            for tracks in self._tracks.values():
                tracks.clear()
            self._clear_since = None
            self._smoke_since = None
            self._smoke_last_active = None
        if not self._frames:
            self._segment_start = now
        self._seq += 1
        self._frames.append((self._seq, now))

    def _add_hits(self, now: float, detections: Iterable[Detection]) -> bool:
        thresholds = {SMOKE: self.config.smoke_confidence, FIRE: self.config.fire_confidence}
        accepted: dict[str, list[Box]] = {name: [] for name in CLASSES}
        best_confidence = 0.0
        for det in detections:
            label = det.label.lower()
            if label not in thresholds or not det.box.is_valid():
                continue
            if not (math.isfinite(det.confidence) and det.confidence >= thresholds[label]):
                continue
            if self._in_ignore_zone(det.box):
                continue
            accepted[label].append(det.box)
            best_confidence = max(best_confidence, det.confidence)

        while self._support and self._support[0] < now - self.config.whole_support_s:
            self._support.popleft()
        whole = self.config.whole_picture
        if accepted[FIRE] or any(box.area < whole for box in accepted[SMOKE]):
            self._support.append(now)
        supported = len(self._support) >= self.config.whole_support_hits
        for label, boxes in accepted.items():
            only_whole = label == SMOKE and all(box.area >= whole for box in boxes)
            self._update_tracks(self._tracks[label], boxes, now, supported or not only_whole)
        self._frame_confidence = best_confidence
        if self._incident is not None:
            self._incident.max_confidence = max(self._incident.max_confidence, best_confidence)
        return any(accepted.values())

    def _update_tracks(self, tracks: list[_Track], boxes: list[Box], now: float, supported: bool = True) -> None:
        # A box counts for every track it is close to, so that a fire which splits
        # or merges never has its evidence divided between tracks.
        unmatched = list(boxes)
        for track in tracks:
            near = [b for b in boxes if any(self._is_close(b, old) for old in track.boxes)]
            if near:
                track.boxes = near
                track.hits.append(_Hit(self._seq, now, _union_area(near), supported))
                unmatched = [b for b in unmatched if b not in near]
        while unmatched:
            group = [unmatched.pop(0)]
            for box in list(unmatched):
                if any(self._is_close(box, member) for member in group):
                    group.append(box)
                    unmatched.remove(box)
            tracks.append(_Track(group, deque([_Hit(self._seq, now, _union_area(group), supported)])))

    def _forget_old_history(self, now: float) -> None:
        oldest = now - self.config.history_s - _EPS
        while len(self._frames) > self.config.min_frames and self._frames[0][1] < oldest:
            self._frames.popleft()
        first_seq = self._frames[0][0]
        for label in CLASSES:
            for track in self._tracks[label]:
                while track.hits and track.hits[0].seq < first_seq:
                    track.hits.popleft()
            self._tracks[label] = [t for t in self._tracks[label] if t.hits]

    # ------------------------------------------------------------- geometry

    def _is_close(self, a: Box, b: Box) -> bool:
        gap_x = max(0.0, a.x1 - b.x2, b.x1 - a.x2)
        gap_y = max(0.0, a.y1 - b.y2, b.y1 - a.y2)
        side = max(a.x2 - a.x1, a.y2 - a.y1, b.x2 - b.x1, b.y2 - b.y1)
        limit = max(self.config.min_proximity, self.config.proximity * side)
        return math.hypot(gap_x, gap_y) <= limit

    def _in_ignore_zone(self, box: Box) -> bool:
        # Nearly the whole box must be inside: a fire growing out of a zone counts.
        inside = [
            part for z in self._zones
            if (part := Box(max(box.x1, z.x1), max(box.y1, z.y1),
                            min(box.x2, z.x2), min(box.y2, z.y2))).is_valid()
        ]
        return bool(inside) and _union_area(inside) >= self.config.ignore_zone_overlap * box.area - _EPS**2

    # ---------------------------------------------------------- level rules

    def _persists(self, label: str, window_s: float, ratio: float, now: float, watch: bool = False) -> bool:
        """True when one track of `label` was hit in enough of the window's frames."""
        if self._segment_start is None or now - self._segment_start < window_s - _EPS:
            return False  # not yet watching for a full window
        frames = [seq for seq, t in self._frames if t > now - window_s + _EPS]
        if len(frames) < self.config.min_frames:
            # Slow computer: look further back until there are enough frames.
            frames = [seq for seq, _ in self._frames][-self.config.min_frames:]
        if len(frames) < self.config.min_frames and not watch:
            return False
        needed = ratio * len(frames) - _EPS
        if watch:
            needed = max(needed, self.config.min_watch_hits)
        return any(
            sum(hit.seq >= frames[0] and (watch or hit.supported) for hit in track.hits) >= needed
            for track in self._tracks[label]
        )

    def _evaluate(self, now: float) -> tuple[Level, str]:
        c = self.config
        smoke_warning = self._persists(SMOKE, c.smoke_warning_window_s, c.smoke_warning_ratio, now)
        fire_warning = self._persists(FIRE, c.fire_warning_window_s, c.fire_warning_ratio, now)
        smoke_for = self._smoke_duration(smoke_warning, now)

        if self._persists(FIRE, c.fire_alarm_window_s, c.fire_alarm_ratio, now):
            return Level.ALARM, "fire persists"
        if smoke_warning and fire_warning:
            return Level.ALARM, "smoke and fire together"
        if smoke_for >= c.smoke_sustained_s - _EPS:
            return Level.ALARM, f"smoke for {smoke_for:.0f} s"
        if self._level == Level.WARNING:
            for label, active in ((FIRE, fire_warning), (SMOKE, smoke_warning)):
                if active and self._is_growing(label, now):
                    return Level.ALARM, f"{label} is growing"
        if fire_warning:
            return Level.WARNING, "fire detected"
        if smoke_warning:
            return Level.WARNING, "smoke detected"
        for label in (FIRE, SMOKE):
            if self._persists(label, c.watch_window_s, c.watch_ratio, now, watch=True):
                return Level.WATCH, f"possible {label}"
        return Level.NORMAL, ""

    def _smoke_duration(self, active: bool, now: float) -> float:
        """Seconds that smoke has really been visible at WARNING strength.

        The WARNING level itself stays on until acknowledged, so its age must not
        be used: old smoke that is gone would turn into an ALARM.
        """
        if active:
            if self._smoke_since is None:
                self._smoke_since = now
            self._smoke_last_active = now
            return now - self._smoke_since
        if self._smoke_last_active is not None and now - self._smoke_last_active > self.config.sustained_grace_s:
            self._smoke_since = None
            self._smoke_last_active = None
        return 0.0

    def _is_growing(self, label: str, now: float) -> bool:
        """Compare the oldest and newest hits, by median, to ignore box jitter.

        Nine hits on each side at normal speed, down to five on a slow computer.
        """
        assert self._warning_since is not None
        start = max(now - self.config.growth_window_s, self._warning_since) - _EPS
        in_window = sum(t >= now - self.config.growth_window_s for _, t in self._frames)
        size = min(9, max(5, in_window // 4))
        for track in self._tracks[label]:
            areas = [hit.area for hit in track.hits if hit.time >= start]
            if len(areas) < 2 * size:
                continue
            before, after = (sorted(part)[size // 2] for part in (areas[:size], areas[-size:]))
            if after >= before * (1.0 + self.config.growth_ratio) - _EPS**2:
                return True
        return False

    # ---------------------------------------------------------- transitions

    def _raise(self, level: Level, now: float, reason: str, source: str) -> EngineEvent:
        previous, self._level = self._level, level
        if self._incident is None:
            self._incident = Incident(now, level, self._frame_confidence)
        self._incident.highest_level = level
        self._incident.acknowledged_at = None  # a higher level sounds again

        rank: Optional[int] = None
        if level == Level.WARNING:
            self._warning_since = now
            self._contact_rank = rank = 0
            self._next_notice_at = now + self.config.next_contact_s
        elif level == Level.ALARM:
            self._next_notice_at = now + self.config.reminder_s
        return EngineEvent(EventKind.LEVEL_RAISED, now, level, previous, reason, source, rank)

    def _try_to_clear(self, now: float) -> list[EngineEvent]:
        if self._level == Level.NORMAL or self._clear_since is None:
            return []
        if now - self._clear_since < self.config.clear_s - _EPS:
            return []
        if self._level >= Level.WARNING and not self.acknowledged:
            return []
        previous, self._level = self._level, Level.NORMAL
        # The finished incident must not count again when clear_s is shorter than a window.
        for tracks in self._tracks.values():
            tracks.clear()
        self._smoke_since = self._smoke_last_active = None
        self._incident = None
        self._warning_since = None
        self._next_notice_at = None
        return [EngineEvent(EventKind.CLOSED, now, Level.NORMAL, previous, "camera clear")]

    def _due_notices(self, now: float) -> list[EngineEvent]:
        if self._next_notice_at is None or now < self._next_notice_at - _EPS:
            return []
        # After a long pause send one notice, not a burst.
        if self._level == Level.ALARM:
            self._next_notice_at = now + self.config.reminder_s
            return [EngineEvent(EventKind.REMINDER, now, self._level, self._level, "not acknowledged")]
        self._next_notice_at = now + self.config.next_contact_s
        self._contact_rank += 1
        return [EngineEvent(EventKind.NEXT_CONTACT, now, self._level, self._level,
                            "not acknowledged", contact_rank=self._contact_rank)]


def _union_area(boxes: list[Box]) -> float:
    """Area covered by the boxes, counting overlaps once."""
    if len(boxes) == 1:
        return boxes[0].area
    xs = sorted({x for b in boxes for x in (b.x1, b.x2)})
    total = 0.0
    for left, right in zip(xs, xs[1:]):
        covered, reached = 0.0, -math.inf
        for y1, y2 in sorted((b.y1, b.y2) for b in boxes if b.x1 <= left and b.x2 >= right):
            if y2 > reached:
                covered += y2 - max(y1, reached)
                reached = y2
        total += (right - left) * covered
    return total
