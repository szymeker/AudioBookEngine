import json
from hashlib import file_digest, sha256

import numpy as np
import pytest
import soundfile as sf
import yaml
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

    def create(*, frames=480, rate=48000, approved_build=None, events=None, subtitles="fixture"):
        timeline = {"schema_version": 1, "episode": "EP", "sample_rate": rate, "total_frames": frames}
        if events is not None:
            timeline["events"] = events
        (staged / "timeline.json").write_text(json.dumps(timeline), encoding="utf-8")
        sf.write(staged / "master.wav", np.zeros((480, 2)), 48000, subtype="PCM_24")
        for name in (
            "distribution.mp3", "preview.mp3", "pre-master.wav", "transcript.txt",
            "qc-report.json", "qc-report.html",
        ):
            (staged / name).write_bytes(b"fixture")
        (staged / "subtitles.srt").write_text(subtitles, encoding="utf-8")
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


@pytest.fixture
def storyboard_episode(exported_audio):
    project, create = exported_audio
    directory = create(
        events=[
            {"id": "D1", "scene_id": "S1", "type": "dialogue", "start_frame": 0, "end_frame": 144, "character": "fox"},
            {"id": "P1", "scene_id": "S1", "type": "pause", "start_frame": 144, "end_frame": 240},
            {"id": "D2", "scene_id": "S1", "type": "dialogue", "start_frame": 240, "end_frame": 432},
        ],
        subtitles="1\n00:00:00,000 --> 00:00:00,003\nLis: &lt;Cześć&gt;\n\n"
                  "2\n00:00:00,005 --> 00:00:00,009\nLis: Odpowiedź\n",
    )
    plan_path = directory.parent.parent / "video.yaml"
    plan = {
        "schema_version": 1, "episode": "EP", "audio_build_id": directory.name,
        "shots": [
            {"id": "V1", "at": 0, "image": "opening", "portrait_crop": [0.35, 0, 0.3, 0.95]},
            {"id": "V2", "at": {"event": "P1", "point": "end"}, "image": "answer", "reveal_at": "D2"},
        ],
        "clips": [{"id": "pilot", "from": "D1", "until": "P1", "targets": ["shorts"]}],
        "protected_pauses": ["P1"],
    }
    plan_path.write_text(yaml.safe_dump(plan), encoding="utf-8")

    def run(command, *args):
        return CliRunner().invoke(app, ["--project", str(project), "video", command, "EP", *args])

    return project, directory, plan_path, plan, run


def test_brief_reuses_revision_and_excludes_text_at_the_end_anchor(storyboard_episode):
    project, release, _, _, run = storyboard_episode
    visual = project / "assets" / "visual"
    visual.mkdir(parents=True)
    (visual / "references.yaml").write_text(
        "schema_version: 1\nreferences:\n  fox: {description: Lis, path: private/fox.png}\n", encoding="utf-8",
    )
    args = ("--audio-build", release.name, "--from", "D1", "--until", "D2")
    first = run("brief", *args)
    second = run("brief", *args)
    assert first.exit_code == second.exit_code == 0, first.output
    assert first.output == second.output
    brief = release.parent / "video" / "brief"
    directory, = brief.iterdir()
    events = (directory / "events.tsv").read_text(encoding="utf-8")
    assert "Lis: <Cześć>" in events
    assert "D2\tdialogue\tS1\t240\t432" in events
    assert "Odpowiedź" not in events
    assert "private/fox.png" not in (directory / "references.yaml").read_text(encoding="utf-8")
    assert "master.wav" not in {file.name for file in directory.iterdir()}
    assert yaml.safe_load((directory / "gaps.yaml").read_text())["gaps"][0]["code"] == "missing_storyboard"

    full = run("brief", "--audio-build", release.name)
    assert full.exit_code == 0, full.output
    revision = next(path for path in brief.iterdir() if path != directory)
    assert [gap["code"] for gap in yaml.safe_load((revision / "gaps.yaml").read_text())["gaps"]] == [
        "missing_file", "missing_file", "missing_portrait",
    ]


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("at", "OTHER", "unknown audio event ID 'OTHER'"),
        ("at", "D1", "must start in range after the preceding shot"),
        ("at", {"event": "P1", "offset_ms": 1}, "cuts inside a protected pause"),
        ("at", "P1", "begins before its reveal event"),
        ("id", "V1", "duplicate shot ID 'V1'"),
        ("references", ["other-model"], "unknown visual reference ID 'other-model'"),
    ],
)
def test_draft_rejects_bad_shot_anchors_and_ids(storyboard_episode, field, value, message):
    _, _, plan_path, plan, run = storyboard_episode
    plan["shots"][1][field] = value
    plan_path.write_text(yaml.safe_dump(plan), encoding="utf-8")
    result = run("validate", "--draft")
    assert result.exit_code == 1
    assert f"shots.1.{field}" in result.output
    assert message in result.output


