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


def test_only_a_named_proxy_network_is_believed(monkeypatch):
    from recipeinator.web.auth_routes import _is_loopback_peer

    assert not _is_loopback_peer("172.18.0.5")
    monkeypatch.setenv("RECIPEINATOR_TRUSTED_PROXY", "172.18.0.0/16")
    assert _is_loopback_peer("172.18.0.5") and not _is_loopback_peer("172.19.0.5")


def _locked_client(tmp_path):
    from fastapi.testclient import TestClient

    from recipeinator import auth
    from recipeinator.store import open_store
    from recipeinator.web import create_app

    db = tmp_path / "r.db"
    with open_store(db) as store:
        auth.set_password(store, "correct horse battery")
    app = create_app(db_path=db)
    return TestClient(app, base_url="http://127.0.0.1")


def test_strangers_cannot_send_big_bodies(tmp_path):
    client = _locked_client(tmp_path)
    big = {"x": "a" * 200_000}
    assert client.post("/login", data=big, headers={"origin": "http://127.0.0.1"}).status_code == 413
    assert client.post("/pantry", data=big, headers={"origin": "http://127.0.0.1"}).status_code == 413


def test_pages_cannot_be_framed(tmp_path):
    client = _locked_client(tmp_path)
    assert client.get("/login").headers["x-frame-options"] == "DENY"


def test_a_crowd_of_failures_slows_login_but_does_not_lock_the_owner(tmp_path, monkeypatch):
    from recipeinator.web import auth_routes

    monkeypatch.setattr(auth_routes, "_FAILURE_LIMIT_ALL", 3)
    monkeypatch.setattr(auth_routes, "_CROWDED_PAUSE_SECONDS", 0)
    client = _locked_client(tmp_path)
    headers = {"origin": "http://127.0.0.1"}
    token = client.get("/login").text.split('name="csrf_token" value="')[1].split('"')[0]
    for number in range(6):
        client.post("/login", data={"password": "wrong", "csrf_token": token}, headers={**headers, "cf-connecting-ip": f"10.0.0.{number}"})
    good = client.post("/login", data={"password": "correct horse battery", "csrf_token": token}, headers=headers, follow_redirects=False)
    assert good.status_code == 303


def test_nat64_addresses_are_judged_by_the_address_inside():
    import ipaddress

    from recipeinator.webimport import _is_public_address

    assert not _is_public_address(ipaddress.ip_address("64:ff9b::7f00:1"))  # 127.0.0.1
    assert not _is_public_address(ipaddress.ip_address("64:ff9b::c0a8:101"))  # 192.168.1.1
    assert _is_public_address(ipaddress.ip_address("64:ff9b::808:808"))  # 8.8.8.8
