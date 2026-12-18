"""Transactional request reservations and usage records in the take database."""

import sqlite3
from dataclasses import dataclass

SPEND_SCHEMA = (
    """CREATE TABLE synthesis_spend (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        episode TEXT NOT NULL,
        line_id TEXT NOT NULL,
        fingerprint TEXT NOT NULL,
        request_json TEXT NOT NULL,
        estimated_credits INTEGER NOT NULL CHECK (estimated_credits > 0),
        rate_date TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'reserved' CHECK (status IN ('reserved', 'submitted', 'settled')),
        submitted_at TEXT,
        reported_credits INTEGER CHECK (reported_credits >= 0),
        provider_request_id TEXT,
        settled_credits INTEGER CHECK (settled_credits >= 0),
        settled_at TEXT,
        take_id INTEGER REFERENCES takes (id),
        CHECK ((status = 'settled') = (settled_credits IS NOT NULL))
    )""",
    "CREATE INDEX synthesis_spend_episode ON synthesis_spend (episode)",
    "CREATE INDEX synthesis_spend_unresolved ON synthesis_spend (status) WHERE status = 'submitted'",
)


@dataclass(frozen=True)
class SpendTotals:
    reported_credits: int
    settled_credits: int
    held_credits: int
    estimated_credits: int = 0

    def remaining(self, budget: int | None) -> int | None:
        if budget is None:
            return None
        return max(0, budget - self.settled_credits - self.held_credits)


@dataclass(frozen=True)
class SpendRequest:
    id: int
    episode: str
    line_id: str
    fingerprint: str
    request_json: str
    estimated_credits: int
    submitted_at: str
    reported_credits: int | None
    provider_request_id: str | None
    take_id: int | None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "SpendRequest":
        return cls(**{field: row[field] for field in cls.__dataclass_fields__})


class SpendLedger:
    def __init__(self, database: sqlite3.Connection) -> None:
        self._db = database

    def totals(self, episode: str) -> SpendTotals:
        rows = self._db.execute(
            """SELECT estimated_credits, reported_credits, settled_credits
            FROM synthesis_spend WHERE episode = ?""",
            (episode,),
        )
        reported = settled = held = estimated = 0
        for estimate, report, final in rows:
            estimated += estimate
            reported += report or 0
            if final is None:
                held += max(estimate, report or 0)
            else:
                settled += final
        return SpendTotals(reported, settled, held, estimated)

    def unresolved(self, episode: str | None = None) -> tuple[SpendRequest, ...]:
        sql = "SELECT * FROM synthesis_spend WHERE status = 'submitted'"
        params = ()
        if episode is not None:
            sql += " AND episode = ?"
            params = (episode,)
        rows = self._db.execute(sql + " ORDER BY id", params)
        return tuple(SpendRequest.from_row(row) for row in rows)

    def reserve(
        self, episode: str, line_id: str, fingerprint: str, request_json: str, credits: int, rate_date: str,
    ) -> int:
        cursor = self._db.execute(
            """INSERT INTO synthesis_spend (episode, line_id, fingerprint, request_json, estimated_credits, rate_date)
            VALUES (?, ?, ?, ?, ?, ?)""",
            (episode, line_id, fingerprint, request_json, credits, rate_date),
        )
        return cursor.lastrowid

    def discard_unsent(self) -> None:
        self._db.execute("DELETE FROM synthesis_spend WHERE status = 'reserved'")

    def submit(self, request_id: int) -> SpendRequest:
        cursor = self._db.execute(
            """UPDATE synthesis_spend SET status = 'submitted', submitted_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status = 'reserved'""",
            (request_id,),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("The paid request has no active reservation.")
        return SpendRequest.from_row(self._db.execute(
            "SELECT * FROM synthesis_spend WHERE id = ?", (request_id,),
        ).fetchone())

    def record_response(self, request_id: int, credits: int | None, provider_request_id: str | None) -> None:
        self._db.execute(
            "UPDATE synthesis_spend SET reported_credits = ?, provider_request_id = ? WHERE id = ?",
            (credits, provider_request_id, request_id),
        )

    def save_result(self, request_id: int, take_id: int | None, settled_credits: int | None) -> None:
        self._db.execute(
            """UPDATE synthesis_spend SET take_id = ?, settled_credits = ?,
            status = CASE WHEN ? IS NULL THEN 'submitted' ELSE 'settled' END,
            settled_at = CASE WHEN ? IS NOT NULL THEN CURRENT_TIMESTAMP END WHERE id = ?""",
            (take_id, settled_credits, settled_credits, settled_credits, request_id),
        )
