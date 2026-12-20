"""Prepare, approve and publish a verified local release."""

import json
import platform
import re
import shutil
import subprocess
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import file_digest, sha256
from importlib.metadata import version
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory, mkdtemp

import soundfile as sf

from audiobook_engine.build import BuildError, BuildResult, schedule_build, stage_build
from audiobook_engine.compiler import Compilation, compile_episode
from audiobook_engine.mixer import Clip, PreviewError
from audiobook_engine.output import publish_directory
from audiobook_engine.project import ProjectError, find_project_manifest
from audiobook_engine.release_report import review_silence, write_html_report, write_subtitles
from audiobook_engine.script_input import ScriptError
from audiobook_engine.take_library import TakeError, TakeLibrary

_RELEASE_ERRORS = (BuildError, ProjectError, ScriptError, TakeError, PreviewError, OSError)
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_ESSENTIAL_FILES = {
    "master.wav", "distribution.mp3", "preview.mp3", "pre-master.wav", "transcript.txt",
    "subtitles.srt", "timeline.json", "qc-report.json", "qc-report.html",
}
_PLAN_DIAGNOSTICS = {"missing_takes", "take_errors", "take_warnings"}
_TAKE_DIAGNOSTICS = {"take_status", "take_issue", "override_path"}
_PLAYBACK_DEVICES = ["headphones", "small speaker"]
_EXPORT_METADATA = {"build_id", "listening_approval", "usage"}


@dataclass(frozen=True)
class ReleaseInputs:
    events: dict[str, dict]
    timeline: dict
    clips: list[Clip]
    revision: dict
    cover: Path | None


def _file_hash(path: Path) -> str:
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def _data_hash(data: dict) -> str:
    values = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(values.encode("utf-8")).hexdigest()


