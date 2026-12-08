import json

import httpx

from recipeinator.ai_providers import ProviderConfig, default_supplier_factory
from recipeinator.plugins.ai import OpenAICompat
from recipeinator.web.photo_routes import why


def supplier(seen, statuses):
    def answer(request):
        seen.append(json.loads(request.content))
        return httpx.Response(statuses.pop(0), json={"choices": [{"message": {"content": "ok"}}]})

    return OpenAICompat("http://127.0.0.1:1/v1", "m", transport=httpx.MockTransport(answer))


def test_local_providers_skip_thinking_and_online_ones_do_not():
    def made(url):
        return default_supplier_factory(ProviderConfig(id="a", label="a", base_url=url, model="m"), None)

    assert made("http://127.0.0.1:1234/v1").no_thinking
    assert made("http://studio.local:1234/v1").no_thinking
    assert not made("https://example.com/v1").no_thinking


def test_server_that_rejects_the_setting_is_asked_again_without_it():
    seen = []
    one = supplier(seen, [400, 200])
    one.no_thinking = True
    assert one.complete("hi") == "ok"
    assert seen[0]["reasoning_effort"] == "none"
    assert "reasoning_effort" not in seen[1]


def test_timeout_is_named_plainly():
    assert "too long" in why(RuntimeError("openai_compat: request failed: ReadTimeout"))
