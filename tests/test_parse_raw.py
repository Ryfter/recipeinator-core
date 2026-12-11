import time

from recipeinator.format import render_markdown
from recipeinator.model import Ingredient
from recipeinator.parse.raw import (
    ParseResult,
    _is_long_amount_line,
    _is_plus_ingredient_line,
    _match_source_relation_line,
    parse_raw,
)
from recipeinator.validate import validate_markdown


def test_markitdown_docx_shape() -> None:
    text = """\
Pancakes

Grandma's Sunday morning staple.

## Ingredients

* 2 cups flour
* 1 tsp salt
* 1 ½ cups milk
* 2 large eggs

## Directions

1. Whisk dry ingredients together.
2. Add milk and eggs, whisk until smooth.
3. Cook on a hot griddle until golden.
"""
    result = parse_raw(text, "pancakes.docx")
    assert isinstance(result, ParseResult)
    assert result.missing == []
    assert result.recipe is not None
    recipe = result.recipe
    assert recipe.title == "Pancakes"
    assert recipe.recipe_id == ""
    assert recipe.info == {}
    assert recipe.story == "Grandma's Sunday morning staple."
    assert len(recipe.ingredients) == 4
    assert len(recipe.instructions) == 3
    assert recipe.ingredients[0] == Ingredient("2", "cup", "flour", None)
    assert recipe.ingredients[2] == Ingredient("1 1/2", "cup", "milk", None)


def test_web_time_block_moves_times_to_info_and_keeps_additional_time_in_story() -> None:
    text = """\
Braised Beans

A slow-cooked supper for a cold evening.

PREP TIME

10 minutes
COOK TIME

45 minutes
ADDITIONAL TIME

5 minutes
TOTAL TIME

1 hour

## Ingredients
- 2 cups beans
- 1 cup broth

## Directions
1. Simmer until tender.
"""
    result = parse_raw(text, "braised_beans.docx")

    assert result.recipe is not None
    assert result.recipe.info == {
        "Prep time": "10 minutes",
        "Cook time": "45 minutes",
        "Total time": "1 hour",
    }
    assert result.recipe.story == (
        "A slow-cooked supper for a cold evening.\n\nAdditional time: 5 minutes"
    )


def test_web_inline_time_summary_splits_fields_without_losing_story() -> None:
    text = """\
Chilled Oats

Stir this together the night before.

Prep time: 15 minutes | Additional time: 4 hours | Total time: 4 hours 15 minutes

## Ingredients
- 1 cup oats
- 1 cup milk

## Instructions
1. Stir and chill.
"""
    result = parse_raw(text, "chilled_oats.docx")

    assert result.recipe is not None
    assert result.recipe.info == {
        "Prep time": "15 minutes",
        "Total time": "4 hours 15 minutes",
    }
    assert result.recipe.story == (
        "Stir this together the night before.\n\nAdditional time: 4 hours"
    )


def test_time_labels_do_not_consume_prose_that_mentions_minutes() -> None:
    text = """\
Flexible Stew

Prep time depends on the vegetables but allow 10 minutes
PREP TIME

For this version, budget 15 minutes

## Ingredients
- 2 cups broth
- 1 cup vegetables

## Directions
1. Simmer until tender.
"""
    result = parse_raw(text, "flexible_stew.docx")

    assert result.recipe is not None
    assert result.recipe.info == {}
    assert result.recipe.story == (
        "Prep time depends on the vegetables but allow 10 minutes\n\n"
        "For this version, budget 15 minutes"
    )


