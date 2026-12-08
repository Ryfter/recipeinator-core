"""Tests for recipeinator.variants."""

from __future__ import annotations

from fractions import Fraction
import subprocess
import sys

import pytest

from recipeinator.format import parse_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.variants import (
    IngredientChange,
    build_variant,
    extract_recipe_markdown,
    ingredient_diff,
    variant_label,
)


def _original_recipe() -> Recipe:
    return Recipe(
        title="Maple Oat Bars",
        recipe_id="maple-oat-bars",
        info={
            "Recipe ID": "maple-oat-bars",
            "Source type": "Family",
            "Family": "Kowalczyk",
            "Shared by": "Tessa Vance",
            "Servings": "16",
            "Prep time": "15 minutes",
            "Cook time": "35 minutes",
            "Total time": "50 minutes",
            "Category": "Dessert",
            "Cuisine": "American",
            "Difficulty": "Easy",
            "Status": "Regular rotation",
            "Tags": "bars, autumn",
            "Cookbooks": "Holiday Bakes",
            "Captured": "2026-09-12",
            "Import review": "Checked",
        },
        story="Baked for a chilly weekend.",
        picture="images/bars.png",
        ingredients=[
            Ingredient("2", "cups", "rolled oats", "old-fashioned"),
            Ingredient("1/2", "cup", "maple syrup", None),
            Ingredient("1/4", "tsp", "sea salt", "fine"),
            Ingredient("1/4", "tsp", "sea salt", "flaky for topping"),
        ],
        instructions=["Bake at 350 F for 35 minutes."],
        notes="Store airtight.",
        source_note="Original binder.",
    )


_VALID_PASTED_BODY = """\
# Maple Oat Bars (Instant Pot)

## Recipe Info

| Field | Value |
|---|---|
| Recipe ID | variant |
| Servings | 12 |
| Cook time | 18 minutes |
| Shared by | Spoofed Name |
| Tags | spoofed |

## Ingredient List

| Amount | Unit | Ingredient | Preparation |
|---:|---|---|---|
| 2 | cups | rolled oats | quick-cooking |
| 3/4 | cup | maple syrup |  |
| 1/4 | tsp | sea salt | fine |
| 1 | cup | water | for pressure pot |

## Instructions

1. Add water to the Instant Pot and steam the pan on high pressure for 18 minutes.

## Notes

Changes from the original: increased maple syrup and added water for steam.
"""


def test_variants_imports_without_web_stack() -> None:
    code = """
import sys
for mod in ("fastapi", "starlette", "uvicorn", "jinja2"):
    sys.modules[mod] = None
import recipeinator.variants
print("ok")
"""
    res = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "ok"


def test_extract_recipe_markdown() -> None:
    fenced = (
        "Recommendation: Baking is nice, too.\r\n\r\n"
        "```text\nNot a recipe\n```\r\n\r\n"
        "```markdown\r\n\r\n"
        + _VALID_PASTED_BODY.replace("\n", "\r\n")
        + "```\r\n\r\nHope you enjoy!"
    )
    extracted = extract_recipe_markdown(fenced)
    assert extracted.startswith("# Maple Oat Bars (Instant Pot)\n")
    assert extracted.endswith("\n")
    assert not extracted.endswith("\n\n")
    assert "Recommendation" not in extracted
    assert "Hope you enjoy" not in extracted

    # Fence without language word
    plain_fence = "```\n# Bare Fence\n\nBody\n```\n"
    assert extract_recipe_markdown(plain_fence) == "# Bare Fence\n\nBody\n"

    # Unfenced fallback
    raw = "Here you go:\n\n# Raw Recipe\n\n## Recipe Info\n"
    assert extract_recipe_markdown(raw) == "# Raw Recipe\n\n## Recipe Info\n"

    # No heading
    assert extract_recipe_markdown("Just some chat without headings.") == ""


def test_variant_label() -> None:
    assert variant_label("convert", method="instant-pot") == "Instant Pot"
    assert variant_label("smart-scale", factor=Fraction(3, 2)) == "Scaled ×1 ½"
    assert variant_label("altitude", elevation_ft=5280) == "Altitude 5,280 ft"

    with pytest.raises(ValueError):
        variant_label("convert", method="oven")
    with pytest.raises(ValueError):
        variant_label("smart-scale", factor=Fraction(0))
    with pytest.raises(ValueError):
        variant_label("altitude", elevation_ft=20000)
    with pytest.raises(ValueError):
        variant_label("other")


