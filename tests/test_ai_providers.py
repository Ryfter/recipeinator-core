from __future__ import annotations

import ipaddress
import socket
import threading
import time

import httpx
import pytest

import recipeinator.plugins.ai.openai_compat as openai_module
from recipeinator.ai_providers import (
    ProviderConfig,
    analyse_reply,
    default_supplier_factory,
    host_kind,
    load_providers,
    parse_providers,
    provider_host,
    run_prompt,
)
from recipeinator.config import ConfigError, load_config
from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.plugins.ai import OpenAICompat


def _ip(*octets: int) -> str:
    return ".".join(str(octet) for octet in octets)


_LOOPBACK = _ip(127, 0, 0, 1)
_LOCAL_URL = f"http://{_LOOPBACK}:1234/v1"


@pytest.fixture(autouse=True)
def _no_external_network(monkeypatch):
    original = socket.socket.connect

    def guarded(sock, address):
        host = address[0] if isinstance(address, tuple) else address
        if isinstance(host, str):
            cleaned = host.strip("[]")
            try:
                allowed = ipaddress.ip_address(cleaned).is_loopback
            except ValueError:
                allowed = cleaned == "localhost"
            if not allowed:
                raise AssertionError(f"external network connect blocked: {host!r}")
        return original(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    yield


def _recipe(amount: str, recipe_id: str) -> Recipe:
    return Recipe(
        title="Test Soup",
        recipe_id=recipe_id,
        info={"Recipe ID": recipe_id, "Servings": "4"},
        ingredients=[Ingredient(amount=amount, unit="cup", name="flour", preparation="sifted")],
        instructions=["Mix and bake."],
        story=None,
        picture=None,
        notes=None,
        source_note=None,
        ingredient_groups={},
        instruction_groups={},
    )


def _original() -> Recipe:
    return _recipe("1", "original")


def _variant_markdown() -> str:
    return render_markdown(_recipe("2", "variant"))


def _valid_reply(preamble: str = "Here is the revised recipe.") -> str:
    return preamble + "\n\n```markdown\n" + _variant_markdown().rstrip() + "\n```\n"


def _provider(**overrides) -> ProviderConfig:
    values = {
        "id": "fake-one",
        "label": "Fake One",
        "base_url": _LOCAL_URL,
        "model": "fake-model",
    }
    values.update(overrides)
    return ProviderConfig(**values)


class _FakeSupplier:
    def __init__(self, handler):
        self._handler = handler

    def complete(self, prompt):
        return self._handler(prompt)


class _Factory:
    def __init__(self, handler=None, by_id=None):
        self.calls = []
        self._handler = handler
        self._by = by_id or {}

    def __call__(self, provider, api_key):
        self.calls.append((provider.id, api_key))
        handler = self._by.get(provider.id, self._handler)
        if handler is None:
            handler = lambda prompt: _valid_reply()
        return _FakeSupplier(handler)


def _entry(**overrides):
    entry = {"id": "local-one", "base_url": _LOCAL_URL, "model": "small-model"}
    entry.update(overrides)
    return entry


def test_parse_providers_defaults_and_order():
    providers = parse_providers({"ai_provider": [
        _entry(timeout_seconds=90),
        _entry(id="second", label="Second", base_url="https://provider.example/v1", api_key_env="FAKE_KEY"),
    ]})
    assert [item.id for item in providers] == ["local-one", "second"]
    assert providers[0].label == "local-one"
    assert providers[0].timeout_seconds == 90.0
    assert isinstance(providers[0].timeout_seconds, float)
    assert providers[1].timeout_seconds == 60.0
    assert parse_providers({}) == ()


@pytest.mark.parametrize("data", [
    {"ai_provider": {"id": "x"}},
    {"ai_provider": ["not-a-table"]},
    {"ai_provider": [_entry(id="")]},
    {"ai_provider": [_entry(id="-bad")]},
    {"ai_provider": [_entry(id="Bad")]},
    {"ai_provider": [_entry(id="x" * 33)]},
    {"ai_provider": [_entry(id="dup"), _entry(id="dup")]},
    {"ai_provider": [{k: v for k, v in _entry().items() if k != "model"}]},
])
def test_parse_providers_rejects_invalid_shapes(data):
    with pytest.raises(ConfigError):
        parse_providers(data)


@pytest.mark.parametrize("url", [
    "ftp://provider.example/v1",
    f"http://{_LOOPBACK}:1234/v1?mode=fast",
    f"http://{_LOOPBACK}:1234/v1#part",
    f"http://user:pass@{_LOOPBACK}:1234/v1",
    f"http://provider.example:99999/v1",
    "not a url",
])
def test_parse_providers_rejects_invalid_base_urls(url):
    with pytest.raises(ConfigError):
        parse_providers({"ai_provider": [_entry(base_url=url)]})


@pytest.mark.parametrize("field", ["api_key", "key", "token", "secret", "password"])
def test_parse_providers_forbidden_key_fields_do_not_leak_values(field):
    with pytest.raises(ConfigError) as caught:
        parse_providers({"ai_provider": [_entry(**{field: "invented-secret-value"})]})
    message = str(caught.value)
    assert f"'{field}'" in message
    assert "api_key_env" in message
    assert "invented-secret-value" not in message


def test_parse_providers_unknown_field_and_bad_fields():
    with pytest.raises(ConfigError) as caught:
        parse_providers({"ai_provider": [_entry(modle="invented-model-value")]})
    assert "modle" in str(caught.value)
    assert "invented-model-value" not in str(caught.value)
    with pytest.raises(ConfigError):
        parse_providers({"ai_provider": [_entry(api_key_env="1BAD-NAME")]})
    with pytest.raises(ConfigError):
        parse_providers({"ai_provider": [_entry(label="  ")]})
    for value in [True, "90", 0, -1, 601]:
        with pytest.raises(ConfigError):
            parse_providers({"ai_provider": [_entry(timeout_seconds=value)]})


def test_load_config_skips_provider_tables_and_load_providers(tmp_path, monkeypatch, capsys):
    path = tmp_path / "config.toml"
    path.write_text(
        'ai_supplier = "none"\n\n[[ai_provider]]\nid = "local-one"\n'
        f'base_url = "{_LOCAL_URL}"\nmodel = "small-model"\n',
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.ai_supplier == "none"
    assert "ai_provider" not in capsys.readouterr().err
    assert [item.id for item in load_providers(path)] == ["local-one"]
    monkeypatch.setenv("RECIPEINATOR_CONFIG", str(path))
    assert load_providers()[0].model == "small-model"
    monkeypatch.delenv("RECIPEINATOR_CONFIG", raising=False)
    monkeypatch.setattr("recipeinator.config.default_config_path", lambda: tmp_path / "absent.toml")
    assert load_providers() == ()


def test_provider_timeout_stored_as_float():
    provider = _provider(timeout_seconds=12)
    assert provider.timeout_seconds == 12.0
    assert isinstance(provider.timeout_seconds, float)


@pytest.mark.parametrize("url,expected", [
    (_LOCAL_URL, f"{_LOOPBACK}:1234"),
    ("https://OpenRouter.example.org/api/v1", "openrouter.example.org"),
    ("http://[::1]:8080/v1", "[::1]:8080"),
    ("https://provider.example:8443/v1", "provider.example:8443"),
])
def test_provider_host(url, expected):
    assert provider_host(_provider(base_url=url)) == expected


@pytest.mark.parametrize("host,expected", [
    ("localhost", "local"),
    ("localhost:1234", "local"),
    (_LOOPBACK, "local"),
    (f"{_LOOPBACK}:1234", "local"),
    ("::1", "local"),
    ("[::1]:8080", "local"),
    (_ip(10, 0, 0, 8), "network"),
    (_ip(172, 16, 0, 8), "network"),
    (_ip(192, 168, 1, 8), "network"),
    (_ip(100, 64, 0, 8), "network"),
    ("fd00::8", "network"),
    ("printer.local", "network"),
    ("router.lan", "network"),
    ("host.home.arpa", "network"),
    ("machine.ts.net", "network"),
    (_ip(8, 8, 8, 8), "internet"),
    (_ip(172, 32, 0, 8), "internet"),
    (_ip(100, 128, 0, 8), "internet"),
    ("provider.example", "internet"),
    (_ip(11, 0, 0, 8), "internet"),
])
def test_host_kind(host, expected):
    assert host_kind(host) == expected


def test_analyse_reply_valid_fenced_reply():
    analysis = analyse_reply(_original(), _valid_reply())
    assert analysis.markdown is not None
    assert "# Test Soup" in analysis.markdown
    assert analysis.problems == ()
    assert len(analysis.changes) == 1
    assert "flour" in repr(analysis.changes[0])
    assert analysis.recommendation == "Here is the revised recipe."


def test_analyse_reply_unfenced_recommendation_and_cap():
    analysis = analyse_reply(_original(), "A note before.\n\n" + _variant_markdown())
    assert analysis.markdown is not None
    assert analysis.recommendation == "A note before."
    long_reply = ("x" * 2100) + "\n\n```markdown\n" + _variant_markdown() + "\n```\n"
    capped = analyse_reply(_original(), long_reply)
    assert capped.recommendation is not None
    assert len(capped.recommendation) == 2000


def test_analyse_reply_missing_and_invalid_recipe():
    missing = analyse_reply(_original(), "No recipe here.")
    assert missing.markdown is None
    assert missing.problems == ("No recipe was found in the reply.",)
    assert missing.changes == ()
    invalid = analyse_reply(_original(), "Intro.\n\n```markdown\n# Tiny\n```\n")
    assert invalid.markdown is None
    assert invalid.problems
    assert invalid.changes == ()
    assert invalid.recommendation == "Intro."


def test_run_prompt_success_passes_key_to_factory():
    factory = _Factory()
    provider = _provider(api_key_env="FAKE_TEST_KEY")
    runs = run_prompt(_original(), "prompt", [provider], supplier_factory=factory, environ={"FAKE_TEST_KEY": "test-key-123"})
    assert factory.calls == [("fake-one", "test-key-123")]
    assert runs[0].ok is True
    assert runs[0].error is None
    assert runs[0].markdown is not None
    assert "test-key-123" not in repr(runs[0])


@pytest.mark.parametrize("environ", [{}, {"FAKE_TEST_KEY": ""}])
def test_run_prompt_missing_key_never_calls_factory(environ):
    factory = _Factory()
    provider = _provider(api_key_env="FAKE_TEST_KEY")
    runs = run_prompt(_original(), "prompt", [provider], supplier_factory=factory, environ=environ)
    assert factory.calls == []
    assert runs[0].ok is False
    assert runs[0].timed_out is False
    assert runs[0].error == "The environment variable FAKE_TEST_KEY is not set, so nothing was sent to Fake One."


def test_run_prompt_redacts_key_and_truncates_errors():
    def handler(prompt):
        raise RuntimeError("401 using test-key-123 " + ("x" * 400))

    provider = _provider(api_key_env="FAKE_TEST_KEY")
    runs = run_prompt(
        _original(), "prompt", [provider],
        supplier_factory=_Factory(handler), environ={"FAKE_TEST_KEY": "test-key-123"},
    )
    assert runs[0].ok is False
    assert "test-key-123" not in runs[0].error
    assert "***" in runs[0].error
    assert len(runs[0].error) <= 300


def test_run_prompt_timeout_exceptions():
    def timeout_handler(prompt):
        raise TimeoutError("slow")

    def cause_handler(prompt):
        try:
            raise httpx.ConnectTimeout("slow", request=httpx.Request("POST", f"http://{_LOOPBACK}/"))
        except httpx.TimeoutException as exc:
            raise RuntimeError("wrapped") from exc

    first = run_prompt(_original(), "p", [_provider(timeout_seconds=5)], supplier_factory=_Factory(timeout_handler), environ={})
    second = run_prompt(_original(), "p", [_provider(timeout_seconds=3)], supplier_factory=_Factory(cause_handler), environ={})
    assert first[0].timed_out is True
    assert first[0].error == "Fake One did not answer within 5 seconds."
    assert second[0].timed_out is True
    assert second[0].error == "Fake One did not answer within 3 seconds."


def test_run_prompt_guard_timeout_abandons_thread():
    def slow_handler(prompt):
        time.sleep(2)
        return _valid_reply()

    started = time.monotonic()
    runs = run_prompt(
        _original(), "p", [_provider(timeout_seconds=0.05)],
        supplier_factory=_Factory(slow_handler), environ={},
    )
    assert time.monotonic() - started < 1.8
    assert runs[0].timed_out is True
    assert runs[0].error == "Fake One did not answer within 0.05 seconds."


def test_run_prompt_concurrent_and_order_preserved():
    barrier = threading.Barrier(2)

    def make_handler(delay):
        def handler(prompt):
            barrier.wait(timeout=3)
            time.sleep(delay)
            return _valid_reply()
        return handler

    factory = _Factory(by_id={"fake-one": make_handler(0.25), "fake-two": make_handler(0.01)})
    providers = [
        _provider(),
        _provider(id="fake-two", label="Fake Two", base_url="https://provider.example/v1"),
    ]
    runs = run_prompt(_original(), "p", providers, supplier_factory=factory, environ={})
    assert [run.provider_id for run in runs] == ["fake-one", "fake-two"]
    assert all(run.ok for run in runs)


def test_run_prompt_oversized_and_provider_count():
    factory = _Factory(lambda prompt: "x" * 25)
    runs = run_prompt(_original(), "p", [_provider()], supplier_factory=factory, environ={}, max_reply_chars=10)
    assert runs[0].ok is False
    assert "too long" in runs[0].error
    with pytest.raises(ValueError):
        run_prompt(_original(), "p", [], environ={})
    with pytest.raises(ValueError):
        run_prompt(_original(), "p", [_provider(), _provider(), _provider()], environ={})


def test_openai_compat_timeout_parameter():
    supplier = OpenAICompat(base_url=_LOCAL_URL, model="m", api_key="k", timeout=12)
    assert supplier.timeout == 12
    default_supplier = OpenAICompat(base_url=_LOCAL_URL, model="m")
    assert default_supplier.timeout == getattr(openai_module, "TIMEOUT_SECONDS", 60.0)


def test_run_prompt_mock_transport(monkeypatch):
    captured = {}
    real_client = httpx.Client

    def handler(request):
        assert request.url.path.endswith("/chat/completions")
        captured["authorization"] = request.headers.get("authorization")
        return httpx.Response(200, json={"choices": [{"message": {"content": _valid_reply()}}]})

    def client_factory(*args, **kwargs):
        captured["timeout"] = kwargs.get("timeout")
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", client_factory)
    if hasattr(openai_module, "Client"):
        monkeypatch.setattr(openai_module, "Client", client_factory)
    provider = _provider(api_key_env="FAKE_TEST_KEY", timeout_seconds=7)
    runs = run_prompt(_original(), "prompt", [provider], environ={"FAKE_TEST_KEY": "test-key-123"})
    assert runs[0].ok is True
    assert runs[0].markdown is not None
    assert captured["authorization"] == "Bearer test-key-123"
    timeout_value = captured.get("timeout")
    assert timeout_value == 7.0 or getattr(timeout_value, "read", None) == 7.0
    assert "test-key-123" not in repr(runs[0])
    assert isinstance(default_supplier_factory(provider, None), OpenAICompat)
