"""Tests for recipeinator.prompts."""

from __future__ import annotations

from fractions import Fraction
import subprocess
import sys

import pytest

import recipeinator.prompts as prompts_mod
from recipeinator.model import Ingredient, Recipe
from recipeinator.prompts import (
    HONORIFICS,
    METHODS,
    NAME_PLACEHOLDER,
    PROMPT_INFO_FIELDS,
    altitude_prompt,
    conversion_prompt,
    recipe_for_prompt,
    smart_scale_prompt,
)


def _sample_recipe() -> Recipe:
    return Recipe(
        title="Aunt Bea Kowalczyk's Skillet Chops",
        recipe_id="aunt-bea-kowalczyks-skillet-chops",
        info={
            "Recipe ID": "aunt-bea-kowalczyks-skillet-chops",
            "Source type": "Family",
            "Source": "Handwritten binder",
            "Creator": "Aunt Bea Kowalczyk",
            "Family": "Kowalczyk",
            "Friend of": "Hollis",
            "Shared by": "Tessa Vance",
            "Servings": "4",
            "Prep time": "15 minutes",
            "Cook time": "40 minutes",
            "Total time": "55 minutes",
            "Category": "Dinner",
            "Cuisine": "Bea's Kitchen",
            "Difficulty": "Easy",
            "Status": "Regular rotation",
            "Tags": "comfort, family",
            "Cookbooks": "Winter Suppers",
            "Captured": "2026-10-01",
            "Import review": "Needs review",
        },
        story="Aunt Bea made this every November after the harvest.",
        picture="images/chops.jpg",
        ingredients=[
            Ingredient("4", "whole", "pork chops", "1-inch thick"),
            Ingredient("1", "tsp", "annatto powder", None),
            Ingredient("a pinch", None, "Bea's spice blend", None),
        ],
        ingredient_groups={0: "Kowalczyk Dry Rub"},
        instructions=[
            "Pat chops dry using Bea's trick of chilling uncovered.",
            "Sear chops in a skillet with Tessa Vance's favorite pan.",
        ],
        instruction_groups={0: "Aunt Bea's Method"},
        notes="Private kitchen note about Hollis.",
        source_note="From the Kowalczyk binder.",
    )


def test_prompts_imports_without_web_stack() -> None:
    code = """
import sys
for mod in ("fastapi", "starlette", "uvicorn", "jinja2"):
    sys.modules[mod] = None
import recipeinator.prompts
print("ok")
"""
    res = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "ok"


def test_constants() -> None:
    assert set(METHODS) == {
        "slow-cooker",
        "instant-pot",
        "smoker",
        "grill",
        "sous-vide",
        "air-fryer",
    }
    assert PROMPT_INFO_FIELDS == (
        "Servings",
        "Prep time",
        "Cook time",
        "Total time",
        "Category",
        "Cuisine",
        "Difficulty",
    )
    assert NAME_PLACEHOLDER == "[name]"
    for word in ("aunt", "grandma", "mom", "dad", "chef", "kitchen", "family"):
        assert word in HONORIFICS


def test_recipe_for_prompt_allowlist_and_redaction() -> None:
    rec = _sample_recipe()
    md, redactions = recipe_for_prompt(rec, private_names=["Ann", "Grandma"])

    # Recipe ID replaced with 'original'
    assert "| Recipe ID | original |" in md
    assert "aunt-bea-kowalczyks-skillet-chops" not in md

    # Disallowed fields and sections omitted
    for forbidden in (
        "Handwritten binder",
        "Regular rotation",
        "comfort, family",
        "Winter Suppers",
        "2026-10-01",
        "Needs review",
        "every November",
        "images/chops.jpg",
        "Private kitchen note",
        "Source note",
    ):
        assert forbidden not in md

    # Allowed fields kept
    assert "| Servings | 4 |" in md
    assert "| Prep time | 15 minutes |" in md
    assert "| Category | Dinner |" in md

    # Names redacted, longest first, whole-word only, honorifics preserved
    assert "Kowalczyk" not in md
    assert "Bea" not in md
    assert "Tessa" not in md
    assert "Vance" not in md
    assert "Hollis" not in md
    assert "[name]'s Skillet Chops" in md
    assert "### [name] Dry Rub" in md
    assert "### Aunt [name]'s Method" in md
    assert "[name]'s trick" in md
    assert "[name]'s favorite pan" in md
    assert "[name]'s Kitchen" in md
    # 'Ann' must not touch 'annatto'
    assert "annatto powder" in md
    assert redactions == 7


