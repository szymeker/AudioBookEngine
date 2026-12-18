"""Effective synthesis requests and an offline provider for workflow tests."""

import json
import math
import random
import struct
import wave
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO

from audiobook_engine.script import SoundEffect


def canonical_json(value: dict) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def fingerprint(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SynthesisRequest:
    payload: str

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.payload)

    @classmethod
    def for_effect(cls, effect: SoundEffect) -> "SynthesisRequest":
        body = effect.model_dump(exclude={"duration_ms", "output_format"})
        body["duration_seconds"] = effect.duration_ms / 1000
        return cls(canonical_json({
            "provider": "elevenlabs", "kind": "sound_effect", "body": body,
            "request_format": effect.output_format,
        }))

    @classmethod
    def for_line(cls, plan: dict, event: dict) -> "SynthesisRequest | None":
        synthesis = plan.get("synthesis")
        character = event["resolved_character"]
        if synthesis is None or "voice" not in character:
            return None
        emotion = event["resolved_emotion"]
        settings = {
            **synthesis["voice_settings"],
            **character.get("voice_settings", {}),
            **emotion.get("voice_settings", {}),
            **event["voice_settings"],
        }
        return cls(canonical_json({
            "provider": synthesis["provider"],
            "model": synthesis["model"],
            "voice": character["voice"],
            "language": plan["language"],
            "text": event["text"],
            "emotion": emotion.get("instruction"),
            "voice_settings": settings,
            "context": event["context"],
            "request_format": synthesis["request_format"],
        }))


class FakeProvider:
    """Return short WAV tones and record the exact requests received, without using a network."""

    name = "fake"

    def __init__(self, *, seed: int | None = None) -> None:
        self.requests: list[SynthesisRequest] = []
        self._random = random.Random(seed)

    def generate(self, request: SynthesisRequest) -> bytes:
        self.requests.append(request)
        rate = 24_000
        pitch = 220 + (int(request.fingerprint[:8], 16) % 320) + self._random.uniform(0, 120)
        frames = bytearray()
        for frame in range(rate // 4):
            level = int(3000 * math.sin(math.tau * pitch * frame / rate))
            frames.extend(struct.pack("<h", level))
        with BytesIO() as data:
            with wave.open(data, "wb") as audio:
                audio.setparams((1, 2, rate, 0, "NONE", "not compressed"))
                audio.writeframes(frames)
            return data.getvalue()
