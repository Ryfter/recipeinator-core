from __future__ import annotations

import inspect

import pytest
from fastapi.testclient import TestClient

from recipeinator.model import Ingredient, Recipe
from recipeinator.pantry import DEFAULT_STAPLES, PantryMatch, parse_have, rank_recipes
from recipeinator.store import open_store
from recipeinator.web import create_app


def _recipe(
    recipe_id: str,
    title: str,
    ingredient_names: list[str],
    info: dict[str, str] | None = None,
) -> Recipe:
    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info=dict(info or {}),
        ingredients=[
            Ingredient(amount=None, unit=None, name=name, preparation=None)
            for name in ingredient_names
        ],
        instructions=["Mix and cook."],
    )


def _create_app(db_path):
    try:
        parameters = inspect.signature(create_app).parameters
    except (TypeError, ValueError):
        parameters = {}
    if "db_path" in parameters:
        return create_app(db_path=db_path)
    for name in ("database_path", "db", "path", "database"):
        if name in parameters:
            return create_app(**{name: db_path})
    try:
        return create_app(db_path)
    except TypeError:
        return create_app()


def _make_client(tmp_path, recipes: list[Recipe] | None = None, monkeypatch=None):
    db_path = tmp_path / "pantry-test.db"
    app = _create_app(db_path)
    recipe_list = list(recipes or [])
    if monkeypatch is not None:
        from recipeinator.web import pantry_routes

        monkeypatch.setattr(
            pantry_routes,
            "_load_recipes",
            lambda _db_path: list(recipe_list),
        )
    return TestClient(app)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("chicken, cheese", ["chicken", "cheese"]),
        ("Chicken; CHEESE\nmilk", ["chicken", "cheese", "milk"]),
        ("", []),
        (" , ; \n ", []),
        ("chicken,chicken, Chicken", ["chicken"]),
        ("  black pepper ,salt\nwater ", ["black pepper", "salt", "water"]),
        ("milk\n\ncheese;milk, eggs", ["milk", "cheese", "eggs"]),
        ("Chicken Breast, chicken breast", ["chicken breast"]),
        ("one\r\ntwo\rthree", ["one", "two", "three"]),
        ("tomatoes, tomato", ["tomatoes", "tomato"]),
    ],
)
def test_parse_have(text, expected):
    assert parse_have(text) == expected


@pytest.mark.parametrize(
    "have_word,ingredient_name",
    [
        ("chicken", "chicken breast"),
        ("chicken breast", "chicken"),
        ("cheddar cheese", "cheese"),
        ("cheese", "cheddar cheese"),
        ("black beans", "beans"),
        ("beans", "black beans"),
    ],
)
def test_rank_recipes_subset_both_ways(have_word, ingredient_name):
    recipe = _recipe("r1", "Test Recipe", [ingredient_name])
    matches = rank_recipes([have_word], [recipe])
    assert matches == [
        PantryMatch(
            recipe_id="r1",
            title="Test Recipe",
            have=1,
            total=1,
            missing=(),
        )
    ]


@pytest.mark.parametrize(
    "have_word,ingredient_name",
    [
        ("tomatoes", "tomato"),
        ("tomato", "tomatoes"),
        ("eggs", "egg"),
        ("egg", "eggs"),
        ("onions", "onion"),
        ("blueberries", "blueberry"),
        ("blueberry", "blueberries"),
        ("peaches", "peach"),
        ("cherries", "cherry"),
    ],
)
def test_rank_recipes_plural_folding(have_word, ingredient_name):
    recipe = _recipe("r1", "Test Recipe", [ingredient_name])
    matches = rank_recipes([have_word], [recipe])
    assert len(matches) == 1
    assert matches[0].have == 1
    assert matches[0].total == 1
    assert matches[0].missing == ()


@pytest.mark.parametrize(
    "have_entry,ingredient_name",
    [
        ("chopped onion", "fresh onion"),
        ("fresh basil", "basil"),
        ("large eggs", "egg"),
        ("ground beef", "beef"),
        ("beef", "ground beef"),
        ("fresh chopped tomatoes", "tomato"),
        ("diced chicken", "chicken"),
        ("small onion", "chopped onion"),
        ("chicken", "fresh chicken"),
    ],
)
def test_rank_recipes_drops_descriptor_words(have_entry, ingredient_name):
    recipe = _recipe("r1", "Test Recipe", [ingredient_name])
    matches = rank_recipes([have_entry], [recipe])
    assert len(matches) == 1
    assert matches[0].have == 1


@pytest.mark.parametrize(
    "have_entry,ingredient_name",
    [
        ("chicken breast", "chicken broth"),
        ("cheddar cheese", "mozzarella cheese"),
        ("chicken", "beef"),
        ("peanut", "jelly"),
    ],
)
def test_rank_recipes_not_covered(have_entry, ingredient_name):
    recipe = _recipe("r1", "Test Recipe", [ingredient_name])
    assert rank_recipes([have_entry], [recipe]) == []


