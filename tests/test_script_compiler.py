import json
import shutil
from hashlib import sha256
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from audiobook_engine.cli import app
from audiobook_engine.project import PROJECT_ENV

DEMO = Path(__file__).resolve().parents[1] / "docs" / "examples"
runner = CliRunner()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    project = tmp_path / "demo project"
    project.mkdir()
    for name in ("project.yaml", "production.yaml", "source.md"):
        shutil.copyfile(DEMO / name, project / name)
    return project


def _validate(workspace):
    return runner.invoke(app, ["--project", str(workspace), "validate", "DEMO"])


def _import(workspace, *options):
    return runner.invoke(
        app,
        ["--project", str(workspace), "import-markdown", "DEMO", "--title", "Próba", *options],
    )


def test_validate_demo_offline(workspace: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(PROJECT_ENV, workspace.name)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))

    result = runner.invoke(app, ["validate", "DEMO"])
    assert result.exit_code == 0, result.output
    assert "Takes needed for F001, L001" in result.output

    output = workspace / "output"
    plan_path = output / "plan.json"
    plan_bytes = plan_path.read_bytes()
    plan = json.loads(plan_bytes)
    assert plan["schema_version"] == plan["production_schema_version"] == 1
    assert plan["episode"] == "DEMO"
    assert plan["input_hashes"] == {
        name: sha256((workspace / name).read_bytes()).hexdigest()
        for name in ("project.yaml", "production.yaml", "source.md")
    }

    scene, = plan["scenes"]
    assert (scene["id"], scene["environment"]) == ("opening", "studio")
    events = scene["events"]
    assert [event["id"] for event in events] == ["SIG01", "F001", "FX01", "L001", "P01"]
    signature, funia, footsteps, leon, pause = events
    assert signature["asset_path"] == "media/biuro_intro.wav"
    assert signature["duration_ms"] == pause["duration_ms"] == 2000
    assert funia["pause_after_ms"] == 300
    assert funia["resolved_character"] == {"name": "Funia"}
    assert funia["resolved_emotion"] == {"instruction": "Z ciekawością."}
    assert footsteps["asset_path"] == "media/footsteps.wav"
    assert (footsteps["mode"], footsteps["gain_db"], leon["delay_ms"]) == ("overlay", -18, 400)
    assert plan["missing_takes"] == ["F001", "L001"]
    yaml_lines = (workspace / "production.yaml").read_text(encoding="utf-8").splitlines()
    assert funia["source"]["path"] == "production.yaml"
    assert yaml_lines[funia["source"]["line"] - 1].strip() == "- id: F001"
    assert leon["origin"] == {"path": "source.md", "line": 10, "end_line": 10}

    approved = (workspace / "source.md").read_text(encoding="utf-8").splitlines()
    original_speech = [line.replace("**", "") for line in approved if line.startswith("**")]
    reading = (output / "reading-copy.txt").read_bytes()
    assert reading.decode("utf-8").split("\n\n") == [original_speech[0], original_speech[1] + "\n"]
    assert plan["reading_copy_sha256"] == sha256(reading).hexdigest()
    assert _validate(workspace).exit_code == 0
    assert plan_path.read_bytes() == plan_bytes


def test_event_ids_survive_reordering_and_text_edits(workspace: Path):
    script = workspace / "production.yaml"
    production = yaml.safe_load(script.read_bytes())
    events = production["scenes"][0]["events"]
    events[1]["text"] = "A jak brzmią te kroki?"
    events.reverse()
    script.write_text(yaml.safe_dump(production, allow_unicode=True), encoding="utf-8")
    overrides = workspace / "overrides"
    overrides.mkdir()
    (overrides / "F001.wav").touch()

    result = _validate(workspace)
    assert result.exit_code == 0, result.output
    plan = json.loads((workspace / "output" / "plan.json").read_bytes())
    planned = plan["scenes"][0]["events"]
    assert [event["id"] for event in planned] == ["P01", "L001", "FX01", "F001", "SIG01"]
    assert planned[3]["text"] == "A jak brzmią te kroki?"
    assert planned[3]["override_path"] == "overrides/F001.wav"
    assert plan["missing_takes"] == ["L001"]


@pytest.mark.parametrize(
    ("before", "after", "line_text", "diagnostic"),
    [
        ("schema_version: 1", "schema_version: true", "schema_version:", "valid integer"),
        ("schema_version: 1", "schema_version: 2", "schema_version:", "less than or equal to 1"),
        ("delay_ms: 400", "delay_ms: -1", "delay_ms:", "greater than or equal to 0"),
        ("delay_ms: 400", "delay_ms: 0.4", "delay_ms:", "valid integer"),
        ("delay_ms: 400", 'delay_ms: "400"', "delay_ms:", "valid integer"),
        ("gain_db: -18", "gain_db: .nan", "gain_db:", "finite number"),
        ("pause_after_ms: 300", "pause_after: 300", "pause_after:", "Extra inputs"),
        ("duration_ms: 2000", "duration_ms: 0", "duration_ms: 0", "greater than 0"),
        ("id: L001", "id: F001", "id: F001", "duplicate event ID"),
        ("type: pause", "type: unknown", "type: unknown", "does not match"),
        ("environment: studio", "environment: cave", "environment:", "unknown environment"),
        ("asset: footsteps", "asset: missing", "asset:", "unknown asset"),
        ("character: leon", "character: missing", "character:", "unknown character"),
        ("emotion: neutral", "emotion: missing", "emotion:", "unknown emotion"),
        ("gain_db: -18", "pause_after_ms: 300", "pause_after_ms:", "only supported on sequential"),
        ("delay_ms: 400", "delay_ms: 400\n        delay_ms: 500", "delay_ms: 500", "duplicate key"),
        ("text: \"Słyszę trzy.\"", "text: *missing", "text: *missing", "aliases are unsupported"),
    ],
)
def test_invalid_production_reports_yaml_location(workspace, before, after, line_text, diagnostic):
    path = workspace / "production.yaml"
    text = path.read_text(encoding="utf-8")
    assert before in text
    invalid = text.replace(before, after, 1)
    path.write_text(invalid, encoding="utf-8")
    line = next(
        number
        for number, content in reversed(list(enumerate(invalid.splitlines(), start=1)))
        if line_text in content
    )
    result = _validate(workspace)
    assert result.exit_code == 1, result.output
    assert f"{path}:{line}:" in result.stderr
    assert diagnostic in result.stderr
    assert not (workspace / "output").exists()


