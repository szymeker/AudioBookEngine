import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Event

import pytest
import soundfile as sf
import yaml

from audiobook_engine.compiler import compile_episode, compile_script
from audiobook_engine.paid_synthesis import estimate_synthesis, run_paid_synthesis
from audiobook_engine.preview import render_episode
from audiobook_engine.script import SoundEffect
from audiobook_engine.script_input import ScriptError
from audiobook_engine.sound_effects import estimate_sound_effect, fetch_sound_effect, generate_sound_effect
from audiobook_engine.take_library import TakeError
from paid_support import KEY, edit_event, edit_project, records, run, service, workspace

MODEL = "eleven_text_to_sound_v2"
PROMPT = "Trzy kroki na drewnianej podłodze."
SPEC = {"text": PROMPT, "duration_ms": 1200, "output_format": "wav_24000"}


@pytest.fixture
def project(workspace, service):
    def configure(data):
        data["mode"] = "hybrid"
        data["assets"]["footsteps"] = {"sound_effect": SPEC}
        data["sound_effect_rates"] = {MODEL: {"as_of": "2026-01-01", "credits_per_second": "10.1"}}

    edit_project(workspace, configure)
    service.reported = "13"
    service.audio = (workspace / "media/footsteps.wav").read_bytes()
    return workspace


@pytest.mark.parametrize("episode_scope", [False, True])
def test_generate_fetch_and_render_after_restore(project, service, tmp_path, monkeypatch, episode_scope):
    if episode_scope:
        edit_project(project, lambda p: p.update(episode_assets={"DEMO": {"footsteps": p["assets"].pop("footsteps")}}))
    script = compile_script("DEMO", project)
    assert fetch_sound_effect(script, "footsteps") is None
    assert run(project, "sfx", "fetch", "DEMO", "footsteps").exit_code == 1
    estimate = run(project, "sfx", "estimate", "DEMO", "footsteps")
    assert estimate.exit_code == 0 and "Estimated credits: 13" in estimate.output
    assert estimate.stdout == run(project, "sfx", "generate", "DEMO", "footsteps").stdout
    assert "FX01" in run(project, "validate", "DEMO").output
    for command in ("render", "build"):
        missing = run(project, command, "DEMO")
        assert missing.exit_code == 1 and "FX01: missing sound effect 'footsteps'" in missing.output
    assert not service.requests

    result = run(project, "sfx", "generate", "DEMO", "footsteps", "--max-credits", "13")
    assert result.exit_code == 0, result.output
    assert Path(result.stdout.strip()).read_bytes() == service.audio
    assert service.requests == [("/v1/sound-generation?output_format=wav_24000", {
        "text": PROMPT, "model_id": MODEL, "duration_seconds": 1.2, "loop": False, "prompt_influence": 0.3,
    })]
    take = fetch_sound_effect(script, SoundEffect(**SPEC))
    assert take.path == Path(result.stdout.strip()).relative_to(project)
    assert take.line_id == ("sfx:DEMO:footsteps" if episode_scope else "sfx:footsteps")
    assert KEY not in take.request_json
    assert estimate_synthesis(script).remaining == 87

    restored = tmp_path / "restored"
    shutil.copytree(project, restored, ignore=shutil.ignore_patterns("output"))
    monkeypatch.delenv("ELEVENLABS_API_KEY")
    edit_event(restored, "FX01", gain_db=-6, delay_ms=10)
    edit_project(restored, lambda p: p.update(mode="manual", sound_effect_rates={}))
    fresh = compile_script("DEMO", restored)
    assert estimate_sound_effect(fresh, "footsteps").credits == 0
    assert generate_sound_effect(fresh, "footsteps", max_credits=1) == take
    assert run(restored, "sfx", "fetch", "DEMO", "footsteps").stdout.strip() == str(restored / take.path)
    _, timeline = render_episode("DEMO", restored)
    cue = json.loads(timeline.read_bytes())["events"][2]
    assert cue["asset"] == "footsteps" and cue["media_sha256"] == take.sha256
    assert cue["sound_effect"] == take.media() and "take" not in cue
    assert len(service.requests) == 1


