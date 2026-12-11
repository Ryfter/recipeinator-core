"""A short log of the changes agents made, so a person can see what happened."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

MAX_ROWS = 2000
MAX_SUMMARY = 200


@dataclass(frozen=True)
class Activity:
    id: int
    at: str
    channel: str
    actor: str
    operation: str
    summary: str
    ok: bool


def _connection(store: Any) -> sqlite3.Connection:
    conn = getattr(store, "_conn", None)
    if conn is not None:
        return conn
    if isinstance(store, sqlite3.Connection):
        return store
    if hasattr(store, "execute"):
        return store
    raise TypeError("activity functions require a Store")


def _summary(arguments: Mapping[str, Any]) -> str:
    return ", ".join(f"{key}={value}" for key, value in arguments.items())[:MAX_SUMMARY]


def record(
    store: Any,
    *,
    channel: str,
    actor: str,
    operation: str,
    arguments: Mapping[str, Any],
    ok: bool,
    now: datetime | None = None,
) -> None:
    """Add one row, then drop the oldest rows beyond MAX_ROWS."""
    moment = now or datetime.now(timezone.utc)
    conn = _connection(store)
    conn.execute(
        "INSERT INTO agent_activity (at, channel, actor, operation, summary, ok) VALUES (?, ?, ?, ?, ?, ?)",
        (moment.isoformat(timespec="seconds"), channel, actor, operation, _summary(arguments), 1 if ok else 0),
    )
    conn.execute(
        "DELETE FROM agent_activity WHERE id <= (SELECT MAX(id) FROM agent_activity) - ?",
        (MAX_ROWS,),
    )
    if conn.in_transaction:
        conn.commit()


def recent(store: Any, limit: int = 100) -> list[Activity]:
    """Newest first."""
    rows = _connection(store).execute(
        "SELECT id, at, channel, actor, operation, summary, ok FROM agent_activity ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [Activity(r[0], r[1], r[2], r[3], r[4], r[5], bool(r[6])) for r in rows]
