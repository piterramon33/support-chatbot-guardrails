"""Chat metrics and handoff tickets in one SQLite file.

Stored per turn: what the bot did, which guard fired and how long it took. Message text
is never written here. A ticket stores the handoff summary, built from messages that
were already stripped of card numbers and passwords.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    created_at TEXT NOT NULL,          -- ISO 8601, UTC
    action TEXT NOT NULL,              -- answer | refuse | handoff
    verdict TEXT NOT NULL,             -- input guard verdict
    output_blocked INTEGER NOT NULL,   -- 1 when the output guard withheld a draft
    latency_ms REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    reason TEXT NOT NULL,
    summary TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS turns_by_session ON turns (session_id, id);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def percentile(values: list[float], share: float) -> float:
    """Nearest-rank percentile; 0.0 for an empty list."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, -(-len(ordered) * share // 1))  # ceil without importing math
    return ordered[int(rank) - 1]


class Tracker:
    def __init__(self, path: Path | None = None) -> None:
        if path is not None:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path) if path else ":memory:", check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock, self._db:
            self._db.executescript(_SCHEMA)

    def record_turn(
        self, session_id: str, action: str, verdict: str, output_blocked: bool, latency_ms: float
    ) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO turns (session_id, created_at, action, verdict, output_blocked, latency_ms)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (session_id, _now(), action, verdict, int(output_blocked), latency_ms),
            )

    def create_ticket(self, session_id: str, reason: str, summary: str) -> str:
        with self._lock, self._db:
            cursor = self._db.execute(
                "INSERT INTO tickets (session_id, created_at, reason, summary) VALUES (?, ?, ?, ?)",
                (session_id, _now(), reason, summary),
            )
        return f"LB-{cursor.lastrowid:06d}"

    def metrics(self) -> dict:
        with self._lock:
            rows = self._db.execute(
                "SELECT session_id, action, verdict, output_blocked, latency_ms FROM turns ORDER BY id"
            ).fetchall()
            tickets = self._db.execute("SELECT COUNT(*) FROM tickets").fetchone()[0]
        last_action: dict[str, str] = {}
        refusals: dict[str, int] = {}
        for session_id, action, verdict, _, _ in rows:
            last_action[session_id] = action
            if action == "refuse":
                refusals[verdict] = refusals.get(verdict, 0) + 1
        chats = len(last_action)
        ended_in_handoff = sum(1 for action in last_action.values() if action == "handoff")
        latencies = [row[4] for row in rows]
        return {
            "chats": chats,
            "turns": len(rows),
            "chats_ended_in_handoff": ended_in_handoff,
            "handoff_rate": round(ended_in_handoff / chats, 4) if chats else 0.0,
            "tickets_created": tickets,
            "answers": sum(1 for row in rows if row[1] == "answer"),
            "refusals": sum(refusals.values()),
            "refusals_by_verdict": refusals,
            "blocked_outputs": sum(row[3] for row in rows),
            "latency_ms": {
                "p50": round(percentile(latencies, 0.50), 1),
                "p95": round(percentile(latencies, 0.95), 1),
            },
        }

    def close(self) -> None:
        with self._lock:
            self._db.close()
