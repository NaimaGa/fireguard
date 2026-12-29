"""Detector, video reading and evaluation. Real fire/smoke weights are not needed."""

import threading
from types import SimpleNamespace
import cv2
import numpy as np
import pytest

from app.detector import FireSmokeDetector, ModelNotReady, map_classes, without_people
from app.engine import Box, Detection, Level
from app.video import draw, read_video
from scripts.evaluate import evaluate_video, summarize


# ------------------------------------------------------------- class names

@pytest.mark.parametrize("names, expected", [
    ({0: "smoke", 1: "fire"}, {0: "smoke", 1: "fire"}),
    ({0: "Fire", 1: "default", 2: " SMOKE "}, {0: "fire", 2: "smoke"}),
    ({3: "flame", 7: "smoke"}, {3: "fire", 7: "smoke"}),
])
def test_class_numbers_come_from_the_model(names, expected):
    assert map_classes(names) == expected


@pytest.mark.parametrize("names", [
    {0: "person", 1: "bicycle", 10: "fire hydrant"},  # COCO
    {0: "fire"},                                       # no early smoke warning
    {0: "no_fire", 1: "smoke"},
    {},
])
def test_models_without_fire_and_smoke_are_refused(names):
    with pytest.raises(ModelNotReady):
        map_classes(names)


def test_missing_weights_give_a_clear_error(tmp_path):
    with pytest.raises(ModelNotReady, match="get_weights.py"):
        FireSmokeDetector(tmp_path / "none.pt")


def test_damaged_weights_give_a_clear_error(tmp_path):
    pytest.importorskip("ultralytics")
    path = tmp_path / "broken.pt"
    path.write_bytes(b"this is not a model")
    with pytest.raises(ModelNotReady, match="Could not load"):
        FireSmokeDetector(path)


@pytest.fixture(scope="module")
def untrained(tmp_path_factory):
    """Real YOLOv8n files with random weights: enough to test loading and output."""
    ultralytics = pytest.importorskip("ultralytics")
    import torch
    from ultralytics.nn.tasks import DetectionModel
    folder = tmp_path_factory.mktemp("models")

    def make(names):
        torch.manual_seed(0)  # the same weights in every run
        model = ultralytics.YOLO("yolov8n.yaml")
        model.model = DetectionModel("yolov8n.yaml", nc=len(names), verbose=False)
        model.model.names = names
        path = folder / f"{len(names)}.pt"
        model.save(str(path))
        return path

    return make


def test_real_80_class_model_is_refused(untrained):
    names = {i: f"thing{i}" for i in range(80)}
    with pytest.raises(ModelNotReady, match="COCO"):
        FireSmokeDetector(untrained(names))


def test_detections_are_normalized_and_only_smoke_or_fire(untrained):
    names = {0: "fire", 1: "person", 2: "smoke"}
    detector = FireSmokeDetector(untrained(names), min_confidence=1e-6)
    frame = np.random.default_rng(0).integers(0, 255, (360, 640, 3), dtype=np.uint8)
    found = detector.detect(frame)
    assert found
    assert detector.classes == {0: "fire", 2: "smoke"}
    for det in found:
        assert det.label in ("smoke", "fire")
        assert 0 <= det.confidence <= 1
        assert all(0 <= v <= 1 for v in (det.box.x1, det.box.y1, det.box.x2, det.box.y2))


# ------------------------------------------------------------------- video

def make_video(path, seconds, lit, fps=25):
    """Gray video, white in the periods given by `lit` [(start, end), ...]."""
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (160, 120))
    for i in range(round(seconds * fps)):
        on = any(start <= i / fps < end for start, end in lit)
        writer.write(np.full((120, 160, 3), 255 if on else 60, dtype=np.uint8))
    writer.release()
    return path


class BrightnessDetector:
    """Stands in for YOLO: a bright frame is "fire"."""

    def detect(self, frame):
        return [Detection("fire", 0.9, Box(0.4, 0.4, 0.6, 0.6))] if frame.mean() > 150 else []


@pytest.mark.parametrize("native", [10, 25, 30])
def test_video_is_sampled_at_the_analysis_speed(tmp_path, native):
    times = [t for t, _ in read_video(make_video(tmp_path / "a.mp4", 10, [], native), 5)]
    assert len(times) == pytest.approx(50, abs=1)
    assert times[0] == pytest.approx(0, abs=0.05)
    assert times == sorted(times)
    assert times[-1] == pytest.approx(9.8, abs=0.1)


def test_unreadable_video_is_an_error(tmp_path):
    path = tmp_path / "bad.mp4"
    path.write_bytes(b"not a video")
    with pytest.raises(OSError):
        list(read_video(path, 5))


def test_draw_keeps_the_original_frame():
    frame = np.zeros((120, 160, 3), dtype=np.uint8)
    image = draw(frame, [Detection("fire", 0.9, Box(0.0, 0.0, 1.0, 1.0))], Level.ALARM, 1.0)
    assert image.shape == frame.shape and image.any() and not frame.any()


