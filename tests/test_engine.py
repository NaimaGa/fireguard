"""Engine tests: simulated detections and a fake clock. No camera or model needed."""

import ast
import random
import sys
from pathlib import Path

import pytest

from app import engine as engine_module
from app.engine import (
    Box, CameraEngine, Detection, EngineConfig, EventKind, Level, Sound,
)

SPOT = Box(0.40, 0.40, 0.60, 0.60)


def fire(box=SPOT, conf=0.8):
    return Detection("fire", conf, box)


def smoke(box=SPOT, conf=0.6):
    return Detection("smoke", conf, box)


def square(area, cx=0.5, cy=0.5):
    half = area ** 0.5 / 2
    return Box(cx - half, cy - half, cx + half, cy + half)


class Sim:
    """Feeds an engine frame by frame and records every event."""

    def __init__(self, fps=5.0, warmup=10.0, **kwargs):
        self.engine = CameraEngine(**kwargs)
        self.fps = fps
        self.now = 1000.0
        self.events = []
        if warmup:
            self.run(warmup)

    def run(self, seconds, *detections):
        """`detections` may be fixed, or one function (frame index) -> list."""
        start = self.now
        for i in range(round(seconds * self.fps)):
            self.now += 1 / self.fps
            dets = detections[0](i) if detections and callable(detections[0]) else detections
            self.events += self.engine.update(self.now, dets)
        return self.now - start

    def until(self, level, limit, *detections):
        """Seconds until the level is reached, or None."""
        start = self.now
        while self.now - start < limit:
            self.run(1 / self.fps, *detections)
            if self.engine.level >= level:
                return self.now - start
        return None

    def ack(self, **kwargs):
        events = self.engine.acknowledge(self.now, **kwargs)
        self.events += events
        return events

    @property
    def level(self):
        return self.engine.level

    def raised(self):
        return [e.level for e in self.events if e.kind == EventKind.LEVEL_RAISED]

    def count(self, kind):
        return sum(e.kind == kind for e in self.events)


# ------------------------------------------------------------ false frames

@pytest.mark.parametrize("fps", [0.5, 1, 2, 5, 15])
@pytest.mark.parametrize("det", [fire(conf=0.99), smoke(conf=0.99)])
def test_single_false_frame_does_nothing(fps, det):
    sim = Sim(fps=fps, warmup=20)
    sim.run(1 / fps, det)
    sim.run(20)
    assert sim.events == []


def test_first_frame_after_start_does_nothing():
    sim = Sim(warmup=0)
    sim.run(0.2, fire())
    assert sim.level == Level.NORMAL


def test_single_frame_soon_after_start_on_a_slow_computer():
    sim = Sim(fps=0.5, warmup=4)  # only 2 frames of history
    sim.run(2, fire())
    assert sim.level == Level.NORMAL


def test_below_confidence_threshold_is_ignored():
    sim = Sim()
    sim.run(30, fire(conf=0.44), smoke(conf=0.34))
    assert sim.events == []


def test_detections_jumping_around_do_not_add_up():
    corners = [square(0.004, x, y) for x in (0.1, 0.9) for y in (0.1, 0.9)]
    sim = Sim()
    sim.run(30, lambda i: [fire(corners[i % 4])])
    assert sim.level < Level.WARNING


def test_unknown_labels_and_broken_values_are_ignored():
    nan = float("nan")
    sim = Sim()
    sim.run(10, Detection("person", 0.9, SPOT), fire(conf=nan), fire(Box(nan, 0, 1, 1)), fire(Box(0.5, 0.5, 0.5, 0.5)))
    assert sim.events == []


# -------------------------------------------------------- real smoke and fire

def test_sudden_flame_goes_up_step_by_step_within_the_window():
    sim = Sim()
    assert sim.until(Level.WATCH, 5, fire()) == pytest.approx(1.0)      # 5 of 15 frames
    assert sim.until(Level.WARNING, 5, fire()) == pytest.approx(0.6)    # 8 of 15
    assert sim.until(Level.ALARM, 5, fire()) == pytest.approx(2.0)      # 18 of 25
    assert sim.raised() == [Level.WATCH, Level.WARNING, Level.ALARM]
    assert sim.engine.sound == Sound.SIREN


def test_slow_smoke_warns_then_alarms_after_20_seconds():
    sim = Sim()
    assert sim.until(Level.WARNING, 10, smoke()) == pytest.approx(3.0)  # 15 of 25
    assert sim.engine.sound == Sound.BEEP
    assert sim.until(Level.ALARM, 30, smoke()) == pytest.approx(20.0, abs=0.21)