def test_default_staples_contents():
    assert DEFAULT_STAPLES == frozenset(
        {"salt", "pepper", "black pepper", "water", "ice", "cooking spray"}
    )


def test_rank_recipes_excludes_staples_from_total_and_missing():
    recipe = _recipe(
        "r1",
        "Staple Soup",
        [
            "chicken",
            "Salt",
            "BLACK PEPPER",
            "water",
            "ice",
            "cooking spray",
            "pepper",
            "ground black pepper",
        ],
    )
    matches = rank_recipes(["chicken"], [recipe])
    assert matches == [
        PantryMatch(
            recipe_id="r1",
            title="Staple Soup",
            have=1,
            total=1,
            missing=(),
        )
    ]


def test_rank_recipes_custom_staples():
    recipe = _recipe("r1", "Test Recipe", ["chicken", "salt"])
    matches = rank_recipes(
        ["salt"], [recipe], staples=frozenset({"chicken"})
    )
    assert len(matches) == 1
    assert matches[0].total == 1
    assert matches[0].have == 1
    assert matches[0].missing == ()


def test_rank_recipes_missing_in_recipe_order_as_written():
    recipe = _recipe(
        "r1", "Test Recipe", ["Cheddar Cheese", "Milk", "Eggs"]
    )
    matches = rank_recipes(["milk"], [recipe])
    assert len(matches) == 1
    assert matches[0].have == 1
    assert matches[0].total == 3
    assert matches[0].missing == ("Cheddar Cheese", "Eggs")


def test_rank_recipes_duplicate_have_entries_do_not_double_count():
    recipe = _recipe("r1", "Test Recipe", ["chicken", "cheese"])
    matches = rank_recipes(["chicken", "Chicken", " chicken "], [recipe])
    assert len(matches) == 1
    assert matches[0].have == 1
    assert matches[0].total == 2
    assert matches[0].missing == ("cheese",)


def test_rank_recipes_sort_fewest_missing_first():
    recipes = [
        _recipe("more", "AAA More", ["chicken", "cheese", "milk", "eggs"]),
        _recipe("ready", "ZZZ Ready", ["chicken"]),
        _recipe("almost", "MMM Almost", ["chicken", "cheese"]),
    ]
    matches = rank_recipes(["chicken"], recipes)
    assert [match.recipe_id for match in matches] == ["ready", "almost", "more"]


def test_rank_recipes_sort_ratio_before_title():
    recipes = [
        _recipe("alpha", "Alpha", ["chicken", "eggs"]),
        _recipe(
            "zulu",
            "Zulu",
            ["chicken", "cheese", "milk", "eggs"],
        ),
    ]
    matches = rank_recipes(["chicken", "cheese", "milk"], recipes)
    assert [match.recipe_id for match in matches] == ["zulu", "alpha"]


def test_rank_recipes_sort_title_then_recipe_id():
    recipes = [
        _recipe("soup-b", "Soup", ["chicken", "cheese"]),
        _recipe("banana", "banana", ["chicken", "cheese"]),
        _recipe("soup-a", "soup", ["chicken", "cheese"]),
        _recipe("apple", "Apple", ["chicken", "cheese"]),
    ]
    matches = rank_recipes(["chicken"], recipes)
    assert [match.recipe_id for match in matches] == [
        "apple",
        "banana",
        "soup-a",
        "soup-b",
    ]


def test_rank_recipes_empty_cases():
    recipe = _recipe("r1", "Test Recipe", ["chicken"])
    staples_only = _recipe("r2", "Staples", ["salt", "water"])
    no_ingredients = _recipe("r3", "Empty", [])
    assert rank_recipes([], [recipe]) == []
    assert rank_recipes([""], [recipe]) == []
    assert rank_recipes(["  "], [recipe]) == []
    assert rank_recipes(["chicken"], []) == []
    assert rank_recipes(["chicken"], [no_ingredients]) == []
    assert rank_recipes(["salt", "water"], [staples_only]) == []
    assert rank_recipes(["chicken"], [staples_only]) == []
    assert rank_recipes(None, [recipe]) == []  # type: ignore[arg-type]
    assert rank_recipes(["chicken"], None) == []  # type: ignore[arg-type]


def test_rank_recipes_only_returns_recipes_with_at_least_one_have():
    recipes = [
        _recipe("match", "Match", ["chicken", "cheese"]),
        _recipe("nomatch", "No Match", ["beef", "onion"]),
    ]
    matches = rank_recipes(["chicken"], recipes)
    assert [match.recipe_id for match in matches] == ["match"]


