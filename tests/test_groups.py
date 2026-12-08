from pathlib import Path

import pytest

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.parse.raw import _classify_heading, parse_raw
from recipeinator.validate import validate_markdown

GOLDEN_PATH = Path(__file__).parent / "fixtures" / "golden_recipe.md"

LEMON_TART_EXPECTED = """\
# Lemon Tart

## Recipe Info

| Field | Value |
|---|---|
| Recipe ID | lemon-tart |
| Servings | 8 |

## Ingredient List

| Amount | Unit | Ingredient | Preparation |
|---:|---|---|---|
| 1 | pinch | salt |  |

### For the crust

| Amount | Unit | Ingredient | Preparation |
|---:|---|---|---|
| 1 ½ | cups | flour |  |
| ½ | cup | butter | cold, cubed |

### For the filling

| Amount | Unit | Ingredient | Preparation |
|---:|---|---|---|
| 3 |  | eggs |  |
| ½ | cup | lemon juice |  |

## Instructions

1. Heat the oven to 350°F.

### Crust

1. Rub the butter into the flour.
2. Press into a tart pan and bake 15 minutes.

### Filling

1. Whisk the eggs and lemon juice.
2. Pour into the crust and bake 20 minutes.
"""


def _lemon_tart_recipe() -> Recipe:
    return Recipe(
        title="Lemon Tart",
        recipe_id="lemon-tart",
        info={"Recipe ID": "lemon-tart", "Servings": "8"},
        ingredients=[
            Ingredient("1", "pinch", "salt", None),
            Ingredient("1 ½", "cups", "flour", None),
            Ingredient("½", "cup", "butter", "cold, cubed"),
            Ingredient("3", None, "eggs", None),
            Ingredient("½", "cup", "lemon juice", None),
        ],
        instructions=[
            "Heat the oven to 350°F.",
            "Rub the butter into the flour.",
            "Press into a tart pan and bake 15 minutes.",
            "Whisk the eggs and lemon juice.",
            "Pour into the crust and bake 20 minutes.",
        ],
        ingredient_groups={1: "For the crust", 3: "For the filling"},
        instruction_groups={1: "Crust", 3: "Filling"},
    )


def _base_recipe(**overrides) -> Recipe:
    kwargs = dict(
        title="Simple Tart",
        recipe_id="simple-tart",
        info={"Recipe ID": "simple-tart"},
        ingredients=[
            Ingredient("1", "cup", "flour", None),
            Ingredient("2", "tbsp", "sugar", None),
        ],
        instructions=[
            "Mix the flour and sugar.",
            "Bake until set.",
        ],
    )
    kwargs.update(overrides)
    return Recipe(**kwargs)


# ---------------------------------------------------------------------------
# Render & parse tests
# ---------------------------------------------------------------------------


def test_lemon_tart_exact_render_and_round_trip():
    recipe = _lemon_tart_recipe()
    rendered = render_markdown(recipe)
    assert rendered == LEMON_TART_EXPECTED
    assert parse_markdown(rendered) == recipe
    assert validate_markdown(rendered) == []


def test_golden_fixture_still_byte_identical():
    golden_text = GOLDEN_PATH.read_text(encoding="utf-8")
    parsed = parse_markdown(golden_text)
    assert parsed.ingredient_groups == {}
    assert parsed.instruction_groups == {}
    assert render_markdown(parsed) == golden_text
    assert validate_markdown(golden_text) == []


def test_group_at_key_zero_has_no_leading_block():
    recipe = _base_recipe(
        ingredient_groups={0: "Base", 1: "Topping"},
        instruction_groups={0: "Prep", 1: "Bake"},
    )
    rendered = render_markdown(recipe)
    assert "## Ingredient List\n\n### Base\n\n| Amount |" in rendered
    assert "## Instructions\n\n### Prep\n\n1. Mix the flour and sugar.\n\n### Bake\n\n1. Bake until set.\n" in rendered
    assert parse_markdown(rendered) == recipe
    assert validate_markdown(rendered) == []


