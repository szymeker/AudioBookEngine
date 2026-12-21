"""Versioned storyboard and sample-accurate resolution against archived audio."""

import json
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, model_validator

from audiobook_engine.script import Identifier, NonBlank, SHA256, StrictModel, Version1
from audiobook_engine.script_input import ScriptError, YamlInput
from audiobook_engine.video.sources import AudioSource, read_audio_source
from audiobook_engine.video.workspace import VideoError, VideoWorkspace, read_references, read_yaml


def _crop_bounds(values: list[float]) -> list[float]:
    x, y, width, height = values
    if not width or not height or x + width > 1 or y + height > 1:
        raise ValueError("the crop must have positive dimensions and fit within the image")
    return values


Crop = Annotated[list[Annotated[float, Field(ge=0, le=1)]], Field(min_length=4, max_length=4), AfterValidator(_crop_bounds)]


class EventAnchor(StrictModel):
    event: Identifier
    point: Literal["start", "end"] = "start"
    offset_ms: int = 0


Anchor = Identifier | EventAnchor
AudioStart = Annotated[int, Field(ge=0, le=0)]
Orientation = Literal["landscape", "portrait"]


class Span(StrictModel):
    from_: Anchor | AudioStart = Field(alias="from")
    until: Anchor


class Clip(Span):
    id: Identifier
    targets: Annotated[list[Literal["spotify", "shorts"]], Field(min_length=1)]
    captions: Literal["burned_in", "none"] = "burned_in"

    @model_validator(mode="after")
    def unique_targets(self) -> "Clip":
        if len(set(self.targets)) != len(self.targets):
            raise ValueError("clip targets must be unique")
        return self


class Shot(StrictModel):
    id: Identifier
    at: Anchor | AudioStart
    image: Identifier
    portrait_image: Identifier | None = None
    portrait_crop: Crop | None = None
    motion: Literal["hold", "push_in", "pan"] = "hold"
    start_crop: Crop | None = None
    end_crop: Crop | None = None
    description: NonBlank | None = None
    characters: list[NonBlank] = Field(default_factory=list)
    props: dict[NonBlank, NonBlank] = Field(default_factory=dict)
    avoid: list[NonBlank] = Field(default_factory=list)
    portrait_notes: NonBlank | None = None
    references: list[Identifier] = Field(default_factory=list)
    reveal_at: Anchor | None = None


class Publishing(StrictModel):
    title: NonBlank
    clip_title: NonBlank
    description: NonBlank
    audience: NonBlank | None = None
    ai_disclosure: NonBlank | None = None


class Storyboard(StrictModel):
    schema_version: Version1
    episode: Identifier
    audio_build_id: SHA256
    range: Span | None = None
    shots: list[Shot]
    clips: list[Clip] = Field(default_factory=list)
    protected_pauses: list[Identifier] = Field(default_factory=list)
    thumbnail_shot: Identifier | None = None
    publishing: Publishing | None = None


@dataclass(frozen=True)
class AudioEvent:
    id: str
    type: str
    scene_id: str
    start_frame: int
    end_frame: int
    character: str | None


