import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from starlette.templating import Jinja2Templates

from recipeinator.shoplist import (
    add_extra,
    aisle_for,
    aisle_of,
    checked_keys,
    clear_checked,
    item_key,
    list_extras,
    remove_extra,
    set_aisle,
    set_checked,
    version,
)
from recipeinator.store import open_store
from recipeinator.web.shopping_routes import register_shopping_routes

TEMPLATES = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "recipeinator"
    / "web"
    / "templates"
)


class FakeStore:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get_setting(self, key: str, default: str = "") -> str:
        return self.values.get(key, default)

    def set_setting(self, key: str, value: str) -> None:
        self.values[key] = value


def make_client(tmp_path):
    db_path = tmp_path / "shopping.db"
    with open_store(db_path):
        pass
    app = FastAPI()
    app.state.csrf_token = "test-csrf"
    templates = Jinja2Templates(directory=str(TEMPLATES))
    register_shopping_routes(app, templates, db_path=db_path)
    static_dir = TEMPLATES.parent / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    return TestClient(app), db_path


def post(client, path, data=None):
    return client.post(
        path,
        data={"csrf_token": "test-csrf", **(data or {})},
        follow_redirects=False,
    )


def get_version(client) -> str:
    response = client.get("/shopping/version")
    assert response.status_code == 200
    return response.json()["version"]


@pytest.mark.parametrize(
    "name,aisle",
    [
        ("apple", "Produce"),
        ("tomatoes", "Produce"),
        ("eggplant", "Produce"),
        ("hamster", "Other"),
        ("chicken breast", "Meat and fish"),
        ("salmon", "Meat and fish"),
        ("ham", "Meat and fish"),
        ("eggs", "Dairy and eggs"),
        ("milk", "Dairy and eggs"),
        ("cheddar cheese", "Dairy and eggs"),
        ("sourdough", "Bakery"),
        ("bagel", "Bakery"),
        ("spaghetti", "Dry goods and pasta"),
        ("rice", "Dry goods and pasta"),
        ("lentils", "Dry goods and pasta"),
        ("coconut milk", "Cans and jars"),
        ("chicken broth", "Cans and jars"),
        ("canned tomatoes", "Cans and jars"),
        ("peanut butter", "Cans and jars"),
        ("cinnamon", "Spices and baking"),
        ("baking powder", "Spices and baking"),
        ("garlic powder", "Spices and baking"),
        ("black pepper", "Spices and baking"),
        ("olive oil", "Oils and sauces"),
        ("soy sauce", "Oils and sauces"),
        ("frozen peas", "Frozen"),
        ("frozen chicken", "Frozen"),
        ("ice cream", "Frozen"),
        ("orange juice", "Drinks"),
        ("coffee", "Drinks"),
        ("washing up liquid", "Household"),
        ("detergent", "Household"),
        ("zxqwunknown", "Other"),
    ],
)
def test_aisle_for_table(name, aisle):
    assert aisle_for(name) == aisle


def test_item_key():
    assert item_key("  Oat   MILK ") == "oat milk"
    assert item_key("") == ""


def test_extras_add_duplicate_remove_and_validation():
    store = FakeStore()
    assert add_extra(store, "  oat   milk ", " 2   litres ")
    assert list_extras(store) == [{"name": "oat milk", "note": "2 litres"}]
    assert add_extra(store, "OAT MILK", "one carton")
    assert list_extras(store) == [{"name": "oat milk", "note": "one carton"}]
    assert not add_extra(store, "   ", "x")
    assert not add_extra(store, "x" * 81)
    assert not add_extra(store, "valid", "x" * 121)
    assert remove_extra(store, " oat   milk ")
    assert not remove_extra(store, "oat milk")
    assert list_extras(store) == []


def test_extras_cap_and_tolerant_parse():
    store = FakeStore()
    for number in range(300):
        assert add_extra(store, f"Item {number}")
    assert not add_extra(store, "Item 300")
    assert add_extra(store, "item 0", "replaced")
    assert list_extras(store)[0]["note"] == "replaced"

    store.set_setting("shopping_extras", "not json")
    assert list_extras(store) == []
    store.set_setting(
        "shopping_extras",
        json.dumps(
            [
                {"name": " Milk ", "note": " 2 "},
                {"name": "", "note": "x"},
                {"name": "milk", "note": "oat"},
                "junk",
                {"note": "no name"},
                {"name": "y" * 81, "note": "x"},
            ]
        ),
    )
    extras = list_extras(store)
    assert len(extras) == 1
    assert extras[0]["note"] == "oat"


def test_checked_items():
    store = FakeStore()
    set_checked(store, "Oat Milk", True)
    set_checked(store, " oat   milk ", True)
    set_checked(store, "Eggs", True)
    assert checked_keys(store) == {"oat milk", "eggs"}
    set_checked(store, "OAT MILK", False)
    assert checked_keys(store) == {"eggs"}
    clear_checked(store)
    assert checked_keys(store) == set()

    store.set_setting("shopping_checked", "not json")
    assert checked_keys(store) == set()


