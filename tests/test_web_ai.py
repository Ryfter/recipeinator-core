from __future__ import annotations

from html import unescape
from html.parser import HTMLParser
import ipaddress
import re
import socket

import pytest
from fastapi.testclient import TestClient

from recipeinator.ai_providers import ProviderConfig
from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app

_RECIPE_ID = "herb-rice-pilaf"


def _ipv4(*octets: int) -> str:
    return str(ipaddress.IPv4Address(bytes(octets)))


_LOOPBACK = _ipv4(127, 0, 0, 1)


@pytest.fixture(autouse=True)
def _socket_guard(monkeypatch):
    original_connect = socket.socket.connect

    def guarded(self, address):
        if isinstance(address, tuple) and address:
            host = str(address[0])
            try:
                ip = ipaddress.ip_address(host)
            except ValueError:
                ip = None
            if host.lower() == "localhost" or (ip is not None and ip.is_loopback):
                return original_connect(self, address)
            raise AssertionError(f"Non-loopback socket connection attempted: {address!r}")
        return original_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    yield


def _recipe(
    *,
    recipe_id: str = _RECIPE_ID,
    rice_amount: str = "1",
    include_oil: bool = True,
    include_garlic: bool = False,
) -> Recipe:
    ingredients = [
        Ingredient(
            amount=rice_amount,
            unit="cup",
            name="long grain rice",
            preparation="rinsed",
        )
    ]
    if include_oil:
        ingredients.append(
            Ingredient(amount="2", unit="tbsp", name="olive oil", preparation=None)
        )
    if include_garlic:
        ingredients.append(
            Ingredient(amount="1", unit="bulb", name="garlic", preparation="minced")
        )
    return Recipe(
        title="Herb Rice Pilaf",
        recipe_id=recipe_id,
        info={"Recipe ID": recipe_id, "Servings": "4"},
        ingredients=ingredients,
        instructions=["Simmer until the rice is tender."],
        story=None,
        picture=None,
        notes=None,
        source_note=None,
        ingredient_groups={},
        instruction_groups={},
    )


def _variant_reply(
    *,
    rice_amount: str = "2",
    include_oil: bool = True,
    include_garlic: bool = False,
    recommendation: str = "Try the quicker method first.",
) -> str:
    markdown = render_markdown(
        _recipe(
            recipe_id="variant",
            rice_amount=rice_amount,
            include_oil=include_oil,
            include_garlic=include_garlic,
        )
    )
    return f"{recommendation}\n\n```markdown\n{markdown}```\n"


def _providers():
    return (
        ProviderConfig(
            id="local-ai",
            label="Local Studio",
            base_url=f"http://{_LOOPBACK}:1234/v1",
            model="local-model",
            timeout_seconds=5,
        ),
        ProviderConfig(
            id="cloud-ai",
            label="Cloud AI",
            base_url="https://cloud.example.invalid/v1",
            model="cloud-model",
            api_key_env="TEST_CLOUD_AI_KEY",
            timeout_seconds=5,
        ),
    )


class _FakeSupplier:
    def __init__(self, reply):
        self.reply = reply
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply


def _factory(replies, made):
    def factory(provider, api_key):
        supplier = _FakeSupplier(replies[provider.id])
        made.append(
            {
                "provider_id": provider.id,
                "api_key": api_key,
                "supplier": supplier,
            }
        )
        return supplier

    return factory


def _make_client(tmp_path, *, providers=(), factory=None):
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as st:
        problems = st.add_markdown(render_markdown(_recipe()))
        assert not problems
    app = create_app(
        db_path,
        ai_providers=providers,
        ai_supplier_factory=factory,
    )
    return TestClient(app), app, db_path


class _FormParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = []
        self._form = None
        self._textarea = None
        self._button = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "form":
            self._form = {"attrs": values, "inputs": [], "textareas": [], "buttons": []}
        elif self._form is not None and tag == "input":
            self._form["inputs"].append(values)
        elif self._form is not None and tag == "textarea":
            self._textarea = {"attrs": values, "data": ""}
            self._form["textareas"].append(self._textarea)
        elif self._form is not None and tag == "button":
            self._button = {"attrs": values, "data": ""}
            self._form["buttons"].append(self._button)

    def handle_data(self, data):
        if self._textarea is not None:
            self._textarea["data"] += data
        elif self._button is not None:
            self._button["data"] += data

    def handle_endtag(self, tag):
        if tag == "textarea":
            self._textarea = None
        elif tag == "button":
            self._button = None
        elif tag == "form" and self._form is not None:
            self.forms.append(self._form)
            self._form = None


def _parse_forms(html: str):
    parser = _FormParser()
    parser.feed(html)
    return parser.forms


