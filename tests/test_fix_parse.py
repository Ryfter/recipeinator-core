"""Regression tests for parser fixes 1 through 8."""

from __future__ import annotations

import time

import pytest

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.parse.ingredients import parse_ingredient_line
from recipeinator.parse.raw import _classify_heading, _clean, parse_raw
from recipeinator.skip import is_menu_plan
from recipeinator.validate import validate_markdown


def _assert_valid_render(recipe: Recipe, recipe_id: str = "test-recipe") -> str:
    recipe.recipe_id = recipe_id
    recipe.info["Recipe ID"] = recipe_id
    rendered = render_markdown(recipe)
    assert validate_markdown(rendered) == []
    return rendered


# ---------------------------------------------------------------------------
# Fix 1: label-shaped lines no longer vanish
# ---------------------------------------------------------------------------


def test_fix1_ingredients_rub_kosher_salt_sauce() -> None:
    text = """\
Smoked Ribs

## Ingredients
**Rub**
2 tbsp paprika
**Kosher salt**
**Sauce**
1 cup ketchup

## Directions
1. Season and roast.
"""
    res = parse_raw(text, "ribs.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients == [
        Ingredient("2", "tbsp", "paprika", None),
        Ingredient(None, None, "Kosher salt", None),
        Ingredient("1", "cup", "ketchup", None),
    ]
    assert res.recipe.ingredient_groups == {0: "Rub", 2: "Sauce"}
    _assert_valid_render(res.recipe, "smoked-ribs")


def test_fix1_ingredients_trailing_colon_label_kept() -> None:
    text = """\
Garden Salad

## Ingredients
2 cups greens
Fresh parsley:

## Directions
1. Toss together.
"""
    res = parse_raw(text, "salad.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients == [
        Ingredient("2", "cups", "greens", None),
        Ingredient(None, None, "Fresh parsley", None),
    ]
    assert res.recipe.ingredient_groups == {}
    _assert_valid_render(res.recipe, "garden-salad")


