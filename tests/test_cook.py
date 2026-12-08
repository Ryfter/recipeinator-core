"""Route tests for cook mode."""

from __future__ import annotations

from fastapi.testclient import TestClient

from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app


def _client(
    tmp_path,
    *,
    recipe_id="cook-one",
    ingredients=None,
    instructions=None,
):
    db = tmp_path / "cook.db"
    if ingredients is None:
        ingredients = [
            Ingredient(amount="1", unit="cup", name="flour", preparation=None)
        ]
    if instructions is None:
        instructions = [
            "Mix well.",
            "Bake for 20 minutes.",
            "Serve warm.",
        ]
    recipe = Recipe(
        title="Cook Soup",
        recipe_id=recipe_id,
        info={"Category": "Dinner", "Servings": "4"},
        ingredients=ingredients,
        instructions=instructions,
    )
    with open_store(db) as store:
        assert store.add_markdown(render_markdown(recipe)) == []
    return TestClient(create_app(db))


def test_cook_page_has_one_data_step_per_instruction(tmp_path):
    client = _client(tmp_path)
    resp = client.get("/recipes/cook-one/cook")
    assert resp.status_code == 200
    assert resp.text.count("<li data-step") == 3
    assert "Step 1 of 3" in resp.text
    assert "Step 3 of 3" in resp.text
    assert ">Previous</button>" in resp.text
    assert ">Next</button>" in resp.text
    assert 'href="/recipes/cook-one">Back to recipe</a>' in resp.text
    assert ">Close</button>" in resp.text


def test_cook_page_has_ingredients_panel_and_required_scripts(tmp_path):
    client = _client(tmp_path)
    resp = client.get("/recipes/cook-one/cook")
    assert resp.status_code == 200
    assert '<details class="cook-ingredients"' in resp.text
    assert "Ingredients" in resp.text
    assert "sessionStorage" in resp.text
    assert "navigator.wakeLock.request('screen')" in resp.text
    assert "Date.now" in resp.text
    assert "Time is up" in resp.text
    assert "Pause" in resp.text
    assert "Reset" in resp.text


def test_cook_page_timer_button_has_data_seconds(tmp_path):
    client = _client(tmp_path, instructions=["Bake for 20 minutes."])
    resp = client.get("/recipes/cook-one/cook")
    assert resp.status_code == 200
    assert "Start timer: 20 minutes" in resp.text
    assert 'data-seconds="1200"' in resp.text


def test_cook_page_unknown_id_is_404(tmp_path):
    client = _client(tmp_path)
    resp = client.get("/recipes/no-such-recipe/cook")
    assert resp.status_code == 404


def test_cook_page_scaled_amounts_with_scale(tmp_path):
    client = _client(tmp_path)
    resp = client.get("/recipes/cook-one/cook?scale=2")
    assert resp.status_code == 200
    assert "2 cup flour" in resp.text


def test_recipe_page_menu_has_cook_mode_link(tmp_path):
    client = _client(tmp_path)
    plain = client.get("/recipes/cook-one")
    assert plain.status_code == 200
    assert 'href="/recipes/cook-one/cook">Cook mode</a>' in plain.text

    scaled = client.get("/recipes/cook-one?scale=2")
    assert scaled.status_code == 200
    assert 'href="/recipes/cook-one/cook?scale=2">Cook mode</a>' in scaled.text


def test_cook_page_no_timer_button_without_time(tmp_path):
    client = _client(tmp_path, instructions=["Stir the sauce well."])
    resp = client.get("/recipes/cook-one/cook")
    assert resp.status_code == 200
    assert "Start timer:" not in resp.text
