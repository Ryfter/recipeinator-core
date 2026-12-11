"""Settings > On the recipe page: which details show on the main recipe page."""

from __future__ import annotations

from pathlib import Path
import re

from fastapi.testclient import TestClient

from recipeinator import auth, page_fields
from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app

RID = "lemon-lentil-soup"


def _recipe(**overrides) -> Recipe:
    info = {
        "Recipe ID": RID,
        "Creator": "Tamsin Vale",
        "Status": "Regular rotation",
        "Tags": "soup, weeknight",
        "Category": "Soup",
        "Servings": "6",
        "Total time": "45 min",
        "Flag": "Thumbs up",
        "Source type": "Website",
        "Source": "[Kettle Notes](https://example.com/lentil)",
    }
    info.update(overrides.pop("info", {}))
    fields = {
        "title": "Lemon Lentil Soup",
        "recipe_id": RID,
        "info": info,
        "ingredients": [Ingredient("1", "cup", "red lentils", None)],
        "instructions": ["Simmer.", "Squeeze lemon."],
        "notes": "My twist on the classic: extra lemon.\n- 2026-03-04: less salt next time",
        "story": "Made every snowy Saturday.",
    }
    fields.update(overrides)
    return Recipe(**fields)


def _client(tmp_path: Path, recipe: Recipe | None = None) -> tuple[TestClient, Path, str]:
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(recipe or _recipe())) == []
    app = create_app(db_path)
    return TestClient(app), db_path, app.state.csrf_token


def _body(html: str) -> str:
    """The page content after the recipe menu (the menu repeats some values in its forms)."""
    return html.split("</nav>", 1)[1]


def _facts(html: str) -> str:
    match = re.search(r'<p class="recipe-facts".*?</p>', html, re.S)
    return match.group(0) if match else ""


def _info(html: str) -> str:
    return html.split('<details id="info">', 1)[1].split("</details>", 1)[0]


def _main_page(html: str) -> str:
    """The page body without the Recipe info panel."""
    body = _body(html)
    start = body.index('<details id="info">')
    end = body.index("</details>", start)
    return body[:start] + body[end:]


def _save(client: TestClient, token: str, fields: list[str]):
    return client.post(
        "/settings/recipe-page",
        data={"csrf_token": token, "field": fields},
        follow_redirects=False,
    )


# --- module ---------------------------------------------------------------


def test_parse_and_dump_defaults_and_unknown_names():
    assert page_fields.parse_page_fields(None) == page_fields.DEFAULT_PAGE_FIELDS
    assert page_fields.parse_page_fields("not json") == page_fields.DEFAULT_PAGE_FIELDS
    assert page_fields.parse_page_fields('{"a": 1}') == page_fields.DEFAULT_PAGE_FIELDS
    assert page_fields.parse_page_fields("[]") == ()
    stored = page_fields.dump_page_fields(["Story", "Bogus", "Creator"])
    assert page_fields.parse_page_fields(stored) == ("Creator", "Story")
    assert page_fields.dump_page_fields([]) == "[]"


def test_split_notes_separates_cook_notes():
    own, cook = page_fields.split_notes("Keep it thick.\n- 2026-01-02: more cumin\nServe hot.")
    assert own == "Keep it thick.\nServe hot."
    assert cook == [{"date": "2026-01-02", "text": "more cumin"}]
    assert page_fields.split_notes(None) == ("", [])


# --- defaults -------------------------------------------------------------


def test_defaults_show_servings_total_time_rating_and_cook_notes(tmp_path):
    client, _db, _token = _client(tmp_path)
    html = client.get(f"/recipes/{RID}").text
    facts = _facts(html)
    assert "Servings:</span> 6" in facts
    assert "Total time:</span> 45 min" in facts
    for hidden in ("Creator", "Status", "Tags", "Category", "Kettle Notes"):
        assert hidden not in facts
    # Rating keeps its mark in the title row
    assert 'class="recipe-rating-mark' in html
    # Facts sit directly under the title row
    body = _body(html)
    assert body.index('class="recipe-title-row"') < body.index('class="recipe-facts"') < body.index('class="recipe-top"')
    # Cook's notes always on the page
    main = _main_page(html)
    assert '<section id="notes">' in main
    assert "less salt next time" in main
    assert '<time datetime="2026-03-04">' in main


def test_notes_and_story_move_into_info_panel_by_default(tmp_path):
    client, _db, _token = _client(tmp_path)
    html = client.get(f"/recipes/{RID}").text
    main = _main_page(html)
    assert "My twist on the classic" not in main
    assert "Made every snowy Saturday." not in main
    assert '<section id="story">' not in main
    info = _info(html)
    moved = info.split('<table class="info-table">', 1)[0]
    assert '<div class="info-moved">' in moved
    assert "<h3>Notes</h3>" in moved and "My twist on the classic: extra lemon." in moved
    assert "<h3>Story</h3>" in moved and "Made every snowy Saturday." in moved
    # Cook's notes are not duplicated into the panel
    assert "less salt" not in moved
    # The info table still lists everything
    assert "<th>Creator</th>" in info and "<th>Tags</th>" in info


def test_never_saved_settings_page_ticks_defaults(tmp_path):
    client, _db, _token = _client(tmp_path)
    html = client.get("/settings").text
    section = html.split('<section id="recipe-page-settings">', 1)[1].split("</section>", 1)[0]
    assert "<h2>On the recipe page</h2>" in section
    for name in page_fields.PAGE_FIELDS:
        box = re.search(rf'<input type="checkbox" name="field" value="{name}"( checked)?>', section)
        assert box is not None, name
        assert bool(box.group(1)) == (name in page_fields.DEFAULT_PAGE_FIELDS), name
    assert "Cook's notes" not in re.findall(r'value="([^"]+)"', section)
    assert 'name="csrf_token"' in section
    assert 'action="/settings/recipe-page"' in section