def _json_text(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def _read_json(path: Path, missing: str) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise BuildError(missing) from exc
    except (ValueError, RecursionError) as exc:
        raise BuildError(f"Invalid release data at {path}.") from exc
    if not isinstance(data, dict):
        raise BuildError(f"Invalid release data at {path}.")
    return data


def _save_report(directory: Path, report: dict) -> None:
    (directory / "qc-report.json").write_text(_json_text(report), encoding="utf-8")
    write_html_report(directory / "qc-report.html", report)


@contextmanager
def _release_operation(episode: str, project: str | Path | None, operation: str):
    report = {"schema_version": 1, "episode": episode}
    compilation = None
    try:
        compilation = compile_episode(episode, project)
        yield compilation, report
    except _RELEASE_ERRORS as exc:
        try:
            output = (
                compilation.output_dir if compilation
                else find_project_manifest(project).parent / ".audiobook"
            )
            failures = output / "release-failures"
            failures.mkdir(parents=True, exist_ok=True)
            directory = Path(mkdtemp(dir=failures, prefix=f"{operation}-"))
            _save_report(directory, {**report, "error": str(exc)})
            exc.add_note(f"Release diagnostics: {directory / 'qc-report.html'}")
        except (ProjectError, OSError) as diagnostic_error:
            exc.add_note(f"Could not save release diagnostics: {diagnostic_error}")
        raise


def release_inputs(
    compilation: Compilation, scheduled: tuple[dict, list[Clip]] | None = None,
) -> ReleaseInputs:
    plan = compilation.plan
    settings = plan.get("release", {})
    if settings.get("synthetic"):
        raise BuildError("This project is marked synthetic and cannot enter the release workflow.")
    provider = (plan.get("synthesis") or {}).get("provider")
    planned = {
        event["id"]: event for scene in plan["scenes"] for event in scene["events"]
    }
    for event in planned.values():
        if event.get("take", {}).get("origin") == "synthesis" and provider == "fake":
            raise BuildError(f"{event['id']}: offline fake-provider takes cannot be released.")

    timeline, clips = scheduled if scheduled is not None else schedule_build(compilation)
    records = settings.get("media", {})
    used = {}
    errors = []

    def record(digest: str, path: str, role: str, cue: str | None = None) -> None:
        provenance = records.get(digest)
        location = f"{cue} ({path})" if cue else path
        if provenance is None:
            errors.append(f"{location}: missing release provenance for SHA-256 {digest}.")
        elif provenance["synthetic"]:
            errors.append(f"{location}: synthetic media cannot be released.")
        else:
            uses = used.setdefault(digest, {**provenance, "uses": []})["uses"]
            uses.append({"path": path, "role": role, "cue": cue})

    for cue in timeline["events"]:
        if "media_sha256" in cue:
            record(cue["media_sha256"], cue["media_path"], timeline["tracks"][cue["track"]], cue["id"])
        if room := cue.get("room"):
            record(room["impulse_response_sha256"], room["impulse_response_path"], "impulse_response", cue["id"])
        if "take" in cue:
            # Individual take lock timestamps are independent of listening approval.
            cue["take"] = {key: value for key, value in cue["take"].items() if key != "approved_at"}
    cover = None
    cover_info = None
    if cover_path := settings.get("cover"):
        cover = (compilation.project_root / Path(cover_path).expanduser()).resolve()
        digest = _file_hash(cover)
        record(digest, cover_path, "artwork")
        cover_info = {"file": f"cover{cover.suffix.lower()}", "sha256": digest}
    if errors:
        raise BuildError("\n".join(errors))

    takes = {
        cue["id"]: cue["take"] for cue in timeline["events"] if "take" in cue
    }
    bound_plan = {key: value for key, value in plan.items() if key not in _PLAN_DIAGNOSTICS}
    bound_plan["scenes"] = [
        {
            **scene,
            "events": [
                {
                    key: takes[event["id"]] if key == "take" else value
                    for key, value in event.items() if key not in _TAKE_DIAGNOSTICS
                }
                for event in scene["events"]
            ],
        }
        for scene in plan["scenes"]
    ]
    revision = {
        "input_hashes": plan["input_hashes"],
        "plan_sha256": _data_hash(bound_plan),
        "reading_copy_sha256": plan["reading_copy_sha256"],
        "timeline_sha256": _data_hash(timeline),
        "selected_takes": takes,
        "media": used,
        "cover": cover_info,
    }
    return ReleaseInputs(planned, timeline, clips, revision, cover)


def _toolchain(executable: str) -> dict:
    try:
        result = subprocess.run(
            [executable, "-version"], check=True, capture_output=True, text=True, timeout=10,
        )
    except subprocess.SubprocessError as exc:
        raise BuildError(f"Could not identify the FFmpeg version: {exc}") from exc
    return {
        "engine_version": version("audiobook-engine"),
        "engine_source_sha256": _data_hash({
            path.name: _file_hash(path) for path in Path(__file__).parent.glob("*.py")
        }),
        "python": platform.python_version(),
        "platform": f"{platform.system()} {platform.machine()}",
        "dependencies": {
            name: version(name)
            for name in ("markdown-it-py", "numpy", "pydantic", "PyYAML", "scipy", "soundfile", "typer")
        },
        "libsndfile": sf.__libsndfile_version__,
        "ffmpeg": result.stdout.partition("\n")[0],
        "ffmpeg_sha256": _file_hash(Path(executable)),
    }


def read_candidate(directory: Path, build_id: str) -> dict:
    if not _HASH.fullmatch(build_id):
        raise BuildError("Use the full release build ID printed by build --release.")
    data = _read_json(
        directory / "manifest.json", f"Release candidate {build_id} is missing. Run build --release.",
    )
    _verify_candidate_manifest(data, build_id)
    return data


def _verify_candidate_manifest(data: dict, build_id: str) -> None:
    files = data.get("files")
    try:
        digest = _data_hash(data)
    except (ValueError, RecursionError) as exc:
        raise BuildError(f"Release candidate {build_id} has an invalid manifest.") from exc
    if (
        digest != build_id or not isinstance(files, dict) or not _ESSENTIAL_FILES <= files.keys()
        or any(Path(name).name != name or name in (".", "..") for name in files)
    ):
        raise BuildError(f"Release candidate {build_id} has an invalid manifest.")


def _listening_approval_build_id(approval: dict) -> str:
    build_id = approval.get("build_id")
    reviewer = approval.get("reviewer")
    if (
        approval.get("schema_version") != 1 or not isinstance(build_id, str)
        or not isinstance(reviewer, str) or not reviewer.strip()
        or not isinstance(approval.get("approved_at"), str) or not approval["approved_at"].strip()
        or approval.get("listened_on") != _PLAYBACK_DEVICES
    ):
        raise BuildError("Invalid listening approval. Approve a current release candidate.")
    return build_id


def read_exported_release_manifest(directory: Path, episode: str, build_id: str) -> dict:
    """Verify a published manifest using its original, content-addressed candidate fields."""
    if not _HASH.fullmatch(build_id):
        raise BuildError("Use the full audio build ID.")
    data = _read_json(directory / "manifest.json", f"Exported audio release {build_id} is missing.")
    if data.get("schema_version") != 1 or data.get("episode") != episode or data.get("build_id") != build_id:
        raise BuildError(f"Exported audio release {build_id} has an invalid schema, episode or build ID.")
    approval = data.get("listening_approval")
    if not isinstance(approval, dict) or _listening_approval_build_id(approval) != build_id:
        raise BuildError(f"Invalid listening approval for exported audio release {build_id}.")
    _verify_candidate_manifest({key: value for key, value in data.items() if key not in _EXPORT_METADATA}, build_id)
    return data


def verify_release_files(directory: Path, files: dict) -> None:
    for name, digest in files.items():
        path = directory / name
        if not path.is_file() or _file_hash(path) != digest:
            raise BuildError(f"Release artifact {path} is missing or has changed.")


def stage_release_candidate(
    compilation: Compilation, inputs: ReleaseInputs, staged: Path, report: dict, *,
    progress: Callable[[str], None] = lambda _: None, checkpoint: Callable[[], None] | None = None,
) -> str:
    """Write a verified release candidate to a staging directory and return its build ID."""
    executable = shutil.which("ffmpeg")
    if executable is None:
        raise BuildError("ffmpeg was not found on PATH. Install FFmpeg to build a release candidate.")
    tools = _toolchain(executable)
    stage_build(
        executable, compilation, inputs.timeline, inputs.clips, staged, report,
        release=True, progress=progress, checkpoint=checkpoint,
    )
    progress("Reviewing technical QC")
    review_silence(report, inputs.events, inputs.timeline)
    if report["qc_errors"]:
        raise BuildError("\n".join(report["qc_errors"]))
    _save_report(staged, report)
    (staged / "transcript.txt").write_text(compilation.reading_copy, encoding="utf-8")
    write_subtitles(staged / "subtitles.srt", inputs.events, inputs.timeline)
    if inputs.cover:
        cover = inputs.revision["cover"]
        shutil.copyfile(inputs.cover, staged / cover["file"])
        verify_release_files(staged, {cover["file"]: cover["sha256"]})
    manifest = {
        "schema_version": 1,
        "episode": compilation.plan["episode"],
        "title": compilation.plan["title"],
        "revision": inputs.revision,
        "toolchain": tools,
        "qc": report,
        "files": {path.name: _file_hash(path) for path in sorted(staged.iterdir())},
    }
    build_id = _data_hash(manifest)
    (staged / "manifest.json").write_text(_json_text(manifest), encoding="utf-8")
    return build_id


def build_release_candidate(episode: str, project: str | Path | None = None) -> BuildResult:
    """Render a reviewable candidate and give its exact files a stable build ID."""
    with _release_operation(episode, project, "build") as (compilation, report):
        inputs = release_inputs(compilation)
        review = compilation.output_dir / "review"
        review.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=review, prefix=".build-") as directory:
            staged = Path(directory)
            build_id = stage_release_candidate(compilation, inputs, staged, report)
            destination = review / build_id
            if not publish_directory(staged, destination):
                verify_release_files(destination, read_candidate(destination, build_id)["files"])
        return BuildResult((destination,), (*compilation.plan["take_warnings"], *report["warnings"]))