def _find_form(forms, action_fragment: str):
    for form in forms:
        if action_fragment in form["attrs"].get("action", ""):
            return form
    raise AssertionError(f"Form containing {action_fragment!r} not found")


def _form_data(form):
    data = {}

    def add(name, value):
        if not name:
            return
        if name in data:
            current = data[name]
            if isinstance(current, list):
                current.append(value)
            else:
                data[name] = [current, value]
        else:
            data[name] = value

    for item in form["inputs"]:
        name = item.get("name")
        input_type = (item.get("type") or "text").lower()
        if input_type in ("checkbox", "radio") and "checked" not in item:
            continue
        add(name, item.get("value") or "")
    for item in form["textareas"]:
        add(item["attrs"].get("name"), item["data"])
    return data


def _text(html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html)
    return re.sub(r"\s+", " ", unescape(text)).strip()


def _confirm_form(response):
    return _find_form(_parse_forms(response.text), "/ai/run")


def test_ai_routes_off_by_default(tmp_path):
    client, app, _db_path = _make_client(tmp_path)
    csrf_token = app.state.csrf_token

    prompt_response = client.get(
        f"/recipes/{_RECIPE_ID}/prompt?kind=convert&method=grill"
    )
    assert prompt_response.status_code == 200
    assert f"/recipes/{_RECIPE_ID}/ai" not in prompt_response.text

    ai_response = client.get(f"/recipes/{_RECIPE_ID}/ai")
    assert ai_response.status_code == 404
    assert "not configured" in ai_response.text

    run_response = client.post(
        f"/recipes/{_RECIPE_ID}/ai/run",
        data={
            "csrf_token": csrf_token,
            "kind": "convert",
            "method": "grill",
            "provider": "local-ai",
            "confirm_host": f"{_LOOPBACK}:1234",
        },
        follow_redirects=False,
    )
    assert run_response.status_code == 404
    assert "not configured" in run_response.text


def test_selection_and_confirm_pages_do_not_call_supplier(tmp_path, monkeypatch):
    monkeypatch.delenv("TEST_CLOUD_AI_KEY", raising=False)
    made = []
    replies = {
        "local-ai": _variant_reply(),
        "cloud-ai": _variant_reply(recommendation="Cloud recommendation."),
    }
    client, _app, _db_path = _make_client(
        tmp_path,
        providers=_providers(),
        factory=_factory(replies, made),
    )

    selection = client.get(f"/recipes/{_RECIPE_ID}/ai")
    assert selection.status_code == 200
    selection_text = _text(selection.text)
    assert "choose a prompt kind" in selection_text.lower()
    assert 'name="kind"' in selection.text
    assert 'name="provider"' in selection.text
    assert "Local Studio" in selection_text
    assert f"{_LOOPBACK}:1234" in selection_text
    assert 'action="/recipes/herb-rice-pilaf/ai/run"' not in selection.text
    assert made == []

    confirm = client.get(
        f"/recipes/{_RECIPE_ID}/ai?kind=convert&method=grill"
        "&provider=local-ai&provider=cloud-ai"
    )
    assert confirm.status_code == 200
    confirm_text = _text(confirm.text)
    assert (
        f"Local Studio will be sent to {_LOOPBACK}:1234 (this computer)"
        in confirm_text
    )
    assert (
        "Cloud AI will be sent to cloud.example.invalid (the internet)"
        in confirm_text
    )
    assert "local-model" in confirm_text
    assert "cloud-model" in confirm_text
    assert "TEST_CLOUD_AI_KEY is not set" in confirm_text
    assert "Convert the recipe below for a Grill." in confirm_text
    assert "Send to Local Studio and Cloud AI" in confirm_text
    assert made == []

    form = _confirm_form(confirm)
    data = _form_data(form)
    assert data["provider"] == ["local-ai", "cloud-ai"]
    assert data["confirm_host"] == [f"{_LOOPBACK}:1234", "cloud.example.invalid"]
    assert data["csrf_token"]

    unknown = client.get(f"/recipes/{_RECIPE_ID}/ai?provider=missing")
    assert unknown.status_code == 400


def test_confirm_host_mismatch_sends_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_CLOUD_AI_KEY", "invented-key-value")
    made = []
    replies = {"local-ai": _variant_reply(), "cloud-ai": _variant_reply()}
    client, _app, _db_path = _make_client(
        tmp_path,
        providers=_providers(),
        factory=_factory(replies, made),
    )
    confirm = client.get(
        f"/recipes/{_RECIPE_ID}/ai?kind=convert&method=grill&provider=local-ai"
    )
    form = _confirm_form(confirm)
    data = _form_data(form)
    data["confirm_host"] = "wrong.example.invalid"
    data["prompt"] = "tampered prompt text"

    response = client.post(
        form["attrs"]["action"], data=data, follow_redirects=False
    )
    assert response.status_code == 400
    assert "nothing was sent" in response.text
    assert made == []


