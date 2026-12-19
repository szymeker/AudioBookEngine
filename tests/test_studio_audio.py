import io
import json
from concurrent.futures import ThreadPoolExecutor
from email.parser import BytesParser
from email.policy import default
from threading import Event

import numpy as np
import pytest
import soundfile as sf
import yaml
from fastapi.testclient import TestClient

from audiobook_engine.compiler import compile_episode, compile_script
from audiobook_engine.preview import render_episode
from audiobook_engine.script import SoundEffect
from audiobook_engine.studio.server import create_app
from audiobook_engine.synthesis import SynthesisRequest
from audiobook_engine.takes import TakeSession
from paid_support import KEY, edit_event, edit_project, records, service, workspace
from test_studio import API, ORIGIN, WRITE


@pytest.fixture
def studio(workspace):
    with TestClient(create_app(workspace), base_url=ORIGIN) as client:
        project = client.get(f"{API}/projects").json()["projects"][0]["id"]
        root = f"{API}/projects/{project}"
        yield client, root, f"{root}/episodes/DEMO"


def upload(client, root, path):
    response = client.post(f"{root}/media", content=path.read_bytes(), headers={**WRITE, "Content-Type": "audio/wav"})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def unpack_audition(response):
    assert response.status_code == 200, response.text
    message = BytesParser(policy=default).parsebytes(
        f"Content-Type: {response.headers['content-type']}\r\n\r\n".encode() + response.content,
    )
    timeline, wav = (part.get_payload(decode=True) for part in message.iter_parts())
    return json.loads(timeline), sf.read(io.BytesIO(wav), always_2d=True)


def test_audio_round_trips_to_the_cli_and_audition_keeps_the_selection(studio, workspace):
    edit_project(workspace, lambda project: project.update(mode="manual"))
    client, root, episode = studio
    audio_api = f"{episode}/audio"
    opened = client.get(f"{episode}/script").json()
    revision = opened["revision"]
    production = opened["production"]
    music_id = upload(client, root, workspace / "media/biuro_intro.wav")
    registered = client.post(f"{audio_api}/assets", headers=WRITE, json={
        "revision": revision, "media_id": music_id, "name": "score",
    })
    assert registered.status_code == 200, registered.text
    current = registered.json()
    assert "score" in current["options"]["assets"] and current["revision"] != revision

    events = production["scenes"][0]["events"]
    events[1].update(gain_db=-4, fade_in_ms=20, fade_out_ms=35, delay_ms=100)
    events.insert(4, {"id": "M01", "type": "music", "asset": "score", "gain_db": -18, "mode": "overlay",
                      "anchor": {"event": "F001", "point": "start", "offset_ms": -50}})
    saved = client.put(f"{episode}/script", headers=WRITE, json={"revision": current["revision"], "production": production})
    assert saved.status_code == 200, saved.text
    current = {"revision": saved.json()["revision"]}

    takes = f"{audio_api}/cues/F001/takes"
    original = client.get(takes, params=current).json()["active_id"]
    voice_id = upload(client, root, workspace / "overrides/L001.wav")
    voice = {"action": "import", "media_id": voice_id, "label": "Alternate voice.wav"}
    stale = client.post(takes, headers=WRITE, json={"revision": revision, **voice})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "revision_conflict"
    imported = client.post(takes, headers=WRITE, json={**current, **voice})
    assert imported.status_code == 200, imported.text
    candidates = imported.json()["candidates"]
    alternative = candidates[-1]["id"]
    assert candidates[-1]["label"] == "Alternate voice.wav"
    assert imported.json()["active_id"] == original
    assert client.post(takes, headers=WRITE, json={**current, **voice}).json()["candidates"] == candidates

    raw = client.get(f"{root}/takes/{alternative}", headers={"Range": "bytes=0-31"})
    assert raw.status_code == 206 and raw.content == (workspace / "overrides/L001.wav").read_bytes()[:32]
    scene, (preview, rate) = unpack_audition(client.post(f"{audio_api}/audition", headers=WRITE, json={
        **current, "cue_id": "F001", "take_id": alternative,
    }))
    by_id = {cue["id"]: cue for cue in scene["ranges"]}
    assert by_id["F001"]["start"] == 2.1
    assert by_id["M01"]["start"] == 2.05
    assert by_id["L001"]["start"] > by_id["F001"]["end"]
    assert scene["peaks"] and max(scene["peaks"]) > 0
    assert not scene["issues"]
    assert client.get(takes, params=current).json()["active_id"] == original

    selected = client.post(takes, headers=WRITE, json={**current, "action": "select", "take_id": alternative})
    assert selected.json()["active_id"] == alternative
    locked = client.post(takes, headers=WRITE, json={**current, "action": "lock"})
    assert locked.json()["locked"]
    assert client.post(takes, headers=WRITE, json={**current, "action": "select", "take_id": original}).status_code == 409

    compiled = compile_episode("DEMO", workspace)
    assert compiled.plan["scenes"][0]["events"][1]["take"]["id"] == alternative
    assert compiled.plan["scenes"][0]["events"][1]["take"]["approved_at"]
    wav, _ = render_episode("DEMO", workspace)
    cli_audio, cli_rate = sf.read(wav, always_2d=True)
    assert rate == cli_rate == 48_000 and len(preview) == round(scene["duration"] * rate)
    np.testing.assert_array_equal(preview, cli_audio)
    unlocked = client.post(takes, headers=WRITE, json={**current, "action": "unlock"})
    assert not unlocked.json()["locked"] and unlocked.json()["active_id"] == alternative


