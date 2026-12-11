"""Cooking methods as tags: aliases, rule-based guesses, page chips, Details boxes, Settings action."""

from __future__ import annotations

from pathlib import Path
import re

from fastapi.testclient import TestClient

from recipeinator import methods, page_fields
from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app


def _recipe(rid: str = "smoky-ribs", title: str = "Backyard Ribs", *, tags: str = "",
            steps: list[str] | None = None, ingredients: list[str] | None = None) -> Recipe:
    info = {"Recipe ID": rid}
    if tags:
        info["Tags"] = tags
    return Recipe(
        title=title,
        recipe_id=rid,
        info=info,
        ingredients=[Ingredient("1", None, name, None) for name in (ingredients or ["pork ribs"])],
        instructions=steps or ["Rub the ribs.", "Cook until tender."],
    )


def _client(tmp_path: Path, *recipes: Recipe) -> tuple[TestClient, Path, str]:
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as st:
        for recipe in recipes:
            assert st.add_markdown(render_markdown(recipe)) == []
    app = create_app(db_path)
    return TestClient(app), db_path, app.state.csrf_token


def _tags(db_path: Path, rid: str) -> str:
    with open_store(db_path) as st:
        recipe = st.get(rid)
        assert recipe is not None
        return recipe.info.get("Tags", "")


# --- vocabulary and aliases ------------------------------------------------

def test_fixed_vocabulary():
    assert methods.METHODS == (
        "Sous vide", "Grill", "Smoker", "Pressure cooker", "Slow cooker", "Air fryer",
        "Oven", "Stovetop", "Deep fry", "No cook", "Microwave",
    )


def test_aliases_map_to_one_spelling():
    for alias in ("instant pot", "Instapot", "pressure cooker", "pressure cook", "Instant-Pot"):
        assert methods.canonical(alias) == "Pressure cooker", alias
    for alias in ("crock pot", "Crock-Pot", "slow cooker"):
        assert methods.canonical(alias) == "Slow cooker", alias
    for alias in ("bbq", "BBQ", "barbecue", "grill", "grilling"):
        assert methods.canonical(alias) == "Grill", alias
    for alias in ("smoker", "smoke", "smoked", "smoking"):
        assert methods.canonical(alias) == "Smoker", alias
    assert methods.canonical("sous vide") == "Sous vide"
    assert methods.canonical("Sous-vide") == "Sous vide"
    assert methods.canonical("air fry") == "Air fryer"
    assert methods.canonical("weeknight") is None


# --- guessing ----------------------------------------------------------------

def test_guess_from_title_steps_and_ingredients_as_whole_words():
    assert methods.guess_methods(_recipe(title="Instant Pot Chili")) == ["Pressure cooker"]
    assert methods.guess_methods(_recipe(steps=["Fire up the smoker to 225F."])) == ["Smoker"]
    assert methods.guess_methods(_recipe(ingredients=["sous vide egg bites"])) == ["Sous vide"]
    assert methods.guess_methods(_recipe(title="Crock Pot Beans")) == ["Slow cooker"]
    assert methods.guess_methods(_recipe(steps=["Air fry for 12 minutes."])) == ["Air fryer"]
    # Whole words only: 'grillade' is not 'grill', 'smokehouse' not 'smoke'.
    assert methods.guess_methods(_recipe(title="Grillades and Grits")) == []
    assert methods.guess_methods(_recipe(title="Smokehouse Slaw")) == []


def test_product_and_hot_oil_phrases_are_not_the_smoker():
    assert methods.guess_methods(_recipe(ingredients=["smoked paprika", "liquid smoke"])) == []
    assert methods.guess_methods(_recipe(steps=["Heat the oil until just smoking."])) == []
    assert methods.guess_methods(_recipe(title="Grilled Cheese")) == []


def test_oven_needs_preheat_or_bake_with_oven_temperature():
    assert methods.guess_methods(_recipe(steps=["Preheat to 350F.", "Mix."])) == ["Oven"]
    assert methods.guess_methods(_recipe(steps=["Bake at 375°F for 30 minutes."])) == ["Oven"]
    assert methods.guess_methods(_recipe(steps=["Roast at 200C until golden."])) == ["Oven"]
    # Baking without an oven temperature, or a preheated grill, is not the oven.
    assert methods.guess_methods(_recipe(steps=["Bake until golden."])) == []
    assert methods.guess_methods(_recipe(steps=["Preheat the grill to high."])) == ["Grill"]


def test_stovetop_only_when_no_other_method():
    assert methods.guess_methods(_recipe(steps=["Simmer for 20 minutes."])) == ["Stovetop"]
    assert methods.guess_methods(_recipe(steps=["Saute the onion in a skillet."])) == ["Stovetop"]
    smoked = _recipe(steps=["Smoke for 4 hours.", "Simmer the sauce."])
    assert methods.guess_methods(smoked) == ["Smoker"]


def test_never_more_than_three_methods():
    busy = _recipe(
        title="Grilled Smoked Air Fryer Instant Pot Wings",
        steps=["Microwave the butter.", "Preheat to 400F.", "Deep fry the wings."],
    )
    found = methods.guess_methods(busy)
    assert len(found) == 3
    assert found == ["Grill", "Smoker", "Pressure cooker"]


def test_existing_tags_are_kept_and_owner_methods_win():
    tagged = _recipe(title="Grilled Peaches", tags="summer, Dessert")
    out = parse_markdown(methods.with_guessed_methods(render_markdown(tagged)))
    assert out.info["Tags"] == "summer, Dessert, Grill"
    # The owner already chose a method: nothing is added.
    chosen = _recipe(title="Grilled Peaches", tags="summer, Oven")
    assert methods.methods_to_add(chosen) == []
    assert methods.with_guessed_methods(render_markdown(chosen)) == render_markdown(chosen)