def test_independent_grouping_and_unsorted_dict_keys_and_label_stripping():
    # Ingredients grouped, instructions flat; dict keys inserted out of order; padded labels.
    ing_only = _base_recipe(ingredient_groups={1: "  Sweetener  ", 0: "  Dry  "})
    rendered = render_markdown(ing_only)
    assert "### Dry\n\n| Amount |" in rendered
    assert rendered.index("### Dry") < rendered.index("### Sweetener")
    parsed = parse_markdown(rendered)
    assert parsed.ingredient_groups == {0: "Dry", 1: "Sweetener"}
    assert parsed.instruction_groups == {}
    assert validate_markdown(rendered) == []

    # Instructions grouped, ingredients flat.
    instr_only = _base_recipe(instruction_groups={0: "Steps"})
    rendered2 = render_markdown(instr_only)
    parsed2 = parse_markdown(rendered2)
    assert parsed2 == instr_only
    assert validate_markdown(rendered2) == []


def test_parse_accepts_continuous_numbering_and_missing_blank_line_after_group_heading():
    doc = (
        "# Tart\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | tart |\n\n"
        "## Ingredient List\n\n"
        "### Crust\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup | flour |  |\n\n"
        "## Instructions\n\n"
        "### Part One\n"
        "1. First step.\n"
        "2. Second step.\n\n"
        "### Part Two\n"
        "3. Third step.\n"
        "4. Fourth step.\n"
    )
    parsed = parse_markdown(doc)
    assert parsed.ingredient_groups == {0: "Crust"}
    assert parsed.instruction_groups == {0: "Part One", 2: "Part Two"}
    assert parsed.instructions == [
        "First step.",
        "Second step.",
        "Third step.",
        "Fourth step.",
    ]
    assert validate_markdown(doc) == []


def test_render_rejects_invalid_group_keys_and_labels():
    # Out-of-range keys (negative, == len, > len, non-empty group on empty list)
    for bad_groups in ({-1: "Crust"}, {2: "Crust"}, {5: "Crust"}):
        with pytest.raises(ValueError):
            render_markdown(_base_recipe(ingredient_groups=bad_groups))
        with pytest.raises(ValueError):
            render_markdown(_base_recipe(instruction_groups=bad_groups))

    with pytest.raises(ValueError):
        render_markdown(_base_recipe(ingredients=[], ingredient_groups={0: "Crust"}))
    with pytest.raises(ValueError):
        render_markdown(_base_recipe(instructions=[], instruction_groups={0: "Crust"}))

    # Non-int keys (including str, float, bool)
    for bad_key in ("0", 0.5, True, False):
        with pytest.raises(ValueError):
            render_markdown(_base_recipe(ingredient_groups={bad_key: "Crust"}))  # type: ignore[dict-item]
        with pytest.raises(ValueError):
            render_markdown(_base_recipe(instruction_groups={bad_key: "Crust"}))  # type: ignore[dict-item]

    # Invalid labels: empty, whitespace, newline, starts with '#'
    for bad_label in ("", "   ", "Crust\nFilling", "Crust\r\n", "# Crust", "  ### Crust"):
        with pytest.raises(ValueError):
            render_markdown(_base_recipe(ingredient_groups={0: bad_label}))
        with pytest.raises(ValueError):
            render_markdown(_base_recipe(instruction_groups={0: bad_label}))


