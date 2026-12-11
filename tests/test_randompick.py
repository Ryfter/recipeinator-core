from __future__ import annotations

import html
import random
import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from recipeinator.suggest import pick_random


def _row(recipe_id, title, *, version="", rating=0, times_made=0, flag=""):
    return SimpleNamespace(
        recipe_id=recipe_id,
        title=title,
        version=version,
        rating=rating,
        times_made=times_made,
        flag=flag,
        last_made="",
    )


def _sorted(rows):
    return sorted(rows, key=lambda row: (row.title.casefold(), row.recipe_id))


# --- pick_random: pools -------------------------------------------------


def test_pool_never():
    rows = [
        _row("made-id", "Made Dish", times_made=3),
        _row("never-id", "Never Dish", times_made=0),
    ]
    picked = pick_random(rows, pool="never", seed=8)
    assert picked is not None
    assert picked.recipe_id == "never-id"


def test_pool_made():
    rows = [
        _row("never-id", "Never Dish", times_made=0),
        _row("made-id", "Made Dish", times_made=2),
    ]
    picked = pick_random(rows, pool="made", seed=8)
    assert picked is not None
    assert picked.recipe_id == "made-id"


def test_pool_top():
    rows = [
        _row("low-id", "Low Dish", rating=2, times_made=1),
        _row("top-id", "Top Dish", rating=5, times_made=1),
    ]
    picked = pick_random(rows, pool="top", seed=8)
    assert picked is not None
    assert picked.recipe_id == "top-id"


def test_pool_any_picks_among_all():
    rows = [
        _row("a-id", "Alpha Dish", times_made=0, rating=0),
        _row("b-id", "Beta Dish", times_made=2, rating=1),
        _row("c-id", "Gamma Dish", times_made=1, rating=5),
    ]
    picked = pick_random(rows, pool="any", seed=4)
    assert picked is not None
    assert picked.recipe_id in {"a-id", "b-id", "c-id"}


@pytest.mark.parametrize(
    "pool,good_kwargs,bad_kwargs",
    [
        (
            "any",
            {"times_made": 1, "rating": 1},
            {"times_made": 1, "rating": 1, "flag": "Thumbs down"},
        ),
        (
            "never",
            {"times_made": 0, "rating": 0},
            {"times_made": 0, "rating": 5, "flag": "down"},
        ),
        (
            "made",
            {"times_made": 2, "rating": 0},
            {"times_made": 3, "rating": 5, "flag": "DOWN"},
        ),
        (
            "top",
            {"times_made": 0, "rating": 5},
            {"times_made": 0, "rating": 5, "flag": "thumbs down"},
        ),
    ],
)
def test_thumbs_down_excluded_in_every_pool(pool, good_kwargs, bad_kwargs):
    rows = [
        _row("bad-id", "Bad Dish", **bad_kwargs),
        _row("good-id", "Good Dish", **good_kwargs),
    ]
    picked = pick_random(rows, pool=pool, seed=3)
    assert picked is not None
    assert picked.recipe_id == "good-id"


def test_unknown_pool_treated_as_any():
    rows = [
        _row("b-id", "Beta Dish", times_made=2),
        _row("a-id", "Alpha Dish", times_made=1),
    ]
    expected = random.Random(9).choice(_sorted(rows))
    picked = pick_random(rows, pool="sometimes", seed=9)
    assert picked is not None
    assert picked.recipe_id == expected.recipe_id


def test_empty_rows_returns_none():
    assert pick_random([], seed=1) is None
    assert pick_random([], pool="never", seed=1) is None


# --- pick_random: allowed_ids / exclude / seed --------------------------


def test_allowed_ids_empty_means_nothing_eligible():
    rows = [_row("a-id", "Alpha Dish")]
    assert pick_random(rows, allowed_ids=[], seed=1) is None
    assert pick_random(rows, allowed_ids=set(), seed=1) is None


