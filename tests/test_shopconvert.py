"""Shopping list cross-unit merging and the unit-switch control."""

from __future__ import annotations

from fractions import Fraction
import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.shopping import Alternative, ShoppingLine, merge_ingredients
from recipeinator.store import open_store
from recipeinator.web import create_app

NODE = shutil.which("node")
SCRIPT_RE = re.compile(
    r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>",
    re.DOTALL | re.IGNORECASE,
)


def _ing(amount, unit, name, preparation=None):
    return Ingredient(amount=amount, unit=unit, name=name, preparation=preparation)


def _recipe(title, *ingredients):
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "recipe"
    return Recipe(
        title=title,
        recipe_id=slug,
        ingredients=list(ingredients),
        instructions=["Mix."],
    )


def _one(lines):
    assert len(lines) == 1
    return lines[0]


def _alts(line):
    return tuple((alternative.amount, alternative.unit) for alternative in line.alternatives)


def test_shopping_line_alternatives_default_to_empty() -> None:
    line = ShoppingLine(name="flour", amount="1", unit="cup", recipes=())
    assert line.alternatives == ()
    assert Alternative(amount="240", unit="ml") == Alternative(amount="240", unit="ml")


def test_tbsp_plus_tsp_merges_to_friendly_tablespoons() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("1", "tbsp", "oil")), Fraction(1, 1)),
            (_recipe("Two", _ing("1", "tsp", "oil")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.amount == "1 ⅓"
    assert line.unit == "tbsp"
    assert line.recipes == ("One", "Two")
    assert _alts(line) == (
        ("4", "tsp"),
        ("¼", "cup"),
        ("20", "ml"),
        ("0.02", "l"),
    )


def test_cup_plus_ml_merges_to_friendly_cups() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("1", "cup", "flour")), Fraction(1, 1)),
            (_recipe("Two", _ing("100", "ml", "flour")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.amount == "1 ½"
    assert line.unit == "cup"
    assert _alts(line) == (
        ("68", "tsp"),
        ("22 ⅔", "tbsp"),
        ("340", "ml"),
        ("0.34", "l"),
    )


def test_oz_plus_lb_merges_to_friendly_pounds() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("8", "oz", "cheese")), Fraction(1, 1)),
            (_recipe("Two", _ing("1", "lb", "cheese")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.amount == "1.5"
    assert line.unit == "lb"
    assert _alts(line) == (
        ("24.2", "oz"),
        ("680", "g"),
        ("0.68", "kg"),
    )


def test_metric_only_volume_stays_metric() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("500", "ml", "milk")), Fraction(1, 1)),
            (_recipe("Two", _ing("1", "l", "milk")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.amount == "1.5"
    assert line.unit == "l"
    assert _alts(line) == (
        ("300", "tsp"),
        ("100", "tbsp"),
        ("6 ¼", "cup"),
        ("1500", "ml"),
    )


def test_metric_only_weight_stays_metric() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("500", "g", "flour")), Fraction(1, 1)),
            (_recipe("Two", _ing("1", "kg", "flour")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.amount == "1.5"
    assert line.unit == "kg"
    assert _alts(line) == (
        ("53.6", "oz"),
        ("3.3", "lb"),
        ("1500", "g"),
    )


def test_mixed_metric_and_us_becomes_us() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("100", "ml", "honey")), Fraction(1, 1)),
            (_recipe("Two", _ing("1", "tsp", "honey")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.amount == "½"
    assert line.unit == "cup"


def test_same_unit_amount_is_unchanged_and_has_no_alternatives() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("1", "tsp", "salt")), Fraction(1, 1)),
            (_recipe("Two", _ing("2", "teaspoons", "salt")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.amount == "3"
    assert line.unit == "tsp"
    assert line.alternatives == ()

    single = _one(
        merge_ingredients(
            [(_recipe("One", _ing("500", "ml", "milk")), Fraction(1, 1))]
        )
    )
    assert single.amount == "500"
    assert single.unit == "ml"
    assert single.alternatives == ()


def test_cup_and_grams_stay_separate() -> None:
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
    assert all(line.alternatives == () for line in lines)


def test_count_units_merge_only_when_the_same() -> None:
    cloves = _one(
        merge_ingredients(
            [
                (_recipe("One", _ing("1", "clove", "garlic")), Fraction(1, 1)),
                (_recipe("Two", _ing("2", "cloves", "garlic")), Fraction(1, 1)),
            ]
        )
    )
    assert (cloves.amount, cloves.unit, cloves.alternatives) == ("3", "clove", ())

    cans = _one(
        merge_ingredients(
            [
                (_recipe("One", _ing("1", "can", "beans")), Fraction(1, 1)),
                (_recipe("Two", _ing("2", "cans", "beans")), Fraction(1, 1)),
            ]
        )
    )
    assert (cans.amount, cans.unit, cans.alternatives) == ("3", "can", ())

    separate = merge_ingredients(
        [
            (_recipe("One", _ing("1", "pinch", "salt")), Fraction(1, 1)),
            (_recipe("Two", _ing("1", "tsp", "salt")), Fraction(1, 1)),
        ]
    )
    assert [(line.amount, line.unit) for line in separate] == [
        ("1", "pinch"),
        ("1", "tsp"),
    ]
    assert all(line.alternatives == () for line in separate)

    eggs = _one(
        merge_ingredients(
            [
                (_recipe("One", _ing("1", None, "egg")), Fraction(1, 1)),
                (_recipe("Two", _ing("2", None, "egg")), Fraction(1, 1)),
            ]
        )
    )
    assert (eggs.amount, eggs.unit, eggs.alternatives) == ("3", "", ())


def test_no_amount_line_has_no_alternatives() -> None:
    line = _one(
        merge_ingredients(
            [
                (_recipe("One", _ing(None, None, "salt")), Fraction(1, 1)),
                (_recipe("Two", _ing("to taste", None, "salt")), Fraction(1, 1)),
            ]
        )
    )
    assert line.amount == ""
    assert line.unit == ""
    assert line.alternatives == ()


def test_fluid_ounce_spellings_fold_and_pint_merges_with_cup() -> None:
    fluid = _one(
        merge_ingredients(
            [
                (_recipe("One", _ing("1", "fl oz", "milk")), Fraction(1, 1)),
                (_recipe("Two", _ing("1", "fluid ounce", "milk")), Fraction(1, 1)),
            ]
        )
    )
    assert (fluid.amount, fluid.unit) == ("2", "fl oz")

    pint = _one(
        merge_ingredients(
            [
                (_recipe("One", _ing("1", "pint", "milk")), Fraction(1, 1)),
                (_recipe("Two", _ing("1", "cup", "milk")), Fraction(1, 1)),
            ]
        )
    )
    assert (pint.amount, pint.unit) == ("3", "cup")


def test_tiny_cup_alternative_is_omitted() -> None:
    line = _one(
        merge_ingredients(
            [
                (_recipe("One", _ing("1", "tsp", "sugar")), Fraction(1, 1)),
                (_recipe("Two", _ing("1", "ml", "sugar")), Fraction(1, 1)),
            ]
        )
    )
    assert (line.amount, line.unit) == ("1 ¼", "tsp")
    assert _alts(line) == (
        ("⅓", "tbsp"),
        ("5", "ml"),
        ("0.01", "l"),
    )


def test_huge_ml_alternative_is_omitted() -> None:
    line = _one(
        merge_ingredients(
            [
                (_recipe("One", _ing("10", "gallon", "milk")), Fraction(1, 1)),
                (_recipe("Two", _ing("1", "cup", "milk")), Fraction(1, 1)),
            ]
        )
    )
    assert (line.amount, line.unit) == ("161", "cup")
    assert tuple(unit for _amount, unit in _alts(line)) == ("tsp", "tbsp", "l")


def _markdown(recipe_id, title, ingredients):
    return render_markdown(
        Recipe(
            title=title,
            recipe_id=recipe_id,
            info={"Category": "Test"},
            ingredients=ingredients,
            instructions=["Mix."],
        )
    )


def _make_client(tmp_path, specs):
    db = tmp_path / "shopping-convert.db"
    with open_store(db) as store:
        for recipe_id, title, ingredients in specs:
            assert store.add_markdown(_markdown(recipe_id, title, ingredients)) == []
    return db, TestClient(create_app(db))


def _csrf(client):
    for path in ("/", "/shopping"):
        response = client.get(path)
        match = re.search(r'name="csrf_token" value="([^"]+)"', response.text)
        if match:
            return match.group(1)
    raise AssertionError("no csrf token found")


def _add(client, *recipe_ids):
    from urllib.parse import urlencode

    pairs = [("csrf_token", _csrf(client))]
    pairs.extend(("recipe_id", recipe_id) for recipe_id in recipe_ids)
    return client.post(
        "/shopping/add",
        content=urlencode(pairs),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )


def _mixed_client(tmp_path):
    _db, client = _make_client(
        tmp_path,
        [
            (
                "pancakes",
                "Pancakes",
                [
                    _ing("1", "tbsp", "oil"),
                    _ing("1", "cup", "flour"),
                    _ing("1", None, "egg"),
                ],
            ),
            (
                "waffles",
                "Waffles",
                [
                    _ing("1", "tsp", "oil"),
                    _ing("100", "ml", "flour"),
                    _ing("1", "cup", "milk"),
                ],
            ),
        ],
    )
    assert _add(client, "pancakes", "waffles").status_code == 303
    return client


def test_shopping_page_unit_switch_button_and_data(tmp_path) -> None:
    client = _mixed_client(tmp_path)
    page = client.get("/shopping")
    assert page.status_code == 200
    assert page.text.count('<button type="button" class="unit-switch"') == 2
    assert 'aria-label="Show other units"' in page.text
    assert ".unit-switch:hover::after" in page.text
    assert ".unit-switch:focus-visible::after" in page.text
    assert "attr(data-tip)" in page.text
    assert "prefers-reduced-motion" in page.text
    assert "shopping-units" in page.text
    assert "localStorage" in page.text
    assert 'class="shopping-check"' in page.text
    assert 'data-line-name="oil"' in page.text

    alternatives = [
        json.loads(raw)
        for raw in re.findall(r"data-alternatives='([^']+)'", page.text)
    ]
    assert {"amount": "4", "unit": "tsp"} in [
        item for group in alternatives for item in group
    ]
    assert {"amount": "68", "unit": "tsp"} in [
        item for group in alternatives for item in group
    ]

    tips = re.findall(r'data-tip="([^"]+)"', page.text)
    assert "= 4 tsp = ¼ cup = 20 ml = 0.02 l" in tips
    assert "= 68 tsp = 22 ⅔ tbsp = 340 ml = 0.34 l" in tips

    bases = re.findall(
        r'data-base-amount="([^"]+)" data-base-unit="([^"]+)"', page.text
    )
    assert ("1 ⅓", "tbsp") in bases
    assert ("1 ½", "cup") in bases


def test_shopping_page_has_no_button_for_same_unit_line(tmp_path) -> None:
    _db, client = _make_client(
        tmp_path,
        [
            (
                "pancakes",
                "Pancakes",
                [_ing("1", "cup", "flour"), _ing("1", None, "egg")],
            )
        ],
    )
    assert _add(client, "pancakes").status_code == 303
    page = client.get("/shopping")
    assert page.status_code == 200
    assert "1 cup flour — Pancakes" in page.text
    assert page.text.count('<button type="button" class="unit-switch"') == 0


def test_convert_icon_file_is_served(tmp_path) -> None:
    client = _mixed_client(tmp_path)
    response = client.get("/static/convert-icon.svg")
    assert response.status_code == 200
    assert "svg" in response.headers.get("content-type", "")
    assert "<svg" in response.text
    assert "currentColor" in response.text
    assert 'width="18"' in response.text

    icon_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "recipeinator"
        / "web"
        / "static"
        / "convert-icon.svg"
    )
    icon_text = icon_path.read_text(encoding="utf-8")
    assert "<svg" in icon_text
    assert "currentColor" in icon_text
    assert "M3 7h13" in icon_text
    assert "M17 13H4" in icon_text


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_shopping_page_scripts_parse_with_node(tmp_path) -> None:
    client = _mixed_client(tmp_path)
    response = client.get("/shopping")
    assert response.status_code == 200
    scripts = [script for script in SCRIPT_RE.findall(response.text) if script.strip()]
    assert scripts
    for index, script in enumerate(scripts):
        out = subprocess.run(
            [NODE, "--check", "--input-type=commonjs", "-"],
            input=script,
            text=True,
            capture_output=True,
            timeout=30,
        )
        assert out.returncode == 0, f"script #{index}: {out.stderr[:400]}"