def test_audition_skips_unavailable_cues(studio, workspace):
    edit_project(workspace, lambda project: project.update(mode="manual"))
    (workspace / "overrides/L001.wav").unlink()
    client, _, episode = studio
    revision = client.get(f"{episode}/script").json()["revision"]
    scene, _ = unpack_audition(client.post(f"{episode}/audio/audition", headers=WRITE, json={
        "revision": revision, "cue_id": "F001",
    }))
    assert any("L001" in issue for issue in scene["issues"])
    assert "L001" not in [cue["id"] for cue in scene["ranges"]]


def test_episode_assets_are_resolved_uploaded_and_played_in_their_namespace(studio, workspace):
    client, root, episode = studio
    edit_project(workspace, lambda project: project["episodes"].update(OTHER="other"))
    other_dir = workspace / "other"
    other_dir.mkdir()
    production = yaml.safe_load((workspace / "production.yaml").read_text())
    (other_dir / "production.yaml").write_text(yaml.safe_dump({**production, "episode": "OTHER"}))
    (other_dir / "source.md").write_bytes((workspace / "source.md").read_bytes())

    recording = workspace / "media/biuro_intro.wav"
    media_id = upload(client, root, recording)
    for name in ("footsteps", "extra"):
        response = client.post(f"{root}/assets", headers=WRITE, json={
            "media_id": media_id, "name": name, "episode_id": "DEMO",
        })
        assert response.status_code == 201, response.text

    response = client.get(f"{root}/assets")
    assert response.status_code == 200, response.text
    browser = response.json()
    shared = next(asset for asset in browser["assets"] if asset["id"] == "footsteps")
    assert [use["episode"]["id"] for use in shared["uses"]] == ["OTHER"]
    demo, other = browser["episode_assets"]
    assert demo["episode"]["id"] == "DEMO"
    local = next(asset for asset in demo["assets"] if asset["id"] == "footsteps")
    assert [use["episode"]["id"] for use in local["uses"]] == ["DEMO"]
    assert other["episode"]["id"] == "OTHER" and not other["assets"]
    assert not browser["script_issues"]

    url = f"{root}/assets/footsteps/audio"
    assert client.get(url, params={"episode_id": "DEMO"}).content == recording.read_bytes()
    assert client.get(url).content == (workspace / "media/footsteps.wav").read_bytes()
    assert client.get(url, params={"episode_id": "OTHER"}).status_code == 404
    assert "extra" in client.get(f"{episode}/script").json()["options"]["assets"]
    assert "extra" not in client.get(f"{root}/episodes/OTHER/script").json()["options"]["assets"]

    for episode_id, expected in (("DEMO", f".audiobook/studio-uploads/{media_id}.wav"), ("OTHER", "media/footsteps.wav")):
        plan = compile_script(episode_id, workspace).plan
        cue = next(event for event in plan["scenes"][0]["events"] if event["id"] == "FX01")
        assert cue["asset_path"] == expected


