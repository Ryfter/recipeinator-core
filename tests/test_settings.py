"""Tests for the Settings page and the saved home zip setting."""

from __future__ import annotations

from pathlib import Path
import re
import sqlite3
from typing import Any

import pytest
from fastapi.testclient import TestClient

from recipeinator.elevation import choose_elevation
from recipeinator.store import MIGRATIONS, SCHEMA_VERSION, open_store
from recipeinator.web import create_app

_RESOLVING_CANDIDATES: tuple[str, ...] = (
    "80202",
    "85001",
    "60601",
    "89101",
    "98101",
    "84102",
    "87101",
    "90012",
    "10001",
    "94102",
    "30301",
    "73301",
    "55401",
    "37201",
)
_NOT_IN_TABLE_CANDIDATES: tuple[str, ...] = (
    "12345",
    "99999",
    "23456",
    "54321",
    "67890",
)


def _resolving_zips() -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    for zip_code in _RESOLVING_CANDIDATES:
        elevation = choose_elevation(None, zip_code).elevation_ft
        if elevation is not None:
            found.append((zip_code, int(elevation)))
    return found


def _pick_resolving() -> tuple[str, int]:
    found = _resolving_zips()
    if not found:
        pytest.skip("no candidate zip resolves to an elevation")
    return found[0]


def _pick_not_in_table(exclude: set[str] | None = None) -> str:
    excluded = exclude or set()
    for zip_code in _NOT_IN_TABLE_CANDIDATES:
        if zip_code in excluded:
            continue
        if choose_elevation(None, zip_code).elevation_ft is None:
            return zip_code
    pytest.skip("no candidate zip is absent from the elevation table")


def _make_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **kwargs: Any
) -> tuple[TestClient, Path, Any]:
    monkeypatch.delenv("RECIPEINATOR_HOME_ZIP", raising=False)
    db_path = tmp_path / "recipes.db"
    app = create_app(db_path, **kwargs)
    return TestClient(app), db_path, app


def _csrf_token(text: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', text)
    assert match is not None
    return match.group(1)


def _get_settings(client: TestClient) -> Any:
    response = client.get("/settings")
    assert response.status_code == 200
    return response


def _post_settings(client: TestClient, data: dict[str, str]) -> Any:
    page = _get_settings(client)
    payload = {"csrf_token": _csrf_token(page.text), **data}
    return client.post("/settings", data=payload, follow_redirects=False)


def test_settings_table_migration_upgrades_existing_database(
    tmp_path: Path,
) -> None:
    assert SCHEMA_VERSION == 10
    db_path = tmp_path / "recipes.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript("\n".join(MIGRATIONS[:-5]))
        conn.execute("PRAGMA user_version = 5")
        conn.commit()
    finally:
        conn.close()
    with open_store(db_path) as st:
        assert st.get_home_zip() is None
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'settings'"
        ).fetchone()
        assert row is not None
    finally:
        conn.close()


def test_store_home_zip_roundtrip_and_invalid_without_echoing(tmp_path: Path) -> None:
    zip_code, _elevation = _pick_resolving()
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as st:
        assert st.get_home_zip() is None
        st.set_home_zip(zip_code)
        assert st.get_home_zip() == zip_code
        assert st.get_setting("home_zip") == zip_code
        marker = "BADZIP9"
        with pytest.raises(ValueError) as exc_info:
            st.set_home_zip(marker)
        assert marker not in str(exc_info.value)
        assert st.get_home_zip() == zip_code
        st.clear_home_zip()
        assert st.get_home_zip() is None


def test_settings_page_shows_saved_zip_and_elevation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zip_code, elevation = _pick_resolving()
    client, db_path, _app = _make_client(tmp_path, monkeypatch)
    home = client.get("/")
    assert home.status_code == 200
    assert 'href="/settings"' in home.text

    posted = _post_settings(client, {"home_zip": zip_code})
    assert posted.status_code == 303
    assert posted.headers["location"] == "/settings"
    with open_store(db_path) as st:
        assert st.get_home_zip() == zip_code

    page = _get_settings(client)
    assert 'href="/settings"' in page.text
    assert f'value="{zip_code}"' in page.text
    assert f"Elevation:" in page.text
    assert str(elevation) in page.text
    assert "saved setting" in page.text


def test_invalid_home_zip_refused_without_echoing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zip_code, _elevation = _pick_resolving()
    client, db_path, _app = _make_client(tmp_path, monkeypatch)
    assert _post_settings(client, {"home_zip": zip_code}).status_code == 303

    marker = "NOZIP!"
    response = _post_settings(client, {"home_zip": marker})
    assert response.status_code == 400
    assert marker not in response.text
    assert "Home zip must be five digits." in response.text
    with open_store(db_path) as st:
        assert st.get_home_zip() == zip_code


