"""The origin note for recipes that were converted from another form."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from recipeinator.conversion import conversion_note, describe_flag
from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app


def test_note_names_source_date_and_discrepancies() -> None:
    clean = conversion_note("Converted and structured by an AI", "soup.docx", "2026-12-06", ["ai_structured"])
    assert clean == "Converted and structured by an AI from a .docx file on 2026-12-06."
    odd = conversion_note(
        "Converted and structured by an AI",
        "tart.txt",
        "2026-12-06",
        ["ai_structured", "dropped_group:Magic Topping"],
    )
    assert "Check:" in odd and "Magic Topping" in odd
    assert conversion_note("Tidied by an AI", "", "2026-12-06", []).startswith(
        "Tidied by an AI from pasted text"
    )
    assert "no ingredients" in describe_flag("no_ingredients")


def _recipe(info: dict[str, str]) -> Recipe:
    return Recipe(
        title="Plain Soup",
        recipe_id="plain-soup",
        info=info,
        ingredients=[Ingredient(amount="1", unit="cup", name="water", preparation=None)],
        instructions=["Heat the water."],
    )


def test_origin_box_shows_only_for_converted_recipes(tmp_path: Path) -> None:
    db = tmp_path / "c.db"
    converted = _recipe(
        {"Conversion": "Converted and structured by an AI from a .txt file on 2026-12-06.", "Import review": "Needs review"}
    )
    plain = Recipe(**{**converted.__dict__, "title": "Plain Stew", "recipe_id": "plain-stew", "info": {}})
    with open_store(db) as st:
        assert st.add_markdown(render_markdown(converted)) == []
        assert st.add_markdown(render_markdown(plain)) == []
    client = TestClient(create_app(db))

    page = client.get("/recipes/plain-soup").text
    box = page.split('id="origin-box"', 1)[1].split("</aside>", 1)[0]
    assert "converted from another form" in box
    assert "Something may have changed" in box
    assert "Needs review" in box
    assert page.index('id="origin-box"') < page.index('id="instructions"')

    assert 'id="origin-box"' not in client.get("/recipes/plain-stew").text
