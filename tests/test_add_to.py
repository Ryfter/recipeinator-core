"""The recipe page's "Add to..." control: weekly menu and the ingredient picker."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from urllib.parse import urlencode

from fastapi.testclient import TestClient

from recipeinator import agent_ops
from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app


def _ing(amount, unit, name, preparation=None) -> Ingredient:
    return Ingredient(amount=amount, unit=unit, name=name, preparation=preparation)


SOUP = [
    _ing("2", "cup", "broth"),
    _ing("1", None, "onion", "diced"),
    _ing("1", "tsp", "salt"),
    _ing("3", None, "carrot", "sliced"),
]
STEW = [
    _ing("1", "cup", "broth"),
    _ing("2", None, "potato"),
]


def _markdown(recipe_id: str, title: str, ingredients: list[Ingredient]) -> str:
    return render_markdown(
        Recipe(
            title=title,
            recipe_id=recipe_id,
            info={"Category": "Test"},
            ingredients=ingredients,
            instructions=["Cook."],
        )
    )


def _client(tmp_path):
    db = tmp_path / "addto.db"
    with open_store(db) as store:
        assert store.add_markdown(_markdown("test-soup", "Test Soup", SOUP)) == []
        assert store.add_markdown(_markdown("test-stew", "Test Stew", STEW)) == []
    app = create_app(db)
    return db, TestClient(app), app


def _post(client, app, path: str, pairs: list[tuple[str, str]], token: bool = True):
    body = urlencode(([("csrf_token", app.state.csrf_token)] if token else []) + pairs)
    return client.post(
        path,
        content=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )


def _setting(db, key: str) -> str:
    with open_store(db) as store:
        return store.get_setting(key) or ""


def _shopping_names(client) -> str:
    return client.get("/shopping").text


def test_recipe_page_has_visible_add_to_control(tmp_path) -> None:
    _db, client, app = _client(tmp_path)
    html = client.get("/recipes/test-soup").text
    assert 'class="add-to"' in html
    assert "Add to&hellip;" in html or "Add to…" in html
    control = html[html.index('class="add-to"'):]
    control = control[: control.index("</details>")]
    assert "/recipes/test-soup/shopping-pick" in control
    assert 'action="/plan/add"' in control
    assert "Weekly menu" in control
    assert f'name="csrf_token" value="{app.state.csrf_token}"' in control
    assert f'value="{date.today().isoformat()}" selected' in control
    assert (date.today() + timedelta(days=6)).isoformat() in control


def test_overflow_menu_links_to_picker_and_weekly_menu(tmp_path) -> None:
    _db, client, _app = _client(tmp_path)
    html = client.get("/recipes/test-soup?scale=2").text
    assert re.search(r'href="/recipes/test-soup/shopping-pick\?scale=2"[^>]*>Add to shopping list<', html)
    assert 'href="/recipes/test-soup/plan-pick">Add to weekly menu<' in html


def test_plan_pick_page_and_add_from_control(tmp_path) -> None:
    db, client, app = _client(tmp_path)
    page = client.get("/recipes/test-soup/plan-pick")
    assert page.status_code == 200
    assert 'action="/plan/add"' in page.text
    assert "csrf_token" in page.text
    day = (date.today() + timedelta(days=2)).isoformat()
    response = _post(client, app, "/plan/add", [("recipe_id", "test-soup"), ("date", day)])
    assert response.status_code == 303
    assert response.headers["location"].startswith("/plan?start=")
    assert "test-soup" in json.dumps(json.loads(_setting(db, "meal_plan")))
    assert client.get("/recipes/nope/plan-pick").status_code == 404


def test_picker_lists_every_ingredient_checked(tmp_path) -> None:
    _db, client, app = _client(tmp_path)
    page = client.get("/recipes/test-soup/shopping-pick")
    assert page.status_code == 200
    html = page.text
    boxes = re.findall(r'<input type="checkbox" name="ingredient" value="([^"]+)"( checked)?>', html)
    assert [name for name, _ in boxes] == ["broth", "onion", "salt", "carrot"]
    assert all(checked for _, checked in boxes)
    assert "diced" in html and "2 cups" in html
    assert 'action="/shopping/add-picked"' in html
    assert f'name="csrf_token" value="{app.state.csrf_token}"' in html
    assert "Select all" in html and "Clear all" in html
    assert client.get("/recipes/nope/shopping-pick").status_code == 404


def test_picker_carries_scale_and_units(tmp_path) -> None:
    _db, client, _app = _client(tmp_path)
    html = client.get("/recipes/test-soup/shopping-pick?scale=2&units=metric").text
    assert 'name="scale" value="2"' in html
    assert 'name="units" value="metric"' in html
    assert "all=1" in html and "all=0" in html


def test_select_all_and_clear_all(tmp_path) -> None:
    _db, client, _app = _client(tmp_path)
    none = client.get("/recipes/test-soup/shopping-pick?all=0").text
    assert " checked>" not in none
    every = client.get("/recipes/test-soup/shopping-pick?all=1").text
    assert every.count(" checked>") == 4


def test_add_picked_leaves_out_unchecked(tmp_path) -> None:
    db, client, app = _client(tmp_path)
    response = _post(
        client,
        app,
        "/shopping/add-picked",
        [("recipe_id", "test-soup"), ("scale", "1"), ("ingredient", "broth"), ("ingredient", "carrot")],
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/shopping"
    saved = json.loads(_setting(db, "shopping_list"))
    assert saved == [{"id": "test-soup", "scale": "1", "skip": ["onion", "salt"]}]
    html = _shopping_names(client)
    merged = html.split("Skipping", 1)[1]
    assert "broth" in merged and "carrot" in merged
    assert "onion" not in merged and "salt" not in merged
    assert "Skipping 2 ingredients" in html
    assert "/recipes/test-soup/shopping-pick" in html
    # The agent view honours the same skip list.
    with open_store(db) as store:
        names = {row["name"] for row in agent_ops.get_shopping_list(store)["ingredients"]}
    assert names == {"broth", "carrot"}


def test_picker_reopens_with_skipped_unchecked(tmp_path) -> None:
    _db, client, app = _client(tmp_path)
    _post(client, app, "/shopping/add-picked", [("recipe_id", "test-soup"), ("ingredient", "broth")])
    html = client.get("/recipes/test-soup/shopping-pick").text
    assert 'value="broth" checked>' in html
    assert 'value="onion">' in html


def test_readding_replaces_skip_list(tmp_path) -> None:
    db, client, app = _client(tmp_path)
    _post(client, app, "/shopping/add-picked", [("recipe_id", "test-soup"), ("ingredient", "broth")])
    _post(
        client,
        app,
        "/shopping/add-picked",
        [("recipe_id", "test-soup"), ("ingredient", "broth"), ("ingredient", "onion"), ("ingredient", "salt")],
    )
    assert json.loads(_setting(db, "shopping_list")) == [
        {"id": "test-soup", "scale": "1", "skip": ["carrot"]}
    ]
    every = [("ingredient", n) for n in ("broth", "onion", "salt", "carrot")]
    _post(client, app, "/shopping/add-picked", [("recipe_id", "test-soup"), *every])
    assert json.loads(_setting(db, "shopping_list")) == [{"id": "test-soup", "scale": "1"}]


def test_nothing_checked_adds_nothing(tmp_path) -> None:
    db, client, app = _client(tmp_path)
    response = _post(client, app, "/shopping/add-picked", [("recipe_id", "test-soup")])
    assert response.status_code == 400
    assert "Nothing was added" in response.text
    assert _setting(db, "shopping_list") == ""


def test_add_picked_needs_csrf(tmp_path) -> None:
    db, client, app = _client(tmp_path)
    response = _post(client, app, "/shopping/add-picked", [("recipe_id", "test-soup"), ("ingredient", "broth")], token=False)
    assert response.status_code == 403
    assert _setting(db, "shopping_list") == ""


def test_old_entries_unaffected(tmp_path) -> None:
    db, client, app = _client(tmp_path)
    with open_store(db) as store:
        store.set_setting("shopping_list", json.dumps([{"id": "test-stew", "scale": "1"}, "test-soup"]))
    html = _shopping_names(client)
    for name in ("broth", "potato", "onion", "salt", "carrot"):
        assert name in html
    assert "Skipping" not in html
    # Skipping one recipe's ingredient leaves the other recipe's share alone.
    _post(client, app, "/shopping/add-picked", [("recipe_id", "test-soup"), ("ingredient", "salt")])
    html = _shopping_names(client)
    assert "potato" in html and "broth" in html
    saved = json.loads(_setting(db, "shopping_list"))
    assert saved[0] == {"id": "test-stew", "scale": "1"}


def test_add_all_and_shop_week_keep_or_reset_skip(tmp_path) -> None:
    db, client, app = _client(tmp_path)
    _post(client, app, "/shopping/add-picked", [("recipe_id", "test-soup"), ("ingredient", "broth")])
    # "Shop this week" rewrites the list but keeps the skip list.
    _post(client, app, "/plan/add", [("recipe_id", "test-stew"), ("date", date.today().isoformat())])
    _post(client, app, "/plan/shop", [("start", date.today().isoformat())])
    saved = json.loads(_setting(db, "shopping_list"))
    assert saved[0]["skip"] == ["onion", "salt", "carrot"]
    assert {e["id"] for e in saved} == {"test-soup", "test-stew"}
    # Adding the whole recipe brings every ingredient back.
    _post(client, app, "/shopping/add", [("recipe_id", "test-soup")])
    saved = json.loads(_setting(db, "shopping_list"))
    assert "skip" not in saved[0]
