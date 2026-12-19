import io
import shutil
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from audiobook_engine.cli import app
from audiobook_engine.compiler import compile_script
from audiobook_engine.studio.server import create_app

API = "/api/v1"
ORIGIN = "http://127.0.0.1:8765"
WRITE = {"X-Audiobook-Studio": "1", "Origin": ORIGIN}
DEMO = Path(__file__).resolve().parents[1] / "docs" / "examples"


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path), base_url=ORIGIN) as browser:
        yield browser


def create_project(client, title="First audiobook"):
    response = client.post(f"{API}/projects", json={"title": title}, headers=WRITE)
    assert response.status_code == 201, response.text
    assert response.headers["location"] == f"{API}/projects/{response.json()['id']}"
    return response.headers["location"], response.json()


def wav_bytes():
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\x00\x00" * 32)
    return output.getvalue()


def test_add_asset_directly_to_project_without_episodes(client):
    root, _ = create_project(client)
    audio = wav_bytes()

    def stage():
        response = client.post(f"{root}/media", content=audio, headers={**WRITE, "Content-Type": "audio/wav"})
        assert response.status_code == 201, response.text
        return response.json()["id"]

    payload = {"name": "room-tone", "media_id": stage()}
    assert client.post(f"{root}/assets", json=payload).status_code == 403
    change = client.post(f"{root}/assets", json=payload, headers=WRITE)
    assert change.status_code == 201, change.text
    assert change.json()["id"] == "room-tone"
    assert client.post(f"{root}/assets", json=payload, headers=WRITE).json() == change.json()

    duplicate = client.post(f"{root}/assets", json={**payload, "media_id": stage()}, headers=WRITE)
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "asset_exists"
    assert client.get(f"{root}/assets").json()["assets"] == [change.json()]
    assert client.get(f"{root}/assets/room-tone/audio").content == audio


def test_project_library_workflow(client, tmp_path):
    url, project = create_project(client, "Głośna książka")
    assert project["mode"] == "manual"
    assert project["cast"] == {} and project["episodes"] == []

    response = client.patch(url, headers=WRITE, json={
        "revision": project["revision"], "title": "Nowy tytuł", "mode": "hybrid",
        "cast": {"funia": {"name": "Funia"}, "leon": {"name": "Leon", "voice": "studio-voice"}},
    })
    assert response.status_code == 200, response.text
    project = response.json()
    for episode_id in ("OPENING", "CHAPTER1"):
        response = client.post(f"{url}/episodes", headers=WRITE, json={
            "revision": project["revision"], "id": episode_id, "title": episode_id.title(),
        })
        assert response.status_code == 201, response.text
        project = response.json()

    response = client.patch(f"{url}/episodes/CHAPTER1", headers=WRITE, json={
        "revision": project["revision"], "title": "Rozdział pierwszy",
    })
    assert response.status_code == 200, response.text
    response = client.put(f"{url}/episodes/order", headers=WRITE, json={
        "revision": response.json()["revision"], "episode_ids": ["CHAPTER1", "OPENING"],
    })
    assert response.status_code == 200, response.text
    project = response.json()
    assert project["episodes"] == [
        {"id": "CHAPTER1", "title": "Rozdział pierwszy"}, {"id": "OPENING", "title": "Opening"},
    ]
    assert (next(tmp_path.glob("project-*")) / "episodes" / "CHAPTER1").is_dir()
    with TestClient(create_app(tmp_path), base_url=ORIGIN) as reopened:
        assert reopened.get(url).json() == project
        assert reopened.get(f"{API}/projects").json() == {
            "projects": [{"id": project["id"], "title": "Nowy tytuł", "mode": "hybrid"}], "issues": [],
        }


