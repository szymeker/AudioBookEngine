"""Resolve, audition, select and approve performance takes."""

from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

from audiobook_engine.synthesis import FakeProvider, SynthesisRequest, canonical_json, fingerprint
from audiobook_engine.take_library import LineState, Take, TakeError, TakeLibrary

if TYPE_CHECKING:
    from audiobook_engine.compiler import Compilation


@dataclass(frozen=True)
class Line:
    episode: str
    language: str
    event: dict
    override_path: Path
    request: SynthesisRequest | None

    @property
    def id(self) -> str:
        return self.event["id"]

    @property
    def required_recording(self) -> bool:
        return self.event["type"] == "recording" or self.event["required_recording"]

    @property
    def recording_fingerprint(self) -> str:
        identity = {
            "language": self.language,
            "character": self.event["character"],
        }
        if self.event["type"] == "recording":
            identity["transcript"] = self.event["transcript"]
        else:
            identity.update(text=self.event["text"], emotion=self.event["resolved_emotion"].get("instruction"))
        return fingerprint(canonical_json(identity))

    @property
    def synthesis_fingerprint(self) -> str | None:
        if self.request and not self.required_recording:
            return self.request.fingerprint
        return None

    def compatible(self, take: Take) -> bool:
        if take.origin == "override":
            return (take.episode, take.line_id, take.fingerprint) == (
                self.episode, self.id, self.recording_fingerprint,
            )
        return take.fingerprint == self.synthesis_fingerprint

    def location(self, root: Path) -> str:
        source = self.event["source"]
        return f"{root / source['path']}:{source['line']}:{source['column']}: {self.id}"


@dataclass(frozen=True)
class Resolution:
    line: Line
    state: LineState
    status: str
    take: Take | None
    issue: str | None
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class Generation:
    takes: tuple[Take, ...]
    resolutions: tuple[Resolution, ...]


