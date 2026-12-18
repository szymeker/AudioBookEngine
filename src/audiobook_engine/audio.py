"""Read and validate PCM sources before storage or resampling."""

import numpy as np
import soundfile as sf


class AudioError(ValueError):
    """The source audio cannot be used in a mix."""


def read_samples(source, *, require_wav: bool = False) -> tuple[np.ndarray, int]:
    with sf.SoundFile(source) as audio:
        if require_wav and audio.format not in ("WAV", "WAVEX", "RF64"):
            raise AudioError("expected a WAV recording")
        if audio.channels not in (1, 2):
            raise AudioError(f"expected mono or stereo audio, found {audio.channels} channels")
        samples = audio.read(dtype="float32", always_2d=True)
        if len(samples) == 0 or len(samples) != audio.frames:
            raise AudioError("audio is empty or incomplete")
        if not np.isfinite(samples).all():
            raise AudioError("audio contains non-finite samples")
        return samples, audio.samplerate
