"""Build a local video candidate using the storyboard and selected output profiles."""

import shutil
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from audiobook_engine.output import publish_directory
from audiobook_engine.release import _data_hash, _file_hash, _json_text, read_exported_release_manifest
from audiobook_engine.video.captions import excerpt_captions, format_excerpt_srt
from audiobook_engine.video.doctor import SUBTITLE_FONT
from audiobook_engine.video.images import read_image, read_index
from audiobook_engine.video.preview import FPS, Artwork, PreviewShot, RenderPlan, prepare_shots, render_video, write_thumbnail
from audiobook_engine.video.quality import check_movie
from audiobook_engine.video.storyboard import ResolvedStoryboard, resolve_storyboard
from audiobook_engine.video.workspace import VideoError, VideoWorkspace, managed_path

TARGETS = ("youtube", "spotify", "shorts")
RENDERER_VERSION = 1


def _render_plan(storyboard: ResolvedStoryboard, target: str, clip_id: str | None) -> RenderPlan:
    source = storyboard.timing.source
    if target == "youtube":
        if (storyboard.start_frame, storyboard.end_frame) != (0, source.total_frames):
            raise VideoError("YouTube requires a storyboard covering the entire audio release.")
        return RenderPlan(0, source.total_frames, "landscape", (1920, 1080), True)

    clips = [
        item for item in storyboard.clips
        if target in item.clip.targets and (clip_id is None or item.clip.id == clip_id)
    ]
    if not clips:
        detail = f"Clip {clip_id!r} is not configured for {target}." if clip_id else f"Add a clip targeting {target}."
        raise VideoError(detail)
    if len(clips) > 1:
        options = ", ".join(item.clip.id for item in clips)
        raise VideoError(f"Choose one {target} clip with --clip ({options}).")
    item = clips[0]
    burned_in = item.clip.captions == "burned_in"
    if target == "spotify":
        frames = item.end_frame - item.start_frame
        if not 15 * source.sample_rate <= frames <= 90 * source.sample_rate:
            raise VideoError(f"Spotify clip {item.clip.id!r} must be 15–90 seconds long.")
        if not burned_in:
            raise VideoError(f"Spotify clip {item.clip.id!r} requires burned-in captions.")
    return RenderPlan(item.start_frame, item.end_frame, "portrait", (1080, 1920), burned_in, item.clip.id)


@dataclass(frozen=True)
class BuildInputs:
    storyboard: ResolvedStoryboard
    plans: dict[str, RenderPlan]
    prepared: dict[RenderPlan, tuple[list[tuple[PreviewShot, Artwork]], list[str]]]
    identity: dict
    provenance: dict

    @property
    def id(self) -> str:
        return _data_hash(self.identity)


def read_build_inputs(workspace: VideoWorkspace, clips: dict[str, str | None]) -> BuildInputs:
    storyboard = resolve_storyboard(workspace)
    plans = {target: _render_plan(storyboard, target, clip) for target, clip in clips.items()}
    index = read_index(workspace)
    prepared = {
        plan: prepare_shots(workspace, storyboard, plan, allow_placeholders=False, index=index)
        for plan in dict.fromkeys(plans.values())
    }
    inputs = {}
    provenance = {}
    timing = storyboard.timing
    for target, plan in plans.items():
        shots, _ = prepared[plan]
        used = []
        for shot, artwork in shots:
            item = shot.item
            used.append({
                "id": item.shot.id, "image": artwork.image_id, "sha256": artwork.digest, "crop": artwork.crop,
                "video_frames": [shot.first, shot.last], "source_samples": [item.start_frame, item.end_frame],
                "start_crop": item.shot.start_crop, "end_crop": item.shot.end_crop, "motion": item.shot.motion,
                "reveal_sample": timing.frame(item.shot.reveal_at) if item.shot.reveal_at is not None else None,
            })
            version = index.images[artwork.image_id].versions[artwork.digest]
            provenance[artwork.image_id] = {
                **version.model_dump(exclude={"notes"}), "sha256": artwork.digest,
            }
        inputs[target] = {**asdict(plan), "size": list(plan.size), "shots": used}
        if plan.with_captions:
            captions = excerpt_captions(timing, plan.first, plan.last, storyboard.plan.protected_pauses)
            inputs[target]["captions_sha256"] = _data_hash({"captions": [asdict(caption) for caption in captions]})
        if target == "youtube":
            inputs[target]["thumbnail_shot"] = storyboard.plan.thumbnail_shot or shots[0][0].item.shot.id
    identity = {
        "episode": workspace.episode, "audio_build_id": timing.source.build_id,
        "renderer_version": RENDERER_VERSION, "fps": FPS, "font_sha256": _file_hash(SUBTITLE_FONT),
        "protected_pauses": [list(span) for span in timing.pause_ranges(storyboard.plan.protected_pauses)],
        "targets": inputs, "artwork_provenance": provenance,
        "publishing": storyboard.plan.publishing.model_dump(exclude_none=True) if storyboard.plan.publishing else None,
    }
    return BuildInputs(storyboard, plans, prepared, identity, provenance)


def _copy_verified(source: Path, destination: Path, digest: str) -> None:
    shutil.copyfile(source, destination)
    if _file_hash(destination) != digest:
        raise VideoError(f"{source.name} changed while preparing the render.")


