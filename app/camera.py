"""Read cameras: one thread each, newest frame only, reconnect, health checks."""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable, Optional, Union

# Must be set before OpenCV is used. Its messages can contain the camera password.
os.environ.setdefault("OPENCV_LOG_LEVEL", "SILENT")
os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL", "-8")
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

import cv2
import numpy as np

NO_FRAME_S = 5.0          # no new frame for this long = offline
CONNECT_S = 15.0          # time allowed for the first frame
STUCK_S = 45.0            # one open or read call that never returns
MAX_REPLACED_THREADS = 3
MAX_BACKOFF_S = 30.0


class Health(str, Enum):
    CONNECTING = "connecting"
    OK = "ok"
    OFFLINE = "offline"   # disconnected or frozen
    BLOCKED = "blocked"   # black or covered; the frames are still analyzed


@dataclass(frozen=True)
class CameraState:
    health: Health
    reason: str = ""


@dataclass(frozen=True)
class Frame:
    seq: int
    time: float  # time.monotonic() when it arrived
    image: np.ndarray


# ------------------------------------------------------------------ source

def parse_source(source: Union[str, int]) -> Union[str, int]:
    """"0" is the first webcam. Anything else is a stream address or a file."""
    text = str(source).strip()
    if not text:
        raise ValueError("the camera source is empty")
    return int(text) if text.isdigit() else text


def is_stream(source: Union[str, int]) -> bool:
    return isinstance(source, str) and re.match(r"^[a-z][a-z0-9+.-]*://", source, re.I) is not None


def safe_source(source: Union[str, int]) -> str:
    """The source without user name, password or address parameters, for logs and the browser."""
    text = str(source)
    if not is_stream(text):
        return text
    scheme, rest = text.split("://", 1)
    # Cut at the LAST @: a password may contain "/", "?" or "@" itself.
    host = rest.rsplit("@", 1)[-1]
    return f"{scheme}://{re.split(r'[?#]', host)[0]}"


def open_capture(source: Union[str, int]):
    if isinstance(source, int):
        capture = None
        if sys.platform == "win32":  # opens much faster than the default on Windows
            capture = cv2.VideoCapture(source, cv2.CAP_DSHOW)
        if capture is None or not capture.isOpened():
            capture = cv2.VideoCapture(source)
        capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return capture
    if is_stream(source):
        return cv2.VideoCapture(source, cv2.CAP_FFMPEG, [
            cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 10_000,
            cv2.CAP_PROP_READ_TIMEOUT_MSEC, 10_000,
        ])
    return cv2.VideoCapture(source)


# ------------------------------------------------------------------ health

class HealthCheck:
    """Finds black, covered and frozen pictures. Time comes from the caller."""

    def __init__(self, blocked_after_s: float = 5.0, clear_after_s: float = 2.0, frozen_after_s: float = 15.0) -> None:
        self.blocked_after_s = blocked_after_s
        self.clear_after_s = clear_after_s
        self.frozen_after_s = frozen_after_s
        self.reset()

    def reset(self) -> None:
        self._state = CameraState(Health.OK)
        self._bad_since: Optional[float] = None
        self._good_since: Optional[float] = None
        self._sample: Optional[np.ndarray] = None
        self._same_since: Optional[float] = None

    def update(self, now: float, image: np.ndarray) -> CameraState:
        sample = image[::8, ::8]
        if self._sample is None or not np.array_equal(sample, self._sample):
            self._sample, self._same_since = sample.copy(), now

        problem = view_problem(image)
        if problem:
            self._good_since = None
            if self._bad_since is None:
                self._bad_since = now
            if now - self._bad_since >= self.blocked_after_s:
                self._state = CameraState(Health.BLOCKED, problem)
        else:
            self._bad_since = None
            if self._good_since is None:
                self._good_since = now
            if now - self._good_since >= self.clear_after_s:
                self._state = CameraState(Health.OK)

        # A real sensor always has some noise; identical pictures mean a frozen stream.
        if self._state.health == Health.OK and now - self._same_since >= self.frozen_after_s:
            return CameraState(Health.OFFLINE, "frozen")
        return self._state