def test_short_dip_does_not_restart_the_20_seconds():
    sim = Sim()
    sim.until(Level.WARNING, 10, smoke())
    sim.run(10, smoke())
    sim.run(2.4)
    assert sim.until(Level.ALARM, 15, smoke()) is not None


def test_long_gap_restarts_the_20_seconds():
    sim = Sim()
    sim.until(Level.WARNING, 10, smoke())
    sim.run(10, smoke())
    sim.run(12)
    assert sim.until(Level.ALARM, 40, smoke()) > 20


def test_smoke_that_is_gone_does_not_become_alarm_while_waiting_for_a_human():
    sim = Sim()
    sim.until(Level.WARNING, 10, smoke())
    sim.run(120)
    assert sim.level == Level.WARNING


def test_smoke_and_fire_together_alarm():
    config = EngineConfig(fire_alarm_ratio=1.0, growth_ratio=100)
    sim = Sim(config=config)
    sim.run(4, lambda i: [smoke(), fire()] if i % 3 else [smoke()])
    assert sim.level == Level.ALARM
    assert sim.events[-1].reason == "smoke and fire together"


@pytest.mark.parametrize("fps", [1, 2, 5, 15])
def test_growing_smoke_alarms_before_20_seconds(fps):
    sim = Sim(fps=fps, warmup=20)
    sim.until(Level.WARNING, 10, smoke(square(0.04)))
    took = sim.until(Level.ALARM, 15, lambda _: [smoke(square(0.04 + 0.006 * (sim.now - 1020)))])
    assert took is not None and took < 12
    assert sim.events[-1].reason == "smoke is growing"


@pytest.mark.parametrize("seed", range(10))
def test_box_jitter_is_not_growth(seed):
    rng = random.Random(seed)
    sim = Sim()
    sim.run(20, lambda _: [smoke(square(0.04 * rng.uniform(0.7, 1.3)))])
    assert sim.level == Level.WARNING


def test_level_can_skip_upward():
    # Cold start with a fire in view: the first full 5 s window is already ALARM.
    config = EngineConfig(watch_window_s=5, fire_warning_window_s=5)
    sim = Sim(warmup=0, config=config)
    sim.run(6, fire())
    assert sim.raised() == [Level.ALARM]


def test_fire_that_splits_and_merges_keeps_its_evidence():
    left, right = Box(0.30, 0.4, 0.40, 0.6), Box(0.60, 0.4, 0.70, 0.6)
    whole = Box(0.30, 0.4, 0.70, 0.6)
    shapes = [[fire(whole)], [fire(left)], [fire(right)], [fire(left), fire(right)]]
    sim = Sim()
    sim.run(8, lambda i: shapes[i % 4])
    assert sim.level == Level.ALARM


def test_second_fire_far_away_does_not_hide_the_first():
    far = square(0.004, 0.9, 0.1)
    sim = Sim()
    sim.run(6, lambda i: [fire(), fire(far, 0.95)] if i % 2 else [fire()])
    assert sim.level == Level.ALARM


# ------------------------------------------------------------- flickering

def test_flicker_in_one_of_three_frames_is_only_watch():
    sim = Sim()
    sim.run(60, lambda i: [fire()] if i % 3 == 0 else [])
    assert sim.level == Level.WATCH
    assert sim.raised() == [Level.WATCH]  # no bouncing up and down
    assert sim.engine.sound == Sound.NONE


def test_flicker_in_one_of_five_frames_is_normal():
    sim = Sim()
    sim.run(60, lambda i: [fire()] if i % 5 == 0 else [])
    assert sim.events == []


# ---------------------------------------------------------- acknowledgment

def test_acknowledge_stops_sound_but_not_the_level():
    sim = Sim()
    sim.run(6, fire())
    assert sim.ack()
    assert sim.engine.sound == Sound.NONE
    assert sim.level == Level.ALARM
    sim.run(300, fire())
    assert sim.count(EventKind.REMINDER) == 0
    assert sim.level == Level.ALARM


def test_nothing_to_acknowledge():
    sim = Sim()
    assert sim.ack() == []
    sim.run(6, fire())
    assert sim.ack()
    assert sim.ack() == []


def test_acknowledged_warning_that_rises_sounds_again():
    sim = Sim()
    sim.until(Level.WARNING, 10, smoke())
    sim.ack()
    assert sim.engine.sound == Sound.NONE
    sim.until(Level.ALARM, 10, fire())
    assert sim.engine.sound == Sound.SIREN
    assert not sim.engine.acknowledged


def test_late_press_on_old_warning_does_not_silence_alarm():
    sim = Sim()
    sim.run(6, fire())
    assert sim.ack(seen_level=Level.WARNING) == []
    assert sim.engine.sound == Sound.SIREN
    assert sim.ack(seen_level=Level.ALARM)


