"""Prepare a reproducible handoff from an archived audio release."""

import csv
import re
from hashlib import sha256
from html import unescape
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from audiobook_engine.output import publish_directory
from audiobook_engine.release import read_exported_release_manifest
from audiobook_engine.release_report import _srt_time
from audiobook_engine.script import Production
from audiobook_engine.script_input import InputFile, ScriptError, YamlInput, markdown_source_name
from audiobook_engine.video.images import read_image
from audiobook_engine.video.status import video_status
from audiobook_engine.video.storyboard import AudioEvent, Span, Storyboard, Timing, read_timing, resolve_storyboard
from audiobook_engine.video.workspace import (
    VideoError, VideoWorkspace, contained_file, managed_path, read_references, read_yaml, yaml_bytes,
)


def _speech(timing: Timing) -> dict[str, str]:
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


def _directions(workspace: VideoWorkspace, timing: Timing, events: list[AudioEvent]) -> dict[str, list[str]] | None:
    source = timing.source
    manifest = read_exported_release_manifest(source.directory, workspace.episode, source.build_id)
    revision = manifest.get("revision")
    hashes = revision.get("input_hashes") if isinstance(revision, dict) else None
    if not isinstance(hashes, dict):
        return None

    def verified(path: Path) -> InputFile | None:
        expected = hashes.get(path.relative_to(workspace.project.root).as_posix())
        if not isinstance(expected, str) or not path.is_file():
            return None
        file = InputFile.read(path)
        return file if file.sha256 == expected else None

    try:
        document = verified(workspace.path("production.yaml"))
        if document is None:
            return None
        production = YamlInput.parse(document).validate(Production)
        if production.episode != workspace.episode:
            return None
        source_name = markdown_source_name(production.source_sha256) if production.source_sha256 else "source.md"
        source_path = workspace.path(*Path(source_name).parts)
        archived_source = source_path.relative_to(workspace.project.root).as_posix() in hashes
        if (production.source_sha256 or archived_source) and verified(source_path) is None:
            return None
    except (OSError, ScriptError, VideoError):
        return None
    scene_ids = {event.scene_id for event in events}
    return {
        scene.id: [direction.text for direction in scene.directions]
        for scene in production.scenes if scene.id in scene_ids and scene.directions
    }


def _events_table(events: list[AudioEvent], speech: dict[str, str]) -> bytes:
    output = StringIO(newline="")
    writer = csv.writer(output, delimiter="\t", lineterminator="\n")
    writer.writerow(("event_id", "type", "scene", "start_frame", "end_frame", "character_id", "text"))
    for event in events:
        writer.writerow((
            event.id, event.type, event.scene_id, event.start_frame, event.end_frame, event.character,
            " ".join(speech.get(event.id, "").splitlines()),
        ))
    return output.getvalue().encode("utf-8")


def _handoff_gaps(workspace: VideoWorkspace, template: Storyboard) -> list[dict]:
    try:
        plan = read_yaml(workspace.path("video.yaml")).validate(Storyboard)
        if plan.audio_build_id == template.audio_build_id and plan.range == template.range:
            storyboard = resolve_storyboard(workspace)
            report = video_status(workspace, storyboard)
            return [
                {key: value for key, value in {
                    "code": gap.code, "image": gap.image, "shot": gap.shot, "clips": list(gap.clips),
                }.items() if value}
                for gap in report.gaps
            ]
    except FileNotFoundError:
        pass
    except (ScriptError, VideoError):
        return [{"code": "invalid_storyboard", "action": "Run video validate --draft in the project."}]
    return [{"code": "missing_storyboard", "action": "Prepare shots for this audio selection."}]