class TakeSession:
    def __init__(self, compilation: "Compilation", library: TakeLibrary) -> None:
        plan = compilation.plan
        self.library = library
        self.override_dir = compilation.output_dir.parent / "overrides"
        self.mode = plan["mode"]
        self.synthesis = plan.get("synthesis")
        self.lines: dict[str, Line] = {}
        for scene in plan["scenes"]:
            for event in scene["events"]:
                if event["type"] in ("dialogue", "recording"):
                    line_id = event["id"]
                    self.lines[line_id] = Line(
                        plan["episode"], plan["language"], event,
                        self.override_dir / f"{line_id}.wav",
                        SynthesisRequest.for_line(plan, event) if event["type"] == "dialogue" else None,
                    )

    @classmethod
    @contextmanager
    def open(cls, compilation: "Compilation"):
        with TakeLibrary.open(compilation.project_root) as library:
            yield cls(compilation, library)

    def line(self, line_id: str) -> Line:
        try:
            return self.lines[line_id]
        except KeyError as exc:
            raise TakeError(f"Unknown dialogue line {line_id!r}.") from exc

    def unmatched_overrides(self) -> tuple[str, ...]:
        if self.mode != "automatic" or not self.override_dir.is_dir():
            return ()
        expected = {f"{line_id}.wav" for line_id in self.lines}
        return tuple(
            f"unexpected override {path}; no dialogue line matches this file"
            for path in sorted(self.override_dir.iterdir())
            if path.suffix.lower() == ".wav" and path.name not in expected and path.is_file()
        )

    def resolve(self, line_id: str) -> Resolution:
        line = self.line(line_id)
        state = self.library.state(line.episode, line.id)
        warnings: list[str] = []
        try:
            take = self._resolve_take(line, state, warnings)
        except (TakeError, OSError) as exc:
            return Resolution(line, state, "blocked", None, str(exc), tuple(warnings))
        if take:
            return Resolution(line, state, "ready", take, None, tuple(warnings))
        if self.mode == "manual" or line.required_recording:
            status, issue = "missing_recording", f"missing local take {line.override_path}"
        elif line.request is None:
            status, issue = "unconfigured", "missing local take and synthesis provider settings or cast voice"
        else:
            status, issue = "needs_synthesis", "no compatible local take; run generate or add a recording"
        return Resolution(line, state, status, None, issue, tuple(warnings))

    def resolve_character(self, character: str | None = None) -> tuple[Resolution, ...]:
        line_ids = [line.id for line in self.lines.values() if character is None or line.event["character"] == character]
        if character is not None and not line_ids:
            raise TakeError(f"No dialogue for character {character!r} in this episode.")
        return tuple(self.resolve(line_id) for line_id in line_ids)

    def _resolve_take(self, line: Line, state: LineState, warnings: list[str]) -> Take | None:
        has_override = line.override_path.is_file()
        applicable = self.mode != "automatic" or line.required_recording
        if has_override and not applicable:
            warnings.append(f"unexpected override {line.override_path}; automatic mode skips this file")

        selected = self.library.get(state.selected_id) if state.selected_id is not None else None
        if state.approved_at:
            if selected is None or not line.compatible(selected):
                raise TakeError("stale approval after dialogue or voice settings changed; unlock the line to review it")
            if has_override and applicable and not state.prefer_selected:
                if selected.origin == "override":
                    if sha256(self._read_override(line)).hexdigest() != selected.sha256:
                        raise TakeError(
                            f"stale approval: override changed at {line.override_path}; unlock the line to review it"
                        )
                else:
                    warnings.append(f"override {line.override_path} is waiting for the approved take to be unlocked")
            self.library.verify(selected)
            return selected

        if state.prefer_selected and selected and line.compatible(selected):
            self.library.verify(selected)
            return selected
        if has_override and applicable:
            return self._snapshot_override(line, state, warnings)
        if selected:
            if line.compatible(selected):
                self.library.verify(selected)
                return selected
            warnings.append(f"selected take {selected.id} is stale after dialogue or voice settings changed")
        if line.synthesis_fingerprint:
            cached = self.library.cached(line.synthesis_fingerprint)
            if cached:
                self.library.verify(cached)
                return cached
        return None

    @staticmethod
    def _read_override(line: Line) -> bytes:
        try:
            return line.override_path.read_bytes()
        except OSError as exc:
            raise TakeError(f"could not read override {line.override_path}: {exc}") from exc

    def _snapshot_override(self, line: Line, state: LineState, warnings: list[str]) -> Take:
        audio = self._read_override(line)
        checksum = sha256(audio).hexdigest()
        take = self.library.override(line.episode, line.id, checksum)
        if take is None:
            try:
                take = self.library.store(line.episode, line.id, "override", line.recording_fingerprint, audio)
            except TakeError as exc:
                raise TakeError(f"{line.override_path}: {exc}") from exc
        else:
            self.library.verify(take)
        if state.override_id != take.id:
            self.library.observe_override(line.episode, line.id, take.id)
            if state.override_id is not None:
                warnings.append(f"override changed at {line.override_path}; snapshotted as take {take.id}")
        if not line.compatible(take):
            raise TakeError(f"recording at {line.override_path} is stale after dialogue changed; review and replace the WAV")
        return take

    def candidates(self, line_id: str) -> tuple[Take, ...]:
        line = self.line(line_id)
        state = self.library.state(line.episode, line.id)
        return self.library.candidates(line.episode, line.id, line.synthesis_fingerprint, state.selected_id)

    def select(self, line_id: str, take_id: int, *, prefer_selected: bool = False) -> Resolution:
        line = self.line(line_id)
        state = self.library.state(line.episode, line.id)
        if state.approved_at:
            raise TakeError(f"{line_id}: take {state.selected_id} is approved; unlock the line before selecting a take.")
        take = self.library.get(take_id)
        if take is None or not line.compatible(take):
            raise TakeError(f"{line_id}: take {take_id} is unavailable or incompatible with this dialogue.")
        self.library.verify(take)
        self.library.select(line.episode, line.id, take_id, prefer_selected=prefer_selected or take.label is not None)
        return self.resolve(line_id)

    def approve(self, *line_ids: str) -> tuple[Take, ...]:
        approvals = []
        for line_id in line_ids:
            result = self.resolve(line_id)
            if result.take is None:
                raise TakeError(f"{line_id}: {result.issue}")
            approvals.append((result.line, result.take, result.state))
        for line, take, state in approvals:
            if not state.approved_at:
                self.library.select(line.episode, line.id, take.id, approve=True, prefer_selected=state.prefer_selected)
        return tuple(take for _, take, _ in approvals)

    def unlock(self, line_id: str) -> None:
        line = self.line(line_id)
        self.library.unlock(line.episode, line.id)

    def _check_provider(self, provider: FakeProvider) -> None:
        if self.mode == "manual":
            raise TakeError("Manual mode uses local WAVs. Set hybrid or automatic mode to generate test takes.")
        if not self.synthesis or self.synthesis["provider"] != provider.name:
            raise TakeError(f"Set synthesis.provider to {provider.name!r} to use the offline test provider.")
        if self.synthesis["request_format"] != "wav":
            raise TakeError("The offline test provider requires synthesis.request_format: wav.")

    def _generate(self, line: Line, provider: FakeProvider) -> Take:
        request = line.request
        if request is None:
            raise TakeError(f"{line.id}: no voice is configured for synthesis.")
        return self.library.store(
            line.episode, line.id, "synthesis", request.fingerprint, provider.generate(request),
            request_json=request.payload,
        )

    def generate_missing(self, provider: FakeProvider, *, character: str | None = None) -> Generation:
        self._check_provider(provider)
        resolutions = self.resolve_character(character)
        errors = [
            f"{result.line.location(self.library.root)}: {result.issue}"
            for result in resolutions if result.status in ("blocked", "unconfigured")
        ]
        if errors:
            raise TakeError("\n".join(errors))
        generated = []
        for result in resolutions:
            if result.status == "needs_synthesis" and not self.library.cached(result.line.synthesis_fingerprint):
                generated.append(self._generate(result.line, provider))
        return Generation(tuple(generated), resolutions)

    def retake(self, line_id: str, variants: int, provider: FakeProvider) -> Generation:
        self._check_provider(provider)
        line = self.line(line_id)
        if line.required_recording:
            raise TakeError(f"{line_id}: this cue requires a local recording.")
        if variants < 1:
            raise TakeError("Request at least one variant.")
        result = self.resolve(line_id)
        if result.status == "blocked" or line.request is None:
            raise TakeError(f"{line_id}: {result.issue or 'no voice is configured for synthesis'}")
        return Generation(tuple(self._generate(line, provider) for _ in range(variants)), (result,))


def resolve_plan(compilation: "Compilation") -> None:
    plan = compilation.plan
    plan.update(missing_takes=[], take_warnings=[], take_errors=[])
    with TakeSession.open(compilation) as session:
        plan["take_warnings"].extend(session.unmatched_overrides())
        for line_id, line in session.lines.items():
            result = session.resolve(line_id)
            event = line.event
            event["take_status"] = result.status
            if result.take:
                event["take"] = result.take.media()
                if result.state.approved_at:
                    event["take"]["approved_at"] = result.state.approved_at
            else:
                event["take_issue"] = result.issue
                if result.status != "blocked":
                    plan["missing_takes"].append(line_id)
                if result.status in ("blocked", "unconfigured"):
                    plan["take_errors"].append(f"{line.location(compilation.project_root)}: {result.issue}")
            plan["take_warnings"].extend(
                f"{line.location(compilation.project_root)}: {warning}" for warning in result.warnings
            )
