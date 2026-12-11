"""Photographed community-cookbook pages read by the rule-based converter."""

from __future__ import annotations

import dataclasses

import pytest

from recipeinator.format import render_markdown
from recipeinator.model import Ingredient
from recipeinator.parse.ingredients import parse_ingredient_line
from recipeinator.parse.raw import parse_raw
from recipeinator.validate import validate_markdown

CHOWDER = """CLAM CHOWDER
Marjorie Pell
1 pt. clams, coarsely chopped
3 slices bacon or salt pork,
chopped
1 medium onion, chopped
1 c. liquor from clams (add water if necessary)
2 c. peeled, diced potatoes
2 c. rich milk
Salt and pepper to taste
Chopped parsley
2 Tbsp. butter
Fry bacon and onion together until lightly browned. Add clam liquor and potatoes. Cook 15 to 20 minutes until tender. Garnish with parsley; add a small lump of butter to each bowl and serve. Serves 6.
"""

BEAN_SOUP = """Bean Soup
Marjorie Pell, Maple Grove #4
1/4 cup following beans:
  white, pinto, lima, pink,
kidney, Northern
  and black-eyed peas
1 tablespoon each: black
beans, lentils, yellow
  split peas and green split
1 pound bacon chopped
1/2 medium onion chopped
1 clove garlic chopped
1 teaspoon chili powder
Soak beans overnight; combine all ingredients and cook about 2 1/2 hours.
You can buy mixed bean soup packages instead of what is listed. In place of bacon, you can use ham hocks or sausage. I think bacon flavors this the best, also the most fat too!!
"""


def _recipe(text: str):
    result = parse_raw(text, "page.txt")
    assert result.missing == []
    assert result.recipe is not None
    return result.recipe


def _ing(recipe, name: str) -> Ingredient:
    for ing in recipe.ingredients:
        if ing.name == name:
            return ing
    raise AssertionError(f"no ingredient {name!r} in {[i.name for i in recipe.ingredients]}")


def test_chowder_byline_and_servings_go_to_info():
    recipe = _recipe(CHOWDER)
    assert recipe.title == "Clam Chowder"
    assert recipe.info["Shared by"] == "Marjorie Pell"
    assert recipe.info["Servings"] == "6"
    assert len(recipe.instructions) == 1
    assert recipe.instructions[0].endswith("each bowl and serve.")
    assert all("Marjorie" not in step for step in recipe.instructions)
    assert all("Serves" not in step for step in recipe.instructions)


def test_chowder_ingredients():
    recipe = _recipe(CHOWDER)
    assert len(recipe.ingredients) == 9
    assert _ing(recipe, "potatoes") == Ingredient("2", "cup", "potatoes", "peeled, diced")
    assert _ing(recipe, "clams") == Ingredient("1", "pt", "clams", "coarsely chopped")
    assert _ing(recipe, "bacon or salt pork") == Ingredient(
        "3", "slice", "bacon or salt pork", "chopped"
    )
    assert _ing(recipe, "butter") == Ingredient("2", "tbsp", "butter", None)
    assert _ing(recipe, "Salt and pepper to taste").amount is None
    assert all(ing.name != "chopped" for ing in recipe.ingredients)


def test_byline_on_the_title_line():
    text = CHOWDER.replace("CLAM CHOWDER\nMarjorie Pell\n", "CLAM CHOWDER Marjorie T. Pell\n")
    recipe = _recipe(text)
    assert recipe.title == "Clam Chowder"
    assert recipe.info["Shared by"] == "Marjorie T. Pell"


def test_byline_at_the_end_of_the_page():
    text = CHOWDER.replace("CLAM CHOWDER\nMarjorie Pell\n", "CLAM CHOWDER\n") + "Marjorie Pell\n"
    recipe = _recipe(text)
    assert recipe.info["Shared by"] == "Marjorie Pell"
    assert recipe.info["Servings"] == "6"
    assert all("Marjorie" not in step for step in recipe.instructions)


def test_blank_lines_between_blocks():
    text = CHOWDER.replace("Marjorie Pell\n", "\nMarjorie Pell\n\n").replace(
        "2 Tbsp. butter\n", "2 Tbsp. butter\n\n"
    )
    recipe = _recipe(text)
    assert recipe.info["Shared by"] == "Marjorie Pell"
    assert recipe.info["Servings"] == "6"
    assert len(recipe.ingredients) == 9


