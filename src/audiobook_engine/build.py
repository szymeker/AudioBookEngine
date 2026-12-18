"""Master and check an episode using local audio and FFmpeg."""

import json
import math
import re
import shutil
import subprocess
from dataclasses import dataclass
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory

import soundfile as sf

from audiobook_engine.compiler import compile_episode
from audiobook_engine.mixer import CHANNELS, FRAMES_PER_MS, SAMPLE_RATE, PreviewError, write_mix
from audiobook_engine.output import publish_outputs
from audiobook_engine.paid_synthesis import Estimate, estimate_synthesis
from audiobook_engine.preview import schedule_episode, write_timeline

TARGET_LUFS = -16.0
LOUDNESS_TOLERANCE_LU = 0.5
PEAK_LIMIT_DBTP = -1.0
ENCODER_HEADROOM_DB = 0.5
MP3_BITRATE_KBPS = 192
MP3_PADDING_FRAMES = 2 * 1152


class BuildError(Exception):
    """The episode could not be built or the outputs failed technical checks."""


class MissingTakesError(PreviewError):
    def __init__(self, message: str, estimate: Estimate) -> None:
        super().__init__(message)
        self.estimate = estimate


@dataclass(frozen=True)
class BuildResult:
    outputs: tuple[Path, ...]
    warnings: tuple[str, ...]


