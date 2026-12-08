from pathlib import Path

import pytest

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import Ingredient, Recipe

GOLDEN_PATH = Path(__file__).parent / "fixtures" / "golden_recipe.md"


def _golden_recipe() -> Recipe:
    return Recipe(
        title="Creamy Garlic Chicken",
        recipe_id="creamy-garlic-chicken",
        info={
            "Recipe ID": "creamy-garlic-chicken",
            "Source type": "Video",
            "Source": "[YouTube video](https://youtube.com/watch?v=VIDEO_ID)",
            "Creator": "Channel Name",
            "Video timestamp": "03:42–09:18",
            "Servings": "4",
            "Prep time": "15 minutes",
            "Cook time": "30 minutes",
            "Total time": "45 minutes",
            "Category": "Dinner",
            "Cuisine": "American",
            "Difficulty": "Easy",
            "Status": "Untested",
            "Tags": "chicken, weeknight, skillet",
            "Captured": "2026-08-29",
        },
        ingredients=[
            Ingredient("4", "whole", "chicken breasts", "pounded evenly"),
            Ingredient("1", "tsp", "kosher salt", "divided"),
            Ingredient("½", "tsp", "black pepper", None),
            Ingredient("2", "tbsp", "olive oil", None),
            Ingredient("4", "cloves", "garlic", "minced"),
            Ingredient("1", "cup", "heavy cream", None),
            Ingredient("½", "cup", "Parmesan cheese", "finely grated"),
        ],
        instructions=[
            "Pound the chicken breasts to an even thickness. Season with salt and black pepper.",
            "Heat the olive oil in a large skillet over medium-high heat.",
            "Cook the chicken for approximately five minutes per side. Remove it from the skillet.",
            "Add the garlic and cook for 30 seconds.",
            "Add the heavy cream and Parmesan. Simmer for five minutes, stirring occasionally.",
            "Return the chicken to the skillet and cook until its internal temperature reaches 165°F.",
        ],
        source_note=(
            "The creator did not state the exact quantity of Parmesan. "
            "The listed amount is estimated from the video."
        ),
    )


def test_golden_byte_exact_round_trip():
    golden_text = GOLDEN_PATH.read_text(encoding="utf-8")
    recipe = _golden_recipe()

    rendered = render_markdown(recipe)
    assert rendered == golden_text

    parsed = parse_markdown(golden_text)
    assert parsed == recipe
    assert render_markdown(parsed) == golden_text


def test_minimal_recipe_round_trip():
    recipe = Recipe(
        title="Buttered Toast",
        recipe_id="buttered-toast",
        info={"Recipe ID": "buttered-toast"},
        ingredients=[Ingredient(None, None, "bread", "sliced")],
        instructions=["Toast the bread."],
    )
    rendered = render_markdown(recipe)
    assert rendered.endswith("\n") and not rendered.endswith("\n\n")
    assert "|  |  | bread | sliced |" in rendered
    assert parse_markdown(rendered) == recipe
    assert render_markdown(parse_markdown(rendered)) == rendered


def test_empty_servings_not_rendered():
    recipe = Recipe(
        title="Simple Soup",
        recipe_id="simple-soup",
        info={
            "Recipe ID": "simple-soup",
            "Servings": "",
            "Prep time": "   ",
            "Category": "Lunch",
        },
        ingredients=[Ingredient("2", "cups", "broth", None)],
        instructions=["Warm the broth."],
    )
    rendered = render_markdown(recipe)
    assert "| Servings |" not in rendered
    assert "| Prep time |" not in rendered
    assert "| Category | Lunch |" in rendered


def test_story_and_picture_only_when_set():
    base = Recipe(
        title="Pan Pizza",
        recipe_id="pan-pizza",
        info={"Recipe ID": "pan-pizza"},
        ingredients=[Ingredient("1", "ball", "dough", None)],
        instructions=["Bake until golden."],
    )
    rendered_without = render_markdown(base)
    assert "## Story" not in rendered_without
    assert "## Picture" not in rendered_without
    assert "## Notes" not in rendered_without

    with_optionals = Recipe(
        title="Pan Pizza",
        recipe_id="pan-pizza",
        info={"Recipe ID": "pan-pizza"},
        ingredients=[Ingredient("1", "ball", "dough", None)],
        instructions=["Bake until golden."],
        story="Made every Friday night.\n\nBest in cast iron.",
        picture="images/pan-pizza.jpg",
        notes="Use whole-milk mozzarella.\nLet rest 5 minutes.",
        source_note="Adapted from an old notebook.",
    )
    rendered_with = render_markdown(with_optionals)
    assert "## Story" in rendered_with
    assert "## Picture" in rendered_with
    assert "![lead image](images/pan-pizza.jpg)" in rendered_with
    assert "## Notes" in rendered_with
    assert parse_markdown(rendered_with) == with_optionals
    assert render_markdown(parse_markdown(rendered_with)) == rendered_with


