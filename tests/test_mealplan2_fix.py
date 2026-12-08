"""Tests for mealplan2-fix: shared advice across different units."""

from __future__ import annotations

from datetime import date

from recipeinator.model import Ingredient, Recipe
from recipeinator.planadvice import advise

MON = date(2026, 12, 7)
THU = date(2026, 12, 10)
START = MON


def make_recipe(
    recipe_id: str,
    title: str,
    ingredients: tuple[tuple[str | None, str | None, str], ...] = (),
) -> Recipe:
    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info={},
        ingredients=[
            Ingredient(amount=amount, unit=unit, name=name, preparation=None)
            for amount, unit, name in ingredients
        ],
    )


def test_shared_different_units_still_advised_without_total() -> None:
    pasta = make_recipe(
        "pasta", "Pasta", ingredients=(("1", "lb", "chicken"),)
    )
    curry = make_recipe(
        "curry", "Curry", ingredients=(("2", "cup", "chicken"),)
    )
    result = advise(
        {MON.isoformat(): ["pasta"], THU.isoformat(): ["curry"]},
        set(),
        {"pasta": pasta, "curry": curry},
        household=4,
        start=START,
    )
    shared = [item for item in result if item.kind == "shared"]
    assert len(shared) == 1
    assert shared[0].day == MON
    assert shared[0].recipe_ids == ("pasta", "curry")
    assert shared[0].text == (
        "chicken is in Pasta (Mon Dec 7) and Curry (Thu Dec 10): buy it once."
    )
    assert "in total" not in shared[0].text