def prepare_brief(
    workspace: VideoWorkspace, build_id: str, span: Span | None = None, reference_ids: tuple[str, ...] = (),
) -> Path:
    timing = read_timing(workspace, build_id)
    first, last = timing.span(span)
    speech = _speech(timing)
    events = sorted(timing.events.values(), key=lambda event: event.start_frame)
    in_range = [
        event for event in events
        if event.start_frame < last and (first <= event.start_frame or first < event.end_frame)
    ]
    visible_speech = {
        event.id: speech[event.id] for event in in_range
        if event.id in speech and first <= event.start_frame and event.end_frame <= last
    }
    if span is not None:
        anchor_ids = {
            anchor if isinstance(anchor, str) else anchor.event
            for anchor in (span.from_, span.until) if not isinstance(anchor, int)
        }
        # Include the boundaries as valid anchors even if their text is outside the brief's range.
        included_ids = {event.id for event in in_range} | anchor_ids
        in_range = [event for event in events if event.id in included_ids]
    speakers = sorted({text.partition(": ")[0] for text in visible_speech.values()})
    directions = _directions(workspace, timing, [
        event for event in in_range if first <= event.start_frame and event.end_frame <= last
    ])
    notes = [
        f"# {timing.source.title}", "", f"Episode {workspace.episode}",
        f"Audio build `{build_id}`", "",
        f"Samples {first} to {last} (end exclusive) at {timing.source.sample_rate} Hz.", "",
        "Use event IDs in events.tsv to anchor shots in video.yaml. Frame numbers are audio samples.",
        "List each illustration under a stable image ID. Reuse an ID for multiple shots of the same image.",
        "The first shot must start at the start of the range. Use at: 0 for the beginning of the master.", "",
        "## Characters heard", "",
        *(f"- {name}" for name in speakers),
    ]
    if not speakers:
        notes.append("No complete speech cues in this range.")
    notes.extend(("", "## Stage directions", ""))
    if directions is None:
        notes.append("Authoring inputs could not be matched to the archived release. Use the archived dialogue.")
    elif span is not None:
        # Scene-level notes may describe events beyond the selected range.
        notes.append("Stage directions are available in the full-episode brief.")
    else:
        notes.extend(f"- {scene} · {note}" for scene, entries in directions.items() for note in entries)
        if not directions:
            notes.append("No stage directions in the matching production script.")
    notes.extend(("", "## Remaining work", "", "- Plan the shots before importing illustrations.",
                  "- After placing the plan in the episode directory, run video validate --draft or video status."))

    template = Storyboard(schema_version=1, episode=workspace.episode, audio_build_id=build_id, range=span, shots=[])
    files = {
        "brief.md": ("\n".join(notes) + "\n").encode("utf-8"),
        "events.tsv": _events_table(in_range, visible_speech),
        "video.yaml": yaml_bytes(template.model_dump(by_alias=True, exclude_none=True)),
        "gaps.yaml": yaml_bytes({"schema_version": 1, "gaps": _handoff_gaps(workspace, template)}),
    }
    visual = workspace.visual
    references = read_references(workspace)
    unknown = set(reference_ids) - references.keys()
    if unknown:
        raise VideoError(f"Unknown visual reference IDs: {', '.join(sorted(unknown))}.")
    catalog = []
    for ref_id, reference in sorted(references.items()):
        row = {"id": ref_id, "description": reference.description}
        if ref_id in reference_ids:
            path = contained_file(visual, reference.path)
            data, image_format, _, _ = read_image(path)
            relative = f"references/{len(catalog) + 1}-{ref_id}.{image_format}"
            files[relative] = data
            row["file"] = relative
        catalog.append(row)
    files["references.yaml"] = yaml_bytes({"schema_version": 1, "references": catalog})
    style = managed_path(visual, "style.md")
    if style.is_file():
        files["style.md"] = style.read_text(encoding="utf-8").encode("utf-8")

    revision = sha256()
    for name, data in sorted(files.items()):
        revision.update(name.encode("utf-8") + b"\0" + sha256(data).digest())
    directory = workspace.path("output", "video", "brief")
    destination = managed_path(directory, revision.hexdigest())
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory, prefix=".brief-") as temp:
        staged = Path(temp)
        for name, data in files.items():
            output = staged / name
            output.parent.mkdir(exist_ok=True)
            output.write_bytes(data)
        if not publish_directory(staged, destination):
            for name, data in files.items():
                existing = managed_path(destination, *Path(name).parts)
                if not existing.is_file() or existing.read_bytes() != data:
                    raise VideoError(f"Brief revision differs on disk: {existing}.")
    return destination