def test_allowed_ids_limits_pool():
    rows = [
        _row("a-id", "Alpha Dish"),
        _row("b-id", "Beta Dish"),
        _row("c-id", "Gamma Dish"),
    ]
    subset = [row for row in rows if row.recipe_id in {"b-id", "c-id"}]
    expected = random.Random(9).choice(_sorted(subset))
    picked = pick_random(rows, allowed_ids={"c-id", "b-id"}, seed=9)
    assert picked is not None
    assert picked.recipe_id == expected.recipe_id
    assert picked.recipe_id in {"b-id", "c-id"}


def test_exclude_skips_last_pick():
    rows = [
        _row("a-id", "Alpha Dish"),
        _row("b-id", "Beta Dish"),
    ]
    picked = pick_random(rows, exclude=["a-id"], seed=5)
    assert picked is not None
    assert picked.recipe_id == "b-id"


def test_exclude_ignored_when_it_would_empty_pool():
    rows = [_row("only-id", "Only Dish")]
    picked = pick_random(rows, exclude=("only-id",), seed=5)
    assert picked is not None
    assert picked.recipe_id == "only-id"

    rows = [_row("a-id", "Alpha Dish"), _row("b-id", "Beta Dish")]
    picked = pick_random(rows, exclude={"a-id", "b-id"}, seed=5)
    assert picked is not None
    assert picked.recipe_id in {"a-id", "b-id"}


def test_seed_reproducibility_and_sort_order():
    rows = [
        _row("banana-id", "banana Dish"),
        _row("cherry-id", "Cherry Dish"),
        _row("apple-id", "Apple Dish"),
    ]
    first = pick_random(rows, seed=42)
    second = pick_random(list(reversed(rows)), seed=42)
    assert first is not None
    assert second is not None
    assert first.recipe_id == second.recipe_id
    expected = random.Random(42).choice(_sorted(rows))
    assert first.recipe_id == expected.recipe_id


def test_seed_none_picks_a_row():
    rows = [_row("a-id", "Alpha Dish"), _row("b-id", "Beta Dish")]
    picked = pick_random(rows)
    assert picked is not None
    assert picked.recipe_id in {"a-id", "b-id"}


# --- routes --------------------------------------------------------------


def _client(monkeypatch, rows, ingredients=None):
    import recipeinator.web.suggest_routes as routes_module
    from fastapi import FastAPI
    from fastapi.templating import Jinja2Templates
    from fastapi.testclient import TestClient

    ingredients = ingredients or {}

    class FakeStore:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def list_recipes(self, ingredient=None):
            if ingredient is None:
                return list(rows)
            return [
                row
                for row in rows
                if ingredient in ingredients.get(row.recipe_id, set())
            ]

    monkeypatch.setattr(routes_module, "open_store", lambda db_path: FakeStore())
    app = FastAPI()
    templates_dir = Path(routes_module.__file__).resolve().parent / "templates"
    static_dir = templates_dir.parent / "static"
    if static_dir.is_dir():
        from fastapi.staticfiles import StaticFiles

        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    templates = Jinja2Templates(directory=str(templates_dir))
    routes_module.register_suggest_routes(app, templates, db_path="unused.db")
    return TestClient(app)


def test_first_visit_shows_form_only(monkeypatch):
    rows = [_row("r1", "Chicken Soup", times_made=1, rating=3)]
    client = _client(monkeypatch, rows)
    response = client.get("/suggest/random")
    assert response.status_code == 200
    text = response.text
    assert 'name="pool"' in text
    assert 'value="any"' in text
    assert 'value="never"' in text
    assert 'value="made"' in text
    assert 'value="top"' in text
    assert "Anything" in text
    assert "Made before" in text
    assert "4 stars and up" in text
    assert 'name="have"' in text
    assert 'name="match"' in text
    assert 'value="all"' in text
    assert "Must use all" in text
    assert "Any of them" in text
    assert ">Pick one</button>" in text
    assert 'action="/suggest/random"' in text
    assert "Chicken Soup" not in text
    assert "No recipes match those choices." not in text
    assert "Pick again" not in text


