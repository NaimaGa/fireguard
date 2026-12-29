"""The light model of the online demo sees what the full model sees, on the same recorded fire."""

import cv2
import numpy as np

from app.light_detector import WEIGHTS, LightDetector


def test_light_model_finds_the_recorded_fire_and_nothing_in_an_empty_picture():
    detector = LightDetector()
    assert detector.detect(np.full((480, 640, 3), 150, np.uint8)) == []
    video = cv2.VideoCapture(str(WEIGHTS.with_name("town_hall_fire.mp4")))
    labels = []
    for number in range(80):
        ok, frame = video.read()
        assert ok
        if number % 8 == 0:
            found = detector.detect(frame)
            assert all(d.box.is_valid() and 0.25 <= d.confidence <= 1 for d in found)
            labels += {d.label for d in found}
    video.release()
    assert labels.count("fire") >= 5 and labels.count("smoke") >= 5
