from fastapi.testclient import TestClient

from recipeinator import agent_ops, invites
from recipeinator.store import open_store
from recipeinator.web import create_app


def test_api_stops_reading_an_oversized_body_before_checking_the_token(tmp_path):
    client = TestClient(create_app(tmp_path / "r.db"))
    for path in ("/api/mcp", "/api/v1/call/shopping_list", "/api/v1/ask"):
        reply = client.post(path, content=b"x" * (2 * 1024 * 1024), headers={"authorization": "Bearer nonsense"})
        assert reply.status_code == 413, path


def test_listing_invitations_never_hands_out_the_reply_token(tmp_path, monkeypatch):
    monkeypatch.setattr(invites, "all_invites", lambda store: [{"id": 1, "token": "reply-secret", "recipes": []}])
    with open_store(tmp_path / "r.db") as store:
        assert "reply-secret" not in str(agent_ops.list_invitations(store))


def test_a_non_ascii_csrf_token_is_refused_not_crashed(tmp_path):
    client = TestClient(create_app(tmp_path / "r.db"))
    assert client.post("/settings", data={"csrf_token": "é"}).status_code == 403