def test_route_pool_never(monkeypatch):
    rows = [
        _row("never-id", "Never Dish", times_made=0),
        _row("made-id", "Made Dish", times_made=4),
    ]
    client = _client(monkeypatch, rows)
    response = client.get("/suggest/random", params={"pool": "never", "seed": 7})
    assert response.status_code == 200
    assert "Never Dish" in response.text
    assert "Made Dish" not in response.text
    assert 'class="muted">Never made' in response.text


def test_route_pool_made(monkeypatch):
    rows = [
        _row("never-id", "Never Dish", times_made=0),
        _row("made-id", "Made Dish", times_made=3),
    ]
    client = _client(monkeypatch, rows)
    response = client.get("/suggest/random", params={"pool": "made", "seed": 7})
    assert response.status_code == 200
    assert "Made Dish" in response.text
    assert "Never Dish" not in response.text
    assert "Made 3 times" in response.text


def test_route_pool_top(monkeypatch):
    rows = [
        _row("low-id", "Low Dish", rating=2, times_made=1),
        _row("top-id", "Top Dish", rating=5, times_made=0),
    ]
    client = _client(monkeypatch, rows)
    response = client.get("/suggest/random", params={"pool": "top", "seed": 7})
    assert response.status_code == 200
    assert "Top Dish" in response.text
    assert "Low Dish" not in response.text
    assert "Rated 5 stars" in response.text


def test_route_pool_any_with_seed(monkeypatch):
    rows = [
        _row("g-id", "Gamma Dish", times_made=1),
        _row("a-id", "Alpha Dish", times_made=0),
        _row("b-id", "Beta Dish", times_made=2),
    ]
    client = _client(monkeypatch, rows)
    response = client.get("/suggest/random", params={"pool": "any", "seed": 11})
    expected = random.Random(11).choice(_sorted(rows))
    assert response.status_code == 200
    assert expected.title in response.text


def test_route_ingredient_all_vs_any(monkeypatch):
    rows = [
        _row("chicken-rice", "Chicken Rice Bowl", times_made=1),
        _row("chicken-only", "Chicken Soup", times_made=1),
        _row("rice-only", "Rice Pudding", times_made=1),
    ]
    ingredients = {
        "chicken-rice": {"chicken", "rice"},
        "chicken-only": {"chicken"},
        "rice-only": {"rice"},
    }
    client = _client(monkeypatch, rows, ingredients)

    all_response = client.get(
        "/suggest/random",
        params={"pool": "any", "have": "chicken, rice", "match": "all", "seed": 5},
    )
    assert all_response.status_code == 200
    assert "Chicken Rice Bowl" in all_response.text
    assert "Chicken Soup" not in all_response.text
    assert "Rice Pudding" not in all_response.text
    assert "uses chicken, rice" in all_response.text

    sorted_rows = _sorted(rows)
    seed_any = next(
        seed
        for seed in range(100)
        if random.Random(seed).choice(sorted_rows).recipe_id != "chicken-rice"
    )
    expected_any = random.Random(seed_any).choice(sorted_rows)
    any_response = client.get(
        "/suggest/random",
        params={"pool": "any", "have": "chicken, rice", "match": "any", "seed": seed_any},
    )
    assert any_response.status_code == 200
    assert expected_any.title in any_response.text


def test_route_terms_case_insensitive(monkeypatch):
    rows = [
        _row("chicken-rice", "Chicken Rice Bowl", times_made=1),
        _row("chicken-only", "Chicken Soup", times_made=1),
    ]
    ingredients = {
        "chicken-rice": {"chicken", "rice"},
        "chicken-only": {"chicken"},
    }
    client = _client(monkeypatch, rows, ingredients)
    response = client.get(
        "/suggest/random",
        params={"pool": "any", "have": "CHICKEN, Rice", "match": "all", "seed": 2},
    )
    assert response.status_code == 200
    assert "Chicken Rice Bowl" in response.text
    assert "uses chicken, rice" in response.text


