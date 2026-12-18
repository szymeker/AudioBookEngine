"""Schedule local media and render an unmastered episode preview."""

import fcntl
import json
import os
from dataclasses import dataclass
from hashlib import file_digest
from math import gcd
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

from audiobook_engine.compiler import Compilation, compile_episode

SAMPLE_RATE = 48_000
CHANNELS = 2
FRAMES_PER_MS = SAMPLE_RATE // 1000
BYTES_PER_FRAME = CHANNELS * 3


class PreviewError(Exception):
    """The preview could not be rendered from the current inputs."""


@dataclass(frozen=True)
class _Clip:
    start: int
    samples: np.ndarray
    gain: float

    @property
    def end(self) -> int:
        return self.start + len(self.samples)


def _read_audio(path: Path) -> np.ndarray:
    with sf.SoundFile(path) as source:
        if source.channels not in (1, 2):
            raise PreviewError(f"expected mono or stereo audio, found {source.channels} channels")
        rate = source.samplerate
        samples = source.read(dtype="float32", always_2d=True)
        if len(samples) == 0 or len(samples) != source.frames:
            raise PreviewError("audio is empty or incomplete")
    if not np.isfinite(samples).all():
        raise PreviewError("audio contains non-finite samples")
    if rate != SAMPLE_RATE:
        divisor = gcd(rate, SAMPLE_RATE)
        samples = resample_poly(samples, SAMPLE_RATE // divisor, rate // divisor, axis=0)
    return samples


def _clip_for_event(
    event: dict, path: Path, start: int, decoded: dict[Path, np.ndarray]
) -> _Clip:
    if path not in decoded:
        if not path.is_file():
            raise PreviewError("media file is missing")
        decoded[path] = _read_audio(path)
    samples = decoded[path]
    duration_ms = event.get("duration_ms")
    if duration_ms is not None:
        expected_frames = duration_ms * FRAMES_PER_MS
        if len(samples) != expected_frames:
            raise PreviewError(
                f"expected {expected_frames} frames ({duration_ms} ms) "
                f"at {SAMPLE_RATE} Hz, found {len(samples)} frames"
            )
    try:
        gain = 10.0 ** (event["gain_db"] / 20)
    except OverflowError as exc:
        raise PreviewError("gain_db is too large to mix") from exc
    return _Clip(start, samples, gain)


def _schedule(compilation: Compilation) -> tuple[dict, list[_Clip]]:
    cursor = 0
    events = []
    clips = []
    decoded: dict[Path, np.ndarray] = {}
    errors = []
    for scene in compilation.plan["scenes"]:
        for event in scene["events"]:
            entry = {
                "id": event["id"],
                "type": event["type"],
                "scene_id": scene["id"],
                "source": event["source"],
            }
            if event["type"] == "pause":
                start = cursor
                end = start + event["duration_ms"] * FRAMES_PER_MS
                cursor = end
            else:
                media = event.get("asset_path") or event.get("override_path")
                start = cursor + event["delay_ms"] * FRAMES_PER_MS
                try:
                    if media is None:
                        expected = compilation.output_dir.parent / "overrides" / f"{event['id']}.wav"
                        raise PreviewError(f"missing local take {expected}")
                    path = (compilation.project_root / media).resolve()
                    clip = _clip_for_event(event, path, start, decoded)
                except (PreviewError, sf.SoundFileError, OSError, ValueError) as exc:
                    source = event["source"]
                    script = compilation.project_root / source["path"]
                    location = f"{script}:{source['line']}:{source['column']}"
                    cue = f"{event['id']} ({media})" if media else event["id"]
                    errors.append(f"{location}: {cue}: {exc}")
                    continue
                clips.append(clip)
                end = clip.end
                mode = event.get("mode", "sequential")
                if mode == "sequential":
                    cursor = end + event["pause_after_ms"] * FRAMES_PER_MS
                entry.update(mode=mode, media_path=media, gain_db=event["gain_db"])

            entry.update(start_frame=start, end_frame=end, cursor_after_frame=cursor)
            events.append(entry)

    if errors:
        raise PreviewError("\n".join(errors))
    total_frames = max(cursor, max((clip.end for clip in clips), default=0))
    timeline = {
        "schema_version": 1,
        "episode": compilation.plan["episode"],
        "sample_rate": SAMPLE_RATE,
        "channels": CHANNELS,
        "total_frames": total_frames,
        "events": events,
    }
    return timeline, clips


def _write_wav(path: Path, clips: list[_Clip], total_frames: int) -> None:
    # WAV stores the RIFF size in a 32-bit field, including the 36-byte header after the size field.
    if total_frames * BYTES_PER_FRAME + 36 >= 2**32:
        raise PreviewError("preview exceeds the size limit for a 24-bit WAV")
    with sf.SoundFile(
        path, mode="w", samplerate=SAMPLE_RATE, channels=CHANNELS, format="WAV", subtype="PCM_24"
    ) as wav:
        for start in range(0, total_frames, SAMPLE_RATE):
            end = min(start + SAMPLE_RATE, total_frames)
            mix = np.zeros((end - start, CHANNELS), dtype=np.float64)
            with np.errstate(over="ignore", invalid="ignore"):
                for clip in clips:
                    first = max(start, clip.start)
                    last = min(end, clip.end)
                    if first < last:
                        samples = clip.samples[first - clip.start:last - clip.start]
                        mix[first - start:last - start] += np.multiply(samples, clip.gain, dtype=np.float64)
            if not (-1 <= mix.min() and mix.max() <= 1):
                raise PreviewError(f"mix exceeds the PCM range in frames {start}–{end - 1}. Lower cue gains.")
            wav.write(mix)


def _publish(staged: Path, wav_path: Path, timeline_path: Path) -> None:
    # Lock the output directory so concurrent renders publish complete pairs in order.
    directory = os.open(wav_path.parent, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        for destination in (wav_path, timeline_path):
            if destination.is_dir():
                raise IsADirectoryError(f"Preview output is a directory: {destination}")
        previous_wav = staged / "previous.wav"
        had_preview = wav_path.exists() or wav_path.is_symlink()
        if had_preview:
            os.link(wav_path, previous_wav, follow_symlinks=False)
        (staged / wav_path.name).replace(wav_path)
        try:
            (staged / timeline_path.name).replace(timeline_path)
        except OSError:
            if had_preview:
                previous_wav.replace(wav_path)
            else:
                wav_path.unlink()
            raise
    finally:
        os.close(directory)


def render_episode(episode: str, project: str | Path | None = None) -> tuple[Path, Path]:
    """Compile the current episode and write its local WAV and timeline."""
    compilation = compile_episode(episode, project)
    timeline, clips = _schedule(compilation)
    output = compilation.output_dir
    output.mkdir(parents=True, exist_ok=True)
    wav_path = output / "preview.wav"
    timeline_path = output / "timeline.json"
    with TemporaryDirectory(dir=output, prefix=".preview-") as directory:
        staged = Path(directory)
        staged_wav = staged / wav_path.name
        try:
            _write_wav(staged_wav, clips, timeline["total_frames"])
        except sf.SoundFileError as exc:
            raise PreviewError(f"Could not write {wav_path}: {exc}") from exc
        with staged_wav.open("rb") as wav:
            timeline["wav_sha256"] = file_digest(wav, "sha256").hexdigest()
        (staged / timeline_path.name).write_text(
            json.dumps(timeline, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        _publish(staged, wav_path, timeline_path)
    return wav_path, timeline_path