def test_existing_project_retains_cli_settings_scripts_and_ids(client, tmp_path):
    manifest = tmp_path / "project.yaml"
    shutil.copytree(DEMO, tmp_path, dirs_exist_ok=True, ignore=shutil.ignore_patterns("output", ".audiobook"))
    values = yaml.safe_load(manifest.read_text())
    values["cast"]["funia"]["voice_settings"] = {"stability": 0.3}
    manifest.write_text(yaml.safe_dump(values, sort_keys=False))
    original_script = (tmp_path / "production.yaml").read_bytes()
    old_plan = compile_script("DEMO", manifest).plan

    project_id = client.get(f"{API}/projects").json()["projects"][0]["id"]
    url = f"{API}/projects/{project_id}"
    project = client.get(url).json()
    assert project["episodes"] == [{"id": "DEMO", "title": old_plan["title"]}]
    assert "voice_settings" not in project["cast"]["funia"]
    response = client.patch(url, headers=WRITE, json={"revision": project["revision"], "cast": {}})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "cast_in_use"

    project["cast"]["funia"]["name"] = "Funia zmieniona"
    response = client.patch(url, headers=WRITE, json={"revision": project["revision"], "cast": project["cast"]})
    assert response.status_code == 200, response.text
    response = client.patch(f"{url}/episodes/DEMO", headers=WRITE, json={
        "revision": response.json()["revision"], "title": "Demo zmienione",
    })
    assert response.status_code == 200, response.text
    new_values = yaml.safe_load(manifest.read_text())
    assert new_values["assets"] == values["assets"]
    assert new_values["release"] == values["release"]
    assert new_values["cast"]["funia"]["voice_settings"] == {"stability": 0.3}
    assert (tmp_path / "production.yaml").read_bytes() == original_script
    plan = compile_script("DEMO", manifest).plan
    assert plan["title"] == "Demo zmienione"
    assert [event["id"] for event in plan["scenes"][0]["events"]] == [
        event["id"] for event in old_plan["scenes"][0]["events"]
    ]


def test_external_edit_and_concurrent_writes_are_conflict_checked(client, tmp_path):
    url, project = create_project(client)
    manifest = next(tmp_path.glob("*/project.yaml"))
    with manifest.open("ab") as target:
        target.write(b"# Edited outside Studio\n")
    response = client.post(f"{url}/episodes", headers=WRITE, json={
        "revision": project["revision"], "id": "FIRST", "title": "First",
    })
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "revision_conflict"
    assert not (manifest.parent / "episodes").exists()
    assert manifest.read_bytes().endswith(b"# Edited outside Studio\n")

    revision = client.get(url).json()["revision"]

    def update(title):
        return client.patch(url, headers=WRITE, json={"revision": revision, "title": title})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(update, ["First edit", "Second edit"]))
    assert sorted(result.status_code for result in results) == [200, 409]
    assert client.get(url).json() == next(result.json() for result in results if result.is_success)


def test_invalid_fields_and_order_return_structured_errors(client):
    response = client.post(f"{API}/projects", headers=WRITE, json={"title": " "})
    assert response.status_code == 422
    assert response.json()["error"]["fields"][0]["path"] == ["body", "title"]
    url, project = create_project(client)
    response = client.post(f"{url}/episodes", headers=WRITE, json={
        "revision": project["revision"], "id": "../other-project", "title": "Traversal",
    })
    assert response.status_code == 422
    assert response.json()["error"]["fields"][0]["path"] == ["body", "id"]
    response = client.put(f"{url}/episodes/order", headers=WRITE, json={
        "revision": project["revision"], "episode_ids": ["UNKNOWN"],
    })
    assert response.status_code == 422
    assert response.json()["error"]["fields"][0]["path"] == ["body", "episode_ids"]


def test_workspace_escapes_are_rejected_without_leaking_paths(tmp_path):
    workspace = tmp_path / "library"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "project.yaml").write_text("schema_version: 1\nepisodes: {}\n")
    (workspace / "symlinked-project").symlink_to(outside, target_is_directory=True)
    linked_manifest = workspace / "linked-manifest"
    linked_manifest.mkdir()
    (linked_manifest / "project.yaml").symlink_to(outside / "project.yaml")
    for name, config in {
        "traversal": {"episodes": {"OUT": "../../outside"}},
        "absolute": {"episodes": {"OUT": str(outside)}},
        "cover": {"release": {"cover": str(outside / "cover.png")}},
        "audio": {"assets": {"test": {"path": "link.wav"}}},
        "production": {"episodes": {"LINK": "."}},
        "valid": {"title": "Valid"},
    }.items():
        project = workspace / name
        project.mkdir()
        (project / "project.yaml").write_text(yaml.safe_dump({"schema_version": 1, "episodes": {}, **config}))
    (workspace / "audio" / "link.wav").symlink_to(outside / "recording.wav")
    (workspace / "production" / "production.yaml").symlink_to(outside / "production.yaml")

    with TestClient(create_app(workspace), base_url=ORIGIN) as browser:
        result = browser.get(f"{API}/projects").json()
        assert [project["title"] for project in result["projects"]] == ["Valid"]
        assert len(result["issues"]) == 6
        for issue in result["issues"]:
            response = browser.get(f"{API}/projects/{issue['id']}")
            assert response.status_code == 422
            assert response.json()["error"]["code"] == "unsafe_path"
            assert str(outside) not in response.text