def approval_path(compilation: Compilation) -> Path:
    return compilation.project_root / ".audiobook" / "release-approvals" / f'{compilation.plan["episode"]}.json'


def approve_mix(
    episode: str, build_id: str, reviewer: str, project: str | Path | None = None, *, notes: str | None = None,
) -> Path:
    """Record the listening decision for a technically valid and current candidate."""
    return approve_compilation(compile_episode(episode, project), build_id, reviewer, notes=notes)


def approve_compilation(
    compilation: Compilation, build_id: str, reviewer: str, *, notes: str | None = None,
) -> Path:
    if not reviewer.strip():
        raise BuildError("Provide the listening reviewer's name.")
    directory = compilation.output_dir / "review" / build_id
    candidate = read_candidate(directory, build_id)
    verify_release_files(directory, candidate["files"])
    if release_inputs(compilation).revision != candidate["revision"]:
        raise BuildError("This release candidate is stale. Build and review the current revision.")
    approval = {
        "schema_version": 1,
        "build_id": build_id,
        "reviewer": reviewer.strip(),
        "approved_at": datetime.now(timezone.utc).isoformat(),
        "listened_on": _PLAYBACK_DEVICES,
        "notes": notes,
    }
    path = approval_path(compilation)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".approval-", delete=False) as file:
        staged = Path(file.name)
        try:
            file.write(_json_text(approval).encode("utf-8"))
            file.close()
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)
    return path


