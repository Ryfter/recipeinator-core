"""Tests for the altitude-hook parcel: config, app, serve, and prompt hooks."""

from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from recipeinator import cli, elevation
from recipeinator.config import Config, ConfigError, load_config
from recipeinator.store import open_store
from recipeinator.web import create_app


@pytest.fixture(autouse=True)
def _clean_home_zip_env(monkeypatch):
    monkeypatch.delenv("RECIPEINATOR_HOME_ZIP", raising=False)
    yield


def _table():
    return elevation._load_table()


def _known_entry(*, leading_zero=False, min_feet=1, max_feet=None):
    table = _table()
    for code in sorted(table):
        raw = table[code]
        feet = max(0, min(elevation.MAX_FEET, raw))
        if leading_zero and not code.startswith("0"):
            continue
        if min_feet <= feet and (max_feet is None or feet <= max_feet):
            return code, feet, raw
    raise AssertionError("no suitable zip in bundled table")


def _unknown_zip():
    table = _table()
    for number in range(10**6):
        code = f"{number:05d}"
        if code not in table:
            return code
    raise AssertionError("no unknown zip found")


def _expected_feet(raw):
    return max(0, min(elevation.MAX_FEET, raw))


def _write_config(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _markdown():
    return """# Altitude Test Soup

## Recipe Info

| Field | Value |
|---|---|
| Recipe ID | altitude-test-soup |
| Servings | 4 |
| Prep time | 10 minutes |
| Cook time | 20 minutes |
| Total time | 30 minutes |
| Category | Soup |
| Difficulty | Easy |

## Ingredient List

| Amount | Unit | Ingredient | Preparation |
|---:|---|---|---|
| 1 | cup | flour | |
| 2 | cups | water | |

## Instructions

1. Stir the flour and water together.
2. Simmer gently for 20 minutes.

## Notes

Changes from the original: none.
"""


def _client(tmp_path, home_zip=None):
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as store:
        problems = store.add_markdown(_markdown())
    assert not problems, problems
    app = create_app(db_path, home_zip=home_zip)
    return TestClient(app), app


def test_normalize_zip_accepts_plain_plus_four_and_spaces():
    code, _, _ = _known_entry(leading_zero=True)
    assert elevation.normalize_zip(code) == code
    assert elevation.normalize_zip(f"  {code}  ") == code
    assert elevation.normalize_zip(f"{code}-1234") == code
    assert code.startswith("0")


@pytest.mark.parametrize("raw", ["", "   ", "bad-code", "abcde"])
def test_normalize_zip_rejects_bad_values_without_echoing(raw):
    with pytest.raises(ValueError) as excinfo:
        elevation.normalize_zip(raw)
    if raw.strip():
        assert raw not in str(excinfo.value)


def test_normalize_zip_rejects_wrong_lengths_without_echoing():
    code, _, _ = _known_entry()
    for raw in (code[:-1], code + "9", code[:3] + "-" + code[3:], f"{code}-123"):
        with pytest.raises(ValueError) as excinfo:
            elevation.normalize_zip(raw)
        assert raw not in str(excinfo.value)


def test_lookup_elevation_matches_table_and_clamps_low():
    code, feet, _ = _known_entry(min_feet=1_001, max_feet=9_999)
    assert elevation.lookup_elevation(code) == feet
    assert elevation.lookup_elevation(f"{code}-1234") == feet

    table = _table()
    negative = next((c for c in sorted(table) if table[c] < 0), None)
    assert negative is not None
    assert elevation.lookup_elevation(negative) == 0


def test_lookup_elevation_clamps_high(monkeypatch):
    code = _unknown_zip()
    monkeypatch.setattr(elevation, "_load_table", lambda: {code: 99_999})
    assert elevation.lookup_elevation(code) == elevation.MAX_FEET


def test_lookup_elevation_unknown_returns_none_and_bad_raises():
    code = _unknown_zip()
    assert elevation.lookup_elevation(code) is None
    with pytest.raises(ValueError) as excinfo:
        elevation.lookup_elevation("bad-code")
    assert "bad-code" not in str(excinfo.value)


def test_table_size_and_credit():
    assert elevation.table_size() == len(_table())
    assert elevation.table_size() > 30_000
    assert "Census Bureau" in elevation.CREDIT
    assert "ETOPO 2022" in elevation.CREDIT


def test_choose_elevation_manual_wins():
    code, _, _ = _known_entry()
    choice = elevation.choose_elevation(5_280, code)
    assert choice.elevation_ft == 5_280
    assert choice.source == "manual"
    assert choice.message is None


def test_choose_elevation_without_zip():
    choice = elevation.choose_elevation(None, None)
    assert choice.elevation_ft is None
    assert choice.source == "none"
    assert choice.message is not None
    assert "Please enter an elevation in feet" in choice.message
    assert "home_zip" in choice.message


def test_choose_elevation_unknown_saved_zip_message_hides_zip():
    code = _unknown_zip()
    choice = elevation.choose_elevation(None, code)
    assert choice.elevation_ft is None
    assert choice.source == "none"
    assert choice.message is not None
    assert "not in the bundled table" in choice.message
    assert code not in choice.message


def test_choose_elevation_from_saved_zip_message_hides_zip():
    code, feet, _ = _known_entry(min_feet=1_001, max_feet=9_999)
    choice = elevation.choose_elevation(None, f"{code}-1234")
    assert choice.elevation_ft == feet
    assert choice.source == "zip"
    assert choice.message is not None
    assert f"{feet:,}" in choice.message
    assert code not in choice.message


def test_config_home_zip_from_file_plus_four_and_repr(tmp_path):
    code, _, _ = _known_entry(leading_zero=True)
    path = _write_config(tmp_path, f'home_zip = "{code}-1234"\n')
    config = load_config(path)
    assert config.home_zip == code
    assert code not in repr(config)
    assert code not in repr(Config(home_zip=code))


def test_config_home_zip_env_override(tmp_path, monkeypatch):
    code, _, _ = _known_entry(min_feet=1_001, max_feet=9_999)
    monkeypatch.setenv("RECIPEINATOR_HOME_ZIP", f"{code}-1234")
    path = _write_config(tmp_path, "")
    config = load_config(path)
    assert config.home_zip == code
    assert code not in repr(config)


def test_config_home_zip_unquoted_integer_is_string_error(tmp_path):
    path = _write_config(tmp_path, "home_zip = 123\n")
    with pytest.raises(ConfigError) as excinfo:
        load_config(path)
    assert "must be a string" in str(excinfo.value)


def test_config_home_zip_invalid_file_value_is_hidden(tmp_path):
    path = _write_config(tmp_path, 'home_zip = "bad-code"\n')
    with pytest.raises(ConfigError) as excinfo:
        load_config(path)
    message = str(excinfo.value)
    assert "config key 'home_zip' must be a 5-digit US zip code in quotes" in message
    assert "bad-code" not in message


def test_config_home_zip_invalid_env_value_is_hidden(tmp_path, monkeypatch):
    monkeypatch.setenv("RECIPEINATOR_HOME_ZIP", "bad-env")
    path = _write_config(tmp_path, "")
    with pytest.raises(ConfigError) as excinfo:
        load_config(path)
    message = str(excinfo.value)
    assert "RECIPEINATOR_HOME_ZIP" in message
    assert "bad-env" not in message


def test_create_app_rejects_bad_home_zip(tmp_path):
    with pytest.raises(ValueError) as excinfo:
        create_app(tmp_path / "recipes.db", home_zip="bad-code")
    assert "bad-code" not in str(excinfo.value)


def test_create_app_keeps_home_zip_out_of_state(tmp_path):
    code, _, _ = _known_entry()
    _, app = _client(tmp_path, home_zip=code)
    state_values = vars(app.state)
    assert "home_zip" not in state_values
    for value in state_values.values():
        if isinstance(value, (str, bytes)):
            assert code not in value


def test_prompt_page_without_home_zip_shows_guidance(tmp_path):
    client, _ = _client(tmp_path)
    response = client.get(
        "/recipes/altitude-test-soup/prompt", params={"kind": "altitude"}
    )
    assert response.status_code == 200
    assert "Please enter an elevation in feet to build an altitude prompt, or save" in response.text
    assert "Or save home_zip in your config file to fill this in from your zip code." in response.text
    assert "zip-code lookup comes later" not in response.text
    assert "ETOPO 2022" in response.text
    assert "Census Bureau" in response.text


def test_prompt_page_uses_saved_zip_when_elevation_blank(tmp_path):
    code, feet, _ = _known_entry(min_feet=1_001, max_feet=9_999)
    client, _ = _client(tmp_path, home_zip=f"{code}-1234")
    response = client.get(
        "/recipes/altitude-test-soup/prompt", params={"kind": "altitude"}
    )
    assert response.status_code == 200
    assert f"elevation of {feet:,} feet" in response.text
    assert "looked up from your saved zip code" in response.text
    assert "Leave blank to use your saved zip code." in response.text
    assert "Or save home_zip in your config file" not in response.text
    assert f'value="{feet}"' in response.text
    assert code not in response.text


def test_prompt_page_manual_elevation_wins_over_saved_zip(tmp_path):
    code, _, _ = _known_entry()
    client, _ = _client(tmp_path, home_zip=code)
    response = client.get(
        "/recipes/altitude-test-soup/prompt",
        params={"kind": "altitude", "elevation": "100"},
    )
    assert response.status_code == 200
    assert "elevation of 100 feet" in response.text
    assert "looked up from your saved zip code" not in response.text
    assert code not in response.text


def test_prompt_page_unknown_saved_zip_shows_missing_message(tmp_path):
    code = _unknown_zip()
    client, _ = _client(tmp_path, home_zip=code)
    response = client.get(
        "/recipes/altitude-test-soup/prompt", params={"kind": "altitude"}
    )
    assert response.status_code == 200
    assert "not in the bundled table" in response.text
    assert 'id="prompt-text"' not in response.text
    assert code not in response.text


def test_serve_passes_home_zip_without_printing_it(tmp_path, monkeypatch, capsys):
    code, _, _ = _known_entry(min_feet=1_001, max_feet=9_999)
    config_path = _write_config(tmp_path, f'home_zip = "{code}"\n')
    captured = {}

    def fake_create_app(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return SimpleNamespace(state=SimpleNamespace(media_dir=tmp_path / "media"))

    fake_uvicorn = ModuleType("uvicorn")
    fake_uvicorn.run = lambda *args, **kwargs: None
    monkeypatch.setattr("recipeinator.web.create_app", fake_create_app)
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)

    result = cli.main(
        [
            "serve",
            "--db",
            str(tmp_path / "recipes.db"),
            "--config",
            str(config_path),
        ]
    )
    assert result == 0
    assert captured["kwargs"]["home_zip"] == code
    output = capsys.readouterr()
    combined = output.out + output.err
    assert "Altitude: elevation from saved zip code" in combined
    assert code not in combined
