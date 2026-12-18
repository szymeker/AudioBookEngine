import json
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Barrier

import pytest
import yaml
from typer.testing import CliRunner

from audiobook_engine.cli import app
from audiobook_engine.compiler import compile_episode, compile_script
from audiobook_engine.synthesis import FakeProvider, SynthesisRequest
from audiobook_engine.take_library import TakeError
from audiobook_engine.takes import TakeSession

DEMO = Path(__file__).resolve().parents[1] / "docs" / "examples"


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "project"
    shutil.copytree(DEMO, root, ignore=shutil.ignore_patterns("output", ".audiobook"))
    return root


def _edit(root, name, change):
    path = root / name
    contents = yaml.safe_load(path.read_bytes())
    change(contents)
    path.write_text(yaml.safe_dump(contents, allow_unicode=True), encoding="utf-8")


def _edit_event(root, line_id, **fields):
    def update(production):
        event = next(event for event in production["scenes"][0]["events"] if event["id"] == line_id)
        event.update(fields)

    _edit(root, "production.yaml", update)


def _configure(root, mode="automatic"):
    def update(project):
        project.update(mode=mode, synthesis={"provider": "fake", "model": "tone-v1"})
        for character, settings in project["cast"].items():
            settings["voice"] = character

    _edit(root, "project.yaml", update)


def _run(root, *args):
    return CliRunner().invoke(app, ["--project", str(root), *args])


def _session(root):
    return TakeSession.open(compile_script("DEMO", root))


def _generate(root, provider):
    with _session(root) as session:
        return session.generate_missing(provider).takes


def _timeline(root):
    return json.loads((root / "output" / "timeline.json").read_bytes())


def test_offline_rerun_ignores_mix_edits_and_generates_only_the_edited_line(workspace):
    _configure(workspace)
    provider = FakeProvider(seed=1)
    initial = _generate(workspace, provider)
    assert [take.line_id for take in initial] == ["F001", "L001"]
    assert not _generate(workspace, provider)
    original = _run(workspace, "render", "DEMO")
    assert original.exit_code == 0, original.output
    assert "unexpected override" in original.stderr

    _edit_event(workspace, "P01", duration_ms=1800)
    _edit_event(workspace, "FX01", asset="biuro_intro", gain_db=-24)
    _edit_event(workspace, "F001", gain_db=-8, pause_after_ms=240)
    _edit(workspace, "project.yaml", lambda project: project.update(environments=["studio", "room"]))
    _edit(workspace, "production.yaml", lambda production: production["scenes"][0].update(environment="room"))
    assert not _generate(workspace, provider)
    rerender = _run(workspace, "render", "DEMO")
    assert rerender.exit_code == 0, rerender.output
    assert len(provider.requests) == 2
    assert [event["take"]["id"] for event in _timeline(workspace)["events"] if "take" in event] == [
        take.id for take in initial
    ]

    _edit_event(workspace, "F001", text="A jak brzmią te kroki?…")
    new, = _generate(workspace, provider)
    assert new.line_id == "F001"
    assert len(provider.requests) == 3
    assert json.loads(provider.requests[-1].payload)["text"] == "A jak brzmią te kroki?…"
    assert not _generate(workspace, provider)
    with sqlite3.connect(workspace / ".audiobook/state.sqlite3") as ledger:
        assert ledger.execute("SELECT request_json, fingerprint, sha256 FROM takes WHERE id = ?", (new.id,)).fetchone() == (
            provider.requests[-1].payload, provider.requests[-1].fingerprint, new.sha256,
        )


def test_request_key_uses_effective_values_and_explicit_context(workspace):
    _configure(workspace)
    _edit(workspace, "project.yaml", lambda project: project["synthesis"].update(voice_settings={"speed": 1, "style": 0}))
    _edit(workspace, "project.yaml", lambda project: project["cast"]["funia"].update(voice_settings={"speed": 2}))
    _edit(workspace, "project.yaml", lambda project: project["emotions"]["curious"].update(voice_settings={"speed": 3}))
    _edit_event(workspace, "F001", voice_settings={"speed": 4}, context={"next_text": "Tak.", "previous_text": "Hej!"})

    def request():
        plan = compile_script("DEMO", workspace).plan
        return SynthesisRequest.for_line(plan, plan["scenes"][0]["events"][1])

    original = request()
    payload = json.loads(original.payload)
    assert payload == {
        "provider": "fake", "model": "tone-v1", "voice": "funia", "language": "pl",
        "text": "Jak brzmią te kroki?", "emotion": "Z ciekawością.",
        "voice_settings": {"speed": 4, "style": 0}, "request_format": "wav",
        "context": {"previous_text": "Hej!", "next_text": "Tak."},
    }
    _edit(workspace, "project.yaml", lambda project: project["cast"]["funia"].update(name="Funia (nowa nazwa)"))
    _edit_event(workspace, "F001", context={"previous_text": "Hej!", "next_text": "Tak."})
    assert request() == original

    changes = [
        lambda: _edit_event(workspace, "F001", context={"previous_text": "Cześć!", "next_text": "Tak."}),
        lambda: _edit_event(workspace, "F001", voice_settings={"speed": 5}),
        lambda: _edit(workspace, "project.yaml", lambda p: p["emotions"]["curious"].update(instruction="Głośniej.")),
        lambda: _edit(workspace, "project.yaml", lambda p: p["cast"]["funia"].update(voice="another-voice")),
        lambda: _edit(workspace, "production.yaml", lambda p: p.update(language="en")),
        lambda: _edit(workspace, "project.yaml", lambda p: p["synthesis"].update(model="tone-v2")),
        lambda: _edit(workspace, "project.yaml", lambda p: p["synthesis"].update(request_format="pcm")),
        lambda: _edit(workspace, "project.yaml", lambda p: p["synthesis"].update(provider="other")),
    ]
    fingerprints = {original.fingerprint}
    for edit in changes:
        edit()
        fingerprints.add(request().fingerprint)
    assert len(fingerprints) == len(changes) + 1


