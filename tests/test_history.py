"""Tests for recipe history storage, helpers, and routes."""

from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi.templating import Jinja2Templates

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.history import deleted_recipes, diff_lines, list_history, restore
from recipeinator.loader import load_folder
from recipeinator.store import MIGRATIONS, SCHEMA_VERSION, open_store
from recipeinator.validate import validate_markdown
import recipeinator.web.history_routes as history_routes
from recipeinator.web.history_routes import register_history_routes


def canonical_markdown(
    *,
    recipe_id: str = "pancakes",
    title: str = "Pancakes",
    ingredient: str = "flour",
    step: str = "Mix",
) -> str:
    import dataclasses
    from fractions import Fraction
    import typing

    from recipeinator import model as model_module
    from recipeinator.model import Recipe

    def _fallback(field: object, hints: dict) -> object:
        text = str(hints.get(field.name, field.type)).lower()  # type: ignore[attr-defined]
        if "optional" in text or "none" in text:
            return None
        if "dict" in text:
            return {}
        if "tuple" in text:
            return ()
        if "list" in text:
            return []
        if "set" in text:
            return set()
        if "bool" in text:
            return False
        if "float" in text:
            return 0.0
        if "int" in text:
            return 0
        return ""

    def _build(cls: type, overrides: dict[str, object]) -> object:
        try:
            hints = typing.get_type_hints(cls)
        except Exception:
            hints = {}
        values: dict[str, object] = {}
        for item in dataclasses.fields(cls):
            if item.name in overrides:
                values[item.name] = overrides[item.name]
            elif (
                item.default is not dataclasses.MISSING
                or item.default_factory is not dataclasses.MISSING
            ):
                continue
            elif "group" in item.name.lower():
                values[item.name] = {}
            else:
                values[item.name] = _fallback(item, hints)
        return cls(**values)

    def _ingredient(amount: object, unit: str) -> object:
        classes = [
            obj
            for obj in vars(model_module).values()
            if isinstance(obj, type)
            and dataclasses.is_dataclass(obj)
            and obj is not Recipe
        ]

        def _rank(cls: type) -> int:
            names = [f.name.lower() for f in dataclasses.fields(cls)]
            if "ingredient" in cls.__name__.lower():
                return 0
            if any("name" in n or "ingredient" in n for n in names):
                return 1
            return 2

        classes.sort(key=_rank)
        last_error: Exception | None = None
        for cls in classes:
            overrides: dict[str, object] = {}
            for item in dataclasses.fields(cls):
                low = item.name.lower()
                if "name" in low or "ingredient" in low or "item" in low:
                    overrides[item.name] = ingredient
                elif "amount" in low or "quant" in low or "qty" in low:
                    overrides[item.name] = amount
                elif "unit" in low or "measure" in low:
                    overrides[item.name] = unit
                elif "prep" in low:
                    overrides[item.name] = ""
            try:
                return _build(cls, overrides)
            except Exception as exc:
                last_error = exc
        raise AssertionError(f"could not build ingredient: {last_error}")

    infos: list[dict[str, str]] = [
        {"Status": "Untested", "Category": "Breakfast", "Servings": "4"},
        {
            "Status": "Untested",
            "Category": "Breakfast",
            "Servings": "4 servings",
        },
        {"Status": "Untested", "Category": "Breakfast", "Serves": "4"},
        {"Status": "Untested", "Category": "Breakfast"},
        {"Status": "Untested", "Servings": "4"},
        {"Status": "Untested"},
        {"Status": "Untested", "Category": "Breakfast", "Yield": "4"},
        {"Status": "Tested", "Category": "Breakfast", "Servings": "4"},
    ]
    optional = [
        ("Category", "Breakfast"),
        ("Tags", "weekend"),
        ("Shared by", "Alex"),
        ("Source", "Test kitchen"),
    ]
    for mask in range(16):
        info: dict[str, str] = {"Status": "Untested", "Servings": "4"}
        for index, (key, value) in enumerate(optional):
            if mask >> index & 1:
                info[key] = value
        infos.append(info)

    amount_units: list[tuple[object, str]] = [
        ("1", "cup"),
        ("1", ""),
        (1, "cup"),
        (1.0, "cup"),
        (Fraction(1, 1), "cup"),
        ("", ""),
        (None, "cup"),
        ("100", "g"),
    ]
    instruction_texts = [
        f"{step} the {ingredient} in a large bowl until smooth.",
        f"{step} well and rest the mixture.",
        f"{step}.",
    ]

    for info in infos:
        for amount, unit in amount_units:
            for instruction in instruction_texts:
                try:
                    ing = _ingredient(amount, unit)
                    recipe = _build(
                        Recipe,
                        {
                            "recipe_id": recipe_id,
                            "id": recipe_id,
                            "title": title,
                            "info": {
                                "Recipe ID": recipe_id,
                                **info,
                            },
                            "ingredients": [ing],
                            "instructions": [instruction],
                            "ingredient_groups": {},
                            "instruction_groups": {},
                            "story": None,
                            "notes": None,
                            "source_note": None,
                            "picture": None,
                            "extra_pictures": [],
                        },
                    )
                    candidate = render_markdown(recipe)  # type: ignore[arg-type]
                    parsed = parse_markdown(candidate)
                except Exception:
                    continue
                if validate_markdown(candidate):
                    continue
                if parsed.recipe_id != recipe_id:
                    continue
                if ingredient in candidate and step in candidate:
                    return candidate
    raise AssertionError("could not build a canonical recipe")