def test_requests_are_same_origin_and_never_serialize_environment(client, monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "server-only-secret")
    for headers in ({"Host": "other.example:8765"}, {"Origin": "null"}, {"Origin": "http://127.0.0.1:8766"},
                    {"Sec-Fetch-Site": "cross-site"}):
        response = client.get(f"{API}/projects", headers=headers)
        assert response.status_code == 403
        assert "access-control-allow-origin" not in response.headers
        assert "server-only-secret" not in response.text
    response = client.post(f"{API}/projects", json={"title": "Forbidden"}, headers={"Origin": ORIGIN})
    assert response.status_code == 403
    response = client.post(f"{API}/projects", json={"title": "Forbidden"}, headers={**WRITE, "Origin": "https://example.org"})
    assert response.status_code == 403
    assert client.get(f"{API}/projects").json()["projects"] == []
    url, _ = create_project(client)
    contract = client.get(f"{API}/openapi.json")
    assert contract.json()["paths"]["/api/v1/projects"]["post"]["security"] == [{"StudioWrite": []}]
    assert "server-only-secret" not in (client.get(url).text + contract.text)


def test_uploads_are_bounded_validated_and_served_by_project_id(client, tmp_path, monkeypatch):
    url, _ = create_project(client)
    headers = {**WRITE, "Content-Type": "audio/wav"}
    wav = wav_bytes()
    assert client.post(f"{url}/media", content=wav, headers=WRITE).status_code == 415
    truncated = wav[:4] + (len(wav) - 10).to_bytes(4, "little") + wav[8:-2]
    for invalid in (b"arbitrary contents", wav[:-1], truncated):
        assert client.post(f"{url}/media", content=invalid, headers=headers).status_code == 422
    with monkeypatch.context() as limited:
        limited.setattr("audiobook_engine.studio.media.MAX_UPLOAD_BYTES", 16)
        response = client.post(f"{url}/media", content=iter([wav[:12], wav[12:]]), headers=headers)
        assert response.status_code == 413
    assert not list(tmp_path.glob("*/.audiobook/studio-uploads/*"))

    response = client.post(f"{url}/media", content=wav, headers={**headers, "X-Filename": "../../test.wav"})
    assert response.status_code == 201, response.text
    data = response.json()
    assert data == {"id": data["id"], "content_type": "audio/wav", "size_bytes": len(wav),
                    "frames": 32, "channels": 1, "sample_rate": 8000}
    location = response.headers["location"]
    assert client.get(location).content == wav
    assert client.get(location, headers={"Range": "bytes=0-11"}).content == wav[:12]
    other, _ = create_project(client, "Other")
    assert client.get(f"{other}/media/{data['id']}").status_code == 404

    saved = next(tmp_path.glob(f"*/.audiobook/studio-uploads/{data['id']}.wav"))
    escaped = tmp_path / "elsewhere.wav"
    escaped.write_bytes(b"outside the project")
    saved.unlink()
    saved.symlink_to(escaped)
    assert client.get(location).status_code == 404


def test_mp3_upload_converts_to_playable_asset(client, tmp_path, monkeypatch):
    root, _ = create_project(client)
    sample_rate = 44100
    tone = 0.25 * np.sin(2 * np.pi * 440 * np.arange(4410) / sample_rate)
    mp3 = io.BytesIO()
    sf.write(mp3, tone, sample_rate, format="MP3")
    headers = {**WRITE, "Content-Type": "audio/mpeg"}
    for invalid in (b"invalid MP3", wav_bytes()):
        assert client.post(f"{root}/media", content=invalid, headers=headers).status_code == 422
    with monkeypatch.context() as limited:
        limited.setattr("audiobook_engine.studio.media.MAX_CONVERTED_PCM_BYTES", 16)
        assert client.post(f"{root}/media", content=mp3.getvalue(), headers=headers).status_code == 413
    assert not list(tmp_path.glob("*/.audiobook/studio-uploads/*"))

    staged = client.post(f"{root}/media", content=mp3.getvalue(), headers=headers)
    assert staged.status_code == 201, staged.text
    data = staged.json()
    saved = client.get(staged.headers["location"])
    assert saved.headers["content-type"] == "audio/wav"
    assert data == {
        "id": data["id"], "content_type": "audio/wav", "size_bytes": len(saved.content),
        "frames": len(tone), "channels": 1, "sample_rate": sample_rate,
    }
    with sf.SoundFile(io.BytesIO(saved.content)) as wav:
        assert (wav.format, wav.subtype, wav.samplerate, wav.channels) == ("WAV", "PCM_24", sample_rate, 1)
        np.testing.assert_allclose(wav.read(), sf.read(io.BytesIO(mp3.getvalue()))[0], atol=2 ** -23)
    registered = client.post(f"{root}/assets", json={"name": "tone", "media_id": data["id"]}, headers=WRITE)
    assert registered.status_code == 201, registered.text
    assert registered.json()["file_name"].endswith(".wav")
    assert client.get(f"{root}/assets/tone/audio").content == saved.content


