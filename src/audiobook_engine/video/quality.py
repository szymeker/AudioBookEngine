"""Measure production MP4s and collect frames for the producer's review."""

import json
import subprocess
from pathlib import Path

import numpy as np

from audiobook_engine.video.preview import FPS, RenderPlan
from audiobook_engine.video.sources import AudioSource
from audiobook_engine.video.workspace import VideoError

OUTPUT_RATE = 48000


def _run(*command: str) -> bytes:
    result = subprocess.run(command, capture_output=True, check=False)
    if result.returncode:
        raise VideoError(f"{command[0]} could not verify the video: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def _compare_audio(movie: Path, plan: RenderPlan, source: AudioSource, samples: int) -> list[dict]:
    trim = f"atrim=start_sample={plan.first}:end_sample={plan.last}"
    window = min(samples, OUTPUT_RATE)
    offsets = sorted({0, samples - window})
    measurements = []
    for offset in offsets:
        segment = f"atrim=start_sample={offset}:end_sample={offset + window}"
        pcm = ("-f", "f32le", "-c:a", "pcm_f32le", "-")
        expected = _run(
            "ffmpeg", "-v", "error", "-i", str(source.directory / "master.wav"),
            "-af", f"{trim},aformat=sample_rates={OUTPUT_RATE}:channel_layouts=stereo,{segment}", *pcm,
        )
        actual = _run(
            "ffmpeg", "-v", "error", "-i", str(movie), "-map", "0:a:0", "-af", segment, *pcm,
        )
        if len(expected) != len(actual) or len(actual) != window * 2 * 4:
            raise VideoError(f"{movie.name}: could not decode the expected audio samples at {offset}.")
        reference = np.frombuffer(expected, dtype="<f4")
        decoded = np.frombuffer(actual, dtype="<f4")
        signal = float(np.sqrt(np.mean(reference ** 2)))
        error = float(np.sqrt(np.mean((reference - decoded) ** 2)))
        # Allow lossy AAC differences while checking audible content and edit-list alignment.
        if not error <= 0.008 + 0.22 * signal:
            raise VideoError(f"{movie.name}: decoded audio differs from the master at output sample {offset}.")
        measurements.append({"start_sample": offset, "samples": window, "rms_error": round(error, 7)})
    return measurements


def _review_frames(movie: Path, destination: Path, plan: RenderPlan, shots: list[dict], count: int, font: Path) -> list[int]:
    from PIL import Image, ImageDraw, ImageFont

    times = [(shot["first_video_frame"] + shot["end_video_frame"] - 1) // 2 for shot in shots]
    frames = sorted({0, count - 1, *times})
    width, height = (144, 256) if plan.orientation == "portrait" else (256, 144)
    select = "+".join(f"eq(n,{frame})" for frame in frames)
    pixels = _run(
        "ffmpeg", "-v", "error", "-xerror", "-i", str(movie), "-map", "0:v:0",
        "-vf", f"select='{select}',scale={width}:{height}", "-fps_mode", "passthrough",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-threads:v", "1", "-",
    )
    frame_bytes = width * height * 3
    if len(pixels) != len(frames) * frame_bytes:
        raise VideoError(f"{movie.name}: could not decode all frames selected for review.")
    offsets = dict(zip(frames, range(0, len(pixels), frame_bytes)))
    columns = min(4, len(shots))
    rows = (len(shots) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * width, rows * (height + 24)), "#253142")
    draw = ImageDraw.Draw(sheet)
    label_font = ImageFont.truetype(font, 15)
    for position, (shot, frame) in enumerate(zip(shots, times)):
        x, y = position % columns * width, position // columns * (height + 24)
        offset = offsets[frame]
        sheet.paste(Image.frombytes("RGB", (width, height), pixels[offset:offset + frame_bytes]), (x, y))
        start = shot["first_video_frame"] / FPS
        draw.text((x + 5, y + height + 3), f"{shot['id']}  {int(start // 60):02d}:{start % 60:05.2f}",
                  font=label_font, fill="white")
    sheet.save(destination, quality=88)
    return frames


def check_movie(movie: Path, plan: RenderPlan, source: AudioSource, report: dict, font: Path) -> dict:
    probe = json.loads(_run(
        "ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(movie),
    ))
    streams = probe.get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), {})
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), {})
    frames = ((plan.last - plan.first) * FPS + source.sample_rate - 1) // source.sample_rate
    samples = ((plan.last - plan.first) * OUTPUT_RATE + source.sample_rate - 1) // source.sample_rate
    size = movie.stat().st_size
    if (
        len(streams) != 2 or "mp4" not in probe.get("format", {}).get("format_name", "").split(",")
        or (video.get("width"), video.get("height")) != plan.size
        or (video.get("codec_name"), video.get("pix_fmt"), video.get("avg_frame_rate")) != ("h264", "yuv420p", f"{FPS}/1")
        or video.get("nb_frames") != str(frames) or video.get("start_pts") != 0
        or (audio.get("codec_name"), audio.get("profile"), audio.get("channels")) != ("aac", "LC", 2)
        or audio.get("sample_rate") != str(OUTPUT_RATE) or audio.get("time_base") != f"1/{OUTPUT_RATE}"
        or audio.get("start_pts") != 0 or audio.get("duration_ts") != samples
    ):
        raise VideoError(f"{movie.name}: stream format, start or duration differs from the render plan.")
    if movie.stem == "spotify" and size > 1_000_000_000:
        raise VideoError("The Spotify clip exceeds 1 GB.")
    checks = _compare_audio(movie, plan, source, samples)
    sheet = movie.with_name(f"{movie.stem}-shots.jpg")
    decoded = _review_frames(movie, sheet, plan, report["shots"], frames, font)
    return {
        "width": video["width"], "height": video["height"], "fps": FPS, "frames": frames,
        "video_codec": "h264", "pixel_format": "yuv420p", "audio_codec": "aac-lc", "channels": 2,
        "audio_sample_rate": OUTPUT_RATE, "audio_samples": samples, "bytes": size,
        "master_comparison": checks, "decoded_video_frames": decoded, "contact_sheet": sheet.name,
    }