@dataclass(frozen=True)
class Timing:
    source: AudioSource
    events: dict[str, AudioEvent]

    def frame(self, anchor: Anchor | Literal[0]) -> int:
        if type(anchor) is int and anchor == 0:
            return 0
        point = EventAnchor(event=anchor) if isinstance(anchor, str) else anchor
        event = self.events.get(point.event)
        if event is None:
            raise VideoError(f"unknown audio event ID {point.event!r}.")
        frame = event.start_frame if point.point == "start" else event.end_frame
        # Round one offset to the nearest audio sample with ties away from zero.
        delta = (abs(point.offset_ms) * self.source.sample_rate + 500) // 1000
        frame += delta if point.offset_ms >= 0 else -delta
        if not 0 <= frame <= self.source.total_frames:
            raise VideoError(f"anchor for {event.id!r} is outside the audio release.")
        return frame

    def span(self, span: Span | None) -> tuple[int, int]:
        if span is None:
            return 0, self.source.total_frames
        first, last = self.frame(span.from_), self.frame(span.until)
        if first >= last:
            raise VideoError("the start must precede the end.")
        return first, last

    def cut_warnings(self, title: str, first: int, last: int) -> list[str]:
        warnings = []
        for boundary in (first, last):
            active = [event for event in self.events.values() if event.start_frame < boundary < event.end_frame]
            speech = [event.id for event in active if event.type in ("dialogue", "recording")]
            if speech:
                warnings.append(f"{title} cuts speech {', '.join(speech)} at sample {boundary}.")
                effects = [event.id for event in active if event.type == "sfx"]
                if effects:
                    warnings.append(f"{title} also cuts overlapping effects {', '.join(effects)} at sample {boundary}.")
        return warnings

    def pause_ranges(self, protected_pauses: list[str]) -> list[tuple[int, int]]:
        ranges: list[tuple[int, int]] = []
        for start, end in sorted((self.events[key].start_frame, self.events[key].end_frame) for key in protected_pauses):
            if ranges and start <= ranges[-1][1]:
                ranges[-1] = ranges[-1][0], max(end, ranges[-1][1])
            else:
                ranges.append((start, end))
        return ranges


def read_timing(workspace: VideoWorkspace, build_id: str) -> Timing:
    source = read_audio_source(workspace.episode, build_id, workspace.project.manifest)
    try:
        timeline = json.loads((source.directory / "timeline.json").read_bytes())
    except (ValueError, RecursionError) as exc:
        raise VideoError("Could not read the archived timeline.") from exc
    if not isinstance(timeline, dict) or not isinstance(timeline.get("events"), list):
        raise VideoError("The archived timeline is missing its events list.")
    events = {}
    for index, row in enumerate(timeline["events"]):
        if not isinstance(row, dict):
            raise VideoError(f"timeline.json events[{index}]: expected an event.")
        event_id, kind, scene = (row.get(key) for key in ("id", "type", "scene_id"))
        start, end = row.get("start_frame"), row.get("end_frame")
        if not all(isinstance(value, str) and value for value in (event_id, kind, scene)) or (
            type(start) is not int or type(end) is not int or not 0 <= start <= end <= source.total_frames
        ):
            raise VideoError(f"timeline.json events[{index}] ({event_id!r}): invalid event ID, type, scene or timing.")
        if event_id in events:
            raise VideoError(f"timeline.json events[{index}]: duplicate event ID {event_id!r}.")
        character = row.get("character")
        events[event_id] = AudioEvent(event_id, kind, scene, start, end, character if isinstance(character, str) else None)
    return Timing(source, events)


@dataclass(frozen=True)
class TimedShot:
    shot: Shot
    start_frame: int
    end_frame: int


@dataclass(frozen=True)
class TimedClip:
    clip: Clip
    start_frame: int
    end_frame: int


@dataclass(frozen=True)
class ResolvedStoryboard:
    plan: Storyboard
    timing: Timing
    start_frame: int
    end_frame: int
    shots: list[TimedShot]
    clips: list[TimedClip]
    warnings: list[str]

    @property
    def image_orientations(self) -> dict[str, Orientation]:
        images: dict[str, Orientation] = {}
        for item in self.shots:
            images[item.shot.image] = "landscape"
            if item.shot.portrait_image is not None:
                images[item.shot.portrait_image] = "portrait"
        return images


def _invalid(document: YamlInput, position: tuple[str | int, ...], message: str) -> VideoError:
    return VideoError(f"{document.location(*position)}: {'.'.join(map(str, position))}: {message}")


def _read_span(timing: Timing, span: Span | None, document: YamlInput, position: tuple[str | int, ...]) -> tuple[int, int]:
    try:
        return timing.span(span)
    except VideoError as exc:
        raise _invalid(document, position, str(exc)) from exc