def test_parse_errors_for_groups_report_heading_line_numbers():
    # Empty label on line 10 (### alone) in Ingredient List
    empty_ing_label = (
        "# Tart\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | tart |\n\n"
        "## Ingredient List\n"
        "###\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup | flour |  |\n\n"
        "## Instructions\n\n"
        "1. Mix.\n"
    )
    with pytest.raises(ValueError, match=r"line 10"):
        parse_markdown(empty_ing_label)

    # Empty ingredient group (no lines at all) on line 10
    empty_ing_group_no_lines = (
        "# Tart\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | tart |\n\n"
        "## Ingredient List\n"
        "### Crust\n\n"
        "### Filling\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup | flour |  |\n\n"
        "## Instructions\n\n"
        "1. Mix.\n"
    )
    with pytest.raises(ValueError, match=r"line 10"):
        parse_markdown(empty_ing_group_no_lines)

    # Empty ingredient group (header + separator, zero data rows) on line 10
    empty_ing_group_zero_rows = (
        "# Tart\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | tart |\n\n"
        "## Ingredient List\n"
        "### Crust\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n\n"
        "## Instructions\n\n"
        "1. Mix.\n"
    )
    with pytest.raises(ValueError, match=r"line 10"):
        parse_markdown(empty_ing_group_zero_rows)

    # Empty label on line 17 (###   ) in Instructions
    empty_instr_label = (
        "# Tart\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | tart |\n\n"
        "## Ingredient List\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup | flour |  |\n\n"
        "## Instructions\n\n"
        "###   \n\n"
        "1. Mix.\n"
    )
    with pytest.raises(ValueError, match=r"line 17"):
        parse_markdown(empty_instr_label)

    # Empty instruction group on line 17
    empty_instr_group = (
        "# Tart\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | tart |\n\n"
        "## Ingredient List\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup | flour |  |\n\n"
        "## Instructions\n\n"
        "### Crust\n\n"
        "### Filling\n\n"
        "1. Bake.\n"
    )
    with pytest.raises(ValueError, match=r"line 17"):
        parse_markdown(empty_instr_group)

    # #### is NOT a group heading; triggers table/list error on that line
    h4_in_instr = (
        "# Tart\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | tart |\n\n"
        "## Ingredient List\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup | flour |  |\n\n"
        "## Instructions\n\n"
        "#### Not a group\n\n"
        "1. Bake.\n"
    )
    with pytest.raises(ValueError, match=r"line 17"):
        parse_markdown(h4_in_instr)


# ---------------------------------------------------------------------------
# Validator tests
# ---------------------------------------------------------------------------


def test_validate_grouped_document_clean():
    assert validate_markdown(LEMON_TART_EXPECTED) == []


def test_validate_empty_ingredient_group_reports_bad_ingredient_table():
    doc = (
        "# Tart\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | tart |\n\n"
        "## Ingredient List\n\n"
        "### Crust\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n\n"
        "## Instructions\n\n"
        "1. Bake.\n"
    )
    problems = validate_markdown(doc)
    assert [(p.code, p.line) for p in problems] == [("BAD_INGREDIENT_TABLE", 11)]

    # Empty ### label in Ingredient List also reports BAD_INGREDIENT_TABLE
    doc_empty_label = (
        "# Tart\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | tart |\n\n"
        "## Ingredient List\n\n"
        "###\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup | flour |  |\n\n"
        "## Instructions\n\n"
        "1. Bake.\n"
    )
    problems2 = validate_markdown(doc_empty_label)
    assert [(p.code, p.line) for p in problems2] == [("BAD_INGREDIENT_TABLE", 11)]


def test_validate_empty_instruction_group_reports_unparseable():
    doc = (
        "# Tart\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | tart |\n\n"
        "## Ingredient List\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup | flour |  |\n\n"
        "## Instructions\n\n"
        "### Crust\n"
    )
    problems = validate_markdown(doc)
    assert [(p.code, p.line) for p in problems] == [("UNPARSEABLE", 17)]

    # Empty ### label in Instructions also reports UNPARSEABLE
    doc_empty_label = (
        "# Tart\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | tart |\n\n"
        "## Ingredient List\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup | flour |  |\n\n"
        "## Instructions\n\n"
        "###\n\n"
        "1. Bake.\n"
    )
    problems2 = validate_markdown(doc_empty_label)
    assert [(p.code, p.line) for p in problems2] == [("UNPARSEABLE", 17)]


# ---------------------------------------------------------------------------
# Raw parser tests (5a, 5b, 5c, 5d)
# ---------------------------------------------------------------------------


def test_raw_5a_ingredient_labels_and_negatives():
    text = """\
Savory Pie

## Ingredients
- 1 pinch salt
For the crust:
- 1 cup flour
- **Topping:**
- 2 tbsp breadcrumbs
- For the sauce:
- 1 cup broth
### Glaze
- 1 tbsp honey
__Herbs__:
Salt: to taste
Pepper, to taste
**2 cups sugar**
1 cup flour:
salt and pepper
**Unused label**

## Instructions
1. Bake until golden.
"""
    res = parse_raw(text, "savory_pie.txt")
    assert res.missing == []
    assert res.recipe is not None
    recipe = res.recipe

    assert recipe.ingredient_groups == {
        1: "For the crust",
        2: "Topping",
        3: "For the sauce",
        4: "Glaze",
        5: "Herbs",
    }
    names = [ing.name for ing in recipe.ingredients]
    assert "Salt: to taste" in names
    assert "Pepper" in names
    assert "sugar" in names
    assert any(ing.amount == "2" and ing.unit == "cups" and ing.name == "sugar" for ing in recipe.ingredients)
    assert any("flour" in ing.name for ing in recipe.ingredients[5:])
    assert "salt and pepper" in names

    recipe.recipe_id = "savory-pie"
    assert validate_markdown(render_markdown(recipe)) == []


