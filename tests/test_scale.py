"""Tests for recipeinator.scale."""

from __future__ import annotations

from fractions import Fraction
import subprocess
import sys

import pytest

from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.scale import (
    METRIC_UNITS,
    ScaledAmount,
    ScaleResult,
    factor_text,
    format_quantity,
    parse_factor,
    scale_amount,
    scale_recipe,
    scale_servings,
    servings_number,
)


def test_scale_imports_without_web_stack() -> None:
    code = """
import sys
for mod in ("fastapi", "starlette", "uvicorn", "jinja2"):
    sys.modules[mod] = None
import recipeinator.scale
print("ok")
"""
    res = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "ok"


def test_metric_units_contains_expected() -> None:
    for unit in (
        "g",
        "gram",
        "grams",
        "kg",
        "mg",
        "ml",
        "milliliter",
        "milliliters",
        "millilitre",
        "millilitres",
        "l",
        "liter",
        "liters",
        "litre",
        "litres",
        "cl",
        "dl",
    ):
        assert unit in METRIC_UNITS


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2", Fraction(2)),
        ("  2  ", Fraction(2)),
        ("x2", Fraction(2)),
        ("2x", Fraction(2)),
        ("X3", Fraction(3)),
        ("3X", Fraction(3)),
        ("×1.5", Fraction(3, 2)),
        ("1.5×", Fraction(3, 2)),
        ("1/2", Fraction(1, 2)),
        ("1\u20442", Fraction(1, 2)),
        ("1 1/2", Fraction(3, 2)),
        ("1 1\u20442", Fraction(3, 2)),
        ("1-1/2", Fraction(3, 2)),
        ("½", Fraction(1, 2)),
        ("1½", Fraction(3, 2)),
        ("1 ½", Fraction(3, 2)),
        ("0.75", Fraction(3, 4)),
        ("100", Fraction(100)),
        ("1/3", Fraction(1, 3)),
    ],
)
def test_parse_factor_valid(raw: str, expected: Fraction) -> None:
    assert parse_factor(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "x",
        "x2x",
        "0",
        "-1",
        "-1/2",
        "abc",
        "1/0",
        "1 1/0",
        "2-3",
        "101",
        "100.5",
        ".5",
        "1.",
        "2 x 3",
    ],
)
def test_parse_factor_invalid(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_factor(bad)


def test_format_quantity_fraction_mode() -> None:
    assert format_quantity(Fraction(0)) == ("0", False)
    assert format_quantity(Fraction(3)) == ("3", False)
    assert format_quantity(Fraction(5, 2)) == ("2 ½", False)
    assert format_quantity(Fraction(2, 3)) == ("⅔", False)
    assert format_quantity(Fraction(25, 8)) == ("3 ⅛", False)
    assert format_quantity(Fraction(1, 16)) == ("1/16", False)
    # Values below 1/8 never print 0
    assert format_quantity(Fraction(1, 32)) == ("1/16", True)
    assert format_quantity(Fraction(3, 32)) == ("⅛", True)
    assert format_quantity(Fraction(1, 10)) == ("⅛", True)
    # Tie goes to smaller denominator: 17/48 is equidistant from 1/3 (denom 3) and 3/8 (denom 8)
    assert format_quantity(Fraction(17, 48)) == ("⅓", True)
    # Carry into whole part
    assert format_quantity(Fraction(15, 16)) == ("1", True)
    assert format_quantity(Fraction(31, 16)) == ("2", True)
    # Negative raises ValueError
    with pytest.raises(ValueError):
        format_quantity(Fraction(-1, 4))


def test_format_quantity_decimal_mode() -> None:
    assert format_quantity(Fraction(0), decimal=True) == ("0", False)
    assert format_quantity(Fraction(1, 4), decimal=True) == ("0.25", False)
    assert format_quantity(Fraction(15, 2), decimal=True) == ("7.5", False)
    assert format_quantity(Fraction(3, 2), decimal=True) == ("1.5", False)
    assert format_quantity(Fraction(3, 8), decimal=True) == ("0.38", True)
    assert format_quantity(Fraction(1, 500), decimal=True) == ("0.01", True)
    # >= 10 rounds half-up to whole number
    assert format_quantity(Fraction(10), decimal=True) == ("10", False)
    assert format_quantity(Fraction(21, 2), decimal=True) == ("11", True)
    assert format_quantity(Fraction(250, 3), decimal=True) == ("83", True)


def test_factor_text() -> None:
    assert factor_text(Fraction(2)) == "2"
    assert factor_text(Fraction(3, 2)) == "1 ½"
    assert factor_text(Fraction(1, 3)) == "⅓"
    assert factor_text(Fraction(5, 16)) == "0.31"


def test_scale_amount_basics_ranges_and_modes() -> None:
    assert scale_amount(None, "cups", Fraction(2)) == ScaledAmount(None, "empty", False)
    assert scale_amount("   ", "cups", Fraction(2)) == ScaledAmount(None, "empty", False)

    # Factor == 1 leaves text untouched
    assert scale_amount("1.50", "cups", Fraction(1)) == ScaledAmount("1.50", "scaled", False)
    assert scale_amount("2 - 3", "cups", Fraction(1)) == ScaledAmount("2 - 3", "scaled", False)

    # Mixed numbers, vulgar glyphs, fraction slash, hyphen mixed exception
    assert scale_amount("1-1/2", "cups", Fraction(2)) == ScaledAmount("3", "scaled", False)
    assert scale_amount("1½", "cups", Fraction(2)) == ScaledAmount("3", "scaled", False)
    assert scale_amount("1 ½", "cups", Fraction(1, 2)) == ScaledAmount("¾", "scaled", False)
    assert scale_amount("1\u20442", "tsp", Fraction(3)) == ScaledAmount("1 ½", "scaled", False)
    assert scale_amount("⅕", "cup", Fraction(1, 2)) == ScaledAmount("⅛", "scaled", True)

    # Ranges
    assert scale_amount("2 - 3", "cups", Fraction(2)) == ScaledAmount("4–6", "scaled", False)
    assert scale_amount("2—3", "cups", Fraction(1, 2)) == ScaledAmount("1–1 ½", "scaled", False)
    assert scale_amount("1 to 2", "tbsp", Fraction(2)) == ScaledAmount("2 to 4", "scaled", False)
    assert scale_amount("1 TO 2", "tbsp", Fraction(2)) == ScaledAmount("2 to 4", "scaled", False)
    assert scale_amount("1-1/2 - 2", "cups", Fraction(2)) == ScaledAmount("3–4", "scaled", False)
    assert scale_amount("1-3/2", "cups", Fraction(2)) == ScaledAmount("2–3", "scaled", False)

    # Trailing parenthetical
    assert scale_amount("1 (15 oz)", "can", Fraction(2)) == ScaledAmount(
        "2 (15 oz)", "scaled", False
    )
    assert scale_amount("1-2 (14 oz)", "cans", Fraction(2)) == ScaledAmount(
        "2–4 (14 oz)", "scaled", False
    )

    # Decimal mode via decimal input or metric unit
    assert scale_amount("1.5", "cups", Fraction(1, 2)) == ScaledAmount("0.75", "scaled", False)
    assert scale_amount("0.5", "cups", Fraction(3, 4)) == ScaledAmount("0.38", "scaled", True)
    assert scale_amount("1.5 - 2", "cups", Fraction(1, 2)) == ScaledAmount(
        "0.75–1", "scaled", False
    )
    assert scale_amount("250", "g", Fraction(1, 3)) == ScaledAmount("83", "scaled", True)
    assert scale_amount("1/2", "ML", Fraction(1, 2)) == ScaledAmount("0.25", "scaled", False)

    # Unscalable kept verbatim
    for raw in (
        "a handful",
        "to taste",
        "1 large or 2 small",
        "3-1",
        "1 - 1/2",
        "2 x 3",
        "1 (15 oz) (drained)",
        "1 (15 (oz))",
        "(15 oz)",
        "1/0",
    ):
        assert scale_amount(raw, "cups", Fraction(2)) == ScaledAmount(
            raw, "unscalable", False
        )


def test_servings_number_and_scale_servings() -> None:
    assert servings_number("16") == Fraction(16)
    assert servings_number("Makes 24 cookies") == Fraction(24)
    assert servings_number("serves: 6") == Fraction(6)
    assert servings_number("Yield: 2 loaves") == Fraction(2)
    assert servings_number("Yields 1-1/2 quarts") == Fraction(3, 2)
    assert servings_number("4-6") is None
    assert servings_number("Serves 4 to 6") is None
    assert servings_number("a crowd") is None
    assert servings_number("3-1 people") is None

    assert scale_servings("Makes 24 cookies", Fraction(1, 2)) == "Makes 12 cookies"
    assert scale_servings("4-6", Fraction(2)) == "8–12"
    assert scale_servings("Serves 4", Fraction(3, 2)) == "Serves 6"
    assert scale_servings("Yield 1.5 loaves", Fraction(2)) == "Yield 3 loaves"
    assert scale_servings("4 to 6 people", Fraction(2)) == "8 to 12 people"
    assert scale_servings("Makes 24 cookies", Fraction(1)) == "Makes 24 cookies"
    assert scale_servings("a crowd", Fraction(2)) is None


def test_scale_recipe_deep_copy_and_instructions_untouched() -> None:
    orig = Recipe(
        title="Herb Oat Bread",
        recipe_id="herb-oat-bread",
        info={"Recipe ID": "herb-oat-bread", "Servings": "Makes 8 slices", "Cook time": "35 minutes"},
        ingredients=[
            Ingredient("2", "cups", "flour", "sifted"),
            Ingredient("100", "g", "rolled oats", None),
            Ingredient("a pinch", None, "sea salt", None),
            Ingredient(None, None, "olive oil for brushing", None),
        ],
        ingredient_groups={0: "Dry", 3: "Finish"},
        instructions=[
            "Bake in an 8-inch pan at 375 F for 35 minutes.",
            "Stir in 2 tbsp melted butter if desired.",
        ],
        instruction_groups={0: "Bake"},
        notes="Cool before slicing.",
    )

    res_same = scale_recipe(orig, Fraction(1))
    assert res_same.recipe == orig
    assert res_same.recipe is not orig
    assert res_same.recipe.info is not orig.info
    assert res_same.recipe.ingredients is not orig.ingredients
    assert res_same.recipe.instructions is not orig.instructions
    assert res_same.recipe.ingredient_groups is not orig.ingredient_groups
    assert res_same.recipe.instruction_groups is not orig.instruction_groups

    res: ScaleResult = scale_recipe(orig, Fraction(1, 3))
    assert res.factor == Fraction(1, 3)
    assert res.servings_scaled is True
    assert res.unscalable == (2,)
    assert 1 in res.approximate  # 100/3 g -> 33 g
    assert res.recipe.info["Servings"] == "Makes 2 ⅔ slices"
    assert res.recipe.ingredients[0].amount == "⅔"
    assert res.recipe.ingredients[1].amount == "33"
    assert res.recipe.ingredients[2].amount == "a pinch"
    assert res.recipe.ingredients[3].amount is None
    # Instructions and other fields never mutated
    assert res.recipe.instructions == orig.instructions
    assert res.recipe.ingredient_groups == orig.ingredient_groups
    assert res.recipe.instruction_groups == orig.instruction_groups
    assert orig.ingredients[0].amount == "2"
    assert orig.info["Servings"] == "Makes 8 slices"
    # Renders cleanly with render_markdown
    rendered = render_markdown(res.recipe)
    assert "# Herb Oat Bread" in rendered
    assert "| ⅔ | cups | flour | sifted |" in rendered


def test_paren_suffix_regex_linear_time() -> None:
    import time
    from recipeinator.scale import _PAREN_SUFFIX_RE

    adversarial = "a" + " " * 20_000 + "(b)!"
    start = time.monotonic()
    assert _PAREN_SUFFIX_RE.match(adversarial) is None
    assert time.monotonic() - start < 0.5
    m = _PAREN_SUFFIX_RE.match("1 cup (240 ml)")
    assert m is not None and m.groups() == ("1 cup", "(240 ml)")
    m2 = _PAREN_SUFFIX_RE.match("(240 ml)")
    assert m2 is not None and m2.groups() == ("", "(240 ml)")