def test_details_edit_only_touches_method_tags():
    # Ticking adds, unticking removes a method the recipe had, other tags stay as written.
    assert methods.edit_method_tags("summer, Grill", "summer, Grill", ["Smoker"]) == "summer, Smoker"
    assert methods.edit_method_tags("summer, grill", "summer, grill", ["Grill"]) == "summer, grill"
    # A method newly typed into the Tags box is not removed by an unticked box.
    assert methods.edit_method_tags("summer, Oven", "summer", []) == "summer, Oven"


# --- the recipe page ---------------------------------------------------------

def test_cooking_method_is_a_default_page_item():
    assert "Cooking method" in page_fields.PAGE_FIELDS
    assert "Cooking method" in page_fields.DEFAULT_PAGE_FIELDS
    assert "Cooking method" not in page_fields.plain_fact_fields(page_fields.PAGE_FIELDS)


def test_chips_link_to_the_tag_filter(tmp_path):
    client, _db, _token = _client(tmp_path, _recipe(tags="summer, Smoker, Pressure cooker"))
    html = client.get("/recipes/smoky-ribs").text
    facts = re.search(r'<p class="recipe-facts".*?</p>', html, re.S)
    assert facts is not None
    facts_html = facts.group(0)
    assert '<a class="method-chip" href="/?tag=Smoker"' in facts_html
    assert '<a class="method-chip" href="/?tag=Pressure+cooker"' in facts_html
    assert "summer" not in facts_html
    # The link really filters the list.
    listing = client.get("/?tag=Smoker").text
    assert "Backyard Ribs" in listing


def test_chips_hidden_when_unticked_in_settings(tmp_path):
    client, _db, token = _client(tmp_path, _recipe(tags="Smoker"))
    client.post("/settings/recipe-page", data={"csrf_token": token, "field": ["Servings"]})
    assert "method-chip" not in client.get("/recipes/smoky-ribs").text


def test_details_form_boxes_edit_method_tags_only(tmp_path):
    client, db_path, token = _client(tmp_path, _recipe(tags="summer, Grill"))
    html = client.get("/recipes/smoky-ribs").text
    form = html.split('id="details-form"', 1)[1].split("</form>", 1)[0]
    assert '<input type="checkbox" name="methods" value="Grill" checked>' in form
    assert '<input type="checkbox" name="methods" value="Smoker">' in form
    response = client.post(
        "/recipes/smoky-ribs/details",
        data={"csrf_token": token, "tags": "summer, Grill", "methods_form": "1", "methods": ["Smoker"]},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert _tags(db_path, "smoky-ribs") == "summer, Smoker"


# --- Settings: preview, then apply -------------------------------------------

def test_settings_preview_writes_nothing_then_confirm_applies(tmp_path):
    client, db_path, token = _client(
        tmp_path,
        _recipe("smoky-ribs", "Smoked Ribs", tags="summer"),
        _recipe("pot-beans", "Instant Pot Beans"),
        _recipe("oven-ribs", "Oven Ribs", tags="Oven", steps=["Grill to finish."]),
        _recipe("plain-salad", "Plain Salad", steps=["Toss."]),
    )
    assert 'href="/settings/cooking-methods"' in client.get("/settings").text
    preview = client.get("/settings/cooking-methods").text
    assert "Smoker" in preview and "Smoked Ribs" in preview
    assert "Pressure cooker" in preview and "Instant Pot Beans" in preview
    assert "would add a cooking-method tag to 2 recipes" in preview
    assert 'name="csrf_token"' in preview
    # Nothing written by the preview.
    assert _tags(db_path, "smoky-ribs") == "summer"
    assert _tags(db_path, "pot-beans") == ""

    # Without the CSRF token the apply is refused and nothing changes.
    refused = client.post("/settings/cooking-methods", data={"confirm": "yes"})
    assert refused.status_code == 403
    assert _tags(db_path, "smoky-ribs") == "summer"

    done = client.post("/settings/cooking-methods", data={"csrf_token": token, "confirm": "yes"})
    assert done.status_code == 200
    assert "Added cooking-method tags to 2 recipes" in done.text
    assert _tags(db_path, "smoky-ribs") == "summer, Smoker"
    assert _tags(db_path, "pot-beans") == "Pressure cooker"
    # The owner's own method choice is untouched (no Grill added), and nothing was removed.
    assert _tags(db_path, "oven-ribs") == "Oven"
    assert _tags(db_path, "plain-salad") == ""
    # Running it again finds nothing more to add.
    assert "Nothing to add" in client.get("/settings/cooking-methods").text


# --- import: guesses pre-filled on the review page ------------------------------

RIBS_PAGE = """SMOKED RIBS

Ingredients
2 racks pork ribs
1 Tbsp. smoked paprika

Instructions
Rub the ribs with paprika.
Smoke at 225F for 5 hours.

Serves 4.
"""


def test_file_import_review_page_has_method_tags_prefilled(tmp_path):
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    from test_cookbook_import import fields

    client, _db, token = _client(tmp_path)
    page = client.post("/import", data={"csrf_token": token},
                       files=[("file", ("ribs.txt", RIBS_PAGE.encode(), "text/plain"))])
    assert page.status_code == 200
    form = fields(page.text)
    [markdown] = [form[k] for k in sorted(form) if k.startswith("markdown-") and form[k]]
    assert methods.split_tags(parse_markdown(markdown).info.get("Tags")) == ["Smoker"]
