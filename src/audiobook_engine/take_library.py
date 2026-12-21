"""SQLite metadata and an immutable, checksum-addressed WAV store."""

import os
import re
import sqlite3
import stat
from contextlib import closing, contextmanager
from dataclasses import dataclass
from hashlib import file_digest, sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

import soundfile as sf

from audiobook_engine.audio import AudioError, read_samples
from audiobook_engine.spend import SPEND_SCHEMA, SpendLedger
from audiobook_engine.studio.job_store import CREATE_JOBS, CREATE_RENDER_JOBS, RenderJobs, StudioJobs


class TakeError(Exception):
    """The take library cannot complete the requested operation."""


@dataclass(frozen=True)
class Take:
    id: int
    episode: str
    line_id: str
    origin: str
    fingerprint: str
    sha256: str
    request_json: str | None
    label: str | None = None

    @property
    def path(self) -> Path:
        if not re.fullmatch(r"[a-f0-9]{64}", self.sha256):
            raise TakeError(f"Corrupt take {self.id}: invalid checksum.")
        return Path(".audiobook", "takes", f"{self.sha256}.wav")

    def media(self) -> dict:
        details = {"id": self.id, "origin": self.origin, "path": self.path.as_posix(), "sha256": self.sha256}
        if self.request_json is not None:
            details["request_fingerprint"] = self.fingerprint
        return details


@dataclass(frozen=True)
class LineState:
    selected_id: int | None = None
    approved_at: str | None = None
    override_id: int | None = None
    prefer_selected: bool = False


