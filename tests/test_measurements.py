"""Tests for canonical measurement normalization, parser paths, and Settings > Tidy measurements."""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction
import json
from pathlib import Path
import re

from fastapi.testclient import TestClient
import pytest

from recipeinator import cookbooks, measurements, shopping
from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.parse.ingredients import parse_ingredient_line
from recipeinator.parse.raw import parse_raw
from recipeinator.scale import scale_recipe
from recipeinator.store import open_store
from recipeinator.units import convert_ingredient
from recipeinator.web import create_app
from recipeinator.webimport import extract_recipe


def _make_recipe(
    rid: str,
    title: str,
    ingredients: list[Ingredient],
    *,
    instructions: list[str] | None = None,
    ingredient_groups: dict[int, str] | None = None,
) -> Recipe:
    return Recipe(
        title=title,
        recipe_id=rid,
        info={"Recipe ID": rid, "Servings": "4"},
        ingredients=ingredients,
        instructions=instructions or ["Mix ½ cup batter with 2 cups water.", "- Stir well."],
        ingredient_groups=ingredient_groups or {},
    )


def _client(tmp_path: Path, *recipes: Recipe) -> tuple[TestClient, Path, str]:
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as st:
        for recipe in recipes:
            assert st.add_markdown(render_markdown(recipe)) == []
    app = create_app(db_path)
    return TestClient(app), db_path, app.state.csrf_token


# ---------------------------------------------------------------------------
# Normaliser: amounts, units, ambiguous t/T, and leading bullets
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("¼", "1/4"),
        ("½", "1/2"),
        ("¾", "3/4"),
        ("⅓", "1/3"),
        ("⅔", "2/3"),
        ("⅛", "1/8"),
        ("⅜", "3/8"),
        ("⅝", "5/8"),
        ("⅞", "7/8"),
        ("1½", "1 1/2"),
        ("1 ½", "1 1/2"),
        ("2  ¾", "2 3/4"),
        ("1⁄2", "1/2"),
        ("1 1⁄4", "1 1/4"),
        ("1-1/2", "1 1/2"),
        ("0.5", "1/2"),
        ("0.25", "1/4"),
        ("0.75", "3/4"),
        ("0.125", "1/8"),
        ("0.375", "3/8"),
        ("0.625", "5/8"),
        ("0.875", "7/8"),
        ("0.33", "1/3"),
        ("0.333", "1/3"),
        ("0.67", "2/3"),
        ("0.667", "2/3"),
        ("1.5", "1 1/2"),
        ("2.25", "2 1/4"),
        # Other decimals stay as written
        ("0.4", "0.4"),
        ("1.2", "1.2"),
        ("2.75", "2 3/4"),
        ("3.14", "3.14"),
        # Ranges -> ASCII a-b
        ("1-2", "1-2"),
        ("1–2", "1-2"),
        ("1—2", "1-2"),
        ("1 to 2", "1-2"),
        ("1 ½ – 2", "1 1/2-2"),
        ("½ to ¾", "1/2-3/4"),
        ("0.5 - 1", "1/2-1"),
        # Parenthetical suffixes preserved
        ("1 (15 oz)", "1 (15 oz)"),
        ("1½ (14.5 oz)", "1 1/2 (14.5 oz)"),
        # Empty / None
        (None, None),
        ("   ", None),
    ],
)
def test_normalize_amount(raw: str | None, expected: str | None) -> None:
    assert measurements.normalize_amount(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("c.", "cup"),
        ("C.", "cup"),
        ("cups", "cup"),
        ("CUPS", "cup"),
        ("cup", "cup"),
        ("tablespoons", "tbsp"),
        ("tablespoon", "tbsp"),
        ("Tbsp.", "tbsp"),
        ("tbs.", "tbsp"),
        ("teaspoons", "tsp"),
        ("teaspoon", "tsp"),
        ("tsp.", "tsp"),
        ("lb.", "lb"),
        ("lbs", "lb"),
        ("pounds", "lb"),
        ("pound", "lb"),
        ("oz.", "oz"),
        ("ounces", "oz"),
        ("fl. oz.", "fl oz"),
        ("fluid ounces", "fl oz"),
        ("qt.", "qt"),
        ("quarts", "qt"),
        ("pt.", "pt"),
        ("pints", "pt"),
        ("gal.", "gal"),
        ("gallons", "gal"),
        ("grams", "g"),
        ("kilograms", "kg"),
        ("milliliters", "ml"),
        ("litres", "l"),
        ("pkg", "package"),
        ("pkg.", "package"),
        ("packages", "package"),
        ("pkgs", "package"),
        ("cans", "can"),
        ("cloves", "clove"),
        ("slices", "slice"),
        ("sticks", "stick"),
        ("stalks", "stalk"),
        ("bunches", "bunch"),
        ("dashes", "dash"),
        ("pinches", "pinch"),
        ("bags", "bag"),
        ("sprigs", "sprig"),
        # Unknown units stay as written
        ("whole", "whole"),
        (None, None),
    ],
)
def test_normalize_unit_table(raw: str | None, expected: str | None) -> None:
    assert measurements.normalize_unit(raw, allow_case_t=False) == expected


