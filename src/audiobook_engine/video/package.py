"""Verify, approve and export local video packages."""

import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from audiobook_engine.output import publish_directory
from audiobook_engine.release import _data_hash, _file_hash, _json_text, _read_json
from audiobook_engine.video.build import TARGETS, BuildInputs, read_build_inputs
from audiobook_engine.video.workspace import VideoError, VideoWorkspace, managed_path

VIDEO_ID = re.compile(r"[a-f0-9]{64}")


def _paths(targets: dict) -> tuple[set[str], set[str]]:
    media = {f"{target}.mp4" for target in targets}
    if "youtube" in targets:
        media.update(("thumbnail.jpg", "subtitles.srt"))
    review = {"report.json", "publishing.md", *(f"{target}-shots.jpg" for target in targets)}
    return media, review


def _rights_issues(provenance: dict) -> list[str]:
    return [
        image for image, version in sorted(provenance.items())
        if version["rights_scope"] != "release" or not version["rights"] or not version["source"]
        or version["review_required"]
    ]


def write_manifest(staged: Path, inputs: BuildInputs) -> dict:
    targets = inputs.identity["targets"]
    media, review = _paths(targets)
    title = inputs.storyboard.timing.source.title
    publishing = inputs.storyboard.plan.publishing
    lines = [f"# {title}", "", "## Proposed metadata", ""]
    if "youtube" in targets:
        lines.append(f"- Full episode title: {publishing.title if publishing else title}")
    if {"spotify", "shorts"} & targets.keys():
        lines.append(f"- Clip and Short title: {publishing.clip_title if publishing else f'{title} | excerpt'}")
    description = publishing.description if publishing else f"Listen to an illustrated audio story, {title}."
    lines.append(f"- Description: {description}")
    if publishing and publishing.audience:
        lines.append(f"- Audience: {publishing.audience}")
    if publishing and publishing.ai_disclosure:
        lines.append(f"- AI disclosure: {publishing.ai_disclosure}")
    lines.extend(["",
        "## Before publishing\n\n"
        "- Review the full episode and the vertical captions on a phone.\n"
        "- Verify the platform's audience settings and any required AI disclosures.\n"
        "- Confirm artwork rights for the intended platforms.\n"
        "- Upload only the platform's media, subtitles and thumbnail.\n",
    ])
    (staged / "publishing.md").write_text("\n".join(lines), encoding="utf-8")
    manifest = {
        "schema_version": 1, "video_id": inputs.id, "episode": inputs.identity["episode"],
        "inputs": inputs.identity, "rights_issues": _rights_issues(inputs.provenance),
        "files": {name: _file_hash(staged / name) for name in sorted(media | review)},
    }
    (staged / "manifest.json").write_text(_json_text(manifest), encoding="utf-8")
    return manifest


@dataclass(frozen=True)
class Candidate:
    path: Path
    manifest: dict
    manifest_sha256: str

    @property
    def targets(self) -> dict:
        return self.manifest["inputs"]["targets"]


def read_candidate(workspace: VideoWorkspace, video_id: str) -> Candidate:
    if VIDEO_ID.fullmatch(video_id) is None:
        raise VideoError("Use the full video build ID.")
    directory = workspace.path("output", "video", "build", video_id)
    path = managed_path(directory, "manifest.json")
    manifest = _read_json(path, f"Video candidate {video_id} is missing or predates the package workflow. Run video build.")
    checksum = _file_hash(path)
    identity = manifest.get("inputs")
    targets = identity.get("targets") if isinstance(identity, dict) else None
    if (
        manifest.get("schema_version") != 1 or manifest.get("video_id") != video_id
        or manifest.get("episode") != workspace.episode or not isinstance(targets, dict) or not targets
        or set(targets) - set(TARGETS)
        or any(not isinstance(plan, dict) or "clip_id" not in plan or (
            plan["clip_id"] is not None if target == "youtube" else not isinstance(plan["clip_id"], str)
        ) for target, plan in targets.items())
    ):
        raise VideoError("Invalid candidate manifest or wrong episode.")
    try:
        identity_id = _data_hash(identity)
    except ValueError as exc:
        raise VideoError("Invalid candidate input manifest.") from exc
    if identity_id != video_id:
        raise VideoError("The candidate input manifest checksum has changed.")

    current = read_build_inputs(workspace, {target: plan["clip_id"] for target, plan in targets.items()})
    if current.id != video_id:
        raise VideoError("Video candidate is stale. Render and review a new build.")
    if manifest.get("rights_issues") != _rights_issues(current.provenance):
        raise VideoError("The candidate rights report has changed.")
    verify_candidate_files(directory, manifest)
    if _file_hash(path) != checksum:
        raise VideoError("Candidate manifest changed during verification.")
    return Candidate(directory, manifest, checksum)