def _ffmpeg(executable: str, source: Path, *args: str) -> str:
    result = subprocess.run(
        [
            executable, "-hide_banner", "-nostdin", "-xerror", "-protocol_whitelist", "file",
            "-i", str(source), "-map", "0:a:0", *args,
        ],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode:
        raise BuildError(f"FFmpeg failed while processing {source.name}:\n{result.stderr.strip()}")
    return result.stderr


def _measure(executable: str, path: Path) -> dict[str, float | None]:
    log = _ffmpeg(executable, path, "-af", "loudnorm=print_format=json", "-f", "null", "-")
    match = re.search(r'\{\s*"input_i"\s*:[^}]+\}', log)
    if not match:
        raise BuildError(f"FFmpeg did not report loudness for {path.name}.")
    try:
        stats = json.loads(match[0])
        integrated = float(stats["input_i"])
        true_peak = float(stats["input_tp"])
        for value in (integrated, true_peak):
            if not math.isfinite(value) and value != -math.inf:
                raise ValueError("invalid loudness measurement")
    except (ValueError, KeyError, TypeError) as exc:
        raise BuildError(f"Invalid FFmpeg loudness measurements for {path.name}.") from exc
    return {
        "integrated_lufs": None if integrated == -math.inf else integrated,
        "true_peak_dbtp": None if true_peak == -math.inf else true_peak,
    }


def _check_audio(
    executable: str,
    path: Path,
    expected_frames: int,
    formats: tuple[str, ...],
    subtype: str,
    padding: int,
    warnings: list[str],
) -> dict:
    info = sf.info(path)
    if info.format not in formats or (info.subtype, info.samplerate, info.channels) != (
        subtype, SAMPLE_RATE, CHANNELS
    ):
        raise BuildError(f"Unexpected audio format for {path.name}: {info}")
    if info.frames <= 0 or abs(info.frames - expected_frames) > padding:
        raise BuildError(f"{path.name} has {info.frames} frames, expected {expected_frames}.")

    measurements = _measure(executable, path)
    loudness = measurements["integrated_lufs"]
    peak = measurements["true_peak_dbtp"]
    if peak is not None and peak >= 0:
        raise BuildError(f"{path.name} reaches {peak:.2f} dBTP. Lower cue gains before building.")
    if peak is not None and peak > PEAK_LIMIT_DBTP:
        warnings.append(f"{path.name} exceeds {PEAK_LIMIT_DBTP:g} dBTP ({peak:.2f} dBTP).")
    if loudness is None:
        warnings.append(f"{path.name} has no measurable integrated loudness.")
    elif abs(loudness - TARGET_LUFS) > LOUDNESS_TOLERANCE_LU:
        warnings.append(f"{path.name} measures {loudness:.2f} LUFS (target {TARGET_LUFS:g} LUFS).")

    return {"frames": info.frames, **measurements}


def build_episode(episode: str, project: str | Path | None = None) -> BuildResult:
    """Validate and export a listening copy from the current local media."""
    compilation = compile_episode(episode, project)
    try:
        timeline, clips = schedule_episode(compilation)
    except PreviewError as exc:
        if compilation.plan["missing_takes"]:
            raise MissingTakesError(str(exc), estimate_synthesis(compilation)) from exc
        raise
    executable = shutil.which("ffmpeg")
    if executable is None:
        raise BuildError("ffmpeg was not found on PATH. Install FFmpeg to build a listening copy.")

    frames = timeline["total_frames"]
    duration_target = compilation.plan.get("duration_target")
    warnings = list(compilation.plan["take_warnings"])
    if duration_target:
        minimum = duration_target["min_ms"]
        maximum = duration_target["max_ms"]
        if not minimum * FRAMES_PER_MS <= frames <= maximum * FRAMES_PER_MS:
            warnings.append(
                f"Runtime {frames / SAMPLE_RATE:.3f} s is outside {minimum / 1000:g}–{maximum / 1000:g} s."
            )

    speakers: dict[str, list[str]] = {}
    for scene in compilation.plan["scenes"]:
        for event in scene["events"]:
            if event["type"] in ("dialogue", "recording"):
                speakers.setdefault(event["character"], []).append(event["id"])

    output = compilation.output_dir / "build"
    output.mkdir(parents=True, exist_ok=True)
    filenames = ("master.wav", "preview.mp3", "timeline.json", "qc-report.json", "pre-master.wav")
    stem_names = {
        track: f"stem-{number:02d}-{track.lower()[:100]}.wav"
        for number, track in enumerate(timeline["tracks"], start=1)
    }
    destinations = tuple(output / name for name in (*filenames, *stem_names.values()))
    with TemporaryDirectory(dir=output, prefix=".build-") as directory:
        staged = Path(directory)
        master, mp3, timeline_path, report_path, mix = (staged / name for name in filenames)
        try:
            write_mix(mix, clips, timeline, stems={track: staged / name for track, name in stem_names.items()})
            input_levels = _measure(executable, mix)
            loudness = input_levels["integrated_lufs"]
            peak = input_levels["true_peak_dbtp"]
            gain = TARGET_LUFS - loudness if loudness is not None else 0.0
            if peak is not None:
                gain = min(gain, PEAK_LIMIT_DBTP - ENCODER_HEADROOM_DB - peak)
            gain = round(gain, 3)
            _ffmpeg(
                executable, mix, "-af", f"volume={gain}dB:precision=double", "-c:a", "pcm_s24le", str(master)
            )
            _ffmpeg(executable, master, "-c:a", "libmp3lame", "-b:a", f"{MP3_BITRATE_KBPS}k", str(mp3))
            master_qc = _check_audio(executable, master, frames, ("WAV", "WAVEX"), "PCM_24", 0, warnings)
            mp3_qc = _check_audio(
                executable, mp3, frames, ("MP3",), "MPEG_LAYER_III", MP3_PADDING_FRAMES, warnings
            )
        except sf.SoundFileError as exc:
            raise BuildError(f"Could not read or write build audio: {exc}") from exc

        master_qc["sha256"] = write_timeline(timeline_path, timeline, master)
        with mp3.open("rb") as audio:
            mp3_qc["sha256"] = file_digest(audio, "sha256").hexdigest()
        mp3_qc["bitrate_kbps"] = MP3_BITRATE_KBPS
        report = {
            "schema_version": 1,
            "episode": episode,
            "sample_rate": SAMPLE_RATE,
            "channels": CHANNELS,
            "total_frames": frames,
            "duration_seconds": frames / SAMPLE_RATE,
            "duration_target": duration_target,
            "speakers": speakers,
            "input_hashes": compilation.plan["input_hashes"],
            "mastering": {
                "target_lufs": TARGET_LUFS,
                "loudness_tolerance_lu": LOUDNESS_TOLERANCE_LU,
                "peak_limit_dbtp": PEAK_LIMIT_DBTP,
                "gain_db": gain,
                "input": input_levels,
            },
            "audio": {master.name: master_qc, mp3.name: mp3_qc},
            "pre_master": {"mix": mix.name, "stems": stem_names},
            "warnings": warnings,
        }
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        publish_outputs(staged, *destinations, managed_glob="stem-[0-9][0-9]*-*.wav")
    return BuildResult(destinations, tuple(warnings))