def test_ambiguous_t_unit_never_guessed_without_case_context() -> None:
    for raw in ("t", "t.", "T", "T."):
        assert measurements.is_ambiguous_t_unit(raw) is True
        # Cleanup mode (allow_case_t=False) never guesses
        assert measurements.normalize_unit(raw, allow_case_t=False) == raw
        # ALL CAPS source text does not preserve case -> never guesses
        assert measurements.normalize_unit(raw, allow_case_t=True, source_text="1 T SALT") == raw

    # Mixed/normal case in import parser maps t/t. -> tsp and T/T. -> tbsp
    assert measurements.normalize_unit("t", allow_case_t=True, source_text="1 t salt") == "tsp"
    assert measurements.normalize_unit("t.", allow_case_t=True, source_text="1 t. salt") == "tsp"
    assert measurements.normalize_unit("T", allow_case_t=True, source_text="1 T butter") == "tbsp"
    assert measurements.normalize_unit("T.", allow_case_t=True, source_text="1 T. butter") == "tbsp"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("- garlic", "garlic"),
        ("* olive oil", "olive oil"),
        ("• kosher salt", "kosher salt"),
        ("– black pepper", "black pepper"),
        ("— bay leaf", "bay leaf"),
        ("  -   red onion", "red onion"),
        ("plain flour", "plain flour"),
        # Guard: do not strip to empty
        ("-", "-"),
    ],
)
def test_strip_leading_bullet(raw: str, expected: str) -> None:
    assert measurements.strip_leading_bullet(raw) == expected


# ---------------------------------------------------------------------------
# Every parser path uses the shared normaliser
# ---------------------------------------------------------------------------


def test_parse_ingredient_line_canonical_and_case_t() -> None:
    assert parse_ingredient_line("- 1½ cups flour") == Ingredient("1 1/2", "cup", "flour", None)
    assert parse_ingredient_line("– 0.5 c. sugar") == Ingredient("1/2", "cup", "sugar", None)
    assert parse_ingredient_line("• 2–3 cloves garlic, minced") == Ingredient(
        "2-3", "clove", "garlic", "minced"
    )
    assert parse_ingredient_line("1 t. salt") == Ingredient("1", "tsp", "salt", None)
    assert parse_ingredient_line("1 T. butter") == Ingredient("1", "tbsp", "butter", None)
    # ALL CAPS line does not preserve case for T
    assert parse_ingredient_line("1 T SALT") == Ingredient("1", "T", "SALT", None)


def test_parse_raw_normalises_ingredients() -> None:
    raw = (
        "Herbed Lentil Soup\n\n"
        "## Ingredients\n"
        "- 1½ cups lentils\n"
        "– 2 cans broth\n"
        "• 0.5 lb. carrots, diced\n"
        "* 2 to 3 cloves garlic\n\n"
        "## Instructions\n"
        "1. Simmer ½ hour.\n"
    )
    res = parse_raw(raw, "lentil_soup.txt")
    assert res.recipe is not None
    assert res.recipe.ingredients == [
        Ingredient("1 1/2", "cup", "lentils", None),
        Ingredient("2", "can", "broth", None),
        Ingredient("1/2", "lb", "carrots", "diced"),
        Ingredient("2-3", "clove", "garlic", None),
    ]
    # Instructions untouched
    assert res.recipe.instructions == ["Simmer ½ hour."]


