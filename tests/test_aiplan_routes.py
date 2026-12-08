"""Tests for the AI weekly-plan pages."""

from __future__ import annotations

import dataclasses
import inspect
import json
import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi.templating import Jinja2Templates

import recipeinator.web as web_package
import recipeinator.web.aiplan_routes as aiplan_routes_module
import recipeinator.web.mealplan_routes as mealplan_routes_module
from recipeinator.ai_providers import ProviderConfig
from recipeinator.mealplan import parse_plan, week_start
from recipeinator.web.aiplan_routes import register_aiplan_routes
from recipeinator.web.mealplan_routes import register_mealplan_routes

START = date(2025, 1, 6)
START_ISO = START.isoformat()
CSRF = "test-csrf"
TEMPLATES_DIR = Path(web_package.__file__).parent / "templates"


class FakeStore:
    def __init__(self):
        self.recipes = {}
        self.settings = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, recipe_id):
        return self.recipes.get(str(recipe_id))

    def list_recipes(self):
        return list(self.recipes.values())

    def get_setting(self, key, default=None):
        fallback = "" if default is None else default
        return self.settings.get(key, fallback)

    def set_setting(self, key, value):
        self.settings[key] = str(value)


class FakeSupplier:
    def __init__(self, reply="", error=None):
        self.reply = reply
        self.error = error
        self.prompts = []

    def complete(self, prompt):
        self.prompts.append(prompt)
        if self.error is not None:
            raise self.error
        return self.reply


class FakeFactory:
    def __init__(self, supplier):
        self.supplier = supplier
        self.calls = []

    def __call__(self, provider, api_key=None):
        self.calls.append((getattr(provider, "id", None), api_key))
        return self.supplier


@pytest.fixture()
def fake_store(monkeypatch):
    store = FakeStore()
    monkeypatch.setattr(aiplan_routes_module, "open_store", lambda db_path: store)
    monkeypatch.setattr(mealplan_routes_module, "open_store", lambda db_path: store)
    return store


def _fallback(name, annotation=""):
    known = {
        "temperature": 0,
        "timeout": 30,
        "max_tokens": 1000,
        "enabled": True,
        "kind": "chat",
    }
    if name in known:
        return known[name]
    text = str(annotation).casefold()
    if "bool" in text:
        return True
    if "float" in text:
        return 0.0
    if "int" in text:
        return 30
    if "list" in text or "tuple" in text or "sequence" in text:
        return ()
    if "dict" in text:
        return {}
    return ""


def _provider(provider_id, label, url, env=""):
    host = urlparse(url).hostname or ""
    values = {
        "id": provider_id,
        "provider_id": provider_id,
        "label": label,
        "name": label,
        "display_name": label,
        "base_url": url,
        "url": url,
        "endpoint": url,
        "api_base": url,
        "model": "test-model",
        "model_name": "test-model",
        "api_key_env": env,
        "api_key_env_var": env,
        "env_var": env,
        "environment_variable": env,
        "host": host,
        "hostname": host,
    }
    try:
        names = [field.name for field in dataclasses.fields(ProviderConfig)]
    except Exception:
        names = []
    try:
        params = {
            name: param
            for name, param in inspect.signature(ProviderConfig).parameters.items()
            if name != "self"
        }
    except Exception:
        params = {}
    if not names:
        names = list(params)
    kwargs = {}
    for name in names:
        if name in values:
            kwargs[name] = values[name]
        else:
            param = params.get(name)
            if param is None or param.default is inspect.Parameter.empty:
                kwargs[name] = _fallback(name, getattr(param, "annotation", "") if param else "")
    if not kwargs:
        kwargs = {
            "id": provider_id,
            "label": label,
            "base_url": url,
            "model": "test-model",
            "api_key_env": env,
        }
    try:
        return ProviderConfig(**kwargs)
    except Exception:
        attempts = [
            {"id": provider_id, "label": label, "base_url": url, "model": "test-model", "api_key_env": env},
            {"id": provider_id, "label": label, "base_url": url, "model": "test-model"},
            {"id": provider_id, "label": label, "base_url": url},
            {"id": provider_id, "base_url": url, "model": "test-model"},
        ]
        for attempt in attempts:
            try:
                return ProviderConfig(**attempt)
            except Exception:
                continue
        raise


