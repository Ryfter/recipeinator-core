"""Things in the kitchen with a use-by date, soonest first."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

_KEY = "use_by"
_MAX = 200
SOON_DAYS = 3


def entries(store: Any, today: date | None = None) -> list[dict[str, Any]]:
    today = today or date.today()
    try:
        raw = json.loads(store.get_setting(_KEY) or "[]")
        found = [(str(row["item"]), date.fromisoformat(row["day"])) for row in raw]
    except (ValueError, KeyError, TypeError):
        return []
    result = []
    for item, day in sorted(found, key=lambda pair: (pair[1], pair[0].casefold())):
        left = (day - today).days
        when = "past its date" if left < 0 else "today" if left == 0 else "tomorrow" if left == 1 else f"in {left} days"
        result.append({"item": item, "day": day.isoformat(), "days_left": left, "when": when, "soon": left <= SOON_DAYS})
    return result


def _save(store: Any, rows: list[dict[str, Any]]) -> None:
    store.set_setting(_KEY, json.dumps([{"item": row["item"], "day": row["day"]} for row in rows[:_MAX]]))


def add(store: Any, item: str, day: str) -> None:
    """Record or replace an item's date. Raises ``ValueError`` with a sentence for the person."""
    item = " ".join(item.split())[:80]
    if not item:
        raise ValueError("Say what the item is.")
    try:
        clean = date.fromisoformat(day.strip()).isoformat()
    except ValueError:
        raise ValueError("Give the date like 2026-12-31.") from None
    others = [row for row in entries(store) if row["item"].casefold() != item.casefold()]
    if len(others) >= _MAX:
        raise ValueError("The list is full. Remove something first.")
    _save(store, [{"item": item, "day": clean}, *others])


def remove(store: Any, item: str) -> bool:
    rows = entries(store)
    kept = [row for row in rows if row["item"].casefold() != item.strip().casefold()]
    _save(store, kept)
    return len(kept) != len(rows)
