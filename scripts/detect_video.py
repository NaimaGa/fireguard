"""Run the detector and the early-warning engine on a video file.

    python scripts/detect_video.py path/to/video.mp4

Prints every level change and saves a copy of the video with boxes.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2

from app.detector import FireSmokeDetector, ModelNotReady
from app.engine import CameraEngine, EventKind
from app.video import draw, read_video


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("video", type=Path)
    parser.add_argument("--weights", type=Path)
    parser.add_argument("--fps", type=float, default=5.0, help="frames analyzed per video second")
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--out", type=Path, help="default: <video>_fireguard.mp4 next to the video")
    args = parser.parse_args()
    if args.fps <= 0:
        parser.error("--fps must be above 0")

    try:
        detector = FireSmokeDetector(args.weights, image_size=args.imgsz)
    except ModelNotReady as error:
        print(f"MODEL NOT READY: {error}", file=sys.stderr)
        return 2
    print(f"Model: {detector.path.name}, classes: {detector.classes}")

    out = args.out or args.video.with_name(args.video.stem + "_fireguard.mp4")
    if out.resolve() == args.video.resolve():
        parser.error("--out must not be the input video")

    engine, writer, frames, busy = CameraEngine(), None, 0, 0.0
    try:
        for seconds, frame in read_video(args.video, args.fps):
            start = time.perf_counter()
            detections = detector.detect(frame)
            busy += time.perf_counter() - start
            frames += 1
            for event in engine.update(seconds, detections):
                if event.kind == EventKind.LEVEL_RAISED:
                    print(f"{seconds:7.1f} s  {event.level.name:8} {event.reason}")
                elif event.kind == EventKind.CLOSED:
                    print(f"{seconds:7.1f} s  NORMAL   {event.reason}")
            image = draw(frame, detections, engine.level, seconds)
            if writer is None:
                size = (image.shape[1], image.shape[0])
                writer = cv2.VideoWriter(str(out), cv2.VideoWriter_fourcc(*"mp4v"), args.fps, size)
                if not writer.isOpened():
                    raise OSError(f"cannot write {out}")
            writer.write(image)
    except OSError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    finally:
        if writer is not None:
            writer.release()

    speed = frames / busy
    print(f"Final level: {engine.level.name}. Analyzed {frames} frames.")
    print(f"This computer can analyze {speed:.1f} frames per second in total"
          + ("." if speed >= args.fps else f", less than the {args.fps:g} requested."))
    print(f"Saved: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
