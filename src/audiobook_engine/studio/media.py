"""Validate local audio and stage it as WAV for the Studio."""

import os
import shutil
import stat
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryFile
from typing import BinaryIO
from uuid import uuid4

import numpy as np
import soundfile as sf
from fastapi import Request
from starlette.concurrency import run_in_threadpool

from audiobook_engine.script import Asset
from audiobook_engine.studio.contracts import MediaUpload, StudioError
from audiobook_engine.studio.workspace import Workspace, _Project, managed_path
from audiobook_engine.synthesis import SynthesisRequest
from audiobook_engine.take_library import TakeError, TakeLibrary

MAX_UPLOAD_BYTES = 64 * 1024 * 1024
MAX_CONVERTED_PCM_BYTES = 512 * 1024 * 1024
WAV_TYPE = "audio/wav"
MP3_TYPE = "audio/mpeg"
WAV_SAMPLE_BYTES = {"PCM_U8": 1, "PCM_16": 2, "PCM_24": 3, "PCM_32": 4, "FLOAT": 4, "DOUBLE": 8}


def state_path(root: Path, name: str) -> Path:
    path = managed_path(root, f".audiobook/{name}")
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise StudioError(422, "invalid_audio", "Expected a regular take library file.")
    except FileNotFoundError:
        pass
    return path


def check_state(root: Path) -> None:
    for name in ("state.sqlite3", "state.sqlite3-journal", "state.sqlite3-wal", "state.sqlite3-shm", "synthesis.lock"):
        state_path(root, name)
    managed_path(root, ".audiobook/takes")


def local_asset_path(workspace: Workspace, root: Path, asset: Asset | None) -> Path | None:
    if asset is None or asset.path is None:
        return None
    path = workspace._checked_path(root, asset.path)
    return path if path.is_file() else None


