"""Master and check an episode using local audio and FFmpeg."""

import json
import math
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import file_digest, sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import soundfile as sf

from audiobook_engine.compiler import Compilation, compile_episode
from audiobook_engine.mixer import CHANNELS, FRAMES_PER_MS, SAMPLE_RATE, Clip, PreviewError, write_mix
from audiobook_engine.output import publish_outputs
from audiobook_engine.paid_synthesis import Estimate, estimate_synthesis
from audiobook_engine.preview import schedule_episode, write_timeline

TARGET_LUFS = -16.0
LOUDNESS_TOLERANCE_LU = 0.5
PEAK_LIMIT_DBTP = -1.0
ENCODER_HEADROOM_DB = 0.5
MP3_BITRATE_KBPS = 192
MP3_PADDING_FRAMES = 2 * 1152
SILENCE_DBFS = -55
SILENCE_SECONDS = 0.3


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
    stats = _loudnorm_stats(log, path, ("input_i", "input_tp"))
    return {
        "integrated_lufs": stats["input_i"],
        "true_peak_dbtp": stats["input_tp"],
    }


def _loudnorm_stats(log: str, path: Path, fields: tuple[str, ...]) -> dict[str, float | None]:
    match = re.search(r'\{\s*"input_i"\s*:[^}]+\}', log)
    if not match:
        raise BuildError(f"FFmpeg did not report loudness for {path.name}.")
    try:
        stats = json.loads(match[0])
        values = {field: float(stats[field]) for field in fields}
        for value in values.values():
            if not math.isfinite(value) and value != -math.inf:
                raise ValueError("invalid loudness measurement")
    except (ValueError, KeyError, TypeError) as exc:
        raise BuildError(f"Invalid FFmpeg loudness measurements for {path.name}.") from exc
    return {field: None if value == -math.inf else value for field, value in values.items()}


def _master_release(
    executable: str, mix: Path, master: Path, report: dict, checkpoint: Callable[[str], None],
) -> list[tuple[int, int]]:
    profile = f"loudnorm=I={TARGET_LUFS}:TP={PEAK_LIMIT_DBTP - ENCODER_HEADROOM_DB}:LRA=50"
    first_pass = _ffmpeg(
        executable, mix, "-af",
        f"silencedetect=noise={SILENCE_DBFS}dB:d={SILENCE_SECONDS},{profile}:print_format=json",
        "-f", "null", "-",
    )
    fields = {
        "input_i": "measured_I", "input_tp": "measured_TP", "input_lra": "measured_LRA",
        "input_thresh": "measured_thresh", "target_offset": "offset",
    }
    stats = _loudnorm_stats(first_pass, mix, tuple(fields))
    report["mastering"]["input"] = stats
    if any(value is None for value in stats.values()):
        raise BuildError("The pre-master mix has no measurable loudness for two-pass mastering.")
    measured = ":".join(f"{option}={stats[field]}" for field, option in fields.items())
    checkpoint("Mastering")
    _ffmpeg(
        executable, mix, "-af", f"{profile}:{measured}:linear=true",
        "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s24le", str(master),
    )
    starts = re.findall(r"silence_start: ([-+\d.eE]+)", first_pass)
    ends = re.findall(r"silence_end: ([-+\d.eE]+)", first_pass)
    return [(round(float(start) * SAMPLE_RATE), round(float(end) * SAMPLE_RATE)) for start, end in zip(starts, ends)]


def _check_audio(
    executable: str,
    path: Path,
    expected_frames: int,
    formats: tuple[str, ...],
    subtype: str,
    padding: int,
    warnings: list[str],
    *,
    strict: bool = False,
) -> dict:
    info = sf.info(path)
    if info.format not in formats or (info.subtype, info.samplerate, info.channels) != (
        subtype, SAMPLE_RATE, CHANNELS
    ):
        raise BuildError(f"Unexpected audio format for {path.name}: {info}")
    if info.frames <= 0 or abs(info.frames - expected_frames) > padding:
        raise BuildError(f"{path.name} has {info.frames} frames, expected {expected_frames}.")

    pcm_hash = sha256() if strict and subtype == "PCM_24" else None
    decoded_frames = info.frames
    if strict:
        dtype = "int32" if pcm_hash else "float64"
        decoded_frames = 0
        for block in sf.blocks(path, blocksize=SAMPLE_RATE, dtype=dtype, always_2d=True):
            if not np.isfinite(block).all():
                raise BuildError(f"{path.name} decodes to non-finite samples.")
            decoded_frames += len(block)
            if pcm_hash:
                pcm_hash.update(block.astype("<i4", copy=False).tobytes())
        if decoded_frames <= 0 or abs(decoded_frames - expected_frames) > padding:
            raise BuildError(f"{path.name} decodes to {decoded_frames} frames, expected {expected_frames}.")
    measurements = _measure(executable, path)
    loudness = measurements["integrated_lufs"]
    peak = measurements["true_peak_dbtp"]
    if not strict and peak is not None and peak >= 0:
        raise BuildError(f"{path.name} reaches {peak:.2f} dBTP. Lower cue gains before building.")
    if strict and peak is None:
        warnings.append(f"{path.name} has no measurable true peak.")
    if peak is not None and peak > PEAK_LIMIT_DBTP:
        warnings.append(f"{path.name} exceeds {PEAK_LIMIT_DBTP:g} dBTP ({peak:.2f} dBTP).")
    if loudness is None:
        warnings.append(f"{path.name} has no measurable integrated loudness.")
    elif abs(loudness - TARGET_LUFS) > LOUDNESS_TOLERANCE_LU:
        warnings.append(f"{path.name} measures {loudness:.2f} LUFS (target {TARGET_LUFS:g} LUFS).")

    qc = {"frames": decoded_frames, **measurements}
    if pcm_hash:
        qc["decoded_pcm_sha256"] = pcm_hash.hexdigest()
    return qc


