"""Render H.264 video with cuts anchored to an archived audio release."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from time import perf_counter
from typing import TYPE_CHECKING, BinaryIO
from uuid import uuid4

from audiobook_engine.output import publish_directory
from audiobook_engine.video.captions import Caption, excerpt_captions, write_excerpt_srt
from audiobook_engine.video.doctor import SUBTITLE_FONT
from audiobook_engine.video.images import ImageIndex, read_index, verify_image
from audiobook_engine.video.sources import read_audio_source
from audiobook_engine.video.status import valid_portrait_crop
from audiobook_engine.video.storyboard import Orientation, ResolvedStoryboard, Span, TimedShot, resolve_storyboard
from audiobook_engine.video.workspace import VideoError, VideoWorkspace, managed_path

if TYPE_CHECKING:
    from PIL import Image, ImageFont


FPS = 30
SIZES = {"landscape": (960, 540), "portrait": (540, 960)}
FULL_CROP = (0.0, 0.0, 1.0, 1.0)


def _video_frame(samples: int, rate: int) -> int:
    return (samples * FPS + rate - 1) // rate


@dataclass(frozen=True)
class PreviewShot:
    item: TimedShot
    first: int
    last: int


@dataclass(frozen=True)
class Artwork:
    path: Path | None
    image_id: str
    digest: str | None = None
    crop: list[float] | None = None


@dataclass(frozen=True)
class RenderPlan:
    first: int
    last: int
    orientation: Orientation
    size: tuple[int, int]
    with_captions: bool
    clip_id: str | None = None


def _image_for_shot(
    workspace: VideoWorkspace, index: ImageIndex, shot: PreviewShot, orientation: Orientation, warnings: list[str],
) -> Artwork:
    plan = shot.item.shot
    candidates = []
    if orientation == "portrait" and plan.portrait_image:
        candidates.append((plan.portrait_image, "portrait", None))
    candidates.append((plan.image, "landscape", plan.portrait_crop if orientation == "portrait" else None))
    for image_id, expected, crop in candidates:
        entry = index.images.get(image_id)
        if entry is None:
            warnings.append(f"{plan.id}: missing image {image_id}.")
            continue
        version = entry.versions[entry.selected]
        if version.orientation != expected:
            warnings.append(f"{plan.id}: {image_id} needs a {expected} version.")
            continue
        if orientation == "portrait" and expected == "landscape" and not valid_portrait_crop(crop, version):
            warnings.append(f"{plan.id}: {image_id} needs an explicit 9:16 crop or a portrait image.")
            continue
        try:
            path = verify_image(workspace, entry.selected, version)
        except (OSError, VideoError) as exc:
            warnings.append(f"{plan.id}: {exc}")
            continue
        if version.review_required:
            warnings.append(f"{plan.id}: selected image {image_id} is marked for review.")
        return Artwork(path, image_id, entry.selected, crop)
    return Artwork(None, plan.portrait_image or plan.image)


def _fit_crop(
    image: Image.Image, size: tuple[int, int], base: list[float] | None, viewport: list[float] | tuple[float, ...],
) -> Image.Image:
    from PIL import Image

    left, top, width, height = base or FULL_CROP
    x, y, w, h = viewport
    box_width = image.width * width * w
    box_height = image.height * height * h
    cx = image.width * (left + width * (x + w / 2))
    cy = image.height * (top + height * (y + h / 2))
    ratio = size[0] / size[1]
    fitted_width = min(box_width, box_height * ratio)
    fitted_height = min(box_height, box_width / ratio)
    box = (
        max(0, cx - fitted_width / 2), max(0, cy - fitted_height / 2),
        min(image.width, cx + fitted_width / 2), min(image.height, cy + fitted_height / 2),
    )
    return image.resize(size, Image.Resampling.LANCZOS, box=box)


def _caption_cards(
    captions: list[Caption], font: ImageFont.FreeTypeFont, width: int,
) -> list[Caption]:
    cards = []
    for caption in captions:
        lines: list[str] = []
        line = ""
        for word in caption.text.split():
            candidate = f"{line} {word}" if line else word
            if font.getlength(candidate) <= width:
                line = candidate
                continue
            if line:
                lines.append(line)
                line = ""
            for letter in word:
                if line and font.getlength(line + letter) > width:
                    lines.append(line)
                    line = ""
                line += letter
        if line:
            lines.append(line)
        chunks = ["\n".join(lines[i:i + 2]) for i in range(0, len(lines), 2)]
        total = sum(len(chunk) for chunk in chunks)
        elapsed = 0
        for chunk in chunks:
            start = caption.start + (caption.end - caption.start) * elapsed // total
            elapsed += len(chunk)
            end = caption.start + (caption.end - caption.start) * elapsed // total
            cards.append(Caption(start, end, chunk))
    return sorted(cards, key=lambda card: card.start)


def _draw_caption(frame: Image.Image, text: str, font: ImageFont.FreeTypeFont) -> Image.Image:
    from PIL import Image, ImageDraw

    overlay = Image.new("RGBA", frame.size)
    draw = ImageDraw.Draw(overlay)
    scale = frame.height / SIZES["portrait"][1]
    spacing = round(5 * scale)
    pad_x, pad_y = round(14 * scale), round(8 * scale)
    center = (frame.width * 0.46, frame.height * 0.79)
    left, top, right, bottom = draw.multiline_textbbox(
        center, text, font=font, anchor="md", align="center", spacing=spacing,
    )
    draw.rounded_rectangle(
        (left - pad_x, top - pad_y, right + pad_x, bottom + pad_y), radius=round(9 * scale), fill=(0, 0, 0, 224),
    )
    draw.multiline_text(center, text, font=font, anchor="md", align="center", spacing=spacing, fill="white")
    frame = frame.copy()
    frame.paste(overlay, mask=overlay.getchannel("A"))
    return frame


def _render_frames(
    stream: BinaryIO, shots: list[tuple[PreviewShot, Artwork]], render: RenderPlan,
    captions: list[Caption], rate: int, font: ImageFont.FreeTypeFont,
    pauses: list[tuple[int, int]],
    checkpoint: Callable[[], None] | None = None,
) -> list[dict]:
    from PIL import Image, ImageDraw

    size = render.size
    cards = [
        (_video_frame(card.start, rate), _video_frame(card.end, rate), card.text)
        for card in _caption_cards(captions, font, int(size[0] * 0.72))
    ]
    report = []
    for shot, artwork in shots:
        plan = shot.item.shot
        path, image_id, digest, crop = artwork.path, artwork.image_id, artwork.digest, artwork.crop
        image = None
        if path is not None:
            with Image.open(path) as source:
                image = source.convert("RGB")
        else:
            placeholder = Image.new("RGB", size, "#253142")
            ImageDraw.Draw(placeholder).multiline_text(
                (size[0] // 2, size[1] // 2), f"Missing artwork\n{plan.id} · {image_id}", font=font,
                fill="white", anchor="mm", align="center",
            )
        report.append({
            "id": plan.id, "image": image_id, "sha256": digest, "placeholder": path is None,
            "first_video_frame": shot.first, "end_video_frame": shot.last,
        })
        start_crop = plan.start_crop or FULL_CROP
        end_crop = plan.end_crop if plan.motion != "hold" else None
        frozen = [
            (max(shot.item.start_frame, start) * FPS, min(shot.item.end_frame, end) * FPS)
            for start, end in pauses if start < shot.item.end_frame and shot.item.start_frame < end
        ]
        duration = (shot.item.end_frame - shot.item.start_frame) * FPS - sum(end - start for start, end in frozen)
        moving = image is not None and end_crop is not None and tuple(start_crop) != tuple(end_crop)
        moving = moving and duration > 0
        if not moving:
            still = _fit_crop(image, size, crop, start_crop) if image is not None else placeholder
        active_cards = [(start, end, text) for start, end, text in cards if start < shot.last and end > shot.first]
        previous = None
        pixels = b""
        for frame_num in range(shot.first, shot.last):
            if checkpoint is not None and (frame_num - shot.first) % FPS == 0:
                checkpoint()
            text = next((text for start, end, text in reversed(active_cards) if start <= frame_num < end), "")
            phase = 0.0
            if moving:
                source_time = render.first * FPS + frame_num * rate
                elapsed = source_time - shot.item.start_frame * FPS
                elapsed -= sum(max(0, min(source_time, end) - start) for start, end in frozen)
                phase = elapsed / duration
            if (phase, text) != previous:
                if moving:
                    viewport = tuple(start + (end - start) * phase for start, end in zip(start_crop, end_crop))
                    frame = _fit_crop(image, size, crop, viewport)
                else:
                    frame = still
                pixels = (_draw_caption(frame, text, font) if text else frame).tobytes()
                previous = phase, text
            stream.write(pixels)
    return report


def render_preview(
    workspace: VideoWorkspace, span: Span | None = None, orientation: Orientation | None = None, clip_id: str | None = None,
    *, progress: Callable[[str], None] = lambda _: None, checkpoint: Callable[[], None] | None = None,
) -> Path:
    storyboard = resolve_storyboard(workspace)
    timing = storyboard.timing
    if span is not None and clip_id is not None:
        raise VideoError("Choose either an event range or a storyboard clip.")
    if clip_id is not None:
        clip = next((item for item in storyboard.clips if item.clip.id == clip_id), None)
        if clip is None:
            raise VideoError(f"Unknown storyboard clip {clip_id!r}.")
        first, last = clip.start_frame, clip.end_frame
        orientation = orientation or "portrait"
        with_captions = clip.clip.captions == "burned_in"
    else:
        first, last = timing.span(span) if span else (storyboard.start_frame, storyboard.end_frame)
        orientation = orientation or "landscape"
        with_captions = True
    if first < storyboard.start_frame or last > storyboard.end_frame:
        raise VideoError("The preview range is outside the storyboard.")
    render = RenderPlan(first, last, orientation, SIZES[orientation], with_captions, clip_id)
    shots, warnings = prepare_shots(workspace, storyboard, render, allow_placeholders=True)

    directory = workspace.path("output", "video", "preview")
    directory.mkdir(parents=True, exist_ok=True)
    destination = managed_path(directory, uuid4().hex)
    with TemporaryDirectory(dir=directory, prefix=".preview-") as temp:
        staged = Path(temp)
        progress("Rendering preview")
        report = render_video(storyboard, render, shots, staged / "preview.mp4", warnings, checkpoint=checkpoint)
        read_audio_source(workspace.episode, timing.source.build_id, workspace.project.manifest)
        (staged / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        progress("Saving preview")
        if not publish_directory(staged, destination):
            raise VideoError("A preview with the same ID already exists.")
    return destination


def prepare_shots(
    workspace: VideoWorkspace, storyboard: ResolvedStoryboard, render: RenderPlan, *, allow_placeholders: bool,
    index: ImageIndex | None = None,
) -> tuple[list[tuple[PreviewShot, Artwork]], list[str]]:
    if not storyboard.shots:
        raise VideoError("Add shots to video.yaml before rendering.")
    rate = storyboard.timing.source.sample_rate
    title = "Preview" if allow_placeholders else (render.clip_id or "YouTube")
    warnings = storyboard.timing.cut_warnings(title, render.first, render.last)
    shots = []
    missing = []
    if index is None:
        index = read_index(workspace)
    for item in storyboard.shots:
        if item.start_frame >= render.last or item.end_frame <= render.first:
            continue
        start = _video_frame(max(render.first, item.start_frame) - render.first, rate)
        end = _video_frame(min(render.last, item.end_frame) - render.first, rate)
        if start == end:
            raise VideoError(f"{item.shot.id}: no video frames at {FPS} fps in this range.")
        shot = PreviewShot(item, start, end)
        artwork = _image_for_shot(workspace, index, shot, render.orientation, warnings)
        if artwork.path is None:
            missing.append(f"{item.shot.id} ({artwork.image_id})")
        shots.append((shot, artwork))
    if missing and not allow_placeholders:
        raise VideoError(f"{title}: missing usable {render.orientation} artwork for {', '.join(missing)}.")
    return shots, warnings


def render_video(
    storyboard: ResolvedStoryboard, render: RenderPlan, shots: list[tuple[PreviewShot, Artwork]],
    movie: Path, warnings: list[str], *, font_path: Path = SUBTITLE_FONT, checkpoint: Callable[[], None] | None = None,
) -> dict:
    try:
        from PIL import ImageFont
    except ImportError as exc:
        raise VideoError("Video rendering requires Pillow. Run uv sync --locked --extra video.") from exc
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise VideoError("Install FFmpeg or add it to PATH. Run video doctor for details.")

    started = perf_counter()
    timing = storyboard.timing
    source = timing.source
    first, last = render.first, render.last
    rate = source.sample_rate
    width, height = render.size
    font = ImageFont.truetype(font_path, size=round(32 * height / SIZES[render.orientation][1]))
    pauses = timing.pause_ranges(storyboard.plan.protected_pauses)
    captions = excerpt_captions(timing, first, last, storyboard.plan.protected_pauses) if render.with_captions else []
    with TemporaryFile() as errors:
        command = [
            ffmpeg, "-v", "error", "-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", f"{width}x{height}",
            "-framerate", str(FPS), "-i", "pipe:0", "-i", str(source.directory / "master.wav"),
            "-map", "0:v:0", "-map", "1:a:0", "-af", f"atrim=start_sample={first}:end_sample={last},asetpts=PTS-STARTPTS",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", "-movie_timescale", "48000",
            "-movflags", "+faststart", str(movie),
        ]
        burned = captions if render.orientation == "portrait" else []
        with subprocess.Popen(command, stdin=subprocess.PIPE, stderr=errors) as process:
            assert process.stdin is not None
            try:
                entries = _render_frames(process.stdin, shots, render, burned, rate, font, pauses, checkpoint)
                process.stdin.close()
                process.wait()
            except BrokenPipeError:
                with suppress(BrokenPipeError):
                    process.stdin.close()
                process.wait()
                if not process.returncode:
                    raise VideoError("FFmpeg closed the video input before all frames were written.")
            finally:
                if process.poll() is None:
                    process.kill()
                with suppress(BrokenPipeError):
                    process.stdin.close()
        if process.returncode:
            errors.seek(0)
            detail = errors.read().decode("utf-8", errors="replace").strip()
            raise VideoError(f"FFmpeg could not render {movie.name}. {detail}")
    if render.orientation == "landscape" and render.with_captions:
        write_excerpt_srt(movie.with_name("subtitles.srt"), captions, rate)
    return {
        "episode": storyboard.plan.episode, "audio_build_id": source.build_id, "clip": render.clip_id,
        "orientation": render.orientation, "width": width, "height": height, "fps": FPS,
        "audio_start_sample": first, "audio_end_sample": last, "sample_rate": rate,
        "video_frames": shots[-1][0].last, "render_seconds": round(perf_counter() - started, 3),
        "shots": entries, "warnings": warnings,
    }


def write_thumbnail(destination: Path, shot: PreviewShot, artwork: Artwork) -> None:
    from PIL import Image

    assert artwork.path is not None
    with Image.open(artwork.path) as source:
        image = _fit_crop(source.convert("RGB"), (1280, 720), artwork.crop, shot.item.shot.start_crop or FULL_CROP)
    image.save(destination, quality=90)