def test_raw_5b_instruction_labels_and_negatives_marked_and_unmarked():
    text = """\
Layered Tart

## Ingredients
- 1 cup flour

## Instructions
### Crust
1. Rub butter into flour.
**For the glaze:**
Whisk sugar and milk together.
Pour slowly over the top.
**To serve**
2. Slice cleanly.
**Glaze**:
3. Brush lightly.
For the crust:
4. Chill briefly.
Filling:
5. Whisk together the following:
6. Bake at 350 for 20 minutes:
7. Add the remaining ingredients
8. Slice and serve.
"""
    res = parse_raw(text, "layered_tart.txt")
    assert res.missing == []
    assert res.recipe is not None
    recipe = res.recipe

    # Unmarked line right after a label starts a NEW step (not appended to step 1),
    # and the line after it continues that new step.
    assert recipe.instructions == [
        "Rub butter into flour.",
        "Whisk sugar and milk together. Pour slowly over the top.",
        "Slice cleanly.",
        "Brush lightly.",
        "Chill briefly.",
        "Whisk together the following:",
        "Bake at 350 for 20 minutes:",
        "Add the remaining ingredients",
        "Slice and serve.",
    ]
    assert recipe.instruction_groups == {
        0: "Crust",
        1: "For the glaze",
        2: "To serve",
        3: "Glaze",
        4: "For the crust",
        5: "Filling",
    }
    recipe.recipe_id = "layered-tart"
    assert validate_markdown(render_markdown(recipe)) == []


def test_raw_5b_unmarked_negatives_stay_steps():
    text = """\
Simple Cake

## Ingredients
- 1 cup flour

## Method
To serve:
Whisk together the following:
Bake at 350 for 20 minutes:
Add the remaining ingredients
Slice and serve.
"""
    res = parse_raw(text, "simple_cake.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.instructions == [
        "Whisk together the following:",
        "Bake at 350 for 20 minutes:",
        "Add the remaining ingredients",
        "Slice and serve.",
    ]
    assert res.recipe.instruction_groups == {0: "To serve"}


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("Crust Ingredients", ("ingredients", "Crust")),
        ("**Filling Ingredients**", ("ingredients", "Filling")),
        ("Ingredients for the filling:", ("ingredients", "For the filling")),
        ("Pie Crust Ingredients", ("ingredients", "Pie Crust")),
        ("Dry ingredients", ("ingredients", "Dry")),
        ("Filling Directions", ("instructions", "Filling")),
        ("### Crust Method", ("instructions", "Crust")),
        ("Directions for the crust", ("instructions", "For the crust")),
        ("Steps for the glaze", ("instructions", "For the glaze")),
        ("Ingredients (serves 4)", ("ingredients", None)),
        ("Ingredients", ("ingredients", None)),
        ("Steps", ("instructions", None)),
        ("Add the remaining ingredients", None),
        ("Add remaining ingredients", None),
        ("Your ingredients:", None),
        ("Follow package directions.", None),
        ("Mix the 2 ingredients:", None),
        ("Instructions for the oven are below", None),
        ("Ingredients for", None),
        ("Crust Steps", None),
        ("Crust Preparation", None),
    ],
)
def test_raw_5c_classify_heading_table(line: str, expected):
    assert _classify_heading(line) == expected