def _read_anchor(timing: Timing, anchor: Anchor | Literal[0], document: YamlInput, *position: str | int) -> int:
    try:
        return timing.frame(anchor)
    except VideoError as exc:
        raise _invalid(document, position, str(exc)) from exc


def resolve_storyboard(workspace: VideoWorkspace, document: YamlInput | None = None) -> ResolvedStoryboard:
    if document is None:
        document = read_yaml(workspace.path("video.yaml"))
    try:
        plan = document.validate(Storyboard)
    except ScriptError as exc:
        raise VideoError(f"Episode {workspace.episode}: {exc}") from exc
    if plan.episode != workspace.episode:
        raise _invalid(document, ("episode",), f"expected {workspace.episode!r}, found {plan.episode!r}.")
    timing = read_timing(workspace, plan.audio_build_id)
    first, last = _read_span(timing, plan.range, document, ("range",))
    references = read_references(workspace)
    protected = set()
    for index, pause_id in enumerate(plan.protected_pauses):
        event = timing.events.get(pause_id)
        if event is None or event.type != "pause" or pause_id in protected:
            raise _invalid(document, ("protected_pauses", index), f"expected a unique pause event ID, got {pause_id!r}.")
        protected.add(pause_id)

    ids = set()
    starts = []
    landscape_ids = {shot.image for shot in plan.shots}
    for index, shot in enumerate(plan.shots):
        if shot.id in ids:
            raise _invalid(document, ("shots", index, "id"), f"duplicate shot ID {shot.id!r}.")
        ids.add(shot.id)
        if shot.portrait_image in landscape_ids:
            raise _invalid(
                document, ("shots", index, "portrait_image"),
                f"image {shot.portrait_image!r} is also used as a landscape image. Use a separate ID or portrait_crop.",
            )
        start = _read_anchor(timing, shot.at, document, "shots", index, "at")
        if not first <= start < last or (starts and start <= starts[-1]):
            raise _invalid(document, ("shots", index, "at"), f"shot {shot.id!r} must start in range after the preceding shot.")
        if index == 0 and start != first:
            raise _invalid(document, ("shots", index, "at"), "the first shot must start at the beginning of the range.")
        if any(timing.events[key].start_frame < start < timing.events[key].end_frame for key in protected):
            raise _invalid(document, ("shots", index, "at"), f"shot {shot.id!r} cuts inside a protected pause.")
        if shot.reveal_at is not None and start < _read_anchor(timing, shot.reveal_at, document, "shots", index, "reveal_at"):
            raise _invalid(document, ("shots", index, "at"), f"shot {shot.id!r} begins before its reveal event.")
        for ref_index, reference in enumerate(shot.references):
            if reference not in references:
                raise _invalid(document, ("shots", index, "references", ref_index), f"unknown visual reference ID {reference!r}.")
        starts.append(start)
    shots = [TimedShot(shot, start, end) for shot, start, end in zip(plan.shots, starts, [*starts[1:], last])]
    if plan.thumbnail_shot is not None and plan.thumbnail_shot not in ids:
        raise _invalid(document, ("thumbnail_shot",), f"unknown shot ID {plan.thumbnail_shot!r}.")

    ids.clear()
    clips = []
    for index, clip in enumerate(plan.clips):
        if clip.id in ids:
            raise _invalid(document, ("clips", index, "id"), f"duplicate clip ID {clip.id!r}.")
        ids.add(clip.id)
        start, end = _read_span(timing, clip, document, ("clips", index))
        if start < first or end > last:
            raise _invalid(document, ("clips", index), f"clip {clip.id!r} is outside the storyboard range.")
        clips.append(TimedClip(clip, start, end))

    warnings = timing.cut_warnings("Storyboard range", first, last)
    for item in clips:
        warnings.extend(timing.cut_warnings(item.clip.id, item.start_frame, item.end_frame))

    return ResolvedStoryboard(plan, timing, first, last, shots, clips, warnings)
