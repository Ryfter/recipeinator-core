import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from recipeinator import store
from recipeinator.store import StoreError, open_store


def _old_database(tmp_path: Path) -> Path:
    path = tmp_path / "r.db"
    with open_store(path):
        pass
    raw = sqlite3.connect(path)
    raw.execute("DROP TABLE guests")
    raw.execute("DROP TABLE agent_activity")
    raw.execute("DROP TABLE import_examples")
    raw.execute("DROP TABLE cookbooks")
    raw.execute("DROP TABLE IF EXISTS kroger_price_cache")
    raw.execute("DROP TABLE IF EXISTS kroger_item_choices")
    raw.execute("DROP TABLE IF EXISTS barcode_cache")
    raw.execute("DROP TABLE IF EXISTS pantry_events")
    raw.execute("PRAGMA user_version = 9")
    raw.commit()
    raw.close()
    return path


def _copies(tmp_path: Path) -> list[Path]:
    return sorted(tmp_path.glob("*.bak"))


def test_migrating_an_old_database_leaves_a_copy(tmp_path):
    path = _old_database(tmp_path)
    with open_store(path):
        pass
    [copy] = _copies(tmp_path)
    assert ".pre-v10-" in copy.name
    raw = sqlite3.connect(copy)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 9
    raw.close()


def test_new_database_makes_no_copy(tmp_path):
    with open_store(tmp_path / "new.db"):
        pass
    assert _copies(tmp_path) == []


def test_up_to_date_database_makes_no_copy(tmp_path):
    with open_store(tmp_path / "r.db"):
        pass
    with open_store(tmp_path / "r.db"):
        pass
    assert _copies(tmp_path) == []


def test_memory_database_makes_no_copy(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with open_store(":memory:"):
        pass
    assert list(tmp_path.iterdir()) == []


def test_only_three_copies_are_kept(tmp_path, monkeypatch):
    path = _old_database(tmp_path)
    start = datetime(2026, 12, 1)
    for number in range(5):
        monkeypatch.setattr(store, "_now", lambda number=number: start + timedelta(days=number))
        with open_store(path):
            pass
        raw = sqlite3.connect(path)
        raw.execute("DROP TABLE guests")
        raw.execute("DROP TABLE agent_activity")
        raw.execute("DROP TABLE import_examples")
        raw.execute("DROP TABLE cookbooks")
        raw.execute("DROP TABLE IF EXISTS kroger_price_cache")
        raw.execute("DROP TABLE IF EXISTS kroger_item_choices")
        raw.execute("DROP TABLE IF EXISTS barcode_cache")
        raw.execute("DROP TABLE IF EXISTS pantry_events")
        raw.execute("PRAGMA user_version = 9")
        raw.commit()
        raw.close()
        for copy in _copies(tmp_path):  # the files are made in the same second; order them by name
            stamp = copy.name.split("-")[-1].removesuffix(".bak")
            mtime = datetime.strptime(stamp, "%Y%m%d%H%M%S").timestamp()
            import os

            os.utime(copy, (mtime, mtime))
    names = [copy.name for copy in _copies(tmp_path)]
    assert len(names) == 3 and names[0].endswith("20261203000000.bak")


def test_copy_failure_stops_the_migration(tmp_path, monkeypatch):
    path = _old_database(tmp_path)

    def broken(*args, **kwargs):
        raise StoreError("disk full")

    monkeypatch.setattr(store, "_backup_before_migration", broken)
    with pytest.raises(StoreError):
        open_store(path)
    raw = sqlite3.connect(path)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 9
    raw.close()
