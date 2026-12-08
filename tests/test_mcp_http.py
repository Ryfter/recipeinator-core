from fastapi.testclient import TestClient

from recipeinator import auth
from recipeinator.store import open_store
from recipeinator.web import create_app


def test_network_mcp_follows_the_token_scope(tmp_path):
    path = tmp_path / "r.db"
    with open_store(path) as store:
        reader = auth.create_token(store, "reader", "read")
    client = TestClient(create_app(db_path=path))

    def send(method, params=None, token=reader):
        body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
        return client.post("/api/mcp", json=body, headers={"authorization": f"Bearer {token}"})

    assert send("initialize").json()["result"]["serverInfo"]["name"] == "recipeinator"
    names = [tool["name"] for tool in send("tools/list").json()["result"]["tools"]]
    assert "search_recipes" in names and "shopping_add_item" not in names
    assert send("tools/call", {"name": "shopping_add_item", "arguments": {"name": "x"}}).json()["result"]["isError"]
    assert send("ping", token="rcp_wrong").status_code == 401
    note = client.post("/api/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                       headers={"authorization": f"Bearer {reader}"})
    assert note.status_code == 202