def test_description_trailing_web_links_move_to_website_source() -> None:
    cases = (
        (
            "A bright soup adapted for weeknights. https://example.com/bright-soup",
            "A bright soup adapted for weeknights.",
            "https://example.com/bright-soup",
        ),
        (
            "A rich soup worth making slowly. [Original recipe](https://example.com/rich-soup)",
            "A rich soup worth making slowly.",
            "[Original recipe](https://example.com/rich-soup)",
        ),
        (
            "A bright soup from the coast https://example.com/coastal-soup.",
            "A bright soup from the coast.",
            "https://example.com/coastal-soup",
        ),
        (
            "A bright soup. https://example.com/punctuated-soup.",
            "A bright soup.",
            "https://example.com/punctuated-soup",
        ),
        (
            "[Original recipe](https://example.com/link-only-soup).",
            None,
            "[Original recipe](https://example.com/link-only-soup)",
        ),
    )
    for description, expected_story, expected_source in cases:
        text = f"""\
Soup Pot

{description}

## Ingredients
- 2 cups broth
- 1 cup vegetables

## Directions
1. Simmer until tender.
"""
        result = parse_raw(text, "soup_pot.docx")

        assert result.recipe is not None
        assert result.recipe.info == {
            "Source type": "Website",
            "Source": expected_source,
        }
        assert result.recipe.story == expected_story


def test_review_focus_1_word_table_with_header_row() -> None:
    text = """\
Basic Batter

## Ingredients

|  |  |  |
| --- | --- | --- |
| Amount | Unit | Ingredient |
| 2 | cups | flour |
| 1 | tsp | salt |
| 3 |  | eggs |

## Instructions

1. Mix everything until smooth.
"""
    result = parse_raw(text, "batter.docx")
    assert result.missing == []
    assert result.recipe is not None
    assert result.recipe.ingredients == [
        Ingredient("2", "cup", "flour", None),
        Ingredient("1", "tsp", "salt", None),
        Ingredient("3", None, "eggs", None),
    ]


def test_word_table_without_heading_or_header_row() -> None:
    text = """\
Quick Eggs

|  |  |  |
| --- | --- | --- |
| 2 | cups | flour |
| 1 | tsp | salt |
| 3 |  | eggs |

## Directions

1. Stir and cook.
"""
    result = parse_raw(text, "quick_eggs.docx")
    assert result.missing == []
    assert result.recipe is not None
    assert result.recipe.ingredients == [
        Ingredient("2", "cup", "flour", None),
        Ingredient("1", "tsp", "salt", None),
        Ingredient("3", None, "eggs", None),
    ]
    assert result.recipe.story is None


def test_review_focus_2_no_headings_returns_missing_both() -> None:
    text = """\
Mystery Dish

- 2 cups flour
- 1 tsp salt

Mix it all together and bake until done.
"""
    result = parse_raw(text, "mystery.txt")
    assert result.recipe is None
    assert result.missing == ["ingredients", "instructions"]


def test_empty_input_returns_missing_both() -> None:
    result = parse_raw("", "empty.txt")
    assert result.recipe is None
    assert result.missing == ["ingredients", "instructions"]


def test_title_falls_back_to_filename_stem() -> None:
    text = """\
## Ingredients
- 1 cup sugar

## Method
1. Melt gently.
"""
    res_posix = parse_raw(text, "/recipes/sweet_caramel_sauce.docx")
    assert res_posix.recipe is not None
    assert res_posix.recipe.title == "sweet caramel sauce"

    res_win = parse_raw(text, r"C:\Users\Cook\Recipes\apple_crisp.pdf")
    assert res_win.recipe is not None
    assert res_win.recipe.title == "apple crisp"

    res_empty_name = parse_raw(text, "___ .docx")
    assert res_empty_name.recipe is not None
    assert res_empty_name.recipe.title == "Untitled recipe"


def test_overlong_first_line_rejected_as_title_and_kept_in_story() -> None:
    long_line = "This is a very long introductory paragraph that clearly exceeds eighty characters in length."
    assert len(long_line) > 80
    text = f"""\
{long_line}

## Ingredients
- 1 cup water

## Steps
1. Boil water.
"""
    result = parse_raw(text, "boiled_water.txt")
    assert result.recipe is not None
    assert result.recipe.title == "boiled water"
    assert result.recipe.story == long_line


def test_wrapped_numbered_step_is_one_step() -> None:
    text = """\
Soup

## Ingredients
- 4 cups broth

## Instructions
1. Bring the broth to a gentle simmer over medium heat
and skim any foam from the surface.
2. Season and serve hot.
"""
    result = parse_raw(text, "soup.txt")
    assert result.missing == []
    assert result.recipe is not None
    assert result.recipe.instructions == [
        "Bring the broth to a gentle simmer over medium heat and skim any foam from the surface.",
        "Season and serve hot.",
    ]