def _local_provider(env=""):
    return _provider("local", "Local AI", "http://127.0.0.1:11434/v1", env)


def _cloud_provider(env=""):
    return _provider("cloud", "Cloud AI", "https://api.example.com/v1", env)


def _add(fake_store, recipe_id, title, rating="up", servings=4, tags=("quick",)):
    recipe = SimpleNamespace(
        recipe_id=recipe_id,
        title=title,
        servings=servings,
        tags=tags,
        last_made=date(2024, 12, 20),
        times_made=2,
        rating=rating,
    )
    fake_store.recipes[recipe_id] = recipe
    return recipe


def _make_client(fake_store, *, providers, factory=None, environ=None, with_plan=False):
    app = FastAPI()
    app.state.csrf_token = CSRF
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    if with_plan:
        register_mealplan_routes(app, templates, db_path="fake.db")
    register_aiplan_routes(
        app,
        templates,
        db_path="fake.db",
        providers=providers,
        supplier_factory=factory,
        environ={} if environ is None else environ,
    )
    return TestClient(app)


def _hidden_value(text, name):
    match = re.search(rf'name="{re.escape(name)}"[^>]*value="([^"]*)"', text)
    return match.group(1) if match else None


def _selected_option(text):
    for tag in re.findall(r"<option\b[^>]*>", text, flags=re.I):
        if "selected" in tag:
            match = re.search(r'value="([^"]*)"', tag)
            return match.group(1) if match else ""
    return None


def _reply(*items):
    return json.dumps(list(items))


def _post_ai(client, **fields):
    data = {"start": START_ISO, "csrf_token": CSRF}
    data.update(fields)
    return client.post("/plan/ai", data=data)


def test_form_with_providers(fake_store):
    fake_store.settings["ai_plan_provider"] = "cloud"
    providers = [
        _local_provider(),
        _provider("lan", "Lan AI", "http://192.168.1.20:11434/v1"),
        _cloud_provider(),
    ]
    client = _make_client(fake_store, providers=providers)
    response = client.get(f"/plan/ai?start={START_ISO}")

    assert response.status_code == 200
    assert "Suggest a week with AI" in response.text
    assert 'name="provider"' in response.text
    assert "(on this computer)" in response.text
    assert "(on your network)" in response.text
    assert "(online)" in response.text
    assert _selected_option(response.text) == "cloud"
    assert 'name="wishes"' in response.text
    assert "Anything to keep in mind? e.g. quick weeknights, use up the chicken" in response.text
    assert _hidden_value(response.text, "start") == START_ISO
    assert _hidden_value(response.text, "csrf_token") == CSRF
    assert "nothing is added until you accept" in response.text


def test_form_without_providers(fake_store):
    client = _make_client(fake_store, providers=[])
    response = client.get(f"/plan/ai?start={START_ISO}")

    assert response.status_code == 200
    assert "[[ai_provider]]" in response.text
    assert 'name="provider"' not in response.text
    assert "nothing is added until you accept" in response.text


def test_bad_date_uses_current_week(fake_store):
    client = _make_client(fake_store, providers=[_local_provider()])
    expected = week_start(date.today()).isoformat()
    response = client.get("/plan/ai?start=bogus")

    assert response.status_code == 200
    assert _hidden_value(response.text, "start") == expected


