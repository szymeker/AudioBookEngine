import json
import shutil
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Event

import pytest
import soundfile as sf
import yaml
from typer.testing import CliRunner

from audiobook_engine import elevenlabs
from audiobook_engine.cli import app
from audiobook_engine.compiler import compile_script
from audiobook_engine.paid_synthesis import run_paid_synthesis
from audiobook_engine.take_library import TakeError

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


def test_estimate_and_build_are_offline_and_report_missing_recordings(workspace, service, monkeypatch):
    monkeypatch.delenv("ELEVENLABS_API_KEY")
    edit_event(workspace, "L001", required_recording=True)
    (workspace / "overrides" / "L001.wav").unlink()
    result = run(workspace, "estimate", "DEMO")
    assert result.exit_code == 0, result.output
    assert "20 characters across 1 request" in result.output
    assert "2026-12-01" in result.output and "Estimated credits: 10" in result.output
    assert "Estimated cost: 0.10 PLN" in result.output
    assert "Missing recordings (1): L001" in result.output
    assert "Provider-reported usage to date: 0" in result.output
    assert run(workspace, "generate", "DEMO").stdout == result.stdout
    retake = run(workspace, "retake", "DEMO", "F001", "--variants", "3")
    assert "Estimated credits: 30" in retake.output
    build = run(workspace, "build", "DEMO")
    assert build.exit_code == 1 and "Estimated credits: 10" in build.output
    assert not service.requests
    assert not records(workspace, "SELECT id FROM synthesis_spend")


@pytest.mark.parametrize(("update", "args", "message"), [
    (lambda p: p["synthesis"].pop("rates"), ("generate", "DEMO", "--max-credits", "100"), "dated rate"),
    (lambda p: p.pop("budget"), ("generate", "DEMO", "--max-credits", "100"), "episode credit cap"),
    (lambda p: p["budget"].pop("max_variants_per_line"), ("generate", "DEMO", "--max-credits", "100"), "max_variants"),
    (lambda p: None, ("generate", "DEMO", "--max-credits", "10"), "run cap 10"),
    (lambda p: p["budget"]["episode_max_credits"].update(DEMO=15),
     ("generate", "DEMO", "--max-credits", "100"), "episode remaining 15"),
    (lambda p: None, ("retake", "DEMO", "F001", "--variants", "4", "--max-credits", "100"), "variants exceed"),
])
def test_rejected_batches_spend_nothing(workspace, service, update, args, message):
    edit_project(workspace, update)
    result = run(workspace, *args)
    assert result.exit_code == 1 and message in result.output
    assert not service.requests
    assert not records(workspace, "SELECT id FROM synthesis_spend")


def test_generation_filters_character_and_retakes_preserve_approval(workspace, service):
    edit_event(workspace, "F001", context={"next_text": "Tak."}, voice_settings={"speed": 1.1})
    edit_event(workspace, "L001", required_recording=True)
    (workspace / "overrides" / "L001.wav").unlink()
    result = run(workspace, "generate", "DEMO", "--character", "funia", "--max-credits", "10")
    assert result.exit_code == 0, result.output
    assert service.requests == [("/v1/text-to-speech/voice_funia?output_format=wav_24000", {
        "text": "Jak brzmią te kroki?", "model_id": MODEL, "language_code": "pl",
        "voice_settings": {"speed": 1.1, "stability": 0.4}, "next_text": "Tak.",
    })]
    assert run(workspace, "approve", "DEMO", "F001").exit_code == 0
    before = records(workspace, "SELECT selected_id, approved_at FROM line_state WHERE line_id = 'F001'")
    retake = run(workspace, "retake", "DEMO", "F001", "--variants", "3", "--max-credits", "30")
    assert retake.exit_code == 0, retake.output
    assert retake.output.count("Generated take") == 3
    assert "Provider-reported usage for this run: 30 credits" in retake.output
    assert len(service.requests) == 4
    assert records(workspace, "SELECT selected_id, approved_at FROM line_state WHERE line_id = 'F001'") == before
    assert records(workspace, "SELECT status, estimated_credits, reported_credits, settled_credits FROM synthesis_spend") == [
        ("settled", 10, 10, 10),
    ] * 4
    sha = sha256(service.audio).hexdigest()
    assert (workspace / ".audiobook" / "takes" / f"{sha}.wav").read_bytes() == service.audio
    assert "Cache hits (1): F001" in run(workspace, "estimate", "DEMO").output

    result = run(workspace, "retake", "DEMO", "L001", "--max-credits", "100")
    assert result.exit_code == 1 and "requires a local recording" in result.output
    edit_project(workspace, lambda p: p["budget"]["episode_max_credits"].update(DEMO=45))
    result = run(workspace, "retake", "DEMO", "F001", "--max-credits", "100")
    assert result.exit_code == 1 and "episode remaining 5" in result.output
    assert len(service.requests) == 4