def test_project_browsers_list_saved_audio_and_keep_variants_when_script_has_issues(studio, workspace):
    client, root, _ = studio
    effect = SoundEffect(text="Footsteps in an empty hallway", duration_ms=1200)
    edit_project(workspace, lambda project: project["assets"].update(
        footsteps={"sound_effect": effect.model_dump()}, missing={"path": "media/missing.wav"},
    ))

    script = compile_script("DEMO", workspace)
    with TakeSession.open(script) as session:
        audio = (workspace / "media/footsteps.wav").read_bytes()
        request = SynthesisRequest.for_effect(effect)
        current = session.library.store("DEMO", "sfx:footsteps", "synthesis", request.fingerprint, audio)
        previous = SynthesisRequest.for_effect(effect.model_copy(update={"text": "Boots on gravel"}))
        archived = session.library.store("DEMO", "sfx:footsteps", "synthesis", previous.fingerprint, audio)
        line = session.line("F001")
        variants = [
            session.library.store("DEMO", line.id, "synthesis", line.synthesis_fingerprint,
                                  (workspace / "overrides" / name).read_bytes())
            for name in ("F001.wav", "L001.wav")
        ]
        session.select(line.id, variants[-1].id)
        session.approve(line.id)

    response = client.get(f"{root}/assets")
    assert response.status_code == 200, response.text
    assets = {asset["id"]: asset for asset in response.json()["assets"]}
    assert assets["footsteps"]["uses"][0]["cue_id"] == "FX01"
    assert assets["footsteps"]["prompt"] == effect.text
    assert assets["footsteps"]["versions"] == [
        {"id": current.id, "current": True}, {"id": archived.id, "current": False},
    ]
    assert client.get(f"{root}/takes/{archived.id}").content == audio
    assert assets["biuro_intro"]["local_audio"]
    clip = client.get(f"{root}/assets/biuro_intro/audio", headers={"Range": "bytes=0-31"})
    assert clip.status_code == 206 and clip.headers["content-type"] == "audio/wav"
    assert clip.content == (workspace / "media/biuro_intro.wav").read_bytes()[:32]
    assert not assets["missing"]["local_audio"]
    assert client.get(f"{root}/assets/missing/audio").status_code == 404

    response = client.get(f"{root}/cast")
    assert response.status_code == 200, response.text
    cast = {member["id"]: member for member in response.json()["cast"]}
    line = cast["funia"]["lines"][0]
    assert line["text"] == "Jak brzmią te kroki?" and line["episode"]["id"] == "DEMO"
    assert [take["id"] for take in line["takes"]] == [take.id for take in variants]
    assert line["active_id"] == variants[-1].id and line["locked"]
    assert cast["leon"]["lines"][0]["takes"] == []

    edit_event(workspace, "FX01", asset="unknown")
    response = client.get(f"{root}/cast").json()
    assert [episode["id"] for episode in response["script_issues"]] == ["DEMO"]
    funia = next(member for member in response["cast"] if member["id"] == "funia")
    assert [take["id"] for take in funia["lines"][0]["takes"]] == [take.id for take in variants]


