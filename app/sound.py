"""Alarm sound from the computer itself, also when no browser is open."""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable, Optional

from app.engine import Sound

log = logging.getLogger("fireguard.sound")

STATIC = Path(__file__).resolve().parent / "static"
FILES = {Sound.SIREN: STATIC / "siren.wav", Sound.BEEP: STATIC / "beep.wav"}


class WindowsPlayer:
    def play(self, path: Path, loop: bool) -> None:
        import winsound
        flags = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
        winsound.PlaySound(str(path), flags | (winsound.SND_LOOP if loop else 0))

    def stop(self) -> None:
        import winsound
        winsound.PlaySound(None, 0)

    def finished(self) -> bool:
        return False  # Windows repeats the sound by itself


class CommandPlayer:
    """Linux and macOS: a small player program, started again for each repeat."""

    def __init__(self, command: list[str]) -> None:
        self._command = command
        self._process: Optional[subprocess.Popen] = None

    def play(self, path: Path, loop: bool) -> None:
        self.stop()
        self._process = subprocess.Popen(
            [*self._command, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(self) -> None:
        if self._process and self._process.poll() is None:
            self._process.terminate()
            self._process.wait(timeout=2)
        self._process = None

    def finished(self) -> bool:
        return self._process is not None and self._process.poll() is not None


def find_player():
    if sys.platform == "win32":
        return WindowsPlayer()
    for command in (["paplay"], ["aplay", "-q"], ["afplay"]):
        if shutil.which(command[0]):
            return CommandPlayer(command)
    return None


class LocalSound:
    """Follows the wanted sound in its own thread. It only reads the engine state,
    so a full disk or a lost internet connection cannot keep it quiet."""

    def __init__(self, wanted: Callable[[], Sound], player=None) -> None:
        self._wanted = wanted
        self._player = player or find_player()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def available(self) -> bool:
        return self._player is not None

    def start(self) -> None:
        if not self.available:
            log.warning("no sound player found; the alarm sounds only in the browser")
            return
        self._thread = threading.Thread(target=self._run, name="sound", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)

    def _run(self) -> None:
        current, failing = Sound.NONE, False
        while not self._stop.wait(0.2):
            try:
                wanted = self._wanted()
                repeat = wanted == Sound.SIREN and self._player.finished()
                if wanted != current or repeat:
                    if wanted == Sound.NONE:
                        self._player.stop()
                    else:  # the beep plays once, the siren until it is acknowledged
                        self._player.play(FILES[wanted], loop=wanted == Sound.SIREN)
                    current = wanted
                failing = False
            except Exception:
                if not failing:
                    log.exception("the computer cannot play the alarm sound")
                current, failing = Sound.NONE, True  # try again
        try:
            self._player.stop()
        except Exception:
            log.exception("could not stop the sound")