def test_final_bare_metadata_label_is_not_an_instruction() -> None:
    text = """\
Ingredients
2 c. flour
1 egg
Course Dinner
Directions Mix and bake at 350 for 20 minutes.
Servings
"""
    result = parse_raw(text, "weeknight_bake.txt")

    assert result.recipe is not None
    assert result.recipe.info == {"Category": "Dinner"}
    assert result.recipe.instructions == ["Mix and bake at 350 for 20 minutes."]


def test_bare_metadata_labels_are_dropped_without_losing_values_or_sentences() -> None:
    text = """\
SERVES:
Timing Bread
Servings 4
Prep Time: 10 minutes

Ingredients
prep time:
2 c. flour
Cook Time
1 egg

Directions
1. Mix thoroughly.
TOTAL TIME:
YIELD
Yield improves with patient mixing.
2. Bake until golden.

Notes
sErViNgS
Prep Time varies by oven.
"""
    result = parse_raw(text, "timing_bread.txt")

    assert result.recipe is not None
    assert result.recipe.info == {"Servings": "4", "Prep time": "10 minutes"}
    assert [ingredient.name for ingredient in result.recipe.ingredients] == [
        "flour",
        "egg",
    ]
    assert result.recipe.instructions == [
        "Mix thoroughly. Yield improves with patient mixing.",
        "Bake until golden.",
    ]
    assert result.recipe.notes == "Prep Time varies by oven."


def test_headingless_card_drops_bare_metadata_label_before_title() -> None:
    text = """\
SERVES:
SKILLET BISCUITS

2 c. flour
1 c. milk
3 T. butter

Mix gently and bake until browned.
"""
    result = parse_raw(text, "skillet_biscuits.txt")

    assert result.recipe is not None
    assert result.recipe.title == "Skillet Biscuits"
    assert result.recipe.instructions == ["Mix gently and bake until browned."]


def test_step_marker_alone_and_unmarked_instructions() -> None:
    text = """\
Two Part Dish

## Ingredients (Part 1)
For the crust:
- 1 cup flour
**For the filling**
### Glaze
- 2 tbsp honey

## Steps
Step 1
Mix the flour with cold water.
Press into the pan.
Step 2:
Bake until crisp.

## Method
Drizzle with honey.
Serve immediately.
"""
    result = parse_raw(text, "two_part.txt")
    assert result.missing == []
    assert result.recipe is not None
    assert len(result.recipe.ingredients) == 3
    assert result.recipe.ingredients[1].name == "For the filling"
    assert result.recipe.instructions == [
        "Mix the flour with cold water. Press into the pan.",
        "Bake until crisp.",
        "Drizzle with honey.",
        "Serve immediately.",
    ]


def test_rendered_result_passes_validate_markdown() -> None:
    text = """\
# Grandma's Pie ###

> # A cherished family recipe
> From **1974**

Preparation time: 10 minutes

## Ingredients (serves 6):
---
- 2 cups flour
- ½ cup butter, chilled

## Directions:
1. Cut butter into flour.
2. Bake at 375F until golden.

## Tips:
> # Store covered
>
>
> Best served warm.
"""
    result = parse_raw(text, "grandmas_pie.docx")
    assert result.missing == []
    assert result.recipe is not None
    recipe = result.recipe
    recipe.recipe_id = "grandmas-pie"

    rendered = render_markdown(recipe)
    assert validate_markdown(rendered) == []
    assert recipe.story == "A cherished family recipe\nFrom 1974\n\nPreparation time: 10 minutes"
    assert recipe.notes == "Store covered\n\nBest served warm."