# --- saving choices --------------------------------------------------------


def test_saving_choices_changes_page_and_settings(tmp_path):
    client, db_path, token = _client(tmp_path)
    resp = _save(client, token, ["Creator", "Tags", "Notes", "Story", "Bogus"])
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/settings")
    with open_store(db_path) as st:
        assert page_fields.load_page_fields(st) == ("Creator", "Tags", "Notes", "Story")

    html = client.get(f"/recipes/{RID}").text
    facts = _facts(html)
    assert "Creator:</span> Tamsin Vale" in facts
    assert "Tags:</span> soup, weeknight" in facts
    assert "Servings" not in facts and "Total time" not in facts
    assert facts.index("Creator") < facts.index("Tags")
    # Rating unticked: no title-row mark
    assert 'class="recipe-rating-mark' not in html
    # Notes and Story back on the page, not in the panel
    main = _main_page(html)
    notes = main.split('<section id="notes">', 1)[1].split("</section>", 1)[0]
    assert "<h2>Notes</h2>" in notes
    assert "My twist on the classic: extra lemon." in notes
    assert "less salt next time" in notes
    assert '<section id="story">' in main and "Made every snowy Saturday." in main
    assert 'class="info-moved"' not in _info(html)

    settings = client.get("/settings").text
    assert '<input type="checkbox" name="field" value="Creator" checked>' in settings
    assert '<input type="checkbox" name="field" value="Servings">' in settings


def test_saving_nothing_ticked_is_kept_not_reset_to_defaults(tmp_path):
    client, db_path, token = _client(tmp_path)
    assert _save(client, token, []).status_code == 303
    with open_store(db_path) as st:
        assert page_fields.load_page_fields(st) == ()
    html = client.get(f"/recipes/{RID}").text
    assert 'class="recipe-facts"' not in html
    assert 'class="recipe-rating-mark' not in html
    # Cook's notes still show; everything else is in Recipe info
    assert "less salt next time" in _main_page(html)
    assert "Made every snowy Saturday." in _info(html)


def test_source_in_facts_is_not_repeated_in_source_section(tmp_path):
    client, _db, token = _client(tmp_path)
    assert _save(client, token, ["Source"]).status_code == 303
    html = client.get(f"/recipes/{RID}").text
    facts = _facts(html)
    assert 'Source:</span> <a href="https://example.com/lentil" rel="noopener noreferrer" target="_blank">Kettle Notes</a>' in facts
    assert 'class="source-line"' not in html
    assert '<section id="source">' not in html


def test_cookbook_label_uses_stored_book(tmp_path):
    recipe = _recipe(info={"Source type": "Cookbook", "Book": "Pantry Suppers", "Source": ""})
    client, _db, token = _client(tmp_path, recipe)
    assert _save(client, token, ["Cookbook"]).status_code == 303
    assert "Cookbook:</span> Pantry Suppers" in _facts(client.get(f"/recipes/{RID}").text)


# --- empty values ----------------------------------------------------------


def test_empty_values_are_hidden_entirely(tmp_path):
    recipe = _recipe(info={"Creator": "", "Tags": "   ", "Servings": ""}, notes="", story="")
    client, _db, token = _client(tmp_path, recipe)
    assert _save(client, token, ["Creator", "Tags", "Cuisine", "Servings", "Status", "Notes", "Story"]).status_code == 303
    html = client.get(f"/recipes/{RID}").text
    facts = _facts(html)
    assert "Status:</span> Regular rotation" in facts
    for label in ("Creator", "Tags", "Cuisine", "Servings"):
        assert f"{label}:" not in facts
    assert "<h2>Notes</h2>" not in html and '<section id="story">' not in html
    assert 'class="info-moved"' not in html


def test_no_facts_block_when_nothing_chosen_has_a_value(tmp_path):
    recipe = _recipe(info={"Servings": "", "Total time": ""})
    client, _db, _token = _client(tmp_path, recipe)
    assert 'class="recipe-facts"' not in client.get(f"/recipes/{RID}").text


def test_only_cook_notes_shows_notes_section_without_panel_block(tmp_path):
    recipe = _recipe(notes="- 2026-05-06: double the garlic", story="")
    client, _db, _token = _client(tmp_path, recipe)
    html = client.get(f"/recipes/{RID}").text
    assert "double the garlic" in _main_page(html)
    assert 'class="info-moved"' not in html


# --- protection ------------------------------------------------------------


def test_save_requires_csrf(tmp_path):
    client, db_path, _token = _client(tmp_path)
    resp = client.post("/settings/recipe-page", data={"field": ["Creator"]}, follow_redirects=False)
    assert resp.status_code == 403
    with open_store(db_path) as st:
        assert st.get_setting(page_fields.SETTING_KEY) is None


def test_logged_out_visitor_cannot_view_or_save_when_password_is_on(tmp_path):
    client, db_path, token = _client(tmp_path)
    with open_store(db_path) as st:
        auth.set_password(st, "correct-horse-battery-staple")
    page = client.get("/settings", follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"].startswith("/login")
    resp = _save(client, token, ["Creator"])
    assert resp.status_code == 401
    with open_store(db_path) as st:
        assert st.get_setting(page_fields.SETTING_KEY) is None


def test_cook_mode_is_unchanged(tmp_path):
    client, _db, _token = _client(tmp_path)
    page = client.get(f"/recipes/{RID}/cook")
    assert page.status_code == 200
    assert 'class="recipe-facts"' not in page.text
    assert 'class="info-moved"' not in page.text
