"""Read recorded video at the analysis speed, and draw results on frames."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Iterator, Optional

import cv2

from app.engine import FIRE, Detection, Level

VIDEO_SUFFIXES = {".ogv", ".mp4", ".avi", ".mov", ".mkv", ".webm", ".m4v", ".mpg", ".mpeg"}

_LEVEL_COLORS = {  # BGR
    Level.NORMAL: (80, 170, 60),
    Level.WATCH: (0, 200, 235),
    Level.WARNING: (0, 130, 255),
    Level.ALARM: (40, 40, 230),
}


def read_video(path: Path, fps: float) -> Iterator[tuple[float, object]]:
    """Yield (seconds from the start, frame), about `fps` times per video second."""
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            raise OSError(f"cannot open video: {path}")
        native_fps = capture.get(cv2.CAP_PROP_FPS)
        if not 1 <= native_fps <= 240:
            native_fps = 25.0
        index, last_time, next_time = 0, -1.0, 0.0
        while capture.grab():
            # Phone videos have uneven frame times, so prefer the stored timestamp.
            seconds = capture.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
            if seconds <= last_time:
                seconds = index / native_fps if last_time < 0 else last_time + 1 / native_fps
            index, last_time = index + 1, seconds
            if seconds + 1e-6 < next_time:
                continue
            ok, frame = capture.retrieve()
            if not ok:
                continue
            next_time = max(next_time + 1 / fps, seconds)
            yield seconds, frame
        if index == 0:
            raise OSError(f"no readable frames in video: {path}")
    finally:
        capture.release()


def narrow(image, width: int):
    if image.shape[1] <= width:
        return image
    return cv2.resize(image, (width, round(image.shape[0] * width / image.shape[1])), interpolation=cv2.INTER_AREA)


def jpeg(image, quality: int) -> bytes:
    ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValueError("could not make a JPEG")
    return data.tobytes()


def draw(frame, detections: Iterable[Detection], level: Level, seconds: Optional[float] = None):
    """Return a copy of the frame with boxes and, if `seconds` is given, a status bar."""
    image = frame.copy()
    height, width = image.shape[:2]
    scale = max(0.5, width / 1100)
    thick = max(1, round(2 * scale))
    for det in detections:
        color = (40, 40, 230) if det.label == FIRE else (200, 160, 60)
        x1, y1 = int(det.box.x1 * width), int(det.box.y1 * height)
        x2, y2 = int(det.box.x2 * width), int(det.box.y2 * height)
        cv2.rectangle(image, (x1, y1), (x2, y2), color, thick)
        text = f"{det.label} {det.confidence:.0%}"
        (tw, th), base = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, thick)
        left = max(0, min(x1, width - tw - 6))
        bottom = max(y1, th + base + 4)
        cv2.rectangle(image, (left, bottom - th - base - 4), (left + tw + 6, bottom), color, -1)
        cv2.putText(image, text, (left + 3, bottom - base), cv2.FONT_HERSHEY_SIMPLEX,
                    scale, (255, 255, 255), thick, cv2.LINE_AA)
    if seconds is None:
        return image
    bar = int(44 * scale)
    cv2.rectangle(image, (0, height - bar), (width, height), _LEVEL_COLORS[level], -1)
    cv2.putText(image, f"{level.name}  {seconds:.1f} s", (10, height - int(13 * scale)),
                cv2.FONT_HERSHEY_SIMPLEX, scale, (255, 255, 255), thick, cv2.LINE_AA)
    return image