def test_conversion_prompt_methods_recommend_and_sous_vide() -> None:
    rec = _sample_recipe()

    with pytest.raises(ValueError):
        conversion_prompt(rec, "microwave")

    # Without recommend: 'Recommendation' does not appear anywhere
    p_ip = conversion_prompt(rec, "instant-pot", recommend=False)
    assert p_ip.kind == "convert"
    assert "Instant Pot" in p_ip.text
    assert "recommendation" not in p_ip.text.lower()
    assert "minimum liquid" in p_ip.text.lower()
    assert "natural release" in p_ip.text.lower()
    assert "```markdown" in p_ip.text
    assert "Changes from the original:" in p_ip.text
    assert "Kowalczyk" not in p_ip.text
    assert p_ip.redactions == 7

    # With recommend=True
    p_rec = conversion_prompt(rec, "air-fryer", recommend=True)
    assert "Air fryer" in p_rec.text
    assert "Recommendation" in p_rec.text
    assert "basket batches" in p_rec.text.lower()

    # Sous vide requires thickness
    with pytest.raises(ValueError):
        conversion_prompt(rec, "sous-vide")
    with pytest.raises(ValueError):
        conversion_prompt(rec, "sous-vide", thickness="   ")

    p_sv = conversion_prompt(rec, "sous-vide", thickness="1.5")
    assert "Sous vide" in p_sv.text
    assert "1.5 inches" in p_sv.text
    assert "USDA" in p_sv.text
    assert "pasteurization" in p_sv.text.lower()


def test_smart_scale_prompt_with_and_without_unscalable() -> None:
    rec = _sample_recipe()
    p = smart_scale_prompt(rec, Fraction(2))
    assert p.kind == "smart-scale"
    assert "×2" in p.text
    assert "| Servings | 8 |" in p.text
    assert "| 8 | whole | pork chops |" in p.text
    assert "The app could not scale these amounts: [name]'s spice blend." in p.text
    assert "Bea" not in p.text
    assert "recommendation" not in p.text.lower()

    # Without unscalable amounts, the unscalable line is omitted
    clean_rec = Recipe(
        title="Simple Broth",
        recipe_id="simple-broth",
        info={"Recipe ID": "simple-broth", "Servings": "4"},
        ingredients=[Ingredient("2", "cups", "water", None)],
        instructions=["Boil water."],
    )
    p2 = smart_scale_prompt(clean_rec, Fraction(3, 2))
    assert "×1 ½" in p2.text
    assert "The app could not scale these amounts:" not in p2.text


def test_altitude_prompt_validation_and_phrases() -> None:
    rec = _sample_recipe()
    p = altitude_prompt(rec, 5280)
    assert p.kind == "altitude"
    assert "5,280 feet" in p.text
    assert "starting point" in p.text.lower()
    assert "check doneness" in p.text.lower()
    assert "5%" in p.text
    assert "Kowalczyk" not in p.text
    assert "recommendation" not in p.text.lower()

    for bad in (-1, 15001, True, False, 5280.5):
        with pytest.raises(ValueError):
            altitude_prompt(rec, bad)  # type: ignore[arg-type]


def test_tidy_import_prompt_redacts_names_and_forbids_recipe_changes() -> None:
    raw = """\
Juniper Vale's Berry Fold

Ingredients
2 cups moonberries
1 teaspoon cedar spice

Mix the moonberries and cedar spice.
"""

    assert hasattr(prompts_mod, "tidy_import_prompt")
    prompt = prompts_mod.tidy_import_prompt(raw, private_names=["Juniper Vale"])

    assert prompt.kind == "tidy-import"
    assert prompt.redactions == 1
    assert "Juniper Vale" not in prompt.text
    assert "[name]'s Berry Fold" in prompt.text
    assert "Do not add, remove, substitute, or change any ingredient" in prompt.text
    assert "Keep every amount exactly as written" in prompt.text
    assert "# Title" in prompt.text
    assert "Recipe ID" in prompt.text