def _snapshot(inputs: BuildInputs, directory: Path) -> BuildInputs:
    """Render from private copies of the files that were verified and identified."""
    directory.mkdir()
    timing = inputs.storyboard.timing
    source = timing.source
    manifest = read_exported_release_manifest(source.directory, inputs.storyboard.plan.episode, source.build_id)
    for name in ("master.wav", "subtitles.srt"):
        _copy_verified(source.directory / name, directory / name, manifest["files"][name])
    _copy_verified(SUBTITLE_FONT, directory / "font.ttf", inputs.identity["font_sha256"])

    prepared = {}
    for plan, (shots, warnings) in inputs.prepared.items():
        staged_shots = []
        for shot, artwork in shots:
            path = directory / artwork.path.name
            if not path.exists():
                _copy_verified(artwork.path, path, artwork.digest)
            staged_shots.append((shot, replace(artwork, path=path)))
        prepared[plan] = staged_shots, warnings
    storyboard = replace(inputs.storyboard, timing=replace(timing, source=replace(source, directory=directory)))
    return replace(inputs, storyboard=storyboard, prepared=prepared)


def _render_candidate(
    inputs: BuildInputs, staged: Path, font: Path, progress: Callable[[str], None],
    checkpoint: Callable[[], None] | None,
) -> dict:
    storyboard = inputs.storyboard
    timing = storyboard.timing
    reports = {}
    rendered = {}
    for target, plan in inputs.plans.items():
        progress(f"Rendering {target}")
        movie = staged / f"{target}.mp4"
        shots, warnings = inputs.prepared[plan]
        if plan not in rendered:
            report = render_video(storyboard, plan, shots, movie, warnings, font_path=font, checkpoint=checkpoint)
            rendered[plan] = movie, report
        else:
            previous, report = rendered[plan]
            shutil.copyfile(previous, movie)
        progress(f"Checking {target}")
        checks = check_movie(movie, plan, timing.source, report, font)
        reports[target] = {**report, "file": movie.name, "technical_checks": checks}
        if target == "youtube":
            thumbnail_id = inputs.identity["targets"][target]["thumbnail_shot"]
            shot, artwork = next(pair for pair in shots if pair[0].item.shot.id == thumbnail_id)
            thumbnail = staged / "thumbnail.jpg"
            write_thumbnail(thumbnail, shot, artwork)
            _, kind, width, height = read_image(thumbnail, "landscape")
            if (kind, width, height) != ("jpg", 1280, 720):
                raise VideoError("YouTube thumbnail must be a 1280×720 JPEG.")
            captions = excerpt_captions(timing, plan.first, plan.last, storyboard.plan.protected_pauses)
            srt = staged / "subtitles.srt"
            if srt.read_text(encoding="utf-8") != format_excerpt_srt(captions, timing.source.sample_rate):
                raise VideoError("YouTube subtitles differ from the planned text or timing.")
            reports[target].update(subtitles=srt.name, thumbnail=thumbnail.name, thumbnail_shot=thumbnail_id)
    return reports


def build_video(
    workspace: VideoWorkspace, targets: tuple[str, ...], clip_id: str | None = None,
    *, progress: Callable[[str], None] = lambda _: None, checkpoint: Callable[[], None] | None = None,
) -> Path:
    from audiobook_engine.video.package import read_candidate, verify_candidate_files, write_manifest

    if not targets or set(targets) - set(TARGETS) or len(set(targets)) != len(targets):
        raise VideoError(f"Choose distinct targets from {', '.join(TARGETS)}.")
    if clip_id is not None and targets == ("youtube",):
        raise VideoError("Use --clip with a vertical target.")
    inputs = read_build_inputs(workspace, {target: clip_id for target in TARGETS if target in targets})
    pinned_clips = {target: plan.clip_id for target, plan in inputs.plans.items()}
    directory = workspace.path("output", "video", "build")
    directory.mkdir(parents=True, exist_ok=True)
    destination = managed_path(directory, inputs.id)
    if destination.exists():
        read_candidate(workspace, inputs.id)
        return destination
    with TemporaryDirectory(prefix="audiobook-video-") as temp:
        rendered = Path(temp) / "candidate"
        rendered.mkdir()
        snapshot_dir = Path(temp) / "inputs"
        snapshot = _snapshot(inputs, snapshot_dir)
        reports = _render_candidate(snapshot, rendered, snapshot_dir / "font.ttf", progress, checkpoint)
        report = {
            "video_id": inputs.id, "episode": workspace.episode, "title": inputs.storyboard.timing.source.title,
            "audio_build_id": inputs.identity["audio_build_id"], "targets": reports,
        }
        (rendered / "report.json").write_text(_json_text(report), encoding="utf-8")
        manifest = write_manifest(rendered, inputs)
        with TemporaryDirectory(dir=directory, prefix=".build-") as staging:
            staged = Path(staging) / "candidate"
            shutil.copytree(rendered, staged)
            verify_candidate_files(staged, manifest)
            if _file_hash(staged / "manifest.json") != _file_hash(rendered / "manifest.json"):
                raise VideoError("Candidate manifest checksum mismatch during staging.")
            if read_build_inputs(workspace, pinned_clips).id != inputs.id:
                raise VideoError("Video inputs changed during rendering. Build the candidate again.")
            progress("Saving candidate")
            if not publish_directory(staged, destination):
                read_candidate(workspace, inputs.id)
    return destination