def _pantry_recipes() -> list[Recipe]:
    return [
        _recipe("ready-soup", "Ready Soup", ["chicken", "cheese"]),
        _recipe("almost-stew", "Almost Stew", ["chicken", "cheese", "milk"]),
        _recipe(
            "shopping-pie",
            "Shopping Pie",
            ["chicken", "cheese", "milk", "eggs", "flour"],
        ),
        _recipe(
            "private-pie",
            "Private Pie",
            ["chicken"],
            info={"Private": "yes"},
        ),
        _recipe("beef-stew", "Beef Stew", ["beef", "onion"]),
    ]


def test_pantry_page_empty_state(tmp_path, monkeypatch):
    client = _make_client(tmp_path, _pantry_recipes(), monkeypatch=monkeypatch)
    response = client.get("/pantry")
    assert response.status_code == 200
    text = response.text
    assert "What do you have?" in text
    assert 'name="have"' in text
    assert 'method="get"' in text
    assert "Find" in text
    assert 'href="/pantry"' in text
    assert "Type what you have in your kitchen" in text
    assert "little shopping they need" in text
    assert "Ready to cook" not in text
    assert "Almost there" not in text
    assert "More shopping" not in text
    assert "No matches" not in text


def test_pantry_page_results_grouped(tmp_path, monkeypatch):
    client = _make_client(tmp_path, _pantry_recipes(), monkeypatch=monkeypatch)
    response = client.get("/pantry", params={"have": "chicken, cheese"})
    assert response.status_code == 200
    text = response.text

    ready_index = text.index("Ready to cook")
    almost_index = text.index("Almost there")
    more_index = text.index("More shopping")
    assert ready_index < almost_index < more_index

    assert ready_index < text.index("Private Pie") < almost_index
    assert ready_index < text.index("Ready Soup") < almost_index
    assert almost_index < text.index("Almost Stew") < more_index
    assert more_index < text.index("Shopping Pie")

    assert 'href="/recipes/ready-soup"' in text
    assert 'href="/recipes/private-pie"' in text
    assert "You have 2 of 2" in text
    assert "You have 1 of 1" in text
    assert "You have everything" in text
    assert "color: green" in text
    assert "Missing: milk</p>" in text
    assert "Missing: milk, eggs, flour" in text
    assert "chicken, cheese" in text
    assert "Beef Stew" not in text


def test_pantry_page_no_results(tmp_path, monkeypatch):
    client = _make_client(tmp_path, _pantry_recipes(), monkeypatch=monkeypatch)
    response = client.get("/pantry", params={"have": "kumquat"})
    assert response.status_code == 200
    text = response.text
    assert "No matches" in text
    assert "kumquat" in text
    assert "Ready to cook" not in text
    assert "Almost there" not in text
    assert "More shopping" not in text


def test_pantry_page_escapes_typed_text(tmp_path, monkeypatch):
    client = _make_client(tmp_path, _pantry_recipes(), monkeypatch=monkeypatch)
    payload = '<script>alert("x")</script>'
    response = client.get("/pantry", params={"have": payload})
    assert response.status_code == 200
    assert payload not in response.text
    assert "&lt;script&gt;" in response.text


def test_pantry_page_includes_private_recipes(tmp_path, monkeypatch):
    recipes = [
        _recipe(
            "private-pie",
            "Private Pie",
            ["chicken"],
            info={"Private": "yes"},
        )
    ]
    client = _make_client(tmp_path, recipes, monkeypatch=monkeypatch)
    response = client.get("/pantry", params={"have": "chicken"})
    assert response.status_code == 200
    assert "Private Pie" in response.text
    assert 'href="/recipes/private-pie"' in response.text


def test_pantry_page_max_50_results(tmp_path, monkeypatch):
    recipes = [
        _recipe(f"recipe-{index:02d}", f"Recipe {index:02d}", ["chicken"])
        for index in range(55)
    ]
    client = _make_client(tmp_path, recipes, monkeypatch=monkeypatch)
    response = client.get("/pantry", params={"have": "chicken"})
    assert response.status_code == 200
    assert response.text.count("You have 1 of 1") == 50
    assert "Recipe 49" in response.text
    assert "Recipe 50" not in response.text


def test_pantry_link_on_recipe_page(tmp_path, monkeypatch):
    from pathlib import Path

    client = _make_client(
        tmp_path,
        [_recipe("ready-soup", "Ready Soup", ["chicken"])],
        monkeypatch=monkeypatch,
    )
    response = client.get("/pantry")
    assert response.status_code == 200
    assert 'href="/pantry"' in response.text
    assert "Pantry" in response.text

    template = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "recipeinator"
        / "web"
        / "templates"
        / "recipe.html"
    )
    recipe_html = template.read_text(encoding="utf-8")
    assert 'href="/pantry">Pantry' in recipe_html
    assert recipe_html.index('href="/top">Top 10') < recipe_html.index(
        'href="/pantry"'
    )
