"""Report the storyboard and artwork needed to resume work on an episode."""

from dataclasses import dataclass

from audiobook_engine.video.images import ImageIndex, ImageVersion, read_index, verify_image
from audiobook_engine.video.storyboard import Orientation, ResolvedStoryboard, resolve_storyboard
from audiobook_engine.video.workspace import VideoError, VideoWorkspace, read_references


@dataclass(frozen=True)
class Gap:
    code: str
    detail: str
    image: str | None = None
    shot: str | None = None
    clips: tuple[str, ...] = ()


@dataclass(frozen=True)
class ImageStatus:
    id: str
    selected: str | None
    versions: tuple[str, ...]
    shots: tuple[str, ...]


@dataclass(frozen=True)
class VideoStatus:
    episode: str
    audio_build_id: str
    sample_rate: int
    start_frame: int
    end_frame: int
    shots: list[dict]
    clips: list[dict]
    images: list[ImageStatus]
    gaps: list[Gap]
    warnings: list[str]


def _image_gaps(
    workspace: VideoWorkspace, index: ImageIndex, image_id: str, orientation: Orientation, known_references: set[str],
) -> tuple[ImageVersion | None, list[Gap]]:
    image = index.images.get(image_id)
    if image is None:
        return None, [Gap("missing_file", "Import an image for this ID.", image_id)]
    version = image.versions[image.selected]
    available = None
    gaps = []
    try:
        verify_image(workspace, image.selected, version)
    except FileNotFoundError as exc:
        gaps.append(Gap("missing_file", str(exc), image_id))
    except (OSError, VideoError) as exc:
        gaps.append(Gap("review_required", str(exc), image_id))
    else:
        if version.orientation == orientation:
            available = version
        else:
            gaps.append(Gap("review_required", f"Select a {orientation} version for the current storyboard.", image_id))
    missing_references = set(version.references) - known_references
    if not version.source:
        gaps.append(Gap("unknown_provenance", "Record the source of the selected image.", image_id))
    if not version.rights:
        gaps.append(Gap("missing_rights", "Record the rights decision for the selected image.", image_id))
    if version.review_required:
        gaps.append(Gap("review_required", "The selected image is marked for review.", image_id))
    if missing_references:
        gaps.append(Gap("review_required", f"Reference IDs removed: {', '.join(sorted(missing_references))}.", image_id))
    return available, gaps


def _valid_portrait_crop(crop: list[float] | None, version: ImageVersion | None) -> bool:
    if crop is None or version is None:
        return False
    _, _, width, height = crop
    ratio = (width * version.width) / (height * version.height)
    return abs(ratio / (9 / 16) - 1) <= 0.05


def video_status(workspace: VideoWorkspace, storyboard: ResolvedStoryboard | None = None) -> VideoStatus:
    storyboard = storyboard if storyboard is not None else resolve_storyboard(workspace)
    index = read_index(workspace)
    references = set(read_references(workspace))
    image_shots: dict[str, list[str]] = {}
    orientations = storyboard.image_orientations
    for item in storyboard.shots:
        shot = item.shot
        image_shots.setdefault(shot.image, []).append(shot.id)
        if shot.portrait_image:
            image_shots.setdefault(shot.portrait_image, []).append(shot.id)

    gaps = []
    if not storyboard.shots:
        gaps.append(Gap("missing_shots", "Add shots to video.yaml."))
    images = []
    available = {}
    for image_id, shot_ids in image_shots.items():
        entry = index.images.get(image_id)
        selected = entry.selected if entry else None
        versions = tuple(entry.versions) if entry else ()
        images.append(ImageStatus(image_id, selected, versions, tuple(shot_ids)))
        available[image_id], image_gaps = _image_gaps(workspace, index, image_id, orientations[image_id], references)
        gaps.extend(image_gaps)

    for item in storyboard.shots:
        shot = item.shot
        clips = tuple(clip.clip.id for clip in storyboard.clips if (
            clip.start_frame < item.end_frame and item.start_frame < clip.end_frame
        ))
        if not clips:
            continue
        portrait = shot.portrait_image
        if portrait is not None and available[portrait] is not None:
            continue
        if _valid_portrait_crop(shot.portrait_crop, available[shot.image]):
            continue
        gaps.append(Gap(
            "missing_portrait", "Provide a usable portrait image or a 9:16 crop of the selected landscape image.",
            portrait or shot.image, shot.id, clips,
        ))

    return VideoStatus(
        workspace.episode, storyboard.plan.audio_build_id, storyboard.timing.source.sample_rate,
        storyboard.start_frame, storyboard.end_frame,
        [
            {"id": item.shot.id, "image": item.shot.image, "portrait_image": item.shot.portrait_image,
             "start_frame": item.start_frame, "end_frame": item.end_frame}
            for item in storyboard.shots
        ],
        [
            {"id": item.clip.id, "targets": item.clip.targets, "start_frame": item.start_frame, "end_frame": item.end_frame}
            for item in storyboard.clips
        ],
        images, gaps, storyboard.warnings,
    )