def schedule_build(compilation: Compilation) -> tuple[dict, list[Clip]]:
    try:
        return schedule_episode(compilation)
    except PreviewError as exc:
        if compilation.plan["missing_takes"]:
            raise MissingTakesError(str(exc), estimate_synthesis(compilation)) from exc
        raise


def stage_build(
    executable: str, compilation: Compilation, timeline: dict, clips: list[Clip], staged: Path,
    report: dict, *, release: bool = False,
    progress: Callable[[str], None] = lambda _: None, checkpoint: Callable[[], None] | None = None,
) -> None:
    """Render audio and QC to a working directory without publishing any files."""
    frames = timeline["total_frames"]
    duration_target = compilation.plan.get("duration_target")
    warnings = [] if release else list(compilation.plan["take_warnings"])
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

    stem_names = {
        track: f"stem-{number:02d}-{track.lower()[:100]}.wav"
        for number, track in enumerate(timeline["tracks"], start=1)
    }
    master = staged / "master.wav"
    mix = staged / "pre-master.wav"
    report.update(
        {
            "schema_version": 1,
            "episode": compilation.plan["episode"],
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
            },
            "audio": {},
            "pre_master": {"mix": mix.name, "stems": stem_names},
            "warnings": warnings,
        }
    )
    audio = report["audio"]
    qc_issues = []
    issues = qc_issues if release else warnings
    if release:
        report["qc_errors"] = qc_issues
    try:
        progress("Mixing audio")
        write_mix(
            mix, clips, timeline, stems={track: staged / name for track, name in stem_names.items()},
            checkpoint=checkpoint,
        )
        progress("Measuring loudness")
        if release:
            report["mastering"]["passes"] = 2
            report["detected_silences"] = _master_release(executable, mix, master, report, progress)
        else:
            input_levels = _measure(executable, mix)
            loudness = input_levels["integrated_lufs"]
            peak = input_levels["true_peak_dbtp"]
            gain = TARGET_LUFS - loudness if loudness is not None else 0.0
            if peak is not None:
                gain = min(gain, PEAK_LIMIT_DBTP - ENCODER_HEADROOM_DB - peak)
            gain = round(gain, 3)
            report["mastering"].update(gain_db=gain, input=input_levels)
            progress("Mastering")
            _ffmpeg(
                executable, mix, "-af", f"volume={gain}dB:precision=double", "-c:a", "pcm_s24le", str(master),
            )
        progress("Checking the master")
        audio[master.name] = _check_audio(
            executable, master, frames, ("WAV", "WAVEX"), "PCM_24", 0, issues, strict=release,
        )
        audio[master.name]["sha256"] = write_timeline(staged / "timeline.json", timeline, master)
        mp3_outputs = {"preview.mp3": None}
        if release:
            mp3_outputs["distribution.mp3"] = compilation.plan["title"]
        for name, title in mp3_outputs.items():
            progress(f"Encoding {name}")
            path = staged / name
            metadata = ("-metadata", f"title={title}") if title is not None else ()
            _ffmpeg(executable, master, "-c:a", "libmp3lame", "-b:a", f"{MP3_BITRATE_KBPS}k", *metadata, str(path))
            progress(f"Checking {name}")
            audio[name] = _check_audio(
                executable, path, frames, ("MP3",), "MPEG_LAYER_III", MP3_PADDING_FRAMES, issues, strict=release,
            )
            with path.open("rb") as file:
                audio[name]["sha256"] = file_digest(file, "sha256").hexdigest()
            audio[name]["bitrate_kbps"] = MP3_BITRATE_KBPS
    except sf.SoundFileError as exc:
        raise BuildError(f"Could not read or write build audio: {exc}") from exc


def build_episode(episode: str, project: str | Path | None = None) -> BuildResult:
    """Validate and export a listening copy from the current local media."""
    compilation = compile_episode(episode, project)
    timeline, clips = schedule_build(compilation)
    executable = shutil.which("ffmpeg")
    if executable is None:
        raise BuildError("ffmpeg was not found on PATH. Install FFmpeg to build a listening copy.")

    output = compilation.output_dir / "build"
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output, prefix=".build-") as directory:
        staged = Path(directory)
        report = {}
        stage_build(executable, compilation, timeline, clips, staged, report)
        report_path = staged / "qc-report.json"
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        filenames = ("master.wav", "preview.mp3", "timeline.json", "qc-report.json", "pre-master.wav")
        destinations = tuple(output / name for name in (*filenames, *report["pre_master"]["stems"].values()))
        publish_outputs(staged, *destinations, managed_glob="stem-[0-9][0-9]*-*.wav")
    return BuildResult(destinations, tuple(report["warnings"]))
