"""Sectioned documents: amount-led lines above the first heading, intro notes, and
ingredient lines that open a shared instructions subsection. Invented data only."""

from recipeinator.parse.raw import parse_raw

PLAIN = """Recipe – Sample Carne Fries
This is my variation of Sample Fries
3 lbs flank or skirt steak, trimmed of excess fat – Marinated in Mojo marinade.
Ingredients
1 lb fries
3 Roma tomatoes, chopped
1 bunch green onions
Mojo
4 garlic cloves, minced
2 limes, juiced
1 orange, juiced
2 tbsp white vinegar
1/2 cup olive oil
1 large handful fresh cilantro leaves, finely chopped
Kosher salt and freshly ground black pepper
Instructions
Mojo
Make the Mojo marinade 5-8 hours ahead, and marinate the steak in it. Toss all ingredients in a food processor, and puree.
First, marinate the steak for at least 5 hours.
Crank your grill up to 400-500. Toss the steaks on, and cook until well done.
Some additional items to toss on the fries include chili, or fresh sauteed mushrooms.
"""

MARKDOWN = """Recipe – Sample Carne Fries

This is my variation of Sample Fries

- 3 lbs flank or skirt steak, trimmed of excess fat – Marinated in Mojo marinade.

**Ingredients**

- 1 lb fries
- 3 Roma tomatoes, chopped
- 1 bunch green onions

**Mojo**

- 4 garlic cloves, minced
- 2 limes, juiced
- 1 orange, juiced
- 2 tbsp white vinegar
- 1/2 cup olive oil

**Instructions**

**Mojo**

1 large handful fresh cilantro leaves, finely chopped

Kosher salt and freshly ground black pepper

Make the Mojo marinade 5-8 hours ahead, and marinate the steak in it. Toss all ingredients in a food processor, and puree.

First, marinate the steak for at least 5 hours.

Crank your grill up to 400-500. Toss the steaks on, and cook until well done.
"""


def _parse(text):
    result = parse_raw(text, "sample.docx")
    assert result.missing == []
    return result.recipe


def _group_names(recipe, label):
    start = next(i for i, g in recipe.ingredient_groups.items() if g == label)
    later = [i for i in recipe.ingredient_groups if i > start]
    end = min(later) if later else len(recipe.ingredients)
    return [ing.name for ing in recipe.ingredients[start:end]]


def _assert_fixed(recipe):
    first = recipe.ingredients[0]
    assert (first.amount, first.unit, first.name) == ("3", "lb", "flank or skirt steak")
    assert "trimmed of excess fat" in first.preparation
    assert "Marinated in Mojo marinade" in first.preparation
    assert recipe.story is None
    assert recipe.notes == "This is my variation of Sample Fries"
    assert _group_names(recipe, "Mojo")[-2:] == [
        "large handful fresh cilantro leaves",
        "Kosher salt and freshly ground black pepper",
    ]
    assert recipe.instructions[0].startswith("Make the Mojo marinade")
    assert recipe.instruction_groups.get(0) == "Mojo"
    assert not any("cilantro" in s or s == "Mojo" for s in recipe.instructions)
    assert not any(ing.name == "Mojo" for ing in recipe.ingredients)


def test_plain_document_shape():
    _assert_fixed(_parse(PLAIN))


def test_markdown_ingredients_opening_instructions_subsection_are_moved():
    _assert_fixed(_parse(MARKDOWN))


def test_plain_ingredients_opening_instructions_subsection_are_moved():
    text = PLAIN.replace(
        "1 large handful fresh cilantro leaves, finely chopped\n"
        "Kosher salt and freshly ground black pepper\n",
        "",
    ).replace(
        "Instructions\nMojo\n",
        "Instructions\nMojo\n1 large handful fresh cilantro leaves, finely chopped\n"
        "Kosher salt and freshly ground black pepper\n",
    )
    _assert_fixed(_parse(text))


def test_moved_lines_keep_their_order_and_the_main_group_is_untouched():
    recipe = _parse(MARKDOWN)
    names = [ing.name for ing in recipe.ingredients]
    assert names.index("fries") < names.index("garlic cloves")
    assert names.index("olive oil") < names.index("large handful fresh cilantro leaves")
    assert len(recipe.instructions) == 3


