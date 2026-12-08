import json

import pytest

from recipeinator import agent_ops, cooksession


class FakeRecipe:
    def __init__(self, recipe_id, title, instructions):
        self.recipe_id = recipe_id
        self.title = title
        self.instructions = instructions


class FakeStore:
    def __init__(self, recipes):
        self.recipes = recipes
        self.settings = {}

    def get(self, recipe_id):
        return self.recipes.get(recipe_id)

    def get_setting(self, key):
        return self.settings.get(key, "")

    def set_setting(self, key, value):
        self.settings[key] = value


def make_store():
    return FakeStore(
        {
            "soup": FakeRecipe(
                "soup",
                "Tomato Soup",
                ["Chop the tomatoes.", "Simmer gently.", "Blend and serve."],
            ),
            "empty": FakeRecipe("empty", "Empty Dish", []),
        }
    )


def test_start_returns_first_step_and_saves_json():
    store = make_store()
    result = cooksession.start(store, "soup")
    assert result == {
        "recipe_id": "soup",
        "title": "Tomato Soup",
        "step": 0,
        "number": 1,
        "total": 3,
        "text": "Chop the tomatoes.",
        "version": 1,
    }
    assert json.loads(store.get_setting("cook_session")) == {
        "recipe_id": "soup",
        "step": 0,
        "version": 1,
    }


def test_move_next_back_repeat_and_version_increases():
    store = make_store()
    cooksession.start(store, "soup")
    assert cooksession.move(store, "next")["step"] == 1
    repeated = cooksession.move(store, "repeat")
    assert repeated["step"] == 1
    assert repeated["text"] == "Simmer gently."
    assert repeated["version"] == 3
    assert cooksession.move(store, "back")["step"] == 0
    assert cooksession.state(store)["version"] == 4


def test_move_integer_clamps_to_steps():
    store = make_store()
    cooksession.start(store, "soup")
    assert cooksession.move(store, 99)["step"] == 2
    assert cooksession.move(store, -5)["step"] == 0
    assert cooksession.move(store, 1)["number"] == 2


def test_start_unknown_recipe_and_no_steps_raise():
    store = make_store()
    with pytest.raises(ValueError):
        cooksession.start(store, "missing")
    with pytest.raises(ValueError):
        cooksession.start(store, "empty")


def test_move_without_session_and_bad_move_raise():
    store = make_store()
    with pytest.raises(ValueError):
        cooksession.move(store, "next")
    cooksession.start(store, "soup")
    with pytest.raises(ValueError):
        cooksession.move(store, "sideways")
    with pytest.raises(ValueError):
        cooksession.move(store, True)


def test_state_none_when_missing_stop_or_damaged():
    store = make_store()
    assert cooksession.state(store) is None
    cooksession.start(store, "soup")
    del store.recipes["soup"]
    assert cooksession.state(store) is None
    store.set_setting("cook_session", "{not json")
    assert cooksession.state(store) is None
    store.recipes["soup"] = FakeRecipe("soup", "Tomato Soup", ["Stir."])
    cooksession.start(store, "soup")
    cooksession.stop(store)
    assert cooksession.state(store) is None
    assert cooksession.state(store) is None


def test_agent_cook_operations():
    store = make_store()
    assert agent_ops.call(store, "cook_current", {}) == {"session": None}
    started = agent_ops.call(store, "cook_start", {"recipe_id": "soup"})
    assert started["session"]["step"] == 0
    assert started["session"]["version"] == 1
    stepped = agent_ops.call(store, "cook_step", {"to": "2"})
    assert stepped["session"]["step"] == 1
    assert stepped["session"]["number"] == 2
    assert stepped["session"]["version"] == 2
    assert agent_ops.call(store, "cook_step", {"to": "next"})["session"]["step"] == 2
    assert agent_ops.call(store, "cook_current", {})["session"]["step"] == 2
    assert agent_ops.call(store, "cook_stop", {}) == {"session": None}
    assert agent_ops.call(store, "cook_current", {}) == {"session": None}


def test_agent_cook_errors_raise_op_error():
    store = make_store()
    with pytest.raises(agent_ops.OpError):
        agent_ops.call(store, "cook_start", {"recipe_id": "missing"})
    cooksession.start(store, "soup")
    with pytest.raises(agent_ops.OpError):
        agent_ops.call(store, "cook_step", {"to": "sideways"})
    with pytest.raises(agent_ops.OpError):
        agent_ops.call(store, "cook_step", {"to": "many steps"})


def test_version_never_goes_backwards():
    from recipeinator import cooksession
    from recipeinator.format import render_markdown
    from recipeinator.model import Ingredient, Recipe
    from recipeinator.store import open_store

    with open_store(":memory:") as store:
        recipe = Recipe(title="Toast", recipe_id="toast", info={"Recipe ID": "toast"},
                        ingredients=[Ingredient("1", "", "bread", None)], instructions=["Slice.", "Toast."])
        assert not store.add_markdown(render_markdown(recipe))
        cooksession.start(store, "toast")
        last = cooksession.move(store, "next")["version"]
        cooksession.stop(store)
        assert cooksession.state(store) is None
        assert cooksession.start(store, "toast")["version"] > last
