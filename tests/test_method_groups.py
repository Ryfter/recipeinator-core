"""Tests for cooking-method instruction groups, sentence splitting, and recipe page rendering."""

from __future__ import annotations

import json
from pathlib import Path
import re

from fastapi.testclient import TestClient
import pytest

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.instructions import (
    METHOD_LABELS,
    build_instruction_blocks,
    group_method_instructions,
    has_method_groups,
    method_icon_name,
    split_recipe_steps,
    split_sentences,
)
from recipeinator.model import Ingredient, Recipe
from recipeinator.parse.raw import parse_raw
from recipeinator.store import open_store
from recipeinator.validate import validate_markdown
from recipeinator.web import create_app
from recipeinator.webimport import extract_recipe


def _client(tmp_path: Path, *recipes: Recipe) -> tuple[TestClient, Path, str]:
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as st:
        for recipe in recipes:
            assert st.add_markdown(render_markdown(recipe)) == []
    app = create_app(db_path)
    return TestClient(app), db_path, app.state.csrf_token


# ---------------------------------------------------------------------------
# Conservative sentence splitter
# ---------------------------------------------------------------------------


def test_split_sentences_oven_example():
    text = (
        "Pre-heat oven to 250. Put the mix into an ungreased roasting pan. "
        "Bake for 1 hour, stirring every 15 minutes. "
        "Spread on a paper towel to cool for 15 minutes."
    )
    assert split_sentences(text) == [
        "Pre-heat oven to 250.",
        "Put the mix into an ungreased roasting pan.",
        "Bake for 1 hour, stirring every 15 minutes.",
        "Spread on a paper towel to cool for 15 minutes.",
    ]


@pytest.mark.parametrize(
    "text",
    [
        "Cook 1 hr. Let it rest covered.",
        "Bake 20 min. Check the center with a toothpick.",
        "Add 8 oz. Cream cheese works best softened.",
        "Brown 1 lb. Beef should be drained well.",
        "Simmer approx. Half the broth will reduce.",
        "Stir in 2 tbsp. Butter should be cold.",
        "Stir in 2 Tbsp. Butter should be cold.",
        "Add 1 tsp. Vanilla is optional.",
        "1. Mix dry ingredients together.",
        "Step 1. Stir in the warm milk.",
        "No. 1. Keep the lid closed while steaming.",
        "Stir well. serve immediately while hot.",
        "Simmer gently... Until thickened.",
        "See J. Baker for the original glaze note.",
    ],
)
def test_split_sentences_does_not_split_tricky_text(text: str):
    assert split_sentences(text) == [text]


def test_split_sentences_keeps_abbreviations_while_splitting_real_boundaries():
    text = (
        "Add 2 tbsp. Butter melts quickly. "
        "Simmer 10 min. Stir once and serve at 165°F. Garnish with herbs."
    )
    assert split_sentences(text) == [
        "Add 2 tbsp. Butter melts quickly.",
        "Simmer 10 min. Stir once and serve at 165°F.",
        "Garnish with herbs.",
    ]


def test_split_sentences_empty_and_whitespace():
    assert split_sentences("") == []
    assert split_sentences("   ") == []
    assert split_sentences("Single sentence without period") == [
        "Single sentence without period"
    ]


# ---------------------------------------------------------------------------
# Parser: method-labelled instructions -> ### <Method> subsections
# ---------------------------------------------------------------------------


