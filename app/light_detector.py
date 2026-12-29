"""The same fire/smoke model without PyTorch, for a small server (512 MB).

Used only by the online demo (`FIREGUARD_DETECTOR=light`). It does not look for people, so with a
real camera it gives more false alarms than `app/detector.py`.
"""

from __future__ import annotations

import threading
from pathlib import Path

import cv2
import numpy as np

from app.camera import too_dark
from app.detector import ModelNotReady
from app.engine import FIRE, SMOKE, Box, Detection

WEIGHTS = Path(__file__).resolve().parent.parent / "deploy" / "fire_smoke.onnx"
CLASSES = (SMOKE, FIRE)  # the order in the model


class LightDetector:
    def __init__(self, weights: Path = WEIGHTS, min_confidence: float = 0.25) -> None:
        if not weights.is_file():
            raise ModelNotReady(f"No model at {weights}.")
        try:
            self._net = cv2.dnn.readNetFromONNX(str(weights))
        except cv2.error as error:
            raise ModelNotReady(f"Could not load {weights.name}.") from error
        self.min_confidence = min_confidence
        self.size = 320  # fixed when the file was exported
        self._lock = threading.Lock()
        self.detect(np.zeros((480, 640, 3), dtype=np.uint8))

    def detect(self, frame) -> list[Detection]:
        """`frame` is an OpenCV image (height x width x 3, BGR)."""
        height, width = frame.shape[:2]
        scale = self.size / max(height, width)
        w, h = round(width * scale), round(height * scale)
        left, top = (self.size - w) // 2, (self.size - h) // 2
        square = np.full((self.size, self.size, 3), 114, dtype=np.uint8)
        square[top:top + h, left:left + w] = cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA)
        with self._lock:
            self._net.setInput(cv2.dnn.blobFromImage(square, 1 / 255, swapRB=True))
            rows = self._net.forward()[0].T  # centre x, centre y, width, height, smoke, fire
        found = []
        for number, label in enumerate(CLASSES):
            sure = rows[rows[:, 4 + number] >= self.min_confidence]
            corners = np.column_stack((sure[:, :2] - sure[:, 2:4] / 2, sure[:, 2:4]))
            scores = sure[:, 4 + number]
            for i in np.array(cv2.dnn.NMSBoxes(corners.tolist(), scores.tolist(), self.min_confidence, 0.7)).flatten():
                x, y, bw, bh = corners[i]
                box = Box(*(float(np.clip(v, 0, 1)) for v in
                            ((x - left) / w, (y - top) / h, (x + bw - left) / w, (y + bh - top) / h)))
                if box.is_valid() and not (label == SMOKE and too_dark(frame)):
                    found.append(Detection(label, float(scores[i]), box))
        return found
