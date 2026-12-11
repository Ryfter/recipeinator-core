import pytest

from recipeinator import agent_ops
from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store


@pytest.fixture
def store():
    s = open_store(":memory:")
    recipe = Recipe(title="Bean Pot", recipe_id="bean-pot", info={"Recipe ID": "bean-pot"},
                    ingredients=[Ingredient("2", "cups", "white beans", None)], instructions=["Simmer."])
    assert not s.add_markdown(render_markdown(recipe))
    yield s
    s.close()


def run(store, operation, /, **arguments):
    return agent_ops.call(store, operation, arguments)


def test_find_plan_shop_and_cook(store):
    assert run(store, "search_recipes", ingredient="beans")["recipes"][0]["id"] == "bean-pot"
    assert run(store, "get_recipe", recipe_id="bean-pot")["ingredients"][0]["name"] == "white beans"
    week = run(store, "plan_add", day="2026-03-04", recipe_id="bean-pot")
    assert any(day["recipes"] for day in week["days"])
    assert not any(d["recipes"] for d in run(store, "plan_remove", day="2026-03-04", recipe_id="bean-pot")["days"])
    run(store, "shopping_add_recipe", recipe_id="bean-pot")
    listed = run(store, "shopping_add_item", name="milk", note="2 percent")
    assert listed["ingredients"][0]["name"] == "white beans" and listed["items"][0]["aisle"] == "Dairy and eggs"
    assert run(store, "shopping_check", name="milk")["items"][0]["checked"]
    assert run(store, "shopping_remove", name_or_recipe_id="milk")["items"] == []
    assert run(store, "mark_made", recipe_id="bean-pot")["times_made"] == 1
    assert run(store, "suggest_dinner")["recipe"]["id"] == "bean-pot"
    store.set_setting("pantry_have", "salt\nrice")
    assert run(store, "get_pantry")["on_hand"] == ["salt", "rice"]


@pytest.mark.parametrize("name,arguments", [
    ("nope", {}), ("get_recipe", {}), ("get_recipe", {"recipe_id": "missing"}), ("get_recipe", {"recipe_id": 3}),
    ("get_plan", {"start": "soon"}), ("search_recipes", {"extra": 1}), ("shopping_remove", {"name_or_recipe_id": "x"}),
])
def test_bad_requests(store, name, arguments):
    with pytest.raises(agent_ops.OpError):
        agent_ops.call(store, name, arguments)


def test_agent_add_recipe_note(store):
    result = run(store, "add_recipe_note", recipe_id="bean-pot", note="less salt")
    assert result["id"] == "bean-pot" and result["added"].endswith(": less salt")
    assert "less salt" in store.get("bean-pot").notes
    with pytest.raises(agent_ops.OpError):
        run(store, "add_recipe_note", recipe_id="missing", note="x")


def test_agent_rate_recipe_sets_stars(store):
    result = run(store, "rate_recipe", recipe_id="bean-pot", stars=4)
    assert result["rating"] == 4
    assert run(store, "get_recipe", recipe_id="bean-pot")["info"]["Rating"] == "4"


def test_agent_rate_recipe_flag_down(store):
    assert run(store, "rate_recipe", recipe_id="bean-pot", flag="down")["flag"] == "down"
    assert run(store, "search_recipes", query="bean")["recipes"][0]["flag"] == "down"


def test_agent_rate_recipe_needs_a_change(store):
    with pytest.raises(agent_ops.OpError):
        run(store, "rate_recipe", recipe_id="bean-pot")


def test_agent_rate_recipe_rejects_six_stars(store):
    with pytest.raises(agent_ops.OpError):
        run(store, "rate_recipe", recipe_id="bean-pot", stars=6)


def _fake_import(monkeypatch, title="Lentil Soup", recipe_id="lentil-soup", ok=True, problems=()):
    from recipeinator import webimport

    recipe = Recipe(title=title, recipe_id=recipe_id, info={"Recipe ID": recipe_id},
                    ingredients=[Ingredient("1", "cup", "red lentils", None)], instructions=["Simmer."])
    result = webimport.Result(ok, render_markdown(recipe) if ok else "", title if ok else "", tuple(problems))
    monkeypatch.setattr(webimport, "import_url", lambda url, **kwargs: result)


def test_import_recipe_url_saves_marked_for_review(store, monkeypatch):
    _fake_import(monkeypatch)
    result = run(store, "import_recipe_url", url="https://example.org/soup")
    assert result == {"id": "lentil-soup", "title": "Lentil Soup", "renamed_from": ""}
    row = [r for r in store.list_recipes() if r.recipe_id == "lentil-soup"][0]
    assert row.needs_review


def test_import_recipe_url_reports_failure_without_saving(store, monkeypatch):
    _fake_import(monkeypatch, ok=False, problems=("No recipe was found on that page.",))
    before = len(store.list_recipes())
    with pytest.raises(agent_ops.OpError, match="No recipe was found on that page."):
        run(store, "import_recipe_url", url="https://example.org/none")
    assert len(store.list_recipes()) == before


def test_import_recipe_url_renames_on_duplicate_id(store, monkeypatch):
    _fake_import(monkeypatch, title="Bean Pot", recipe_id="bean-pot")
    result = run(store, "import_recipe_url", url="https://example.org/beans")
    assert result["renamed_from"] == "bean-pot" and result["id"] != "bean-pot"
    assert store.get(result["id"]) is not None and store.get("bean-pot") is not None


def test_import_recipe_url_needs_write_scope(tmp_path):
    from fastapi.testclient import TestClient

    from recipeinator import auth
    from recipeinator.web import create_app

    path = tmp_path / "box.db"
    with open_store(path) as s:
        secret = auth.create_token(s, "t", "read")
    client = TestClient(create_app(db_path=path))
    reply = client.post("/api/v1/call/import_recipe_url", json={"url": "https://example.org/x"},
                        headers={"authorization": f"Bearer {secret}"})
    assert reply.status_code == 403
