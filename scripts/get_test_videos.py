"""Download a few freely licensed videos for testing (about 20 MB).

    python scripts/get_test_videos.py

They come from Wikimedia Commons and are saved in videos/fire and videos/nonfire.
The authors and licenses are written to videos/CREDITS.txt. Keep that file with them.

The fire videos show large fires that are burning from the first second. They test
detection, but not how early a small fire is noticed.
"""

from __future__ import annotations

import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

VIDEOS = Path(__file__).resolve().parent.parent / "videos"
FILES = "https://upload.wikimedia.org/wikipedia/commons/"
PAGES = "https://commons.wikimedia.org/wiki/File:"
USER_AGENT = "FireGuardAI-test/0.3 (fire detection test script; Python urllib)"

# (folder, saved as, file, Commons page, what it shows, author, license)
LIST = [
    ("fire", "town_hall_fire.webm",
     "transcoded/4/45/20191114_-_incendie_Mairie_Annecy.webm/20191114_-_incendie_Mairie_Annecy.webm.480p.vp9.webm",
     "20191114_-_incendie_Mairie_Annecy.webm", "roof fire filmed from a drone", "WOOlooMOOloo", "CC BY-SA 3.0"),
    ("fire", "highrise_fire.webm",
     "transcoded/8/80/2010_Shanghai_fire_video.ogv/2010_Shanghai_fire_video.ogv.480p.vp9.webm",
     "2010_Shanghai_fire_video.ogv", "high-rise fire", "monkeyking (Peijin Chen)", "CC BY 2.0"),
    ("nonfire", "steam_cooker.webm",
     "transcoded/d/d7/Panela_de_press%C3%A3o.webm/Panela_de_press%C3%A3o.webm.480p.vp9.webm",
     "Panela_de_press%C3%A3o.webm", "steam from a pressure cooker", "Mateus S. Figueiredo", "CC BY-SA 3.0"),
    ("nonfire", "sunset_bridge.webm",
     "transcoded/8/8a/Sunset_under_the_Golden_Gate_Bridge%2C_February_10_2025.webm/"
     "Sunset_under_the_Golden_Gate_Bridge%2C_February_10_2025.webm.480p.vp9.webm",
     "Sunset_under_the_Golden_Gate_Bridge,_February_10_2025.webm", "sunset", "SnowShoes8", "CC BY-SA 4.0"),
    ("nonfire", "sunset_sea.webm", "2/2c/Sunset_at_the_sea_of_Azov.webm",
     "Sunset_at_the_sea_of_Azov.webm", "sunset", "Igor da Bari", "CC BY 4.0"),
]


def fetch(url: str, target: Path, tries: int = 4) -> None:
    """Download one file. The server limits how fast we may ask, so wait when told to."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(1, tries + 1):
        try:
            with urllib.request.urlopen(request, timeout=60) as reply, target.open("wb") as handle:
                shutil.copyfileobj(reply, handle)
            return
        except urllib.error.HTTPError as error:
            if error.code != 429 or attempt == tries:
                raise
            asked = error.headers.get("Retry-After", "")
            wait = min(int(asked), 120) if asked.isdigit() else 20 * attempt
            print(f"  the server is busy, waiting {wait} s ...", flush=True)
            time.sleep(wait)


def main() -> int:
    failed = 0
    credits = ["Test videos from Wikimedia Commons\n"]
    for folder, name, file, page, shows, author, license_name in LIST:
        target = VIDEOS / folder / name
        credits.append(f"{folder}/{name}: {shows}. Author: {author}. License: {license_name}. {PAGES}{page}")
        if target.exists():
            print(f"already here: {folder}/{name}")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_suffix(".part")
        try:
            fetch(FILES + file, part)
            part.replace(target)  # a broken download never looks finished
            print(f"saved: {folder}/{name} ({target.stat().st_size / 1e6:.1f} MB)")
        except OSError as error:
            part.unlink(missing_ok=True)
            failed += 1
            print(f"FAILED: {folder}/{name}: {error}\n  Download it by hand: {PAGES}{page}", file=sys.stderr)
    VIDEOS.mkdir(exist_ok=True)
    (VIDEOS / "CREDITS.txt").write_text("\n".join(credits) + "\n", encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
