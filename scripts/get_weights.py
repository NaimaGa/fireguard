"""Download and check the pretrained fire/smoke weights.

    python scripts/get_weights.py                      # from Hugging Face
    python scripts/get_weights.py --file best.pt       # a file you already have

A .pt file can contain program code. This script lists what the file wants to load
and refuses anything outside the expected model classes, before opening it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.detector import DEFAULT_PEOPLE_WEIGHTS, DEFAULT_WEIGHTS, FireSmokeDetector, ModelNotReady

REPO = "rabahdev/fire-smoke-yolov8n"
FILE = "best.pt"
EXPECTED_LICENSE = "agpl-3.0"
# Recognises people, so that dark hair or clothes do not count as smoke. Ultralytics, AGPL-3.0.
PEOPLE_URL = "https://github.com/ultralytics/assets/releases/download/v8.3.0/yolov8s-pose.pt"
PEOPLE_SHA256 = "234314cd8baf62616791aceb9ea6ad5c19f26cf6c0d8f3a1bfce1e23b186cfb3"

SAFE_PREFIXES = ("ultralytics.nn.", "torch.nn.modules.")
SAFE_NAMES = {
    "ultralytics.utils.IterableSimpleNamespace",
    "ultralytics.utils.loss.v8DetectionLoss", "ultralytics.utils.loss.BboxLoss",
    "ultralytics.utils.loss.DFLoss", "ultralytics.utils.tal.TaskAlignedAssigner",
    "pathlib.Path", "pathlib.PosixPath", "pathlib.WindowsPath", "pathlib.PurePosixPath",
    "types.SimpleNamespace", "builtins.set",
}


def download(target: Path) -> None:
    with urllib.request.urlopen(f"https://huggingface.co/api/models/{REPO}", timeout=30) as reply:
        info = json.load(reply)
    files = [item["rfilename"] for item in info.get("siblings", [])]
    license_name = (info.get("cardData") or {}).get("license")
    print(f"Repository: {REPO}\nLicense: {license_name}\nFiles: {', '.join(files)}")
    if FILE not in files:
        raise SystemExit(f"{FILE} is no longer in the repository.")
    if license_name != EXPECTED_LICENSE:
        raise SystemExit(f"The license is not {EXPECTED_LICENSE} any more. Read the model page before using it.")
    revision = info["sha"]
    print(f"Revision: {revision}\nDownloading {FILE} ...")
    url = f"https://huggingface.co/{REPO}/resolve/{revision}/{FILE}"
    with urllib.request.urlopen(url, timeout=60) as reply, target.open("wb") as handle:
        shutil.copyfileobj(reply, handle)


def unexpected_contents(path: Path) -> list[str]:
    """Names of code objects in the file that a YOLO model does not need."""
    from torch.serialization import get_unsafe_globals_in_checkpoint

    return sorted(
        name for name in get_unsafe_globals_in_checkpoint(str(path))
        if name not in SAFE_NAMES and not name.startswith(SAFE_PREFIXES)
    )


def get_people_weights() -> None:
    """Optional: without it the system works, with more false alarms."""
    try:
        with urllib.request.urlopen(PEOPLE_URL, timeout=60) as reply:
            data = reply.read()
    except OSError as error:
        print(f"Could not get the model that recognises people: {error}", file=sys.stderr)
        return
    if hashlib.sha256(data).hexdigest() != PEOPLE_SHA256:
        print("The model that recognises people is not the expected file. It is not used.", file=sys.stderr)
        return
    DEFAULT_PEOPLE_WEIGHTS.write_bytes(data)
    print(f"Ready: {DEFAULT_PEOPLE_WEIGHTS}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--file", type=Path, help="use this local .pt file instead of downloading")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / FILE
        try:
            if args.file:
                shutil.copyfile(args.file, path)
            else:
                download(path)
        except OSError as error:
            print(f"Could not get the weights: {error}", file=sys.stderr)
            return 1
        print(f"SHA-256: {hashlib.sha256(path.read_bytes()).hexdigest()}")

        try:
            unexpected = unexpected_contents(path)
        except Exception as error:  # not a PyTorch file at all
            print(f"This is not a readable weights file: {error}", file=sys.stderr)
            return 1
        if unexpected:
            print("REFUSED. The file wants to load unexpected code: " + ", ".join(unexpected), file=sys.stderr)
            return 1

        try:
            detector = FireSmokeDetector(path)
        except ModelNotReady as error:
            print(f"REFUSED: {error}", file=sys.stderr)
            return 1
        print(f"Classes used: {detector.classes}")
        DEFAULT_WEIGHTS.parent.mkdir(exist_ok=True)
        shutil.copyfile(path, DEFAULT_WEIGHTS)
    print(f"Ready: {DEFAULT_WEIGHTS}")
    get_people_weights()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
