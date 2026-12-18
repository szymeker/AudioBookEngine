"""Generate offline test voices, a pitched two-line cue and acoustic test effects."""

import shutil
import subprocess
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import soundfile as sf
from scipy.signal import butter, fftconvolve, resample_poly, sosfilt

from audiobook_engine.compiler import compile_script

ROOT = Path(__file__).resolve().parent
SAMPLE_RATE = 48_000
PLAYBACK_SPEED = {"tata": 0.78, "leon": 0.90, "julka": 0.99, "funia": 1.07}


def time_axis(seconds: float) -> np.ndarray:
    return np.arange(round(seconds * SAMPLE_RATE)) / SAMPLE_RATE


def normalize(samples: np.ndarray, peak: float) -> np.ndarray:
    maximum = np.max(np.abs(samples), initial=0)
    if not np.isfinite(samples).all() or maximum <= 0:
        raise ValueError("Synthetic audio has no usable samples")
    return samples * (peak / maximum)


def speak(say: str, scratch: Path, text: str, words_per_minute: int) -> tuple[np.ndarray, int]:
    source = scratch / "speech.aiff"
    result = subprocess.run(
        [say, "-v", "Zosia", "-r", str(words_per_minute), "-o", str(source), "-f", "-"],
        input=text, capture_output=True, encoding="utf-8",
    )
    if result.returncode or not source.is_file():
        raise ValueError(f"Local Zosia voice failed. {result.stderr.strip()}")
    samples, rate = sf.read(source)
    source.unlink()
    if not len(samples) or not np.any(samples):
        raise ValueError(f"Local Zosia voice returned no audio. {result.stderr.strip()}")
    return samples, rate


def write_voice(say: str, scratch: Path, overrides: Path, event: dict) -> None:
    if event["type"] == "recording":
        samples = song(say, scratch, event["transcript"])
        rate = SAMPLE_RATE
    else:
        samples, rate = speak(say, scratch, event["text"], 130)
        speed = Fraction(str(PLAYBACK_SPEED[event["character"]]))
        samples = resample_poly(samples, speed.denominator, speed.numerator)
    sf.write(overrides / f"{event['id']}.wav", normalize(samples, 0.42), rate, subtype="PCM_16")


def song(say: str, scratch: Path, transcript: str) -> np.ndarray:
    phrases = []
    melody = ((147, 147, 165, 185, 165), (147, 147, 196, 147))
    for verse, notes in zip(transcript.splitlines(), melody, strict=True):
        voiced_notes = []
        for word, frequency in zip(verse.split(), notes, strict=True):
            voice, rate = speak(say, scratch, word, 155)
            active = np.flatnonzero(np.abs(voice) > 0.012)
            voice = voice[active[0]:active[-1] + 1]
            pitched_rate = Fraction(SAMPLE_RATE * 147, rate * frequency).limit_denominator(500)
            voice = resample_poly(voice, pitched_rate.numerator, pitched_rate.denominator)
            time = time_axis(max(0.40, len(voice) / SAMPLE_RATE + 0.14))
            envelope = np.sin(np.pi * time / (len(time) / SAMPLE_RATE)) ** 1.4
            tone = envelope * (np.sin(2 * np.pi * frequency * time) + 0.3 * np.sin(4 * np.pi * frequency * time))
            note = tone * 0.18
            note[:len(voice)] += normalize(voice, 0.65)
            voiced_notes.append(note)
        phrases.append(np.concatenate([*voiced_notes, np.zeros(len(time_axis(0.35)))]))
    return np.concatenate(phrases)


def dry_knocks() -> np.ndarray:
    samples = np.zeros(len(time_axis(0.56)), dtype=np.float32)
    time = time_axis(0.056)
    hit = (np.sin(2 * np.pi * 390 * time) + 0.48 * np.sin(2 * np.pi * 840 * time)) * np.exp(-111 * time)
    for position, level in ((0.018, 1), (0.242, 0.93), (0.466, 0.97)):
        start = round(position * SAMPLE_RATE)
        samples[start:start + len(hit)] = hit * level
    return normalize(samples, 0.28)


def room_ir(rng: np.random.Generator, *, seconds: float, decay: float, level: float) -> np.ndarray:
    time = time_axis(seconds)
    band = butter(2, (240, 4600), btype="bandpass", fs=SAMPLE_RATE, output="sos")
    reflections = sosfilt(band, rng.normal(size=(len(time), 2)), axis=0)
    fade_in = np.clip((time - 0.026) / 0.010, 0, 1)
    fade_out = np.clip((seconds - time) / 0.030, 0, 1)
    impulse = reflections * (np.exp(-time / decay) * fade_in * fade_out)[:, None]
    impulse *= level / np.linalg.norm(impulse[:, 0])
    impulse[round(0.024 * SAMPLE_RATE), 0] += level * 0.32
    impulse[round(0.031 * SAMPLE_RATE), 1] += level * 0.29
    return impulse.astype(np.float32)


def rolling_screw() -> np.ndarray:
    samples = np.zeros(len(time_axis(2.4)))
    impacts = (0.035, 0.17, 0.31, 0.44, 0.56, 0.68, 0.79, 0.90, 1.02, 1.15,
               1.28, 1.42, 1.58, 1.75, 1.93, 2.11, 2.29)
    time = time_axis(0.085)
    for index, position in enumerate(impacts):
        pitch = 2030 - index * 64
        ring = (np.sin(2 * np.pi * pitch * time) + 0.58 * np.sin(2 * np.pi * pitch * 1.63 * time))
        ring *= np.exp(-65 * time) * np.linspace(1, 0, len(time))
        start = round(position * SAMPLE_RATE)
        samples[start:start + len(ring)] += ring * (1 - 0.021 * index)
    return normalize(samples, 0.25)


def generate_effects(folder: Path) -> None:
    rng = np.random.default_rng(42)
    knocks = dry_knocks()
    sf.write(folder / "dry_knocks.wav", knocks, SAMPLE_RATE, subtype="FLOAT")
    for profile, opening, seconds, decay, level in (
        ("empty", "long", 0.98, 0.23, 1.10),
        ("towels", "short", 0.18, 0.037, 0.31),
    ):
        impulse = room_ir(rng, seconds=seconds, decay=decay, level=level)
        sf.write(folder / f"{profile}_ir.wav", impulse, SAMPLE_RATE, subtype="FLOAT")
        wet = fftconvolve(knocks.astype(np.float64)[:, None], impulse.astype(np.float64), axes=0) * 10 ** (-6 / 20)
        wet[:len(knocks)] += knocks[:, None]
        sf.write(folder / f"opening_{opening}.wav", wet, SAMPLE_RATE, subtype="FLOAT")
    sf.write(folder / "screw.wav", rolling_screw(), SAMPLE_RATE, subtype="PCM_24")


def main() -> None:
    say = shutil.which("say")
    if say is None:
        raise SystemExit("Install the Polish Zosia system voice on a Mac with the say command.")
    plan = compile_script("S01E01", ROOT).plan
    with TemporaryDirectory(prefix="s01e01-synthetic-") as directory:
        scratch = Path(directory)
        generated = scratch / "generated"
        overrides = scratch / "overrides"
        generated.mkdir()
        overrides.mkdir()
        generate_effects(generated)
        for scene in plan["scenes"]:
            for event in scene["events"]:
                if event["type"] in ("dialogue", "recording"):
                    write_voice(say, scratch, overrides, event)
        shutil.copytree(generated, ROOT / "generated", dirs_exist_ok=True)
        shutil.copytree(overrides, ROOT / "overrides", dirs_exist_ok=True)


if __name__ == "__main__":
    main()