def test_programmatic_mp3_and_cache_identity(project, service):
    samples, _ = sf.read(BytesIO(service.audio))
    with BytesIO() as data:
        sf.write(data, samples, 44100, format="MP3")
        service.audio = data.getvalue()
    spec = SoundEffect(text=PROMPT, duration_ms=1200, loop=True, prompt_influence=0.6)
    script = compile_script("DEMO", project)
    take = generate_sound_effect(script, spec, max_credits=13)
    assert service.requests[0][0].endswith("output_format=mp3_44100_128")
    assert service.requests[0][1]["loop"] is True and service.requests[0][1]["prompt_influence"] == 0.6
    assert sf.info(project / take.path).format == "WAV"
    assert fetch_sound_effect(script, spec) == take
    for edit in (dict(text="different"), dict(duration_ms=1201), dict(loop=False), dict(prompt_influence=0.7),
                 dict(model_id="eleven_text_to_sound_v3"), dict(output_format="wav_44100")):
        assert fetch_sound_effect(script, spec.model_copy(update=edit)) is None
    assert len(service.requests) == 1


@pytest.mark.parametrize(("update", "cap", "message"), [
    (lambda p: p.pop("sound_effect_rates"), 13, "dated rate"),
    (lambda p: p.pop("budget"), 13, "episode credit cap"),
    (lambda p: p.update(mode="manual"), 13, "Manual mode"),
    (lambda p: p["budget"]["episode_max_credits"].update(DEMO=12), 13, "episode remaining 12"),
    (lambda p: None, 12, "run cap 12"),
    (lambda p: None, float("nan"), "positive integer"),
])
def test_preflight_guards(project, service, update, cap, message):
    edit_project(project, update)
    with pytest.raises(TakeError, match=message):
        generate_sound_effect(compile_script("DEMO", project), "footsteps", max_credits=cap)
    assert not service.requests and not records(project, "SELECT id FROM synthesis_spend")


@pytest.mark.parametrize("changes", [
    {"duration_ms": 499}, {"duration_ms": 30001}, {"text": " "}, {"loop": 1},
    {"prompt_influence": -0.01}, {"model_id": "other"}, {"output_format": "raw"},
])
def test_reject_invalid_effects(project, changes):
    edit_project(project, lambda p: p["assets"]["footsteps"]["sound_effect"].update(changes))
    with pytest.raises(ScriptError, match="assets.footsteps.sound_effect"):
        compile_script("DEMO", project)


def test_local_asset_is_never_overwritten(project, service):
    script = compile_script("DEMO", project)
    with pytest.raises(TakeError, match="not a generated effect"):
        generate_sound_effect(script, "biuro_intro", max_credits=100)
    edit_project(project, lambda p: p["assets"]["footsteps"].update(path="media/footsteps.wav"))
    with pytest.raises(ScriptError, match="exactly one"):
        compile_script("DEMO", project)
    assert not service.requests


def test_corrupt_effect_blocks_paid_regeneration_and_render(project, service):
    script = compile_script("DEMO", project)
    take = generate_sound_effect(script, "footsteps", max_credits=13)
    (project / take.path).write_bytes(b"corrupt")
    with pytest.raises(TakeError, match="checksum mismatch"):
        generate_sound_effect(script, "footsteps", max_credits=13)
    assert "checksum mismatch" in run(project, "sfx", "fetch", "DEMO", "footsteps").output
    assert "FX01: Corrupt take" in run(project, "render", "DEMO").output
    assert len(service.requests) == 1


def test_reconcile_failed_effect_and_share_budget_with_dialogue(project, service):
    script = compile_script("DEMO", project)
    service.audio = b"bad audio"
    with pytest.raises(TakeError, match="Reconcile"):
        generate_sound_effect(script, "footsteps", max_credits=13)
    with pytest.raises(TakeError, match="Reconcile outstanding"):
        run_paid_synthesis(script, max_credits=100, line_id="L001")
    with pytest.raises(TakeError, match="Reconcile outstanding"):
        generate_sound_effect(script, "footsteps", max_credits=13)
    assert "sfx:footsteps" in run(project, "reconcile", "DEMO").output
    assert run(project, "reconcile", "DEMO", "1", "--confirmed-credits", "99", "--audio",
               str(project / "media/footsteps.wav")).exit_code == 0
    assert generate_sound_effect(script, "footsteps", max_credits=13) == fetch_sound_effect(script, "footsteps")
    with pytest.raises(TakeError, match="episode remaining 1"):
        run_paid_synthesis(script, max_credits=100, line_id="L001")
    assert len(service.requests) == 1


