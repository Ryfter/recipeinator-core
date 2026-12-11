import re
import time

import pytest
from fastapi.testclient import TestClient

from recipeinator import aisettings
from recipeinator.ai_providers import ProviderConfig
from recipeinator.aisettings import awake_map, clear_probe_cache, pick
from recipeinator.store import open_store
from recipeinator.web import create_app


@pytest.fixture(autouse=True)
def _fresh_cache():
    clear_probe_cache()
    yield
    clear_probe_cache()


def provider(name: str) -> ProviderConfig:
    return ProviderConfig(id=name, label=name.upper(), base_url=f"http://{name}.lan/v1", model="m")


def only(*awake: str):
    return lambda p: p.id in awake


def test_pick_prefers_the_saved_model_when_awake():
    found = pick([provider("a"), provider("b"), provider("c")], "b", probe=only("a", "b", "c"))
    assert found is not None and found.id == "b"


def test_pick_falls_back_to_first_awake_in_order():
    found = pick([provider("a"), provider("b"), provider("c")], "a", probe=only("b", "c"))
    assert found is not None and found.id == "b"


def test_pick_returns_none_when_all_asleep():
    assert pick([provider("a"), provider("b")], "a", probe=only()) is None
    assert pick([]) is None


def test_pick_probes_in_parallel():
    def slow(_p):
        time.sleep(0.3)
        return False

    started = time.monotonic()
    result = awake_map([provider("a"), provider("b"), provider("c")], probe=slow)
    assert time.monotonic() - started < 0.6
    assert result == {"a": False, "b": False, "c": False}


def test_pick_caches_answers_for_a_minute():
    calls: list[str] = []
    clock = [1000.0]

    def probe(p):
        calls.append(p.id)
        return True

    providers = [provider("a"), provider("b")]
    awake_map(providers, now=lambda: clock[0], probe=probe)
    clock[0] += 10
    awake_map(providers, now=lambda: clock[0], probe=probe)
    assert sorted(calls) == ["a", "b"]
    clock[0] += 51
    awake_map(providers, now=lambda: clock[0], probe=probe)
    assert sorted(calls) == ["a", "a", "b", "b"]


def test_internet_providers_are_not_probed():
    cloud = ProviderConfig(id="cloud", label="Cloud", base_url="https://api.example.com/v1", model="m")

    def never(_p):
        raise AssertionError("probed a cloud host")

    assert awake_map([cloud], probe=never) == {"cloud": True}


def test_aiplan_defaults_to_awake_model_when_saved_one_sleeps(tmp_path, monkeypatch):
    path = tmp_path / "r.db"
    with open_store(path) as store:
        store.set_setting("ai_plan_provider", "sleepy")
    monkeypatch.setattr(aisettings, "answers", lambda p, transport=None: p.id == "awake")
    client = TestClient(create_app(db_path=path, ai_providers=(provider("sleepy"), provider("awake"))))
    page = client.get("/plan/ai")
    assert page.status_code == 200
    selected = re.findall(r'<option value="([^"]+)" selected', page.text)
    assert selected == ["awake"]
    assert "(asleep)" in page.text


def test_ask_says_all_computers_are_off(tmp_path, monkeypatch):
    path = tmp_path / "r.db"
    with open_store(path):
        pass
    monkeypatch.setattr(aisettings, "answers", lambda p, transport=None: False)
    client = TestClient(create_app(db_path=path, ai_providers=(provider("a"), provider("b"))))
    page = client.get("/ask")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    reply = client.post("/ask", data={"csrf_token": token, "text": "what is for dinner"}).json()["reply"]
    assert "switched on" in reply
