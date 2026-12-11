"""Tests for display-only metric/US unit conversion."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.units import convert_ingredient
from recipeinator.web import create_app


def _ingredient(amount, unit, name="test ingredient", preparation=None):
    return Ingredient(amount=amount, unit=unit, name=name, preparation=preparation)


def _pair(amount, unit, system):
    converted = convert_ingredient(_ingredient(amount, unit), system)
    return converted.amount, converted.unit


def test_metric_volume_conversions():
    cases = [
        ("1", "cup", "240", "ml"),
        ("2", "cups", "480", "ml"),
        ("½", "cup", "120", "ml"),
        ("1 ½", "cups", "360", "ml"),
        ("1 1/2", "cups", "360", "ml"),
        ("1.5", "cups", "360", "ml"),
        ("1", "tbsp", "15", "ml"),
        ("3", "tbsp", "45", "ml"),
        ("2", "tablespoons", "30", "ml"),
        ("1", "tsp", "5", "ml"),
        ("2", "tsp", "10", "ml"),
        ("1", "fl oz", "30", "ml"),
        ("1", "fluid ounce", "30", "ml"),
        ("1", "pint", "480", "ml"),
        ("1", "quart", "960", "ml"),
        ("2", "quarts", "1.92", "l"),
        ("1", "gallon", "3.84", "l"),
        ("5", "cups", "1.2", "l"),
        ("4", "cups", "960", "ml"),
        ("1.1", "cups", "260", "ml"),
        ("0.9", "cup", "220", "ml"),
        ("⅓", "cup", "80", "ml"),
        ("1.25", "tsp", "5", "ml"),
    ]
    for amount, unit, expected_amount, expected_unit in cases:
        converted = convert_ingredient(_ingredient(amount, unit), "metric")
        assert (converted.amount, converted.unit) == (
            expected_amount,
            expected_unit,
        ), (amount, unit)


def test_metric_weight_conversions_and_rounding():
    cases = [
        ("1", "oz", "30", "g"),
        ("10", "oz", "280", "g"),
        ("4", "ounces", "110", "g"),
        ("1", "lb", "450", "g"),
        ("2", "lb", "910", "g"),
        ("3", "lb", "1.36", "kg"),
        ("5", "pounds", "2.27", "kg"),
    ]
    for amount, unit, expected_amount, expected_unit in cases:
        converted = convert_ingredient(_ingredient(amount, unit), "metric")
        assert (converted.amount, converted.unit) == (
            expected_amount,
            expected_unit,
        ), (amount, unit)


def test_us_volume_conversions():
    cases = [
        ("240", "ml", "1", "cup"),
        ("480", "ml", "2", "cup"),
        ("120", "ml", "½", "cup"),
        ("60", "ml", "¼", "cup"),
        ("180", "ml", "¾", "cup"),
        ("360", "ml", "1 ½", "cup"),
        ("80", "ml", "⅓", "cup"),
        ("160", "ml", "⅔", "cup"),
        ("30", "ml", "2", "tbsp"),
        ("15", "ml", "1", "tbsp"),
        ("45", "ml", "3", "tbsp"),
        ("22.5", "ml", "1 ½", "tbsp"),
        ("10", "ml", "2", "tsp"),
        ("5", "ml", "1", "tsp"),
        ("7.5", "ml", "1 ½", "tsp"),
        ("14", "ml", "2 ¾", "tsp"),
        ("1000", "ml", "4 ¼", "cup"),
        ("1", "l", "4 ¼", "cup"),
        ("2", "l", "8 ⅓", "cup"),
    ]
    for amount, unit, expected_amount, expected_unit in cases:
        converted = convert_ingredient(_ingredient(amount, unit), "us")
        assert (converted.amount, converted.unit) == (
            expected_amount,
            expected_unit,
        ), (amount, unit)


def test_us_weight_conversions():
    cases = [
        ("28", "g", "1", "oz"),
        ("56", "g", "2", "oz"),
        ("100", "g", "3.6", "oz"),
        ("227", "g", "8.1", "oz"),
        ("454", "g", "1", "lb"),
        ("500", "g", "1.1", "lb"),
        ("1000", "g", "2.2", "lb"),
        ("1", "kg", "2.2", "lb"),
        ("2", "kg", "4.4", "lb"),
    ]
    for amount, unit, expected_amount, expected_unit in cases:
        converted = convert_ingredient(_ingredient(amount, unit), "us")
        assert (converted.amount, converted.unit) == (
            expected_amount,
            expected_unit,
        ), (amount, unit)


def test_range_conversions():
    assert _pair("1-2", "cups", "metric") == ("240-480", "ml")
    assert _pair("½-1", "cup", "metric") == ("120-240", "ml")
    assert _pair("1-2", "lb", "metric") == ("450-910", "g")
    assert _pair("240-480", "ml", "us") == ("1-2", "cup")
    assert _pair("100-200", "g", "us") == ("3.6-7.1", "oz")


def test_unchanged_cases():
    already_metric = [
        _ingredient("250", "ml"),
        _ingredient("1.5", "liters"),
        _ingredient("500", "grams"),
        _ingredient("1", "kg"),
    ]
    already_us = [
        _ingredient("2", "cups"),
        _ingredient("1", "tbsp"),
        _ingredient("1", "lb"),
        _ingredient("30", "fl oz"),
    ]
    nonconvertible = [
        _ingredient("2", "cloves", "garlic"),
        _ingredient("1", "can", "tomatoes"),
        _ingredient("1", "pinch", "salt"),
        _ingredient("1", "piece", "chicken"),
        _ingredient("1", "stick", "butter"),
        _ingredient("2", "", "eggs"),
        _ingredient("2", None, "eggs"),
        _ingredient(None, "ml", "milk"),
        _ingredient("", "cup", "milk"),
        _ingredient("a handful", "ml", "flour"),
        _ingredient("to taste", "g", "salt"),
    ]
    for ingredient in already_metric:
        assert convert_ingredient(ingredient, "metric") == ingredient
    for ingredient in already_us:
        assert convert_ingredient(ingredient, "us") == ingredient
    for ingredient in nonconvertible:
        for system in ("metric", "us"):
            assert convert_ingredient(ingredient, system) == ingredient


def test_conversion_preserves_other_fields_and_original():
    ingredient = _ingredient("2", "cups", "flour", "sifted")
    converted = convert_ingredient(ingredient, "metric")
    assert (converted.amount, converted.unit) == ("480", "ml")
    assert converted.name == "flour"
    assert converted.preparation == "sifted"
    assert (ingredient.amount, ingredient.unit) == ("2", "cups")


def test_bad_system_raises():
    ingredient = _ingredient("1", "cup")
    for system in ("imperial", "", "Metric", "pounds"):
        with pytest.raises(ValueError):
            convert_ingredient(ingredient, system)


def _seeded_client(tmp_path):
    recipe = Recipe(
        title="Units Test Recipe",
        recipe_id="units-test-recipe",
        info={
            "Recipe ID": "units-test-recipe",
            "Servings": "4",
            "Status": "Untested",
            "Category": "Test",
        },
        ingredients=[
            Ingredient(amount="2", unit="cups", name="flour", preparation=None),
            Ingredient(amount="240", unit="ml", name="milk", preparation=None),
            Ingredient(amount="100", unit="g", name="sugar", preparation=None),
            Ingredient(amount="1", unit="lb", name="butter", preparation=None),
            Ingredient(
                amount="2", unit="cloves", name="garlic", preparation="minced"
            ),
        ],
        instructions=["Mix and cook."],
    )
    markdown = render_markdown(recipe)
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as store:
        problems = store.add_markdown(markdown)
    assert not problems
    client = TestClient(create_app(db_path))
    return client, db_path, markdown, recipe.recipe_id


def _page_text(html):
    text = re.sub(r"<[^>]+>", " ", html)
    return re.sub(r"\s+", " ", text)


def test_recipe_page_metric_conversion(tmp_path):
    client, _db_path, _markdown, recipe_id = _seeded_client(tmp_path)
    response = client.get(f"/recipes/{recipe_id}?units=metric")
    assert response.status_code == 200
    text = _page_text(response.text)
    assert "480 ml" in text
    assert "450 g" in text
    # The Units choice lives in the recipe Menu, not above the ingredients.
    assert "Units: Original · Metric · US" in text
    menu = response.text.split('<details id="units"', 1)[1].split("</details>", 1)[0]
    assert 'class="units-control"' in menu
    assert '<strong aria-current="true">Metric</strong>' in menu
    ingredients = response.text.split('id="ingredients"', 1)[1].split("</section>", 1)[0]
    assert "units-control" not in ingredients
    assert "Units:" not in ingredients
    assert "Converted for display; the saved recipe is unchanged." in text
    assert ">Metric</a>" not in response.text


def test_recipe_page_us_conversion(tmp_path):
    client, _db_path, _markdown, recipe_id = _seeded_client(tmp_path)
    response = client.get(f"/recipes/{recipe_id}?units=us")
    assert response.status_code == 200
    text = _page_text(response.text)
    assert "1 cup" in text
    assert "3.6 oz" in text
    assert "2 cups" in text
    assert "Converted for display; the saved recipe is unchanged." in text
    assert ">US</a>" not in response.text


def test_recipe_page_invalid_units_ignored(tmp_path):
    client, _db_path, _markdown, recipe_id = _seeded_client(tmp_path)
    response = client.get(f"/recipes/{recipe_id}?units=banana")
    assert response.status_code == 200
    text = _page_text(response.text)
    assert "2 cups" in text
    assert "240 ml" in text
    assert "Converted for display; the saved recipe is unchanged." not in text
    assert ">Original</a>" not in response.text


def test_recipe_page_units_links_keep_scale_and_servings(tmp_path):
    client, _db_path, _markdown, recipe_id = _seeded_client(tmp_path)
    response = client.get(f"/recipes/{recipe_id}?units=metric&scale=2")
    assert response.status_code == 200
    text = _page_text(response.text)
    assert "960 ml" in text
    hrefs = re.findall(r'href="([^"]+)"', response.text)
    recipe_hrefs = [
        href for href in hrefs if href.startswith(f"/recipes/{recipe_id}?")
    ]
    assert any(
        "scale=2" in href and "units=us" in href for href in recipe_hrefs
    )
    assert any(
        "scale=2" in href and "units=" not in href for href in recipe_hrefs
    )

    response = client.get(f"/recipes/{recipe_id}?units=us&servings=8")
    assert response.status_code == 200
    hrefs = re.findall(r'href="([^"]+)"', response.text)
    recipe_hrefs = [
        href for href in hrefs if href.startswith(f"/recipes/{recipe_id}?")
    ]
    assert any(
        "servings=8" in href and "units=metric" in href
        for href in recipe_hrefs
    )


def test_print_page_honors_units(tmp_path):
    client, _db_path, _markdown, recipe_id = _seeded_client(tmp_path)
    response = client.get(f"/recipes/{recipe_id}/print?units=metric")
    assert response.status_code == 200
    text = _page_text(response.text)
    assert "480 ml" in text
    assert "450 g" in text

    response = client.get(f"/recipes/{recipe_id}/print?units=us")
    assert response.status_code == 200
    text = _page_text(response.text)
    assert "1 cup" in text

    response = client.get(f"/recipes/{recipe_id}/print?units=banana")
    assert response.status_code == 200
    text = _page_text(response.text)
    assert "2 cups" in text


def test_stored_markdown_unchanged_after_viewing(tmp_path):
    client, db_path, markdown, recipe_id = _seeded_client(tmp_path)
    assert client.get(f"/recipes/{recipe_id}?units=metric").status_code == 200
    assert client.get(f"/recipes/{recipe_id}?units=us").status_code == 200
    assert (
        client.get(f"/recipes/{recipe_id}/print?units=metric").status_code == 200
    )
    with open_store(db_path) as store:
        assert store.get_markdown(recipe_id) == markdown
        stored = store.get(recipe_id)
    assert stored is not None
    assert (stored.ingredients[0].amount, stored.ingredients[0].unit) == (
        "2",
        "cups",
    )
    assert (stored.ingredients[1].amount, stored.ingredients[1].unit) == (
        "240",
        "ml",
    )
