"""Measure the detector and engine on folders of recorded video.

    python scripts/evaluate.py --fire videos/fire --nonfire videos/nonfire

Reports detection rate, seconds from the start of the video to WARNING, and false
alarms per hour. Every video is listed, including missed and unreadable ones.

Optional: videos/fire/visible.csv, with the second when smoke or flame becomes
clearly visible. It is needed to check the target "WARNING within 10 s":

    file,visible_at
    kitchen.mp4,12.5

Times are video time. They hold on a live camera only if the computer keeps up
with --fps, so the measured speed is reported too.
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.detector import FireSmokeDetector, ModelNotReady
from app.engine import CameraEngine, EventKind, Level
from app.video import VIDEO_SUFFIXES, read_video

TARGET_S = 10.0


@dataclass
class Result:
    file: str
    kind: str                          # "fire" or "nonfire"
    seconds: float = 0.0               # length that was analyzed
    frames: int = 0
    busy_seconds: float = 0.0
    watch_at: Optional[float] = None   # first time each level was reached
    warning_at: Optional[float] = None
    alarm_at: Optional[float] = None
    warnings: int = 0                  # incidents that reached WARNING or ALARM
    alarms: int = 0                    # incidents that reached ALARM
    visible_at: Optional[float] = None
    delay: Optional[float] = None      # warning_at - visible_at
    error: str = ""


def evaluate_video(path: Path, kind: str, detector, fps: float, visible_at: Optional[float] = None) -> Result:
    """A WARNING or ALARM is acknowledged at once, so that separate incidents in one
    long video are counted separately. The engine still needs 15 clear seconds."""
    result = Result(path.name, kind, visible_at=visible_at)
    engine = CameraEngine()
    warned = alarmed = False
    try:
        for seconds, frame in read_video(path, fps):
            start = time.perf_counter()
            detections = detector.detect(frame)
            result.busy_seconds += time.perf_counter() - start
            result.frames += 1
            result.seconds = seconds
            for event in engine.update(seconds, detections):
                if event.kind == EventKind.CLOSED:
                    warned = alarmed = False
                if event.kind != EventKind.LEVEL_RAISED:
                    continue
                if result.watch_at is None:
                    result.watch_at = seconds
                if event.level >= Level.WARNING:
                    if result.warning_at is None:
                        result.warning_at = seconds
                    result.warnings += not warned
                    warned = True
                if event.level == Level.ALARM:
                    if result.alarm_at is None:
                        result.alarm_at = seconds
                    result.alarms += not alarmed
                    alarmed = True
                engine.acknowledge(seconds)
    except OSError as error:
        result.error = str(error)
    if result.warning_at is not None and visible_at is not None:
        result.delay = result.warning_at - visible_at
    return result


def summarize(results: list[Result]) -> dict:
    fire = [r for r in results if r.kind == "fire" and not r.error]
    nonfire = [r for r in results if r.kind == "nonfire" and not r.error]
    # A WARNING before anything is visible is luck or a false alarm, not a detection.
    detected = [r for r in fire if r.warning_at is not None and (r.delay is None or r.delay >= 0)]
    timed = [r for r in fire if r.visible_at is not None]
    hours = sum(r.seconds for r in nonfire) / 3600
    busy = sum(r.busy_seconds for r in results)

    def ratio(part: float, whole: float) -> Optional[float]:
        return part / whole if whole else None

    return {
        "fire_videos": len(fire),
        "detected": len(detected),
        "detection_rate": ratio(len(detected), len(fire)),
        "median_seconds_from_start_to_warning":
            statistics.median(r.warning_at for r in detected) if detected else None,
        "worst_seconds_from_start_to_warning":
            max(r.warning_at for r in detected) if detected else None,
        "warnings_before_visible": sum(r.delay is not None and r.delay < 0 for r in fire),
        "videos_with_visible_time": len(timed),
        "within_10_s_of_visible": sum(r.delay is not None and 0 <= r.delay <= TARGET_S for r in timed),
        "nonfire_videos": len(nonfire),
        "nonfire_hours": hours,
        "false_warnings": sum(r.warnings for r in nonfire),
        "false_alarms": sum(r.alarms for r in nonfire),
        "false_warnings_per_hour": ratio(sum(r.warnings for r in nonfire), hours),
        "false_alarms_per_hour": ratio(sum(r.alarms for r in nonfire), hours),
        "unreadable_videos": sum(bool(r.error) for r in results),
        "analyzed_fps_possible": ratio(sum(r.frames for r in results), busy),
    }


def read_visible_times(folder: Path) -> dict[str, float]:
    path = folder / "visible.csv"
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return {row["file"].strip(): float(row["visible_at"]) for row in csv.DictReader(handle)}


def find_videos(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*") if p.suffix.lower() in VIDEO_SUFFIXES)


def show(value: Optional[float], unit: str = "") -> str:
    return "not measured" if value is None else f"{value:.1f}{unit}"


def print_report(results: list[Result], s: dict, fps: float) -> None:
    print(f"\n{'video':32} {'type':8} {'length':>8} {'WATCH':>7} {'WARNING':>8} {'ALARM':>7}  result")
    for r in results:
        if r.error:
            note = f"UNREADABLE: {r.error}"
        elif r.kind == "nonfire":
            note = f"FALSE x{r.warnings}" if r.warnings else "ok"
        elif r.warning_at is None:
            note = "MISSED" + (" (video under 5 s)" if r.seconds < 5 else "")
        elif r.delay is not None and r.delay < 0:
            note = "WARNING BEFORE VISIBLE"
        else:
            note = "detected" + (f", {r.delay:.1f} s after visible" if r.delay is not None else "")
        cells = ["-" if t is None else f"{t:.1f}" for t in (r.watch_at, r.warning_at, r.alarm_at)]
        print(f"{r.file[:32]:32} {r.kind:8} {r.seconds:7.1f}s {cells[0]:>7} {cells[1]:>8} {cells[2]:>7}  {note}")

    print("\nFire videos")
    rate = s["detection_rate"]
    print("  Detection rate (WARNING reached): "
          + ("not measured" if rate is None else f"{s['detected']}/{s['fire_videos']} = {rate:.0%}"))
    print(f"  Start of video to WARNING: median {show(s['median_seconds_from_start_to_warning'], ' s')}, "
          f"worst {show(s['worst_seconds_from_start_to_warning'], ' s')}")
    if s["videos_with_visible_time"]:
        print(f"  Target, WARNING within 10 s of visible: "
              f"{s['within_10_s_of_visible']}/{s['videos_with_visible_time']}")
    else:
        print("  Target, WARNING within 10 s of visible: not measured (no visible.csv)")
    print("Non-fire videos")
    print(f"  {s['nonfire_videos']} videos, {s['nonfire_hours']:.2f} hours")
    print(f"  False warnings per hour: {show(s['false_warnings_per_hour'])} ({s['false_warnings']} in total)")
    print(f"  False alarms per hour:   {show(s['false_alarms_per_hour'])} ({s['false_alarms']} in total)")
    if 0 < s["nonfire_hours"] < 1:
        print("  Less than 1 hour of video: the per-hour numbers are rough.")
    if s["unreadable_videos"]:
        print(f"Unreadable videos, not counted: {s['unreadable_videos']}")
    speed = s["analyzed_fps_possible"]
    print(f"Speed: this computer can analyze {show(speed, ' frames per second')}")
    if speed is not None and speed < fps:
        print(f"  WARNING: slower than --fps {fps:g}. For live results run again with --fps {max(speed, 0.5):.1f}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fire", type=Path, help="folder of videos that show smoke or fire")
    parser.add_argument("--nonfire", type=Path, help="folder of videos without smoke or fire")
    parser.add_argument("--weights", type=Path)
    parser.add_argument("--fps", type=float, default=5.0)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--out", type=Path, default=Path("evaluation.json"))
    args = parser.parse_args()
    if not (args.fire or args.nonfire):
        parser.error("give --fire, --nonfire, or both")
    if args.fps <= 0:
        parser.error("--fps must be above 0")

    jobs: list[tuple[Path, str, Optional[float]]] = []
    for folder, kind in ((args.fire, "fire"), (args.nonfire, "nonfire")):
        if folder is None:
            continue
        videos = find_videos(folder)
        if not videos:
            parser.error(f"no videos in {folder}")
        visible = read_visible_times(folder) if kind == "fire" else {}
        unknown = set(visible) - {v.name for v in videos}
        if unknown:
            parser.error(f"visible.csv names videos that are not there: {', '.join(sorted(unknown))}")
        jobs += [(video, kind, visible.get(video.name)) for video in videos]

    try:
        detector = FireSmokeDetector(args.weights, image_size=args.imgsz)
    except ModelNotReady as error:
        print(f"MODEL NOT READY: {error}", file=sys.stderr)
        return 2

    results = []
    for number, (video, kind, visible_at) in enumerate(jobs, 1):
        print(f"[{number}/{len(jobs)}] {video.name}", flush=True)
        results.append(evaluate_video(video, kind, detector, args.fps, visible_at))
    summary = summarize(results)
    print_report(results, summary, args.fps)
    args.out.write_text(json.dumps(
        {"weights": detector.path.name, "fps": args.fps, "imgsz": args.imgsz,
         "summary": summary, "videos": [asdict(r) for r in results]}, indent=2), encoding="utf-8")
    print(f"Saved: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
