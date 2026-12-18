"""Validate and stage local WAV files for the Studio."""

import os
import shutil
import stat
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryFile
from typing import BinaryIO
from uuid import uuid4

import numpy as np
import soundfile as sf
from fastapi import Request
from starlette.concurrency import run_in_threadpool

from audiobook_engine.studio.contracts import MediaUpload, StudioError
from audiobook_engine.studio.workspace import Workspace

MAX_UPLOAD_BYTES = 64 * 1024 * 1024
WAV_TYPE = "audio/wav"
WAV_SAMPLE_BYTES = {"PCM_U8": 1, "PCM_16": 2, "PCM_24": 3, "PCM_32": 4, "FLOAT": 4, "DOUBLE": 8}


def media_path(workspace: Workspace, project_id: str, media_id: str) -> Path:
    path = workspace.media_directory(project_id) / f"{media_id}.wav"
    try:
        if stat.S_ISREG(path.lstat().st_mode):
            return path
    except FileNotFoundError:
        pass
    raise StudioError(404, "media_not_found", "This recording is absent from the project.")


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


def _store(source: BinaryIO, size: int, workspace: Workspace, project_id: str) -> MediaUpload:
    media = _validate_wav(source, size)
    directory = workspace.media_directory(project_id)
    directory.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=directory, prefix=".studio-upload-", delete=False) as file:
        staged = Path(file.name)
        try:
            source.seek(0)
            shutil.copyfileobj(source, file)
            file.flush()
            os.fsync(file.fileno())
            os.link(staged, directory / f"{media.id}.wav")
        finally:
            staged.unlink(missing_ok=True)
    return media


async def upload_wav(request: Request, workspace: Workspace, project_id: str) -> MediaUpload:
    content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if content_type not in {WAV_TYPE, "audio/x-wav", "audio/wave"}:
        raise StudioError(415, "unsupported_media", "Send a WAV recording as the request body.")
    await run_in_threadpool(workspace.media_directory, project_id)
    size = 0
    with TemporaryFile() as temporary:
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                raise StudioError(413, "upload_too_large", "WAV uploads are limited to 64 MiB.")
            await run_in_threadpool(temporary.write, chunk)
        return await run_in_threadpool(_store, temporary, size, workspace, project_id)
