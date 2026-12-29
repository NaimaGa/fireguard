"""YOLO wrapper: a video frame goes in, smoke and fire detections come out.

This is the only application file that knows about Ultralytics (AGPL-3.0). To use
another model, write a class with the same `detect(frame)` method.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Mapping, Optional

from app.engine import FIRE, SMOKE, Box, Detection

DEFAULT_WEIGHTS = Path(__file__).resolve().parent.parent / "models" / "fire_smoke.pt"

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
            import numpy as np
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
        self.detect(np.zeros((480, 640, 3), dtype=np.uint8))  # the first call is slow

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
        return [
            Detection(self.classes[int(number)], float(confidence), Box(*map(float, corners)))
            for number, confidence, corners in zip(
                boxes.cls.tolist(), boxes.conf.tolist(), boxes.xyxyn.tolist()
            )
        ]
