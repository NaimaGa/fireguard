"""YOLO wrapper: a video frame goes in, smoke and fire detections come out.

This is the only application file that knows about Ultralytics (AGPL-3.0). To use
another model, write a class with the same `detect(frame)` method.
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Mapping, Optional

import cv2
import numpy as np

from app.camera import too_dark
from app.engine import FIRE, SMOKE, Box, Detection, _union_area

log = logging.getLogger(__name__)

DEFAULT_WEIGHTS = Path(__file__).resolve().parent.parent / "models" / "fire_smoke.pt"
DEFAULT_PEOPLE_WEIGHTS = DEFAULT_WEIGHTS.with_name("people.pt")

# Dark hair or clothes close to the camera look like smoke to the model. Smoke that is
# mostly one or more people is not counted. Fire is always counted.
PERSON_CONFIDENCE = 0.40
PERSON_COVER = 0.60
# In a dim picture people are harder to find: look in a brightened copy too, and accept less.
DIM = 140
DIM_CONFIDENCE = 0.25
DIM_COVER = 0.50

# Exact names only: "no_fire" or "fire hydrant" must never count as fire.
_ALIASES = {
    "smoke": SMOKE,
    "fire": FIRE,
    "flame": FIRE,
    "flames": FIRE,
}


class ModelNotReady(RuntimeError):
    """No usable fire/smoke model. The system must not report that it is monitoring."""


def weights_path() -> Path:
    return Path(os.environ.get("FIREGUARD_WEIGHTS") or DEFAULT_WEIGHTS)


def map_classes(names: Mapping[int, str]) -> dict[int, str]:
    """Map the model's own class numbers to "smoke" and "fire"."""
    mapped = {
        int(number): _ALIASES[name.strip().lower()]
        for number, name in names.items()
        if name.strip().lower() in _ALIASES
    }
    missing = {SMOKE, FIRE} - set(mapped.values())
    if missing:
        shown = ", ".join(list(names.values())[:8]) or "none"
        raise ModelNotReady(
            f"This model has no class for: {', '.join(sorted(missing))}. "
            f"Its classes are: {shown}{', ...' if len(names) > 8 else ''}. "
            "A standard COCO model cannot detect fire. Use fire/smoke weights."
        )
    return mapped


def without_people(found: list[Detection], people: list[Box], cover: float = PERSON_COVER) -> list[Detection]:
    """Drop smoke boxes that people cover for at least `cover`. Never drops fire."""
    def covered(box: Box) -> float:
        inside = [part for p in people if (part := Box(max(box.x1, p.x1), max(box.y1, p.y1),
                                                       min(box.x2, p.x2), min(box.y2, p.y2))).is_valid()]
        return _union_area(inside) / box.area if inside else 0.0

    return [d for d in found if d.label != SMOKE or covered(d.box) < cover]


def brightness(frame) -> float:
    return float(np.percentile(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), 95))


def brightened(frame, light: float):
    return cv2.convertScaleAbs(cv2.GaussianBlur(frame, (3, 3), 0), alpha=min(6.0, 200 / max(light, 1.0)))


class FireSmokeDetector:
    """One loaded model, safe to share between camera threads."""

    def __init__(
        self,
        weights: Optional[Path] = None,
        min_confidence: float = 0.25,
        image_size: int = 640,
    ) -> None:
        """`min_confidence` must not be above the engine thresholds, which decide."""
        path = Path(weights) if weights else weights_path()
        if path.suffix != ".pt":
            raise ModelNotReady(f"The weights must be a .pt file: {path}")
        if not path.is_file():  # check first: Ultralytics may download a COCO model instead
            raise ModelNotReady(f"No model at {path}. Run: python scripts/get_weights.py")

        # Both must be set before the import.
        os.environ.setdefault("YOLO_AUTOINSTALL", "false")
        os.environ.setdefault("YOLO_VERBOSE", "false")
        try:
            from ultralytics import YOLO, settings
        except ImportError as error:
            raise ModelNotReady(f"Ultralytics is not installed correctly: {error}") from error
        settings.update({"sync": False})  # no usage statistics leave this computer

        try:
            self._model = YOLO(str(path), task="detect")
            names = dict(self._model.names)
        except Exception as error:  # a damaged file can fail in many ways
            raise ModelNotReady(f"Could not load {path.name}: {error}") from error
        self.classes = map_classes(names)
        self.path = path
        self.min_confidence = min_confidence
        self.image_size = image_size
        self._lock = threading.Lock()
        self._people = None
        empty = np.zeros((480, 640, 3), dtype=np.uint8)
        self.detect(empty)  # the first call is slow

        # Optional: without this file everything works as before, with more false alarms.
        people = path.with_name(DEFAULT_PEOPLE_WEIGHTS.name)
        if people.is_file():
            try:
                self._people = YOLO(str(people), task="pose")
                if self._people.names.get(0) != "person":
                    raise ValueError("class 0 is not a person")
                self._find_people(empty)
            except Exception as error:
                self._people = None
                log.warning("Smoke is not compared with people, %s cannot be used: %s", people.name, type(error).__name__)

    def detect(self, frame) -> list[Detection]:
        """`frame` is an OpenCV image (height x width x 3, BGR)."""
        with self._lock:  # an Ultralytics model is not thread-safe
            result = self._model.predict(
                frame,
                conf=self.min_confidence,
                imgsz=self.image_size,
                classes=list(self.classes),
                device="cpu",
                verbose=False,
            )[0]
        boxes = result.boxes
        found = [
            Detection(self.classes[int(number)], float(confidence), Box(*map(float, corners)))
            for number, confidence, corners in zip(
                boxes.cls.tolist(), boxes.conf.tolist(), boxes.xyxyn.tolist()
            )
        ]
        if not any(d.label == SMOKE for d in found):
            return found
        if too_dark(frame):  # shadows look like smoke; the camera is shown as "too dark". Fire still counts.
            return [d for d in found if d.label != SMOKE]
        if self._people is None:
            return found
        try:
            light = brightness(frame)
            if light >= DIM:
                return without_people(found, self._find_people(frame))
            people = self._find_people(frame, DIM_CONFIDENCE)
            people += self._find_people(brightened(frame, light), DIM_CONFIDENCE)
            return without_people(found, people, DIM_COVER)
        except Exception as error:  # when in doubt the smoke counts
            log.warning("Could not look for people: %s", type(error).__name__)
            return found

    def _find_people(self, frame, confidence: float = PERSON_CONFIDENCE) -> list[Box]:
        with self._lock:
            result = self._people.predict(frame, conf=confidence, imgsz=self.image_size,
                                          classes=[0], device="cpu", verbose=False)[0]
        return [Box(*map(float, corners)) for corners in result.boxes.xyxyn.tolist()]
