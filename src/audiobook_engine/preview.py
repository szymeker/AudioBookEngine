"""Schedule local media and render an unmastered episode preview."""

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from hashlib import file_digest
from math import gcd
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import soundfile as sf
from scipy.signal import oaconvolve, resample_poly

from audiobook_engine.audio import read_samples
from audiobook_engine.compiler import Compilation, compile_episode
from audiobook_engine.mixer import (
    CHANNELS, FRAMES_PER_MS, SAMPLE_RATE, Clip, PreviewError, dry_samples, write_mix,
)
from audiobook_engine.output import publish_outputs


@dataclass(frozen=True)
class _DecodedAudio:
    samples: np.ndarray
    sha256: str


def _read_audio(path: Path, checksum: str | None) -> _DecodedAudio:
    with path.open("rb") as source:
        digest = file_digest(source, "sha256").hexdigest()
        if checksum is not None and digest != checksum:
            raise PreviewError("take checksum mismatch")
        source.seek(0)
        samples, rate = read_samples(source)
    if rate != SAMPLE_RATE:
        divisor = gcd(rate, SAMPLE_RATE)
        samples = resample_poly(samples, SAMPLE_RATE // divisor, rate // divisor, axis=0)
        if not np.isfinite(samples).all():
            raise PreviewError("resampled audio contains non-finite samples")
    return _DecodedAudio(samples, digest)


def _decode(
    path: Path, checksum: str | None, decoded: dict[tuple[Path, str | None], _DecodedAudio],
) -> _DecodedAudio:
    key = path, checksum
    if key not in decoded:
        if not path.is_file():
            raise PreviewError("media file is missing")
        decoded[key] = _read_audio(path, checksum)
    return decoded[key]


def _linear_gain(db: float, field: str) -> float:
    try:
        return 10.0 ** (db / 20)
    except OverflowError as exc:
        raise PreviewError(f"{field} is too large to mix") from exc


def _clip_for_event(
    event: dict, path: Path, start: int, decoded: dict[tuple[Path, str | None], _DecodedAudio],
) -> tuple[Clip, str]:
    stored = event.get("take") or event.get("sound_effect")
    audio = _decode(path, stored["sha256"] if stored else None, decoded)
    source_frames = len(audio.samples)
    frames = source_frames
    duration_ms = event.get("duration_ms")
    if duration_ms is not None:
        frames = duration_ms * FRAMES_PER_MS
        if not event.get("loop") and frames > source_frames:
            raise PreviewError(
                f"requested {frames} frames ({duration_ms} ms) but the source has {source_frames} frames "
                f"at {SAMPLE_RATE} Hz. Enable looping to extend it."
            )
    fade_in = event["fade_in_ms"] * FRAMES_PER_MS
    fade_out = event["fade_out_ms"] * FRAMES_PER_MS
    if fade_in + fade_out > frames:
        raise PreviewError(f"fade_in_ms and fade_out_ms exceed the {frames}-frame clip duration")
    gain = _linear_gain(event["gain_db"], "gain_db")
    pan = event.get("pan")
    if isinstance(pan, dict):
        pan = (pan["start"], pan["end"])
    elif pan is not None:
        pan = (pan, pan)
    return Clip(start, frames, audio.samples, gain, event["track"], fade_in, fade_out, pan), audio.sha256


def _apply_room(
    root: Path, clip: Clip, room: dict, decoded: dict[tuple[Path, str | None], _DecodedAudio],
) -> tuple[Clip, dict]:
    path = root / room["impulse_response_path"]
    try:
        impulse = _decode(path, None, decoded)
        gain = _linear_gain(room["wet_gain_db"], "wet_gain_db")
        response = impulse.samples.astype(np.float64)
        with np.errstate(over="ignore", invalid="ignore"):
            wet = oaconvolve(dry_samples(clip, 0, clip.frames), response, axes=0) * gain
        if not np.isfinite(wet).all():
            raise PreviewError("convolution contains non-finite samples")
    except (PreviewError, sf.SoundFileError, OSError, ValueError) as exc:
        raise PreviewError(f"room impulse response {room['impulse_response']!r} ({path}): {exc}") from exc
    return replace(clip, wet_samples=wet), {**room, "impulse_response_sha256": impulse.sha256}


def schedule_episode(
    compilation: Compilation, *, allow_missing: bool = False, collect_errors: bool = False,
    checkpoint: Callable[[], None] | None = None,
) -> tuple[dict, list[Clip]]:
    """Resolve and decode the local cues before writing any audio outputs."""
    cursor = 0
    events = []
    clips = []
    positions: dict[str, dict] = {}
    decoded: dict[tuple[Path, str | None], _DecodedAudio] = {}
    errors = []
    rooms = compilation.plan.get("rooms", {})
    for scene in compilation.plan["scenes"]:
        environment = scene["environment"]
        for event in scene["events"]:
            if checkpoint:
                checkpoint()
            kind = event["type"]
            entry = {
                "id": event["id"],
                "type": kind,
                "scene_id": scene["id"],
                "source": event["source"],
            }
            if kind == "environment":
                environment = event["environment"]
                start = end = cursor
            elif kind == "pause":
                start = cursor
                end = start + event["duration_ms"] * FRAMES_PER_MS
                cursor = end
            else:
                take = event.get("take")
                media = take["path"] if take else event.get("asset_path")
                start = cursor + event["delay_ms"] * FRAMES_PER_MS
                anchor = event.get("anchor")
                if anchor and (target := positions.get(anchor["event"])) is not None:
                    start = target[f"{anchor['point']}_frame"] + (
                        anchor["offset_ms"] + event["delay_ms"]
                    ) * FRAMES_PER_MS
                path = compilation.project_root / media if media else None
                if allow_missing or collect_errors:
                    issue = None
                    if path is None:
                        issue = event.get("asset_issue") or event["take_issue"]
                    elif not path.is_file():
                        issue = "media file is missing"
                    elif anchor and anchor["event"] not in positions:
                        issue = "anchor cue is unavailable"
                    if issue:
                        events.append({**entry, "issue": issue})
                        continue
                try:
                    if path is None:
                        raise PreviewError(event.get("asset_issue") or event["take_issue"])
                    if start < 0:
                        raise PreviewError(f"anchor starts before frame zero ({start})")
                    clip, checksum = _clip_for_event(event, path.resolve(), start, decoded)
                    if environment in rooms and event.get("reverb", True):
                        clip, entry["room"] = _apply_room(compilation.project_root, clip, rooms[environment], decoded)
                        entry["tail_end_frame"] = clip.rendered_end
                except (PreviewError, sf.SoundFileError, OSError, ValueError) as exc:
                    if collect_errors:
                        events.append({**entry, "issue": str(exc)})
                        continue
                    source = event["source"]
                    script = compilation.project_root / source["path"]
                    location = f"{script}:{source['line']}:{source['column']}"
                    cue = f"{event['id']} ({media})" if media else event["id"]
                    errors.append(f"{location}: {cue}: {exc}")
                    continue
                clips.append(clip)
                end = clip.end
                mode = event["mode"]
                if mode == "sequential":
                    cursor = end + event["pause_after_ms"] * FRAMES_PER_MS
                entry.update(
                    mode=mode, media_path=media, media_sha256=checksum, track=clip.track,
                    gain_db=event["gain_db"], fade_in_frames=clip.fade_in, fade_out_frames=clip.fade_out,
                )
                if event.get("loop"):
                    entry["loop"] = True
                if anchor:
                    entry["anchor"] = anchor
                if clip.pan is not None:
                    entry["pan"] = event["pan"]
                if take:
                    entry["character"] = event["character"]
                    entry["take"] = take
                if "sound_effect" in event:
                    entry["asset"] = event["asset"]
                    entry["sound_effect"] = event["sound_effect"]
                if kind == "recording":
                    entry["transcript"] = event["transcript"]

            entry.update(environment=environment, start_frame=start, end_frame=end, cursor_after_frame=cursor)
            events.append(entry)
            positions[event["id"]] = entry

    if errors:
        raise PreviewError("\n".join(errors))
    total_frames = max(cursor, max((clip.rendered_end for clip in clips), default=0))
    timeline = {
        "schema_version": 1,
        "episode": compilation.plan["episode"],
        "sample_rate": SAMPLE_RATE,
        "channels": CHANNELS,
        "total_frames": total_frames,
        "tracks": compilation.plan["tracks"],
        "events": events,
    }
    if ducking := compilation.plan.get("music_ducking"):
        timeline["music_ducking"] = ducking
    return timeline, clips


def scene_range(scene_id: str, timeline: dict, clips: list[Clip]) -> tuple[int, int, list[dict]]:
    """Find the scene's frame range in the production mix, including its tails."""
    scene_start = 0
    events = []
    for event in timeline["events"]:
        if event["scene_id"] == scene_id:
            events.append(event)
        elif events:
            break
        else:
            scene_start = event.get("cursor_after_frame", scene_start)
    available = [event for event in events if "issue" not in event]
    if not available:
        raise PreviewError("No audio to audition in this scene. " + " ".join(
            f"{event['id']}: {event['issue']}" for event in events
        ))
    first = min(scene_start, min(event["start_frame"] for event in available))
    last = max(max(event["cursor_after_frame"], event["end_frame"], event.get("tail_end_frame", 0)) for event in available)
    if last <= first or not any(clip.start < last and clip.rendered_end > first for clip in clips):
        raise PreviewError("Import or select audio before auditioning this scene.")
    return first, last, events


def write_timeline(path: Path, timeline: dict, wav_path: Path) -> str:
    """Write the frame timeline and return the hash of its corresponding WAV."""
    with wav_path.open("rb") as wav:
        checksum = file_digest(wav, "sha256").hexdigest()
    data = {**timeline, "wav_sha256": checksum}
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    return checksum


def render_episode(
    episode: str, project: str | Path | None = None, *, warn: Callable[[str], None] | None = None,
) -> tuple[Path, Path]:
    """Compile the current episode and write its local WAV and timeline."""
    compilation = compile_episode(episode, project)
    if warn is not None:
        for warning in compilation.plan["take_warnings"]:
            warn(warning)
    timeline, clips = schedule_episode(compilation)
    output = compilation.output_dir
    output.mkdir(parents=True, exist_ok=True)
    wav_path = output / "preview.wav"
    timeline_path = output / "timeline.json"
    with TemporaryDirectory(dir=output, prefix=".preview-") as directory:
        staged = Path(directory)
        staged_wav = staged / wav_path.name
        try:
            write_mix(staged_wav, clips, timeline)
        except sf.SoundFileError as exc:
            raise PreviewError(f"Could not write {wav_path}: {exc}") from exc
        write_timeline(staged / timeline_path.name, timeline, staged_wav)
        publish_outputs(staged, wav_path, timeline_path)
    return wav_path, timeline_path
