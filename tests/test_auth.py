import getpass
import hashlib
import io
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from recipeinator import auth
from recipeinator.cli import main as cli_main
from recipeinator.store import MIGRATIONS, SCHEMA_VERSION, open_store
from recipeinator.web import create_app

PASSWORD = "correct-horse-battery-staple"
NEW_PASSWORD = "correct-horse-battery-staple-two"
NOW = 1_700_000_000


def _db(tmp_path):
    return tmp_path / "recipes.db"


def _client(db_path, **kwargs):
    return TestClient(create_app(db_path), **kwargs)


def _csrf(text):
    match = re.search(r'name="csrf_token" value="([^"]+)"', text)
    assert match is not None
    return match.group(1)


def _login(client, password=PASSWORD, next="/", headers=None):
    page = client.get("/login", follow_redirects=False)
    assert page.status_code == 200
    return client.post(
        "/login",
        data={
            "password": password,
            "csrf_token": _csrf(page.text),
            "next": next,
        },
        headers=headers,
        follow_redirects=False,
    )


def _make_enabled(db_path):
    with open_store(db_path) as store:
        auth.set_password(store, PASSWORD)


def test_schema_version_and_old_database_upgrade(tmp_path):
    assert SCHEMA_VERSION == 10
    assert len(MIGRATIONS) == 10

    db_path = _db(tmp_path)
    conn = sqlite3.connect(db_path)
    try:
        for migration in MIGRATIONS[:-2]:
            conn.executescript(migration)
        conn.execute("PRAGMA user_version = 8")
        conn.commit()
    finally:
        conn.close()

    with open_store(db_path) as store:
        version = store._conn.execute("PRAGMA user_version").fetchone()[0]
        tables = {
            row[0]
            for row in store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert version >= 9
    assert {"auth_sessions", "api_tokens"} <= tables


def test_password_storage_and_sessions(tmp_path):
    db_path = _db(tmp_path)
    with open_store(db_path) as store:
        assert not auth.password_enabled(store)
        assert not auth.check_password(store, PASSWORD)
        with pytest.raises(ValueError):
            auth.set_password(store, "short")

        auth.set_password(store, PASSWORD)
        assert auth.password_enabled(store)
        assert auth.check_password(store, PASSWORD)
        assert not auth.check_password(store, PASSWORD + "-wrong")

        stored = store.get_setting(auth.PASSWORD_SETTING)
        assert stored
        assert PASSWORD not in stored

        old_token = auth.create_session(store, NOW)
        session_row = store._conn.execute(
            "SELECT token_hash, expires_at FROM auth_sessions"
        ).fetchone()
        assert session_row[0] == hashlib.sha256(old_token.encode()).hexdigest()
        assert old_token not in session_row[0]
        assert session_row[1] == NOW + auth.SESSION_TTL_SECONDS
        assert auth.session_valid(store, old_token, NOW + 60)

        auth.set_password(store, NEW_PASSWORD)
        assert not auth.session_valid(store, old_token, NOW + 60)
        assert not auth.check_password(store, PASSWORD)
        assert auth.check_password(store, NEW_PASSWORD)

        token = auth.create_session(store, NOW)
        assert auth.session_valid(store, token, NOW + auth.SESSION_TTL_SECONDS - 1)
        assert not auth.session_valid(store, token, NOW + auth.SESSION_TTL_SECONDS + 1)

        token = auth.create_session(store, NOW)
        assert auth.end_session(store, token)
        assert not auth.session_valid(store, token, NOW + 60)

        auth.clear_password(store)
        assert not auth.password_enabled(store)
        assert not auth.check_password(store, NEW_PASSWORD)


def test_api_tokens_and_scopes(tmp_path):
    db_path = _db(tmp_path)
    with open_store(db_path) as store:
        with pytest.raises(ValueError):
            auth.create_token(store, "bad", "owner")

        secret = auth.create_token(store, "mobile", "write")
        assert secret.startswith("rcp_")
        hashes = [
            row[0]
            for row in store._conn.execute("SELECT token_hash FROM api_tokens")
        ]
        assert secret not in hashes
        assert hashlib.sha256(secret.encode()).hexdigest() in hashes

        tokens = auth.list_tokens(store)
        assert len(tokens) == 1
        assert tokens[0].name == "mobile"
        assert tokens[0]["scope"] == "write"
        assert tokens[0].last_used is None

        assert auth.token_scope(store, secret) == "write"
        assert auth.list_tokens(store)[0].last_used
        assert auth.token_scope(store, "rcp-not-a-token") is None
        assert auth.token_scope(store, "not-a-token") is None

        assert auth.allows("admin", "read")
        assert auth.allows("admin", "write")
        assert auth.allows("admin", "admin")
        assert auth.allows("write", "read")
        assert auth.allows("write", "write")
        assert not auth.allows("write", "admin")
        assert auth.allows("read", "read")
        assert not auth.allows("read", "write")
        assert not auth.allows("bogus", "read")
        assert not auth.allows("read", "bogus")

        assert auth.revoke_token(store, tokens[0].id)
        assert auth.token_scope(store, secret) is None
        assert auth.list_tokens(store) == []


def test_cli_password_stdin_and_status(tmp_path, monkeypatch, capsys):
    db_path = _db(tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))

    assert cli_main(["password", "set", "--db", str(db_path), "--stdin"]) == 0
    assert "Password set." in capsys.readouterr().out

    assert cli_main(["password", "status", "--db", str(db_path)]) == 0
    out = capsys.readouterr().out
    assert "enabled: yes" in out

    with open_store(db_path) as store:
        assert auth.check_password(store, PASSWORD)

    assert cli_main(["password", "clear", "--db", str(db_path)]) == 0
    assert "Password cleared." in capsys.readouterr().out
    assert cli_main(["password", "status", "--db", str(db_path)]) == 0
    out = capsys.readouterr().out
    assert "disabled" in out
    assert "no password is set" in out


