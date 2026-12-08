from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from fastapi.templating import Jinja2Templates

import recipeinator.web.pantry_routes as pantry_routes_module
from recipeinator.pantry import (
    DEFAULT_STAPLES,
    clean_list,
    effective_staples,
    parse_have,
    rank_recipes,
)
from recipeinator.store import open_store
from recipeinator.web.pantry_routes import register_pantry_routes

TEMPLATES_DIR = Path(pantry_routes_module.__file__).parent / "templates"


def _get_setting(db_path: Path, key: str) -> str | None:
    with open_store(db_path) as store:
        try:
            value = store.get_setting(key)
        except TypeError:
            value = store.get_setting(key, None)
    return value


def _set_setting(db_path: Path, key: str, value: str) -> None:
    with open_store(db_path) as store:
        store.set_setting(key, value)


@pytest.fixture()
def pantry_setup(tmp_path: Path):
    db_path = tmp_path / "pantry-plus.db"
    app = FastAPI()
    app.state.csrf_token = "test-csrf-token"
    static_dir = TEMPLATES_DIR.parent / "static"
    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    register_pantry_routes(app, templates, db_path=db_path)
    with open_store(db_path):
        pass
    client = TestClient(app)
    return client, db_path


def _csrf_token(text: str) -> str:
    match = re.search(r'name="csrf_token"[^>]*value="([^"]*)"', text)
    assert match
    return match.group(1)


def _textarea_value(text: str, name: str) -> str:
    match = re.search(
        rf'<textarea[^>]*name="{re.escape(name)}"[^>]*>(.*?)</textarea>',
        text,
        re.S,
    )
    assert match, name
    return match.group(1)


def _remember_checked(text: str) -> bool:
    match = re.search(r'<input[^>]*name="remember"[^>]*>', text)
    assert match
    return "checked" in match.group(0)


def _recipe(recipe_id: str, title: str, ingredients: list[str]):
    return SimpleNamespace(recipe_id=recipe_id, title=title, ingredients=ingredients)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Salt, pepper\nsalt; WATER", ["salt", "pepper", "water"]),
        ("  Olive   Oil ,,\n; Flour  ", ["olive oil", "flour"]),
        ("", []),
        (" \n,; ", []),
        ("b\na\nb\na\nc", ["b", "a", "c"]),
        ("Eggs, eggs, EGGS", ["eggs"]),
        ("one\ttwo,three;four\r\nfive", ["one two", "three", "four", "five"]),
    ],
)
def test_clean_list_table(text: str, expected: list[str]) -> None:
    assert clean_list(text) == expected


def test_clean_list_caps_line_length_and_count() -> None:
    assert clean_list("x" * 70) == ["x" * 60]
    assert clean_list("a" * 70 + "\n" + "a" * 60) == ["a" * 60]

    items = "\n".join(f"item{i}" for i in range(305))
    cleaned = clean_list(items)
    assert len(cleaned) == 300
    assert cleaned[0] == "item0"
    assert cleaned[-1] == "item299"


@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        (None, DEFAULT_STAPLES),
        ("-", frozenset()),
        ("  -  ", frozenset()),
        ("salt\nPepper, salt", frozenset({"salt", "pepper"})),
        (" Olive  Oil ; flour ", frozenset({"olive oil", "flour"})),
    ],
)
def test_effective_staples_table(saved, expected) -> None:
    assert effective_staples(saved) == expected


def test_staple_subset_covers_qualified_olive_oil() -> None:
    recipes = [
        _recipe(
            "pasta",
            "Pasta",
            ["pasta", "2 tbsp extra virgin olive oil", "tomato"],
        )
    ]
    matches = rank_recipes(
        ["pasta"], recipes, staples=frozenset({"olive oil"})
    )
    assert len(matches) == 1
    assert matches[0].have == 1
    assert matches[0].total == 2
    assert matches[0].missing == ("tomato",)


def test_staple_subset_covers_qualified_flour() -> None:
    recipes = [
        _recipe("bread", "Bread", ["2 cups all purpose flour", "eggs"])
    ]
    matches = rank_recipes(["eggs"], recipes, staples=frozenset({"flour"}))
    assert len(matches) == 1
    assert matches[0].have == 1
    assert matches[0].total == 1
    assert matches[0].missing == ()


def test_empty_explicit_staples_assume_nothing() -> None:
    staples = effective_staples("-")
    assert staples == frozenset()
    recipes = [_recipe("breakfast", "Breakfast", ["salt", "eggs"])]
    matches = rank_recipes(["eggs"], recipes, staples=staples)
    assert len(matches) == 1
    assert matches[0].total == 2
    assert matches[0].missing == ("salt",)


def test_default_staples_never_count_toward_total_or_missing() -> None:
    recipes = [
        _recipe("breakfast", "Breakfast", ["salt", "pepper", "water", "eggs"])
    ]
    matches = rank_recipes(["eggs"], recipes)
    assert len(matches) == 1
    assert matches[0].total == 1
    assert matches[0].have == 1
    assert matches[0].missing == ()


