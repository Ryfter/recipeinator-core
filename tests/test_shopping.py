"""Shopping list merging, storage, routes, and page scripts."""

from __future__ import annotations

from fractions import Fraction
import json
import re
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.shopping import merge_ingredients
from recipeinator.store import open_store
from recipeinator.web import create_app

NODE = shutil.which("node")
SCRIPT_RE = re.compile(
    r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>",
    re.DOTALL | re.IGNORECASE,
)


def _ing(
    amount: str | None,
    unit: str | None,
    name: str,
    preparation: str | None = None,
) -> Ingredient:
    return Ingredient(amount=amount, unit=unit, name=name, preparation=preparation)


def _recipe(title: str, *ingredients: Ingredient) -> Recipe:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "recipe"
    return Recipe(
        title=title,
        recipe_id=slug,
        ingredients=list(ingredients),
        instructions=["Mix."],
    )


def _one(lines: list) -> object:
    assert len(lines) == 1
    return lines[0]


def test_merge_sums_fractions_as_friendly_text() -> None:
    lines = merge_ingredients(
        [
            (_recipe("Pancakes", _ing("1", "cup", "flour")), Fraction(1, 1)),
            (_recipe("Waffles", _ing("1/2", "cup", "flour")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.name == "flour"
    assert line.amount == "1 ½"
    assert line.unit == "cup"
    assert line.recipes == ("Pancakes", "Waffles")


def test_merge_applies_scale_factor_exactly() -> None:
    lines = merge_ingredients(
        [(_recipe("Pancakes", _ing("1/2", "cup", "flour")), Fraction(3, 1))]
    )
    line = _one(lines)
    assert line.amount == "1 ½"
    assert line.unit == "cup"


def test_merge_decimal_amount_prints_fraction_not_long_decimal() -> None:
    lines = merge_ingredients(
        [(_recipe("Pancakes", _ing("1.5", "cup", "flour")), Fraction(1, 1))]
    )
    assert _one(lines).amount == "1 ½"


def test_merge_thirds_add_exactly() -> None:
    recipe = _recipe("Pancakes", _ing("1/3", "cup", "flour"))
    lines = merge_ingredients([(recipe, Fraction(1, 1))] * 3)
    line = _one(lines)
    assert line.amount == "1"
    assert line.recipes == ("Pancakes",)


@pytest.mark.parametrize(
    "unit_a,unit_b,amount_a,amount_b,expected_amount,expected_unit,name",
    [
        ("tsp", "teaspoon", "1", "1", "2", "tsp", "salt"),
        ("tbsp", "tablespoon", "1", "2", "3", "tbsp", "oil"),
        ("cup", "cups", "1", "1", "2", "cup", "flour"),
        ("oz", "ounce", "1", "2", "3", "oz", "cheese"),
        ("lb", "pounds", "1", "1", "2", "lb", "flour"),
        ("g", "grams", "100", "50", "150", "g", "flour"),
        ("ml", "milliliters", "100", "50", "150", "ml", "milk"),
        ("l", "liter", "1", "1", "2", "l", "milk"),
        ("clove", "cloves", "1", "2", "3", "clove", "garlic"),
        ("can", "cans", "1", "1", "2", "can", "tomato"),
        ("pinch", "pinches", "1", "1", "2", "pinch", "salt"),
    ],
)
def test_unit_spellings_fold(
    unit_a, unit_b, amount_a, amount_b, expected_amount, expected_unit, name
) -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing(amount_a, unit_a, name)), Fraction(1, 1)),
            (_recipe("Two", _ing(amount_b, unit_b, name)), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.amount == expected_amount
    assert line.unit == expected_unit
    assert line.recipes == ("One", "Two")


def test_name_case_whitespace_and_plural_fold() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("1", None, " Tomato ")), Fraction(1, 1)),
            (_recipe("Two", _ing("2", None, "tomatoes")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.name == "Tomato"
    assert line.amount == "3"
    assert line.unit == ""
    assert line.recipes == ("One", "Two")


def test_different_units_stay_separate() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("1", "cup", "flour")), Fraction(1, 1)),
            (_recipe("Two", _ing("100", "g", "flour")), Fraction(1, 1)),
        ]
    )
    assert [(line.amount, line.unit) for line in lines] == [
        ("1", "cup"),
        ("100", "g"),
    ]


def test_teaspoons_never_convert_to_tablespoons() -> None:
    rolled = merge_ingredients(
        [
            (_recipe("One", _ing("1", "tsp", "salt")), Fraction(1, 1)),
            (_recipe("Two", _ing("2", "teaspoons", "salt")), Fraction(1, 1)),
        ]
    )
    rolled_line = _one(rolled)
    assert rolled_line.amount == "3"
    assert rolled_line.unit == "tsp"

    three_tsp = merge_ingredients(
        [(_recipe("One", _ing("3", "tsp", "salt")), Fraction(1, 1))]
    )
    three_line = _one(three_tsp)
    assert three_line.amount == "3"
    assert three_line.unit == "tsp"

    tablespoons = merge_ingredients(
        [(_recipe("One", _ing("4", "tbsp", "salt")), Fraction(1, 1))]
    )
    tablespoon_line = _one(tablespoons)
    assert tablespoon_line.amount == "4"
    assert tablespoon_line.unit == "tbsp"


