import pytest
from fastapi.testclient import TestClient

from recipeinator import activity, agent_ops, assistant, auth
from recipeinator.store import SCHEMA_VERSION, open_store
from recipeinator.web import create_app


def test_schema_has_the_activity_migration():
    assert SCHEMA_VERSION >= 11


def test_write_op_is_logged_with_actor(tmp_path):
    with open_store(tmp_path / "r.db") as store:
        agent_ops.call(store, "shopping_add_item", {"name": "milk"}, channel="api", actor="phone")
        [row] = activity.recent(store)
    assert row.actor == "phone"
    assert row.channel == "api"
    assert row.operation == "shopping_add_item"
    assert "milk" in row.summary
    assert row.ok is True


def test_read_op_is_not_logged(tmp_path):
    with open_store(tmp_path / "r.db") as store:
        agent_ops.call(store, "get_shopping_list", {}, channel="api", actor="phone")
        assert activity.recent(store) == []


def test_call_without_channel_logs_nothing(tmp_path):
    with open_store(tmp_path / "r.db") as store:
        agent_ops.call(store, "shopping_add_item", {"name": "milk"})
        assert activity.recent(store) == []


def test_failed_write_is_logged_as_failed(tmp_path):
    with open_store(tmp_path / "r.db") as store:
        with pytest.raises(agent_ops.OpError):
            agent_ops.call(store, "plan_add", {"day": "not-a-day", "recipe_id": "x"}, channel="mcp")
        [row] = activity.recent(store)
    assert row.ok is False
    assert row.operation == "plan_add"


def test_log_is_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(activity, "MAX_ROWS", 5)
    with open_store(tmp_path / "r.db") as store:
        for number in range(8):
            activity.record(store, channel="api", actor="", operation="op", arguments={"n": number}, ok=True)
        rows = activity.recent(store)
    assert [row.summary for row in rows] == [f"n={n}" for n in (7, 6, 5, 4, 3)]


def test_summary_is_truncated(tmp_path):
    with open_store(tmp_path / "r.db") as store:
        activity.record(store, channel="api", actor="", operation="op", arguments={"a": "x" * 500}, ok=True)
        [row] = activity.recent(store)
    assert len(row.summary) <= 200


def test_api_call_logs_token_name(tmp_path):
    path = tmp_path / "r.db"
    with open_store(path) as store:
        secret = auth.create_token(store, "kitchen-shortcut", "write")
    client = TestClient(create_app(db_path=path))
    reply = client.post(
        "/api/v1/call/shopping_add_item", json={"name": "milk"},
        headers={"authorization": f"Bearer {secret}"},
    )
    assert reply.status_code == 200
    page = client.get("/activity")
    assert "kitchen-shortcut" in page.text
    assert "shopping_add_item" in page.text


def test_mcp_tools_call_logs_channel_mcp(tmp_path):
    path = tmp_path / "r.db"
    with open_store(path) as store:
        secret = auth.create_token(store, "bot", "write")
    client = TestClient(create_app(db_path=path))
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "shopping_add_item", "arguments": {"name": "eggs"}}}
    client.post("/api/mcp", json=body, headers={"authorization": f"Bearer {secret}"})
    with open_store(path) as store:
        [row] = activity.recent(store)
    assert row.channel == "mcp"
    assert row.actor == "bot"
    assert "eggs" in row.summary


def test_assistant_quick_logs_channel_assistant(tmp_path):
    with open_store(tmp_path / "r.db") as store:
        assistant.quick(store, "next")
        rows = activity.recent(store)
    assert rows
    assert rows[0].channel == "assistant"


def test_activity_page_empty_state(tmp_path):
    client = TestClient(create_app(db_path=tmp_path / "r.db"))
    assert "No agent changes yet." in client.get("/activity").text


def test_activity_page_lists_newest_first(tmp_path):
    path = tmp_path / "r.db"
    with open_store(path) as store:
        agent_ops.call(store, "shopping_add_item", {"name": "firstitem"}, channel="api")
        agent_ops.call(store, "shopping_add_item", {"name": "seconditem"}, channel="api")
    text = TestClient(create_app(db_path=path)).get("/activity").text
    assert text.index("seconditem") < text.index("firstitem")


def test_failed_rows_get_failed_class(tmp_path):
    path = tmp_path / "r.db"
    with open_store(path) as store:
        activity.record(store, channel="api", actor="", operation="op", arguments={}, ok=False)
    assert "activity-failed" in TestClient(create_app(db_path=path)).get("/activity").text


def test_guest_details_hidden_when_guests_off(tmp_path, monkeypatch):
    path = tmp_path / "r.db"
    with open_store(path) as store:
        activity.record(store, channel="api", actor="", operation="add_guest_allergy",
                        arguments={"allergy": "peanut"}, ok=True)
    monkeypatch.setenv("RECIPEINATOR_GUESTS", "off")
    text = TestClient(create_app(db_path=path)).get("/activity").text
    assert "peanut" not in text
    assert "(hidden)" in text
