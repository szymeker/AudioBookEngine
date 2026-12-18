"""Map a selected passage of approved Markdown to an editable production scene."""

import re
import unicodedata
from dataclasses import dataclass, field
from fractions import Fraction
from uuid import uuid4

from markdown_it import MarkdownIt

from audiobook_engine.script import Character, Direction, Scene, SourceSpan
from audiobook_engine.script_input import InputFile, ScriptError

_MARKDOWN = MarkdownIt("commonmark")
_SPEAKER = re.compile(r"(?P<bold>\*\*|__)(?P<label>.+?)(?P=bold)(?P<separator>\s*[:—–]|\s+-)?")
_DIRECTION = re.compile(
    r"\\.|[ \t]*(?:(?P<em>\*{1,2}|_{1,2}))?\[(?P<direction>(?:\\.|[^\\\[\]])+)\]"
    r"(?(em)(?P=em))(?![\[(])(?P<space>[ \t]*)"
)
_PAUSE = re.compile(r"(?:pauza|pause)\s*:?\s*([0-9]+(?:[.,][0-9]+)?)\s*(ms|s)", re.I)
_EFFECT = re.compile(r"sfx\s*:\s*([A-Za-z0-9][A-Za-z0-9_-]*)(?:\s+(sequential|overlay))?", re.I)
_CUE = re.compile(r"(?i)^(?:pauza|pause|sfx)\b")
_NOTE_HEADING = re.compile(
    r"(?i)^(?:obsada|cast|notatki|uwagi|produkcja|notes|production notes)(?:\b|$)"
)


def _plain(markdown: str) -> str:
    parts = []
    for token in _MARKDOWN.parseInline(markdown)[0].children or []:
        if token.type in {"text", "code_inline", "image"}:
            parts.append(token.content)
        elif token.type in {"softbreak", "hardbreak"}:
            parts.append("\n")
        elif token.type == "html_inline" and not token.content.startswith("<!--"):
            parts.append(token.content)
    return "".join(parts).strip()


def _speaker_label(text: str) -> tuple[str | None, str]:
    match = _SPEAKER.match(text)
    if match:
        label = _plain(match["label"])
        if match["separator"] or label.endswith(":"):
            return label.removesuffix(":").strip(), text[match.end():].lstrip()
    return None, text


def _split_directions(text: str) -> tuple[str, list[str]]:
    directions = []

    def remove(match: re.Match[str]) -> str:
        if match["direction"] is None:  # Literal Markdown escape.
            return match[0]
        directions.append(_plain(match["direction"]))
        return match["space"]

    return _DIRECTION.sub(remove, text).strip(), directions


def _cue_fields(direction: str) -> dict | None:
    if match := _PAUSE.fullmatch(direction):
        amount = Fraction(match[1].replace(",", "."))
        milliseconds = amount * 1000 if match[2].lower() == "s" else amount
        if milliseconds <= 0 or milliseconds.denominator != 1:
            raise ValueError("pause must be a positive whole number of milliseconds")
        return {"type": "pause", "duration_ms": int(milliseconds)}
    if match := _EFFECT.fullmatch(direction):
        return {"type": "sfx", "asset": match[1], "mode": (match[2] or "sequential").lower()}
    if _CUE.match(direction):
        raise ValueError("use [pauza 0,5 s], [pauza 500 ms] or [SFX: asset_id overlay]")
    return None


def _name_key(name: str) -> str:
    return unicodedata.normalize("NFC", name.strip()).casefold()


@dataclass
class _Speech:
    speaker: str
    line: int
    end_line: int
    text: list[str] = field(default_factory=list)


@dataclass
class _Mapping:
    source: InputFile
    names: dict[str, set[str]]
    events: list[dict] = field(default_factory=list)
    directions: list[Direction] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def report(self, line: int, message: str) -> None:
        self.errors.append(f"{self.source.path}:{line}:1: {message}")

    def add_event(self, origin: SourceSpan, **fields: object) -> None:
        self.events.append({"id": f"e{uuid4().hex}", "origin": origin.model_dump(), **fields})

    def finish_speech(self, speech: _Speech | None) -> None:
        if speech is None:
            return
        characters = self.names.get(_name_key(speech.speaker), set())
        text = _plain("\n".join(speech.text))
        if len(characters) != 1:
            reason = "unknown" if not characters else "ambiguous"
            self.report(speech.line, f"{reason} speaker {speech.speaker!r}")
        elif not text:
            self.report(speech.line, f"speaker {speech.speaker!r} has no spoken text")
        else:
            self.add_event(
                SourceSpan(line=speech.line, end_line=speech.end_line),
                type="dialogue",
                character=next(iter(characters)),
                emotion="neutral",
                text=text,
            )

    def paragraph(self, lines: list[str], first: int) -> None:
        speech = None
        for line, raw in enumerate(lines, start=first):
            label, body = _speaker_label(raw.strip())
            text, directions = _split_directions(body)
            if label is not None:
                self.finish_speech(speech)
                speech = _Speech(label, line, line)

            for direction in directions:
                try:
                    cue = _cue_fields(direction)
                    if cue is not None:
                        if label is not None or text or len(directions) != 1:
                            raise ValueError("place each timed cue on its own line")
                        self.finish_speech(speech)
                        speech = None
                        self.add_event(SourceSpan(line=line, end_line=line), **cue)
                    elif direction:
                        self.directions.append(Direction(line=line, end_line=line, text=direction))
                except ValueError as exc:
                    self.report(line, str(exc))

            if text:
                if speech is None:
                    self.report(line, "unassigned text or verse. Add a bold speaker label or map it manually.")
                else:
                    speech.text.append(text)
                    speech.end_line = line
        self.finish_speech(speech)


def map_markdown(
    source: InputFile,
    cast: dict[str, Character],
    *,
    scene_id: str,
    environment: str,
    start_line: int = 1,
    end_line: int | None = None,
) -> Scene:
    """Map one excerpt. Each dialogue paragraph starts with an assigned speaker."""
    lines = source.lines()
    end = len(lines) if end_line is None else end_line
    if not 1 <= start_line <= end <= len(lines):
        raise ScriptError(f"{source.path}:{start_line}:1: invalid or empty source line range")

    names: dict[str, set[str]] = {}
    for character_id, character in cast.items():
        for label in (character_id, character.name):
            names.setdefault(_name_key(label), set()).add(character_id)

    mapping = _Mapping(source, names)
    excerpt = lines[start_line - 1:end]
    tokens = _MARKDOWN.parse("\n".join(excerpt))
    notes_level = None
    for index, token in enumerate(tokens):
        if token.level != 0 or token.map is None:
            continue
        start, stop = token.map
        line = start + start_line
        if token.type == "heading_open":
            level = int(token.tag[1:])
            if notes_level is None or level <= notes_level:
                heading = _plain(tokens[index + 1].content)
                notes_level = level if _NOTE_HEADING.match(heading) else None
        elif notes_level is not None or token.type in {"blockquote_open", "hr"}:
            continue
        elif token.type == "html_block" and re.fullmatch(r"\s*<!--.*?-->\s*", token.content, re.S):
            continue
        elif token.type == "paragraph_open":
            mapping.paragraph(excerpt[start:stop], line)
        else:
            mapping.report(line, "unassigned Markdown block. Map it manually.")

    if mapping.errors:
        raise ScriptError("\n".join(mapping.errors))
    if not mapping.events:
        raise ScriptError(f"{source.path}:{start_line}:1: no events found in the selected passage")
    return Scene.model_validate({
        "id": scene_id,
        "environment": environment,
        "events": mapping.events,
        "directions": mapping.directions,
    })