def test_no_amount_ingredient_merges_once_with_empty_amount_and_unit() -> None:
    lines = merge_ingredients(
        [
            (
                _recipe("Waffles", _ing(None, None, "salt", "to taste")),
                Fraction(1, 1),
            ),
            (
                _recipe("Pancakes", _ing("to taste", None, "salt")),
                Fraction(1, 1),
            ),
        ]
    )
    line = _one(lines)
    assert line.name == "salt"
    assert line.amount == ""
    assert line.unit == ""
    assert line.recipes == ("Pancakes", "Waffles")


def test_preparation_notes_are_dropped_from_shopping_name() -> None:
    lines = merge_ingredients(
        [
            (
                _recipe("One", _ing("1", None, "onion", "diced")),
                Fraction(1, 1),
            ),
            (
                _recipe("Two", _ing("1", None, "onion, sliced")),
                Fraction(1, 1),
            ),
        ]
    )
    line = _one(lines)
    assert line.name == "onion"
    assert line.amount == "2"
    assert line.recipes == ("One", "Two")


def test_recipes_are_sorted_without_duplicates() -> None:
    pancakes = _recipe("Pancakes", _ing("1", "cup", "flour"))
    waffles = _recipe("Waffles", _ing("1", "cup", "flour"))
    lines = merge_ingredients(
        [
            (waffles, Fraction(1, 1)),
            (pancakes, Fraction(1, 1)),
            (waffles, Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.amount == "3"
    assert line.recipes == ("Pancakes", "Waffles")


def test_result_is_sorted_by_name() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("1", None, "zucchini")), Fraction(1, 1)),
            (_recipe("Two", _ing("1", None, "apple")), Fraction(1, 1)),
        ]
    )
    assert [line.name for line in lines] == ["apple", "zucchini"]


def test_empty_input_gives_empty_list() -> None:
    assert merge_ingredients([]) == []


def test_unparseable_amount_is_kept_and_not_merged() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("some", "tsp", "salt")), Fraction(1, 1)),
            (_recipe("Two", _ing("1", "tsp", "salt")), Fraction(1, 1)),
        ]
    )
    assert len(lines) == 2
    assert {line.amount for line in lines} == {"some", "1"}
    odd = next(line for line in lines if line.amount == "some")
    assert odd.recipes == ("One",)


def test_range_amount_is_kept_and_not_merged() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("1-2", "cup", "flour")), Fraction(1, 1)),
            (_recipe("Two", _ing("1", "cup", "flour")), Fraction(1, 1)),
        ]
    )
    assert len(lines) == 2
    assert {line.amount for line in lines} == {"1-2", "1"}


def _markdown(recipe_id: str, title: str, ingredients: list[Ingredient]) -> str:
    return render_markdown(
        Recipe(
            title=title,
            recipe_id=recipe_id,
            info={"Category": "Test"},
            ingredients=ingredients,
            instructions=["Mix."],
        )
    )


def _make_client(tmp_path):
    db = tmp_path / "shopping.db"
    pancakes = [
        _ing("1", "cup", "flour"),
        _ing("1", None, "egg"),
        _ing(None, None, "salt", "to taste"),
    ]
    waffles = [
        _ing("1", "cup", "flour"),
        _ing("1", None, "egg"),
        _ing("1", "cup", "milk"),
    ]
    with open_store(db) as store:
        assert store.add_markdown(_markdown("pancakes", "Pancakes", pancakes)) == []
        assert store.add_markdown(_markdown("waffles", "Waffles", waffles)) == []
    return db, TestClient(create_app(db))


def _csrf(client: TestClient) -> str:
    for path in ("/", "/recipes/pancakes", "/shopping"):
        response = client.get(path)
        match = re.search(r'name="csrf_token" value="([^"]+)"', response.text)
        if match:
            return match.group(1)
    raise AssertionError("no csrf token found")


def _post(client: TestClient, path: str, pairs: list[tuple[str, str]]):
    from urllib.parse import urlencode

    body = urlencode([("csrf_token", _csrf(client)), *pairs])
    return client.post(
        path,
        content=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )


def _stored(db) -> list:
    with open_store(db) as store:
        try:
            raw = store.get_setting("shopping_list")
        except TypeError:
            raw = store.get_setting("shopping_list", "")
    if not raw:
        return []
    return json.loads(raw)


def test_add_recipe_to_shopping_list(tmp_path) -> None:
    db, client = _make_client(tmp_path)
    response = _post(client, "/shopping/add", [("recipe_id", "pancakes")])
    assert response.status_code == 303
    assert response.headers["location"] == "/shopping"
    assert _stored(db) == [{"id": "pancakes", "scale": "1"}]

    page = client.get("/shopping")
    assert page.status_code == 200
    assert 'href="/recipes/pancakes"' in page.text
    assert "Pancakes" in page.text
    assert "Scale: 1" in page.text
    assert "Remove" in page.text