_SCHEMA = (
    """CREATE TABLE takes (
        id INTEGER PRIMARY KEY,
        episode TEXT NOT NULL,
        line_id TEXT NOT NULL,
        origin TEXT NOT NULL CHECK (origin IN ('override', 'synthesis')),
        fingerprint TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        request_json TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    "CREATE INDEX synthesis_cache ON takes (fingerprint, id) WHERE origin = 'synthesis'",
    "CREATE INDEX line_takes ON takes (episode, line_id)",
    """CREATE TABLE line_state (
        episode TEXT NOT NULL,
        line_id TEXT NOT NULL,
        selected_id INTEGER REFERENCES takes (id),
        approved_at TEXT,
        override_id INTEGER REFERENCES takes (id),
        CHECK (approved_at IS NULL OR selected_id IS NOT NULL),
        PRIMARY KEY (episode, line_id)
    )""",
)


class TakeLibrary:
    def __init__(self, root: Path, database: sqlite3.Connection) -> None:
        self.root = root
        self._db = database
        self.spend = SpendLedger(database)
        self.studio_jobs = StudioJobs(database)
        self.render_jobs = RenderJobs(database)
        self.video_jobs = RenderJobs(database, video=True)

    @classmethod
    @contextmanager
    def open(cls, root: Path):
        state_dir = root / ".audiobook"
        state_dir.mkdir(exist_ok=True)
        path = state_dir / "state.sqlite3"
        try:
            with closing(sqlite3.connect(path, timeout=30)) as database, database:
                database.row_factory = sqlite3.Row
                database.execute("PRAGMA foreign_keys = ON")
                database.execute("BEGIN IMMEDIATE")
                version = database.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    for statement in _SCHEMA:
                        database.execute(statement)
                if version in (0, 1):
                    for statement in SPEND_SCHEMA:
                        database.execute(statement)
                if version in (0, 1, 2):
                    database.execute("ALTER TABLE takes ADD COLUMN label TEXT")
                    database.execute("ALTER TABLE line_state ADD COLUMN prefer_selected INTEGER NOT NULL DEFAULT 0")
                    database.execute(CREATE_JOBS)
                if version in (0, 1, 2, 3):
                    database.execute(CREATE_RENDER_JOBS)
                    database.execute("PRAGMA user_version = 4")
                elif version != 4:
                    raise TakeError(f"Unsupported take library version {version} in {path}.")
                yield cls(root, database)
        except sqlite3.Error as exc:
            raise TakeError(f"Could not use take library {path}: {exc}") from exc

    def get(self, take_id: int) -> Take | None:
        return self._find("id = ?", (take_id,))

    def cached(self, fingerprint: str) -> Take | None:
        return self._find("origin = 'synthesis' AND fingerprint = ?", (fingerprint,))

    def sound_effects(self) -> tuple[Take, ...]:
        """List generated effects across the project, including earlier prompt revisions."""
        rows = self._db.execute(
            "SELECT * FROM takes WHERE origin = 'synthesis' AND line_id GLOB 'sfx:*' ORDER BY id"
        )
        return tuple(self._take(row) for row in rows)

    def override(self, episode: str, line_id: str, checksum: str) -> Take | None:
        return self._find(
            "origin = 'override' AND episode = ? AND line_id = ? AND sha256 = ? AND label IS NULL",
            (episode, line_id, checksum),
        )

    def _find(self, condition: str, values: tuple) -> Take | None:
        row = self._db.execute(
            f"SELECT * FROM takes WHERE {condition} ORDER BY id LIMIT 1", values
        ).fetchone()
        return self._take(row) if row is not None else None

    @staticmethod
    def _take(row: sqlite3.Row) -> Take:
        return Take(**{field: row[field] for field in Take.__dataclass_fields__})

    def candidates(
        self, episode: str, line_id: str, fingerprint: str | None, selected_id: int | None,
    ) -> tuple[Take, ...]:
        rows = self._db.execute(
            """SELECT * FROM takes WHERE (episode = ? AND line_id = ?)
            OR (origin = 'synthesis' AND fingerprint = ?) OR id = ? ORDER BY id""",
            (episode, line_id, fingerprint, selected_id),
        )
        return tuple(self._take(row) for row in rows)

    def state(self, episode: str, line_id: str) -> LineState:
        row = self._db.execute(
            """SELECT selected_id, approved_at, override_id, prefer_selected
            FROM line_state WHERE episode = ? AND line_id = ?""",
            (episode, line_id),
        ).fetchone()
        return LineState(*row) if row is not None else LineState()

    def select(
        self, episode: str, line_id: str, take_id: int, *, approve: bool = False, prefer_selected: bool = False,
    ) -> None:
        self._db.execute(
            """INSERT INTO line_state (episode, line_id, selected_id, approved_at, prefer_selected)
            VALUES (?, ?, ?, CASE WHEN ? THEN CURRENT_TIMESTAMP END, ?)
            ON CONFLICT (episode, line_id) DO UPDATE SET
                selected_id = excluded.selected_id, approved_at = excluded.approved_at,
                prefer_selected = excluded.prefer_selected""",
            (episode, line_id, take_id, approve, prefer_selected),
        )

    def unlock(self, episode: str, line_id: str) -> None:
        self._db.execute(
            "UPDATE line_state SET approved_at = NULL WHERE episode = ? AND line_id = ?",
            (episode, line_id),
        )

    def observe_override(self, episode: str, line_id: str, take_id: int) -> None:
        self._db.execute(
            """INSERT INTO line_state (episode, line_id, override_id) VALUES (?, ?, ?)
            ON CONFLICT (episode, line_id) DO UPDATE SET override_id = excluded.override_id""",
            (episode, line_id, take_id),
        )

    def verify(self, take: Take) -> None:
        path = self.root / take.path
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as audio:
                if stat.S_ISREG(os.fstat(fd).st_mode) and file_digest(audio, "sha256").hexdigest() == take.sha256:
                    return
        except OSError as exc:
            raise TakeError(f"Corrupt take {take.id}: could not read {take.path}: {exc}") from exc
        raise TakeError(f"Corrupt take {take.id}: checksum mismatch for {take.path}.")

    def store(
        self, episode: str, line_id: str, origin: str, fingerprint: str, audio: bytes,
        *, request_json: str | None = None, label: str | None = None,
    ) -> Take:
        try:
            read_samples(BytesIO(audio), require_wav=True)
        except (AudioError, sf.SoundFileError) as exc:
            raise TakeError(f"Invalid {origin} audio: {exc}") from exc
        checksum = sha256(audio).hexdigest()
        cursor = self._db.execute(
            """INSERT INTO takes (episode, line_id, origin, fingerprint, sha256, request_json, label)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (episode, line_id, origin, fingerprint, checksum, request_json, label),
        )
        take = Take(cursor.lastrowid, episode, line_id, origin, fingerprint, checksum, request_json, label)
        # Publish complete bytes before the database transaction exposes their reference.
        # A rollback after publication leaves a reusable, unreferenced blob.
        destination = self.root / take.path
        try:
            destination.parent.mkdir(exist_ok=True)
            if not destination.exists():
                with NamedTemporaryFile(dir=destination.parent) as staged:
                    staged.write(audio)
                    staged.flush()
                    os.fsync(staged.fileno())
                    try:
                        os.link(staged.name, destination)
                    except FileExistsError:
                        pass
                directory = os.open(destination.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            self.verify(take)
        except (OSError, TakeError):
            self._db.execute("DELETE FROM takes WHERE id = ?", (take.id,))
            raise
        return take
