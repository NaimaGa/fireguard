"""Generate siren.wav and beep.wav, so there is no copyright question.

    python scripts/make_sounds.py
"""

from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"
RATE = 22050


def tone(phase: float) -> float:
    """A sine with odd harmonics: cuts through noise better than a pure tone."""
    return (math.sin(phase) + 0.35 * math.sin(3 * phase) + 0.15 * math.sin(5 * phase)) / 1.2


def save(name: str, samples: list[float]) -> None:
    with wave.open(str(STATIC / name), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(RATE)
        gain = 31000 / max(abs(s) for s in samples)  # as loud as the format allows
        file.writeframes(b"".join(struct.pack("<h", round(s * gain)) for s in samples))


def siren(seconds: float = 2.0, low: float = 650.0, high: float = 1250.0) -> list[float]:
    """One rise and fall. It starts and ends at phase 0, so it loops without a click."""
    count = round(RATE * seconds)
    middle, swing = (low + high) / 2, (high - low) / 2
    middle = round(middle * seconds) / seconds  # a whole number of waves
    phase, samples = 0.0, []
    for i in range(count):
        samples.append(tone(phase))
        frequency = middle - swing * math.cos(2 * math.pi * i / count)
        phase += 2 * math.pi * frequency / RATE
    return samples


def beep(seconds: float = 0.45, frequency: float = 880.0) -> list[float]:
    count, fade = round(RATE * seconds), round(RATE * 0.02)
    return [tone(2 * math.pi * frequency * i / RATE) * min(1.0, i / fade, (count - i) / fade)
            for i in range(count)]


if __name__ == "__main__":
    save("siren.wav", siren())
    save("beep.wav", beep())
    print(f"Saved siren.wav and beep.wav in {STATIC}")