def release_episode(episode: str, project: str | Path | None = None) -> Path:
    """Publish the current approved candidate without making any provider requests."""
    with _release_operation(episode, project, "publish") as (compilation, report):
        return publish_release(compilation, report)


def publish_release(compilation: Compilation, report: dict, *, expected_build_id: str | None = None) -> Path:
    """Publish the approved revision of an already compiled production."""
    inputs = release_inputs(compilation)
    approval = _read_json(approval_path(compilation), "No listening approval. Run approve --mix after review.")
    build_id = _listening_approval_build_id(approval)
    if expected_build_id is not None and build_id != expected_build_id:
        raise BuildError("Approve this release candidate before exporting it.")
    directory = compilation.output_dir / "review" / build_id
    candidate = read_candidate(directory, build_id)
    report.update(candidate["qc"])
    if inputs.revision != candidate["revision"]:
        raise BuildError("Listening approval is stale. Build and review the current revision.")
    output = compilation.output_dir
    destination = output / build_id
    with TemporaryDirectory(dir=output, prefix=".release-") as temporary:
        staged = Path(temporary)
        for name in candidate["files"]:
            shutil.copyfile(directory / name, staged / name)
        verify_release_files(staged, candidate["files"])
        with TakeLibrary.open(compilation.project_root) as library:
            usage = asdict(library.spend.totals(compilation.plan["episode"]))
        manifest = {**candidate, "build_id": build_id, "listening_approval": approval, "usage": usage}
        (staged / "manifest.json").write_text(_json_text(manifest), encoding="utf-8")
        if not publish_directory(staged, destination):
            existing = _read_json(destination / "manifest.json", "The release destination is occupied.")
            if existing.get("build_id") != build_id or any(
                existing.get(key) != value for key, value in candidate.items()
            ):
                raise BuildError(f"The release destination {destination} is occupied.")
            verify_release_files(destination, candidate["files"])
    return destination
