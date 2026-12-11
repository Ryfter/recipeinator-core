"""Cook's notes: append dated lines to a recipe's Notes section."""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

from recipeinator import history, notes
from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app

DAY = date(2026, 3, 4)


def _recipe():
    return Recipe(
        title="Bean Pot", recipe_id="bean-pot", info={"Recipe ID": "bean-pot"},
        ingredients=[Ingredient("2", "cups", "white beans", None)], instructions=["Simmer.", "Serve."],
    )


@pytest.fixture
def store():
    s = open_store(":memory:")
    assert not s.add_markdown(render_markdown(_recipe()))
    yield s
    s.close()


def test_add_note_appends_dated_line(store):
    line = notes.add_note(store, "bean-pot", "less salt", today=DAY)
    assert line == "- 2026-03-04: less salt"
    assert store.get("bean-pot").notes.strip() == "- 2026-03-04: less salt"


def test_second_note_goes_below_first(store):
    notes.add_note(store, "bean-pot", "less salt", today=DAY)
    notes.add_note(store, "bean-pot", "more garlic", today=date(2026, 3, 9))
    lines = store.get("bean-pot").notes.strip().splitlines()
    assert lines == ["- 2026-03-04: less salt", "- 2026-03-09: more garlic"]


def test_note_survives_round_trip(store):
    notes.add_note(store, "bean-pot", "less salt", today=DAY)
    notes.add_note(store, "bean-pot", "more garlic", today=DAY)
    text = parse_markdown(store.get_markdown("bean-pot")).notes
    assert "less salt" in text and "more garlic" in text


def test_empty_and_overlong_notes_are_refused(store):
    with pytest.raises(ValueError):
        notes.add_note(store, "bean-pot", "   \n ")
    with pytest.raises(ValueError):
        notes.add_note(store, "bean-pot", "x" * (notes.MAX_NOTE_CHARS + 1))
    assert not (store.get("bean-pot").notes or "").strip()


def test_newlines_in_note_are_flattened(store):
    line = notes.add_note(store, "bean-pot", "less\n\nsalt   next\ttime", today=DAY)
    assert line == "- 2026-03-04: less salt next time"


def test_unknown_recipe_raises_keyerror(store):
    with pytest.raises(KeyError):
        notes.add_note(store, "missing", "hello")


def test_note_is_kept_in_history(store):
    before = len(history.list_history(store, "bean-pot"))
    notes.add_note(store, "bean-pot", "less salt", today=DAY)
    assert len(history.list_history(store, "bean-pot")) == before + 1


def _client(tmp_path):
    db = tmp_path / "notes.db"
    with open_store(db) as s:
        assert s.add_markdown(render_markdown(_recipe())) == []
    app = create_app(db)
    return TestClient(app), app


def test_recipe_page_note_form_posts_and_redirects(tmp_path):
    client, app = _client(tmp_path)
    page = client.get("/recipes/bean-pot")
    assert page.status_code == 200 and 'id="note-form"' in page.text
    resp = client.post(
        "/recipes/bean-pot/notes",
        data={"note": "needs a bay leaf", "csrf_token": app.state.csrf_token},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/recipes/bean-pot#notes"
    assert "needs a bay leaf" in client.get("/recipes/bean-pot").text


def test_recipe_page_note_form_rejects_empty_and_unknown(tmp_path):
    client, app = _client(tmp_path)
    token = app.state.csrf_token
    empty = client.post("/recipes/bean-pot/notes", data={"note": " ", "csrf_token": token})
    assert empty.status_code == 400 and 'id="note-form"' in empty.text
    gone = client.post("/recipes/nope/notes", data={"note": "hi", "csrf_token": token})
    assert gone.status_code == 404


def test_cook_page_has_note_form(tmp_path):
    client, _ = _client(tmp_path)
    page = client.get("/recipes/bean-pot/cook")
    assert page.status_code == 200
    assert 'id="cook-note-form"' in page.text and 'id="cook-note-text"' in page.text