def verify_candidate_files(directory: Path, manifest: dict) -> None:
    media, review = _paths(manifest["inputs"]["targets"])
    files = manifest.get("files")
    if not isinstance(files, dict) or files.keys() != media | review:
        raise VideoError("Candidate manifest has an incomplete file list.")
    for name, digest in files.items():
        _check_file(managed_path(directory, name), digest)


def _check_file(path: Path, digest: str) -> None:
    if not path.is_file() or _file_hash(path) != digest:
        raise VideoError(f"{path.name}: missing file or checksum mismatch.")


def _require_rights(candidate: Candidate) -> None:
    issues = candidate.manifest["rights_issues"]
    if issues:
        raise VideoError(
            "Release requires reviewed artwork with its source and release rights recorded: " + ", ".join(issues) + "."
        )


def _approval_path(workspace: VideoWorkspace, video_id: str) -> Path:
    return workspace.path("output", "video", "approvals", video_id, "approval.json")


def _read_approval(path: Path, candidate: Candidate) -> dict:
    approval = _read_json(path, "This video candidate has no recorded approval.")
    if (
        approval.get("schema_version") != 1
        or approval.get("episode") != candidate.manifest["episode"]
        or approval.get("video_id") != candidate.manifest["video_id"]
        or approval.get("candidate_manifest_sha256") != candidate.manifest_sha256
        or approval.get("files") != candidate.manifest["files"]
        or not isinstance(approval.get("reviewer"), str) or not approval["reviewer"].strip()
        or not isinstance(approval.get("approved_at"), str) or not approval["approved_at"].strip()
    ):
        raise VideoError("The approval does not match this candidate and its files.")
    return approval


def approve_video(workspace: VideoWorkspace, video_id: str, reviewer: str) -> Path:
    reviewer = reviewer.strip()
    if not reviewer:
        raise VideoError("Provide the name of the reviewer who watched the candidate.")
    candidate = read_candidate(workspace, video_id)
    _require_rights(candidate)
    path = _approval_path(workspace, video_id)
    approval = {
        "schema_version": 1, "episode": workspace.episode, "video_id": video_id, "reviewer": reviewer,
        "approved_at": datetime.now(timezone.utc).isoformat(),
        "candidate_manifest_sha256": candidate.manifest_sha256, "files": candidate.manifest["files"],
    }
    directory = path.parent.parent
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory, prefix=".approve-") as temp:
        staged = Path(temp)
        (staged / path.name).write_text(_json_text(approval), encoding="utf-8")
        current = read_candidate(workspace, video_id)
        if current.manifest_sha256 != candidate.manifest_sha256:
            raise VideoError("The candidate changed during approval.")
        if not publish_directory(staged, path.parent):
            previous = _read_approval(path, candidate)
            if previous["reviewer"] != reviewer:
                raise VideoError(f"This candidate was already approved by {previous['reviewer']}.")
    return path


def release_video(workspace: VideoWorkspace, video_id: str) -> Path:
    candidate = read_candidate(workspace, video_id)
    _require_rights(candidate)
    approval_path = _approval_path(workspace, video_id)
    approval = _read_approval(approval_path, candidate)
    directory = workspace.path("output", "video", "release")
    directory.mkdir(parents=True, exist_ok=True)
    destination = managed_path(directory, video_id)
    media, review = _paths(candidate.targets)

    def verify_package(package: Path) -> None:
        for folder, names in (("media", media), ("review", review)):
            for name in names:
                _check_file(managed_path(package, folder, name), candidate.manifest["files"][name])
        _check_file(managed_path(package, "review", "manifest.json"), candidate.manifest_sha256)
        if _read_approval(managed_path(package, "review", "approval.json"), candidate) != approval:
            raise VideoError("Exported approval differs from the recorded approval.")

    if destination.exists():
        verify_package(destination)
        return destination
    with TemporaryDirectory(dir=directory, prefix=".release-") as temp:
        staged = Path(temp)
        for folder, names in (("media", media), ("review", review | {"manifest.json"})):
            (staged / folder).mkdir()
            for name in names:
                shutil.copyfile(managed_path(candidate.path, name), staged / folder / name)
        (staged / "review" / "approval.json").write_text(_json_text(approval), encoding="utf-8")
        verify_package(staged)
        current = read_candidate(workspace, video_id)
        if current.manifest_sha256 != candidate.manifest_sha256 or _read_approval(approval_path, current) != approval:
            raise VideoError("The candidate or approval changed during export.")
        if not publish_directory(staged, destination):
            verify_package(destination)
    return destination


def candidate_status(workspace: VideoWorkspace, video_id: str) -> dict:
    candidate = read_candidate(workspace, video_id)
    approval = _approval_path(workspace, video_id)
    return {
        "episode": workspace.episode, "video_id": video_id,
        "rights_issues": candidate.manifest["rights_issues"],
        "approval": _read_approval(approval, candidate) if approval.exists() else None,
    }
