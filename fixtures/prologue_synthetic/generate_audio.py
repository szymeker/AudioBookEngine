"""Generate synthetic Polish speech and effects for the local prologue fixture."""

import shutil
import subprocess
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import soundfile as sf
from scipy.signal import butter, chirp, resample_poly, sosfilt

from audiobook_engine.compiler import compile_script

ROOT = Path(__file__).resolve().parent
RATE = 48_000
VOICE = "Zosia"
# Different base rates and playback speeds distinguish the three test performances.
CAST = {"tata": (156, 0.88), "leon": (149, 1.0), "julka": (145, 1.13)}


def time_axis(seconds: float) -> np.ndarray:
    return np.arange(round(seconds * RATE)) / RATE


def write_wave(path: Path, samples: np.ndarray, sample_rate: int, peak: float) -> None:
    maximum = np.max(np.abs(samples), initial=0)
    if not np.isfinite(samples).all() or maximum <= 0:
        raise ValueError(f"{path.name} has no usable synthetic audio")
    sf.write(path, samples * (peak / maximum), sample_rate, subtype="PCM_16")


def generate_effects(folder: Path) -> None:
    rng = np.random.default_rng(42)

    time = time_axis(1.4)
    pulse = np.sin(np.pi * time / 1.4) ** 2
    signature = pulse * (np.sin(2 * np.pi * 392 * time) + 0.55 * np.sin(2 * np.pi * 587 * time))
    write_wave(folder / "signature.wav", signature, RATE, 0.15)

    time = time_axis(0.25)
    button = np.sin(2 * np.pi * 1800 * time) * np.exp(-130 * time)
    beep_time = np.maximum(0, time - 0.075)
    beep = np.sin(2 * np.pi * 1047 * beep_time) * np.exp(-38 * beep_time)
    write_wave(folder / "recorder.wav", button + 0.55 * beep, RATE, 0.23)

    time = time_axis(0.95)
    scrape_filter = butter(2, (80, 650), btype="bandpass", fs=RATE, output="sos")
    texture = sosfilt(scrape_filter, rng.normal(size=len(time)))
    drag = np.sin(np.pi * time / 0.95) ** 1.2 * (0.72 + 0.28 * np.sin(2 * np.pi * 16 * time))
    low = drag * (texture + 0.23 * chirp(time, f0=133, f1=78, t1=0.95))
    write_wave(folder / "chair_low.wav", low, RATE, 0.34)

    time = time_axis(0.68)
    squeak = np.sin(np.pi * time / 0.68) ** 3 * (0.82 + 0.18 * np.sin(2 * np.pi * 23 * time))
    squeak *= chirp(time, f0=790, f1=1480, t1=0.68, method="quadratic")
    write_wave(folder / "chair_squeak.wav", squeak, RATE, 0.24)

    time = time_axis(1.05)
    third = np.zeros_like(time)
    for onset in (0.055, 0.24):
        tail = np.maximum(0, time - onset)
        third += (np.sin(2 * np.pi * 170 * tail) + 0.35 * np.sin(2 * np.pi * 280 * tail)) * np.exp(-60 * tail)
    slide = np.clip((time - 0.43) / 0.6, 0, 1)
    third += np.sin(np.pi * slide) ** 2 * sosfilt(scrape_filter, rng.normal(size=len(time)))
    write_wave(folder / "chair_third.wav", third, RATE, 0.32)

    time = time_axis(2.4)
    room_filter = butter(2, 240, fs=RATE, output="sos")
    room = sosfilt(room_filter, rng.normal(size=(len(time), 2)), axis=0)
    edges = np.clip(np.minimum(time, 2.4 - time) / 0.09, 0, 1)
    write_wave(folder / "room.wav", room * edges[:, None], RATE, 0.045)

    time = time_axis(0.9)
    notes = []
    for pitch in (261.63, 329.63, 392.00, 329.63):
        notes.append(np.sin(np.pi * time / 0.9) ** 2 * (
            np.sin(2 * np.pi * pitch * time) + 0.3 * np.sin(4 * np.pi * pitch * time)
        ))
    write_wave(folder / "music.wav", np.concatenate(notes), RATE, 0.23)


def generate_speech(event: dict, say: str, folder: Path) -> None:
    rate, playback_speed = CAST[event["character"]]
    source = folder / "speech.aiff"
    result = subprocess.run(
        [say, "-v", VOICE, "-r", str(rate), "-o", str(source), "-f", "-"],
        input=event["text"], capture_output=True, encoding="utf-8",
    )
    if result.returncode or not source.is_file():
        raise ValueError(f"{event['id']}: macOS speech synthesis failed. {result.stderr.strip()}")
    samples, sample_rate = sf.read(source)
    if not len(samples):
        raise ValueError(f"{event['id']}: macOS speech returned empty audio. {result.stderr.strip()}")
    if playback_speed != 1:
        speed = Fraction(str(playback_speed))
        samples = resample_poly(samples, speed.denominator, speed.numerator, axis=0)
    write_wave(folder / f"{event['id']}.wav", samples, sample_rate, 0.42)
    source.unlink()


def main() -> None:
    say = shutil.which("say")
    if say is None:
        raise SystemExit("The fixture generator needs the macOS say command and its installed Zosia voice.")

    compilation = compile_script("PROLOGUE", ROOT)
    with TemporaryDirectory(prefix="prologue-synthetic-") as temporary:
        scratch = Path(temporary)
        effects = scratch / "generated"
        overrides = scratch / "overrides"
        effects.mkdir()
        overrides.mkdir()
        generate_effects(effects)
        for scene in compilation.plan["scenes"]:
            for event in scene["events"]:
                if event["type"] == "dialogue":
                    generate_speech(event, say, overrides)
        shutil.copytree(effects, ROOT / "generated", dirs_exist_ok=True)
        shutil.copytree(overrides, ROOT / "overrides", dirs_exist_ok=True)


if __name__ == "__main__":
    main()
