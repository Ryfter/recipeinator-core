from types import SimpleNamespace
from typing import Any

import pytest

from recipeinator import agent_ops, guests
from recipeinator.store import SCHEMA_VERSION, open_store


@pytest.fixture()
def store():
    with open_store(":memory:") as opened:
        yield opened


class FakeRecipeStore:
    def __init__(self, real_store: Any, recipe: Any) -> None:
        self._factory_conn = real_store._conn
        self._conn = real_store._conn
        self._transaction = real_store._transaction
        self._recipe = recipe

    def get(self, recipe_id: str) -> Any:
        if recipe_id == "fake-recipe":
            return self._recipe
        return None


def fake_store(real_store: Any) -> FakeRecipeStore:
    recipe = SimpleNamespace(
        title="Fake Dish",
        ingredients=[
            SimpleNamespace(name="butter"),
            SimpleNamespace(name="mushrooms"),
            SimpleNamespace(name="chicken broth"),
        ],
    )
    return FakeRecipeStore(real_store, recipe)


def test_schema_version_is_ten():
    assert SCHEMA_VERSION == 10


def test_add_get_list_update_and_delete_guest(store):
    guest_id = guests.add_guest(
        store, "Sam Rivers", ["peanut", "shellfish"], "mushroom", "Likes rice"
    )
    assert isinstance(guest_id, int)

    guest = guests.get_guest(store, guest_id)
    assert guest is not None
    assert guest.name == "Sam Rivers"
    assert guest["name"] == "Sam Rivers"
    assert guest.allergies == ("peanut", "shellfish")
    assert guest.dislikes == ("mushroom",)
    assert guest.note == "Likes rice"

    listed = guests.list_guests(store)
    assert [item.name for item in listed] == ["Sam Rivers"]

    assert guests.update_guest(
        store, guest_id, "Sam Rivers", ["peanut"], [], "Updated"
    )
    updated = guests.get_guest(store, guest_id)
    assert updated is not None
    assert updated.allergies == ("peanut",)
    assert updated.dislikes == ()
    assert updated.note == "Updated"

    assert guests.delete_guest(store, guest_id)
    assert guests.get_guest(store, guest_id) is None
    assert not guests.delete_guest(store, guest_id)


def test_add_guest_accepts_line_text(store):
    guest_id = guests.add_guest(store, "Jamie Lee", "milk\nsoy", "olives\nmushrooms", "")
    guest = guests.get_guest(store, guest_id)
    assert guest is not None
    assert guest.allergies == ("milk", "soy")
    assert guest.dislikes == ("olives", "mushrooms")


def test_add_guest_validates_name(store):
    with pytest.raises(ValueError):
        guests.add_guest(store, "   ", [], [], "")
    with pytest.raises(ValueError):
        guests.add_guest(store, "x" * 81, [], [], "")


def test_update_missing_guest_returns_false(store):
    assert not guests.update_guest(store, 999, "Nobody Here", [], [], "")


def test_check_recipe(store):
    guest_id = guests.add_guest(store, "Sam Rivers", ["dairy"], ["mushroom"], "")
    other_id = guests.add_guest(store, "Jo Rivers", ["soy"], [], "")
    fake = fake_store(store)

    results = guests.check_recipe(fake, "fake-recipe")
    assert [result["name"] for result in results]
    sam = [result for result in results if result["id"] == guest_id][0]
    assert sam["hits"][0]["ingredient"] == "butter"
    assert sam["hits"][0]["ingredient"] == "butter"
    assert sam["hits"][0].allergy == "dairy"
    assert sam["dislikes_found"] == ["mushroom"]
    assert sam["unsure"] == ["chicken broth"]

    filtered = guests.check_recipe(fake, "fake-recipe", [other_id])
    assert len(filtered) == 1
    assert filtered[0]["name"] == "Jo Rivers"
    assert guests.check_recipe(fake, "fake-recipe", [999]) == []


def test_check_recipe_missing_recipe(store):
    fake = fake_store(store)
    with pytest.raises(KeyError):
        guests.check_recipe(fake, "missing-recipe")


def test_agent_operations(store):
    added = agent_ops.call(
        store,
        "add_guest_allergy",
        {"guest_name": "Sam Rivers", "allergy": "peanut"},
    )
    assert added["guest"]["name"] == "Sam Rivers"
    assert added["guest"]["allergies"] == ["peanut"]

    agent_ops.call(
        store,
        "add_guest_allergy",
        {"guest_name": "sam rivers", "allergy": "soy"},
    )
    listed = agent_ops.call(store, "list_guests", {})
    assert len(listed["guests"]) == 1
    assert listed["guests"][0]["allergies"] == ["peanut", "soy"]


def test_agent_check_recipe_for_guests(store):
    guests.add_guest(store, "Sam Rivers", ["milk"], ["mushroom"], "")
    fake = fake_store(store)
    result = agent_ops.call(
        fake,
        "check_recipe_for_guests",
        {"recipe_id": "fake-recipe", "guest_name": "sam rivers"},
    )
    assert result["caution"] == "This check can miss things. It never means a dish is safe."
    assert result["warnings"] == ["Contains butter: milk"]
    assert result["guests"][0]["unsure"] == ["chicken broth"]
    assert result["guests"][0]["dislikes_found"] == ["mushroom"]


def test_agent_guest_operation_scopes(store):
    assert agent_ops.OPERATIONS["list_guests"][1] == "read"
    assert agent_ops.OPERATIONS["check_recipe_for_guests"][1] == "read"
    assert agent_ops.OPERATIONS["add_guest_allergy"][1] == "write"
    assert "delete_guest" not in agent_ops.OPERATIONS
    assert "remove_guest_allergy" not in agent_ops.OPERATIONS
    assert "remove_allergy" not in agent_ops.OPERATIONS


def test_agent_check_unknown_guest(store):
    fake = fake_store(store)
    with pytest.raises(agent_ops.OpError):
        agent_ops.call(
            fake,
            "check_recipe_for_guests",
            {"recipe_id": "fake-recipe", "guest_name": "Missing Person"},
        )


def test_a_public_copy_can_turn_guest_pages_off(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from recipeinator.web import create_app

    monkeypatch.setenv("RECIPEINATOR_GUESTS", "off")
    client = TestClient(create_app(tmp_path / "r.db"))
    assert client.get("/guests").status_code == 404
    assert 'href="/guests"' not in client.get("/settings").text