def test_saved_zip_not_in_table_is_shown_as_such(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zip_code = _pick_not_in_table()
    client, db_path, _app = _make_client(tmp_path, monkeypatch)
    posted = _post_settings(client, {"home_zip": zip_code})
    assert posted.status_code == 303
    with open_store(db_path) as st:
        assert st.get_home_zip() == zip_code
    page = _get_settings(client)
    assert "zip code is not in the table" in page.text
    assert f'value="{zip_code}"' in page.text


def test_config_zip_fallback_and_saved_precedence_and_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_zip, config_elevation = _pick_resolving()
    saved_zip = _pick_not_in_table({config_zip})
    client, db_path, _app = _make_client(
        tmp_path, monkeypatch, home_zip=config_zip
    )

    page = _get_settings(client)
    assert f'value="{config_zip}"' in page.text
    assert "Elevation:" in page.text
    assert page.text.count(config_zip) == 1
    assert str(config_elevation) in page.text
    assert "config.toml" in page.text

    posted = _post_settings(client, {"home_zip": saved_zip})
    assert posted.status_code == 303
    page = _get_settings(client)
    assert f'value="{saved_zip}"' in page.text
    assert "zip code is not in the table" in page.text
    assert "saved setting" in page.text

    cleared = _post_settings(client, {"action": "clear", "clear": "1"})
    assert cleared.status_code == 303
    with open_store(db_path) as st:
        assert st.get_home_zip() is None
    page = _get_settings(client)
    assert f'value="{config_zip}"' in page.text
    assert "Elevation:" in page.text
    assert page.text.count(config_zip) == 1
    assert "config.toml" in page.text


def test_clear_saved_zip_without_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zip_code, _elevation = _pick_resolving()
    client, db_path, _app = _make_client(tmp_path, monkeypatch)
    assert _post_settings(client, {"home_zip": zip_code}).status_code == 303
    cleared = _post_settings(client, {"action": "clear", "clear": "1"})
    assert cleared.status_code == 303
    with open_store(db_path) as st:
        assert st.get_home_zip() is None
    page = _get_settings(client)
    assert f'value="{zip_code}"' not in page.text
    assert "No home zip is set." in page.text


def test_environment_zip_beats_saved_and_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_zip, env_elevation = _pick_resolving()
    saved_zip = _pick_not_in_table({env_zip})
    monkeypatch.setenv("RECIPEINATOR_HOME_ZIP", env_zip)
    db_path = tmp_path / "recipes.db"
    app = create_app(db_path, home_zip=saved_zip)
    client = TestClient(app)

    page = _get_settings(client)
    assert f'value="{env_zip}"' in page.text

    posted = _post_settings(client, {"home_zip": saved_zip})
    assert posted.status_code == 303
    with open_store(db_path) as st:
        assert st.get_home_zip() == saved_zip

    page = _get_settings(client)
    assert f'value="{env_zip}"' in page.text
    assert "Elevation:" in page.text
    assert page.text.count(env_zip) == 1
    assert str(env_elevation) in page.text
    assert "environment variable" in page.text


def test_rating_style_and_show_pictures_controls_use_existing_cookies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _db_path, _app = _make_client(tmp_path, monkeypatch)
    page = _get_settings(client)
    assert 'action="/preferences/rating-style"' in page.text
    assert 'action="/preferences/pictures"' in page.text
    assert 'name="next" value="/settings"' in page.text

    token = _csrf_token(page.text)
    response = client.post(
        "/preferences/rating-style",
        data={
            "csrf_token": token,
            "next": "/settings",
            "rating_style": "stars",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/settings"
    assert "rating_style=stars" in response.headers.get("set-cookie", "")
    page = _get_settings(client)
    assert "Choose thumbs or stars for recipe ratings." in page.text
    assert 'value="stars" class="rating-style-btn is-active"' in page.text

    token = _csrf_token(page.text)
    response = client.post(
        "/preferences/pictures",
        data={
            "csrf_token": token,
            "next": "/settings",
            "show_pictures": "0",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/settings"
    assert "show_pictures=0" in response.headers.get("set-cookie", "")
    page = _get_settings(client)
    assert "Choose whether recipe pictures are shown." in page.text
    assert 'value="0" class="rating-style-btn is-active"' in page.text

    alias = _post_settings(
        client, {"rating_style": "like", "show_pictures": "1"}
    )
    assert alias.status_code == 303
    page = _get_settings(client)
    assert "Choose thumbs or stars for recipe ratings." in page.text
    assert 'value="like" class="rating-style-btn is-active"' in page.text
    assert "Choose whether recipe pictures are shown." in page.text
    assert 'value="1" class="rating-style-btn is-active"' in page.text


def test_settings_post_requires_csrf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zip_code, _elevation = _pick_resolving()
    client, db_path, _app = _make_client(tmp_path, monkeypatch)
    response = client.post(
        "/settings", data={"home_zip": zip_code}, follow_redirects=False
    )
    assert response.status_code == 403
    with open_store(db_path) as st:
        assert st.get_home_zip() is None
