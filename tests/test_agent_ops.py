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
