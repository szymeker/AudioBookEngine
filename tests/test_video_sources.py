import json
import shutil
import subprocess
from hashlib import file_digest, sha256
from pathlib import Path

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

    def create(*, frames=480, rate=48000, approved_build=None, events=None, subtitles="fixture", samples=None):
        timeline = {"schema_version": 1, "episode": "EP", "sample_rate": rate, "total_frames": frames}
        if events is not None:
            timeline["events"] = events
        (staged / "timeline.json").write_text(json.dumps(timeline), encoding="utf-8")
        sf.write(staged / "master.wav", np.zeros((480, 2)) if samples is None else samples, 48000, subtype="PCM_24")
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


@pytest.mark.skipif(not all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe")), reason="video tools are required")
def test_preview_uses_sample_bounds_and_never_reveals_early(exported_audio, tmp_path):
    Image = pytest.importorskip("PIL.Image")
    ImageDraw = pytest.importorskip("PIL.ImageDraw")
    project, create = exported_audio
    wave = np.random.default_rng(12).uniform(-0.2, 0.2, 36020)
    wave = np.convolve(wave, np.ones(21) / 21, mode="valid")
    events = [
        ("D1", "dialogue", 400, 7000), ("FX", "sfx", 8201, 11000), ("P", "pause", 13000, 25800),
        ("D2", "dialogue", 25800, 33000), ("D3", "dialogue", 34723, 36000),
    ]
    release = create(
        frames=len(wave), samples=np.column_stack([wave, wave]),
        events=[
            {"id": key, "type": kind, "scene_id": "S1", "start_frame": start, "end_frame": end}
            for key, kind, start, end in events
        ],
        subtitles=(
            "1\n00:00:00,008 --> 00:00:00,146\nLis: Żółć &lt;?&gt;\n\n"
            "2\n00:00:00,537 --> 00:00:00,688\nLis: Odpowiedź\n\n"
            "3\n00:00:00,723 --> 00:00:00,750\nLis: Po wycinku\n"
        ),
    )
    plan = {
        "schema_version": 1, "episode": "EP", "audio_build_id": release.name,
        "shots": [
            {"id": "V1", "at": 0, "image": "flat", "portrait_crop": [0.34, 0, 0.316, 1]},
            {"id": "V2", "at": "FX", "image": "bent", "portrait_crop": [0.34, 0, 0.316, 1],
             "motion": "push_in", "end_crop": [0.1, 0.1, 0.8, 0.8]},
            {"id": "V3", "at": "D2", "image": "missing", "portrait_image": "answer", "reveal_at": "D2"},
        ],
        "clips": [{"id": "pilot", "from": "D1", "until": "D3", "targets": ["shorts"]}],
        "protected_pauses": ["P"],
    }
    plan_path = release.parent.parent / "video.yaml"
    plan_path.write_text(yaml.safe_dump(plan), encoding="utf-8")
    batch = tmp_path / "batch"
    batch.mkdir()
    Image.new("RGB", (160, 90), "red").save(batch / "flat.png")
    bent = Image.new("RGB", (160, 90), "#00d000")
    ImageDraw.Draw(bent).rectangle((63, 23, 91, 67), fill="#003000")
    bent.save(batch / "bent.png")
    Image.new("RGB", (90, 160), "blue").save(batch / "answer.png")
    manifest = batch / "images.yaml"
    manifest.write_text(
        "schema_version: 1\nepisode: EP\nimages:\n"
        "  - {id: flat, file: flat.png, orientation: landscape}\n"
        "  - {id: bent, file: bent.png, orientation: landscape}\n"
        "  - {id: answer, file: answer.png, orientation: portrait}\n",
        encoding="utf-8",
    )

    def run(*args, selected_project=project):
        result = CliRunner().invoke(app, ["--project", str(selected_project), "video", args[0], "EP", *args[1:]])
        assert result.exit_code == 0, (result.output, result.exception)
        return result.output.strip()

    audio_before = {file.name: sha256(file.read_bytes()).hexdigest() for file in release.iterdir()}
    run("import", "--manifest", str(manifest))
    portrait = Path(run("preview", "--clip", "pilot"))
    landscape = Path(run("preview", "--from", "D1", "--until", "D3"))
    subtitles = (landscape / "subtitles.srt").read_text()
    assert "00:00:00,000 --> 00:00:00,137\nLis: Żółć &lt;?&gt;" in subtitles
    assert "Po wycinku" not in subtitles
    report = json.loads((landscape / "report.json").read_text())
    assert report["shots"][-1]["placeholder"]
    assert any("missing image missing" in warning for warning in report["warnings"])
    report = json.loads((portrait / "report.json").read_text())
    assert [shot["first_video_frame"] for shot in report["shots"]] == [0, 5, 16]
    assert all(not shot["placeholder"] for shot in report["shots"])
    media = str(portrait / "preview.mp4")
    probe = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", media]))
    video, audio = probe["streams"]
    assert (video["codec_name"], video["width"], video["height"], video["nb_frames"]) == ("h264", 540, 960, "22")
    assert (audio["codec_name"], audio["channels"], audio["sample_rate"], audio["duration_ts"]) == ("aac", 2, "48000", 34323)
    pixels = subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", media, "-an", "-vf", "scale=270:480", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ])
    frames = np.frombuffer(pixels, dtype=np.uint8).reshape((-1, 480, 270, 3))
    assert frames[4, 50, 50, 0] > 200
    assert frames[5, 50, 50, 1] > 150
    assert frames[15, 50, 50, 2] < 15
    assert frames[16, 50, 50, 2] > 200
    assert np.abs(frames[8].astype(int) - frames[15]).mean() < 2
    assert frames[0, 325:400].min(axis=2).max() > 150
    assert frames[8, 325:400].min(axis=2).max() < 80
    decoded = subprocess.check_output(["ffmpeg", "-v", "error", "-i", media, "-vn", "-f", "f32le", "-"])
    samples = np.frombuffer(decoded, dtype="<f4").reshape((-1, 2))[:audio["duration_ts"], 0]
    expected = wave[400:34723]
    for window in (slice(0, 2400), slice(-2400, None)):
        assert np.corrcoef(samples[window], expected[window])[0, 1] > 0.9
    assert {file.name: sha256(file.read_bytes()).hexdigest() for file in release.iterdir()} == audio_before
    assert plan_path.read_text() == yaml.safe_dump(plan)

    other_project = tmp_path / "second-project"
    shutil.copytree(release, other_project / release.relative_to(project))
    shutil.copyfile(project / "project.yaml", other_project / "project.yaml")
    shutil.copyfile(plan_path, other_project / plan_path.relative_to(project))
    other_preview = Path(run("preview", "--clip", "pilot", selected_project=other_project))
    assert other_preview.is_relative_to(other_project)
    other_report = json.loads((other_preview / "report.json").read_text())
    assert all(shot["placeholder"] for shot in other_report["shots"])


@pytest.mark.skipif(not all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe")), reason="video tools are required")
def test_build_profiles_validate_only_their_own_inputs(exported_audio, tmp_path):
    Image = pytest.importorskip("PIL.Image")
    project, create = exported_audio
    release = create(
        frames=6500, samples=np.zeros((6500, 2)),
        events=[
            {"id": "D1", "scene_id": "S1", "type": "dialogue", "start_frame": 100, "end_frame": 1500},
            {"id": "D2", "scene_id": "S1", "type": "dialogue", "start_frame": 3200, "end_frame": 5800},
        ],
        subtitles="1\n00:00:00,002 --> 00:00:00,032\nPytanie\n\n"
                  "2\n00:00:00,066 --> 00:00:00,121\nOdpowiedź\n",
    )
    plan_path = release.parent.parent / "video.yaml"
    clip = {"id": "first", "from": "D1", "until": "D2", "targets": ["spotify", "shorts"]}
    plan = {
        "schema_version": 1, "episode": "EP", "audio_build_id": release.name,
        "shots": [
            {"id": "V1", "at": 0, "image": "opening", "portrait_image": "vertical"},
            {"id": "V2", "at": "D2", "image": "answer"},
        ],
        "clips": [clip, {**clip, "id": "second", "targets": ["shorts"]}],
        "thumbnail_shot": "V2",
    }
    plan_path.write_text(yaml.safe_dump(plan))
    for name, size, color in (
        ("opening", (160, 90), "red"), ("answer", (160, 90), "blue"), ("vertical", (90, 160), "red"),
    ):
        Image.new("RGB", size, color).save(tmp_path / f"{name}.png")
    manifest = tmp_path / "images.yaml"
    manifest.write_text(
        "schema_version: 1\nepisode: EP\nimages:\n"
        "  - {id: opening, file: opening.png, orientation: landscape}\n"
        "  - {id: answer, file: answer.png, orientation: landscape}\n",
        encoding="utf-8",
    )

    def run(command, *args):
        return CliRunner().invoke(app, ["--project", str(project), "video", command, "EP", *args])

    def probe(movie):
        return json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_streams", "-of", "json", str(movie),
        ]))["streams"]

    result = run("import", "--manifest", str(manifest))
    assert result.exit_code == 0, result.output
    for args, message in (
        (("--targets", "shorts"), "Choose one shorts clip"),
        (("--targets", "shorts", "--clip", "first"), "missing usable portrait artwork"),
        (("--targets", "spotify", "--clip", "first"), "must be 15–90 seconds long"),
    ):
        result = run("build", *args)
        assert result.exit_code == 1
        assert message in result.output
    assert not (release.parent / "video" / "build").exists()

    result = run("build")
    assert result.exit_code == 0, (result.output, result.exception)
    youtube = Path(result.output.strip())
    video, audio = probe(youtube / "youtube.mp4")
    assert (video["width"], video["height"], video["nb_frames"]) == (1920, 1080, "5")
    assert audio["duration_ts"] == 6500
    assert "Odpowiedź" in (youtube / "subtitles.srt").read_text()
    with Image.open(youtube / "thumbnail.jpg") as thumbnail:
        assert thumbnail.size == (1280, 720)
        assert thumbnail.getpixel((640, 360))[2] > 240

    manifest.write_text(
        "schema_version: 1\nepisode: EP\nimages:\n"
        "  - {id: vertical, file: vertical.png, orientation: portrait}\n",
        encoding="utf-8",
    )
    result = run("import", "--manifest", str(manifest))
    assert result.exit_code == 0, result.output
    result = run("build", "--targets", "shorts", "--clip", "second")
    assert result.exit_code == 0, (result.output, result.exception)
    shorts = Path(result.output.strip())
    video, audio = probe(shorts / "shorts.mp4")
    assert (video["width"], video["height"], video["nb_frames"]) == (1080, 1920, "2")
    assert audio["duration_ts"] == 3100
    assert json.loads((shorts / "report.json").read_text())["targets"]["shorts"]["clip"] == "second"

    plan["range"] = {"from": 0, "until": {"event": "D2", "point": "end"}}
    plan_path.write_text(yaml.safe_dump(plan))
    result = run("build")
    assert result.exit_code == 1
    assert "covering the entire audio release" in result.output


