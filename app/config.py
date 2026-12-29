"""Secrets and addresses from `.env`. Everything else is a setting in the database."""

from __future__ import annotations

import os
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
MIN_PASSWORD = 8
IMAGE_SIZES = ("224", "320", "416", "512", "640")


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Config:
    password: str = field(repr=False)
    host: str = "127.0.0.1"
    port: int = 8000
    image_size: int = 640
    telegram_token: str = field(default="", repr=False)
    llm_key: str = field(default="", repr=False)
    llm_model: str = "claude-haiku-5-5"
    agent_runs_per_hour: int = 60
    data_dir: Path = ROOT / "data"


def create_env_file(path: Path = ROOT / ".env") -> bool:
    """On the first start, write `.env` with a random password. True if it was created."""
    if path.exists():
        return False
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    text = text.replace("FIREGUARD_PASSWORD=\n", f"FIREGUARD_PASSWORD={secrets.token_urlsafe(9)}\n")
    path.write_text(text, encoding="utf-8")
    return True


def load_config(path: Path = ROOT / ".env") -> Config:
    """Real environment variables win over the file."""
    values = {**dotenv_values(path, encoding="utf-8-sig"), **os.environ}
    password = (values.get("FIREGUARD_PASSWORD") or "").strip()
    if len(password) < MIN_PASSWORD:
        raise ConfigError(f"Set FIREGUARD_PASSWORD in {path} (at least {MIN_PASSWORD} characters).")
    try:
        port = int(values.get("FIREGUARD_PORT") or 8000)
    except ValueError:
        raise ConfigError("FIREGUARD_PORT must be a number.") from None
    if not 1 <= port <= 65535:
        raise ConfigError("FIREGUARD_PORT must be between 1 and 65535.")
    image_size = (values.get("FIREGUARD_IMAGE_SIZE") or "640").strip()
    if image_size not in IMAGE_SIZES:
        raise ConfigError(f"FIREGUARD_IMAGE_SIZE must be one of: {', '.join(IMAGE_SIZES)}.")
    if (values.get("LLM_PROVIDER") or "anthropic").strip().lower() != "anthropic":
        raise ConfigError("LLM_PROVIDER: only anthropic is supported. Another one can be added in app/agent/llm.py.")
    try:
        runs = int(values.get("AGENT_RUNS_PER_HOUR") or 60)
    except ValueError:
        raise ConfigError("AGENT_RUNS_PER_HOUR must be a number.") from None
    if runs < 1:
        raise ConfigError("AGENT_RUNS_PER_HOUR must be at least 1.")
    token = (values.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if token and not re.fullmatch(r"\d+:[\w-]{20,}", token):
        raise ConfigError("TELEGRAM_BOT_TOKEN does not look like a token from @BotFather (123456:ABC...).")
    return Config(password, (values.get("FIREGUARD_HOST") or "127.0.0.1").strip(), port, int(image_size),
                  telegram_token=token, llm_key=(values.get("ANTHROPIC_API_KEY") or "").strip(),
                  llm_model=(values.get("LLM_MODEL") or "claude-haiku-5-5").strip(), agent_runs_per_hour=runs)