def test_webimport_json_ld_normalises_string_and_dict_ingredients() -> None:
    payload = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "name": "Spiced Oat Muffins",
        "recipeIngredient": [
            "- 1½ cups rolled oats",
            "0.25 c. maple syrup",
            {"amount": "¾", "unit": "tablespoons", "name": "• cinnamon"},
            {"quantity": "0.5", "unitText": "teaspoons", "name": "– nutmeg"},
        ],
        "recipeInstructions": ["Mix and bake at 375F."],
    }
    html = (
        "<html><head><script type='application/ld+json'>"
        + json.dumps(payload)
        + "</script></head><body></body></html>"
    )
    recipe = extract_recipe(html, "https://example.invalid/muffins")
    assert recipe is not None
    assert recipe.ingredients == [
        Ingredient("1 1/2", "cup", "rolled oats", None),
        Ingredient("1/4", "cup", "maple syrup", None),
        Ingredient("3/4", "tbsp", "cinnamon", None),
        Ingredient("1/2", "tsp", "nutmeg", None),
    ]


def test_cookbooks_build_markdown_normalises_ingredients() -> None:
    lines = [
        "Skillet Cornbread",
        "1½ cups cornmeal",
        "– 0.5 c. buttermilk",
        "2 packages yeast",
        "Bake until golden.",
    ]
    roles = ["title", "ingredient", "ingredient", "ingredient", "step"]
    md = cookbooks.build_markdown(lines, roles, "cornbread.txt", set(), "2026-12-10")
    assert md is not None
    parsed = parse_markdown(md)
    assert parsed.ingredients == [
        Ingredient("1 1/2", "cup", "cornmeal", None),
        Ingredient("1/2", "cup", "buttermilk", None),
        Ingredient("2", "package", "yeast", None),
    ]


def test_photo_routes_import_normalises_ingredients(tmp_path: Path) -> None:
    db_path = tmp_path / "photo.db"
    with open_store(db_path):
        pass
    app = create_app(db_path)
    client = TestClient(app)
    token = app.state.csrf_token
    txt = (
        "Lemon Bars\n\n"
        "Ingredients\n"
        "- 1½ cups flour\n"
        "0.5 lb. butter\n\n"
        "Instructions\n"
        "1. Press into pan and bake.\n"
    ).encode("utf-8")
    resp = client.post(
        "/import/photo",
        data={"csrf_token": token, "reader": "ocr"},
        files={"file": ("lemon-bars.txt", txt, "text/plain")},
    )
    assert resp.status_code == 200
    assert "| 1 1/2 | cup | flour |" in resp.text
    assert "| 1/2 | lb | butter |" in resp.text


# ---------------------------------------------------------------------------
# Scaling, unit conversion, and shopping totals on canonical amounts
# ---------------------------------------------------------------------------


def test_scaling_conversion_and_shopping_work_on_canonical_amounts() -> None:
    r1 = _make_recipe(
        "r-one",
        "Morning Pancakes",
        [
            Ingredient("1 1/2", "cup", "flour", None),
            Ingredient("1/2", "tsp", "salt", None),
            Ingredient("2-3", "tbsp", "butter", None),
            Ingredient("2", "clove", "garlic", None),
        ],
    )
    r2 = _make_recipe(
        "r-two",
        "Evening Waffles",
        [
            Ingredient("1/2", "cup", "flour", None),
            Ingredient("1", "clove", "garlic", None),
        ],
    )

    scaled = scale_recipe(r1, Fraction(2, 1))
    assert scaled.recipe.ingredients[0].amount == "3"
    assert scaled.recipe.ingredients[1].amount == "1"
    assert scaled.recipe.ingredients[2].amount == "4–6"
    assert scaled.recipe.ingredients[3].amount == "4"

    metric_flour = convert_ingredient(r1.ingredients[0], "metric")
    assert metric_flour.unit == "ml"
    assert metric_flour.amount == "360"

    metric_butter = convert_ingredient(r1.ingredients[2], "metric")
    assert metric_butter.unit == "ml"
    assert metric_butter.amount == "30-45"

    lines = shopping.merge_ingredients([(r1, Fraction(1, 1)), (r2, Fraction(1, 1))])
    by_name = {line.name: line for line in lines}
    assert by_name["flour"].amount == "2"
    assert by_name["flour"].unit == "cup"
    assert by_name["garlic"].amount == "3"
    assert by_name["garlic"].unit == "clove"