def test_escaped_backslash_source_note():
    golden_text = GOLDEN_PATH.read_text(encoding="utf-8")
    escaped_text = golden_text.replace("> **Source note:**", r"\> **Source note:**")
    assert r"\> **Source note:**" in escaped_text

    parsed = parse_markdown(escaped_text)
    assert parsed == _golden_recipe()
    assert render_markdown(parsed) == golden_text


def test_pipe_escaping_round_trip():
    recipe = Recipe(
        title="Herb Oil",
        recipe_id="herb-oil",
        info={
            "Recipe ID": "herb-oil",
            "Source": "Book A | Edition 2",
        },
        ingredients=[
            Ingredient("1 | 2", "tbsp", "olive oil | butter", "melted | warm"),
            Ingredient(None, None, "salt | pepper", None),
        ],
        instructions=["Combine everything."],
    )
    rendered = render_markdown(recipe)
    assert r"| Source | Book A \| Edition 2 |" in rendered
    assert r"| 1 \| 2 | tbsp | olive oil \| butter | melted \| warm |" in rendered
    assert r"|  |  | salt \| pepper |  |" in rendered

    parsed = parse_markdown(rendered)
    assert parsed == recipe
    assert render_markdown(parsed) == rendered


def test_extra_info_keys_and_recipe_id_precedence():
    recipe = Recipe(
        title="Custom Info Dish",
        recipe_id="custom-info-dish",
        info={
            "Recipe ID": "ignored-different-id",
            "Beta key": "second",
            "Category": "Dinner",
            "Alpha key": "first",
        },
        ingredients=[Ingredient("1", None, "egg", None)],
        instructions=["Cook the egg."],
    )
    rendered = render_markdown(recipe)
    info_lines = [
        ln for ln in rendered.splitlines() if ln.startswith("| ") and ln != "| Field | Value |"
    ]
    # First 4 rows belong to Recipe Info table
    assert info_lines[:4] == [
        "| Recipe ID | custom-info-dish |",
        "| Category | Dinner |",
        "| Beta key | second |",
        "| Alpha key | first |",
    ]
    parsed = parse_markdown(rendered)
    assert parsed.recipe_id == "custom-info-dish"
    assert list(parsed.info.keys()) == ["Recipe ID", "Category", "Beta key", "Alpha key"]


def test_parse_errors_report_line_numbers():
    with pytest.raises(ValueError, match=r"line 1"):
        parse_markdown("")

    with pytest.raises(ValueError, match=r"line 1"):
        parse_markdown("## Recipe Info\n\n| Field | Value |\n|---|---|\n")

    # Section expected to hold a table that does not (line 5)
    bad_info = (
        "# Dish\n\n"
        "## Recipe Info\n\n"
        "Servings: 4\n\n"
        "## Ingredient List\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup | water |  |\n\n"
        "## Instructions\n\n"
        "1. Boil.\n"
    )
    with pytest.raises(ValueError, match=r"line 5"):
        parse_markdown(bad_info)

    # Bad ingredient table row (wrong column count on line 11)
    bad_ing = (
        "# Dish\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | dish |\n\n"
        "## Ingredient List\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup | water |\n\n"
        "## Instructions\n\n"
        "1. Boil.\n"
    )
    with pytest.raises(ValueError, match=r"line 13"):
        parse_markdown(bad_ing)

    # Non-numbered instruction on line 17
    bad_instr = (
        "# Dish\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | dish |\n\n"
        "## Ingredient List\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup | water |  |\n\n"
        "## Instructions\n\n"
        "- Boil water.\n"
    )
    with pytest.raises(ValueError, match=r"line 17"):
        parse_markdown(bad_instr)

    # Malformed Picture section on line 11
    bad_pic = (
        "# Dish\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | dish |\n\n"
        "## Picture\n\n"
        "just-a-path.jpg\n\n"
        "## Ingredient List\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup | water |  |\n\n"
        "## Instructions\n\n"
        "1. Boil.\n"
    )
    with pytest.raises(ValueError, match=r"line 11"):
        parse_markdown(bad_pic)

    # Unknown section on line 9
    unknown_sec = (
        "# Dish\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | dish |\n\n"
        "## Equipment\n\n"
        "Skillet\n"
    )
    with pytest.raises(ValueError, match=r"line 9"):
        parse_markdown(unknown_sec)

    # Missing required section reports a line number
    missing_sec = (
        "# Dish\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | dish |\n"
    )
    with pytest.raises(ValueError, match=r"line \d+"):
        parse_markdown(missing_sec)

    # Blank line inside instructions list (line 18)
    blank_in_instr = (
        "# Dish\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | dish |\n\n"
        "## Ingredient List\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup | water |  |\n\n"
        "## Instructions\n\n"
        "1. Boil.\n\n"
        "2. Serve.\n"
    )
    with pytest.raises(ValueError, match=r"line 18"):
        parse_markdown(blank_in_instr)

    # Missing ingredient name in Ingredient List (line 13)
    empty_ing_name = (
        "# Dish\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | dish |\n\n"
        "## Ingredient List\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup |  |  |\n\n"
        "## Instructions\n\n"
        "1. Boil.\n"
    )
    with pytest.raises(ValueError, match=r"line 13"):
        parse_markdown(empty_ing_name)