@pytest.mark.skipif(not all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe")), reason="video tools are required")
def test_video_package_approval_checks_rights_files_and_project(exported_audio, tmp_path, monkeypatch):
    Image = pytest.importorskip("PIL.Image")
    from audiobook_engine.video import build as video_build

    project, create = exported_audio
    frames = 12000
    time = np.arange(frames) / 48000
    samples = np.stack((0.3 * np.sin(2 * np.pi * 440 * time), 0.2 * np.sin(2 * np.pi * 720 * time)), axis=1)
    audio = create(frames=frames, samples=samples, events=[], subtitles="")
    episode = audio.parent.parent
    plan_path = episode / "video.yaml"
    plan = {"schema_version": 1, "episode": "EP", "audio_build_id": audio.name,
            "shots": [{"id": "V1", "at": 0, "image": "opening"}]}
    plan_path.write_text(yaml.safe_dump(plan))
    manifest_path = tmp_path / "images.yaml"
    image = {"id": "opening", "file": "red.png", "orientation": "landscape", "source": "Test artwork",
             "rights": "Available for local review"}
    for color in ("red", "blue"):
        Image.new("RGB", (160, 90), color).save(tmp_path / f"{color}.png")

    def run(command, *args, root=project, expect=None):
        result = CliRunner().invoke(app, ["--project", str(root), "video", command, "EP", *args])
        if expect is not None:
            assert result.exit_code == 1, (result.output, result.exception)
            assert expect in result.output
        else:
            assert result.exit_code == 0, (result.output, result.exception)
        return result.output.strip()

    def import_artwork(**changes):
        manifest_path.write_text(yaml.safe_dump({"schema_version": 1, "episode": "EP", "images": [{**image, **changes}]}))
        run("import", "--manifest", str(manifest_path))

    import_artwork()
    review = Path(run("build"))
    status = json.loads(run("status", "--video", review.name, "--json"))
    assert status["rights_issues"] == ["opening"]
    run("approve", "--video", review.name, "--reviewer", "Producer", expect="release rights")
    run("release", "--video", review.name, expect="release rights")

    import_artwork(rights="Test release allowed", rights_scope="release")
    run("status", "--video", review.name, expect="stale")
    candidate = Path(run("build"))
    assert candidate.name != review.name
    assert (candidate / "youtube-shots.jpg").is_file()
    run("release", "--video", candidate.name, expect="no recorded approval")
    approval = Path(run("approve", "--video", candidate.name, "--reviewer", "Producer"))
    assert approval == Path(run("approve", "--video", candidate.name, "--reviewer", "Producer"))
    assert json.loads(approval.read_text())["files"]["youtube.mp4"]
    run("approve", "--video", candidate.name, "--reviewer", "Someone else", expect="already approved")

    other = tmp_path / "other-project"
    other.mkdir()
    shutil.copyfile(project / "project.yaml", other / "project.yaml")
    shutil.copytree(project / "story", other / "story", ignore=shutil.ignore_patterns("approvals"))
    run("release", "--video", candidate.name, root=other, expect="no recorded approval")

    original_copy = shutil.copyfile
    with monkeypatch.context() as patch:
        def disk_full(source, destination, *args, **kwargs):
            if destination.parent.name == "media":
                raise OSError("test disk full")
            return original_copy(source, destination, *args, **kwargs)

        patch.setattr(shutil, "copyfile", disk_full)
        run("release", "--video", candidate.name, expect="test disk full")
    release_root = candidate.parent.parent / "release"
    assert not list(release_root.iterdir())

    released = Path(run("release", "--video", candidate.name))
    assert released == Path(run("release", "--video", candidate.name))
    assert {path.name for path in (released / "media").iterdir()} == {"youtube.mp4", "subtitles.srt", "thumbnail.jpg"}
    assert (released / "review" / "approval.json").exists()
    media = (released / "media" / "youtube.mp4").read_bytes()
    movie = candidate / "youtube.mp4"
    movie.write_bytes(media + b"changed")
    run("release", "--video", candidate.name, expect="checksum mismatch")
    movie.write_bytes(media)

    import_artwork(rights="Test release allowed", notes="A note for the illustrator")
    import_artwork(file="blue.png")
    assert Path(run("build")) == candidate
    replacement = sha256((tmp_path / "blue.png").read_bytes()).hexdigest()
    original = sha256((tmp_path / "red.png").read_bytes()).hexdigest()
    original_render = video_build.render_video

    def change_selection(*args, **kwargs):
        report = original_render(*args, **kwargs)
        run("select", "opening", original)
        return report

    run("select", "opening", replacement)
    with monkeypatch.context() as patch:
        patch.setattr(video_build, "render_video", change_selection)
        run("build", expect="inputs changed during rendering")
    assert set(candidate.parent.iterdir()) == {candidate, review}

    run("select", "opening", replacement)
    run("release", "--video", candidate.name, expect="stale")
    assert (released / "media" / "youtube.mp4").read_bytes() == media
    assert set(release_root.iterdir()) == {released}


def test_studio_video_shares_cli_builds_and_isolates_matching_episode_ids(exported_audio):
    import io

    from fastapi.testclient import TestClient

    from audiobook_engine.studio.server import create_app
    from test_studio import API, ORIGIN, WRITE

    Image = pytest.importorskip("PIL.Image")
    project, create = exported_audio
    (project / "project.yaml").write_text("schema_version: 1\nepisodes: {EP: story/episode}\n")
    frames = 12000
    time = np.arange(frames) / 48000
    samples = np.stack((0.3 * np.sin(2 * np.pi * 440 * time), 0.2 * np.sin(2 * np.pi * 720 * time)), axis=1)
    source = create(frames=frames, samples=samples, events=[], subtitles="")
    plan = {"schema_version": 1, "episode": "EP", "audio_build_id": source.name,
            "shots": [{"id": "V1", "at": 0, "image": "opening"}]}
    other = project / "other"
    other.mkdir()
    shutil.copyfile(project / "project.yaml", other / "project.yaml")
    shutil.copytree(project / "story", other / "story")
    png = io.BytesIO()
    Image.new("RGB", (160, 90), "blue").save(png, "PNG")
    route = f"{API}/projects/{sha256(b'.').hexdigest()}/episodes/EP/video"
    other_route = f"{API}/projects/{sha256(b'other').hexdigest()}/episodes/EP/video"

    with TestClient(create_app(project), base_url=ORIGIN) as client:
        assert client.get(f"{route}/sources").json()["sources"][0]["id"] == source.name
        original = client.get(f"{route}/storyboard").json()
        response = client.put(f"{route}/storyboard", headers=WRITE, json={"revision": original["revision"], "plan": plan})
        assert response.status_code == 200, response.text
        revision = response.json()["revision"]
        assert client.put(f"{route}/storyboard", headers=WRITE, json={"revision": original["revision"], "plan": plan}).status_code == 409
        assert client.get(f"{other_route}/storyboard").json()["plan"] is None

        uploaded = client.post(f"{route}/uploads", headers={**WRITE, "Content-Type": "image/png"}, content=png.getvalue())
        assert uploaded.status_code == 201
        entries = [{"id": "opening", "file": uploaded.json()["id"], "orientation": "landscape",
                    "source": "Fixture", "rights": "Available for the test release", "rights_scope": "release"}]
        other_revision = client.get(f"{other_route}/storyboard").json()["revision"]
        assert client.post(f"{other_route}/images", headers=WRITE, json={"revision": other_revision, "images": entries}).status_code == 404
        imported = client.post(f"{route}/images", headers=WRITE, json={"revision": revision, "images": entries})
        assert imported.status_code == 200, imported.text
        image = imported.json()["results"][0]
        assert image["outcome"] == "imported"
        assert client.get(f"{route}/images/opening/{image['digest']}").content == png.getvalue()

        started = client.post(f"{route}/jobs", headers=WRITE, json={"revision": revision, "kind": "build", "targets": ["youtube"]})
        assert started.status_code == 202, started.text
        job_id = started.json()["id"]
        ready = client.get(f"{route}/jobs/{job_id}").json()
        assert ready["status"] == "completed", ready
        assert client.get(f"{other_route}/jobs/{job_id}").status_code == 404
        assert client.get(f"{route.removesuffix('/video')}/renders").json() == []
        movie = f"{route}/artifacts/{job_id}/youtube.mp4"
        assert client.get(movie, headers={"Range": "bytes=0-31"}).status_code == 206

        video_id = ready["output"]
        cli = CliRunner().invoke(app, ["--project", str(project), "video", "build", "EP"])
        assert cli.exit_code == 0, cli.output
        assert Path(cli.output.strip()).name == video_id
        response = client.post(f"{route}/approvals/{video_id}", headers=WRITE, json={"revision": revision, "reviewer": "Test"})
        assert response.status_code == 200, response.text
        response = client.post(f"{route}/releases/{video_id}", headers=WRITE, json={"revision": revision})
        assert response.status_code == 200, response.text
        download = f"/releases/{video_id}/media/youtube.mp4"
        assert client.get(f"{route}{download}").content == client.get(movie).content
        assert client.get(f"{other_route}{download}").status_code == 404

    with TestClient(create_app(project), base_url=ORIGIN) as reopened:
        job, = reopened.get(f"{route}/jobs").json()
        assert (job["id"], job["status"]) == (job_id, "completed")


def test_studio_video_job_can_be_cancelled_before_publication(storyboard_episode, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from fastapi.testclient import TestClient

    from audiobook_engine.studio import video
    from audiobook_engine.studio.server import create_app
    from test_studio import API, ORIGIN, WRITE

    project, *_ = storyboard_episode
    (project / "project.yaml").write_text("schema_version: 1\nepisodes: {EP: story/episode}\n")
    route = f"{API}/projects/{sha256(b'.').hexdigest()}/episodes/EP/video"
    entered, finish = Event(), Event()

    def render(*args, progress, **kwargs):
        progress("Rendering preview")
        entered.set()
        assert finish.wait(10)
        progress("Saving preview")
        pytest.fail("The cancelled job reached publication.")

    monkeypatch.setattr(video, "render_preview", render)
    with TestClient(create_app(project), base_url=ORIGIN) as client, ThreadPoolExecutor(max_workers=1) as pool:
        revision = client.get(f"{route}/storyboard").json()["revision"]
        payload = {"revision": revision, "kind": "preview"}
        first = pool.submit(client.post, f"{route}/jobs", headers=WRITE, json=payload)
        try:
            assert entered.wait(10)
            running, = client.get(f"{route}/jobs").json()
            job_id = running["id"]
            assert running["status"] == "running"
            duplicate = client.post(f"{route}/jobs", headers=WRITE, json=payload)
            assert duplicate.json()["id"] == job_id
            cancel = client.post(f"{route}/jobs/{job_id}/cancel", headers=WRITE)
            assert cancel.json()["status"] == "cancelling"
        finally:
            finish.set()
        assert first.result().status_code == 202
        cancelled = client.get(f"{route}/jobs/{job_id}").json()
        assert cancelled["status"] == "cancelled" and "output" not in cancelled
