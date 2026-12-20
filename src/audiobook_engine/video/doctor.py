"""Diagnose local video dependencies without contacting any service."""

import shutil
import subprocess
from pathlib import Path

from audiobook_engine.doctor import Check, check_tool, tool_output
from audiobook_engine.project import ProjectError, load_project

SUBTITLE_FONT = Path(__file__).parent / "fonts" / "Lato-Regular.ttf"
_POLISH_LETTERS = "ąćęłńóśźżĄĆĘŁŃÓŚŹŻ"
_REQUIRED_FILTERS = {"crop", "scale", "overlay", "zoompan", "xfade"}
_TEXT_FILTERS = {"ass", "drawtext", "subtitles"}


def _ffmpeg_features(executable: str, kind: str, required: set[str]) -> Check:
    name = f"FFmpeg {kind}"
    try:
        listing = tool_output(executable, f"-{kind}")
    except (OSError, subprocess.SubprocessError) as exc:
        return Check(name, False, str(exc))

    available = set()
    for line in listing.splitlines():
        fields = line.split()
        if len(fields) >= 3 and fields[1] != "=":
            flags = fields[0]
            if kind == "filters" and "->" in fields[2]:
                available.add(fields[1])
            if kind == "encoders" and len(flags) == 6 and flags[0] in "AV":
                available.add(fields[1])
    missing = required - available
    if missing:
        return Check(name, False, f"Missing {', '.join(sorted(missing))}.")
    detail = ", ".join(sorted(required))
    if kind == "filters" and (missing_text := _TEXT_FILTERS - available):
        detail += f". Optional text filters absent: {', '.join(sorted(missing_text))}."
    return Check(name, True, detail)


def _check_images_and_font() -> list[Check]:
    try:
        from PIL import ImageFont, __version__, features
    except ImportError:
        return [
            Check("Pillow", False, "Install the video extra with uv sync --locked --extra video."),
            Check("Subtitle font", False, "Pillow is required to check the bundled Lato Regular font."),
        ]

    missing = [label for module, label in (("zlib", "PNG"), ("jpg", "JPEG")) if not features.check(module)]
    images = Check("Pillow", not missing, f"Missing {', '.join(missing)} support." if missing else f"{__version__}, PNG and JPEG")
    try:
        font = ImageFont.truetype(SUBTITLE_FONT, size=48)
        missing_glyph = bytes(font.getmask("\U0010ffff"))
        if any(bytes(font.getmask(letter)) == missing_glyph for letter in _POLISH_LETTERS):
            raise ValueError("Missing Polish glyphs.")
        font_check = Check("Subtitle font", True, "Lato Regular, Polish glyphs available")
    except (OSError, ImportError, ValueError) as exc:
        font_check = Check("Subtitle font", False, str(exc))
    return [images, font_check]


def check_video_environment(project: str | Path | None = None) -> list[Check]:
    try:
        selected = load_project(project)
        checks = [Check("Workspace", True, str(selected.manifest))]
        free = shutil.disk_usage(selected.root).free
        checks.append(Check("Disk space", free > 0, f"{free / (1024 ** 3):.2f} GiB free in {selected.root}"))
    except ProjectError as exc:
        checks = [Check("Workspace", False, str(exc))]
    except OSError as exc:
        checks.append(Check("Disk space", False, str(exc)))

    ffmpeg, executable = check_tool("ffmpeg", "FFmpeg")
    ffprobe, _ = check_tool("ffprobe", "ffprobe")
    checks.extend((ffmpeg, ffprobe))
    if ffmpeg.ok and executable:
        checks.append(_ffmpeg_features(executable, "encoders", {"libx264", "aac"}))
        checks.append(_ffmpeg_features(executable, "filters", _REQUIRED_FILTERS))
    checks.extend(_check_images_and_font())
    return checks