def test_raw_parser_splits_shared_and_method_groups_with_sentence_splitting():
    text = """\
Crispy Cereal Mix

## Ingredients
- 6 cups toasted cereal squares
- 2 cups mini pretzels
- 4 tbsp butter
- 2 tbsp seasoning blend

## Instructions
1. Mix cereal and pretzels in a large bowl.
2. Melt butter and stir in seasoning blend.
3. Pour butter mixture over cereal and toss to coat.
4. Oven: Pre-heat oven to 250. Put the mix into an ungreased roasting pan. Bake for 1 hour, stirring every 15 minutes. Spread on a paper towel to cool for 15 minutes.
5. Microwave: Put the mix in a large microwave-safe bowl. Microwave on high for 6 minutes, stirring every 2 minutes. Spread on paper towels to cool.
"""
    res = parse_raw(text, "crispy_cereal_mix.txt")
    assert res.missing == []
    assert res.recipe is not None
    recipe = res.recipe

    assert recipe.instructions == [
        "Mix cereal and pretzels in a large bowl.",
        "Melt butter and stir in seasoning blend.",
        "Pour butter mixture over cereal and toss to coat.",
        "Pre-heat oven to 250.",
        "Put the mix into an ungreased roasting pan.",
        "Bake for 1 hour, stirring every 15 minutes.",
        "Spread on a paper towel to cool for 15 minutes.",
        "Put the mix in a large microwave-safe bowl.",
        "Microwave on high for 6 minutes, stirring every 2 minutes.",
        "Spread on paper towels to cool.",
    ]
    assert recipe.instruction_groups == {3: "Oven", 7: "Microwave"}

    recipe.recipe_id = "crispy-cereal-mix"
    recipe.info["Recipe ID"] = "crispy-cereal-mix"
    rendered = render_markdown(recipe)
    assert "### Oven\n\n1. Pre-heat oven to 250." in rendered
    assert "### Microwave\n\n1. Put the mix in a large microwave-safe bowl." in rendered
    assert validate_markdown(rendered) == []
    assert parse_markdown(rendered) == recipe


@pytest.mark.parametrize("label", METHOD_LABELS)
def test_raw_parser_recognises_all_method_labels(label: str):
    text = f"""\
Test Dish

## Ingredients
- 1 cup broth

## Instructions
1. Season the broth.
2. {label}: Heat thoroughly. Serve warm.
"""
    res = parse_raw(text, "test_dish.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.instructions == [
        "Season the broth.",
        "Heat thoroughly.",
        "Serve warm.",
    ]
    assert res.recipe.instruction_groups == {1: label}


def test_raw_parser_unnumbered_method_lines_after_numbered_shared_steps():
    text = """\
Spiced Nuts

## Ingredients
- 2 cups almonds

## Instructions
1. Toss almonds with oil and salt.
Oven: Roast at 325°F for 15 minutes. Cool on a baking sheet.
Air fryer: Cook at 300°F for 8 minutes. Shake halfway through.
"""
    res = parse_raw(text, "spiced_nuts.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.instructions == [
        "Toss almonds with oil and salt.",
        "Roast at 325°F for 15 minutes.",
        "Cool on a baking sheet.",
        "Cook at 300°F for 8 minutes.",
        "Shake halfway through.",
    ]
    assert res.recipe.instruction_groups == {1: "Oven", 3: "Air fryer"}


def test_raw_parser_contradictory_label_left_as_written():
    text = """\
Baked Beans

## Ingredients
- 2 cans beans

## Instructions
1. Stir beans and sauce together.
2. Stove: Preheat oven to 350°F. Bake uncovered for 45 minutes.
"""
    res = parse_raw(text, "baked_beans.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.instruction_groups == {1: "Stove"}
    assert res.recipe.instructions == [
        "Stir beans and sauce together.",
        "Preheat oven to 350°F.",
        "Bake uncovered for 45 minutes.",
    ]


def test_shared_steps_before_first_method_label_are_not_split():
    steps, groups = group_method_instructions(
        [
            "Whisk dry spices. Coat the chickpeas well.",
            "Oven: Spread on a sheet pan. Roast 25 minutes.",
        ],
        {},
    )
    assert steps == [
        "Whisk dry spices. Coat the chickpeas well.",
        "Spread on a sheet pan.",
        "Roast 25 minutes.",
    ]
    assert groups == {1: "Oven"}


def test_webimport_promotes_method_labelled_instructions():
    ld_json = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "name": "Weeknight Chili",
        "recipeIngredient": ["1 lb ground turkey", "2 cups tomato sauce"],
        "recipeInstructions": [
            {"@type": "HowToStep", "text": "Brown turkey with spices."},
            {
                "@type": "HowToStep",
                "text": "Slow cooker: Cook on low 6 hours. Stir before serving.",
            },
            {
                "@type": "HowToStep",
                "text": "Instant Pot: Cook on high pressure 15 minutes. Quick release.",
            },
        ],
    }
    html = (
        "<html><head>"
        f'<script type="application/ld+json">{json.dumps(ld_json)}</script>'
        "</head><body></body></html>"
    )
    recipe = extract_recipe(html, "https://example.test/chili")
    assert recipe is not None
    assert recipe.instructions == [
        "Brown turkey with spices.",
        "Cook on low 6 hours.",
        "Stir before serving.",
        "Cook on high pressure 15 minutes.",
        "Quick release.",
    ]
    assert recipe.instruction_groups == {1: "Slow cooker", 3: "Instant Pot"}