def test_duplicate_ids_across_scenes_preserve_previous_outputs(workspace: Path):
    assert _validate(workspace).exit_code == 0
    output = workspace / "output"
    previous = {path.name: path.read_bytes() for path in output.iterdir()}
    script = workspace / "production.yaml"
    contents = script.read_text(encoding="utf-8")
    script.write_text(
        contents + "  - id: opening\n    environment: studio\n    events:\n"
        "      - {id: F001, type: pause, duration_ms: 200}\n",
        encoding="utf-8",
    )
    result = _validate(workspace)
    assert result.exit_code == 1
    assert f"{script}:{len(contents.splitlines()) + 1}:" in result.stderr
    assert "duplicate scene ID 'opening'" in result.stderr
    assert "duplicate event ID 'F001'" in result.stderr
    assert {path.name: path.read_bytes() for path in output.iterdir()} == previous


def test_markdown_preserves_polish_text_and_all_verses(workspace: Path):
    script = workspace / "production.yaml"
    script.unlink()
    source = workspace / "source.md"
    original = (
        "# Opowieść\n\n"
        "## Obsada\n- Funia i Leon\n\n"
        "## Scena\n\n"
        "**Funia:** [z zaciekawieniem] „Naprawdę?…” Mam 1,5 zł — spójrz \\[tu\\]\\!\n"
        "[Pauza 0,125 s]\n"
        "[SFX: footsteps overlay]\n"
        "**Leon**:\n"
        "*[śpiewa]*\n"
        "*Przyjdź, srebrna nocy,*  \n"
        "*Zaśnij, śpij…*\n\n"
        "> **Leon:** Sprawdzić mikrofon.\n\n"
        "<!-- Pomyśleć o dźwięku. -->\n\n"
        "## Uwagi produkcyjne\n\n"
        "**Funia:** Przesunąć wejście muzyki.\n"
    ).encode("utf-8")
    source.write_bytes(original)
    result = _import(workspace)
    assert result.exit_code == 0, result.output
    assert source.read_bytes() == original

    imported = script.read_bytes()
    production = yaml.safe_load(imported)
    scene, = production["scenes"]
    assert scene["directions"] == [
        {"line": 8, "end_line": 8, "text": "z zaciekawieniem"},
        {"line": 12, "end_line": 12, "text": "śpiewa"},
    ]
    events = scene["events"]
    assert [event["type"] for event in events] == ["dialogue", "pause", "sfx", "dialogue"]
    assert len({event["id"] for event in events}) == 4
    assert events[1]["duration_ms"] == 125
    assert events[2]["mode"] == "overlay"
    assert events[3]["origin"] == {"line": 11, "end_line": 14}

    result = _validate(workspace)
    assert result.exit_code == 0, result.output
    assert (workspace / "output" / "reading-copy.txt").read_text(encoding="utf-8") == (
        "Funia: „Naprawdę?…” Mam 1,5 zł — spójrz [tu]!\n\n"
        "Leon: Przyjdź, srebrna nocy,\nZaśnij, śpij…\n"
    )
    assert _import(workspace).exit_code == 1
    assert script.read_bytes() == imported


def test_import_excerpt_retains_original_line_numbers(workspace: Path):
    (workspace / "production.yaml").unlink()
    result = _import(workspace, "--start-line", "10", "--end-line", "10", "--scene-id", "second")
    assert result.exit_code == 0, result.output
    scene, = yaml.safe_load((workspace / "production.yaml").read_bytes())["scenes"]
    event, = scene["events"]
    assert scene["id"] == "second"
    assert event["character"] == "leon"
    assert event["origin"] == {"line": 10, "end_line": 10}


@pytest.mark.parametrize(
    ("content", "line", "reason"),
    [
        ("[śpiew]\nBez przypisania, bez głosu…\n", 2, "unassigned text or verse"),
        ("**Tata:** To czytam ja.\n", 1, "unknown speaker"),
        ("[Pauza 0,0001 s]\n", 1, "positive whole number of milliseconds"),
        ("[SFX: missing]\n", 1, "unknown asset"),
    ],
)
def test_markdown_import_diagnostics_use_approved_source(workspace, content, line, reason):
    script = workspace / "production.yaml"
    script.unlink()
    source = workspace / "source.md"
    source.write_text(content, encoding="utf-8")
    result = _import(workspace)
    assert result.exit_code == 1, result.output
    assert f"{source}:{line}:1:" in result.stderr
    assert reason in result.stderr
    assert not script.exists()