def test_serves_local_bundle_and_launcher_selects_workspace(tmp_path, monkeypatch):
    bundle = tmp_path / "dist"
    bundle.mkdir()
    (bundle / "index.html").write_text('<script type="module" src="/assets/studio.js"></script>')
    (bundle / "assets").mkdir()
    (bundle / "assets" / "studio.js").write_text('console.log("local Studio")')
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with TestClient(create_app(workspace, ui_dir=bundle), base_url=ORIGIN) as browser:
        assert 'src="/assets/studio.js"' in browser.get("/").text
        assert browser.get("/assets/studio.js").text == 'console.log("local Studio")'
        assert browser.get(f"{API}/health").json() == {"status": "ok"}
    monkeypatch.setenv("AUDIOBOOK_WORKSPACE", str(workspace))
    calls = []
    monkeypatch.setattr("audiobook_engine.studio.server.run_studio", lambda root, **kwargs: calls.append((root, kwargs)))
    result = CliRunner().invoke(app, ["studio", "--ui-dir", str(bundle), "--port", "8765", "--no-browser"])
    assert result.exit_code == 0, result.output
    assert calls == [(workspace, {"ui_dir": bundle, "port": 8765, "open_browser": False})]


def demo_script_url(client, workspace):
    shutil.copytree(DEMO, workspace, dirs_exist_ok=True, ignore=shutil.ignore_patterns("output", ".audiobook"))
    project_id = client.get(f"{API}/projects").json()["projects"][0]["id"]
    return f"{API}/projects/{project_id}/episodes/DEMO/script"


def test_script_save_uses_engine_validation_and_preserves_existing_fields(client, tmp_path):
    url = demo_script_url(client, tmp_path)
    script = tmp_path / "production.yaml"
    original = script.read_bytes()
    opened = client.get(url).json()
    draft = opened["production"]
    first = draft["scenes"][0]["events"][0]
    dialogue = next(event for event in draft["scenes"][0]["events"] if event["type"] == "dialogue")
    first_id = first["id"]
    first["id"] = dialogue["id"]
    dialogue["character"] = "missing"
    payload = {"revision": opened["revision"], "production": draft}
    response = client.put(url, headers=WRITE, json=payload)
    assert response.status_code == 422, response.text
    issues = response.json()["error"]["fields"]
    assert {tuple(issue["path"]) for issue in issues} == {
        ("body", "production", "scenes", 0, "events", 1, "id"),
        ("body", "production", "scenes", 0, "events", 1, "character"),
    }
    assert script.read_bytes() == original

    first["id"] = first_id
    dialogue["character"] = "funia"
    dialogue["text"] = "Nowa kwestia."
    assert client.put(url, json=payload).status_code == 403
    response = client.put(url, headers=WRITE, json=payload)
    assert response.status_code == 200, response.text
    assert response.json() == client.get(url).json()
    assert response.json()["production"] == draft
    assert yaml.safe_load(script.read_bytes()) == draft
    plan = compile_script("DEMO", tmp_path).plan
    assert plan["scenes"][0]["events"][1]["text"] == "Nowa kwestia."
    assert plan["scenes"][0]["events"][1]["origin"]["path"] == "source.md"