def _asset_audio(path: Path) -> tuple[bool, int | None]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as source:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                info = sf.info(source)
                wav = info.format in {"WAV", "WAVEX", "RF64"}
                if info.frames > 0 and info.samplerate > 0 and info.channels in (1, 2):
                    return wav, max(1, info.frames * 1000 // info.samplerate)
                return wav, None
    except (OSError, sf.SoundFileError):
        pass
    return False, None


def asset_audio_options(
    workspace: Workspace, root: Path, assets: dict[str, Asset],
) -> tuple[dict[str, bool], dict[str, int]]:
    """Report WAV availability and source durations for local and generated assets."""
    audio: dict[str, tuple[bool, int | None]] = dict.fromkeys(assets, (False, None))
    generated = {}
    for name, asset in assets.items():
        if asset.sound_effect is not None:
            generated[name] = SynthesisRequest.for_effect(asset.sound_effect).fingerprint
        else:
            with suppress(OSError, StudioError):
                if path := local_asset_path(workspace, root, asset):
                    audio[name] = _asset_audio(path)

    if generated:
        try:
            check_state(root)
            if state_path(root, "state.sqlite3").is_file():
                with TakeLibrary.open(root) as library:
                    checked = {}
                    for name, fingerprint in generated.items():
                        if fingerprint not in checked:
                            checked[fingerprint] = _effect_audio(root, library, fingerprint)
                        audio[name] = checked[fingerprint]
        except (OSError, StudioError, TakeError):
            # The script can still be edited while its take library is unavailable.
            pass
    wavs = {name: wav for name, (wav, _) in audio.items()}
    durations = {name: duration for name, (_, duration) in audio.items() if duration is not None}
    return wavs, durations


def _effect_audio(root: Path, library: TakeLibrary, fingerprint: str) -> tuple[bool, int | None]:
    take = library.cached(fingerprint)
    if take is None:
        return False, None
    try:
        path = managed_path(root, take.path.as_posix())
        library.verify(take)
    except (StudioError, TakeError):
        return False, None
    return _asset_audio(path)


def media_path(workspace: Workspace, project_id: str, media_id: str) -> Path:
    path = workspace.media_directory(project_id) / f"{media_id}.wav"
    try:
        if stat.S_ISREG(path.lstat().st_mode):
            return path
    except FileNotFoundError:
        pass
    raise StudioError(404, "media_not_found", "This recording is absent from the project.")


def register_local_asset(
    workspace: Workspace, project: _Project, name: str, media_id: str, episode_id: str | None = None,
) -> Path:
    """Register staged audio using the project snapshot held under the workspace lock."""
    if episode_id is not None and episode_id not in project.episode_dirs:
        raise StudioError(404, "episode_not_found", "This episode is absent from the project.")
    path = media_path(workspace, project.id, media_id)
    entry = {"path": path.relative_to(project.document.file.path.parent).as_posix()}
    values = project.document.value
    episode_assets = values.get("episode_assets", {})
    assets = values.get("assets", {}) if episode_id is None else episode_assets.get(episode_id, {})
    if name in assets and assets[name] != entry:
        raise StudioError(409, "asset_exists", "Choose an asset ID that is not already in use.")
    if name not in assets:
        updated = {**assets, name: entry}
        if episode_id is None:
            workspace._save(project, {**values, "assets": updated})
        else:
            workspace._save(project, {**values, "episode_assets": {**episode_assets, episode_id: updated}})
    return path


def _wav_data_size(source: BinaryIO, size: int) -> int:
    header = source.read(12)
    if (header[:4] != b"RIFF" or header[8:] != b"WAVE"
            or int.from_bytes(header[4:8], "little") + 8 != size):
        raise ValueError("invalid RIFF header")
    offset = 12
    while offset + 8 <= size:
        chunk = source.read(8)
        length = int.from_bytes(chunk[4:], "little")
        offset += 8 + length + (length % 2)
        if offset > size:
            break
        if chunk[:4] == b"data":
            return length
        source.seek(offset)
    raise ValueError("missing or incomplete audio data")


def _validate_wav(source: BinaryIO, size: int) -> MediaUpload:
    try:
        source.seek(0)
        data_size = _wav_data_size(source, size)
        source.seek(0)
        with sf.SoundFile(source) as audio:
            sample_bytes = WAV_SAMPLE_BYTES.get(audio.subtype)
            if audio.format not in {"WAV", "WAVEX"} or sample_bytes is None:
                raise ValueError("unsupported format")
            if audio.channels not in (1, 2) or audio.frames < 1 or audio.samplerate < 1:
                raise ValueError("unsupported audio parameters")
            if data_size != audio.frames * audio.channels * sample_bytes:
                raise ValueError("incomplete audio frames")
            frames = 0
            for block in audio.blocks(blocksize=65536, dtype="float32"):
                if not np.isfinite(block).all():
                    raise ValueError("invalid samples")
                frames += len(block)
            if frames != audio.frames:
                raise ValueError("incomplete audio data")
            return MediaUpload(
                id=uuid4().hex, content_type=WAV_TYPE, size_bytes=size,
                frames=frames, channels=audio.channels, sample_rate=audio.samplerate,
            )
    except (ValueError, sf.SoundFileError) as exc:
        raise StudioError(422, "invalid_audio", "Upload a valid mono or stereo PCM WAV recording.") from exc


def _convert_mp3(source: BinaryIO, target: BinaryIO) -> MediaUpload:
    try:
        source.seek(0)
        with sf.SoundFile(source) as audio:
            if audio.format != "MP3" or audio.subtype != "MPEG_LAYER_III":
                raise ValueError("unsupported format")
            channels, sample_rate = audio.channels, audio.samplerate
            if channels not in (1, 2) or sample_rate < 1:
                raise ValueError("unsupported audio parameters")
            frames = 0
            with sf.SoundFile(
                target, "w", samplerate=sample_rate, channels=channels, format="WAV", subtype="PCM_24",
            ) as wav:
                for block in audio.blocks(blocksize=65536, dtype="float32"):
                    frames += len(block)
                    if frames * channels * WAV_SAMPLE_BYTES["PCM_24"] > MAX_CONVERTED_PCM_BYTES:
                        raise StudioError(413, "upload_too_large", "The MP3 exceeds the 512 MiB decoded audio limit.")
                    if not np.isfinite(block).all():
                        raise ValueError("invalid samples")
                    wav.write(block)
            if frames < 1 or frames != audio.frames:
                raise ValueError("empty or incomplete audio data")
        return MediaUpload(
            id=uuid4().hex, content_type=WAV_TYPE, size_bytes=target.seek(0, os.SEEK_END),
            frames=frames, channels=channels, sample_rate=sample_rate,
        )
    except (ValueError, sf.SoundFileError) as exc:
        raise StudioError(422, "invalid_audio", "Upload a valid mono or stereo MP3 file.") from exc


def _store(source: BinaryIO, size: int, workspace: Workspace, project_id: str, *, is_mp3: bool) -> MediaUpload:
    directory = workspace.media_directory(project_id)
    directory.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w+b", dir=directory, prefix=".studio-upload-", delete=False) as file:
        staged = Path(file.name)
        try:
            if is_mp3:
                media = _convert_mp3(source, file)
            else:
                media = _validate_wav(source, size)
                source.seek(0)
                shutil.copyfileobj(source, file)
            file.flush()
            os.fsync(file.fileno())
            os.link(staged, directory / f"{media.id}.wav")
        finally:
            staged.unlink(missing_ok=True)
    return media


async def upload_audio(request: Request, workspace: Workspace, project_id: str) -> MediaUpload:
    content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if content_type not in {WAV_TYPE, "audio/x-wav", "audio/wave", MP3_TYPE}:
        raise StudioError(415, "unsupported_media", "Send a WAV or MP3 file as the request body.")
    await run_in_threadpool(workspace.media_directory, project_id)
    size = 0
    with TemporaryFile() as temporary:
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                raise StudioError(413, "upload_too_large", "Audio uploads are limited to 64 MiB.")
            await run_in_threadpool(temporary.write, chunk)
        return await run_in_threadpool(_store, temporary, size, workspace, project_id, is_mp3=content_type == MP3_TYPE)