def too_dark(image: np.ndarray) -> bool:
    """Too dark to tell smoke from shadow. A flame or a lamp in the picture gives enough light."""
    small = cv2.cvtColor(cv2.resize(image, (160, 120), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    return np.percentile(small, 95) < 60 and np.percentile(small, 99.5) < 120


def view_problem(image: np.ndarray) -> str:
    """"black", "dark", "covered" or "". Dense smoke can also look "covered"."""
    small = cv2.resize(image, (160, 120), interpolation=cv2.INTER_AREA)
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    if np.percentile(gray, 99.5) < 20:
        return "black"
    if too_dark(image):
        return "dark"
    # Something close to the lens gives smooth shading without any edge.
    edges = cv2.absdiff(gray[:, 3:], gray[:, :-3]).max(), cv2.absdiff(gray[3:], gray[:-3]).max()
    return "covered" if max(edges) < 10 else ""


# ------------------------------------------------------------------ camera

class Camera:
    def __init__(
        self,
        source: Union[str, int],
        loop: bool = False,
        opener: Callable = open_capture,
        health_check: Optional[HealthCheck] = None,
    ) -> None:
        """`loop` restarts a video file when it ends; otherwise the camera goes offline."""
        self.source = parse_source(source)
        self.is_file = isinstance(self.source, str) and not is_stream(self.source)
        self.loop = loop
        self._open = opener
        self._check = health_check or HealthCheck()
        self._new_frame = threading.Condition()
        self._frame: Optional[Frame] = None
        self._picture_state = CameraState(Health.OK)
        self._error = ""
        self._ended = False
        self._started_at = 0.0
        self._busy_since = 0.0
        self._stop: Optional[threading.Event] = None
        self._thread: Optional[threading.Thread] = None
        self._replaced = 0

    # -- control

    def start(self) -> None:
        self._started_at = time.monotonic()
        self._start_reader()

    def stop(self) -> None:
        if self._stop:
            self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)

    def newest(self, after_seq: int = 0) -> Optional[Frame]:
        """The newest frame, or None if it was already seen. Older ones are skipped."""
        frame = self._frame
        return frame if frame is not None and frame.seq > after_seq else None

    def state(self, now: Optional[float] = None) -> CameraState:
        now = time.monotonic() if now is None else now
        if self._ended:
            return CameraState(Health.OFFLINE, "video ended")
        if self._frame is None:
            if self._error:
                return CameraState(Health.OFFLINE, self._error)
            if now - self._started_at < CONNECT_S:
                return CameraState(Health.CONNECTING)
            return CameraState(Health.OFFLINE, "no answer")
        if now - self._frame.time > NO_FRAME_S:
            return CameraState(Health.OFFLINE, self._error or "no new frames")
        return self._picture_state

    def replace_if_stuck(self, now: float) -> bool:
        """Some drivers never return from a call. Leave that thread and start another."""
        if (self._thread is None or not self._thread.is_alive() or now - self._busy_since < STUCK_S
                or self._replaced >= MAX_REPLACED_THREADS):
            return False
        self._replaced += 1
        self._stop.set()
        self._start_reader()
        return True

    # -- reader thread

    def _start_reader(self) -> None:
        self._busy_since = time.monotonic()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, args=(self._stop,), name=f"camera {safe_source(self.source)}", daemon=True)
        self._thread.start()

    def _run(self, stop: threading.Event) -> None:
        wait = 1.0
        while not stop.is_set():
            got_frames = False
            capture = None
            try:
                if self.is_file and not Path(self.source).is_file():
                    raise FileNotFoundError
                self._busy_since = time.monotonic()
                capture = self._open(self.source)
                if stop.is_set():
                    return
                if capture.isOpened():
                    got_frames = self._read(capture, stop)
                    problem = "disconnected" if got_frames else "no picture"
                else:
                    problem = "cannot connect"
            except FileNotFoundError:
                problem = "file not found"
            except Exception as error:  # the message could contain the address
                problem = f"camera error ({type(error).__name__})"
            finally:
                if capture is not None:
                    capture.release()
            if stop.is_set():
                return
            if self.is_file and got_frames:
                if not self.loop:
                    self._ended = True
                    return
                continue
            self._error = problem
            wait = 1.0 if got_frames else min(wait * 2, MAX_BACKOFF_S)
            self._waiting(stop, wait)

    def _waiting(self, stop: threading.Event, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end and not stop.is_set():
            self._busy_since = time.monotonic()  # waiting is not "stuck"
            stop.wait(min(1.0, seconds))

    def _read(self, capture, stop: threading.Event) -> bool:
        """Read until the camera fails. True if at least one frame arrived."""
        self._check.reset()
        got_frames, failures, next_check = False, 0, 0.0
        gap, due = 0.0, time.monotonic()
        if self.is_file:  # play a file at its real speed
            fps = capture.get(cv2.CAP_PROP_FPS)
            gap = 1 / (fps if 1 <= fps <= 240 else 25)
        while not stop.is_set():
            self._busy_since = time.monotonic()
            ok, image = capture.read()
            now = time.monotonic()
            if stop.is_set():
                break
            if not ok or image is None or image.size == 0:
                failures += 1
                if self.is_file or failures >= 10:
                    break
                stop.wait(0.1)
                continue
            failures, got_frames = 0, True
            if now >= next_check:
                next_check = now + 0.5
                self._picture_state = self._check.update(now, image)
            self._error = ""
            with self._new_frame:
                self._frame = Frame((self._frame.seq if self._frame else 0) + 1, now, image)
                self._new_frame.notify_all()
            if gap:
                due = max(due + gap, now - 1.0)
                stop.wait(max(0.0, due - now))
        return got_frames
