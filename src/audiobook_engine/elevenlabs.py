"""One-shot ElevenLabs requests with sanitized errors and usage metadata."""

import http.client
import json
import os
import re
from contextlib import closing
from dataclasses import dataclass
from io import BytesIO
from urllib.parse import urlencode

import soundfile as sf

from audiobook_engine.audio import AudioError, read_samples
from audiobook_engine.synthesis import SynthesisRequest
from audiobook_engine.take_library import TakeError

_MAX_AUDIO_BYTES = 32 * 1024 * 1024
_OUTPUT_FORMAT = re.compile(r"(?:wav_\d{4,5}|mp3_\d{4,5}_\d{2,3})", re.ASCII)


@dataclass(frozen=True)
class ProviderUsage:
    credits: int | None = None
    request_id: str | None = None


class ProviderError(TakeError):
    def __init__(self, message: str, usage: ProviderUsage = ProviderUsage()) -> None:
        super().__init__(message)
        self.usage = usage


@dataclass(frozen=True)
class AudioSubmission:
    path: str
    body: bytes
    output_format: str

    @classmethod
    def for_effect(cls, request: SynthesisRequest) -> "AudioSubmission":
        payload = json.loads(request.payload)
        output_format = payload["request_format"]
        query = urlencode({"output_format": output_format})
        return cls(
            f"/v1/sound-generation?{query}",
            json.dumps(payload["body"], ensure_ascii=False).encode("utf-8"),
            output_format,
        )

    @classmethod
    def for_speech(cls, request: SynthesisRequest) -> "AudioSubmission":
        payload = json.loads(request.payload)
        voice = payload["voice"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", voice):
            raise TakeError("ElevenLabs requires a voice ID in the cast configuration.")
        output_format = payload["request_format"]
        if output_format == "wav":
            output_format = "wav_24000"
        elif not _OUTPUT_FORMAT.fullmatch(output_format):
            raise TakeError("Use an ElevenLabs WAV or MP3 output format, such as wav_24000 or mp3_44100_128.")

        body = {"text": payload["text"], "model_id": payload["model"]}
        if payload["model"] != "eleven_multilingual_v2":
            language = payload["language"]
            if not re.fullmatch(r"[a-z]{2}", language):
                raise TakeError("ElevenLabs requires a two-letter lowercase language code.")
            body["language_code"] = language
        settings = payload["voice_settings"]
        for key, value in settings.items():
            if key == "use_speaker_boost" and type(value) is bool:
                continue
            if type(value) in (float, int):
                if key == "speed" and 0.7 <= value <= 1.2:
                    continue
                if key in ("stability", "similarity_boost", "style") and 0 <= value <= 1:
                    continue
            raise TakeError("Invalid ElevenLabs voice setting. Check the supported settings and ranges.")
        if settings:
            body["voice_settings"] = settings

        context = payload["context"]
        if context.keys() - {"previous_text", "next_text"}:
            raise TakeError("ElevenLabs context supports previous_text and next_text.")
        body.update(context)
        query = urlencode({"output_format": output_format})
        return cls(
            f"/v1/text-to-speech/{voice}?{query}",
            json.dumps(body, ensure_ascii=False).encode("utf-8"),
            output_format,
        )


@dataclass(frozen=True)
class AudioResponse:
    audio: bytes
    usage: ProviderUsage

    def wav(self, output_format: str) -> bytes:
        if output_format.startswith("wav_"):
            if self.audio.startswith(b"RIFF") and int.from_bytes(self.audio[4:8], "little") + 8 > len(self.audio):
                raise TakeError("Invalid synthesis audio: the ElevenLabs WAV response is truncated.")
            return self.audio
        try:
            source = BytesIO(self.audio)
            if sf.info(source).format != "MP3":
                raise AudioError("expected an MP3 response")
            source.seek(0)
            samples, rate = read_samples(source)
            with BytesIO() as output:
                sf.write(output, samples, rate, format="WAV", subtype="PCM_24")
                return output.getvalue()
        except (AudioError, sf.SoundFileError) as exc:
            raise TakeError("Invalid ElevenLabs MP3 audio.") from exc


class ElevenLabsProvider:
    def __init__(self) -> None:
        key = os.environ.get("ELEVENLABS_API_KEY", "")
        if not re.fullmatch(r"[!-~]+", key):
            raise TakeError("Set ELEVENLABS_API_KEY to a valid ElevenLabs API key.")
        self._key = key

    def generate(self, submission: AudioSubmission) -> AudioResponse:
        usage = ProviderUsage()
        try:
            # HTTPSConnection uses the fixed origin and issues one POST without redirects or retries.
            with closing(http.client.HTTPSConnection("api.elevenlabs.io", timeout=60)) as connection:
                connection.request("POST", submission.path, body=submission.body, headers={
                    "xi-api-key": self._key,
                    "Content-Type": "application/json",
                    "Accept": "audio/wav" if submission.output_format.startswith("wav_") else "audio/mpeg",
                })
                with connection.getresponse() as response:
                    credits = response.getheader("character-cost", "").strip()
                    request_id = response.getheader("request-id", "")
                    usage = ProviderUsage(
                        int(credits) if re.fullmatch(r"[0-9]{1,15}", credits) else None,
                        request_id if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request_id)
                        and self._key not in request_id else None,
                    )
                    if response.status != 200:
                        raise ProviderError(f"ElevenLabs returned HTTP {response.status}.", usage)
                    length = response.getheader("Content-Length")
                    audio = response.read(_MAX_AUDIO_BYTES + 1)
                    if len(audio) > _MAX_AUDIO_BYTES or (length is not None and int(length) != len(audio)):
                        raise ProviderError("ElevenLabs returned incomplete or oversized audio.", usage)
        except (OSError, http.client.HTTPException, ValueError):
            raise ProviderError("ElevenLabs connection failed or returned an invalid response.", usage) from None
        return AudioResponse(audio, usage)
