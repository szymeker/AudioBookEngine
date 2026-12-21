"""Persist Studio jobs in the project take database."""

import json
import sqlite3
from dataclasses import dataclass

CREATE_JOBS = """CREATE TABLE studio_synthesis (
    id TEXT PRIMARY KEY, episode TEXT NOT NULL, revision TEXT NOT NULL,
    line_id TEXT, variants INTEGER NOT NULL, signature TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'review', message TEXT
)"""

CREATE_RENDER_JOBS = """CREATE TABLE studio_renders (
    id TEXT PRIMARY KEY, episode TEXT NOT NULL, snapshot TEXT NOT NULL,
    kind TEXT NOT NULL, scene_id TEXT, status TEXT NOT NULL, phase TEXT NOT NULL,
    message TEXT, result TEXT NOT NULL DEFAULT '{}'
)"""


@dataclass(frozen=True)
class SynthesisJob:
    id: str
    episode: str
    revision: str
    line_id: str | None
    variants: int
    signature: str
    status: str = "review"
    message: str | None = None


class StudioJobs:
    def __init__(self, database: sqlite3.Connection):
        self.database = database

    def add(self, job: SynthesisJob) -> None:
        self.database.execute(
            "INSERT INTO studio_synthesis (id, episode, revision, line_id, variants, signature) VALUES (?, ?, ?, ?, ?, ?)",
            (job.id, job.episode, job.revision, job.line_id, job.variants, job.signature),
        )

    def get(self, episode: str, job_id: str) -> SynthesisJob | None:
        row = self.database.execute(
            "SELECT * FROM studio_synthesis WHERE episode = ? AND id = ?", (episode, job_id),
        ).fetchone()
        return SynthesisJob(**dict(row)) if row is not None else None

    def update(self, job_id: str, status: str, message: str | None = None) -> None:
        self.database.execute(
            "UPDATE studio_synthesis SET status = ?, message = ? WHERE id = ?", (status, message, job_id),
        )


@dataclass(frozen=True)
class RenderJob:
    id: str
    episode: str
    snapshot: str
    kind: str
    scene_id: str | None
    status: str
    phase: str
    message: str | None
    result: dict


class RenderJobs:
    def __init__(self, database: sqlite3.Connection, *, video: bool = False):
        self.database = database
        self.video = video

    def add(self, job_id: str, episode: str, snapshot: str, kind: str, scene_id: str | None) -> RenderJob:
        self.database.execute(
            """INSERT INTO studio_renders (id, episode, snapshot, kind, scene_id, status, phase)
               VALUES (?, ?, ?, ?, ?, 'queued', 'Queued')""",
            (job_id, episode, snapshot, kind, scene_id),
        )
        return self.get(episode, job_id)

    @staticmethod
    def _read(row: sqlite3.Row) -> RenderJob:
        values = dict(row)
        values["result"] = json.loads(values["result"])
        return RenderJob(**values)

    def get(self, episode: str, job_id: str) -> RenderJob | None:
        row = self.database.execute(
            "SELECT * FROM studio_renders WHERE episode = ? AND id = ? AND (kind GLOB 'video-*') = ?",
            (episode, job_id, self.video),
        ).fetchone()
        return self._read(row) if row is not None else None

    def list(self, episode: str) -> list[RenderJob]:
        rows = self.database.execute(
            """SELECT * FROM studio_renders WHERE episode = ? AND (kind GLOB 'video-*') = ?
               ORDER BY rowid DESC LIMIT 20""", (episode, self.video),
        )
        return [self._read(row) for row in rows]

    def active(self) -> RenderJob | None:
        row = self.database.execute(
            """SELECT * FROM studio_renders WHERE status IN ('queued', 'running', 'cancelling')
               AND (kind GLOB 'video-*') = ?""", (self.video,),
        ).fetchone()
        return self._read(row) if row is not None else None

    def update(
        self, job_id: str, status: str, phase: str, message: str | None = None, result: dict | None = None,
    ) -> None:
        self.database.execute(
            "UPDATE studio_renders SET status = ?, phase = ?, message = ?, result = ? WHERE id = ?",
            (status, phase, message, json.dumps(result or {}), job_id),
        )