def test_missing_one_section_only() -> None:
    only_ing = "## Ingredients\n- 1 cup flour\n## Instructions\n   \n"
    res1 = parse_raw(only_ing, "a.txt")
    assert res1.recipe is None
    assert res1.missing == ["instructions"]

    only_steps = "## Ingredients\n\n## Steps\n1. Stir.\n"
    res2 = parse_raw(only_steps, "b.txt")
    assert res2.recipe is None
    assert res2.missing == ["ingredients"]


def test_instructions_table_rows() -> None:
    text = """\
Table Steps

## Ingredients
1 cup rice

## Instructions
|  |  |
| --- | --- |
| 1 | Rinse the rice. |
| 2 | Simmer until tender. |
"""
    result = parse_raw(text, "rice.docx")
    assert result.missing == []
    assert result.recipe is not None
    assert result.recipe.instructions == [
        "Rinse the rice.",
        "Simmer until tender.",
    ]


def test_table_on_line_one_not_consumed_as_title() -> None:
    text = """\
|  |  |  |
| --- | --- | --- |
| Amount | Unit | Ingredient |
| 2 | cups | flour |

## Directions
1. Mix. 2. Bake.
"""
    result = parse_raw(text, "quick_bread.docx")
    assert result.missing == []
    assert result.recipe is not None
    assert result.recipe.title == "quick bread"
    assert result.recipe.ingredients == [Ingredient("2", "cup", "flour", None)]
    assert result.recipe.instructions == ["Mix. 2. Bake."]
    result.recipe.recipe_id = "quick-bread"
    assert validate_markdown(render_markdown(result.recipe)) == []


def test_never_raises_and_always_validates_on_tricky_inputs() -> None:
    tricky_inputs = [
        "",
        "   \n\t\xa0\n",
        "###\n---\n***\n___\n| | |\n",
        "Just some random junk with\u2028unicode line break",
        "## Ingredients\n- 1 cup milk | cream\n## Steps\n4 - Mix\xa0well\n## Notes\n\\> **Source note:** keep\n# heading in notes\n",
    ]
    for idx, text in enumerate(tricky_inputs):
        res = parse_raw(text, f"weird\nname_{idx}.txt")
        if res.missing:
            assert res.recipe is None
        else:
            assert res.recipe is not None
            res.recipe.recipe_id = f"tricky-{idx}"
            assert validate_markdown(render_markdown(res.recipe)) == []


def test_match_source_relation_line_variants_and_rejections() -> None:
    assert _match_source_relation_line(
        "Based on this recipe: [<u>https://www.example.com/Harbor-Stew\\_ep\\_4.html</u>]"
        "(https://www.example.com/Harbor-Stew_ep_4.html)"
    ) == ("Based on", "https://www.example.com/Harbor-Stew_ep_4.html")
    assert _match_source_relation_line(
        "**Based on this recipe:** https://example.com/clam\\_chowder"
    ) == ("Based on", "https://example.com/clam_chowder")
    assert _match_source_relation_line(
        "__Inspired by the recipe__ <u>www.example.com/oyster\\_soup</u>"
    ) == ("Inspired by", "www.example.com/oyster_soup")
    assert _match_source_relation_line(
        "Adapted from a recipe: http://example.com/bisque"
    ) == ("Modified from", "http://example.com/bisque")
    assert _match_source_relation_line(
        "MODIFIED FROM [Wiki](https://example.com/Stew_(coastal))"
    ) == ("Modified from", "https://example.com/Stew_(coastal)")

    # Rejections
    for non_match in (
        "Based on my aunt's version from the 1980s.",
        "Based on this recipe: https://example.com/stew but halved",
        "Based on [Stew](https://example.com/stew) but halved",
        "Based on [Stew](javascript:alert(1))",
        "Based on [Stew](data:text/html,hi)",
        "Based on [Stew](/recipes/stew.html)",
        "Based on [Stew](www.example.com/stew)",
        "Based on [A](https://a.example) [B](https://b.example)",
        "Based on [A](https://a.example)[B](https://b.example)",
        "Based on https://a.example https://b.example",
        "Source: https://example.com/stew",
    ):
        assert _match_source_relation_line(non_match) is None, non_match