def test_add_with_scale_2(tmp_path) -> None:
    db, client = _make_client(tmp_path)
    response = _post(
        client,
        "/shopping/add",
        [("recipe_id", "pancakes"), ("scale", "2")],
    )
    assert response.status_code == 303
    assert _stored(db) == [{"id": "pancakes", "scale": "2"}]

    page = client.get("/shopping")
    assert "Scale: 2" in page.text
    assert "2 cups flour — Pancakes" in page.text


def test_add_same_recipe_replaces_scale_without_duplicating(tmp_path) -> None:
    db, client = _make_client(tmp_path)
    assert (
        _post(client, "/shopping/add", [("recipe_id", "pancakes")]).status_code
        == 303
    )
    assert (
        _post(
            client,
            "/shopping/add",
            [("recipe_id", "pancakes"), ("scale", "2")],
        ).status_code
        == 303
    )
    assert _stored(db) == [{"id": "pancakes", "scale": "2"}]

    page = client.get("/shopping")
    assert page.text.count('href="/recipes/pancakes"') == 1


def test_remove_from_shopping_list(tmp_path) -> None:
    db, client = _make_client(tmp_path)
    assert (
        _post(client, "/shopping/add", [("recipe_id", "pancakes")]).status_code
        == 303
    )
    response = _post(client, "/shopping/remove", [("recipe_id", "pancakes")])
    assert response.status_code == 303
    assert response.headers["location"] == "/shopping"
    assert _stored(db) == []

    page = client.get("/shopping")
    assert (
        "Your shopping list is empty. Add recipes from a recipe's Menu or from the recipe list."
        in page.text
    )


def test_clear_shopping_list(tmp_path) -> None:
    db, client = _make_client(tmp_path)
    assert (
        _post(
            client,
            "/shopping/add",
            [("recipe_id", "pancakes"), ("recipe_id", "waffles")],
        ).status_code
        == 303
    )
    response = _post(client, "/shopping/clear", [])
    assert response.status_code == 303
    assert _stored(db) == []

    page = client.get("/shopping")
    assert (
        "Your shopping list is empty. Add recipes from a recipe's Menu or from the recipe list."
        in page.text
    )


def test_add_unknown_recipe_id_is_404(tmp_path) -> None:
    db, client = _make_client(tmp_path)
    response = _post(client, "/shopping/add", [("recipe_id", "missing")])
    assert response.status_code == 404
    assert _stored(db) == []


def test_shopping_page_merges_two_recipes(tmp_path) -> None:
    _db, client = _make_client(tmp_path)
    assert (
        _post(
            client,
            "/shopping/add",
            [("recipe_id", "pancakes"), ("recipe_id", "waffles")],
        ).status_code
        == 303
    )

    page = client.get("/shopping")
    assert page.status_code == 200
    assert 'href="/recipes/pancakes"' in page.text
    assert 'href="/recipes/waffles"' in page.text
    assert "2 cups flour — Pancakes, Waffles" in page.text
    assert 'type="checkbox"' in page.text
    assert "shopping-checked" in page.text
    assert "localStorage" in page.text
    assert "Uncheck all" in page.text
    assert "Clear the list" in page.text
    assert "Print" in page.text
    assert "window.print" in page.text
    assert "@media print" in page.text


def test_shopping_empty_state(tmp_path) -> None:
    _db, client = _make_client(tmp_path)
    page = client.get("/shopping")
    assert page.status_code == 200
    assert (
        "Your shopping list is empty. Add recipes from a recipe's Menu or from the recipe list."
        in page.text
    )


def test_shopping_count_in_nav(tmp_path) -> None:
    _db, client = _make_client(tmp_path)
    assert (
        _post(client, "/shopping/add", [("recipe_id", "pancakes")]).status_code
        == 303
    )
    assert "Shopping list (1)" in client.get("/").text

    assert (
        _post(client, "/shopping/add", [("recipe_id", "waffles")]).status_code
        == 303
    )
    assert "Shopping list (2)" in client.get("/").text
    assert "Shopping list (2)" in client.get("/recipes/pancakes").text


@pytest.mark.skipif(NODE is None, reason="node is not installed")
@pytest.mark.parametrize("path", ["/shopping", "/", "/recipes/pancakes"])
def test_shopping_inline_scripts_parse(tmp_path, path) -> None:
    _db, client = _make_client(tmp_path)
    assert (
        _post(client, "/shopping/add", [("recipe_id", "pancakes")]).status_code
        == 303
    )
    response = client.get(path)
    assert response.status_code == 200
    for i, script in enumerate(SCRIPT_RE.findall(response.text)):
        if not script.strip():
            continue
        out = subprocess.run(
            [NODE, "--check", "--input-type=commonjs", "-"],
            input=script,
            text=True,
            capture_output=True,
            timeout=30,
        )
        assert out.returncode == 0, f"{path} script #{i}: {out.stderr[:400]}"