def test_manual_and_hybrid_override_priority_and_recording_only_cues(workspace):
    provider = FakeProvider(seed=1)
    original_path = workspace / "overrides/F001.wav"
    original = original_path.read_bytes()
    with _session(workspace) as session:
        recorded = session.resolve("F001").take
        assert recorded.origin == "override"
        with pytest.raises(TakeError, match="Manual mode"):
            session.generate_missing(provider)
    assert (workspace / recorded.path).read_bytes() == original
    assert recorded.sha256 == sha256(original).hexdigest()

    _configure(workspace)
    _edit_event(workspace, "L001", required_recording=True)
    synthetic, = _generate(workspace, provider)
    assert synthetic.line_id == "F001"
    with _session(workspace) as session:
        assert session.resolve("L001").take.origin == "override"
        session.select("F001", synthetic.id)
    (workspace / "overrides/L001.wav").unlink()
    with _session(workspace) as session:
        assert session.resolve("L001").status == "missing_recording"
        with pytest.raises(TakeError, match="requires a local recording"):
            session.retake("L001", 1, provider)
        assert not session.generate_missing(provider).takes

    _edit(workspace, "production.yaml", lambda production: production.update(mode="hybrid"))
    with _session(workspace) as session:
        assert session.resolve("F001").take == recorded
    original_path.write_bytes((workspace / "media/footsteps.wav").read_bytes())
    with _session(workspace) as session:
        result = session.resolve("F001")
        assert result.take.id != recorded.id
        assert "override changed" in result.warnings[0]
        assert result.state.selected_id == synthetic.id
    assert (workspace / recorded.path).read_bytes() == original
    original_path.unlink()
    with _session(workspace) as session:
        assert session.resolve("F001").take == synthetic
    assert len(provider.requests) == 1


def test_approval_locks_selection_and_flags_stale_text(workspace):
    _configure(workspace)
    provider = FakeProvider(seed=1)
    first, _ = _generate(workspace, provider)
    assert _run(workspace, "select", "DEMO", "F001", "--take", str(first.id)).exit_code == 0
    with _session(workspace) as session:
        variants = session.retake("F001", 3, provider).takes
        assert len({take.id for take in variants}) == 3
        assert len({take.sha256 for take in variants}) == 3
        assert session.resolve("F001").take == first
    second = variants[0]
    assert _run(workspace, "select", "DEMO", "F001", "--take", str(second.id)).exit_code == 0
    approved = _run(workspace, "approve", "DEMO", "--take-set")
    assert approved.exit_code == 0, approved.output
    assert f"Approved take {second.id}" in approved.output
    locked = _run(workspace, "select", "DEMO", "F001", "--take", str(first.id))
    assert locked.exit_code == 1 and "unlock" in locked.stderr

    _edit_event(workspace, "F001", gain_db=-6, delay_ms=50)
    assert _run(workspace, "render", "DEMO").exit_code == 0
    timeline = _timeline(workspace)
    assert timeline["events"][1]["take"]["id"] == second.id
    _edit_event(workspace, "F001", text="Czy słyszysz te kroki?")
    stale = _run(workspace, "render", "DEMO")
    assert stale.exit_code == 1 and "F001" in stale.stderr and "stale approval" in stale.stderr
    assert _timeline(workspace) == timeline
    with pytest.raises(TakeError, match="stale approval"):
        _generate(workspace, provider)
    assert len(provider.requests) == 5
    assert _run(workspace, "unlock", "DEMO", "F001").exit_code == 0
    updated, = _generate(workspace, provider)
    assert updated.id != second.id
    assert len(provider.requests) == 6
    with _session(workspace) as session:
        result = session.resolve("F001")
        assert result.state.selected_id == second.id
        assert result.take == updated
        assert any("selected take" in warning for warning in result.warnings)


