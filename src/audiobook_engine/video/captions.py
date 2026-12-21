"""Pair archived subtitle text with the release's sample clock."""

import re
from dataclasses import dataclass
from html import escape, unescape
from pathlib import Path

from audiobook_engine.release_report import _srt_time
from audiobook_engine.video.storyboard import Timing
from audiobook_engine.video.workspace import VideoError


def archived_speech(timing: Timing) -> dict[str, str]:
    path = timing.source.directory / "subtitles.srt"
    text = path.read_text(encoding="utf-8-sig").strip()
    cues = re.split(r"\n[ \t]*\n", text) if text else []
    events = [
        event for event in sorted(timing.events.values(), key=lambda event: event.start_frame)
        if event.type in ("dialogue", "recording")
    ]
    if len(cues) != len(events):
        raise VideoError("Archived subtitles do not match the number of dialogue and recording events.")
    lines = {}
    rate = timing.source.sample_rate
    for index, (cue, event) in enumerate(zip(cues, events), start=1):
        fields = cue.splitlines()
        start = event.start_frame * 1000 // rate
        end = (event.end_frame * 1000 + rate - 1) // rate
        expected = f"{_srt_time(start)} --> {_srt_time(end)}"
        if len(fields) < 3 or fields[:2] != [str(index), expected]:
            raise VideoError(f"Archived subtitle {index} does not match the timing of event {event.id!r}.")
        lines[event.id] = unescape("\n".join(fields[2:]))
    return lines


@dataclass(frozen=True)
class Caption:
    start: int
    end: int
    text: str


def excerpt_captions(timing: Timing, first: int, last: int, protected_pauses: list[str]) -> list[Caption]:
    """Keep complete speech and subtract protected pauses, in samples relative to the excerpt."""
    captions = []
    protected = timing.pause_ranges(protected_pauses)
    for event_id, text in archived_speech(timing).items():
        event = timing.events[event_id]
        if not first <= event.start_frame < event.end_frame <= last:
            continue
        start = event.start_frame
        for pause_start, pause_end in protected:
            if pause_start >= event.end_frame:
                break
            if pause_end <= start:
                continue
            if start < pause_start:
                captions.append(Caption(start - first, pause_start - first, text))
            start = pause_end
        if start < event.end_frame:
            captions.append(Caption(start - first, event.end_frame - first, text))
    return sorted(captions, key=lambda caption: caption.start)


def format_excerpt_srt(captions: list[Caption], rate: int) -> str:
    cues = []
    for caption in captions:
        start = (caption.start * 1000 + rate - 1) // rate
        end = caption.end * 1000 // rate
        if start < end:
            text = escape(caption.text, quote=False)
            cues.append(f"{len(cues) + 1}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}\n")
    return "\n".join(cues)


def write_excerpt_srt(path: Path, captions: list[Caption], rate: int) -> None:
    path.write_text(format_excerpt_srt(captions, rate), encoding="utf-8")