def test_effect_generation_registers_playable_episode_asset_and_reuses_cache(studio, workspace, service, monkeypatch):
    model = "eleven_text_to_sound_v2"
    effect = {"text": "A door closing softly", "duration_ms": 1250, "output_format": "wav_24000"}

    def configure(project):
        project["sound_effect_rates"] = {model: {"as_of": "2026-01-01", "credits_per_second": "10.1"}}
        project["assets"].update({
            "waiting-effect": {"sound_effect": {**effect, "text": "Birds in a courtyard"}},
            "missing-wav": {"path": "media/missing.wav"},
        })

    edit_project(workspace, configure)
    service.audio = (workspace / "media/footsteps.wav").read_bytes()
    service.reported = "12"
    client, root, episode = studio
    url = f"{episode}/audio/effects"
    opened = client.get(f"{episode}/script").json()
    assert opened["options"]["asset_wavs"] == {
        "biuro_intro": True, "footsteps": True, "waiting-effect": False, "missing-wav": False,
    }
    assert opened["options"]["asset_durations_ms"] == {"biuro_intro": 2000, "footsteps": 1200}
    payload = {"revision": opened["revision"], "name": "soft-door", "sound_effect": effect}
    assert client.post(f"{url}/estimate", json=payload).status_code == 403
    assert client.post(f"{url}/estimate", headers=WRITE, json={**payload, "name": "footsteps"}).status_code == 409
    quote = client.post(f"{url}/estimate", headers=WRITE, json=payload)
    assert quote.status_code == 200 and quote.json()["credits"] == 13
    assert quote.json()["remaining"] == 100 and quote.json()["issue"] is None
    assert client.post(url, headers=WRITE, json=payload).status_code == 422
    assert client.post(url, headers=WRITE, json={**payload, "max_credits": 12}).status_code == 409
    assert not service.requests
    assert "soft-door" not in client.get(f"{episode}/script").json()["options"]["assets"]

    response = client.post(url, headers=WRITE, json={**payload, "max_credits": 13})
    assert response.status_code == 200, response.text
    result = response.json()
    updated = result["script"]
    assert updated["options"]["sound_effects"] == ["waiting-effect", "soft-door"]
    assert updated["options"]["asset_wavs"] == {**opened["options"]["asset_wavs"], "soft-door": True}
    assert updated["options"]["asset_durations_ms"]["soft-door"] == 1200
    assert updated["revision"] != opened["revision"] and updated["production"] == opened["production"]
    assert client.get(f"{root}/takes/{result['take_id']}").content == service.audio
    assert service.requests[0][0] == "/v1/sound-generation?output_format=wav_24000"
    assert service.requests[0][1]["text"] == effect["text"]
    assert records(workspace, "SELECT line_id, settled_credits FROM synthesis_spend") == [("sfx:DEMO:soft-door", 12)]
    manifest = yaml.safe_load((workspace / "project.yaml").read_text())
    assert manifest["episode_assets"]["DEMO"]["soft-door"]["sound_effect"]["text"] == effect["text"]

    monkeypatch.delenv("ELEVENLABS_API_KEY")
    saved = {"revision": updated["revision"], "name": "soft-door"}
    quote = client.post(f"{url}/estimate", headers=WRITE, json=saved).json()
    assert (quote["credits"], quote["remaining"], quote["take_id"]) == (0, 88, result["take_id"])
    assert client.post(url, headers=WRITE, json={**saved, "max_credits": 0}).json() == result
    assert len(service.requests) == 1

    production = updated["production"]
    production["scenes"][0]["events"][2].update(asset="soft-door", duration_ms=600)
    attached = client.put(f"{episode}/script", headers=WRITE, json={
        "revision": updated["revision"], "production": production,
    })
    assert attached.status_code == 200, attached.text
    cue = compile_episode("DEMO", workspace).plan["scenes"][0]["events"][2]
    assert cue["sound_effect"]["id"] == result["take_id"] and cue["description"] == effect["text"]
    assert yaml.safe_load(attached.json()["yaml"])["scenes"][0]["events"][2]["description"] == effect["text"]
    audition, _ = unpack_audition(client.post(f"{episode}/audio/audition", headers=WRITE, json={
        "revision": attached.json()["revision"], "cue_id": "FX01",
    }))
    span = next(item for item in audition["ranges"] if item["id"] == "FX01")
    assert span["end"] - span["start"] == pytest.approx(0.6)

    production["scenes"][0]["events"][2]["description"] = "Door closes off mic"
    (workspace / cue["asset_path"]).unlink()
    saved = client.put(f"{episode}/script", headers=WRITE, json={
        "revision": attached.json()["revision"], "production": production,
    })
    assert saved.status_code == 200, saved.text
    assert saved.json()["production"]["scenes"][0]["events"][2]["description"] == "Door closes off mic"
    assert saved.json()["options"]["asset_wavs"]["soft-door"] is False
    assert "soft-door" not in saved.json()["options"]["asset_durations_ms"]


