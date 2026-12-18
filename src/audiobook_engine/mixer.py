"""Mix scheduled audio in blocks and write aligned pre-master tracks."""

from collections import defaultdict
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import numpy as np
import soundfile as sf

SAMPLE_RATE = 48_000
CHANNELS = 2
FRAMES_PER_MS = SAMPLE_RATE // 1000


class PreviewError(Exception):
    """The preview could not be rendered from the current inputs."""


@dataclass(frozen=True)
class Clip:
    start: int
    frames: int
    samples: np.ndarray
    gain: float
    track: str
    fade_in: int
    fade_out: int
    pan: tuple[float, float] | None = None
    wet_samples: np.ndarray | None = None

    @property
    def end(self) -> int:
        return self.start + self.frames

    @property
    def rendered_end(self) -> int:
        return self.start + len(self.wet_samples) if self.wet_samples is not None else self.end


def dry_samples(clip: Clip, offset: int, stop: int) -> np.ndarray:
    """Apply source gain, fades and stereo balance over a slice of the dry cue."""
    if stop <= len(clip.samples):
        samples = clip.samples[offset:stop]
    else:
        samples = clip.samples[np.arange(offset, stop) % len(clip.samples)]
    scaled = np.multiply(samples, clip.gain, dtype=np.float64)
    if clip.fade_in and offset < clip.fade_in:
        size = min(stop, clip.fade_in) - offset
        scaled[:size] *= (np.arange(offset, offset + size) / (clip.fade_in - 1))[:, None]
    if clip.fade_out and stop > clip.frames - clip.fade_out:
        size = stop - max(offset, clip.frames - clip.fade_out)
        ramp = np.arange(clip.frames - stop + size - 1, clip.frames - stop - 1, -1)
        scaled[-size:] *= (ramp / (clip.fade_out - 1))[:, None]
    if clip.pan is not None:
        first_pan, final_pan = clip.pan
        pan = first_pan + (final_pan - first_pan) * np.arange(offset, stop) / max(1, clip.frames - 1)
        scaled = scaled * np.column_stack((1 - np.maximum(0, pan), 1 + np.minimum(0, pan)))
    return scaled


def _add_clip(block: np.ndarray, start: int, end: int, clip: Clip) -> None:
    first = max(start, clip.start)
    last = min(end, clip.end)
    if first < last:
        block[first - start:last - start] += dry_samples(clip, first - clip.start, last - clip.start)
    if clip.wet_samples is not None:
        last = min(end, clip.rendered_end)
        if first < last:
            block[first - start:last - start] += clip.wet_samples[first - clip.start:last - clip.start]


def _ducking_gain(start: int, end: int, speech: list[Clip], settings: dict) -> np.ndarray:
    attack = settings["attack_ms"] * FRAMES_PER_MS
    release = settings["release_ms"] * FRAMES_PER_MS
    level = 10.0 ** (-settings["attenuation_db"] / 20)
    envelope = np.ones(end - start)
    for clip in speech:
        first = max(start, clip.start - attack)
        last = min(end, clip.end + release)
        if first >= last:
            continue

        gain = np.full(last - first, level)
        if first < clip.start:
            size = min(last, clip.start) - first
            gain[:size] += (clip.start - np.arange(first, first + size)) * ((1 - level) / attack)
        if last > clip.end:
            size = last - max(first, clip.end)
            gain[-size:] += (np.arange(last - size, last) - clip.end) * ((1 - level) / release)
        section = envelope[first - start:last - start]
        np.minimum(section, gain, out=section)
    return envelope


def write_mix(
    path: Path | BinaryIO, clips: list[Clip], timeline: dict, *, stems: dict[str, Path] | None = None,
    frame_range: tuple[int, int] | None = None, checkpoint: Callable[[], None] | None = None,
) -> None:
    """Write a PCM preview, or a floating-point pre-master mix and its stems."""
    first_frame, last_frame = frame_range or (0, timeline["total_frames"])
    if stems is None and (last_frame - first_frame) * CHANNELS * 3 + 36 >= 2**32:
        raise PreviewError("preview exceeds the size limit for a 24-bit WAV")

    tracks = timeline["tracks"]
    track_clips: dict[str, list[Clip]] = defaultdict(list)
    for clip in clips:
        track_clips[clip.track].append(clip)
    speech = [clip for clip in clips if tracks[clip.track] == "dialogue"]
    ducking = timeline.get("music_ducking") if "music" in tracks.values() and speech else None
    audio = {"mode": "w", "samplerate": SAMPLE_RATE, "channels": CHANNELS}

    with ExitStack() as stack:
        stem_files = {}
        if stems is not None:
            wav = stack.enter_context(sf.SoundFile(path, **audio, format="RF64", subtype="DOUBLE"))
            for track, target in stems.items():
                stem_files[track] = stack.enter_context(
                    sf.SoundFile(target, **audio, format="RF64", subtype="DOUBLE")
                )
        else:
            wav = stack.enter_context(sf.SoundFile(path, **audio, format="WAV", subtype="PCM_24"))

        for start in range(first_frame, last_frame, SAMPLE_RATE):
            if checkpoint:
                checkpoint()
            end = min(start + SAMPLE_RATE, last_frame)
            mix = np.zeros((end - start, CHANNELS), dtype=np.float64)
            envelope = _ducking_gain(start, end, speech, ducking) if ducking else None
            with np.errstate(over="ignore", invalid="ignore"):
                for track, cues in track_clips.items():
                    block = np.zeros_like(mix)
                    for clip in cues:
                        _add_clip(block, start, end, clip)
                    if envelope is not None and tracks[track] == "music":
                        block *= envelope[:, None]
                    if track in stem_files:
                        stem_files[track].write(block)
                    mix += block
            if not np.isfinite(mix).all():
                raise PreviewError(f"mix contains non-finite samples in frames {start}–{end - 1}. Lower cue gains.")
            if stems is None and not (-1 <= mix.min() and mix.max() <= 1):
                raise PreviewError(f"mix exceeds the PCM range in frames {start}–{end - 1}. Lower cue gains.")
            wav.write(mix)