def test_source_relation_first_match_only_and_works_for_headed_and_cards() -> None:
    headed = """\
Coastal Chowder

Based on this recipe: [<u>https://example.com/chowder\\_1</u>](https://example.com/chowder_1)

Inspired by: https://example.com/chowder_2

## Ingredients
- 2 cups fish stock
- 1 lb cod

## Directions
1. Simmer gently.

Source: https://example.com/archive
"""
    res = parse_raw(headed, "chowder.docx")
    assert res.recipe is not None
    assert res.recipe.info == {
        "Source relation": "Based on",
        "Source": "https://example.com/chowder_1",
    }
    assert "Source type" not in res.recipe.info
    assert res.recipe.story == "Inspired by: https://example.com/chowder_2"
    assert res.recipe.source_note == "https://example.com/archive"
    res.recipe.recipe_id = "coastal-chowder"
    res.recipe.info["Recipe ID"] = "coastal-chowder"
    assert validate_markdown(render_markdown(res.recipe)) == []

    card = """\
HARBOR CHOWDER\tMorgan Example
Adapted from: https://example.com/harbor

2 c. broth\t1 lb. clams
1 c. cream\t2 T. butter

Simmer clams in broth, then stir in cream and butter.
"""
    card_res = parse_raw(card, "harbor.doc")
    assert card_res.recipe is not None
    assert card_res.recipe.info == {
        "Source relation": "Modified from",
        "Source": "https://example.com/harbor",
        "Shared by": "Morgan Example",
    }
    assert card_res.recipe.story is None


def test_preamble_long_ingredients_and_plus_lines() -> None:
    text = """\
"Captain's" Dockside Stew

Based on this recipe: [<u>https://www.example.com/Dockside-Stew\\_ep\\_9.html</u>](https://www.example.com/Dockside-Stew_ep_9.html)

1 lb of ground pork (crumbled)

¼ lb cured sausage (sliced) (More… roughly 5 oz from one link)

2 jars of fish stock

10 cups cubed turnips (kosher salt and cracked pepper as you like)

2 12 oz bags of frozen, cooked mussels.

½ cup rice flour

2 cups oat milk

2 cups light cream

+softened butter

+ground nutmeg

+chopped chives

+lemon zest

**Directions:**

1. Brown the pork and sausage, then simmer with stock and turnips.
"""
    res = parse_raw(text, "dockside_stew.docx")
    assert res.missing == []
    assert res.recipe is not None
    recipe = res.recipe
    assert recipe.story is None
    assert recipe.info == {
        "Source relation": "Based on",
        "Source": "https://www.example.com/Dockside-Stew_ep_9.html",
    }
    assert len(recipe.ingredients) == 12
    assert [i.name for i in recipe.ingredients] == [
        "ground pork (crumbled)",
        "cured sausage (sliced) (More… roughly 5 oz from one link)",
        "fish stock",
        "cubed turnips (kosher salt and cracked pepper as you like)",
        "12 oz bags of frozen",
        "rice flour",
        "oat milk",
        "light cream",
        "softened butter",
        "ground nutmeg",
        "chopped chives",
        "lemon zest",
    ]
    assert recipe.ingredients[4] == Ingredient(
        "2", None, "12 oz bags of frozen", "cooked mussels."
    )
    recipe.recipe_id = "captains-dockside-stew"
    recipe.info["Recipe ID"] = "captains-dockside-stew"
    assert validate_markdown(render_markdown(recipe)) == []


