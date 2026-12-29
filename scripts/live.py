"""Watch live cameras in a window. The web dashboard comes in Phase 5.

    python scripts/live.py                                  # first webcam
    python scripts/live.py --source 0 --source rtsp://...   # up to 4 cameras

Keys in the window: A = acknowledge, Q = quit.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.camera import Camera, Health, safe_source  # first: it silences OpenCV's own messages

import cv2
import numpy as np

from app.detector import FireSmokeDetector, ModelNotReady
from app.engine import EventKind, Level
from app.monitor import Monitor
from app.video import draw

SIZE = (640, 480)


def clock() -> str:
    return time.strftime("%H:%M:%S")


def picture(monitor: Monitor, camera_id: int, name: str):
    status, frame = monitor.status(camera_id), monitor.frame(camera_id)
    if frame is None or status.health == Health.OFFLINE:
        image = np.zeros((SIZE[1], SIZE[0], 3), dtype=np.uint8)
    else:
        image = draw(frame.image, status.detections, status.level)
        scale = min(SIZE[0] / image.shape[1], SIZE[1] / image.shape[0])
        image = cv2.resize(image, None, fx=scale, fy=scale)
        image = cv2.copyMakeBorder(image, 0, SIZE[1] - image.shape[0], 0, SIZE[0] - image.shape[1],
                                   cv2.BORDER_CONSTANT)
    green = status.label == "NORMAL"
    color = {Level.WATCH: (0, 200, 235), Level.WARNING: (0, 130, 255), Level.ALARM: (40, 40, 230)}.get(
        status.level, (80, 170, 60) if green else (110, 110, 110))
    text = f"{status.label}  {status.analyzed_fps:.1f} FPS  {name}"
    if status.acknowledged:
        text += "  (acknowledged)"
    if status.health_reason:
        text += f"  [{status.health_reason}]"
    cv2.rectangle(image, (0, 0), (SIZE[0], 34), color, -1)
    cv2.putText(image, text, (8, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    return image


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", action="append", help="0, 1, ... for a webcam, an rtsp:// address, or a file")
    parser.add_argument("--weights", type=Path)
    parser.add_argument("--imgsz", type=int, default=640, help="smaller, such as 416, is faster but sees less")
    parser.add_argument("--seconds", type=float, help="stop after this time")
    parser.add_argument("--no-window", action="store_true", help="only print messages")
    args = parser.parse_args()
    sources = args.source or ["0"]
    if len(sources) > 4:
        parser.error("at most 4 cameras")
    logging.basicConfig(level=logging.WARNING)

    try:
        detector = FireSmokeDetector(args.weights, image_size=args.imgsz)
    except ModelNotReady as error:
        print(f"MODEL NOT READY: {error}", file=sys.stderr)
        return 2

    names = {i: safe_source(source) for i, source in enumerate(sources, 1)}

    messages = {
        EventKind.NEXT_CONTACT: "WARNING not acknowledged for 60 s: would go to the next contact (press A)",
        EventKind.REMINDER: "ALARM not acknowledged: reminder (press A)",
        EventKind.ACKNOWLEDGED: "acknowledged",
        EventKind.CLOSED: "clear for 15 s: back to NORMAL",
    }

    def on_event(camera_id, event, frame, detections) -> None:
        if event.kind == EventKind.LEVEL_RAISED:
            print(f"{clock()}  [{names[camera_id]}] {event.level.name}: {event.reason}", flush=True)
        else:
            print(f"{clock()}  [{names[camera_id]}] {messages[event.kind]}", flush=True)

    def on_health(camera_id, state) -> None:
        print(f"{clock()}  [{names[camera_id]}] camera {state.health.value} {state.reason}", flush=True)

    monitor = Monitor(detector, on_event, on_health)
    for camera_id, source in enumerate(sources, 1):
        monitor.add(camera_id, Camera(source))
    monitor.start()
    started = time.monotonic()
    try:
        while args.seconds is None or time.monotonic() - started < args.seconds:
            if args.no_window:
                time.sleep(0.2)
                continue
            tiles = [picture(monitor, i, name) for i, name in names.items()]
            if len(tiles) == 3:
                tiles.append(np.zeros_like(tiles[0]))
            rows = [np.hstack(tiles[i:i + 2]) for i in range(0, len(tiles), 2)]
            cv2.imshow("FireGuard AI", np.vstack(rows))
            key = cv2.waitKey(40) & 0xFF
            if key in (ord("q"), ord("Q")):
                break
            if key in (ord("a"), ord("A")):
                for camera_id in names:
                    monitor.acknowledge(camera_id)
    except KeyboardInterrupt:
        pass
    finally:
        for camera_id, name in names.items():
            status = monitor.status(camera_id)
            print(f"[{name}] last status: {status.label}, {status.analyzed_fps:.1f} analyzed FPS")
        monitor.stop()
        if not args.no_window:
            cv2.destroyAllWindows()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