def test_staples_save_cleans_and_restores(pantry_setup) -> None:
    client, db_path = pantry_setup
    token = _csrf_token(client.get("/pantry").text)

    response = client.post(
        "/pantry/staples",
        data={
            "staples": " Olive Oil\nFlour, olive oil\n\nSALT ",
            "csrf_token": token,
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/pantry"
    assert _get_setting(db_path, "pantry_staples") == "olive oil\nflour\nsalt"

    restored = client.get("/pantry")
    assert _textarea_value(restored.text, "staples") == "olive oil\nflour\nsalt"
    assert "olive oil, flour, salt are assumed to be on hand" in restored.text


def test_staples_reset_restores_defaults(pantry_setup) -> None:
    client, db_path = pantry_setup
    _set_setting(db_path, "pantry_staples", "olive oil")
    token = _csrf_token(client.get("/pantry").text)

    response = client.post(
        "/pantry/staples/reset",
        data={"csrf_token": token},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/pantry"
    assert not _get_setting(db_path, "pantry_staples")

    page = client.get("/pantry")
    assert _textarea_value(page.text, "staples") == "\n".join(
        sorted(DEFAULT_STAPLES)
    )
    for staple in DEFAULT_STAPLES:
        assert staple in page.text
    assert "are assumed to be on hand" in page.text


def test_staples_empty_list_is_explicit(pantry_setup) -> None:
    client, db_path = pantry_setup
    token = _csrf_token(client.get("/pantry").text)

    response = client.post(
        "/pantry/staples",
        data={"staples": "", "csrf_token": token},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert _get_setting(db_path, "pantry_staples") == "-"
    assert effective_staples(_get_setting(db_path, "pantry_staples")) == frozenset()

    page = client.get("/pantry")
    assert _textarea_value(page.text, "staples") == ""
    assert "No staples are assumed to be on hand" in page.text


def test_staples_route_cleaning_dedupe_and_caps(pantry_setup) -> None:
    client, db_path = pantry_setup
    token = _csrf_token(client.get("/pantry").text)
    lines = ["y" * 70, "Salt", "SALT", "  Pepper   Spray "] + [
        f"spice{i}" for i in range(305)
    ]

    response = client.post(
        "/pantry/staples",
        data={"staples": "\n".join(lines), "csrf_token": token},
        follow_redirects=False,
    )

    assert response.status_code == 303
    saved_lines = (_get_setting(db_path, "pantry_staples") or "").splitlines()
    assert saved_lines[0] == "y" * 60
    assert len(saved_lines) == 300
    assert saved_lines.count("salt") == 1
    assert "pepper spray" in saved_lines
    assert saved_lines[-1] == "spice296"


def test_find_with_remember_saves_and_redirects(pantry_setup) -> None:
    client, db_path = pantry_setup
    token = _csrf_token(client.get("/pantry").text)

    response = client.post(
        "/pantry/find",
        data={
            "have": "Eggs, Milk\neggs;  Flour ",
            "remember": "1",
            "csrf_token": token,
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith("/pantry?have=")
    query = parse_qs(urlparse(location).query)
    assert query["have"] == ["eggs\nmilk\nflour"]
    assert parse_have(query["have"][0]) == ["eggs", "milk", "flour"]
    assert _get_setting(db_path, "pantry_have") == "eggs\nmilk\nflour"

    followed = client.get(location)
    assert _textarea_value(followed.text, "have") == "eggs\nmilk\nflour"
    assert _remember_checked(followed.text)


def test_find_without_remember_does_not_save(pantry_setup) -> None:
    client, db_path = pantry_setup
    _set_setting(db_path, "pantry_have", "rice")
    token = _csrf_token(client.get("/pantry").text)

    response = client.post(
        "/pantry/find",
        data={"have": "beans", "csrf_token": token},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert parse_qs(urlparse(response.headers["location"]).query)["have"] == [
        "beans"
    ]
    assert _get_setting(db_path, "pantry_have") == "rice"


def test_find_remember_caps_saved_have(pantry_setup) -> None:
    client, db_path = pantry_setup
    token = _csrf_token(client.get("/pantry").text)
    items = "\n".join(f"item{i}" for i in range(305))

    response = client.post(
        "/pantry/find",
        data={"have": items, "remember": "1", "csrf_token": token},
        follow_redirects=False,
    )

    assert response.status_code == 303
    saved_lines = (_get_setting(db_path, "pantry_have") or "").splitlines()
    assert len(saved_lines) == 300
    assert saved_lines[0] == "item0"
    assert saved_lines[-1] == "item299"


def test_get_have_does_not_save(pantry_setup) -> None:
    client, db_path = pantry_setup
    _set_setting(db_path, "pantry_have", "rice")

    page = client.get("/pantry", params={"have": "beans, rice"})

    assert page.status_code == 200
    assert _get_setting(db_path, "pantry_have") == "rice"
    assert _textarea_value(page.text, "have") == "beans, rice"


def test_have_prefills_from_settings_when_no_have_param(pantry_setup) -> None:
    client, db_path = pantry_setup
    _set_setting(db_path, "pantry_have", "eggs\nmilk")

    page = client.get("/pantry")
    assert _textarea_value(page.text, "have") == "eggs\nmilk"
    assert _remember_checked(page.text)

    with_param = client.get("/pantry", params={"have": "flour"})
    assert _textarea_value(with_param.text, "have") == "flour"
    assert _remember_checked(with_param.text)


def test_remember_unchecked_without_saved_list(pantry_setup) -> None:
    client, _db_path = pantry_setup
    page = client.get("/pantry")
    assert _textarea_value(page.text, "have") == ""
    assert not _remember_checked(page.text)


def test_csrf_present_and_post_form_actions(pantry_setup) -> None:
    client, _db_path = pantry_setup
    page = client.get("/pantry")

    assert _csrf_token(page.text) == "test-csrf-token"
    assert page.text.count('name="csrf_token"') >= 3
    assert 'method="post" action="/pantry/find"' in page.text
    assert 'action="/pantry/staples"' in page.text
    assert 'action="/pantry/staples/reset"' in page.text
    assert "Always on hand" in page.text
    assert "Remember this list" in page.text
    assert "Reset to defaults" in page.text
