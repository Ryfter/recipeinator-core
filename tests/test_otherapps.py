import gzip
import io
import json
import zipfile

import pytest

from recipeinator.model import Ingredient, Recipe
from recipeinator.otherapps import paprika_to_text, to_cooklang


def _gzipped_json(value):
    return gzip.compress(json.dumps(value).encode("utf-8"))


def _zip_bytes(entries):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return output.getvalue()


def test_paprika_to_text_builds_plain_text_recipes():
    first = _gzipped_json(
        {
            "name": "Invented Pancakes",
            "ingredients": "2 cups flour\n3 eggs\n1 pinch salt",
            "directions": "Mix the flour and eggs.\nFry each pancake for 2 minutes.",
            "notes": "Serve warm.",
            "servings": "4",
            "source": "Invented Test Kitchen",
        }
    )
    second = _gzipped_json(
        {
            "name": "Invented Toast",
            "ingredients": "1 slice bread",
            "directions": "Toast for 3 minutes.",
        }
    )
    result = paprika_to_text(
        _zip_bytes([("pancakes.paprikarecipe", first), ("toast.paprikarecipe", second)])
    )

    assert [title for title, _ in result] == ["Invented Pancakes", "Invented Toast"]
    lines = result[0][1].splitlines()
    assert lines[0] == "Invented Pancakes"
    assert lines[lines.index("Ingredients") + 1 : lines.index("Instructions") - 1] == [
        "2 cups flour",
        "3 eggs",
        "1 pinch salt",
    ]
    assert lines[lines.index("Instructions") + 1 : lines.index("Notes") - 1] == [
        "Mix the flour and eggs.",
        "Fry each pancake for 2 minutes.",
    ]
    assert lines[lines.index("Notes") + 1 :] == [
        "Serve warm.",
        "Servings: 4",
        "Source: Invented Test Kitchen",
    ]
    assert "Notes" not in result[1][1].splitlines()


def test_paprika_to_text_skips_unreadable_entries():
    good = _gzipped_json(
        {"name": "Good Soup", "ingredients": "1 onion", "directions": "Cook for 9 minutes."}
    )
    data = _zip_bytes(
        [
            ("broken.paprikarecipe", b"not gzipped"),
            ("list.paprikarecipe", gzip.compress(b"[]")),
            ("missing-title.paprikarecipe", _gzipped_json({"ingredients": "1 egg"})),
            ("good.paprikarecipe", good),
        ]
    )

    result = paprika_to_text(data)

    assert [title for title, _ in result] == ["Good Soup"]
    assert "Cook for 9 minutes." in result[0][1].splitlines()


@pytest.mark.parametrize("data", [b"", b"not a zip file"])
def test_paprika_to_text_rejects_non_zips(data):
    with pytest.raises(ValueError):
        paprika_to_text(data)


def test_paprika_to_text_rejects_zip_without_recipes():
    with pytest.raises(ValueError):
        paprika_to_text(_zip_bytes([]))
    with pytest.raises(ValueError):
        paprika_to_text(_zip_bytes([("bad.paprikarecipe", b"still bad")]))


def test_paprika_to_text_skips_entries_over_two_megabytes():
    big = _gzipped_json(
        {
            "name": "Huge Soup",
            "ingredients": "1 onion",
            "directions": "Cook.",
            "notes": "x" * (2 * 1024 * 1024 + 1),
        }
    )
    good = _gzipped_json(
        {"name": "Small Soup", "ingredients": "1 carrot", "directions": "Cook for 5 minutes."}
    )

    result = paprika_to_text(
        _zip_bytes([("huge.paprikarecipe", big), ("small.paprikarecipe", good)])
    )

    assert [title for title, _ in result] == ["Small Soup"]


def test_paprika_to_text_limits_entries_to_2000():
    entries = [
        (
            f"recipe-{index}.paprikarecipe",
            _gzipped_json(
                {"name": f"Recipe {index}", "ingredients": "", "directions": "Serve."}
            ),
        )
        for index in range(2001)
    ]

    result = paprika_to_text(_zip_bytes(entries))

    assert len(result) == 2000
    assert result[-1][0] == "Recipe 1999"


def test_to_cooklang_formats_front_matter_ingredients_and_steps():
    recipe = Recipe(
        title="Invented Pancakes",
        recipe_id="invented-pancakes",
        info={"Servings": "4", "Source": "Invented Test Kitchen"},
        ingredients=[
            Ingredient(amount="2", unit="c%up", name="flour @ #~{}%", preparation=None),
            Ingredient(amount="3", unit=None, name="eggs", preparation="beaten"),
            Ingredient(amount=None, unit=None, name="salt", preparation=None),
            Ingredient(amount=None, unit="pinch", name="sugar", preparation=None),
        ],
        instructions=["Mix @home #carefully.", "Fry ~gently {now} 100%."],
    )

    result = to_cooklang(recipe)
    lines = result.splitlines()

    assert lines[:3] == [
        ">> title: Invented Pancakes",
        ">> servings: 4",
        ">> source: Invented Test Kitchen",
    ]
    assert lines[4:8] == ["@flour{2%cup}", "@eggs{3}", "@salt{}", "@sugar{%pinch}"]
    assert "Mix home carefully.\n\nFry gently now 100." in result
    assert result.endswith("\n")


def test_to_cooklang_uses_source_note_and_omits_absent_fields():
    recipe = Recipe(
        title="Invented Toast",
        recipe_id="invented-toast",
        info={},
        source_note="Invented notebook",
        instructions=["Toast the bread."],
    )

    lines = to_cooklang(recipe).splitlines()

    assert lines[:2] == [">> title: Invented Toast", ">> source: Invented notebook"]
    assert not any("servings" in line for line in lines)