def test_existing_stored_markdown_is_not_changed_automatically():
    md = (
        "# Legacy Mix\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        "| Recipe ID | legacy-mix |\n\n"
        "## Ingredient List\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 2 | cup | cereal |  |\n\n"
        "## Instructions\n\n"
        "1. Toss cereal with butter.\n"
        "2. Oven: Bake at 250. Cool on towels.\n"
        "3. Microwave: Heat 4 minutes. Cool on towels.\n"
    )
    parsed = parse_markdown(md)
    assert parsed.instruction_groups == {}
    assert parsed.instructions == [
        "Toss cereal with butter.",
        "Oven: Bake at 250. Cool on towels.",
        "Microwave: Heat 4 minutes. Cool on towels.",
    ]
    assert render_markdown(parsed) == md


# ---------------------------------------------------------------------------
# Icon mapping & instruction blocks helper
# ---------------------------------------------------------------------------


def test_method_icon_name_maps_all_method_labels_and_rejects_components():
    for label in METHOD_LABELS:
        assert method_icon_name(label) is not None
    assert method_icon_name("Stove") == "Stovetop"
    assert method_icon_name("Instant Pot") == "Pressure cooker"
    assert method_icon_name("Crust") is None
    assert method_icon_name("Filling") is None
    assert method_icon_name(None) is None


def test_build_instruction_blocks_sets_choose_one_only_for_two_or_more():
    two = build_instruction_blocks(
        [
            (None, ["Mix dry."]),
            ("Oven", ["Bake."]),
            ("Microwave", ["Zap."]),
        ]
    )
    assert [b["kind"] for b in two] == ["shared", "method_groups"]
    assert two[1]["choose_one"] is True
    assert [g["icon"] for g in two[1]["groups"]] == ["Oven", "Microwave"]

    one = build_instruction_blocks([(None, ["Mix."]), ("Oven", ["Bake."])])
    assert one[1]["choose_one"] is False


# ---------------------------------------------------------------------------
# Recipe page rendering & Details split-steps action
# ---------------------------------------------------------------------------


def test_recipe_page_renders_shared_steps_and_method_groups_with_icons(tmp_path: Path):
    recipe = Recipe(
        title="Crispy Cereal Mix",
        recipe_id="crispy-cereal-mix",
        info={"Recipe ID": "crispy-cereal-mix", "Servings": "8", "Tags": "Oven, Microwave"},
        ingredients=[
            Ingredient("6", "cup", "cereal squares", None),
            Ingredient("4", "tbsp", "butter", "melted"),
        ],
        instructions=[
            "Mix cereal and pretzels in a large bowl.",
            "Pour seasoned butter over cereal and toss.",
            "Pre-heat oven to 250.",
            "Bake for 1 hour, stirring every 15 minutes.",
            "Put the mix in a microwave-safe bowl.",
            "Microwave on high for 6 minutes, stirring every 2 minutes.",
        ],
        instruction_groups={2: "Oven", 4: "Microwave"},
    )
    client, _, _ = _client(tmp_path, recipe)

    resp = client.get("/recipes/crispy-cereal-mix")
    assert resp.status_code == 200
    html = resp.text

    instr_match = re.search(
        r'<section id="instructions">(.*?)</section>', html, re.S
    )
    assert instr_match is not None
    instr_html = instr_match.group(1)

    # Shared steps appear before the Choose one hint and method-groups block.
    assert "Mix cereal and pretzels in a large bowl." in instr_html
    assert "Choose one" in instr_html
    assert instr_html.index("Mix cereal and pretzels") < instr_html.index("Choose one")
    assert instr_html.index("Choose one") < instr_html.index('class="method-groups"')

    # Each method group has its title, icon SVG, and its own <ol> starting at 1.
    assert "icon-oven" in instr_html
    assert "icon-microwave" in instr_html
    assert "<span>Oven</span>" in instr_html
    assert "<span>Microwave</span>" in instr_html
    assert instr_html.count('<div class="method-group">') == 2
    assert instr_html.count("<ol>") == 3  # 1 shared + 2 method groups

    # Method-grouped recipes do not show the Details split-steps button.
    assert "Split steps into one per sentence" not in html


