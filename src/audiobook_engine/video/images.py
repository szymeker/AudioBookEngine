"""Validate local artwork and keep immutable files with an episode-scoped index."""

import fcntl
import os
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import file_digest, sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal

from pydantic import Field, ValidationError, model_validator

from audiobook_engine.script import FilePath, Identifier, NonBlank, SHA256, StrictModel, Version1
from audiobook_engine.video.storyboard import Orientation, resolve_storyboard
from audiobook_engine.video.workspace import (
    VideoError, VideoWorkspace, contained_file, managed_path, read_references, read_yaml, yaml_bytes,
)

MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
ImageFormat = Literal["png", "jpg"]


class ImageMetadata(StrictModel):
    source: NonBlank | None = None
    rights: NonBlank | None = None
    rights_scope: Literal["review", "release"] = "review"
    references: list[Identifier] = Field(default_factory=list)
    notes: NonBlank | None = None
    review_required: bool = False


class ImportEntry(ImageMetadata):
    id: Identifier
    file: FilePath
    orientation: Orientation


class ImportManifest(StrictModel):
    schema_version: Version1
    episode: Identifier
    images: list[object]


class ImageVersion(ImageMetadata):
    format: ImageFormat
    orientation: Orientation
    width: Annotated[int, Field(gt=0)]
    height: Annotated[int, Field(gt=0)]


class IndexedImage(StrictModel):
    selected: SHA256
    versions: dict[SHA256, ImageVersion]

    @model_validator(mode="after")
    def selected_version_exists(self) -> "IndexedImage":
        if self.selected not in self.versions:
            raise ValueError(f"selected digest {self.selected!r} is missing from versions")
        return self


class ImageIndex(StrictModel):
    schema_version: Version1 = 1
    episode: Identifier
    images: dict[Identifier, IndexedImage] = Field(default_factory=dict)


@dataclass(frozen=True)
class ImportResult:
    image_id: str
    outcome: Literal["imported", "updated", "repeated", "rejected"]
    digest: str | None = None
    detail: str | None = None


def read_image(path: Path, orientation: Orientation | None = None) -> tuple[bytes, ImageFormat, int, int]:
    try:
        from PIL import Image
    except ImportError as exc:
        raise VideoError("Image import requires the video extra. Run uv sync --locked --extra video.") from exc

    with path.open("rb") as stream:
        data = stream.read(MAX_IMAGE_BYTES + 1)
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise VideoError("image must be nonempty and at most 32 MiB.")
    try:
        with Image.open(BytesIO(data), formats=["PNG", "JPEG"]) as image:
            width, height = image.size
            image_format = "png" if image.format == "PNG" else "jpg"
            if width * height > MAX_IMAGE_PIXELS:
                raise VideoError("image exceeds 40 million pixels.")
            image.verify()
        with Image.open(BytesIO(data), formats=["PNG", "JPEG"]) as image:
            if getattr(image, "n_frames", 1) != 1:
                raise VideoError("image must contain a single frame.")
            if image.getexif().get(274, 1) != 1:
                raise VideoError("apply EXIF rotation to the pixels before importing.")
            image.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise VideoError("image is not a fully decodable PNG or JPEG.") from exc
    if orientation is not None:
        expected_aspect = 16 / 9 if orientation == "landscape" else 9 / 16
        if not expected_aspect / 1.25 <= width / height <= expected_aspect * 1.25:
            raise VideoError(f"{width}×{height} is outside the accepted proportions for {orientation}.")
    return data, image_format, width, height


def read_index(workspace: VideoWorkspace) -> ImageIndex:
    path = workspace.path("artwork", "video", "index.yaml")
    try:
        document = read_yaml(path)
    except FileNotFoundError:
        return ImageIndex(episode=workspace.episode)
    index = document.validate(ImageIndex)
    if index.episode != workspace.episode:
        raise VideoError(f"{path}: expected image index for episode {workspace.episode!r}.")
    return index


@contextmanager
def _lock_index(workspace: VideoWorkspace):
    directory = workspace.path("artwork", "video")
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield read_index(workspace), directory
    finally:
        os.close(fd)


