"""Shared demo workspace and offline ElevenLabs HTTP double."""

import json
import shutil
import sqlite3
from io import BytesIO
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from audiobook_engine import elevenlabs
from audiobook_engine.cli import app

DEMO = Path(__file__).resolve().parents[1] / "docs" / "examples"
KEY = "test-key-not-for-logs"
MODEL = "eleven_flash_v2_5"


def edit(root, filename, update):
    path = root / filename
    data = yaml.safe_load(path.read_bytes())
    update(data)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def edit_project(root, update):
    edit(root, "project.yaml", update)


def edit_event(root, cue, **fields):
    def update(production):
        next(event for event in production["scenes"][0]["events"] if event["id"] == cue).update(fields)

    edit(root, "production.yaml", update)


def run(root, *args):
    return CliRunner().invoke(app, ["--project", str(root), *args])


def records(root, sql):
    with sqlite3.connect(root / ".audiobook" / "state.sqlite3") as database:
        return database.execute(sql).fetchall()


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "project"
    shutil.copytree(DEMO, root, ignore=shutil.ignore_patterns("output", ".audiobook"))
    monkeypatch.setenv("ELEVENLABS_API_KEY", KEY)

    def configure(project):
        project["mode"] = "automatic"
        project["synthesis"] = {
            "provider": "elevenlabs", "model": MODEL, "request_format": "wav_24000",
            "rates": {MODEL: {
                "as_of": "2026-12-01", "credits_per_character": "0.5",
                "price": {"currency": "PLN", "per_credit": "0.01"},
            }},
            "voice_settings": {"speed": 1.0, "stability": 0.4},
        }
        project["budget"] = {"episode_max_credits": {"DEMO": 100}, "max_variants_per_line": 3}
        for character, settings in project["cast"].items():
            settings["voice"] = f"voice_{character}"

    edit_project(root, configure)
    return root


class FakeService:
    def __init__(self, audio):
        self.audio = audio
        self.requests = []
        self.status = 200
        self.reported = "match"
        self.request_id = "provider-123"
        self.on_request = None

    def connection(self, host, *, timeout):
        assert host == "api.elevenlabs.io" and timeout > 0
        service = self

        class Connection:
            def request(self, method, path, *, body, headers):
                assert method == "POST"
                assert headers["xi-api-key"] == KEY
                self.payload = json.loads(body)
                service.requests.append((path, self.payload))
                if service.on_request:
                    service.on_request()

            def getresponse(self):
                assert self.payload
                reported = service.reported
                if reported == "match":
                    reported = str((len(self.payload["text"]) + 1) // 2)

                class Response(BytesIO):
                    status = service.status

                    def getheader(self, name, default=None):
                        return {
                            "character-cost": reported,
                            "request-id": service.request_id,
                            "Content-Length": str(len(service.audio)),
                        }.get(name, default)

                return Response(service.audio)

            def close(self):
                pass

        return Connection()


@pytest.fixture
def service(workspace, monkeypatch):
    wav = (workspace / "overrides" / "F001.wav").read_bytes()
    fake = FakeService(wav)
    monkeypatch.setattr(elevenlabs.http.client, "HTTPSConnection", fake.connection)
    return fake