def test_effect_generation_supports_a_blank_episode_and_rejects_stale_revisions(studio, workspace, service):
    def configure(project):
        project["episodes"]["NEW"] = "new"
        project["budget"]["episode_max_credits"]["NEW"] = 20
        project["sound_effect_rates"] = {"eleven_text_to_sound_v2": {
            "as_of": "2026-01-01", "credits_per_second": "5",
        }}

    edit_project(workspace, configure)
    client, root, _ = studio
    episode = f"{root}/episodes/NEW"
    url = f"{episode}/audio/effects"
    revision = client.get(f"{episode}/script").json()["revision"]
    payload = {"revision": revision, "name": "wind", "max_credits": 5,
               "sound_effect": {"text": "Cold wind", "duration_ms": 1000, "output_format": "wav_24000"}}
    edit_project(workspace, lambda project: project.update(title="Updated outside Studio"))
    stale = client.post(url, headers=WRITE, json=payload)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "revision_conflict"
    assert not service.requests

    service.reported = "5"
    payload["revision"] = client.get(f"{episode}/script").json()["revision"]
    result = client.post(url, headers=WRITE, json=payload)
    assert result.status_code == 200, result.text
    assert result.json()["script"]["yaml"] is None
    assert result.json()["script"]["options"]["sound_effects"] == ["wind"]


def test_synthesis_rejects_overspend_and_consumes_a_review_once(studio, workspace, service):
    edit_project(workspace, lambda project: project["budget"]["episode_max_credits"].update(DEMO=15))
    client, _, episode = studio
    url = f"{episode}/audio/synthesis"
    revision = client.get(f"{episode}/script").json()["revision"]

    def review(variants):
        response = client.post(url, headers=WRITE, json={"revision": revision, "line_id": "F001", "variants": variants})
        assert response.status_code == 200, response.text
        assert KEY not in response.text
        return response.json()

    quote = review(2)
    assert quote["credits"] == 20 and quote["remaining"] == 15
    assert quote["issue"] and "exceed" in quote["issue"]
    rejected = client.post(f"{url}/{quote['id']}", headers=WRITE, json={"max_credits": 20})
    assert rejected.status_code == 409 and not service.requests

    quote = review(1)
    assert quote["lines"] == [{"id": "F001", "variants": 1, "credits": 10}]
    assert quote["currency"] == "PLN"
    run = f"{url}/{quote['id']}"
    assert client.post(run, headers=WRITE, json={"max_credits": 9}).status_code == 409
    assert not service.requests
    entered, finish = Event(), Event()

    def hold_fake_provider():
        entered.set()
        assert finish.wait(5)

    def confirm():
        return client.post(run, headers=WRITE, json={"max_credits": 10})

    service.on_request = hold_fake_provider
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(confirm)
        try:
            assert entered.wait(5)
            assert client.get(run).json()["status"] == "running"
            duplicate = confirm()
            assert duplicate.status_code == 202 and duplicate.json()["status"] == "running"
            assert len(service.requests) == 1
        finally:
            finish.set()
        assert first.result().status_code == 202

    status = client.get(run).json()
    assert status["status"] == "completed" and "10 credits" in status["message"]
    assert confirm().json() == status
    assert len(service.requests) == 1 and KEY not in json.dumps(status)
    assert records(workspace, "SELECT status, settled_credits FROM synthesis_spend") == [("settled", 10)]
    assert review(1)["remaining"] == 5


def test_editing_after_review_requires_a_new_estimate(studio, workspace, service):
    client, _, episode = studio
    url = f"{episode}/audio/synthesis"
    revision = client.get(f"{episode}/script").json()["revision"]
    quote = client.post(url, headers=WRITE, json={"revision": revision}).json()
    assert quote["credits"] and len(quote["lines"]) == 2
    edit_project(workspace, lambda project: project["budget"]["episode_max_credits"].update(DEMO=1))
    response = client.post(f"{url}/{quote['id']}", headers=WRITE, json={"max_credits": quote["credits"]})
    assert response.status_code == 409 and response.json()["error"]["code"] == "revision_conflict"
    assert not service.requests