def test_local_provider_runs_without_warning(fake_store):
    _add(fake_store, "pancakes", "Pancakes", rating="up")
    _add(fake_store, "soup", "Tomato Soup", rating="down")
    supplier = FakeSupplier(_reply({"date": START_ISO, "recipe_id": "pancakes", "reason": "Quick and liked."}))
    factory = FakeFactory(supplier)
    client = _make_client(fake_store, providers=[_local_provider()], factory=factory)

    response = _post_ai(client, provider="local", wishes="quick weeknights")

    assert response.status_code == 200
    assert "Send anyway" not in response.text
    assert len(factory.calls) == 1
    assert len(supplier.prompts) == 1
    assert "Pancakes" in supplier.prompts[0]
    assert "liked" in supplier.prompts[0]
    assert "last made 2024-12-20" in supplier.prompts[0]
    assert "made 2 times" in supplier.prompts[0]
    assert "Pancakes" in response.text
    assert 'href="/recipes/pancakes"' in response.text
    assert "Quick and liked." in response.text
    assert "Add selected to the plan" in response.text
    assert "Try again" in response.text
    assert "checked" in response.text
    assert f'name="proposals" value="{START_ISO}|pancakes"' in response.text
    assert _hidden_value(response.text, "csrf_token") == CSRF
    assert fake_store.settings.get("ai_plan_provider") == "local"


def test_internet_provider_warns_and_does_not_call_until_confirmed(fake_store):
    _add(fake_store, "pancakes", "Pancakes")
    supplier = FakeSupplier(_reply({"date": START_ISO, "recipe_id": "pancakes", "reason": "Easy."}))
    factory = FakeFactory(supplier)
    client = _make_client(fake_store, providers=[_cloud_provider()], factory=factory)

    response = _post_ai(client, provider="cloud", wishes="quick")

    assert response.status_code == 200
    assert factory.calls == []
    assert supplier.prompts == []
    assert "api.example.com" in response.text
    assert "Send anyway" in response.text
    assert "Don't ask again for api.example.com" in response.text
    assert 'name="remember"' in response.text
    assert 'name="confirm_cloud" value="1"' in response.text
    assert f'href="/plan?start={START_ISO}"' in response.text
    assert ">Cancel<" in response.text

    confirmed = _post_ai(client, provider="cloud", wishes="quick", confirm_cloud="1")
    assert confirmed.status_code == 200
    assert len(factory.calls) == 1
    assert "Pancakes" in confirmed.text


def test_remember_stores_host_and_next_request_does_not_warn(fake_store):
    _add(fake_store, "pancakes", "Pancakes")
    supplier = FakeSupplier(_reply({"date": START_ISO, "recipe_id": "pancakes", "reason": "Easy."}))
    factory = FakeFactory(supplier)
    client = _make_client(fake_store, providers=[_cloud_provider()], factory=factory)

    first = _post_ai(client, provider="cloud", wishes="", confirm_cloud="1", remember="1")

    assert first.status_code == 200
    assert "api.example.com" in fake_store.settings.get("ai_plan_cloud_hosts", "")
    assert fake_store.settings.get("ai_plan_cloud_ok") == "1"
    assert len(factory.calls) == 1

    second = _post_ai(client, provider="cloud", wishes="")
    assert second.status_code == 200
    assert "Send anyway" not in second.text
    assert "Pancakes" in second.text
    assert len(factory.calls) == 2


def test_review_lists_valid_and_drops_invalid_with_note(fake_store):
    _add(fake_store, "pancakes", "Pancakes")
    _add(fake_store, "soup", "Tomato Soup", rating="down")
    supplier = FakeSupplier(
        _reply(
            {"date": START_ISO, "recipe_id": "pancakes", "reason": "Keeper."},
            {"date": "2025-01-07", "recipe_id": "forged", "reason": "Nope."},
            {"date": "2025-01-13", "recipe_id": "soup", "reason": "Next week."},
        )
    )
    factory = FakeFactory(supplier)
    client = _make_client(fake_store, providers=[_local_provider()], factory=factory)

    response = _post_ai(client, provider="local", wishes="")

    assert response.status_code == 200
    assert "Pancakes" in response.text
    assert "Keeper." in response.text
    assert "Dropped 1 suggestion that is not a saved recipe." in response.text
    assert "Dropped 1 suggestion that was not in this week." in response.text
    assert "forged" not in response.text


