"""Tests for the database-stamp cache behind the main list page."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import recipeinator.web as web
from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app, listcache


@pytest.fixture(autouse=True)
def _clear_cache():
    listcache.clear()
    yield
    listcache.clear()


def _recipe(recipe_id: str, title: str, picture: str | None = None) -> str:
    return render_markdown(
        Recipe(
            title=title,
            recipe_id=recipe_id,
            info={"Recipe ID": recipe_id, "Status": "Untested"},
            ingredients=[Ingredient("1", "cup", "red lentils", None)],
            instructions=["Simmer until tender."],
            picture=picture,
        )
    )


def _add(db: Path, recipe_id: str, title: str, picture: str | None = None) -> None:
    with open_store(db) as st:
        st.add_markdown(_recipe(recipe_id, title, picture))
    # Some filesystems have coarse mtime resolution; push the stamp forward so a write is always seen.
    stat = db.stat()
    bump = stat.st_mtime_ns + 1_000_000_000 * _add.calls
    _add.calls += 1
    os.utime(db, ns=(bump, bump))


_add.calls = 1


def test_cached_returns_same_value_until_db_changes(tmp_path: Path) -> None:
    db = tmp_path / "r.db"
    _add(db, "r0001", "Lentil Soup")
    calls: list[int] = []

    def compute() -> int:
        calls.append(1)
        return len(calls)

    assert listcache.cached(db, "k", compute) == 1
    assert listcache.cached(db, "k", compute) == 1
    assert len(calls) == 1
    _add(db, "r0002", "Bean Soup")
    assert listcache.cached(db, "k", compute) == 2
    assert len(calls) == 2


def test_memory_db_is_never_cached() -> None:
    calls: list[int] = []

    def compute() -> int:
        calls.append(1)
        return len(calls)

    assert listcache.db_stamp(":memory:") is None
    listcache.cached(":memory:", "k", compute)
    listcache.cached(":memory:", "k", compute)
    assert len(calls) == 2


def test_same_name_flag_computed_once_until_db_changes(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "r.db"
    _add(db, "r0001", "Lentil Soup")
    calls: list[int] = []

    def fake(db_path) -> bool:
        calls.append(1)
        return False

    monkeypatch.setattr(web, "_compute_has_same_name", fake)
    client = TestClient(create_app(db))
    assert client.get("/").status_code == 200
    assert client.get("/").status_code == 200
    assert len(calls) == 1


def test_cache_invalidates_after_write(tmp_path: Path) -> None:
    db = tmp_path / "r.db"
    _add(db, "r0001", "Lentil Soup")
    client = TestClient(create_app(db))
    assert "/same-name" not in client.get("/").text
    _add(db, "r0002", "Lentil Soup")
    assert "/same-name" in client.get("/").text


def test_lead_pictures_lists_only_recipes_with_pictures(tmp_path: Path) -> None:
    db = tmp_path / "r.db"
    _add(db, "r0001", "Lentil Soup", picture="  media/soup.jpg  ")
    _add(db, "r0002", "Bean Soup")
    assert web._lead_pictures(db) == {"r0001": "media/soup.jpg"}
