"""Start FireGuard AI.

    python run.py                          # cameras from the dashboard
    python run.py --demo path/to/video.mp4  # try the whole system on a video file
    python run.py --online                 # also give the dashboard a free https address
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import socket
import sys
from pathlib import Path

import app.camera  # noqa: F401  first: it silences OpenCV messages that can hold a password
import uvicorn
from starlette.concurrency import run_in_threadpool

from app.agent.llm import ClaudeLLM
from app.alerts import TelegramApi
from app.config import ROOT, ConfigError, create_env_file, load_config
from app.db import Database
from app.main import create_app
from app.online import INSTALL, MIN_PASSWORD, Tunnel, find_cloudflared
from app.replay import Replay
from app.service import Service
from app.sound import LocalSound


def make_detector(image_size: int):
    if os.environ.get("FIREGUARD_DETECTOR") == "light":  # the online demo on a small server
        from app.light_detector import LightDetector
        return LightDetector()
    from app.detector import FireSmokeDetector
    return FireSmokeDetector(image_size=image_size)


def demo_contacts() -> list[dict]:
    """A small server forgets its contacts at every restart: FIREGUARD_DEMO_CONTACTS="Naima=123456, Ali=234567"."""
    pairs = (part.split("=", 1) for part in os.environ.get("FIREGUARD_DEMO_CONTACTS", "").split(",") if "=" in part)
    return [{"name": name.strip()[:60], "telegram_chat_id": chat.strip()} for name, chat in pairs
            if name.strip() and chat.strip().isdigit()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--demo", type=Path, metavar="VIDEO", help="use this video as the only camera")
    parser.add_argument("--online", action="store_true",
                        help="open the dashboard to the internet through a free Cloudflare tunnel")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if create_env_file():
        print(f"Created {ROOT / '.env'} with a random password. Open that file to see or change it.")
    try:
        config = load_config()
    except ConfigError as error:
        print(f"CONFIGURATION: {error}", file=sys.stderr)
        return 2

    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", config.port)) == 0:
            print(f"Port {config.port} is in use. Is FireGuard already running? "
                  "Otherwise change FIREGUARD_PORT in .env.", file=sys.stderr)
            return 2

    program = None
    if args.online:
        program = find_cloudflared()
        if program is None:
            print(f"--online needs the free program cloudflared. Install it, then open a new terminal:\n  {INSTALL}",
                  file=sys.stderr)
            return 2
        if len(config.password) < MIN_PASSWORD:
            print(f"--online: anybody on the internet can try to log in. Make FIREGUARD_PASSWORD in .env "
                  f"at least {MIN_PASSWORD} characters long.", file=sys.stderr)
            return 2

    data_dir = config.data_dir
    if args.demo:
        if not args.demo.is_file():
            print(f"No such video: {args.demo}", file=sys.stderr)
            return 2
        data_dir = config.data_dir / "demo"  # separate, so real cameras and events are not touched
        shutil.rmtree(data_dir, ignore_errors=True)
        contacts, language = demo_contacts(), "so"
        if (config.data_dir / "fireguard.db").is_file():
            real = Database(config.data_dir / "fireguard.db")
            contacts, language = real.contacts(), real.setting("language", "so")
            real.close()

    db = Database(data_dir / "fireguard.db")
    if args.demo:
        replay = os.environ.get("FIREGUARD_DEMO_REPLAY") == "1"  # play it when somebody opens the dashboard
        demo_camera = db.add_camera("Demo", args.demo.name, str(args.demo.resolve()), not replay, [])
        db.replace_contacts(contacts)
        db.set_setting("language", language)
    service = Service(db, data_dir, lambda: make_detector(config.image_size),
                      telegram=TelegramApi(config.telegram_token) if config.telegram_token else None,
                      llm=ClaudeLLM(config.llm_key, config.llm_model) if config.llm_key else None,
                      agent_runs_per_hour=config.agent_runs_per_hour)
    service.alerts.demo = bool(args.demo)
    print(f"\nFireGuard AI: http://127.0.0.1:{config.port}   (stop with Ctrl+C)\n", flush=True)
    if config.host not in ("127.0.0.1", "localhost", "::1"):
        print("Other devices on this network can open the dashboard too.\n")
    sound = LocalSound(service.wanted_sound)
    sound.start()
    tunnel = None
    if program:
        print("Asking for an online address...\n", flush=True)
        tunnel = Tunnel(program, config.port, lambda address: print(
            f"\nONLINE: {address}\nGive it only to people who may see the cameras.\n",
            flush=True))
        tunnel.start()
    app = create_app(service, config)
    player = None
    if args.demo and replay:
        player = Replay(service, demo_camera)
        player.start()

        @app.middleware("http")
        async def play_for_visitor(request, next_step):
            answer = await next_step(request)
            if request.url.path == "/api/settings" and "opened" in request.query_params and answer.status_code == 200:
                await run_in_threadpool(player.play)  # only a person who is logged in gets here
            return answer
    try:
        uvicorn.run(app, host=config.host, port=config.port,
                    log_level="warning", access_log=False, timeout_graceful_shutdown=2)
    finally:
        if player:
            player.stop()
        if tunnel:
            tunnel.stop()
        sound.stop()
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
