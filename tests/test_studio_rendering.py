from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient

from audiobook_engine.studio import rendering
from audiobook_engine.studio.server import create_app
from paid_support import edit_project, records, workspace
from test_studio import API, ORIGIN, WRITE


@pytest.fixture
def studio(workspace):
    edit_project(workspace, lambda project: project.update(mode="manual"))
    with TestClient(create_app(workspace), base_url=ORIGIN) as client:
        project = client.get(f"{API}/projects").json()["projects"][0]["id"]
        episode = f"{API}/projects/{project}/episodes/DEMO"
        revision = client.get(f"{episode}/script").json()["revision"]
        yield client, f"{episode}/renders", revision


def test_render_job_is_persisted_deduplicated_and_cancellable(studio, workspace, monkeypatch):
    client, route, revision = studio
    original = rendering.schedule_episode
    entered, finish = Event(), Event()

    def schedule(*args, **kwargs):
        entered.set()
        assert finish.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(rendering, "schedule_episode", schedule)
    payload = {"revision": revision, "kind": "scene", "scene_id": "opening"}
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(client.post, route, headers=WRITE, json=payload)
        try:
            assert entered.wait(10)
            current, = client.get(route).json()
            job_id = current["id"]
            assert (current["status"], current["phase"]) == ("running", "Checking media")
            duplicate = client.post(route, headers=WRITE, json=payload)
            assert duplicate.status_code == 202 and duplicate.json()["id"] == job_id
            cancel = client.post(f"{route}/{job_id}/cancel", headers=WRITE, json={})
            assert cancel.json()["status"] == "cancelling"
            before = records(workspace, "SELECT id, sha256 FROM takes ORDER BY id")
        finally:
            finish.set()
        assert future.result().status_code == 202
    job, = client.get(route).json()
    assert job["status"] == "cancelled" and not job["files"]
    assert records(workspace, "SELECT id, sha256 FROM takes ORDER BY id") == before

    retry = client.post(route, headers=WRITE, json=payload)
    assert retry.status_code == 202 and retry.json()["id"] != job_id
    ready = client.get(route).json()[0]
    assert ready["status"] == "completed" and not ready["outdated"]
    artifact = f"{route}/{ready['id']}/files/preview.wav"
    assert client.get(artifact, headers={"Range": "bytes=0-31"}).status_code == 206
    assert client.post(route, headers=WRITE, json=payload).json()["id"] == ready["id"]

    # Observing an updated override can emit a one-time warning. The newly
    # rendered performance stays current once that diagnostic has cleared.
    (workspace / "overrides/F001.wav").write_bytes((workspace / "overrides/L001.wav").read_bytes())
    updated = client.post(route, headers=WRITE, json=payload).json()
    latest, previous, _ = client.get(route).json()
    assert latest["id"] == updated["id"] and not latest["outdated"]
    assert previous["id"] == ready["id"] and previous["outdated"]

    # A missing replacement invalidates the preview, and an aliased artifact cannot be served.
    (workspace / "media/footsteps.wav").unlink()
    assert client.get(route).json()[0]["outdated"]
    preview_path = workspace / "output" / ".studio-renders" / ready["id"] / "preview.wav"
    preview_path.unlink()
    preview_path.symlink_to(workspace / "project.yaml")
    assert client.get(artifact).status_code == 422


def test_render_fails_if_media_changes_after_job_was_submitted(studio, workspace, monkeypatch):
    client, route, revision = studio
    original = rendering.schedule_episode

    def replace_before_scheduling(*args, **kwargs):
        path = workspace / "media/footsteps.wav"
        path.write_bytes((workspace / "media/biuro_intro.wav").read_bytes())
        return original(*args, **kwargs)

    monkeypatch.setattr(rendering, "schedule_episode", replace_before_scheduling)
    response = client.post(route, headers=WRITE, json={"revision": revision, "kind": "episode"})
    assert response.status_code == 202
    job, = client.get(route).json()
    assert job["status"] == "failed"
    assert "FX01: media changed during rendering" in job["message"]
    assert not job["files"]
