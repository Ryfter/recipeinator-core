import json
from datetime import date
from pathlib import Path

import pytest

from recipeinator import agent_ops, shoplist, tossed


class FakeStore:
    def __init__(self) -> None:
        self.values = {}

    def get_setting(self, key, default=""):
        return self.values.get(key, default)

    def set_setting(self, key, value) -> None:
        self.values[key] = value


@pytest.fixture()
def store():
    return FakeStore()


def test_add_trims_and_records_entry(store) -> None:
    entry = tossed.add(store, "  Milk  ", who=" Sam ", reorder=False, note=" sour ", today=date(2026, 1, 2))
    assert entry == {
        "id": 1,
        "item": "Milk",
        "who": "Sam",
        "on": "2026-01-02",
        "reorder": False,
        "note": "sour",
    }
    assert json.loads(store.values["tossed_log"]) == [entry]


def test_add_cuts_text_to_200_characters(store) -> None:
    entry = tossed.add(store, "x" * 250, who="y" * 250, note="z" * 250, today=date(2026, 1, 2))
    assert len(entry["item"]) == 200
    assert len(entry["who"]) == 200
    assert len(entry["note"]) == 200


def test_add_rejects_empty_item(store) -> None:
    with pytest.raises(ValueError):
        tossed.add(store, "   ", today=date(2026, 1, 2))
    assert tossed.entries(store) == []


def test_entries_newest_first_and_ids_increase(store) -> None:
    tossed.add(store, "Milk", today=date(2026, 1, 1))
    tossed.add(store, "Bread", today=date(2026, 1, 2))
    tossed.add(store, "Eggs", today=date(2026, 1, 3))
    entries = tossed.entries(store)
    assert [entry["id"] for entry in entries] == [3, 2, 1]
    assert [entry["item"] for entry in entries] == ["Eggs", "Bread", "Milk"]


def test_reorder_adds_shopping_extra(store) -> None:
    tossed.add(store, "Milk", reorder=True, today=date(2026, 1, 2))
    tossed.add(store, "Bread", reorder=False, today=date(2026, 1, 2))
    assert [extra["name"] for extra in shoplist.list_extras(store)] == ["Milk"]


def test_remove(store) -> None:
    first = tossed.add(store, "Milk", today=date(2026, 1, 1))
    second = tossed.add(store, "Bread", today=date(2026, 1, 2))
    assert tossed.remove(store, str(first["id"])) is True
    assert [entry["id"] for entry in tossed.entries(store)] == [second["id"]]
    assert tossed.remove(store, first["id"]) is False
    assert tossed.remove(store, 999) is False
    assert tossed.remove(store, "nope") is False
    third = tossed.add(store, "Eggs", today=date(2026, 1, 3))
    assert third["id"] == 3


def test_keeps_at_most_newest_500(store) -> None:
    for index in range(505):
        tossed.add(store, f"Item {index}", today=date(2026, 1, 2))
    entries = tossed.entries(store)
    assert len(entries) == 500
    assert entries[0]["item"] == "Item 504"
    assert entries[-1]["item"] == "Item 5"


@pytest.mark.parametrize("raw", ["{broken", "{}", "null", "42", ""])
def test_damaged_json_means_empty(store, raw) -> None:
    store.set_setting("tossed_log", raw)
    assert tossed.entries(store) == []
    assert tossed.frequent(store) == []


def test_add_after_damaged_json(store) -> None:
    store.set_setting("tossed_log", "{broken")
    entry = tossed.add(store, "Milk", today=date(2026, 1, 2))
    assert entry["id"] == 1
    assert tossed.entries(store) == [entry]


def test_frequent_case_insensitive_at_least_twice(store) -> None:
    day = date(2026, 1, 2)
    tossed.add(store, "Milk", today=day)
    tossed.add(store, "bread", today=day)
    tossed.add(store, "milk", today=day)
    tossed.add(store, "Bread", today=day)
    tossed.add(store, "Eggs", today=day)
    assert tossed.frequent(store) == [("bread", 2), ("Milk", 2)]


def test_frequent_most_first(store) -> None:
    day = date(2026, 1, 2)
    for _ in range(3):
        tossed.add(store, "Rice", today=day)
    for _ in range(2):
        tossed.add(store, "Milk", today=day)
    assert tossed.frequent(store) == [("Rice", 3), ("Milk", 2)]


def test_agent_operations_are_registered(store) -> None:
    assert agent_ops.OPERATIONS["log_tossed"][1] == "write"
    assert agent_ops.OPERATIONS["list_tossed"][1] == "read"
    schema = agent_ops.OPERATIONS["log_tossed"][3]
    assert schema["required"] == ["item"]
    assert schema["properties"]["reorder"] == {"type": "boolean"}
    assert "who" in schema["properties"]
    assert "note" in schema["properties"]


def test_agent_log_and_list_tossed(store) -> None:
    result = agent_ops.call(store, "log_tossed", {"item": "Eggs", "who": "Jo", "reorder": True, "note": "cracked"})
    assert result["entry"]["item"] == "Eggs"
    assert result["entry"]["who"] == "Jo"
    assert result["entry"]["reorder"] is True
    listed = agent_ops.call(store, "list_tossed", {})
    assert [entry["item"] for entry in listed["entries"]] == ["Eggs"]
    assert [extra["name"] for extra in shoplist.list_extras(store)] == ["Eggs"]


def test_agent_bad_input(store) -> None:
    with pytest.raises(agent_ops.OpError):
        agent_ops.call(store, "log_tossed", {"item": ""})
    with pytest.raises(agent_ops.OpError):
        agent_ops.log_tossed(store, "   ")
    with pytest.raises(agent_ops.OpError):
        agent_ops.call(store, "log_tossed", {"item": "Milk", "reorder": "yes"})
    with pytest.raises(agent_ops.OpError):
        agent_ops.log_tossed(store, "Milk", reorder="yes")


def test_web_templates_have_tossed_form_and_pantry_link() -> None:
    root = Path(__file__).resolve().parents[1]
    template = (root / "src" / "recipeinator" / "web" / "templates" / "tossed.html").read_text(encoding="utf-8")
    assert 'name="item"' in template
    assert 'name="who"' in template
    assert 'name="note"' in template
    assert 'name="reorder"' in template
    assert "Put it back on the shopping list" in template
    assert "Often thrown out" in template
    assert 'action="/tossed/remove"' in template
    assert 'name="id"' in template
    pantry = (root / "src" / "recipeinator" / "web" / "templates" / "pantry.html").read_text(encoding="utf-8")
    assert 'href="/tossed"' in pantry
    assert ">Tossed log<" in pantry