# ---------------------------------------------------------------------------
# Library cleanup UI: preview, apply, stale skip, ambiguous choice, backup
# ---------------------------------------------------------------------------


def test_settings_links_to_tidy_measurements_and_preview_writes_nothing(tmp_path: Path) -> None:
    r_messy = _make_recipe(
        "messy-soup",
        "Messy Soup",
        [
            Ingredient("1 ½", "cups", "- carrots", "diced"),
            Ingredient("0.5", "c.", "celery", None),
            Ingredient("1", "t.", "salt", None),
        ],
        instructions=["Simmer ½ cup broth with - 2 cups water."],
    )
    client, db_path, _token = _client(tmp_path, r_messy)

    settings_resp = client.get("/settings")
    assert settings_resp.status_code == 200
    assert "/settings/measurements" in settings_resp.text

    with open_store(db_path) as st:
        before_md = st.get_markdown("messy-soup")

    preview = client.get("/settings/measurements")
    assert preview.status_code == 200
    html = preview.text
    assert 'id="group-bullets"' in html
    assert 'id="group-fractions"' in html
    assert 'id="group-units"' in html
    assert 'id="group-ambiguous"' in html
    assert "- carrots" in html
    assert "1 1/2" in html
    assert "cup" in html
    assert "Leave as written" in html
    assert 'href="/settings/measurements?select=all"' in html
    assert 'href="/settings/measurements?select=none"' in html
    # All checkboxes ticked by default
    assert 'type="checkbox" name="recipe_id" value="messy-soup" checked' in html

    # Clear all works without JS
    cleared = client.get("/settings/measurements?select=none")
    assert cleared.status_code == 200
    assert 'value="messy-soup" checked' not in cleared.text

    # Preview wrote nothing and created no backup
    with open_store(db_path) as st:
        assert st.get_markdown("messy-soup") == before_md
    assert list(tmp_path.glob("*.pre-tidy-*.bak")) == []


def test_apply_changes_only_chosen_recipes_and_only_ingredient_cells(tmp_path: Path) -> None:
    r1 = _make_recipe(
        "first-dish",
        "First Dish",
        [
            Ingredient("1 ½", "cups", "- oats", None),
            Ingredient("1", "t.", "salt", None),
            Ingredient("2", "T.", "oil", None),
        ],
        instructions=["Stir ½ cup oats with 2 cups milk.", "- Do not change this step."],
        ingredient_groups={0: "Base"},
    )
    r2 = _make_recipe(
        "second-dish",
        "Second Dish",
        [Ingredient("¾", "cups", "- rice", None)],
        instructions=["Boil ¾ cup rice."],
    )
    client, db_path, token = _client(tmp_path, r1, r2)

    with open_store(db_path) as st:
        md1_before = st.get_markdown("first-dish")
        md2_before = st.get_markdown("second-dish")

    # Apply ONLY first-dish; choose tsp for salt (idx 1) and leave oil (idx 2)
    resp = client.post(
        "/settings/measurements",
        data={
            "csrf_token": token,
            "confirm": "yes",
            "recipe_id": ["first-dish"],
            "digest__first-dish": measurements.markdown_digest(md1_before),
            "digest__second-dish": measurements.markdown_digest(md2_before),
            "choice__first-dish__1": "tsp",
            "choice__first-dish__2": "leave",
        },
    )
    assert resp.status_code == 200
    assert 'id="measurements-applied"' in resp.text

    with open_store(db_path) as st:
        after1 = parse_markdown(st.get_markdown("first-dish"))
        md2_after = st.get_markdown("second-dish")

    # Chosen recipe updated: bullets, fractions, units, and explicit choice applied; 'leave' untouched
    assert after1.ingredients == [
        Ingredient("1 1/2", "cup", "oats", None),
        Ingredient("1", "tsp", "salt", None),
        Ingredient("2", "T.", "oil", None),
    ]
    assert after1.ingredient_groups == {0: "Base"}
    # Instructions never touched
    assert after1.instructions == [
        "Stir ½ cup oats with 2 cups milk.",
        "- Do not change this step.",
    ]
    # Unchosen recipe completely untouched
    assert md2_after == md2_before

    # Backup created beside the database
    backups = list(tmp_path.glob("recipes.db.pre-tidy-*.bak"))
    assert len(backups) == 1


