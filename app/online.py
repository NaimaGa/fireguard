"""A free https address on the internet for the dashboard, through a Cloudflare Quick Tunnel.

Detection, the siren and all data stay on this computer. Only the pages that somebody opens
go through the tunnel. The address is new at every start and ends with the program."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("fireguard.online")

MIN_PASSWORD = 12  # anybody on the internet can try to log in
RETRY_S = 15.0
ADDRESS = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")
CONNECTED = "Registered tunnel connection"
INSTALL = "winget install --id Cloudflare.cloudflared" if os.name == "nt" else \
    "https://developers.cloudflare.com/tunnel/downloads/"


def find_cloudflared() -> Optional[str]:
    found = shutil.which("cloudflared")
    if found:
        return found
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):  # a terminal opened before the installation
        folder = os.environ.get(variable)
        path = Path(folder or ".") / "cloudflared" / "cloudflared.exe"
        if folder and path.is_file():
            return str(path)
    return None


class Tunnel:
    """Keeps `cloudflared` running. If it ends, it starts again, with a new address."""

    def __init__(self, program: str, port: int, on_address: Callable[[str], None], retry_s: float = RETRY_S) -> None:
        self._command = [program, "tunnel", "--no-autoupdate",
                         # Many networks drop UDP, and cloudflared then waits long before it tries TCP.
                         "--protocol", "http2", "--url", f"http://127.0.0.1:{port}"]
        self._on_address = on_address
        self._retry_s = retry_s
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._process: Optional[subprocess.Popen] = None
        self._thread = threading.Thread(target=self._run, name="tunnel", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            process = self._process
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.kill()
        if self._thread.is_alive():
            self._thread.join(5)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._once()
            except OSError as error:
                log.warning("cloudflared did not start: %s", error)
            if not self._stop.is_set():
                log.warning("The online address stopped. Detection and siren go on. Trying again in %.0f s.",
                            self._retry_s)
            self._stop.wait(self._retry_s)

    def _once(self) -> None:
        with self._lock:
            if self._stop.is_set():
                return
            self._process = subprocess.Popen(
                self._command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace")
        address, last, connected = None, "", False
        with self._process.stderr as lines:
            for line in lines:  # until it ends, so that its output never fills up and blocks it
                found = ADDRESS.search(line)
                if found and address is None:
                    address = found[0]
                    log.info("Address received, connecting to Cloudflare...")
                if CONNECTED in line and address and not connected:
                    connected = True  # before this, the address shows an error
                    self._on_address(address)
                elif " ERR " in line and not connected:
                    log.warning("cloudflared: %s", line.strip()[:300])
                last = line.strip() or last
        self._process.wait()
        if not connected and not self._stop.is_set():
            log.warning("No online address. cloudflared said: %s", last[:300])