def test_approved_override_survives_removal_and_requires_unlock_for_replacement(workspace):
    assert _run(workspace, "approve", "DEMO", "F001").exit_code == 0
    override = workspace / "overrides/F001.wav"
    original = override.read_bytes()
    override.unlink()
    rendered = _run(workspace, "render", "DEMO")
    assert rendered.exit_code == 0, rendered.output
    take = _timeline(workspace)["events"][1]["take"]
    assert (workspace / take["path"]).read_bytes() == original

    override.write_bytes((workspace / "media/footsteps.wav").read_bytes())
    stale = _run(workspace, "render", "DEMO")
    assert stale.exit_code == 1 and "stale approval: override changed" in stale.stderr
    assert _run(workspace, "unlock", "DEMO", "F001").exit_code == 0
    assert _run(workspace, "approve", "DEMO", "F001").exit_code == 0
    assert _run(workspace, "render", "DEMO").exit_code == 0
    replacement = _timeline(workspace)["events"][1]["take"]
    assert replacement["id"] != take["id"]
    assert (workspace / take["path"]).read_bytes() == original


@pytest.mark.parametrize("remove", [True, False])
def test_corrupt_default_cache_blocks_generation_and_render(workspace, remove):
    _configure(workspace)
    provider = FakeProvider(seed=1)
    first, _ = _generate(workspace, provider)
    assert _run(workspace, "render", "DEMO").exit_code == 0
    timeline = _timeline(workspace)
    corrupted = workspace / first.path
    if remove:
        corrupted.unlink()
    else:
        corrupted.write_bytes((workspace / "overrides/F001.wav").read_bytes())
    _edit_event(workspace, "L001", text="Powtórzę.")
    with pytest.raises(TakeError, match=f"Corrupt take {first.id}"):
        _generate(workspace, provider)
    failed = _run(workspace, "render", "DEMO")
    assert failed.exit_code == 1 and f"Corrupt take {first.id}" in failed.stderr
    assert _timeline(workspace) == timeline
    assert len(provider.requests) == 2


def test_concurrent_generation_deduplicates_an_identical_request(workspace):
    _configure(workspace)
    _edit_event(workspace, "L001", character="funia", emotion="curious", text="Jak brzmią te kroki?")
    provider = FakeProvider(seed=1)
    barrier = Barrier(2, timeout=5)

    def generate():
        barrier.wait()
        return _generate(workspace, provider)

    with ThreadPoolExecutor(max_workers=2) as pool:
        one, two = pool.submit(generate), pool.submit(generate)
        assert len(one.result()) + len(two.result()) == 1
    assert len(provider.requests) == 1
    plan = compile_episode("DEMO", workspace).plan
    assert not plan["missing_takes"]
    assert len({event["take"]["id"] for event in plan["scenes"][0]["events"] if "take" in event}) == 1


def test_cli_fake_generation_requires_opt_in_and_lists_candidates(workspace):
    _configure(workspace, "hybrid")
    (workspace / "overrides/F001.wav").unlink()
    estimate = _run(workspace, "generate", "DEMO")
    assert estimate.exit_code == 0, estimate.output
    assert "Estimated credits" in estimate.output
    with _session(workspace) as session:
        assert not session.candidates("F001")
    generated = _run(workspace, "generate", "DEMO", "--fake")
    assert generated.exit_code == 0, generated.output
    assert "Generated test take" in generated.stdout and "F001" in generated.stdout
    retake = _run(workspace, "retake", "DEMO", "F001", "--fake", "--variants", "3")
    assert retake.exit_code == 0, retake.output
    assert retake.stdout.count("Generated test take") == 3
    candidates = _run(workspace, "takes", "DEMO", "F001")
    assert candidates.exit_code == 0, candidates.output
    assert candidates.stdout.count("(synthesis)") == 4
    assert ".audiobook/takes/" in candidates.stdout


def test_approval_of_an_incomplete_take_set_leaves_existing_lines_unlocked(workspace):
    (workspace / "overrides/L001.wav").unlink()
    approval = _run(workspace, "approve", "DEMO", "--take-set")
    assert approval.exit_code == 1 and "L001" in approval.stderr
    with _session(workspace) as session:
        with pytest.raises(TakeError, match="L001"):
            session.approve("F001", "L001")
        assert session.resolve("F001").state.approved_at is None


def test_unapproved_snapshot_with_edited_text_needs_a_new_recording(workspace):
    assert _run(workspace, "render", "DEMO").exit_code == 0
    _edit_event(workspace, "F001", text="Teraz jest inna kwestia.")
    blocked = _run(workspace, "render", "DEMO")
    assert blocked.exit_code == 1 and "recording at" in blocked.stderr and "stale" in blocked.stderr
    (workspace / "overrides/F001.wav").write_bytes((workspace / "media/footsteps.wav").read_bytes())
    assert _run(workspace, "render", "DEMO").exit_code == 0