def test_aisle_overrides():
    store = FakeStore()
    assert aisle_of(store, "oat milk") == "Dairy and eggs"
    set_aisle(store, "Oat Milk", "Household")
    assert aisle_of(store, "oat   milk") == "Household"
    set_aisle(store, "apple", "produce")
    assert aisle_of(store, "Apple") == "Produce"
    with pytest.raises(ValueError):
        set_aisle(store, "apple", "Nowhere")
    store.set_setting("aisle_overrides", "not json")
    assert aisle_of(store, "apple") == "Produce"


def test_version_changes_on_every_edit():
    store = FakeStore()
    previous = version(store)

    def changed():
        nonlocal previous
        current = version(store)
        assert current != previous
        previous = current

    assert add_extra(store, "apple", "green")
    changed()
    assert add_extra(store, "APPLE", "red")
    changed()
    set_checked(store, "apple", True)
    changed()
    set_checked(store, "apple", False)
    changed()
    set_checked(store, "apple", True)
    changed()
    clear_checked(store)
    changed()
    set_aisle(store, "apple", "Frozen")
    changed()
    set_aisle(store, "apple", "Produce")
    changed()
    assert remove_extra(store, "apple")
    changed()
    store.set_setting("shopping_list", json.dumps([{"id": "r1", "scale": "1"}]))
    changed()
    store.set_setting("shopping_list", json.dumps([{"id": "r1", "scale": "2"}]))
    changed()
    assert version(store) == version(store)


def test_routes_extras_checks_aisle_and_clear(tmp_path):
    client, db_path = make_client(tmp_path)
    previous = get_version(client)

    assert post(client, "/shopping/extra/add", {"name": "apple", "note": "green"}).status_code == 303
    current = get_version(client)
    assert current != previous
    previous = current

    page = client.get("/shopping")
    assert page.status_code == 200
    text = page.text
    assert "apple" in text and "green" in text
    assert 'data-aisle="Produce"' in text

    assert post(client, "/shopping/extra/add", {"name": "banana", "note": ""}).status_code == 303
    current = get_version(client)
    assert current != previous
    previous = current

    assert post(client, "/shopping/check", {"name": "apple", "checked": "1"}).status_code == 303
    current = get_version(client)
    assert current != previous
    previous = current
    with open_store(db_path) as store:
        assert checked_keys(store) == {"apple"}

    text = client.get("/shopping").text
    assert "shopping-item shopping-extra is-checked" in text
    assert "line-through" in text
    assert text.index('data-name="banana"') < text.index('data-name="apple"')

    assert post(client, "/shopping/check", {"name": "apple", "checked": "0"}).status_code == 303
    text = client.get("/shopping").text
    assert text.index('data-name="apple"') < text.index('data-name="banana"')

    assert post(client, "/shopping/check", {"name": "apple", "checked": "1"}).status_code == 303
    assert post(client, "/shopping/checked/clear").status_code == 303
    current = get_version(client)
    assert current != previous
    with open_store(db_path) as store:
        assert checked_keys(store) == set()

    assert post(client, "/shopping/aisle", {"name": "apple", "aisle": "Household"}).status_code == 303
    text = client.get("/shopping").text
    assert 'data-aisle="Household"' in text
    assert post(client, "/shopping/aisle", {"name": "apple", "aisle": "Nowhere"}).status_code == 400

    assert post(client, "/shopping/extra/remove", {"name": "apple"}).status_code == 303
    assert 'data-name="apple"' not in client.get("/shopping").text

    assert post(client, "/shopping/check", {"name": "banana", "checked": "1"}).status_code == 303
    assert post(client, "/shopping/clear").status_code == 303
    with open_store(db_path) as store:
        assert list_extras(store) == []
        assert checked_keys(store) == set()
    assert "banana" not in client.get("/shopping").text


def test_page_version_polling_csrf_and_script(tmp_path):
    client, _db_path = make_client(tmp_path)
    assert post(client, "/shopping/extra/add", {"name": "apple", "note": ""}).status_code == 303
    current_version = get_version(client)
    text = client.get("/shopping").text

    assert f'data-version="{current_version}"' in text
    assert "/shopping/version" in text
    assert "10000" in text

    for attrs, body in re.findall(r"<form\b([^>]*)>(.*?)</form>", text, re.S | re.I):
        if 'action="/shopping' in attrs:
            assert "csrf_token" in body

    scripts = [
        script.strip()
        for script in re.findall(r"<script\b[^>]*>(.*?)</script>", text, re.S | re.I)
        if script.strip()
    ]
    assert scripts
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available")
    script_path = tmp_path / "shopping.js"
    script_path.write_text("\n".join(scripts), encoding="utf-8")
    result = subprocess.run(
        [node, "--check", str(script_path)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