def test_bean_soup_byline_with_group():
    recipe = _recipe(BEAN_SOUP)
    assert recipe.title == "Bean Soup"
    assert recipe.info["Shared by"] == "Marjorie Pell, Maple Grove #4"
    assert all("Maple Grove" not in step for step in recipe.instructions)


def test_bean_soup_wrapped_lists_stay_one_ingredient():
    recipe = _recipe(BEAN_SOUP)
    assert len(recipe.ingredients) == 6
    first, second = recipe.ingredients[0], recipe.ingredients[1]
    assert (first.amount, first.unit, first.preparation) == ("1/4", "cup", None)
    assert first.name.startswith("following beans: white, pinto")
    assert first.name.endswith("black-eyed peas")
    assert (second.amount, second.unit, second.preparation) == ("1", "tbsp", None)
    assert second.name == "each: black beans, lentils, yellow split peas and green split"


def test_bean_soup_trailing_prep_words():
    recipe = _recipe(BEAN_SOUP)
    assert _ing(recipe, "bacon") == Ingredient("1", "lb", "bacon", "chopped")
    assert _ing(recipe, "medium onion") == Ingredient("1/2", None, "medium onion", "chopped")
    assert _ing(recipe, "garlic") == Ingredient("1", "clove", "garlic", "chopped")


def test_bean_soup_commentary_goes_to_notes():
    recipe = _recipe(BEAN_SOUP)
    assert recipe.instructions == [
        "Soak beans overnight; combine all ingredients and cook about 2 1/2 hours."
    ]
    assert recipe.notes is not None
    assert recipe.notes.startswith("You can buy mixed bean soup packages")
    assert "I think bacon flavors this the best" in recipe.notes


@pytest.mark.parametrize(
    ("closing", "servings"),
    [
        ("Serves 4 to 6.", "4 to 6"),
        ("Makes 2 dozen.", "Makes 2 dozen"),
        ("Yield: 8", "8"),
    ],
)
def test_trailing_yield_sentence_sets_servings(closing, servings):
    text = CHOWDER.replace("Serves 6.", closing)
    recipe = _recipe(text)
    assert recipe.info["Servings"] == servings
    assert all(closing.rstrip(".") not in step for step in recipe.instructions)


def test_yield_on_its_own_line():
    text = CHOWDER.replace(" Serves 6.", "\nMakes 2 dozen")
    recipe = _recipe(text)
    assert recipe.info["Servings"] == "Makes 2 dozen"
    assert len(recipe.instructions) == 1


def test_renders_valid_markdown():
    recipe = dataclasses.replace(_recipe(BEAN_SOUP), recipe_id="bean-soup")
    markdown = render_markdown(recipe)
    assert validate_markdown(markdown) == []
    assert "Marjorie Pell, Maple Grove #4" in markdown


def test_plain_prose_is_still_not_a_recipe():
    text = "A Good Day\n\nWe went to the lake and had a picnic.\nIt rained later on.\n"
    assert parse_raw(text, "story.txt").recipe is None


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("2 c. peeled, diced potatoes", Ingredient("2", "cup", "potatoes", "peeled, diced")),
        ("1 c. chopped, toasted walnuts", Ingredient("1", "cup", "walnuts", "chopped, toasted")),
        ("1 pt. cream", Ingredient("1", "pt", "cream", None)),
        ("2 Tbsp. butter", Ingredient("2", "tbsp", "butter", None)),
        ("1 pound bacon chopped", Ingredient("1", "lb", "bacon", "chopped")),
        ("2 cups cheese grated", Ingredient("2", "cup", "cheese", "grated")),
        ("1 cup butter, melted", Ingredient("1", "cup", "butter", "melted")),
        ("2 cups shredded", Ingredient("2", "cup", "shredded", None)),
        ("1 cup finely chopped", Ingredient("1", "cup", "finely chopped", None)),
        (
            "1 tablespoon each: black beans, lentils",
            Ingredient("1", "tbsp", "each: black beans, lentils", None),
        ),
    ],
)
def test_ingredient_lines(line, expected):
    assert parse_ingredient_line(line) == expected