def test_reconcile_reported_credits_and_resume_missing_dialogue(studio, workspace, service):
    for override in (workspace / "overrides").glob("*.wav"):
        override.unlink()
    client, project, episode = studio
    requests = f"{project}/synthesis/requests"
    url = f"{episode}/audio/synthesis"
    revision = client.get(f"{episode}/script").json()["revision"]
    assert client.get(requests).json() == []

    def review():
        response = client.post(url, headers=WRITE, json={"revision": revision})
        assert response.status_code == 200, response.text
        return response.json()

    def generate(quote):
        run = f"{url}/{quote['id']}"
        assert client.post(run, headers=WRITE, json={"max_credits": quote["credits"]}).status_code == 202
        return client.get(run).json()

    original = review()
    first, second = original["lines"]
    service.reported = str(first["credits"] + 3)
    assert generate(original)["status"] == "failed"
    assert len(service.requests) == 1
    assert "Reconcile outstanding synthesis" in review()["issue"]

    listing = client.get(requests)
    assert listing.status_code == 200 and KEY not in listing.text
    row, = listing.json()
    assert (row["episode"], row["line_id"], row["estimated_credits"]) == ("DEMO", first["id"], first["credits"])
    assert row["reported_credits"] == first["credits"] + 3 and row["provider_request_id"] == service.request_id
    assert row["take_id"] is not None and row["submitted_at"]
    settlement = f"{requests}/{row['id']}"
    confirmed = first["credits"] + 4
    confirmation = {"episode": "DEMO", "confirmed_credits": confirmed}
    assert client.post(settlement, json=confirmation).status_code == 403
    assert client.post(settlement, headers=WRITE, json={**confirmation, "confirmed_credits": -1}).status_code == 422
    assert client.post(settlement, headers=WRITE, json={**confirmation, "episode": "OTHER"}).status_code == 409
    settled = client.post(settlement, headers=WRITE, json=confirmation)
    assert settled.status_code == 200, settled.text
    assert settled.json() == {"confirmed_credits": confirmed, "take_id": row["take_id"]}
    assert client.post(settlement, headers=WRITE, json=confirmation).status_code == 409
    assert client.get(requests).json() == []
    assert len(service.requests) == 1

    resumed = review()
    assert resumed["remaining"] == 100 - confirmed and resumed["issue"] is None
    assert resumed["lines"] == [second]
    service.reported = "match"
    assert generate(resumed)["status"] == "completed"
    assert len(service.requests) == 2
    assert records(workspace, "SELECT settled_credits, take_id FROM synthesis_spend ORDER BY id")[0] == (
        confirmed, row["take_id"],
    )


def test_cancel_synthesis_preserves_the_in_flight_take_and_drops_unsent_work(studio, workspace, service):
    client, _, episode = studio
    url = f"{episode}/audio/synthesis"
    revision = client.get(f"{episode}/script").json()["revision"]
    quote = client.post(url, headers=WRITE, json={"revision": revision, "line_id": "F001", "variants": 2}).json()
    run = f"{url}/{quote['id']}"
    entered, finish = Event(), Event()

    def hold_fake_provider():
        entered.set()
        assert finish.wait(5)

    service.on_request = hold_fake_provider
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, run, headers=WRITE, json={"max_credits": 20})
        try:
            assert entered.wait(5)
            assert client.post(f"{run}/cancel", headers=WRITE, json={}).json()["status"] == "cancelling"
        finally:
            finish.set()
        assert first.result().status_code == 202

    status = client.get(run).json()
    assert status["status"] == "cancelled" and "Generated 1 take" in status["message"]
    assert len(service.requests) == 1
    assert records(workspace, "SELECT status, settled_credits FROM synthesis_spend") == [("settled", 10)]
    assert len(records(workspace, "SELECT id FROM takes WHERE origin = 'synthesis'")) == 1