def test_recipe_page_single_method_group_omits_choose_one_hint(tmp_path: Path):
    recipe = Recipe(
        title="Roast Potatoes",
        recipe_id="roast-potatoes",
        info={"Recipe ID": "roast-potatoes"},
        ingredients=[Ingredient("2", "lb", "potatoes", "cubed")],
        instructions=["Toss potatoes with oil.", "Roast at 425°F for 35 minutes."],
        instruction_groups={1: "Oven"},
    )
    client, _, _ = _client(tmp_path, recipe)

    resp = client.get("/recipes/roast-potatoes")
    assert resp.status_code == 200
    assert 'class="method-groups"' in resp.text
    assert "icon-oven" in resp.text
    assert "Choose one" not in resp.text


def test_recipe_page_stove_and_instant_pot_use_matching_icons(tmp_path: Path):
    recipe = Recipe(
        title="Campfire Beans",
        recipe_id="campfire-beans",
        info={"Recipe ID": "campfire-beans"},
        ingredients=[Ingredient("1", "lb", "dried beans", None)],
        instructions=[
            "Rinse the beans well.",
            "Simmer gently until tender.",
            "Cook on high pressure 35 minutes.",
        ],
        instruction_groups={1: "Stove", 2: "Instant Pot"},
    )
    client, _, _ = _client(tmp_path, recipe)

    resp = client.get("/recipes/campfire-beans")
    assert resp.status_code == 200
    assert "icon-stovetop" in resp.text
    assert "icon-pressure-cooker" in resp.text
    assert "<span>Stove</span>" in resp.text
    assert "<span>Instant Pot</span>" in resp.text


def test_details_split_steps_action_splits_non_method_recipe(tmp_path: Path):
    recipe = Recipe(
        title="Lemon Herb Chicken",
        recipe_id="lemon-herb-chicken",
        info={"Recipe ID": "lemon-herb-chicken"},
        ingredients=[
            Ingredient("2", "lb", "chicken thighs", None),
            Ingredient("2", "tbsp", "olive oil", None),
        ],
        instructions=[
            "Pat chicken dry. Rub with 2 tbsp. Oil and salt evenly.",
            "Sear skin-side down 6 min. Flip and roast at 400°F for 20 minutes. Rest 5 minutes before serving.",
        ],
        instruction_groups={0: "Prep", 1: "Cook"},
    )
    assert not has_method_groups(recipe.instruction_groups)
    client, db_path, csrf = _client(tmp_path, recipe)

    page = client.get("/recipes/lemon-herb-chicken")
    assert page.status_code == 200
    assert "Split steps into one per sentence" in page.text
    assert 'action="/recipes/lemon-herb-chicken/split-steps"' in page.text

    post = client.post(
        "/recipes/lemon-herb-chicken/split-steps",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert post.status_code == 303
    assert post.headers["location"] == "/recipes/lemon-herb-chicken"

    with open_store(db_path) as st:
        saved = st.get("lemon-herb-chicken")
    assert saved is not None
    assert saved.instructions == [
        "Pat chicken dry.",
        "Rub with 2 tbsp. Oil and salt evenly.",
        "Sear skin-side down 6 min. Flip and roast at 400°F for 20 minutes.",
        "Rest 5 minutes before serving.",
    ]
    # Non-method group indices were remapped accurately.
    assert saved.instruction_groups == {0: "Prep", 2: "Cook"}


def test_split_steps_action_404_for_missing_recipe(tmp_path: Path):
    client, _, csrf = _client(tmp_path)
    resp = client.post(
        "/recipes/does-not-exist/split-steps",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert resp.status_code == 404


def test_split_recipe_steps_preserves_unsplit_recipe():
    recipe = Recipe(
        title="Plain Toast",
        recipe_id="plain-toast",
        info={"Recipe ID": "plain-toast"},
        ingredients=[Ingredient("2", "slice", "bread", None)],
        instructions=["Toast the bread.", "Spread butter on top."],
    )
    assert split_recipe_steps(recipe) == recipe