def test_cli_password_getpass_and_tokens(tmp_path, monkeypatch, capsys):
    db_path = _db(tmp_path)
    answers = iter([PASSWORD, PASSWORD])
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": next(answers))

    assert cli_main(["password", "set", "--db", str(db_path)]) == 0
    capsys.readouterr()

    assert cli_main(["token", "create", "mobile", "--scope", "write", "--db", str(db_path)]) == 0
    secret = capsys.readouterr().out.strip()
    assert secret.startswith("rcp_")
    assert PASSWORD not in secret

    assert cli_main(["token", "list", "--db", str(db_path)]) == 0
    out = capsys.readouterr().out
    assert "mobile" in out
    assert "write" in out
    assert secret not in out
    token_id = int(re.search(r"^(\d+):", out, re.MULTILINE).group(1))

    with open_store(db_path) as store:
        assert auth.token_scope(store, secret) == "write"

    assert cli_main(["token", "revoke", str(token_id), "--db", str(db_path)]) == 0
    capsys.readouterr()
    assert cli_main(["token", "list", "--db", str(db_path)]) == 0
    assert "No tokens." in capsys.readouterr().out


def test_disabled_password_means_no_login_gate(tmp_path):
    client = _client(_db(tmp_path))

    response = client.get("/", follow_redirects=False)
    assert response.status_code == 200

    response = client.get("/settings", follow_redirects=False)
    assert response.status_code == 200
    assert "Log out" not in response.text

    response = client.get("/login", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_enabled_password_redirects_and_login_flow(tmp_path):
    db_path = _db(tmp_path)
    _make_enabled(db_path)
    client = _client(db_path)

    response = client.get("/settings", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/settings"

    login_page = client.get("/login?next=/settings", follow_redirects=False)
    assert login_page.status_code == 200
    assert 'name="password"' in login_page.text
    assert 'name="csrf_token"' in login_page.text
    assert 'name="next" value="/settings"' in login_page.text
    assert PASSWORD not in login_page.text

    token = _csrf(login_page.text)
    response = client.post(
        "/settings",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 401

    response = _login(client, password="wrong-password", next="/settings")
    assert response.status_code == 200
    assert "Incorrect password" in response.text
    assert "wrong-password" not in response.text

    response = _login(client, next="/settings")
    assert response.status_code == 303
    assert response.headers["location"] == "/settings"
    cookie = response.headers["set-cookie"]
    assert "rcp_session=" in cookie
    assert re.search(r"; HttpOnly(?:;|$)", cookie)
    assert re.search(r"; SameSite=lax(?:;|$)", cookie, re.IGNORECASE)
    assert re.search(r"; Path=/(?:;|$)", cookie)
    assert "Max-Age=2592000" in cookie
    assert not re.search(r"; Secure(?:;|$)", cookie)

    response = client.get("/settings", follow_redirects=False)
    assert response.status_code == 200
    assert "Log out" in response.text
    assert PASSWORD not in response.text


def test_login_rejects_open_redirects(tmp_path):
    db_path = _db(tmp_path)
    _make_enabled(db_path)

    for bad_next in (
        "https://example.com/evil",
        "//example.com/evil",
        "///example.com/evil",
        "/\\evil",
        "\\\\evil",
        "",
    ):
        response = _login(_client(db_path), next=bad_next)
        assert response.status_code == 303
        assert response.headers["location"] == "/"

    response = _login(_client(db_path), next="/settings")
    assert response.status_code == 303
    assert response.headers["location"] == "/settings"


def test_login_rate_limit(tmp_path):
    db_path = _db(tmp_path)
    _make_enabled(db_path)
    client = _client(db_path)
    page = client.get("/login", follow_redirects=False)
    token = _csrf(page.text)

    def post(password, headers=None):
        return client.post(
            "/login",
            data={"password": password, "csrf_token": token, "next": "/"},
            headers=headers,
            follow_redirects=False,
        )

    for _ in range(5):
        assert post("wrong-password").status_code == 200

    assert post("wrong-password").status_code == 429
    assert post(PASSWORD).status_code == 429

    response = post("wrong-password", headers={"CF-Connecting-IP": "198.51.100.9"})
    assert response.status_code == 200


def test_logout_ends_session(tmp_path):
    db_path = _db(tmp_path)
    _make_enabled(db_path)
    client = _client(db_path)

    assert _login(client).status_code == 303
    settings = client.get("/settings", follow_redirects=False)
    assert settings.status_code == 200

    response = client.post(
        "/logout",
        data={"csrf_token": _csrf(settings.text)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login"

    response = client.get("/settings", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login?next=")


def test_secure_cookie_rules(tmp_path):
    db_path = _db(tmp_path)
    _make_enabled(db_path)
    app = create_app(db_path)

    https_client = TestClient(app, base_url="https://testserver")
    response = _login(https_client)
    assert re.search(r"; Secure(?:;|$)", response.headers["set-cookie"])

    forwarded_client = TestClient(app, client=("127.0.0.1", 50000))
    response = _login(
        forwarded_client,
        headers={"X-Forwarded-Proto": "https"},
    )
    assert re.search(r"; Secure(?:;|$)", response.headers["set-cookie"])

    plain_client = TestClient(app, client=("127.0.0.1", 50000))
    response = _login(plain_client)
    assert not re.search(r"; Secure(?:;|$)", response.headers["set-cookie"])


def test_api_static_and_manifest_are_not_gated(tmp_path):
    db_path = _db(tmp_path)
    _make_enabled(db_path)
    client = _client(db_path)

    for path in ("/api/nope", "/static/nope.css", "/manifest.webmanifest"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code != 303
        assert "/login" not in response.headers.get("location", "")


def test_docs_are_disabled(tmp_path):
    app = create_app(_db(tmp_path))
    assert app.docs_url is None
    assert app.redoc_url is None
    assert app.openapi_url is None
