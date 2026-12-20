import json
from hashlib import file_digest, sha256

import numpy as np
import pytest
import soundfile as sf
from typer.testing import CliRunner

from audiobook_engine.build import BuildError
from audiobook_engine.cli import app
from audiobook_engine.video.sources import read_audio_source


@pytest.fixture
def exported_audio(tmp_path):
    (tmp_path / "project.yaml").write_text("episodes: {EP: story/episode}\n", encoding="utf-8")
    output = tmp_path / "story" / "episode" / "output"
    staged = output / "staged"
    staged.mkdir(parents=True)

    def create(*, frames=480, rate=48000, approved_build=None):
        timeline = {"schema_version": 1, "episode": "EP", "sample_rate": rate, "total_frames": frames}
        (staged / "timeline.json").write_text(json.dumps(timeline), encoding="utf-8")
        sf.write(staged / "master.wav", np.zeros((480, 2)), 48000, subtype="PCM_24")
        for name in (
            "distribution.mp3", "preview.mp3", "pre-master.wav", "transcript.txt",
            "subtitles.srt", "qc-report.json", "qc-report.html",
        ):
            (staged / name).write_bytes(b"fixture")
        files = {}
        for path in staged.iterdir():
            with path.open("rb") as stream:
                files[path.name] = file_digest(stream, "sha256").hexdigest()
        candidate = {"schema_version": 1, "episode": "EP", "title": "Archiwum", "files": files}
        canonical = json.dumps(candidate, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        build_id = sha256(canonical).hexdigest()
        manifest = {
            **candidate,
            "build_id": build_id,
            "listening_approval": {
                "schema_version": 1, "build_id": approved_build or build_id, "reviewer": "Listener",
                "approved_at": "2026-01-01T10:00:00+00:00", "listened_on": ["headphones", "small speaker"],
            },
            "usage": {},
        }
        (staged / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return staged.rename(output / build_id)

    return tmp_path, create


def test_archived_source_uses_mapped_episode_and_manifest_approval(exported_audio):
    project, create = exported_audio
    directory = create()
    source = read_audio_source("EP", directory.name, project)
    assert source.directory == directory
    assert source.duration_seconds == 0.01

    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["title"] = "Altered title"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    result = CliRunner().invoke(app, ["--project", str(project), "video", "sources", "EP"])
    assert result.exit_code == 1
    assert "invalid manifest" in result.output


def test_audio_source_rejects_an_approval_for_another_build(exported_audio):
    project, create = exported_audio
    directory = create(approved_build="0" * 64)
    with pytest.raises(BuildError, match="Invalid listening approval"):
        read_audio_source("EP", directory.name, project)


@pytest.mark.parametrize(("frames", "rate"), [(479, 48000), (480, 44100)])
def test_audio_source_requires_matching_wav_and_timeline_clock(exported_audio, frames, rate):
    project, create = exported_audio
    directory = create(frames=frames, rate=rate)
    with pytest.raises(BuildError, match=r"timeline\.json expects"):
        read_audio_source("EP", directory.name, project)
