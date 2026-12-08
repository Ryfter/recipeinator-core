from pathlib import Path

from recipeinator.format import render_markdown
from recipeinator.loader import load_folder
from recipeinator.model import Ingredient, Recipe
from recipeinator.share import ImportBundle, ImportItem, apply_import
from recipeinator.store import open_store


def _recipe(
    recipe_id,
    title,
    *,
    ingredient="tomato",
    instruction="Simmer gently.",
    version=None,
):
    info = {"Recipe ID": recipe_id}
    if version is not None:
        info["Version"] = version
    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info=info,
        ingredients=[
            Ingredient(
                amount=None,
                unit=None,
                name=ingredient,
                preparation=None,
            )
        ],
        instructions=[instruction],
        story=None,
        picture=None,
        notes=None,
        source_note=None,
        ingredient_groups={},
        instruction_groups={},
    )


def _add(store, recipe):
    problems = store.add_markdown(render_markdown(recipe))
    assert not problems, problems


def _bundle(*recipes):
    return ImportBundle(
        public=False,
        items=tuple(
            ImportItem(
                entry=f"recipes/{recipe.recipe_id}.json",
                recipe_id=recipe.recipe_id,
                title=recipe.title,
                markdown=render_markdown(recipe),
                problem=None,
            )
            for recipe in recipes
        ),
        ignored=(),
    )


def _ingredient_names(recipe):
    return [ingredient.name for ingredient in recipe.ingredients]


def _write(folder, filename, recipe):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename
    path.write_text(render_markdown(recipe), encoding="utf-8")
    return path


def test_share_import_same_title_different_id_adds_and_needs_version(tmp_path):
    existing = _recipe("tomato-soup", "Tomato Soup", ingredient="tomato")
    incoming = _recipe(
        "tomato-soup-home",
        "Tomato Soup",
        ingredient="cherry tomato",
        instruction="Roast first.",
    )

    with open_store(tmp_path / "recipes.db") as store:
        _add(store, existing)
        result = apply_import(store, _bundle(incoming))

        assert result.added == ["tomato-soup-home"]
        assert result.needs_version == ["tomato-soup-home"]
        assert result.needs_a_version == ["tomato-soup-home"]
        assert _ingredient_names(store.get("tomato-soup")) == ["tomato"]
        assert _ingredient_names(store.get("tomato-soup-home")) == [
            "cherry tomato"
        ]


def test_share_import_keep_both_same_title_needs_version(tmp_path):
    existing = _recipe("tomato-soup", "Tomato Soup", ingredient="tomato")
    incoming = _recipe(
        "tomato-soup",
        "Tomato Soup",
        ingredient="smoked tomato",
        instruction="Smoke gently.",
    )

    with open_store(tmp_path / "recipes.db") as store:
        _add(store, existing)
        result = apply_import(
            store, _bundle(incoming), {"tomato-soup": "keep"}
        )

        assert result.kept_both == [("tomato-soup", "tomato-soup-2")]
        assert result.needs_version == ["tomato-soup-2"]
        assert _ingredient_names(store.get("tomato-soup")) == ["tomato"]
        assert _ingredient_names(store.get("tomato-soup-2")) == [
            "smoked tomato"
        ]


def test_share_import_same_title_within_bundle_second_needs_version(tmp_path):
    first = _recipe("garden-soup-a", "Garden Soup", ingredient="carrot")
    second = _recipe(
        "garden-soup-b",
        "Garden Soup",
        ingredient="leek",
        instruction="Simmer longer.",
    )

    with open_store(tmp_path / "recipes.db") as store:
        result = apply_import(store, _bundle(first, second))

        assert result.added == ["garden-soup-a", "garden-soup-b"]
        assert result.needs_version == ["garden-soup-b"]
        assert _ingredient_names(store.get("garden-soup-a")) == ["carrot"]
        assert _ingredient_names(store.get("garden-soup-b")) == ["leek"]