def test_identical_requests_coalesce_and_mix_edits_reuse_cache(workspace, service):
    def duplicate(production):
        events = production["scenes"][0]["events"]
        duplicated = deepcopy(next(event for event in events if event["id"] == "F001"))
        events.append(dict(duplicated, id="F002"))

    edit(workspace, "production.yaml", duplicate)
    estimate = run(workspace, "estimate", "DEMO")
    assert "across 2 requests" in estimate.output and "Shared planned requests (1): F002" in estimate.output
    generated = run(workspace, "generate", "DEMO", "--max-credits", "16")
    assert generated.exit_code == 0, generated.output
    assert len(service.requests) == 2
    edit_event(workspace, "F002", gain_db=-2, pause_after_ms=550)
    rerun = run(workspace, "generate", "DEMO", "--max-credits", "16")
    assert "Cache hits (3): F001, L001, F002" in rerun.output
    assert len(service.requests) == 2
    edit_event(workspace, "F002", text="Czy to kroki?")
    assert run(workspace, "generate", "DEMO", "--max-credits", "16").exit_code == 0
    assert len(service.requests) == 3


def test_missing_credentials_prevent_reservation(workspace, service, monkeypatch):
    monkeypatch.delenv("ELEVENLABS_API_KEY")
    result = run(workspace, "generate", "DEMO", "--max-credits", "100")
    assert result.exit_code == 1 and "Set ELEVENLABS_API_KEY" in result.output
    assert not service.requests and not records(workspace, "SELECT id FROM synthesis_spend")


def test_mp3_provider_audio_is_stored_as_wav(workspace, service):
    samples, _ = sf.read(BytesIO(service.audio))
    with BytesIO() as audio:
        sf.write(audio, samples, 44_100, format="MP3")
        service.audio = audio.getvalue()
    edit_project(workspace, lambda p: p["synthesis"].update(request_format="mp3_44100_128"))
    result = run(workspace, "generate", "DEMO", "--character", "funia", "--max-credits", "10")
    assert result.exit_code == 0, result.output
    assert service.requests[0][0].endswith("output_format=mp3_44100_128")
    sha, = records(workspace, "SELECT sha256 FROM takes WHERE origin = 'synthesis'")[0]
    take = sf.info(workspace / ".audiobook" / "takes" / f"{sha}.wav")
    assert take.format == "WAV" and take.samplerate == 44_100 and take.frames > 0


@pytest.mark.parametrize(("failure", "message", "saved"), [
    ("overage", "Provider reported 13 credits", True),
    ("unknown", "Provider reported no credit usage", True),
    ("audio", "Invalid synthesis audio", False),
    ("truncated", "WAV response is truncated", False),
    ("http", "HTTP 500", False),
    ("timeout", "connection failed", False),
])
def test_uncertain_or_discrepant_request_stops_batch_and_redacts_credentials(workspace, service, failure, message, saved):
    if failure == "overage":
        service.reported = "13"
    elif failure == "unknown":
        service.reported = ""
    elif failure == "audio":
        service.audio = b"invalid WAV"
    elif failure == "truncated":
        service.audio = service.audio[:-200]
    elif failure == "http":
        service.status = 500
        service.audio = KEY.encode()
        service.request_id = KEY
    else:
        def timeout():
            raise TimeoutError(KEY)
        service.on_request = timeout

    result = run(workspace, "generate", "DEMO", "--max-credits", "100")
    assert result.exit_code == 1 and message in result.output
    retry = run(workspace, "generate", "DEMO", "--max-credits", "100")
    assert retry.exit_code == 1 and "DEMO request 1" in retry.output
    pending = run(workspace, "reconcile", "DEMO")
    assert "Request 1 for F001" in pending.output
    assert all(KEY not in item.output for item in (result, retry, pending))
    assert len(service.requests) == 1
    assert records(workspace, "SELECT status, take_id IS NOT NULL FROM synthesis_spend") == [("submitted", saved)]
    assert records(workspace, "SELECT count(*) FROM takes WHERE origin = 'synthesis'") == [(int(saved),)]
    confirmed = run(workspace, "reconcile", "DEMO", "1", "--confirmed-credits", "13")
    assert confirmed.exit_code == 0, confirmed.output
    estimate = run(workspace, "estimate", "DEMO")
    assert "Settled: 13 credits. Held: 0 credits." in estimate.output