# -------------------------------------------------------- back to NORMAL

def test_watch_returns_to_normal_after_15_clear_seconds():
    sim = Sim()
    sim.until(Level.WATCH, 5, fire())
    sim.run(14.8)
    assert sim.level == Level.WATCH
    sim.run(0.6)
    assert sim.level == Level.NORMAL
    assert sim.events[-1].kind == EventKind.CLOSED


@pytest.mark.parametrize("det", [fire(), smoke()])
def test_warning_and_alarm_never_clear_without_a_human(det):
    sim = Sim()
    sim.run(6, det)
    level = sim.level
    assert level >= Level.WARNING
    sim.run(600)
    assert sim.level == level


def test_alarm_clears_only_when_acknowledged_and_clear():
    sim = Sim()
    sim.run(6, fire())
    sim.ack()
    sim.run(20, fire())
    assert sim.level == Level.ALARM   # acknowledged but still burning
    sim.run(14)
    sim.run(0.2, fire())              # one more sighting restarts the 15 s
    sim.run(14)
    assert sim.level == Level.ALARM
    sim.run(1.4)
    assert sim.level == Level.NORMAL
    assert sim.engine.incident is None


def test_new_incident_after_the_first_is_a_new_event():
    sim = Sim()
    for _ in range(2):
        sim.run(6, fire())
        sim.ack()
        sim.run(16)
    assert sim.count(EventKind.CLOSED) == 2
    assert sim.raised() == [Level.WATCH, Level.WARNING, Level.ALARM] * 2


def test_finished_incident_does_not_start_again_with_a_short_clear_time():
    sim = Sim(config=EngineConfig(clear_s=1, fire_alarm_window_s=10))
    sim.run(12, fire())
    sim.ack()
    sim.run(30)
    assert sim.count(EventKind.CLOSED) == 1
    assert sim.raised().count(Level.ALARM) == 1 and sim.level == Level.NORMAL


def test_incident_keeps_best_confidence_and_highest_level():
    sim = Sim()
    sim.run(6, fire(conf=0.7))
    sim.run(0.2, fire(conf=0.93))
    sim.run(3)
    assert sim.engine.incident.max_confidence == 0.93
    assert sim.engine.incident.highest_level == Level.ALARM


# ------------------------------------------------------ low FPS and gaps

@pytest.mark.parametrize("fps", [0.5, 1, 2, 3])
def test_low_fps_still_reaches_alarm_and_uses_five_frames(fps):
    sim = Sim(fps=fps, warmup=20)
    assert sim.until(Level.WARNING, 15, fire()) is not None
    assert sim.until(Level.ALARM, 15, fire()) is not None


def test_no_level_above_watch_before_five_frames():
    sim = Sim(fps=0.5, warmup=0)
    sim.run(8, fire())  # 4 frames
    assert sim.level <= Level.WATCH
    sim.run(2, fire())
    assert sim.level == Level.ALARM


def test_uneven_frame_times():
    rng = random.Random(3)
    engine, now = CameraEngine(), 0.0
    for _ in range(40):
        now += rng.uniform(0.1, 0.9)
        engine.update(now, [])
    start = now
    while now - start < 10 and engine.level < Level.ALARM:
        now += rng.uniform(0.1, 0.9)
        engine.update(now, [fire()])
    assert engine.level == Level.ALARM


def test_camera_outage_does_not_count_as_clear():
    sim = Sim()
    sim.run(6, fire())
    sim.ack()
    sim.run(10)      # 10 clear seconds, then the camera goes blind
    sim.now += 60
    sim.events += sim.engine.tick(sim.now)
    assert sim.level == Level.ALARM
    sim.run(10)
    assert sim.level == Level.ALARM
    sim.run(6)
    assert sim.level == Level.NORMAL


def test_monitoring_flag():
    sim = Sim(warmup=0)
    assert not sim.engine.is_monitoring(sim.now)
    sim.run(1)
    assert sim.engine.is_monitoring(sim.now)
    assert not sim.engine.is_monitoring(sim.now + 5)
    slow = Sim(fps=0.2, warmup=60)  # one frame every 5 s is not monitoring
    assert not slow.engine.is_monitoring(slow.now)


# ---------------------------------------------------------- notifications

def test_alarm_reminder_every_60_seconds_until_acknowledged():
    sim = Sim()
    sim.run(6, fire())
    sim.run(185)
    assert sim.count(EventKind.REMINDER) == 3
    sim.ack()
    sim.run(5, fire())
    sim.run(120, fire())
    assert sim.count(EventKind.REMINDER) == 3


