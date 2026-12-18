"""Persist single-use Studio synthesis reviews in the project take database."""

import sqlite3
from dataclasses import dataclass

CREATE_JOBS = """CREATE TABLE studio_synthesis (
    id TEXT PRIMARY KEY, episode TEXT NOT NULL, revision TEXT NOT NULL,
    line_id TEXT, variants INTEGER NOT NULL, signature TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'review', message TEXT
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