def test_build_variant_fields_and_errors() -> None:
    orig = _original_recipe()
    pasted = f"```markdown\n{_VALID_PASTED_BODY}```\n"

    canonical, problems = build_variant(
        orig,
        pasted,
        title="Maple Oat Bars — Instant Pot",
        label="Instant Pot",
        new_id="maple-oat-bars-instant-pot",
    )
    assert problems == []
    assert canonical is not None

    parsed = parse_markdown(canonical)
    assert parsed.title == "Maple Oat Bars — Instant Pot"
    assert parsed.recipe_id == "maple-oat-bars-instant-pot"
    # Inherited from original (NOT overwritten by pasted spoofed fields)
    assert parsed.info["Shared by"] == "Tessa Vance"
    assert parsed.info["Family"] == "Kowalczyk"
    assert parsed.info["Category"] == "Dessert"
    assert parsed.info["Tags"] == "bars, autumn"
    assert parsed.info["Cookbooks"] == "Holiday Bakes"
    assert "Captured" not in parsed.info
    # Cooking fields ONLY from pasted (Prep time omitted because pasted left it out!)
    assert parsed.info["Servings"] == "12"
    assert parsed.info["Cook time"] == "18 minutes"
    assert "Prep time" not in parsed.info
    assert "Total time" not in parsed.info
    assert "Difficulty" not in parsed.info
    # Variant metadata forced
    assert parsed.info["Status"] == "Untested"
    assert parsed.info["Import review"] == "Needs review"
    assert parsed.info["Variant of"] == "maple-oat-bars"
    assert parsed.info["Variant"] == "Instant Pot"
    # Story and picture stripped; notes and source note present
    assert parsed.story is None
    assert parsed.picture is None
    assert parsed.notes is not None and "Changes from the original:" in parsed.notes
    assert parsed.source_note is not None
    assert "Maple Oat Bars" in parsed.source_note

    # Bad title -> BAD_TITLE
    for bad_title in ("", "   ", "Line 1\nLine 2", "# Heading"):
        res_md, probs = build_variant(
            orig,
            pasted,
            title=bad_title,
            label="Instant Pot",
            new_id="maple-oat-bars-instant-pot",
        )
        assert res_md is None
        assert [p.code for p in probs] == ["BAD_TITLE"]

    # Bad pasted markdown -> validate_markdown problems
    res_md, probs = build_variant(
        orig,
        "no markdown here",
        title="Ok Title",
        label="Instant Pot",
        new_id="maple-oat-bars-instant-pot",
    )
    assert res_md is None
    assert probs and probs[0].code == "MISSING_TITLE"

    # Bad new_id -> ValueError
    with pytest.raises(ValueError):
        build_variant(
            orig,
            pasted,
            title="Ok Title",
            label="Instant Pot",
            new_id="BAD ID!",
        )


def test_ingredient_diff_duplicates_and_prep_ignored() -> None:
    orig = _original_recipe()
    pasted_recipe = parse_markdown(_VALID_PASTED_BODY)

    changes = ingredient_diff(orig, pasted_recipe)
    assert changes == [
        # rolled oats: same amount/unit, different prep -> ignored
        # maple syrup: 1/2 cup -> 3/4 cup
        IngredientChange("changed", "maple syrup", "1/2 cup", "3/4 cup"),
        # first sea salt matched; second sea salt unmatched -> removed
        IngredientChange("removed", "sea salt", "1/4 tsp", None),
        # water added
        IngredientChange("added", "water", None, "1 cup"),
    ]

    # Identical ingredients (modulo case and prep) -> empty diff
    same_variant = Recipe(
        title="Copy",
        recipe_id="copy",
        ingredients=[
            Ingredient("2", "cups", "Rolled Oats", "toasted"),
            Ingredient("1/2", "cup", "Maple Syrup", "warm"),
            Ingredient("1/4", "tsp", "Sea Salt", None),
            Ingredient("1/4", "tsp", "sea salt", "coarse"),
        ],
    )
    assert ingredient_diff(orig, same_variant) == []