SAUCE_BASE = """Sample Noodles

**Ingredients**

- 8 oz noodles

**Sauce**

- 2 tbsp soy sauce

**Instructions**

**Sauce**

{lines}
Whisk everything together in a bowl.

Boil the noodles and toss them with the sauce.
"""


def test_imperative_line_is_never_moved():
    recipe = _parse(SAUCE_BASE.format(lines="Season with salt and pepper to taste.\n"))
    assert recipe.instructions[0] == "Season with salt and pepper to taste."
    assert [i.name for i in recipe.ingredients] == ["noodles", "soy sauce"]


def test_long_amount_line_is_never_moved():
    long_line = (
        "2 spoonfuls of the cooking water go in the bowl later on so keep some "
        "of it aside"
    )
    recipe = _parse(SAUCE_BASE.format(lines=long_line + "\n"))
    assert recipe.instructions[0] == long_line


def test_seasoning_to_taste_line_is_moved():
    recipe = _parse(SAUCE_BASE.format(lines="1 tsp sesame oil\n\nChili flakes to taste\n"))
    assert [i.name for i in recipe.ingredients] == [
        "noodles",
        "soy sauce",
        "sesame oil",
        "Chili flakes to taste",
    ]
    assert recipe.ingredient_groups == {1: "Sauce"}
    assert recipe.instructions[0] == "Whisk everything together in a bowl."


def test_no_move_without_a_matching_ingredient_group():
    text = SAUCE_BASE.replace("**Sauce**\n\n- 2 tbsp soy sauce", "- 2 tbsp soy sauce").format(
        lines="1 tsp sesame oil\n"
    )
    recipe = _parse(text)
    assert recipe.instructions[0] == "1 tsp sesame oil"


def test_no_move_when_subsection_would_lose_every_step():
    text = """Sample Dip

**Ingredients**

- 1 cup yogurt

**Topping**

- 1 tbsp olive oil

**Instructions**

Stir the yogurt until smooth.

**Topping**

1 tsp paprika
"""
    recipe = _parse(text)
    assert recipe.instructions[-1] == "1 tsp paprika"


STORY_BASE = """Sample Rice

{preamble}

**Ingredients**

- 1 cup rice
- 2 cups water

**Instructions**

Simmer the rice in the water for 18 minutes.
"""


def test_anecdote_with_leading_number_stays_in_story():
    line = "2 years ago a neighbour brought this over and we have made it ever since."
    recipe = _parse(STORY_BASE.format(preamble=line))
    assert recipe.story == line
    assert [i.name for i in recipe.ingredients] == ["rice", "water"]


def test_servings_line_is_not_an_ingredient():
    recipe = _parse(STORY_BASE.format(preamble="4 servings"))
    assert [i.name for i in recipe.ingredients] == ["rice", "water"]


def test_short_amount_line_without_unit_becomes_first_ingredient():
    recipe = _parse(STORY_BASE.format(preamble="2 green onions, sliced"))
    assert [i.name for i in recipe.ingredients] == ["green onions", "rice", "water"]
    assert recipe.story is None


def test_real_anecdote_stays_story_and_intro_goes_to_notes():
    preamble = (
        "Adapted from an old community cookbook.\n\n"
        "We cooked this every winter at the lake cabin when the power went out."
    )
    recipe = _parse(STORY_BASE.format(preamble=preamble))
    assert recipe.notes == "Adapted from an old community cookbook."
    assert recipe.story == (
        "We cooked this every winter at the lake cabin when the power went out."
    )


def test_intro_note_joined_to_an_anecdote_stays_story():
    line = "This is my version of a classic. It reminds me of summers on the coast."
    recipe = _parse(STORY_BASE.format(preamble=line))
    assert recipe.story == line
    assert recipe.notes is None


def test_intro_note_comes_before_notes_section():
    text = STORY_BASE.format(preamble="My take on fried rice") + "\n**Notes**\n\nKeeps for 3 days.\n"
    recipe = _parse(text)
    assert recipe.notes.startswith("My take on fried rice")
    assert "Keeps for 3 days." in recipe.notes
