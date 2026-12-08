"""Share-export tests for the samename Version field."""

from __future__ import annotations

from recipeinator.model import Ingredient, Recipe
from recipeinator.share import (
    EXTENSION_KEY,
    export_zip,
    public_copy,
    read_zip,
    recipe_from_json,
    recipe_to_json,
)


def _recipe(recipe_id, title, *, version="", shared_by=""):
    info = {"Recipe ID": recipe_id, "Category": "Dinner"}
    if version:
        info["Version"] = version
    if shared_by:
        info["Shared by"] = shared_by
    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info=info,
        ingredients=[
            Ingredient(amount="1", unit="cup", name="flour", preparation=None)
        ],
        instructions=["Mix."],
    )


def test_private_share_export_carries_version_and_import_reads_it_back():
    recipe = _recipe(
        "pancakes-one", "Pancakes", version="Zorina", shared_by="Zorina"
    )
    doc = recipe_to_json(recipe)
    assert doc[EXTENSION_KEY]["info"]["Version"] == "Zorina"
    assert recipe_from_json(doc).info["Version"] == "Zorina"

    bundle = read_zip(export_zip([recipe], public=False, today="2026-01-02"))
    assert len(bundle.items) == 1
    assert bundle.items[0].problem is None
    assert bundle.items[0].markdown is not None
    assert "| Version | Zorina |" in bundle.items[0].markdown


def test_public_copy_drops_version_equal_to_shared_by_case_insensitive():
    recipe = _recipe(
        "pancakes-one", "Pancakes", version="zorina", shared_by="Zorina"
    )
    assert "Version" not in public_copy(recipe).info


def test_public_copy_drops_version_containing_private_name():
    recipe = _recipe(
        "pancakes-one",
        "Pancakes",
        version="Zorina table",
        shared_by="Zorina",
    )
    assert "Version" not in public_copy(recipe).info
    recipe_possessive = _recipe(
        "pancakes-one",
        "Pancakes",
        version="Zorina's table",
        shared_by="Zorina",
    )
    assert "Version" not in public_copy(recipe_possessive).info


def test_public_copy_drops_version_matching_supplied_private_name():
    recipe = _recipe("pancakes-one", "Pancakes", version="Zorina")
    assert "Version" not in public_copy(recipe, ["Zorina"]).info


def test_public_copy_keeps_unrelated_version():
    recipe = _recipe(
        "pancakes-one", "Pancakes", version="Kitchen", shared_by="Zorina"
    )
    assert public_copy(recipe).info["Version"] == "Kitchen"


def test_public_export_drops_version_from_another_recipe_in_batch():
    keeper = _recipe(
        "dish-one", "Dish One", version="Kitchen", shared_by="Zorina"
    )
    leaker = _recipe(
        "dish-two", "Dish Two", version="Zorina", shared_by="Pernilla"
    )
    bundle = read_zip(
        export_zip([keeper, leaker], public=True, today="2026-01-02")
    )
    by_id = {item.recipe_id: item.markdown or "" for item in bundle.items}
    assert "| Version | Kitchen |" in by_id["dish-one"]
    assert "Version" not in by_id["dish-two"]
