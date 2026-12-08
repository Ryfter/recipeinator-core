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


def test_jpeg_thumbnail_is_not_kept(tmp_path):
    from recipeinator import media

    def segment(marker, payload):
        return bytes([0xFF, marker]) + (len(payload) + 2).to_bytes(2, "big") + payload

    jfif = b"JFIF\x00\x01\x02\x00\x00\x01\x00\x01\x01\x01" + b"OLD"
    data = (
        b"\xff\xd8" + segment(0xE0, jfif) + segment(0xE0, b"JFXX\x00OLDTHUMB")
        + segment(0xC0, b"\x08\x00\x01\x00\x01\x01\x01\x11\x00")
        + segment(0xDA, b"\x01\x01\x00\x00\x3f\x00") + b"\x00\xff\xd9"
    )
    out = media._strip_jpeg(data)[0]
    assert b"OLD" not in out and b"JFIF" in out


def test_login_stops_when_failures_come_from_ever_changing_addresses(tmp_path):
    from recipeinator import auth

    with open_store(tmp_path / "r.db") as store:
        auth.set_password(store, "correct horse battery")
    app = create_app(tmp_path / "r.db")
    client = TestClient(app, client=("127.0.0.1", 1234))
    codes = [
        client.post("/login", data={"password": "wrong", "csrf_token": app.state.csrf_token},
                    headers={"cf-connecting-ip": f"203.0.113.{n}"}).status_code
        for n in range(52)
    ]
    assert codes[0] == 200 and codes[-1] == 429