def test_script_import_keeps_markdown_source_and_failed_publication_keeps_previous_script(client, tmp_path, monkeypatch):
    url = demo_script_url(client, tmp_path)
    script = tmp_path / "production.yaml"
    original = script.read_bytes()
    previous_source = (tmp_path / "source.md").read_bytes()
    opened = client.get(url).json()
    markdown = "# Scena\n\n**Funia:** Mam 1,5 zł…\n[Pauza 0,125 s]\n"
    preview = client.post(f"{url}/import", headers=WRITE, json={"format": "markdown", "text": markdown})
    assert preview.status_code == 200, preview.text
    draft = preview.json()["production"]
    assert preview.json()["issues"] == []
    assert script.read_bytes() == original
    assert not (tmp_path / "sources").exists()
    payload = {"revision": opened["revision"], "production": draft, "markdown": markdown}
    publish = Path.replace

    def fail_publish(path, destination):
        if destination == script:
            raise OSError("simulated publication failure")
        return publish(path, destination)

    with monkeypatch.context() as context:
        context.setattr(Path, "replace", fail_publish)
        assert client.put(url, headers=WRITE, json=payload).status_code == 500
    assert script.read_bytes() == original
    assert not list(tmp_path.glob("**/.studio-save-*"))
    assert client.get(url).json()["revision"] == opened["revision"]

    assert client.put(url, headers=WRITE, json=payload).status_code == 200
    digest = draft["source_sha256"]
    source_path = f"sources/{digest}.md"
    assert (tmp_path / source_path).read_text() == markdown
    assert (tmp_path / "source.md").read_bytes() == previous_source
    plan = compile_script("DEMO", tmp_path).plan
    dialogue, pause = plan["scenes"][0]["events"]
    assert dialogue["origin"]["path"] == source_path
    assert plan["input_hashes"][source_path] == digest
    assert pause["duration_ms"] == 125

    latest = client.get(url).json()
    (tmp_path / source_path).write_text(markdown + "\n")
    response = client.put(url, headers=WRITE, json={"revision": latest["revision"], "production": draft})
    assert response.status_code == 409
    assert client.get(url).json()["issues"][0]["path"] == ["body", "production", "source_sha256"]


def test_script_revision_checks_creation_concurrent_saves_and_manifest_changes(client, tmp_path):
    project_url, project = create_project(client)
    added = client.post(f"{project_url}/episodes", headers=WRITE, json={
        "revision": project["revision"], "id": "NEW", "title": "New episode",
    })
    assert added.status_code == 201
    url = f"{project_url}/episodes/NEW/script"
    opened = client.get(url).json()
    assert opened["yaml"] is None
    assert opened["production"]["scenes"] == []
    assert client.get(f"{project_url}/episodes/MISSING/script").status_code == 404

    def save(duration):
        draft = {**opened["production"], "scenes": [{
            "id": "main", "environment": "studio", "events": [{"id": "P1", "type": "pause", "duration_ms": duration}],
        }]}
        return client.put(url, headers=WRITE, json={"revision": opened["revision"], "production": draft})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, [500, 1000]))
    assert sorted(result.status_code for result in results) == [200, 409]
    latest = next(result.json() for result in results if result.is_success)
    assert client.get(url).json() == latest
    script = next(tmp_path.glob("project-*/episodes/NEW/production.yaml"))
    manifest = script.parents[2] / "project.yaml"
    original = script.read_bytes()
    with manifest.open("ab") as file:
        file.write(b"# Updated project configuration\n")
    response = client.put(url, headers=WRITE, json={
        "revision": latest["revision"], "production": latest["production"],
    })
    assert response.status_code == 409
    assert script.read_bytes() == original


def test_import_diagnostics_use_input_lines_and_leave_disk_untouched(client, tmp_path):
    url = demo_script_url(client, tmp_path)
    script = tmp_path / "production.yaml"
    original = script.read_bytes()
    response = client.post(f"{url}/import", headers=WRITE, json={
        "format": "markdown", "text": "# Opening\n\n**Unknown:** Hello.\n",
    })
    assert response.status_code == 422
    assert response.json()["error"]["fields"][0]["line"] == 3

    response = client.post(f"{url}/import", headers=WRITE, json={
        "format": "yaml", "text": "schema_version: 1\nschema_version: 2\n",
    })
    assert response.status_code == 422
    assert response.json()["error"]["fields"][0]["line"] == 2

    response = client.post(f"{url}/import", headers=WRITE, json={
        "format": "yaml", "text": original.decode().replace("episode: DEMO", "episode: ELSEWHERE"),
    })
    assert response.status_code == 200, response.text
    assert response.json()["production"]["episode"] == "DEMO"
    assert response.json()["issues"] == []
    assert script.read_bytes() == original

    script.write_text("scenes: [")
    malformed = client.get(url).json()
    assert malformed["production"] is None
    assert malformed["yaml"] == "scenes: ["
    assert malformed["issues"][0]["line"] == 1