def test_warning_moves_to_the_next_contact():
    sim = Sim()
    sim.until(Level.WARNING, 10, smoke())
    sim.run(125)
    ranks = [e.contact_rank for e in sim.events if e.level == Level.WARNING]
    assert ranks == [0, 1, 2]


def test_alarm_goes_to_everyone_at_once():
    sim = Sim()
    sim.run(6, fire())
    assert sim.events[-1].level == Level.ALARM
    assert sim.events[-1].contact_rank is None


def test_reminders_continue_when_the_camera_dies_without_a_burst():
    sim = Sim()
    sim.run(6, fire())
    assert [e.kind for e in sim.engine.tick(sim.now + 300)] == [EventKind.REMINDER]
    assert sim.engine.tick(sim.now + 301) == []


# ------------------------------------------------------------ ignore zones

def test_ignore_zone_hides_fire_inside_it():
    sim = Sim(ignore_zones=[Box(0.3, 0.3, 0.7, 0.7)])
    sim.run(30, fire())
    assert sim.events == []


def test_fire_growing_out_of_the_zone_is_detected():
    sim = Sim(ignore_zones=[Box(0.4, 0.4, 0.6, 0.6)])
    sim.run(8, fire(Box(0.35, 0.3, 0.65, 0.65)))
    assert sim.level == Level.ALARM


def test_ignore_zone_works_for_tiny_boxes():
    tiny = Box(0.5000, 0.5, 0.5005, 0.5005)
    sim = Sim(ignore_zones=[Box(0.1, 0.1, 0.2, 0.2)])
    sim.run(8, fire(tiny))
    assert sim.level == Level.ALARM


# ------------------------------------------------------- what the agent can do

def test_agent_can_raise_but_never_lower():
    sim = Sim()
    with pytest.raises(ValueError):
        sim.engine.raise_level(sim.now, Level.ALARM, "no incident")
    sim.until(Level.WATCH, 5, fire())
    event = sim.engine.raise_level(sim.now, Level.WARNING, "looks like smoke")[0]
    assert (event.source, event.contact_rank) == ("agent", 0)
    sim.engine.raise_level(sim.now, Level.ALARM, "flames visible")
    for level in Level:
        with pytest.raises(ValueError):
            sim.engine.raise_level(sim.now, level, "false alarm, steam")
    assert sim.level == Level.ALARM
    assert sim.engine.sound == Sound.SIREN


# ------------------------------------------------------------------ general

@pytest.mark.parametrize("bad", [
    {"fire_confidence": 0}, {"watch_ratio": 1.5}, {"clear_s": -1},
    {"min_frames": 1}, {"reminder_s": float("nan")},
])
def test_bad_settings_are_rejected(bad):
    with pytest.raises(ValueError):
        EngineConfig(**bad)


def test_random_input_never_lowers_a_level_without_the_rules():
    rng = random.Random(1)
    for _ in range(30):
        sim = Sim(fps=rng.choice([1, 5, 10]))
        rate = rng.random()
        for _ in range(400):
            before, acked = sim.level, sim.engine.acknowledged
            dets = [rng.choice([fire, smoke])(square(rng.uniform(0.01, 0.1)))] if rng.random() < rate else []
            sim.run(1 / sim.fps, *dets)
            if sim.level < before:
                assert sim.level == Level.NORMAL and not dets
                assert acked or before == Level.WATCH
            if rng.random() < 0.02:
                sim.ack()


def test_engine_uses_only_the_standard_library():
    tree = ast.parse(Path(engine_module.__file__).read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            names.add(node.module.split(".")[0])
    assert names <= set(sys.stdlib_module_names)


def _smoke_run(boxes, seconds=40):
    """Highest level when the same boxes are seen five times a second."""
    engine, highest = CameraEngine(), Level.NORMAL
    for i in range(seconds * 5):
        t = i / 5
        engine.update(t, [Detection("smoke" if len(b) == 4 else b[4], 0.8, Box(*b[:4])) for b in boxes(t)])
        highest = max(highest, engine.level)
    return highest


def test_smoke_that_fills_the_whole_picture_from_nowhere_is_only_watched():
    whole = (0.0, 0.03, 1.0, 0.97)
    assert _smoke_run(lambda t: [whole]) == Level.WATCH                       # an empty ceiling
    assert _smoke_run(lambda t: [(0.4, 0.5, 0.6, 0.9)] if t < 1 else [whole]) == Level.ALARM  # it began small
    assert _smoke_run(lambda t: [whole, (0.4, 0.4, 0.5, 0.5, "fire")]) == Level.ALARM          # with flames
    assert _smoke_run(lambda t: [(0.4, 0.5, 0.6, 0.9)] if t == 5 else [whole]) == Level.WATCH  # one mistake is not enough