def add_recipe(store, **kwargs) -> str:
    markdown = canonical_markdown(**kwargs)
    recipe_id = kwargs.get("recipe_id", "pancakes")
    assert store.add_markdown(markdown) == []
    assert store.get_markdown(recipe_id) == markdown
    return markdown


def save_change(store, recipe_id: str, old: str, new: str) -> str:
    current = store.get_markdown(recipe_id)
    changed = current.replace(old, new, 1)
    assert changed != current
    assert store.save_markdown(recipe_id, changed) == []
    return store.get_markdown(recipe_id)


def delete_recipe(store, recipe_id: str) -> None:
    store._conn.execute("DELETE FROM recipes WHERE recipe_id = ?", (recipe_id,))


def make_client(db_path: Path) -> TestClient:
    app = FastAPI()
    app.state.csrf_token = "test-token"
    templates = Jinja2Templates(
        directory=str(Path(history_routes.__file__).parent / "templates")
    )
    register_history_routes(app, templates, db_path=db_path)
    return TestClient(app)


@pytest.fixture()
def store(tmp_path):
    with open_store(tmp_path / "recipes.db") as opened:
        yield opened


def test_diff_lines() -> None:
    assert diff_lines("a\nb\nc\n", "a\nx\nc\n") == [
        ("same", "a"),
        ("removed", "b"),
        ("added", "x"),
        ("same", "c"),
    ]
    assert diff_lines("", "") == []
    assert diff_lines("", "new\n") == [("added", "new")]


def test_edit_records_previous_version_and_unchanged_save_records_nothing(
    store,
) -> None:
    assert SCHEMA_VERSION == 10
    markdown = add_recipe(store)
    assert list_history(store, "pancakes") == []

    assert store.save_markdown("pancakes", markdown) == []
    assert list_history(store, "pancakes") == []

    save_change(store, "pancakes", "flour", "rice flour")
    entries = list_history(store, "pancakes")
    assert len(entries) == 1
    assert entries[0].recipe_id == "pancakes"
    assert entries[0].markdown == markdown
    assert entries[0].reason == "changed"
    assert entries[0].title == "Pancakes"
    assert entries[0].saved_at

    save_change(store, "pancakes", "rice flour", "oat flour")
    entries = list_history(store, "pancakes")
    assert [entry.id for entry in entries] == sorted(
        (entry.id for entry in entries), reverse=True
    )
    assert "rice flour" in entries[0].markdown
    assert entries[1].markdown == markdown


def test_rating_update_records_previous_version(store) -> None:
    markdown = add_recipe(store)
    store.update_info("pancakes", {"Rating": "5"})
    entries = list_history(store, "pancakes")
    assert len(entries) == 1
    assert entries[0].reason == "changed"
    assert entries[0].markdown == markdown
    assert store.get("pancakes").info.get("Rating") == "5"