# -------------------------------------------------------------- evaluation

def test_evaluation_numbers(tmp_path):
    detector = BrightnessDetector()
    results = [
        evaluate_video(make_video(tmp_path / "hit.mp4", 30, [(12, 30)]), "fire", detector, 5, 11.0),
        evaluate_video(make_video(tmp_path / "miss.mp4", 20, []), "fire", detector, 5, 5.0),
        evaluate_video(make_video(tmp_path / "early.mp4", 30, [(8, 20)]), "fire", detector, 5, 25.0),
        # two separate false incidents, 25 clear seconds apart
        evaluate_video(make_video(tmp_path / "lamp.mp4", 72, [(10, 20), (45, 55)]), "nonfire", detector, 5),
    ]
    hit, miss, early, lamp = results
    assert hit.warning_at == pytest.approx(13.4, abs=0.3)
    assert hit.delay == pytest.approx(2.4, abs=0.3)
    assert hit.alarm_at > hit.warning_at > hit.watch_at
    assert miss.warning_at is None
    assert early.delay < 0
    assert (lamp.warnings, lamp.alarms) == (2, 2)

    s = summarize(results)
    assert (s["detected"], s["fire_videos"], s["warnings_before_visible"]) == (1, 3, 1)
    assert (s["within_10_s_of_visible"], s["videos_with_visible_time"]) == (1, 3)
    assert s["false_alarms_per_hour"] == pytest.approx(2 / (72 / 3600), rel=0.02)


def test_unreadable_videos_are_reported_not_counted(tmp_path):
    path = tmp_path / "bad.mp4"
    path.write_bytes(b"x")
    s = summarize([evaluate_video(path, "fire", BrightnessDetector(), 5)])
    assert s["unreadable_videos"] == 1
    assert s["detection_rate"] is None
    assert s["false_alarms_per_hour"] is None


def test_status_bar_only_with_a_time():
    frame = np.zeros((120, 160, 3), dtype=np.uint8)
    assert not draw(frame, [], Level.ALARM).any()
    assert draw(frame, [], Level.ALARM, 1.0).any()


def test_smoke_that_is_a_person_does_not_count_but_fire_always_does():
    person = [Box(0.15, 0.14, 0.97, 0.98)]
    hair = Detection("smoke", 0.88, Box(0.11, 0.03, 0.95, 0.97))
    behind = Detection("smoke", 0.50, Box(0.0, 0.0, 1.0, 0.5))      # most of it is not a person
    burning = Detection("fire", 0.50, Box(0.3, 0.3, 0.5, 0.6))
    assert without_people([hair, behind, burning], person) == [behind, burning]
    assert without_people([hair, behind, burning], []) == [hair, behind, burning]
    # two people next to each other count together
    assert without_people([hair], [Box(0.0, 0.0, 0.5, 1.0), Box(0.5, 0.0, 1.0, 1.0)]) == []


def test_smoke_counts_when_people_cannot_be_looked_for():
    class Boxes:
        def __init__(self, cls, conf, box):
            self.cls, self.conf, self.xyxyn = (np.array(v) for v in ([cls], [conf], [box]))

    class Model:
        def predict(self, *_args, **_kwargs):
            return [type("Result", (), {"boxes": Boxes(0, 0.9, [0.1, 0.1, 0.9, 0.9])})]

    class Broken:
        def predict(self, *_args, **_kwargs):
            raise RuntimeError("broken")

    detector = FireSmokeDetector.__new__(FireSmokeDetector)
    detector._model, detector._lock, detector.classes = Model(), threading.Lock(), {0: "smoke"}
    detector.min_confidence, detector.image_size = 0.25, 640
    for people, expected in ((None, 1), (Broken(), 1), (Model(), 0)):
        detector._people = people
        assert len(detector.detect(np.full((40, 40, 3), 160, dtype=np.uint8))) == expected


def test_no_smoke_in_a_picture_that_is_too_dark_but_a_flame_counts():
    class Model:
        def predict(self, *_args, **_kwargs):
            values = SimpleNamespace(cls=np.array([0, 1]), conf=np.array([0.9, 0.9]),
                                     xyxyn=np.array([[0.0, 0.0, 1.0, 0.9], [0.4, 0.4, 0.5, 0.5]]))
            return [SimpleNamespace(boxes=values)]

    detector = FireSmokeDetector.__new__(FireSmokeDetector)
    detector._model, detector._lock, detector._people = Model(), threading.Lock(), None
    detector.classes, detector.min_confidence, detector.image_size = {0: "smoke", 1: "fire"}, 0.25, 640
    dark = np.full((120, 160, 3), 20, dtype=np.uint8)
    assert [d.label for d in detector.detect(dark)] == ["fire"]
    dark[50:70, 60:80] = 255  # the light of a flame: smoke can be seen again
    assert [d.label for d in detector.detect(dark)] == ["smoke", "fire"]