def _valid_recipe(**overrides) -> Recipe:
    kwargs = dict(
        title="Simple Dish",
        recipe_id="simple-dish",
        info={"Recipe ID": "simple-dish"},
        ingredients=[Ingredient("1", "cup", "water", None)],
        instructions=["Boil the water."],
    )
    kwargs.update(overrides)
    return Recipe(**kwargs)


def test_render_rejects_invalid_title():
    for bad_title in ("", "   ", "Line 1\nLine 2", "Trailing\n"):
        with pytest.raises(ValueError, match="title"):
            render_markdown(_valid_recipe(title=bad_title))


def test_render_rejects_empty_recipe_id():
    for bad_id in ("", "   "):
        with pytest.raises(ValueError, match="recipe_id"):
            render_markdown(_valid_recipe(recipe_id=bad_id))


def test_render_rejects_heading_line_in_story_or_notes():
    with pytest.raises(ValueError, match="story"):
        render_markdown(_valid_recipe(story="Intro.\n## Fake Section\nMore text."))
    with pytest.raises(ValueError, match="notes"):
        render_markdown(_valid_recipe(notes="# Heading\nKeep refrigerated."))


def test_render_rejects_source_note_prefix_in_last_paragraph():
    for bad_block in (
        "> **Source note:** spoofed",
        r"\> **Source note:** spoofed",
        "First paragraph.\n\n> **Source note:** spoofed",
        "First paragraph.\n\n\\> **Source note:** spoofed\n> continued",
    ):
        with pytest.raises(ValueError, match="story"):
            render_markdown(_valid_recipe(story=bad_block))
        with pytest.raises(ValueError, match="notes"):
            render_markdown(_valid_recipe(notes=bad_block))

    # Earlier paragraph starting with the prefix is safe when followed by another paragraph.
    safe = _valid_recipe(notes="> **Source note:** quoted earlier.\n\nFinal note.")
    assert parse_markdown(render_markdown(safe)) == safe


def test_render_rejects_invalid_instruction():
    for bad_steps in ([""], ["   "], ["Boil.", "   "], ["Step 1\nStep 2"]):
        with pytest.raises(ValueError, match="instruction"):
            render_markdown(_valid_recipe(instructions=bad_steps))


def test_render_rejects_invalid_ingredient_or_info_cell():
    for bad_name in ("", "   "):
        with pytest.raises(ValueError, match="name"):
            render_markdown(_valid_recipe(ingredients=[Ingredient("1", "cup", bad_name, None)]))

    for field, ing in (
        ("amount", Ingredient("1\n2", "cup", "water", None)),
        ("unit", Ingredient("1", "c\nup", "water", None)),
        ("name", Ingredient("1", "cup", "cold\nwater", None)),
        ("preparation", Ingredient("1", "cup", "water", "chilled\nwell")),
    ):
        with pytest.raises(ValueError, match=field):
            render_markdown(_valid_recipe(ingredients=[ing]))

    with pytest.raises(ValueError, match="Source"):
        render_markdown(_valid_recipe(info={"Source": "Line 1\nLine 2"}))
    with pytest.raises(ValueError, match="Custom"):
        render_markdown(_valid_recipe(info={"Custom": "Line 1\nLine 2"}))
    with pytest.raises(ValueError, match="recipe_id"):
        render_markdown(_valid_recipe(recipe_id="bad\nid"))
    with pytest.raises(ValueError, match="Recipe Info"):
        render_markdown(_valid_recipe(info={"Bad\nKey": "value"}))