def test_route_term_cap_eight(monkeypatch):
    rows = [_row("pantry", "Pantry Dish", times_made=1)]
    ingredients = {"pantry": {"a", "b", "c", "d", "e", "f", "g", "h"}}
    client = _client(monkeypatch, rows, ingredients)
    response = client.get(
        "/suggest/random",
        params={
            "pool": "any",
            "have": "a, b, c, d, e, f, g, h, missing",
            "match": "all",
            "seed": 3,
        },
    )
    assert response.status_code == 200
    assert "Pantry Dish" in response.text
    assert "uses a, b, c, d, e, f, g, h" in response.text


def test_pick_again_link_and_cook_mode_and_version(monkeypatch):
    rows = [
        _row("never-dish", "Never Dish", version="v2", times_made=0),
        _row("made-dish", "Made Dish", times_made=2),
    ]
    ingredients = {"never-dish": {"chicken"}}
    client = _client(monkeypatch, rows, ingredients)
    response = client.get(
        "/suggest/random",
        params={"pool": "never", "have": "chicken", "match": "all", "seed": 42},
    )
    assert response.status_code == 200
    assert "Never Dish (v2)" in response.text
    assert 'href="/recipes/never-dish"' in response.text
    assert 'href="/recipes/never-dish/cook"' in response.text
    assert "Cook mode" in response.text
    assert "uses chicken" in response.text

    match = re.search(r'href="([^"]+)"[^>]*>\s*Pick again', response.text)
    assert match is not None
    href = html.unescape(match.group(1))
    parsed = urlparse(href)
    query = parse_qs(parsed.query)
    assert parsed.path == "/suggest/random"
    assert query["last"] == ["never-dish"]
    assert "seed" in query
    assert query["seed"][0] != "42"
    assert query["seed"][0].isdigit()
    assert query["pool"] == ["never"]
    assert query["match"] == ["all"]
    assert query["have"] == ["chicken"]


def test_form_values_kept_after_pick(monkeypatch):
    rows = [_row("made-dish", "Made Dish", times_made=2)]
    ingredients = {"made-dish": {"chicken"}}
    client = _client(monkeypatch, rows, ingredients)
    response = client.get(
        "/suggest/random",
        params={"pool": "made", "have": "Chicken", "match": "any", "seed": 1},
    )
    assert response.status_code == 200
    assert re.search(r'name="pool" value="made"[^>]*checked', response.text)
    assert re.search(r'name="match" value="any"[^>]*checked', response.text)
    assert 'value="Chicken"' in response.text


def test_empty_result_message(monkeypatch):
    rows = [_row("made-id", "Made Dish", times_made=3)]
    client = _client(monkeypatch, rows)
    response = client.get("/suggest/random", params={"pool": "never", "seed": 1})
    assert response.status_code == 200
    assert "No recipes match those choices. Try a wider pool or fewer ingredients." in response.text
    assert "Made Dish" not in response.text


def test_escaping_of_typed_text(monkeypatch):
    rows = [_row("a-id", "Alpha Dish", times_made=1)]
    client = _client(monkeypatch, rows)
    evil = '<script>alert("x")</script>'
    response = client.get(
        "/suggest/random", params={"pool": "any", "have": evil, "seed": 1}
    )
    assert response.status_code == 200
    assert evil not in response.text
    assert "&lt;script&gt;" in response.text


def test_link_from_suggest_page(monkeypatch):
    rows = [_row("a-id", "Alpha Dish", times_made=1)]
    client = _client(monkeypatch, rows)
    response = client.get("/suggest")
    assert response.status_code == 200
    assert 'href="/suggest/random"' in response.text
    assert "Pick one for me" in response.text
