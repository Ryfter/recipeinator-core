"""Targeted tests for shopping unit conversion and display-name fixes."""

from __future__ import annotations

from fractions import Fraction
import re

from recipeinator.model import Ingredient, Recipe
from recipeinator.shopping import merge_ingredients


def _ing(amount, unit, name):
    return Ingredient(amount=amount, unit=unit, name=name, preparation=None)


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


def test_teaspoon_amounts_merge_without_converting_to_tablespoons() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("1", "tsp", "salt")), Fraction(1, 1)),
            (_recipe("Two", _ing("2", "teaspoons", "salt")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.amount == "3"
    assert line.unit == "tsp"
    assert line.recipes == ("One", "Two")


def test_teaspoons_stay_teaspoons_at_any_amount() -> None:
    for amount in ("3", "6"):
        lines = merge_ingredients(
            [(_recipe("One", _ing(amount, "tsp", "salt")), Fraction(1, 1))]
        )
        line = _one(lines)
        assert line.amount == amount
        assert line.unit == "tsp"


def test_tablespoons_stay_tablespoons() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("1", "tbsp", "oil")), Fraction(1, 1)),
            (_recipe("Two", _ing("2", "tablespoons", "oil")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.amount == "3"
    assert line.unit == "tbsp"


def test_beans_display_name_is_first_spelling_seen() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("1", "can", "beans")), Fraction(1, 1)),
            (_recipe("Two", _ing("1", "can", "bean")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.name == "beans"
    assert line.amount == "2"
    assert line.unit == "can"
    assert line.recipes == ("One", "Two")


def test_bean_display_name_is_first_spelling_seen_when_reversed() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("1", "can", "bean")), Fraction(1, 1)),
            (_recipe("Two", _ing("1", "can", "beans")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.name == "bean"
    assert line.amount == "2"
    assert line.unit == "can"


def test_tomatoes_display_name_preserves_first_spelling_and_case() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("1", None, "Tomatoes")), Fraction(1, 1)),
            (_recipe("Two", _ing("2", None, "tomato")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.name == "Tomatoes"
    assert line.amount == "3"


def test_display_name_keeps_cleaned_spelling_after_preparation_stripping() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing("1", "can", "beans, drained")), Fraction(1, 1)),
            (_recipe("Two", _ing("1", "can", "bean")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.name == "beans"
    assert line.amount == "2"


def test_no_amount_display_name_is_first_spelling_seen() -> None:
    lines = merge_ingredients(
        [
            (_recipe("One", _ing(None, None, "Beans")), Fraction(1, 1)),
            (_recipe("Two", _ing("to taste", None, "bean")), Fraction(1, 1)),
        ]
    )
    line = _one(lines)
    assert line.name == "Beans"
    assert line.amount == ""
    assert line.unit == ""


def test_lines_sort_by_lowercase_display_name() -> None:
    lines = merge_ingredients(
        [
            (
                _recipe(
                    "One",
                    _ing("1", None, "zucchini"),
                    _ing("1", "can", "beans"),
                    _ing("1", None, "Apple"),
                ),
                Fraction(1, 1),
            )
        ]
    )
    assert [line.name for line in lines] == ["Apple", "beans", "zucchini"]