def _write_file(path: Path, data: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}-", delete=False) as file:
        staged = Path(file.name)
        try:
            file.write(data)
            file.close()
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def _save_index(directory: Path, index: ImageIndex) -> None:
    _write_file(managed_path(directory, "index.yaml"), yaml_bytes(index.model_dump(exclude_none=True)))


def _image_path(workspace: VideoWorkspace, digest: str, version: ImageVersion) -> Path:
    return workspace.path("artwork", "video", "images", f"{digest}.{version.format}")


def verify_image(workspace: VideoWorkspace, digest: str, version: ImageVersion) -> Path:
    path = _image_path(workspace, digest, version)
    if not path.is_file():
        raise FileNotFoundError(f"{path.name}: imported image file is missing.")
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise VideoError(f"{path.name}: imported image exceeds the size limit.")
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != digest:
            raise VideoError(f"{path.name}: imported image checksum has changed.")
    return path


def import_images(workspace: VideoWorkspace, manifest_path: Path) -> list[ImportResult]:
    manifest_path = manifest_path.absolute()
    document = read_yaml(manifest_path)
    manifest = document.validate(ImportManifest)
    if manifest.episode != workspace.episode:
        raise VideoError(f"{document.location('episode')}: expected episode {workspace.episode!r}.")
    storyboard = resolve_storyboard(workspace)
    orientations = storyboard.image_orientations
    references = read_references(workspace)
    results = []
    with _lock_index(workspace) as (index, directory):
        for offset, raw in enumerate(manifest.images):
            position = document.location("images", offset)
            try:
                entry = ImportEntry.model_validate(raw)
            except ValidationError as exc:
                errors = exc.errors(include_url=False, include_input=False)
                detail = "; ".join(f"{'.'.join(map(str, error['loc']))}: {error['msg']}" for error in errors)
                results.append(ImportResult(f"images[{offset}]", "rejected", detail=f"{position}: {detail}"))
                continue
            try:
                expected = orientations.get(entry.id)
                if expected != entry.orientation:
                    raise VideoError(f"expected {expected!r} orientation." if expected else "ID is absent from the storyboard.")
                unknown = set(entry.references) - references.keys()
                if unknown:
                    raise VideoError(f"unknown reference IDs: {', '.join(sorted(unknown))}.")
                path = contained_file(manifest_path.parent.resolve(), entry.file)
                results.append(_import_image(workspace, index, entry, path))
            except (OSError, RuntimeError, VideoError) as exc:
                results.append(ImportResult(entry.id, "rejected", detail=f"{position}: {exc}"))
        if any(result.outcome in ("imported", "updated") for result in results):
            _save_index(directory, index)
    return results


def _import_image(workspace: VideoWorkspace, index: ImageIndex, entry: ImportEntry, source: Path) -> ImportResult:
    data, image_format, width, height = read_image(source, entry.orientation)
    digest = sha256(data).hexdigest()
    image = index.images.get(entry.id)
    previous = image.versions.get(digest) if image else None
    metadata = previous.model_dump(include=set(ImageMetadata.model_fields)) if previous else {}
    updates = entry.model_dump(include=set(ImageMetadata.model_fields), exclude_unset=True, exclude_none=True)
    if previous and "rights" in updates and updates["rights"] != previous.rights and "rights_scope" not in updates:
        updates["rights_scope"] = "review"
    metadata.update(updates)
    version = ImageVersion(format=image_format, orientation=entry.orientation, width=width, height=height, **metadata)
    path = _image_path(workspace, digest, version)
    if path.exists():
        verify_image(workspace, digest, version)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_file(path, data)
        if previous == version:
            return ImportResult(entry.id, "updated", digest, "restored missing file")
    if previous == version:
        return ImportResult(entry.id, "repeated", digest)
    if image is None:
        index.images[entry.id] = IndexedImage(selected=digest, versions={digest: version})
    else:
        image.versions[digest] = version
    return ImportResult(entry.id, "updated" if previous else "imported", digest)


def select_image(workspace: VideoWorkspace, image_id: str, digest: str) -> None:
    with _lock_index(workspace) as (index, directory):
        image = index.images.get(image_id)
        if image is None or digest not in image.versions:
            raise VideoError(f"Unknown version {digest!r} of image {image_id!r}.")
        verify_image(workspace, digest, image.versions[digest])
        if digest != image.selected:
            image.selected = digest
            _save_index(directory, index)