def test_info_update_records_previous_version(store) -> None:
    markdown = add_recipe(store)
    store.update_info("pancakes", {"Category": "Desserts"})
    entries = list_history(store, "pancakes")
    assert len(entries) == 1
    assert entries[0].reason == "changed"
    assert entries[0].markdown == markdown
    assert store.get("pancakes").info.get("Category") == "Desserts"


def test_private_toggle_records_previous_version(store) -> None:
    markdown = add_recipe(store)
    store.set_private("pancakes", True)
    entries = list_history(store, "pancakes")
    assert len(entries) == 1
    assert entries[0].reason == "changed"
    assert entries[0].markdown == markdown
    assert store.get("pancakes").info.get("Private") == "Yes"

    before_unprivate = store.get_markdown("pancakes")
    store.set_private("pancakes", False)
    entries = list_history(store, "pancakes")
    assert len(entries) == 2
    assert entries[0].markdown == before_unprivate


def test_story_change_records_previous_version(store) -> None:
    markdown = add_recipe(store)
    store.set_story("pancakes", "A short tale.")
    entries = list_history(store, "pancakes")
    assert len(entries) == 1
    assert entries[0].reason == "changed"
    assert entries[0].markdown == markdown
    assert store.get("pancakes").story == "A short tale."


def test_delete_records_deleted_version(store) -> None:
    markdown = add_recipe(store)
    save_change(store, "pancakes", "flour", "rice flour")
    before_delete = store.get_markdown("pancakes")

    delete_recipe(store, "pancakes")

    entries = list_history(store, "pancakes")
    assert len(entries) == 2
    assert entries[0].reason == "deleted"
    assert entries[0].markdown == before_delete
    assert entries[1].markdown == markdown

    deleted = deleted_recipes(store)
    assert len(deleted) == 1
    assert deleted[0].id == entries[0].id
    assert deleted[0].title == "Pancakes"

    with pytest.raises(KeyError):
        store.get_markdown("pancakes")


def test_history_is_capped_at_50(store) -> None:
    add_recipe(store)
    for number in range(60):
        store.set_story("pancakes", f"Story {number}")

    entries = list_history(store, "pancakes")
    assert len(entries) == 50
    assert [entry.id for entry in entries] == sorted(
        (entry.id for entry in entries), reverse=True
    )
    assert "Story 58" in entries[0].markdown
    assert "Story 9" in entries[-1].markdown


def test_restore_existing_and_unknown_entry(store) -> None:
    markdown = add_recipe(store)
    edited = save_change(store, "pancakes", "flour", "rice flour")
    entry_id = list_history(store, "pancakes")[0].id

    assert restore(store, entry_id) == []
    assert store.get_markdown("pancakes") == markdown

    entries = list_history(store, "pancakes")
    assert len(entries) == 2
    assert entries[0].reason == "changed"
    assert entries[0].markdown == edited

    with pytest.raises(KeyError):
        restore(store, 999999)


def test_restore_deleted_recipe(store) -> None:
    add_recipe(store)
    edited = save_change(store, "pancakes", "flour", "rice flour")
    delete_recipe(store, "pancakes")
    deleted_entry = deleted_recipes(store)[0]
    assert deleted_entry.markdown == edited
    history_count = len(list_history(store, "pancakes"))

    assert restore(store, deleted_entry.id) == []
    assert store.get_markdown("pancakes") == edited
    assert deleted_recipes(store) == []
    assert len(list_history(store, "pancakes")) == history_count


def test_loader_update_records_previous_version(store, tmp_path) -> None:
    folder = tmp_path / "recipes"
    folder.mkdir()
    path = folder / "pancakes.md"
    first = canonical_markdown()
    path.write_text(first, encoding="utf-8")
    assert load_folder(store, folder).items[0].outcome == "added"

    path.write_text(first.replace("flour", "rice flour", 1), encoding="utf-8")
    report = load_folder(store, folder)
    assert report.items[0].outcome == "updated"

    entries = list_history(store, "pancakes")
    assert len(entries) == 1
    assert entries[0].reason == "changed"
    assert entries[0].markdown == first