def test_accept_adds_only_selected_and_ignores_forged(fake_store):
    _add(fake_store, "pancakes", "Pancakes")
    _add(fake_store, "soup", "Tomato Soup", rating="down")
    _add(fake_store, "salad", "Green Salad", rating="down")
    client = _make_client(fake_store, providers=[_local_provider()], factory=FakeFactory(FakeSupplier("")))

    response = client.post(
        "/plan/ai/accept",
        data={
            "start": START_ISO,
            "csrf_token": CSRF,
            "proposals": [f"{START_ISO}|pancakes", "2025-01-07|soup", "2025-01-08|forged", "2025-01-20|salad"],
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == f"/plan?start={START_ISO}"
    plan = parse_plan(fake_store.settings.get("meal_plan", ""))
    assert plan == {START_ISO: ["pancakes"], "2025-01-07": ["soup"]}


def test_accept_selected_only_and_nothing_selected(fake_store):
    _add(fake_store, "pancakes", "Pancakes")
    _add(fake_store, "soup", "Tomato Soup", rating="down")
    client = _make_client(fake_store, providers=[_local_provider()], factory=FakeFactory(FakeSupplier("")))

    response = client.post(
        "/plan/ai/accept",
        data={
            "start": START_ISO,
            "csrf_token": CSRF,
            "proposals": [f"{START_ISO}|pancakes", "2025-01-07|soup"],
            "selected": ["2025-01-07|soup"],
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert parse_plan(fake_store.settings.get("meal_plan", "")) == {"2025-01-07": ["soup"]}

    before = fake_store.settings.get("meal_plan", "")
    empty = client.post(
        "/plan/ai/accept",
        data={"start": START_ISO, "csrf_token": CSRF},
        follow_redirects=False,
    )
    assert empty.status_code == 303
    assert empty.headers["location"] == f"/plan?start={START_ISO}"
    assert fake_store.settings.get("meal_plan", "") == before


def test_failure_supplier_shows_friendly_message_with_200(fake_store):
    _add(fake_store, "pancakes", "Pancakes")
    supplier = FakeSupplier(error=RuntimeError("boom"))
    factory = FakeFactory(supplier)
    client = _make_client(fake_store, providers=[_local_provider()], factory=factory)

    response = _post_ai(client, provider="local", wishes="quick")

    assert response.status_code == 200
    assert len(factory.calls) == 1
    assert "Local AI could not be reached." in response.text
    assert "Traceback" not in response.text
    assert "boom" not in response.text
    assert 'name="provider"' in response.text


def test_missing_api_key_sends_nothing(fake_store):
    _add(fake_store, "pancakes", "Pancakes")
    supplier = FakeSupplier(_reply({"date": START_ISO, "recipe_id": "pancakes", "reason": "Easy."}))
    factory = FakeFactory(supplier)
    client = _make_client(
        fake_store,
        providers=[_cloud_provider(env="AI_TEST_KEY")],
        factory=factory,
        environ={},
    )

    response = _post_ai(client, provider="cloud", wishes="", confirm_cloud="1")

    assert response.status_code == 200
    assert factory.calls == []
    assert supplier.prompts == []
    assert "AI_TEST_KEY" in response.text
    assert "is not set" in response.text


def test_unknown_provider_is_400(fake_store):
    factory = FakeFactory(FakeSupplier(""))
    client = _make_client(fake_store, providers=[_local_provider()], factory=factory)

    response = _post_ai(client, provider="missing-id", wishes="")

    assert response.status_code == 400
    assert factory.calls == []


def test_plan_page_has_ai_button(fake_store):
    _add(fake_store, "pancakes", "Pancakes")
    client = _make_client(
        fake_store,
        providers=[_local_provider()],
        factory=FakeFactory(FakeSupplier("")),
        with_plan=True,
    )

    response = client.get(f"/plan?start={START_ISO}")

    assert response.status_code == 200
    assert "Ways to save effort" in response.text
    assert "Suggest a week with AI" in response.text
    assert f'href="/plan/ai?start={START_ISO}"' in response.text