def test_fix1_ingredients_hash_number_not_heading_syntax() -> None:
    text = """\
Big Batch Chili

## Ingredients
#10 can tomatoes
- 1 lb ground beef

## Directions
1. Simmer together.
"""
    res = parse_raw(text, "chili.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients[0] == Ingredient(None, None, "#10 can tomatoes", None)
    assert res.recipe.ingredients[1] == Ingredient("1", "lb", "ground beef", None)
    assert res.recipe.ingredient_groups == {}
    _assert_valid_render(res.recipe, "big-batch-chili")


def test_fix1_ingredients_consecutive_heading_labels_and_trailing_heading() -> None:
    text = """\
Layer Cake

## Ingredients
### Garnish ###
### Frosting
- 1 cup cream
- 2 tbsp sugar
### Topping
###
**:**

## Directions
1. Whip cream and sugar.
"""
    res = parse_raw(text, "cake.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert [ing.name for ing in res.recipe.ingredients] == [
        "Garnish",
        "cream",
        "sugar",
        "Topping",
    ]
    assert res.recipe.ingredient_groups == {1: "Frosting"}
    _assert_valid_render(res.recipe, "layer-cake")


def test_fix1_ingredients_label_before_table_header_promoted() -> None:
    text = """\
Pan Gravy

## Ingredients
**Sauce**
| Amount | Unit | Ingredient |
| --- | --- | --- |
| 1 | cup | broth |

## Directions
1. Simmer until thickened.
"""
    res = parse_raw(text, "gravy.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients == [Ingredient("1", "cup", "broth", None)]
    assert res.recipe.ingredient_groups == {0: "Sauce"}
    _assert_valid_render(res.recipe, "pan-gravy")


def test_fix1_overlong_bold_line_kept_in_ingredients_and_instructions() -> None:
    overlong = "Very rich dark chocolate ganache made with heavy cream and butter"
    assert len(overlong) > 60
    text = f"""\
Torte

## Ingredients
**{overlong}**
1 cup flour

## Directions
1. Bake the base.
**{overlong}**
Spread evenly over the top.
"""
    res = parse_raw(text, "torte.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients == [
        Ingredient(None, None, overlong, None),
        Ingredient("1", "cup", "flour", None),
    ]
    assert res.recipe.ingredient_groups == {}
    assert res.recipe.instructions == [
        "Bake the base.",
        f"{overlong} Spread evenly over the top.",
    ]
    assert res.recipe.instruction_groups == {}
    _assert_valid_render(res.recipe, "torte")


def test_fix1_instructions_trailing_bold_becomes_own_step() -> None:
    text = """\
Baked Ribs

## Ingredients
2 lb ribs

## Directions
1. Rub the ribs.
2. Bake until tender.
**Enjoy!**
"""
    res = parse_raw(text, "baked_ribs.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.instructions == [
        "Rub the ribs.",
        "Bake until tender.",
        "Enjoy!",
    ]
    assert res.recipe.instruction_groups == {}
    _assert_valid_render(res.recipe, "baked-ribs")


def test_fix1_instructions_two_labels_in_a_row() -> None:
    text = """\
Glazed Buns

## Ingredients
2 cups flour

## Directions
1. Mix the dough.
**Optional**
**Glaze**
2. Drizzle the glaze.
"""
    res = parse_raw(text, "buns.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.instructions == [
        "Mix the dough.",
        "Optional",
        "Drizzle the glaze.",
    ]
    assert res.recipe.instruction_groups == {2: "Glaze"}
    _assert_valid_render(res.recipe, "glazed-buns")


def test_fix1_instructions_unnumbered_trailing_colon_label_kept() -> None:
    text = """\
Garlic Toast

## Ingredients
4 slices bread

## Directions
Toast the bread.
Butter it.
Serve warm:
"""
    res = parse_raw(text, "toast.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.instructions == [
        "Toast the bread.",
        "Butter it.",
        "Serve warm",
    ]
    assert res.recipe.instruction_groups == {}
    _assert_valid_render(res.recipe, "garlic-toast")


# ---------------------------------------------------------------------------
# Fix 2: suffix-form ingredients headings inside Directions
# ---------------------------------------------------------------------------


def test_fix2_combine_dry_ingredients_stays_in_directions_as_group() -> None:
    text = """\
Simple Muffins

## Ingredients
2 cups flour

Directions
1. Preheat oven.
Combine Dry Ingredients
2. Whisk flour.
3. Add eggs and bake.
"""
    res = parse_raw(text, "muffins.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients == [Ingredient("2", "cups", "flour", None)]
    assert res.recipe.instructions == [
        "Preheat oven.",
        "Whisk flour.",
        "Add eggs and bake.",
    ]
    assert res.recipe.instruction_groups == {1: "Combine Dry Ingredients"}
    _assert_valid_render(res.recipe, "simple-muffins")


def test_fix2_prepare_the_dry_ingredients_colon_stays_as_own_step() -> None:
    text = """\
Simple Muffins

## Ingredients
2 cups flour

Directions
1. Preheat oven.
Prepare the dry ingredients:
2. Whisk flour.
3. Add eggs and bake.
"""
    res = parse_raw(text, "muffins2.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients == [Ingredient("2", "cups", "flour", None)]
    assert res.recipe.instructions == [
        "Preheat oven.",
        "Prepare the dry ingredients:",
        "Whisk flour.",
        "Add eggs and bake.",
    ]
    assert res.recipe.instruction_groups == {}
    _assert_valid_render(res.recipe, "simple-muffins-2")


def test_fix2_sauce_ingredients_still_switches_when_followed_by_ingredients() -> None:
    text = """\
Pasta Bake

## Ingredients
1 lb pasta

## Directions
1. Boil the pasta.

Sauce Ingredients
- 2 cans tomatoes
| 1 | tsp | salt |

Sauce Directions
1. Simmer.
"""
    res = parse_raw(text, "pasta_bake.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients == [
        Ingredient("1", "lb", "pasta", None),
        Ingredient("2", "cans", "tomatoes", None),
        Ingredient("1", "tsp", "salt", None),
    ]
    assert res.recipe.ingredient_groups == {1: "Sauce"}
    assert res.recipe.instructions == ["Boil the pasta.", "Simmer."]
    assert res.recipe.instruction_groups == {1: "Sauce"}
    _assert_valid_render(res.recipe, "pasta-bake")


def test_fix2_sauce_ingredients_switches_before_table_row() -> None:
    text = """\
Pasta Bake

## Ingredients
1 lb pasta

## Directions
1. Boil the pasta.

Sauce Ingredients
| 1 | tsp | salt |

Sauce Directions
1. Simmer.
"""
    res = parse_raw(text, "pasta_bake_table.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients == [
        Ingredient("1", "lb", "pasta", None),
        Ingredient("1", "tsp", "salt", None),
    ]
    assert res.recipe.ingredient_groups == {1: "Sauce"}
    assert res.recipe.instructions == ["Boil the pasta.", "Simmer."]
    assert res.recipe.instruction_groups == {1: "Sauce"}
    _assert_valid_render(res.recipe, "pasta-bake-table")


# ---------------------------------------------------------------------------
# Fix 3: multi-ingredient table rows and embedded amount+unit splitting
# ---------------------------------------------------------------------------


def test_fix3_table_multi_cell_and_embedded_splits() -> None:
    text = """\
Cookie Dough

## Ingredients
| 2 cups flour | 1 cup sugar |
| 1 tsp salt | ½ cup butter, softened |
| 2 cups flour 1 cup butter 1 tsp salt |
| 2 | cups | oats |
| 2 cups beans | rinsed |

## Directions
1. Mix and bake.
"""
    res = parse_raw(text, "cookies.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients == [
        Ingredient("2", "cups", "flour", None),
        Ingredient("1", "cup", "sugar", None),
        Ingredient("1", "tsp", "salt", None),
        Ingredient("½", "cup", "butter", "softened"),
        Ingredient("2", "cups", "flour", None),
        Ingredient("1", "cup", "butter", None),
        Ingredient("1", "tsp", "salt", None),
        Ingredient("2", "cups", "oats", None),
        Ingredient("2", "cups", "beans rinsed", None),
    ]
    _assert_valid_render(res.recipe, "cookie-dough")


def test_fix3_table_not_split_cases_and_ordinary_line_not_split() -> None:
    text = """\
Stew Base

## Ingredients
| 1 (15 oz) can tomatoes |
| flour, about 2 cups |
| 1 cup flour, plus 2 tbsp for dusting |
| 2 cups flour 3 eggs |
- 2 cups flour 1 cup butter 1 tsp salt

## Directions
1. Combine and cook.
"""
    res = parse_raw(text, "stew.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients == [
        Ingredient("1 (15 oz)", "can", "tomatoes", None),
        Ingredient(None, None, "flour", "about 2 cups"),
        Ingredient("1", "cup", "flour", "plus 2 tbsp for dusting"),
        Ingredient("2", "cups", "flour 3 eggs", None),
        Ingredient("2", "cups", "flour 1 cup butter 1 tsp salt", None),
    ]
    _assert_valid_render(res.recipe, "stew-base")


def test_fix3_preamble_table_splits_cells_and_embedded_items() -> None:
    text = """\
Quick Batter

| 2 cups flour | 1 cup milk |
| 1 tbsp oil 1 tsp baking powder |

## Directions
1. Whisk together and cook.
"""
    res = parse_raw(text, "batter.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients == [
        Ingredient("2", "cups", "flour", None),
        Ingredient("1", "cup", "milk", None),
        Ingredient("1", "tbsp", "oil", None),
        Ingredient("1", "tsp", "baking powder", None),
    ]
    assert res.recipe.story is None
    _assert_valid_render(res.recipe, "quick-batter")


# ---------------------------------------------------------------------------
# Fix 4: menu plan detection recognises labelled recipe headings
# ---------------------------------------------------------------------------


def test_fix4_sunday_gravy_not_skipped_as_menu_plan() -> None:
    text = (
        "Sunday Gravy\n\n"
        "We make this every Sunday, eat leftovers Monday and Tuesday.\n\n"
        "Sauce ingredients:\n"
        "2 cans tomatoes\n\n"
        "To cook:\n"
        "1. Simmer.\n"
    )
    assert is_menu_plan("Sunday Gravy", text) is False


def test_fix4_labelled_instructions_heading_not_skipped_but_notes_only_and_menu_skipped() -> None:
    with_instr = (
        "Pot Roast\n\n"
        "Prep Monday, marinate Tuesday, roast Wednesday.\n\n"
        "Directions for the pot:\n"
        "1. Sear and braise.\n"
    )
    assert is_menu_plan("Pot Roast", with_instr) is False

    notes_only = (
        "Weekly Schedule\n\n"
        "Monday: soup\n"
        "Tuesday: tacos\n"
        "Wednesday: salad\n\n"
        "## Notes\n"
        "Shop on Sunday.\n"
    )
    assert is_menu_plan("Weekly Schedule", notes_only) is True

    plain_menu = (
        "Monday: Roast chicken\n"
        "Tuesday: Tomato soup\n"
        "Thursday: Stir fry\n"
    )
    assert is_menu_plan("Family Meals", plain_menu) is True


# ---------------------------------------------------------------------------
# Fix 5: prefix heading with unnormalizable label and trailing colon
# ---------------------------------------------------------------------------


def test_fix5_classify_heading_prefix_with_digits_and_colon() -> None:
    assert _classify_heading("Ingredients for 2 loaves:") == ("ingredients", None)
    assert _classify_heading("**Directions for 2 loaves:**") == ("instructions", None)
    assert _classify_heading("Ingredients for") is None
    assert _classify_heading("Ingredients for 2 loaves") is None


def test_fix5_sandwich_bread_recipe() -> None:
    text = """\
Sandwich Bread

Ingredients for 2 loaves:
4 cups flour
2 tsp yeast

Directions for 2 loaves:
1. Knead.
2. Bake.
"""
    res = parse_raw(text, "bread.txt")
    assert res.missing == []
    assert res.recipe is not None
    recipe = res.recipe
    assert recipe.title == "Sandwich Bread"
    assert recipe.story is None
    assert recipe.ingredients == [
        Ingredient("4", "cups", "flour", None),
        Ingredient("2", "tsp", "yeast", None),
    ]
    assert recipe.instructions == ["Knead.", "Bake."]
    assert recipe.ingredient_groups == {}
    assert recipe.instruction_groups == {}
    _assert_valid_render(recipe, "sandwich-bread")


# ---------------------------------------------------------------------------
# Fix 6: linear performance on long whitespace runs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "template",
    [
        "1{gap}x",
        "Ab{gap}x",
        "Ab{gap}x:",
        "**Ab{gap}x**",
        "# Ab{gap}x",
    ],
)
def test_fix6_linear_time_on_200k_spaces(template: str) -> None:
    gap = " " * 200_000
    line = template.format(gap=gap)
    doc = (
        "Speed Test Recipe\n\n"
        f"{line}\n\n"
        "## Ingredients\n"
        "1 cup water\n"
        f"{line}\n\n"
        "## Directions\n"
        "1. Boil water.\n"
        f"{line}\n\n"
        "## Notes\n"
        f"{line}\n"
    )
    start = time.monotonic()
    res = parse_raw(doc, "speed.txt")
    skipped = is_menu_plan("Speed Test Recipe", doc)
    elapsed = time.monotonic() - start

    assert elapsed < 1.0, f"Took {elapsed:.3f}s for template {template!r}"
    assert skipped is False
    assert res.missing == []
    assert res.recipe is not None
    _assert_valid_render(res.recipe, "speed-test")


# ---------------------------------------------------------------------------
# Fix 7: free text, titles, and paired emphasis
# ---------------------------------------------------------------------------


def test_fix7_title_free_text_and_round_trip() -> None:
    text = """\
#1 Chili

#1 rule: fill in ____ blanks

> # A family favourite
> From **1974**

## Ingredients
1 lb beef

## Directions
1. Cook.

## Notes
#1 tip: use chuck
__really__ good
### Storage
"""
    res = parse_raw(text, "chili.txt")
    assert res.missing == []
    assert res.recipe is not None
    recipe = res.recipe
    assert recipe.title == "#1 Chili"
    assert recipe.story == "\\#1 rule: fill in ____ blanks\n\nA family favourite\nFrom 1974"
    assert recipe.notes == "\\#1 tip: use chuck\nreally good\nStorage"

    rendered = _assert_valid_render(recipe, "num-1-chili")
    assert parse_markdown(rendered) == recipe


def test_fix7_title_hash_prefix_and_paired_emphasis_clean() -> None:
    text = """\
# #2 Stew ##

## Ingredients
1 lb beef

## Directions
1. Simmer.
"""
    res = parse_raw(text, "stew.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.title == "#2 Stew"
    _assert_valid_render(res.recipe, "num-2-stew")

    assert _clean("fill in ____") == "fill in ____"
    assert _clean("__really__ good") == "really good"
    assert _clean("From **1974**") == "From 1974"
    assert _clean("****") == "****"
    assert _clean("** not bold **") == "** not bold **"


# ---------------------------------------------------------------------------
# Fix 8: comma directly after a measure unit
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "1/2 cup, packed brown sugar",
            Ingredient("1/2", "cup", "packed brown sugar", None),
        ),
        (
            "2 tbsp, melted butter",
            Ingredient("2", "tbsp", "melted butter", None),
        ),
        ("2 c. sugar", Ingredient("2", "cup", "sugar", None)),
        ("2 cloves, whole", Ingredient("2", None, "cloves", "whole")),
        ("1 cup,", Ingredient("1", None, "cup", None)),
        (
            "1/2 cup, packed brown sugar, divided",
            Ingredient("1/2", "cup", "packed brown sugar", "divided"),
        ),
    ],
)
def test_fix8_comma_after_measure_unit(line: str, expected: Ingredient) -> None:
    assert parse_ingredient_line(line) == expected
