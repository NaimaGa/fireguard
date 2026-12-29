"""Cameras, health checks and the monitor, with simulated cameras."""

import threading
import time

import cv2
import numpy as np
import pytest

from app import camera as camera_module
from app.camera import Camera, Health, HealthCheck, parse_source, safe_source, view_problem
from app.engine import Box, Detection, EventKind, Level
from app.monitor import Monitor

RNG = np.random.default_rng(0)


def room(brightness=1.0, noise=4):
    """A simple indoor scene with edges and sensor noise."""
    image = np.full((240, 320, 3), 120, np.uint8)
    cv2.rectangle(image, (30, 60), (120, 200), (60, 80, 110), -1)
    cv2.rectangle(image, (180, 20), (280, 110), (210, 220, 215), -1)
    noisy = image * brightness + RNG.normal(0, noise, image.shape)
    return np.clip(noisy, 0, 255).astype(np.uint8)


def wait_for(condition, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False


class FakeCapture:
    """`script` gives a picture, None for a failed read, or a function to call."""

    def __init__(self, script=room, opened=True, delay=0.01):
        self.script, self.opened, self.delay = script, opened, delay
        self.reads, self.released = 0, False

    def isOpened(self):
        return self.opened

    def read(self):
        time.sleep(self.delay)
        self.reads += 1
        image = self.script()
        return image is not None, image

    def get(self, _):
        return 100.0

    def release(self):
        self.released = True


@pytest.fixture
def cameras():
    made = []

    def make(opener, **kwargs):
        camera = Camera(kwargs.pop("source", "rtsp://test/1"), opener=opener, **kwargs)
        made.append(camera)
        return camera

    yield make
    for camera in made:
        camera.stop()


# ----------------------------------------------------------------- sources

def test_sources():
    assert parse_source("0") == 0
    assert parse_source(" 1 ") == 1
    assert parse_source("rtsp://a/b") == "rtsp://a/b"
    with pytest.raises(ValueError):
        parse_source("  ")


@pytest.mark.parametrize("source, shown", [
    ("rtsp://admin:secret@10.0.0.5:554/live", "rtsp://10.0.0.5:554/live"),
    ("rtsp://admin:se/c?r@et@10.0.0.5/live?token=secret", "rtsp://10.0.0.5/live"),
    ("http://10.0.0.5/video?user=a&pwd=secret", "http://10.0.0.5/video"),
    (0, "0"),
])
def test_passwords_never_appear(source, shown):
    assert safe_source(source) == shown


def test_opencv_does_not_print_the_password(capfd):
    camera = Camera("rtsp://admin:topsecret@127.0.0.1:1/x")
    camera.start()
    assert wait_for(lambda: camera.state().health == Health.OFFLINE, 20)
    camera.stop()
    out, err = capfd.readouterr()
    assert "topsecret" not in out + err + camera.state().reason


# ------------------------------------------------------------------ health

@pytest.mark.parametrize("image, expected", [
    (room(), ""),
    (room(0.35), ""),                                                   # dim room
    (room(0.02, 2), "black"),
    (room(0.18, 2), "dark"),
    (np.full((240, 320, 3), 200, np.uint8), "covered"),
    (np.repeat(np.linspace(40, 90, 320, dtype=np.uint8)[None, :, None], 240, 0).repeat(3, 2), "covered"),  # a hand
])
def test_view_problem(image, expected):
    assert view_problem(image) == expected


def test_a_flame_in_a_dark_room_is_not_black():
    image = room(0.02, 2)
    cv2.circle(image, (160, 120), 14, (60, 160, 255), -1)
    assert view_problem(image) == ""


def feed(check, seconds, picture, start=0.0):
    for i in range(round(seconds * 2)):
        state = check.update(start + i / 2, picture())
    return state


def test_short_cover_is_ignored_long_cover_is_blocked_then_recovers():
    check = HealthCheck()
    dark = lambda: room(0.02, 2)
    assert feed(check, 4, room, 0).health == Health.OK
    assert feed(check, 3, dark, 4).health == Health.OK
    state = feed(check, 6, dark, 7)
    assert (state.health, state.reason) == (Health.BLOCKED, "black")
    assert feed(check, 4, room, 13).health == Health.OK


def test_frozen_picture_is_offline():
    still = room()
    check = HealthCheck()
    assert feed(check, 14, lambda: still).health == Health.OK
    assert feed(check, 4, lambda: still, 14).reason == "frozen"
    assert feed(check, 1, room, 18).health == Health.OK


# ------------------------------------------------------------------ camera

def test_newest_frame_only(cameras):
    camera = cameras(lambda _: FakeCapture())
    camera.start()
    assert wait_for(lambda: camera.newest() is not None)
    first = camera.newest()
    time.sleep(0.3)
    later = camera.newest(first.seq)
    assert later.seq > first.seq + 5
    assert time.monotonic() - later.time < 0.1
    assert camera.newest(later.seq + 1000) is None


def test_disconnected_camera_reconnects(cameras, monkeypatch):
    monkeypatch.setattr(camera_module, "NO_FRAME_S", 0.3)
    left = iter([room()] * 20)
    captures = [FakeCapture(lambda: next(left, None)), FakeCapture(opened=False), FakeCapture()]
    opened = []
    camera = cameras(lambda _: opened.append(captures[len(opened)]) or opened[-1])
    camera.start()
    assert wait_for(lambda: camera.state().health == Health.OK)
    assert wait_for(lambda: camera.state().health == Health.OFFLINE)
    assert wait_for(lambda: camera.state().health == Health.OK, 10)
    assert len(opened) == 3
    assert captures[0].released and captures[1].released


def test_one_failed_read_is_tolerated(cameras):
    pictures = iter([room(), None, room()])
    opens = []
    camera = cameras(lambda _: opens.append(1) or FakeCapture(lambda: next(pictures, None)))
    camera.start()
    assert wait_for(lambda: camera.newest() is not None and camera.newest().seq == 2)
    assert len(opens) == 1


def test_opener_that_crashes_is_reported_without_details(cameras):
    def crash(source):
        raise RuntimeError(f"cannot open {source} password=secret")

    camera = cameras(crash)
    camera.start()
    assert wait_for(lambda: camera.state().health == Health.OFFLINE)
    assert camera.state().reason == "camera error (RuntimeError)"


def test_stuck_reader_is_replaced(cameras):
    release = threading.Event()
    captures = iter([FakeCapture(lambda: release.wait(20) and None), FakeCapture()])
    camera = cameras(lambda _: next(captures))
    camera.start()
    time.sleep(0.2)
    now = time.monotonic()
    assert not camera.replace_if_stuck(now + 10)
    assert camera.replace_if_stuck(now + 60)
    assert wait_for(lambda: camera.state().health == Health.OK)
    release.set()


def test_missing_file_and_finished_file(cameras, tmp_path):
    missing = Camera(str(tmp_path / "none.mp4"))
    missing.start()
    assert wait_for(lambda: missing.state().reason == "file not found")
    missing.stop()

    path = tmp_path / "short.mp4"
    path.write_bytes(b"x")
    left = iter([room()] * 5)
    camera = cameras(lambda _: FakeCapture(lambda: next(left, None)), source=str(path))
    camera.start()
    assert wait_for(lambda: camera.state().reason == "video ended")
    assert camera.state().health == Health.OFFLINE


# ----------------------------------------------------------------- monitor

class FakeDetector:
    """A picture whose first pixel is 255 is on fire; 254 makes the model crash."""

    def detect(self, image):
        time.sleep(0.005)
        if image[0, 0, 0] == 254:
            raise RuntimeError("model crashed")
        return [Detection("fire", 0.9, Box(0.4, 0.4, 0.6, 0.6))] if image[0, 0, 0] == 255 else []


def marked(value):
    def picture():
        image = room()
        image[0, 0, 0] = value
        return image
    return picture


@pytest.fixture
def monitor():
    events, health = [], []
    made = Monitor(FakeDetector(), lambda *a: events.append(a), lambda *a: health.append(a), fps=20)
    made.events, made.health = events, health
    yield made
    made.stop()


def add(monitor, camera_id, script, **kwargs):
    monitor.add(camera_id, Camera("rtsp://test/1", opener=lambda _: FakeCapture(script, **kwargs)))


def test_fire_on_one_camera_only(monitor):
    add(monitor, 1, marked(255))
    add(monitor, 2, marked(0))
    monitor.start()
    assert wait_for(lambda: monitor.status(1).level == Level.ALARM, 10)
    assert monitor.status(2).label == "NORMAL"
    raised = [(c, e.level) for c, e, *_ in monitor.events if e.kind == EventKind.LEVEL_RAISED]
    assert {c for c, _ in raised} == {1}
    assert monitor.events[-1][2].image.shape == (240, 320, 3)  # evidence comes with the event
    assert monitor.acknowledge(1)
    assert not monitor.acknowledge(1)
    assert monitor.status(1).acknowledged


def test_broken_cameras_do_not_stop_the_good_one_and_are_never_green(monitor):
    add(monitor, 1, room, opened=False)
    add(monitor, 2, marked(254))
    add(monitor, 3, marked(0))
    monitor.start()
    assert wait_for(lambda: monitor.status(3).label == "NORMAL")
    assert wait_for(lambda: monitor.status(1).label == "CAMERA OFFLINE")
    assert monitor.status(2).label == "STARTING"
    assert not monitor.status(2).monitoring
    assert wait_for(lambda: any(c == 1 and s.health == Health.OFFLINE for c, s in monitor.health))
    time.sleep(1)
    assert monitor.status(3).analyzed_fps > 0


def test_covered_camera_is_still_analyzed(monitor):
    def dark_fire():
        image = np.zeros((240, 320, 3), np.uint8)
        image[0, 0, 0] = 255
        return image

    camera = Camera("rtsp://test/1", opener=lambda _: FakeCapture(dark_fire),
                    health_check=HealthCheck(blocked_after_s=0))
    monitor.add(1, camera)
    monitor.start()
    assert wait_for(lambda: monitor.status(1).health == Health.BLOCKED)
    assert monitor.status(1).label == "CAMERA BLOCKED"
    assert not monitor.status(1).monitoring
    assert wait_for(lambda: monitor.status(1).label == "ALARM", 10)


def test_failing_event_handler_does_not_stop_analysis(monitor):
    def broken(*_):
        raise RuntimeError("telegram is down")

    monitor._on_event = broken
    add(monitor, 1, marked(255))
    monitor.start()
    assert wait_for(lambda: monitor.status(1).level == Level.ALARM, 10)


def test_slow_model_drops_frames_instead_of_falling_behind():
    class Slow(FakeDetector):
        def detect(self, image):
            time.sleep(0.2)
            return super().detect(image)

    monitor = Monitor(Slow())
    add(monitor, 1, room)
    add(monitor, 2, room)
    monitor.start()
    time.sleep(3)
    for camera_id in (1, 2):
        watched = monitor._cameras[camera_id]
        assert time.monotonic() - watched.frame.time < 1.0
        assert 4 <= len(watched.analyzed) <= 9  # both cameras get a fair share
    monitor.stop()