def test_image_import_is_idempotent_and_reports_gaps_for_resumption(storyboard_episode, tmp_path):
    Image = pytest.importorskip("PIL.Image")
    _, release, _, _, run = storyboard_episode
    batch = tmp_path / "batch"
    batch.mkdir()
    path = batch / "opening.from-generator"
    Image.new("RGB", (160, 90), "blue").save(path, format="PNG")
    manifest = batch / "images.yaml"
    manifest.write_text(
        "schema_version: 1\nepisode: EP\nimages:\n"
        "  - {id: opening, file: opening.from-generator, orientation: landscape}\n",
        encoding="utf-8",
    )
    draft = run("validate", "--draft", "--json")
    assert draft.exit_code == 0, draft.output
    initial = json.loads(draft.output)
    assert initial["shots"][1]["start_frame"] == 240
    assert initial["shots"][1]["end_frame"] == 480
    assert [gap["code"] for gap in initial["gaps"]] == ["missing_file", "missing_file", "missing_portrait"]

    audio_before = {file.name: sha256(file.read_bytes()).hexdigest() for file in release.iterdir()}
    first = run("import", "--manifest", str(manifest))
    digest = sha256(path.read_bytes()).hexdigest()
    assert first.exit_code == 0, first.output
    assert f"[imported] opening · {digest}" in first.output
    index = release.parent.parent / "artwork" / "video" / "index.yaml"
    snapshot = index.read_bytes()
    duplicate = run("import", "--manifest", str(manifest))
    assert duplicate.exit_code == 0
    assert "[repeated] opening" in duplicate.output
    assert index.read_bytes() == snapshot

    Image.new("RGB", (160, 90), "red").save(path, format="JPEG")
    variant = sha256(path.read_bytes()).hexdigest()
    manifest.write_text(manifest.read_text(encoding="utf-8").replace(
        "orientation: landscape", "orientation: landscape, source: Test, rights: Approved, review_required: true",
    ), encoding="utf-8")
    imported = run("import", "--manifest", str(manifest))
    assert imported.exit_code == 0, imported.output
    report = json.loads(run("status", "--json").output)
    assert report["images"][0]["selected"] == digest
    assert set(report["images"][0]["versions"]) == {digest, variant}
    assert {gap["code"] for gap in report["gaps"]} == {"unknown_provenance", "missing_rights", "missing_file"}

    assert run("select", "opening", variant).exit_code == 0
    report = json.loads(run("status", "--json").output)
    assert report["images"][0]["selected"] == variant
    assert {gap["code"] for gap in report["gaps"]} == {"review_required", "missing_file"}
    assert run("select", "opening", digest).exit_code == 0
    assert run("validate").exit_code == 1
    assert {file.name: sha256(file.read_bytes()).hexdigest() for file in release.iterdir()} == audio_before


def test_import_rejects_corruption_and_escape_but_keeps_valid_batch_items(storyboard_episode, tmp_path):
    Image = pytest.importorskip("PIL.Image")
    _, _, _, _, run = storyboard_episode
    batch = tmp_path / "batch"
    batch.mkdir()
    outside = tmp_path / "outside.png"
    Image.new("RGB", (160, 90)).save(outside)
    (batch / "external.png").symlink_to(outside)
    (batch / "good.png").write_bytes(outside.read_bytes())
    jpeg = batch / "broken.jpg"
    Image.new("RGB", (160, 90)).save(jpeg)
    jpeg.write_bytes(jpeg.read_bytes()[:-20])
    manifest = batch / "images.yaml"
    manifest.write_text(
        "schema_version: 1\nepisode: EP\nimages:\n"
        "  - {id: answer, file: external.png, orientation: landscape}\n"
        "  - {id: answer, file: ../outside.png, orientation: landscape}\n"
        "  - {id: answer, file: broken.jpg, orientation: landscape}\n"
        "  - {id: opening, file: good.png, orientation: landscape}\n",
        encoding="utf-8",
    )
    result = run("import", "--manifest", str(manifest))
    assert result.exit_code == 1
    assert "inside the input directory" in result.output
    assert "fully decodable PNG or JPEG" in result.output
    assert "1 imported, 0 updated, 0 repeated, 3 rejected" in result.output
    report = json.loads(run("status", "--json").output)
    assert report["images"][0]["selected"] == sha256(outside.read_bytes()).hexdigest()
    assert report["images"][1]["selected"] is None
