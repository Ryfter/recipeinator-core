"""Process-wide cache for expensive list-page answers that only change when the database file changes."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

T = TypeVar("T")

_lock = threading.Lock()
_entries: dict[tuple[str, str], tuple[tuple[int, int], object]] = {}


def db_stamp(db_path: Path | str) -> tuple[int, int] | None:
    """(st_mtime_ns, st_size) of the database file; None for ":memory:" or a missing file."""
    if str(db_path) == ":memory:":
        return None
    try:
        stat = Path(db_path).stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def cached(db_path: Path | str, key: str, compute: Callable[[], T]) -> T:
    """Return compute()'s result, recomputed only when db_stamp changes. Never caches when db_stamp is None."""
    stamp = db_stamp(db_path)
    if stamp is None:
        return compute()
    entry_key = (str(Path(db_path).resolve()), key)
    with _lock:
        entry = _entries.get(entry_key)
    if entry is not None and entry[0] == stamp:
        return entry[1]  # type: ignore[return-value]
    value = compute()
    with _lock:
        _entries[entry_key] = (stamp, value)
    return value


def clear() -> None:
    with _lock:
        _entries.clear()
