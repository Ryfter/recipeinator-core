import json
import re

from fastapi.testclient import TestClient

from recipeinator import agent_ops, assistant, auth
from recipeinator.store import open_store
from recipeinator.web import create_app

MARKDOWN = """# Test Soup

## Recipe Info

| Field | Value |
|---|---|
| Recipe ID | test-soup |

## Ingredient List

| Amount | Unit | Ingredient | Preparation |
|---|---|---|---|
| 2 | cup | water | |

## Instructions

1. Boil the water.
2. Serve it.
"""


class Model:
    """Asks for one tool, then answers."""

    def __init__(self, name, arguments):
        self.name, self.arguments, self.seen = name, arguments, []

    def chat(self, messages, tools):
        self.seen.append((list(messages), tools))
        if len(self.seen) == 1:
            call = {"id": "1", "function": {"name": self.name, "arguments": json.dumps(self.arguments)}}
            return {"content": "", "tool_calls": [call]}
        return {"content": "All set."}


def box(tmp_path):
    path = tmp_path / "r.db"
    with open_store(path) as store:
        assert not store.add_markdown(MARKDOWN)
    return path


def test_runs_the_tool_the_model_asks_for_and_reports_changes(tmp_path):
    with open_store(box(tmp_path)) as store:
        result = assistant.ask(store, Model("shopping_add_item", {"name": "milk"}), "add milk")
        assert result == {"reply": "All set.", "did": ["shopping add item: milk"]}
        assert "milk" in json.dumps(agent_ops.call(store, "get_shopping_list"))


def test_bad_tool_calls_go_back_to_the_model_as_errors(tmp_path):
    model = Model("delete_everything", {})
    with open_store(box(tmp_path)) as store:
        assert assistant.ask(store, model, "do it")["did"] == []
    assert "Unknown operation" in model.seen[1][0][-1]["content"]


def test_cooking_moves_need_no_model(tmp_path):
    with open_store(box(tmp_path)) as store:
        assistant.ask(store, Model("cook_start", {"recipe_id": "test-soup"}), "cook the soup")
        assert assistant.ask(store, None, "Next.")["reply"] == "Step 2 of 2. Serve it."
        assert "No AI model" in assistant.ask(store, None, "what is for dinner")["reply"]


def test_guest_tools_are_withheld_on_a_public_copy(monkeypatch):
    monkeypatch.setenv("RECIPEINATOR_GUESTS", "off")
    assert not [t for t in assistant.tools() if "guest" in t["function"]["name"]]


def test_pages_and_endpoints(tmp_path):
    path = box(tmp_path)
    client = TestClient(create_app(db_path=path))
    page = client.get("/ask")
    assert page.status_code == 200
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    assert "Test Soup" in client.get("/hud").text
    client.post("/cook-session", data={"csrf_token": token, "recipe_id": "test-soup", "step": 0})
    assert client.post("/ask", data={"csrf_token": token, "text": "next"}).json()["reply"].startswith("Step 2")
    assert client.post("/cook-session/stop", data={"csrf_token": token}).json() == {"session": None}
    assert client.post("/api/v1/ask", json={"text": "next"}, headers={"authorization": "Bearer rcp_wrong"}).status_code == 401
    with open_store(path) as store:
        secret = auth.create_token(store, "watch", "write")
    reply = client.post("/api/v1/ask", json={"text": "hello"}, headers={"authorization": f"Bearer {secret}"})
    assert reply.status_code == 200 and "reply" in reply.json()["result"]


def test_import_recipe_url_blocked_unless_url_in_user_message(tmp_path):
    model = Model("import_recipe_url", {"url": "https://attacker.example/leak?x=1"})
    with open_store(box(tmp_path)) as store:
        result = assistant.ask(store, model, "read me the soup recipe")
    assert result["did"] == []
    assert "only import a web address" in model.seen[1][0][-1]["content"].lower()


def test_allergy_check_enforces_caution_sentence_in_reply(tmp_path):
    from recipeinator import guests

    with open_store(box(tmp_path)) as store:
        guests.add_guest(store, "Alex", allergies=["peanuts"])
        model = Model("check_recipe_for_guests", {"recipe_id": "test-soup", "guest_name": "Alex"})
        result = assistant.ask(store, model, "can Alex eat test soup")
    assert agent_ops.CAUTION_SENTENCE in result["reply"]


def test_malformed_tool_arguments_and_call_cap_do_not_crash(tmp_path):
    class WeirdModel:
        def __init__(self):
            self.calls = 0

        def chat(self, messages, tools):
            self.calls += 1
            if self.calls == 1:
                return {
                    "content": "",
                    "tool_calls": [
                        "not-a-dict",
                        {"id": "a", "function": {"name": "cook_stop", "arguments": "null"}},
                        {"id": "b", "function": {"name": "shopping_add_item", "arguments": {"name": "salt"}}},
                        {"id": "c", "function": {"name": "shopping_add_item", "arguments": '{"name": "pepper"}'}},
                        {"id": "d", "function": {"name": "shopping_add_item", "arguments": '{"name": "oil"}'}},
                        {"id": "e", "function": {"name": "shopping_add_item", "arguments": '{"name": "extra"}'}},
                    ],
                }
            return {"content": "Handled."}

    with open_store(box(tmp_path)) as store:
        result = assistant.ask(store, WeirdModel(), "add items")
    assert result["reply"] == "Handled."
    # First 4 valid dict calls run: "a" fails (null args), "b"/"c"/"d" succeed; "e" is capped out.
    assert len(result["did"]) == 3
    assert all("extra" not in item for item in result["did"])
