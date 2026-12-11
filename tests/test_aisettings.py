import stat
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from recipeinator import aisettings
from recipeinator.web import create_app


def _client(tmp_path):
    app = create_app(tmp_path / "r.db")
    client = TestClient(app)
    client.headers["x-csrf-token"] = app.state.csrf_token
    return client


def test_key_is_kept_in_an_owner_only_file_and_never_shown(tmp_path, monkeypatch):
    monkeypatch.setattr(aisettings, "check", lambda provider: "Connected.")
    client = _client(tmp_path)
    page = client.post("/settings/ai", data={
        "base_url": "https://service.example/v1", "model": "m1", "key": "sk-secret-123", "name": "Cloud"})
    assert page.status_code == 200 and "sk-secret-123" not in page.text
    assert "sk-secret-123" not in client.get("/settings/ai").text
    stored = tmp_path / aisettings.FILENAME
    assert stat.S_IMODE(stored.stat().st_mode) == 0o600
    assert b"sk-secret-123" not in (tmp_path / "r.db").read_bytes()


def test_added_local_model_is_used_at_once_and_can_be_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(aisettings, "check", lambda provider: "Connected.")
    client = _client(tmp_path)
    assert "Answered by" not in client.get("/ask").text
    client.post("/settings/ai", data={"base_url": "http://127.0.0.1:1234/v1", "model": "gemma", "name": "Home"})
    assert "Answered by Home" in client.get("/ask").text
    assert "Home (" in client.get("/import/photo").text
    client.post("/settings/ai/home/remove")
    assert "Answered by" not in client.get("/ask").text


def test_key_over_plain_http_to_the_internet_is_refused(tmp_path):
    with pytest.raises(ValueError):
        aisettings.add(tmp_path / "r.db", name="", base_url="http://service.example/v1", model="m", key="sk-1")


@pytest.mark.parametrize("headers", [{"cf-connecting-ip": "203.0.113.5"}, {"x-forwarded-for": "203.0.113.5"}])
def test_a_public_copy_without_a_password_cannot_change_models(tmp_path, headers):
    client = _client(tmp_path)
    reply = client.post("/settings/ai", data={"base_url": "http://127.0.0.1:1/v1", "model": "m"}, headers=headers)
    assert reply.status_code == 403
    assert not (tmp_path / aisettings.FILENAME).exists()


def test_switch_turns_setup_off(tmp_path, monkeypatch):
    monkeypatch.setenv("RECIPEINATOR_AI_SETUP", "off")
    client = _client(tmp_path)
    assert client.post("/settings/ai", data={"base_url": "http://127.0.0.1:1/v1", "model": "m"}).status_code == 403


def test_check_names_the_models_the_server_has(tmp_path):
    provider = aisettings.add(tmp_path / "r.db", name="", base_url="http://127.0.0.1:1234/v1", model="wrong", key="")
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"data": [{"id": "gemma"}]}))
    assert "It has: gemma" in aisettings.check(provider, transport)


def test_the_first_computer_that_answers_is_used(monkeypatch):
    from recipeinator.ai_providers import ProviderConfig

    asleep, awake, other = (ProviderConfig(id=n, label=n, base_url=f"http://{n}.lan/v1", model="m") for n in "abc")
    monkeypatch.setattr(aisettings, "answers", lambda provider: provider.id != "a")
    assert aisettings.first_awake([asleep, awake, other]).id == "b"
    assert aisettings.first_awake([asleep]) is None