def test_share_import_same_title_different_version_does_not_need_version(
    tmp_path,
):
    existing = _recipe("tomato-soup", "Tomato Soup")
    incoming = _recipe(
        "tomato-soup-home",
        "Tomato Soup",
        ingredient="cherry tomato",
        version="Home version",
    )

    with open_store(tmp_path / "recipes.db") as store:
        _add(store, existing)
        result = apply_import(store, _bundle(incoming))

        assert result.added == ["tomato-soup-home"]
        assert result.needs_version == []


def test_share_import_replace_with_different_title_still_replaces(tmp_path):
    existing = _recipe("tomato-soup", "Tomato Soup", ingredient="tomato")
    incoming = _recipe(
        "tomato-soup",
        "Tomato Stew",
        ingredient="carrot",
        instruction="Stew slowly.",
    )

    with open_store(tmp_path / "recipes.db") as store:
        _add(store, existing)
        result = apply_import(
            store, _bundle(incoming), {"tomato-soup": "replace"}
        )

        assert result.replaced == ["tomato-soup"]
        assert result.needs_version == []
        assert store.get("tomato-soup").title == "Tomato Stew"
        assert _ingredient_names(store.get("tomato-soup")) == ["carrot"]


def test_loader_same_title_different_id_added_and_needs_version(tmp_path):
    existing = _recipe("tomato-soup", "Tomato Soup", ingredient="tomato")
    incoming = _recipe(
        "tomato-soup-home",
        "Tomato Soup",
        ingredient="cherry tomato",
        instruction="Roast first.",
    )
    folder = tmp_path / "converter"
    _write(folder, "home.md", incoming)

    with open_store(tmp_path / "recipes.db") as store:
        _add(store, existing)
        report = load_folder(store, folder)

        assert len(report.items) == 1
        item = report.items[0]
        assert item.recipe_id == "tomato-soup-home"
        assert item.outcome == "added"
        assert "needs a Version" in item.detail
        assert "/same-name" in item.detail
        assert report.needs_version == [item]
        assert _ingredient_names(store.get("tomato-soup")) == ["tomato"]
        assert _ingredient_names(store.get("tomato-soup-home")) == [
            "cherry tomato"
        ]


def test_loader_same_title_within_folder_second_needs_version(tmp_path):
    first = _recipe("garden-soup-a", "Garden Soup", ingredient="carrot")
    second = _recipe(
        "garden-soup-b",
        "Garden Soup",
        ingredient="leek",
        instruction="Simmer longer.",
    )
    folder = tmp_path / "converter"
    _write(folder, "a.md", first)
    _write(folder, "b.md", second)

    with open_store(tmp_path / "recipes.db") as store:
        report = load_folder(store, folder)

        assert [item.outcome for item in report.items] == ["added", "added"]
        assert report.items[0].detail == ""
        assert "needs a Version" in report.items[1].detail
        assert [item.recipe_id for item in report.needs_version] == [
            "garden-soup-b"
        ]


def test_loader_same_title_different_version_does_not_need_version(tmp_path):
    existing = _recipe("tomato-soup", "Tomato Soup")
    incoming = _recipe(
        "tomato-soup-home",
        "Tomato Soup",
        ingredient="cherry tomato",
        version="Home version",
    )
    folder = tmp_path / "converter"
    _write(folder, "home.md", incoming)

    with open_store(tmp_path / "recipes.db") as store:
        _add(store, existing)
        report = load_folder(store, folder)

        assert report.items[0].outcome == "added"
        assert report.items[0].detail == ""
        assert report.needs_version == []


def test_loader_reloading_same_file_is_unchanged_not_needs_version(tmp_path):
    recipe = _recipe("tomato-soup", "Tomato Soup")
    folder = tmp_path / "converter"
    _write(folder, "soup.md", recipe)

    with open_store(tmp_path / "recipes.db") as store:
        first = load_folder(store, folder)
        second = load_folder(store, folder)

        assert first.items[0].outcome == "added"
        assert second.items[0].outcome == "unchanged"
        assert second.needs_version == []
        assert len(store.list_recipes()) == 1


def test_import_result_template_links_needs_version_to_same_name():
    template = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "recipeinator"
        / "web"
        / "templates"
        / "import_result.html"
    )
    text = template.read_text(encoding="utf-8")

    assert "needs a Version" in text
    assert "needs_version" in text
    assert 'href="/same-name"' in text
