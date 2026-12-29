"""Fine-tune a nano YOLO model on the D-Fire dataset.

Second choice: use it only if the pretrained weights are not good enough. Training
without a GPU takes very long; a free online GPU notebook is a better place.

1. Download D-Fire from https://github.com/gaiasd/DFireDataset and unpack it:

       dfire/train/images  dfire/train/labels
       dfire/test/images   dfire/test/labels
       dfire/val/...       (optional; otherwise 10% of train is used)

2. python scripts/train.py --data dfire --device 0
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import zlib
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.detector import DEFAULT_WEIGHTS, ModelNotReady, map_classes

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}


def images_in(split: Path) -> list[Path]:
    folder = split / "images"
    if not folder.is_dir():
        return []
    return sorted(p.resolve() for p in folder.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)


def split_train(images: list[Path]) -> tuple[list[Path], list[Path]]:
    """Hold out about 10% by file name, so that every run holds out the same images."""
    held_out = [p for p in images if zlib.crc32(p.name.encode()) % 10 == 0]
    kept = [p for p in images if zlib.crc32(p.name.encode()) % 10 != 0]
    return kept, held_out


def count_labels(images: list[Path], class_count: int) -> tuple[Counter, int]:
    """Count boxes per class number, and images without fire or smoke."""
    boxes: Counter = Counter()
    empty = 0
    for image in images:
        label = image.parent.parent / "labels" / f"{image.stem}.txt"
        lines = label.read_text().split("\n") if label.is_file() else []
        numbers = [int(float(line.split()[0])) for line in lines if line.strip()]
        for number in numbers:
            if not 0 <= number < class_count:
                raise SystemExit(f"{label} has class number {number}, but only {class_count} names were given")
        boxes.update(numbers)
        empty += not numbers
    return boxes, empty


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--names", nargs="+", default=["smoke", "fire"],
                        help="class names in the order of the label numbers (D-Fire: smoke fire)")
    parser.add_argument("--base", default="yolov8n.pt", help="starting weights")
    parser.add_argument("--epochs", type=int, default=50)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--device", default="cpu", help='"cpu", or "0" for the first GPU')
    parser.add_argument("--runs", type=Path, default=ROOT / "runs")
    parser.add_argument("--install", action="store_true", help="use the result as the FireGuard model")
    args = parser.parse_args()

    try:
        map_classes(dict(enumerate(args.names)))
    except ModelNotReady as error:
        parser.error(str(error))

    train, val, test = (images_in(args.data / name) for name in ("train", "val", "test"))
    if not train:
        parser.error(f"no images in {args.data / 'train' / 'images'}")
    if not val:
        train, val = split_train(train)
        if not val:
            parser.error("too few training images to hold some out for validation")

    for name, images in (("train", train), ("val", val), ("test", test)):
        boxes, empty = count_labels(images, len(args.names))
        counts = ", ".join(f"{label} {boxes[i]}" for i, label in enumerate(args.names))
        print(f"{name:5} {len(images):6} images, boxes: {counts}, without fire or smoke: {empty}")
        if name == "train" and not all(boxes[i] for i in range(len(args.names))):
            parser.error("a class has no training boxes; check the label files and --names")
    print("Check: the full D-Fire has more fire boxes (14,692) than smoke boxes (11,865).\n"
          "If yours are the other way round, the --names order may be wrong.")

    args.runs.mkdir(parents=True, exist_ok=True)
    data = {"names": dict(enumerate(args.names))}
    for name, images in (("train", train), ("val", val), ("test", test)):
        if images:
            listing = (args.runs / f"dfire_{name}.txt").resolve()
            listing.write_text("\n".join(p.as_posix() for p in images), encoding="utf-8")
            data[name] = listing.as_posix()
    data_file = args.runs / "dfire.yaml"
    data_file.write_text(json.dumps(data, indent=2), encoding="utf-8")  # JSON is valid YAML

    os.environ.setdefault("YOLO_AUTOINSTALL", "false")
    from ultralytics import YOLO, settings
    settings.update({"sync": False})

    model = YOLO(args.base)
    model.train(data=str(data_file), epochs=args.epochs, imgsz=args.imgsz, batch=args.batch,
                workers=args.workers, device=args.device, project=str(args.runs.resolve()), name="fire_smoke")
    best = Path(model.trainer.best)

    if test:
        metrics = YOLO(str(best)).val(data=str(data_file), split="test", imgsz=args.imgsz, batch=args.batch,
                                      workers=args.workers, device=args.device,
                                      project=str(args.runs.resolve()), name="fire_smoke_test")
        print(f"Test images: precision {metrics.box.mp:.3f}, recall {metrics.box.mr:.3f}, "
              f"mAP50 {metrics.box.map50:.3f}, mAP50-95 {metrics.box.map:.3f}")
    else:
        print("No test images: the result was not measured on unseen images.")

    print(f"Weights: {best}")
    if args.install:
        DEFAULT_WEIGHTS.parent.mkdir(exist_ok=True)
        if DEFAULT_WEIGHTS.exists():
            DEFAULT_WEIGHTS.replace(DEFAULT_WEIGHTS.with_suffix(".old.pt"))
        shutil.copyfile(best, DEFAULT_WEIGHTS)
        print(f"Installed as {DEFAULT_WEIGHTS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