def test_raw_5d_worked_example():
    text = """\
Lemon Tart

Crust Ingredients
- 1 cup flour
- 4 tbsp butter, cold
Crust Directions
1. Rub the butter into the flour.
2. Press into the pan.
Filling Ingredients
- 3 eggs
Filling Directions
1. Whisk the eggs.
2. Bake until set.
"""
    res = parse_raw(text, "lemon_tart.txt")
    assert res.missing == []
    assert res.recipe is not None
    recipe = res.recipe

    assert recipe.title == "Lemon Tart"
    assert len(recipe.ingredients) == 3
    assert recipe.ingredient_groups == {0: "Crust", 2: "Filling"}
    assert len(recipe.instructions) == 4
    assert recipe.instruction_groups == {0: "Crust", 2: "Filling"}

    recipe.recipe_id = "lemon-tart"
    recipe.info["Recipe ID"] = "lemon-tart"
    rendered = render_markdown(recipe)
    assert validate_markdown(rendered) == []
    assert parse_markdown(rendered) == recipe


def test_raw_table_rows_with_group_label_and_plain_heading_continuation():
    text = """\
Tart

## Ingredients
For the crust:
| Amount | Unit | Ingredient | Preparation |
| --- | --- | --- | --- |
| 1 | cup | flour |  |

## Ingredients
- 1 pinch salt

## Instructions
1. Mix together.
"""
    res = parse_raw(text, "tart.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert len(res.recipe.ingredients) == 2
    assert res.recipe.ingredient_groups == {0: "For the crust"}
    res.recipe.recipe_id = "tart"
    assert validate_markdown(render_markdown(res.recipe)) == []


def test_raw_5c_heading_label_chars_and_trimming():
    assert _classify_heading("## Crème Brûlée Ingredients") == (
        "ingredients",
        "Crème Brûlée",
    )
    assert _classify_heading("## Mac & Cheese Ingredients") == (
        "ingredients",
        "Mac & Cheese",
    )
    assert _classify_heading("## Baker’s Crust Ingredients") == (
        "ingredients",
        "Baker’s Crust",
    )
    assert _classify_heading("Ingredients for the glaze —") == (
        "ingredients",
        "For the glaze",
    )
    # Over 40 chars rejected
    long_label = "a" * 41
    assert _classify_heading(f"## {long_label} Ingredients") is None


def test_raw_5d_dropped_empty_labels_and_empty_step_carry():
    # Matches the input from test_step_marker_alone_and_unmarked_instructions
    # plus empty-step label carry and in-section label replacing heading label.
    text = """\
Two Part Dish

## Ingredients (Part 1)
For the crust:
- 1 cup flour
**For the filling**
### Glaze
- 2 tbsp honey
Trailing unused label:

## Steps
For the base:
Step 1
Step 2
Mix the flour with cold water.
For the top:
Step 3
### Final
Step 4
Drizzle with honey.
"""
    res = parse_raw(text, "two_part.txt")
    assert res.missing == []
    assert res.recipe is not None
    recipe = res.recipe

    assert [ing.name for ing in recipe.ingredients] == [
        "flour",
        "For the filling",
        "honey",
        "Trailing unused label",
    ]
    assert recipe.ingredient_groups == {0: "For the crust", 2: "Glaze"}
    assert recipe.instructions == [
        "Mix the flour with cold water.",
        "For the top",
        "Drizzle with honey.",
    ]
    # Step 1 was empty -> "For the base" carried to Step 2.
    # "For the top:" was followed only by an empty Step 3 and "### Final",
    # so it stayed as its own step and "Final" attached to Step 4.
    assert recipe.instruction_groups == {0: "For the base", 2: "Final"}

    recipe.recipe_id = "two-part-dish"
    assert validate_markdown(render_markdown(recipe)) == []


def test_raw_5d_in_section_label_replaces_heading_label_and_overlong_label_dropped():
    overlong = "A" * 61
    text = f"""\
Simple Dish

Crust Ingredients
For the pastry:
- 1 cup flour
### {overlong}
- 1 tbsp water

## Instructions
1. Mix together.
"""
    res = parse_raw(text, "simple.txt")
    assert res.missing == []
    assert res.recipe is not None
    recipe = res.recipe
    assert len(recipe.ingredients) == 3
    assert recipe.ingredients[1].name == overlong
    assert recipe.ingredient_groups == {0: "For the pastry"}
    recipe.recipe_id = "simple-dish"
    assert validate_markdown(render_markdown(recipe)) == []