def test_compare_page_and_save_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_CLOUD_AI_KEY", "invented-key-value")
    made = []
    replies = {
        "local-ai": _variant_reply(
            rice_amount="2",
            include_oil=False,
            include_garlic=True,
            recommendation="Local recommendation text.",
        ),
        "cloud-ai": _variant_reply(
            rice_amount="1",
            include_oil=True,
            recommendation="Cloud recommendation text.",
        ),
    }
    client, _app, db_path = _make_client(
        tmp_path,
        providers=_providers(),
        factory=_factory(replies, made),
    )
    confirm = client.get(
        f"/recipes/{_RECIPE_ID}/ai?kind=convert&method=grill"
        "&provider=local-ai&provider=cloud-ai"
    )
    form = _confirm_form(confirm)
    data = _form_data(form)
    data["prompt"] = "tampered prompt text"

    result = client.post(
        form["attrs"]["action"], data=data, follow_redirects=False
    )
    assert result.status_code == 200
    result_text = _text(result.text)
    assert '<div class="ai-compare">' in result.text
    assert result.text.index('data-provider="local-ai"') < result.text.index(
        'data-provider="cloud-ai"'
    )
    assert "Changed: long grain rice: 1 cup → 2 cup" in result_text
    assert "Removed: olive oil (2 tbsp)" in result_text
    assert "Added: garlic (1 bulb)" in result_text
    assert "No ingredient changes" in result_text
    assert "Local recommendation text." in result_text
    assert "Cloud recommendation text." in result_text
    assert "invented-key-value" not in result.text
    assert "tampered prompt text" not in result_text

    assert len(made) == 2
    for call in made:
        prompts = call["supplier"].prompts
        assert len(prompts) == 1
        assert "tampered prompt text" not in prompts[0]
        assert "Convert the recipe below for a Grill." in prompts[0]

    forms = _parse_forms(result.text)
    save_forms = [
        item for item in forms if item["attrs"].get("action", "").endswith("/variants")
    ]
    assert len(save_forms) == 2

    locations = []
    for save_form in save_forms:
        saved = client.post(
            save_form["attrs"]["action"],
            data=_form_data(save_form),
            follow_redirects=False,
        )
        assert saved.status_code == 303
        locations.append(saved.headers["location"])

    assert locations[0] == f"/recipes/{_RECIPE_ID}-grill"
    assert locations[1] == f"/recipes/{_RECIPE_ID}-grill-2"

    with open_store(db_path) as st:
        first_variant = st.get(f"{_RECIPE_ID}-grill")
        second_variant = st.get(f"{_RECIPE_ID}-grill-2")
    assert first_variant is not None
    assert second_variant is not None
    assert first_variant.title == "Herb Rice Pilaf — Grill"
    assert second_variant.title == "Herb Rice Pilaf — Grill"


def test_error_column_has_no_save_form(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_CLOUD_AI_KEY", "invented-key-value")
    made = []
    replies = {
        "local-ai": RuntimeError("local provider exploded"),
        "cloud-ai": _variant_reply(recommendation="Cloud worked."),
    }
    client, _app, _db_path = _make_client(
        tmp_path,
        providers=_providers(),
        factory=_factory(replies, made),
    )
    confirm = client.get(
        f"/recipes/{_RECIPE_ID}/ai?kind=convert&method=grill"
        "&provider=local-ai&provider=cloud-ai"
    )
    form = _confirm_form(confirm)
    result = client.post(
        form["attrs"]["action"], data=_form_data(form), follow_redirects=False
    )
    assert result.status_code == 200
    result_text = _text(result.text)
    assert "Local Studio failed: local provider exploded" in result_text
    assert "Cloud worked." in result_text

    save_forms = [
        item
        for item in _parse_forms(result.text)
        if item["attrs"].get("action", "").endswith("/variants")
    ]
    assert len(save_forms) == 1


def test_hostile_reply_is_escaped(tmp_path):
    made = []
    replies = {
        "local-ai": _variant_reply(
            recommendation="<script>alert(1)</script> Check carefully."
        )
    }
    client, _app, _db_path = _make_client(
        tmp_path,
        providers=_providers(),
        factory=_factory(replies, made),
    )
    confirm = client.get(
        f"/recipes/{_RECIPE_ID}/ai?kind=convert&method=grill&provider=local-ai"
    )
    form = _confirm_form(confirm)
    result = client.post(
        form["attrs"]["action"], data=_form_data(form), follow_redirects=False
    )
    assert result.status_code == 200
    assert "<script>alert(1)</script>" not in result.text
    assert "&lt;script&gt;alert(1)" in result.text