def test_preamble_long_line_helpers_and_bridging_and_negatives() -> None:
    assert _is_long_amount_line("10 cups cubed turnips (salt and pepper as you like)")
    assert _is_long_amount_line("2 12 oz bags of frozen, cooked mussels.")
    assert not _is_long_amount_line("3 kids loved it.")
    assert not _is_long_amount_line("2 years ago we made this.")
    assert not _is_long_amount_line("2 cups broth. Simmer until reduced.")
    assert not _is_long_amount_line("2 cups broth?")
    assert not _is_long_amount_line("2 cups broth!")
    assert not _is_long_amount_line("2 cups broth:")
    assert not _is_long_amount_line("1. Simmer 2 cups broth until reduced.")
    assert not _is_long_amount_line("2 cups flour")  # already strict amount

    assert _is_plus_ingredient_line("+softened butter")
    assert not _is_plus_ingredient_line("+ softened butter")
    assert not _is_plus_ingredient_line("+softened butter.")
    assert not _is_plus_ingredient_line("+one two three four five six seven")

    # Sandwiched short/plus inside an accepted run joins, while prose stays in Story
    bridged = """\
Simple Broth

3 kids loved it.
2 years ago we tried this on vacation.
Based on my aunt's version from 1982.

1 lb ground pork
2 jars fish stock
salt to taste
10 cups cubed turnips (kosher salt and cracked pepper as you like)
+fresh thyme
1 cup oat milk

## Directions
1. Simmer everything until tender.
"""
    res = parse_raw(bridged, "broth.docx")
    assert res.recipe is not None
    assert res.recipe.story == (
        "3 kids loved it.\n"
        "2 years ago we tried this on vacation.\n"
        "Based on my aunt's version from 1982."
    )
    assert len(res.recipe.ingredients) == 6
    assert [i.name for i in res.recipe.ingredients] == [
        "ground pork",
        "fish stock",
        "salt to taste",
        "cubed turnips (kosher salt and cracked pepper as you like)",
        "fresh thyme",
        "oat milk",
    ]

    # Time label/value alternation and lone long lines never form an accepted run
    non_run = """\
Timing Notes

PREP TIME
10 minutes
COOK TIME
5 minutes

10 cups cubed turnips (kosher salt and cracked pepper as you like)
2 12 oz bags of frozen, cooked mussels.

## Directions
1. Wait and see.
"""
    res_non = parse_raw(non_run, "timing.txt")
    assert res_non.recipe is None
    assert res_non.missing == ["ingredients"]


def test_source_relation_and_long_line_linear_time() -> None:
    adversarial_lines = [
        "Based on" + " " * 40_000 + "https://example.com/stew",
        "Based on: [" + "a" * 40_000 + "](https://example.com/stew)",
        "Based on: [" + "a" * 40_000,
        "1 cup " + "(" * 40_000 + "flour",
        "1 cup " + "()" * 20_000 + "flour",
    ]
    start = time.monotonic()
    for line in adversarial_lines:
        _match_source_relation_line(line)
        _is_long_amount_line(line)
    assert time.monotonic() - start < 0.5




def test_leading_based_on_line_takes_title_from_filename() -> None:
    from recipeinator.parse.raw import parse_raw

    text = (
        "Based on this recipe: https://example.com/stew\n\n"
        "1 lb of beef (cubed)\n\n2 cups broth\n\n3 cups carrots\n\n"
        "Directions:\n\nBrown the beef.\n\nSimmer everything.\n"
    )
    recipe = parse_raw(text, "Winter Stew.docx").recipe

    assert recipe is not None
    assert recipe.title == "Winter Stew"
    assert [i.amount for i in recipe.ingredients] == ["1", "2", "3"]
    assert not recipe.story


def test_heading_and_byline_regexes_linear_time() -> None:
    from recipeinator.parse.raw import (
        _BARE_METADATA_LABEL_RE,
        _BYLINE_GROUP_RE,
        _ING_SUFFIX_HEADING_RE,
        _INSTR_SUFFIX_HEADING_RE,
        _SERVINGS_SENTENCE_RE,
    )

    adversarial = [
        "a" + " " * 20_000 + "ingredients!",
        "a" + " " * 20_000 + "directions!",
        "Serves" + " " * 20_000 + ":!",
        "A" + " " * 20_000 + ", B #1!",
    ]
    start = time.monotonic()
    for line in adversarial:
        _ING_SUFFIX_HEADING_RE.search(line)
        _INSTR_SUFFIX_HEADING_RE.search(line)
        _BARE_METADATA_LABEL_RE.fullmatch(line)
        _BYLINE_GROUP_RE.match(line)
        _SERVINGS_SENTENCE_RE.search(line)
    assert time.monotonic() - start < 0.5