def test_concurrent_effect_generation_and_stale_plan(project, service):
    stale = compile_script("DEMO", project)
    edit_event(project, "FX01", type="ambience")
    with pytest.raises(TakeError, match="changed after compilation"):
        generate_sound_effect(stale, "footsteps", max_credits=13)
    assert not service.requests
    entered, release = Event(), Event()

    def hold():
        entered.set()
        assert release.wait(5)

    service.on_request = hold
    script = compile_episode("DEMO", project)
    with ThreadPoolExecutor() as pool:
        first = pool.submit(generate_sound_effect, script, "footsteps", max_credits=13)
        try:
            assert entered.wait(5)
            with pytest.raises(TakeError, match="operation is running"):
                generate_sound_effect(script, "footsteps", max_credits=13)
        finally:
            release.set()
        assert first.result() == generate_sound_effect(script, "footsteps", max_credits=13)
    assert len(service.requests) == 1


def test_library_reuses_effect_across_episodes_and_retains_previous_versions(project, service):
    first = generate_sound_effect(compile_script("DEMO", project), "footsteps", max_credits=13)
    second = project / "second"
    second.mkdir()
    shutil.copyfile(project / "source.md", second / "source.md")
    script = (project / "production.yaml").read_text(encoding="utf-8").replace("episode: DEMO", "episode: SECOND")
    (second / "production.yaml").write_text(script, encoding="utf-8")
    edit_project(project, lambda p: p["episodes"].update(SECOND="second"))
    other = compile_script("SECOND", project)
    assert generate_sound_effect(other, "footsteps", max_credits=1) == first
    assert len(service.requests) == 1
    edit_project(project, lambda p: p["assets"]["footsteps"]["sound_effect"].update(text="One step."))
    assert fetch_sound_effect(compile_script("SECOND", project), "footsteps") is None
    service.audio = (project / "overrides/F001.wav").read_bytes()
    updated = generate_sound_effect(compile_script("DEMO", project), "footsteps", max_credits=13)
    assert first.path != updated.path
    listing = run(project, "sfx", "list")
    assert listing.exit_code == 0 and len(listing.stdout.splitlines()) == 2
    for take in (first, updated):
        assert str(project / take.path) in listing.stdout
    assert len(service.requests) == 2


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg is required for release integration")
def test_generated_effect_release_requires_provenance_and_records_spend(project, service, monkeypatch):
    from hashlib import sha256

    script = compile_script("DEMO", project)
    take = generate_sound_effect(script, "footsteps", max_credits=13)
    monkeypatch.delenv("ELEVENLABS_API_KEY")
    media = {
        sha256((project / name).read_bytes()).hexdigest(): {"source": name, "rights": "Test clearance"}
        for name in ("media/biuro_intro.wav", "overrides/F001.wav", "overrides/L001.wav")
    }
    edit_project(project, lambda p: p.update(release={"media": media}))
    failed = run(project, "build", "DEMO", "--release")
    assert failed.exit_code == 1 and "missing release provenance" in failed.output and take.sha256 in failed.output
    media[take.sha256] = {"source": "Mock effect", "rights": "Test clearance"}
    edit_project(project, lambda p: p.update(release={"media": media}))
    built = run(project, "build", "DEMO", "--release")
    assert built.exit_code == 0, built.output
    build_id = built.stdout.split("Release build ID: ")[1].splitlines()[0]
    assert run(project, "approve", "DEMO", "--mix", build_id, "--reviewer", "Test").exit_code == 0
    assert run(project, "release", "DEMO").exit_code == 0
    manifest = json.loads((project / "output" / build_id / "manifest.json").read_bytes())
    assert manifest["usage"]["settled_credits"] == 13
    assert manifest["revision"]["media"][take.sha256]["uses"][0]["cue"] == "FX01"
    assert len(service.requests) == 1
