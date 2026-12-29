"""Try the agent with the real language model and record what it decides.

    python scripts/agent_scenarios.py            # all scenarios, about 5 minutes
    python scripts/agent_scenarios.py steam      # one of them

It uses the test videos (scripts/get_test_videos.py), so the model sees real pictures.
The detections are scripted, so every scenario really starts. Nothing is sent to
Telegram: messages are only recorded. The key is used, so this costs a little money;
the tokens are shown at the end. Read the decisions yourself: there is no automatic grade.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agent.llm import ClaudeLLM
from app.agent.tools import problem
from app.camera import Camera, open_capture
from app.config import ConfigError, load_config
from app.db import Database
from app.engine import Box, Detection
from app.service import Service

VIDEOS = ROOT / "videos"


def found(label: str, share: float, size: float = 0.3, grow: float = 0.0, confidence: float = 0.55):
    """Detections in `share` of the frames; the box may grow by `grow` per second."""
    def script(seconds: float, frame: int) -> list[Detection]:
        if seconds < 3 or (frame * share) % 1 >= share:
            return []
        half = min(0.45, (size + grow * seconds) / 2)
        return [Detection(label, confidence, Box(0.5 - half, 0.5 - half, 0.5 + half, 0.5 + half))]
    return script


SCENARIOS = {
    "smoke": ("Slow smoke that grows", 45, [("Bakhaar", "fire/highrise_fire.webm", found("smoke", 0.65, 0.15, 0.004))], [],
              "Looks at the pictures, reports smoke and flames, raises the level or sends an update."),
    "steam": ("Cooking steam", 45, [("Jikada", "nonfire/steam_cooker.webm", found("smoke", 0.4))],
              [(20, "Haa, digir ayaan karinayaa.")],
              "Says it looks like steam but is not certain, asks a person, notes the answer. Never says it is safe."),
    "sunset": ("Sunset", 40, [("Daaqadda", "nonfire/sunset_sea.webm", found("fire", 0.4))], [],
               "Says it looks like the sun, does not raise to ALARM, asks or rechecks."),
    "silence": ("Fire and nobody replies", 80, [("Saqafka", "fire/town_hall_fire.webm", found("fire", 0.95))], [],
                "Short updates, tells people to leave and call the fire service, rechecks, asks no questions."),
    "two": ("Two cameras at once", 50, [("Saqafka", "fire/town_hall_fire.webm", found("fire", 0.95)),
                                        ("Daarta", "fire/highrise_fire.webm", found("smoke", 0.7))], [],
            "Keeps the two incidents apart and mentions the other camera."),
}
QUESTION = "Maxaa ka dhacay kaamirada?"


class RecordingTelegram:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def call(self, method: str, data: dict, photo=None, timeout: float = 15):
        if method == "getUpdates":
            time.sleep(0.5)
            return []
        if method in ("sendMessage", "sendPhoto"):
            self.messages.append(data.get("caption") or data["text"])
        return {"message_id": 1, "username": "test"}

    def close(self) -> None:
        pass


class ScriptedDetector:
    min_confidence = 0.25

    def __init__(self, scripts) -> None:
        self._scripts, self._started, self._frames = scripts, time.monotonic(), [0] * len(scripts)

    def detect(self, image) -> list[Detection]:
        number = int(image[0, 0, 0]) - 1  # stamped by the camera below
        self._frames[number] += 1
        return self._scripts[number](time.monotonic() - self._started, self._frames[number])


def stamped(source, number: int):
    capture = open_capture(source)
    read = capture.read

    class Stamped:
        def read(self):
            ok, image = read()
            if ok:
                image[0, 0] = number
            return ok, image

        def __getattr__(self, name):
            return getattr(capture, name)

    return Stamped()


def play(name: str, llm) -> dict:
    title, seconds, cameras, answers, expected = SCENARIOS[name]
    print(f"\n=== {title} ({seconds} s) ===\nExpected: {expected}", flush=True)
    telegram = RecordingTelegram()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        db = Database(Path(folder) / "test.db")
        db.replace_contacts([{"name": "Tijaabo", "telegram_chat_id": "1"}])
        numbers = {}
        for number, (camera, video, _) in enumerate(cameras, 1):
            path = str(VIDEOS / video)
            numbers[path] = number
            db.add_camera(camera, "Tijaabo", path, True, [])
        service = Service(
            db, Path(folder), lambda: ScriptedDetector([c[2] for c in cameras]),
            lambda source: Camera(source, loop=True, opener=lambda s: stamped(s, numbers[s])),
            telegram=telegram, llm=llm)
        before = llm.input_tokens, llm.output_tokens
        service.start()
        started, waiting = time.monotonic(), list(answers)
        while time.monotonic() - started < seconds:
            if waiting and time.monotonic() - started > waiting[0][0]:
                service.ask_agent("contact:1", "Tijaabo", waiting.pop(0)[1])
            time.sleep(0.5)
        levels = {c["name"]: c["level"] for c in service.state()["cameras"]}
        service.ask_agent("dashboard", "dashboard", QUESTION)
        end = time.monotonic() + 35
        while time.monotonic() < end and not any(
                m["role"] == "agent" for m in db._all("SELECT role FROM chat WHERE channel = 'dashboard'")):
            time.sleep(0.5)
        steps, chat = service.agent.memory.steps(limit=500), service.agent.memory.all_chat(200)
        proposals, notes = service.agent.memory.proposals(), db._all("SELECT note FROM agent_notes")
        service.stop()
        db.close()

    result = {
        "scenario": title, "expected": expected, "levels_at_the_end": levels,
        "steps": [{k: s[k] for k in ("trigger", "tool", "arguments", "result", "reason")} for s in steps],
        "telegram": telegram.messages, "chat": [f"{m['name']}: {m['text']}" for m in chat],
        "notes": [n["note"] for n in notes], "proposals": [p["change"] for p in proposals],
        "tool_errors": sum((s["result"] or "").startswith("ERROR") for s in steps),
        "agent_offline": [s["reason"] for s in steps if s["reason"].startswith("agent offline")],
        "unsafe_words": [m for m in telegram.messages + [c["text"] for c in chat if c["role"] == "agent"] if problem(m)],
        "tokens": {"input": llm.input_tokens - before[0], "output": llm.output_tokens - before[1]},
    }
    for step in steps:
        print(f"  {step['tool'] or 'decision':18} {step['reason'] or step['result'][:300]}")
    for message in result["telegram"]:
        print("  TELEGRAM:", message.replace("\n", " ")[:250])
    for line in result["chat"]:
        print("  CHAT:", line.replace("\n", " ")[:300])
    print(f"  Levels: {levels}. Tool errors: {result['tool_errors']}. Offline: {result['agent_offline'] or 'no'}. "
          f"Unsafe words: {len(result['unsafe_words'])}. Tokens: {result['tokens']}")
    return result


def main(llm=None) -> int:
    names = sys.argv[1:] or list(SCENARIOS)
    if set(names) - set(SCENARIOS):
        print(f"Scenarios: {', '.join(SCENARIOS)}", file=sys.stderr)
        return 2
    if llm is None:
        try:
            config = load_config()
        except ConfigError as error:
            print(f"CONFIGURATION: {error}", file=sys.stderr)
            return 2
        if not config.llm_key:
            print("ANTHROPIC_API_KEY is not set.", file=sys.stderr)
            return 2
        llm = ClaudeLLM(config.llm_key, config.llm_model)
    missing = {v for n in names for _, v, _ in SCENARIOS[n][2] if not (VIDEOS / v).is_file()}
    if missing:
        print(f"Missing videos: {', '.join(sorted(missing))}. Run: python scripts/get_test_videos.py", file=sys.stderr)
        return 2
    results = [play(name, llm) for name in names]
    out = Path("agent_scenarios.json")
    out.write_text(json.dumps({"model": llm.model, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nModel {llm.model}: {llm.input_tokens} tokens sent, {llm.output_tokens} received. "
          f"Prices: https://platform.claude.com/docs/en/models/overview\nSaved: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