def test_history_route_lists_diff_and_restores(tmp_path) -> None:
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as store:
        markdown = add_recipe(store)
        save_change(store, "pancakes", "flour", "rice flour")
        entry = list_history(store, "pancakes")[0]

    client = make_client(db_path)
    page = client.get("/recipes/pancakes/history")
    assert page.status_code == 200
    assert "changed" in page.text
    assert entry.saved_at in page.text
    assert "rice flour" in page.text
    assert "flour" in page.text
    assert "Restore this version" in page.text
    assert 'name="csrf_token"' in page.text
    assert f'name="entry" value="{entry.id}"' in page.text

    response = client.post(
        "/recipes/pancakes/history/restore",
        data={"entry": str(entry.id), "csrf_token": "test-token"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/recipes/pancakes"

    with open_store(db_path) as store:
        assert store.get_markdown("pancakes") == markdown
        assert len(list_history(store, "pancakes")) == 2


def test_history_routes_empty_unknown_and_wrong_entry(tmp_path) -> None:
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as store:
        add_recipe(store)
        add_recipe(
            store,
            recipe_id="waffles",
            title="Waffles",
            ingredient="flour",
            step="Pour",
        )
        save_change(store, "waffles", "flour", "buckwheat flour")
        wrong_entry = list_history(store, "waffles")[0].id

    client = make_client(db_path)
    page = client.get("/recipes/pancakes/history")
    assert page.status_code == 200
    assert "No earlier versions yet." in page.text
    assert client.get("/recipes/nope/history").status_code == 404

    response = client.post(
        "/recipes/pancakes/history/restore",
        data={"entry": str(wrong_entry), "csrf_token": "test-token"},
        follow_redirects=False,
    )
    assert response.status_code == 404

    response = client.post(
        "/recipes/pancakes/history/restore",
        data={"entry": "999999", "csrf_token": "test-token"},
        follow_redirects=False,
    )
    assert response.status_code == 404


def test_history_route_shows_restore_problems(tmp_path) -> None:
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as store:
        add_recipe(store)
        store._conn.execute(
            "INSERT INTO recipe_history (recipe_id, markdown, reason) "
            "VALUES (?, ?, 'changed')",
            ("pancakes", "# Broken\n"),
        )
        bad_entry = list_history(store, "pancakes")[0].id
        expected = store.save_markdown("pancakes", "# Broken\n")
        assert expected

    client = make_client(db_path)
    response = client.post(
        "/recipes/pancakes/history/restore",
        data={"entry": str(bad_entry), "csrf_token": "test-token"},
        follow_redirects=False,
    )
    assert response.status_code == 200
    assert expected[0].code in response.text
    assert expected[0].code in response.text


def test_deleted_route_lists_and_restores(tmp_path) -> None:
    db_path = tmp_path / "recipes.db"
    client = make_client(db_path)

    with open_store(db_path) as store:
        add_recipe(store)
        edited = save_change(store, "pancakes", "flour", "rice flour")

    empty_page = client.get("/history/deleted")
    assert empty_page.status_code == 200
    assert "Nothing deleted." in empty_page.text

    with open_store(db_path) as store:
        delete_recipe(store, "pancakes")
        deleted_entry = deleted_recipes(store)[0]

    page = client.get("/history/deleted")
    assert page.status_code == 200
    assert "Pancakes" in page.text
    assert "pancakes" in page.text
    assert "Restore this version" in page.text
    assert 'name="csrf_token"' in page.text
    assert f'name="entry" value="{deleted_entry.id}"' in page.text

    response = client.post(
        "/recipes/pancakes/history/restore",
        data={"entry": str(deleted_entry.id), "csrf_token": "test-token"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/recipes/pancakes"

    with open_store(db_path) as store:
        assert store.get_markdown("pancakes") == edited


def test_upgrading_older_database_keeps_recipes_and_starts_empty_history(
    tmp_path,
) -> None:
    db_path = tmp_path / "old.db"
    markdown = canonical_markdown()
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript("\n".join(MIGRATIONS[:-1]))
        conn.execute(f"PRAGMA user_version = {len(MIGRATIONS) - 1}")
        conn.execute(
            "INSERT INTO recipes (recipe_id, title, status, markdown) "
            "VALUES (?, ?, ?, ?)",
            ("pancakes", "Pancakes", "Untested", markdown),
        )
        conn.commit()
    finally:
        conn.close()

    with open_store(db_path) as store:
        assert store.get_markdown("pancakes") == markdown
        assert list_history(store, "pancakes") == []
        assert deleted_recipes(store) == []