def test_crash_after_post_keeps_reservation_and_can_resume_with_recovered_wav(workspace, service):
    crash = subprocess.run(
        [sys.executable, "-c", """
import os
import sqlite3
import sys
from pathlib import Path
from audiobook_engine import elevenlabs
from audiobook_engine.compiler import compile_script
from audiobook_engine.paid_synthesis import run_paid_synthesis

root = Path(sys.argv[1])

class CrashingService:
    def __init__(self, *args, **kwargs):
        pass

    def request(self, method, path, **kwargs):
        assert method == "POST"
        with sqlite3.connect(root / ".audiobook/state.sqlite3") as database:
            assert database.execute("SELECT status FROM synthesis_spend ORDER BY id").fetchall() == [
                ("submitted",), ("reserved",),
            ]
        (root / "submitted").write_text(path)
        os._exit(73)

elevenlabs.http.client.HTTPSConnection = CrashingService
run_paid_synthesis(compile_script("DEMO", root), max_credits=100)
""", str(workspace)],
        capture_output=True, text=True, timeout=15,
    )
    assert crash.returncode == 73, crash.stderr
    assert "voice_funia" in (workspace / "submitted").read_text()
    retry = run(workspace, "generate", "DEMO", "--max-credits", "100")
    assert retry.exit_code == 1 and "request 1" in retry.output
    assert not service.requests
    assert records(workspace, "SELECT status FROM synthesis_spend") == [("submitted",)]

    recovered = run(
        workspace, "reconcile", "DEMO", "1", "--confirmed-credits", "10", "--audio",
        str(workspace / "overrides" / "F001.wav"),
    )
    assert recovered.exit_code == 0, recovered.output
    retry = run(workspace, "generate", "DEMO", "--max-credits", "100")
    assert retry.exit_code == 0, retry.output
    assert len(service.requests) == 1 and "voice_leon" in service.requests[0][0]


def test_simultaneous_paid_runs_cannot_submit_same_work(workspace, service):
    entered = Event()
    release = Event()

    def hold():
        entered.set()
        assert release.wait(5)

    service.on_request = hold
    compilation = compile_script("DEMO", workspace)
    with ThreadPoolExecutor() as pool:
        first = pool.submit(run_paid_synthesis, compilation, max_credits=100, character="funia")
        try:
            assert entered.wait(5)
            with pytest.raises(TakeError, match="operation is running"):
                run_paid_synthesis(compilation, max_credits=100, character="funia")
        finally:
            release.set()
        assert len(first.result().takes) == 1
    assert len(service.requests) == 1


def test_v1_take_library_migrates_without_changing_existing_take_ids(workspace):
    edit_project(workspace, lambda p: p.update(mode="hybrid"))
    selected = run(workspace, "approve", "DEMO", "F001")
    assert selected.exit_code == 0, selected.output
    before = records(workspace, "SELECT selected_id, approved_at FROM line_state WHERE line_id = 'F001'")
    with sqlite3.connect(workspace / ".audiobook" / "state.sqlite3") as database:
        database.execute("DROP TABLE synthesis_spend")
        database.execute("PRAGMA user_version = 1")
    estimate = run(workspace, "estimate", "DEMO")
    assert estimate.exit_code == 0, estimate.output
    assert "Local recordings (2)" in estimate.output
    assert records(workspace, "SELECT selected_id, approved_at FROM line_state WHERE line_id = 'F001'") == before
    assert records(workspace, "PRAGMA user_version") == [(2,)]