def test_stale_recipe_skipped_on_apply(tmp_path: Path) -> None:
    r1 = _make_recipe(
        "changing-dish",
        "Changing Dish",
        [Ingredient("½", "cups", "- beans", None)],
    )
    client, db_path, token = _client(tmp_path, r1)

    with open_store(db_path) as st:
        preview_digest = measurements.markdown_digest(st.get_markdown("changing-dish"))
        # Simulate another edit after the preview was loaded
        edited = render_markdown(
            _make_recipe(
                "changing-dish",
                "Changing Dish",
                [Ingredient("½", "cups", "- beans", "rinsed")],
            )
        )
        assert st.save_markdown("changing-dish", edited) == []

    resp = client.post(
        "/settings/measurements",
        data={
            "csrf_token": token,
            "confirm": "yes",
            "recipe_id": ["changing-dish"],
            "digest__changing-dish": preview_digest,
        },
    )
    assert resp.status_code == 200
    assert 'id="measurements-skipped-list"' in resp.text
    assert "Changing Dish" in resp.text

    # Recipe still has the concurrent edit, untouched by cleanup
    with open_store(db_path) as st:
        after = parse_markdown(st.get_markdown("changing-dish"))
    assert after.ingredients == [Ingredient("½", "cups", "- beans", "rinsed")]
    # No writes happened so no backup needed
    assert list(tmp_path.glob("recipes.db.pre-tidy-*.bak")) == []


def test_post_requires_confirm_and_csrf(tmp_path: Path) -> None:
    r1 = _make_recipe("dish-a", "Dish A", [Ingredient("½", "cups", "milk", None)])
    client, db_path, token = _client(tmp_path, r1)

    with open_store(db_path) as st:
        before_md = st.get_markdown("dish-a")

    # Missing confirm=yes -> redirect, no change
    r_no_confirm = client.post(
        "/settings/measurements",
        data={"csrf_token": token, "recipe_id": ["dish-a"]},
        follow_redirects=False,
    )
    assert r_no_confirm.status_code == 303
    assert r_no_confirm.headers["location"] == "/settings/measurements"

    # Bad CSRF -> 403
    r_bad_csrf = client.post(
        "/settings/measurements",
        data={"csrf_token": "wrong", "confirm": "yes", "recipe_id": ["dish-a"]},
    )
    assert r_bad_csrf.status_code == 403

    with open_store(db_path) as st:
        assert st.get_markdown("dish-a") == before_md


def test_tidy_backup_keeps_newest_three(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "library.db"
    with open_store(db_path) as st:
        base = datetime(2026, 12, 10, 12, 0, 0)
        created: list[Path] = []
        for i in range(5):
            monkeypatch.setattr(
                measurements, "_now", lambda i=i: base + timedelta(seconds=i * 10)
            )
            created.append(measurements.backup_before_tidy(st._conn, db_path))
        remaining = sorted(tmp_path.glob("library.db.pre-tidy-*.bak"))
        assert len(remaining) == 3
        assert remaining == sorted(created[-3:])
        # Newest backup is a valid SQLite copy
        with open_store(remaining[-1]) as bak_store:
            assert bak_store.list_recipes() == []
