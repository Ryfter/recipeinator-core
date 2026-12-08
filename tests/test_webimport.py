"""Tests for safe web import and schema.org recipe extraction."""

from __future__ import annotations

import json

import httpx
import pytest

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import Ingredient
from recipeinator.webimport import (
    FetchError,
    extract_recipe,
    fetch_page,
    import_url,
)

try:
    from recipeinator.validate import validate_markdown
except Exception:
    try:
        from recipeinator.validation import validate_markdown
    except Exception:
        validate_markdown = None


PUBLIC = "93.184.215.14"
BASE = "https://example.com"


def resolver_for(mapping=None):
    values = mapping or {}

    def resolve(host):
        value = values.get(host, PUBLIC)
        return [value] if isinstance(value, str) else list(value)

    return resolve


class Recorder:
    def __init__(self, handler):
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def __call__(self, request):
        self.requests.append(request)
        return self.handler(request)


def html_response(
    body, *, status=200, content_type="text/html; charset=utf-8"
):
    content = body.encode("utf-8") if isinstance(body, str) else body
    return httpx.Response(
        status, content=content, headers={"Content-Type": content_type}
    )


def page_with_payload(payload):
    return (
        '<html><head><script type="application/ld+json">'
        + json.dumps(payload)
        + "</script></head><body><h1>ignored</h1></body></html>"
    )


def base_recipe(**overrides):
    recipe = {
        "@type": "Recipe",
        "name": "Tomato Soup",
        "description": "A warm & simple soup.",
        "image": "https://example.com/soup.jpg",
        "recipeYield": "4 servings",
        "prepTime": "PT15M",
        "cookTime": "PT30M",
        "totalTime": "PT45M",
        "recipeIngredient": [
            "1 cup flour",
            "salt to taste",
            "2 tbsp olive oil, divided",
        ],
        "recipeInstructions": [
            "Heat the pot.",
            {"@type": "HowToStep", "text": "Add flour."},
            {"@type": "HowToStep", "name": "Bake it."},
        ],
    }
    recipe.update(overrides)
    return recipe


def _problems(raw):
    if raw is None:
        return ()
    if isinstance(raw, bool):
        return () if raw else ("invalid",)
    if isinstance(raw, str):
        return (raw,) if raw else ()
    nested = getattr(raw, "problems", None)
    if nested is not None:
        return _problems(nested)
    if isinstance(raw, (list, tuple, set)):
        problems = ()
        for item in raw:
            problems += _problems(item)
        return problems
    if isinstance(raw, dict):
        problems = ()
        for item in raw.values():
            problems += _problems(item)
        return problems
    message = getattr(raw, "message", None)
    if isinstance(message, str) and message.strip():
        return (message.strip(),)
    code = getattr(raw, "code", None)
    if isinstance(code, str) and code.strip():
        return (code.strip(),)
    text = str(raw).strip()
    return (text,) if text and text != "{}" else ()


def assert_valid_markdown(markdown):
    assert parse_markdown(markdown).title
    if validate_markdown is not None:
        assert _problems(validate_markdown(markdown)) == ()


def test_fetch_pins_ip_and_sets_headers():
    recorder = Recorder(lambda request: html_response("<html>ok</html>"))

    page = fetch_page(
        "https://Example.COM/recipe?x=1#top",
        transport=httpx.MockTransport(recorder),
        resolver=resolver_for(),
    )

    assert page.url == "https://Example.COM/recipe?x=1"
    assert page.html == "<html>ok</html>"
    assert len(recorder.requests) == 1
    request = recorder.requests[0]
    assert str(request.url.host) == PUBLIC
    assert request.headers["host"] == "example.com"
    assert request.headers["user-agent"] == "Recipeinator"
    assert request.extensions["sni_hostname"] == "example.com"
    assert "cookie" not in request.headers


@pytest.mark.parametrize("port", ["80", "443"])
def test_fetch_allows_allowed_ports(port):
    recorder = Recorder(lambda request: html_response("ok"))

    page = fetch_page(
        f"https://example.com:{port}/recipe",
        transport=httpx.MockTransport(recorder),
        resolver=resolver_for(),
    )

    assert page.html == "ok"
    assert len(recorder.requests) == 1


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "::1",
        "10.1.2.3",
        "172.16.0.9",
        "192.168.1.2",
        "fd00::1",
        "169.254.10.10",
        "fe80::1",
        "224.0.0.251",
        "ff02::1",
        "0.0.0.0",
        "::",
        "240.0.0.1",
        "192.0.2.44",
        "2001:db8::1",
        "100.64.12.4",
        "100.127.0.1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.8",
        "::ffff:100.64.0.9",
    ],
)
def test_fetch_refuses_non_public_resolved_addresses(address):
    recorder = Recorder(lambda request: html_response("ok"))

    with pytest.raises(FetchError) as excinfo:
        fetch_page(
            "http://example.com/recipe",
            transport=httpx.MockTransport(recorder),
            resolver=lambda host: [address],
        )

    assert recorder.requests == []
    assert address not in str(excinfo.value)


def test_fetch_refuses_mixed_addresses_and_empty_answers():
    recorder = Recorder(lambda request: html_response("ok"))

    with pytest.raises(FetchError):
        fetch_page(
            "http://example.com/recipe",
            transport=httpx.MockTransport(recorder),
            resolver=lambda host: [PUBLIC, "10.0.0.1"],
        )
    with pytest.raises(FetchError):
        fetch_page(
            "http://example.com/recipe",
            transport=httpx.MockTransport(recorder),
            resolver=lambda host: [],
        )

    assert recorder.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/recipe",
        "http://[::1]/recipe",
        "http://[::ffff:127.0.0.1]/recipe",
        "http://[fe80::1]/recipe",
        "http://100.64.0.1/recipe",
        "http://2130706433/recipe",
        "http://127.1/recipe",
    ],
)
def test_fetch_refuses_non_public_literal_hosts(url):
    recorder = Recorder(lambda request: html_response("ok"))

    with pytest.raises(FetchError):
        fetch_page(
            url,
            transport=httpx.MockTransport(recorder),
            resolver=lambda host: [PUBLIC],
        )

    assert recorder.requests == []


def test_fetch_public_literal_host_does_not_use_resolver():
    recorder = Recorder(lambda request: html_response("ok"))

    def bad_resolver(host):
        raise AssertionError("resolver called")

    page = fetch_page(
        "http://93.184.215.14/recipe",
        transport=httpx.MockTransport(recorder),
        resolver=bad_resolver,
    )

    assert page.html == "ok"
    assert str(recorder.requests[0].url.host) == PUBLIC
    assert recorder.requests[0].headers["host"] == PUBLIC


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/recipe",
        "file:///tmp/recipe.html",
        "example.com/recipe",
        "//example.com/recipe",
        "http://example.com:8080/recipe",
        "https://example.com:22/recipe",
        "http://example.com:99999/recipe",
    ],
)
def test_fetch_refuses_scheme_and_port(url):
    recorder = Recorder(lambda request: html_response("ok"))
    seen = []

    def resolver(host):
        seen.append(host)
        return [PUBLIC]

    with pytest.raises(FetchError):
        fetch_page(
            url,
            transport=httpx.MockTransport(recorder),
            resolver=resolver,
        )

    assert recorder.requests == []
    assert seen == []


def test_fetch_refuses_credentials():
    recorder = Recorder(lambda request: html_response("ok"))
    seen = []

    def resolver(host):
        seen.append(host)
        return [PUBLIC]

    url = "http://user:secret@" + "example.com/recipe"
    with pytest.raises(FetchError):
        fetch_page(
            url,
            transport=httpx.MockTransport(recorder),
            resolver=resolver,
        )

    assert recorder.requests == []
    assert seen == []


def test_fetch_follows_redirects_and_rechecks_each_hop():
    seen = []

    def handler(request):
        seen.append((request.url.path, request.headers["host"]))
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "/mid"})
        if request.url.path == "/mid":
            return httpx.Response(
                302,
                headers={"Location": "https://example.com/final?done=1"},
            )
        return html_response("final")

    page = fetch_page(
        "https://example.com/start",
        transport=httpx.MockTransport(handler),
        resolver=resolver_for(),
    )

    assert [path for path, host in seen] == ["/start", "/mid", "/final"]
    assert all(host == "example.com" for path, host in seen)
    assert page.url == "https://example.com/final?done=1"
    assert page.html == "final"


def test_fetch_refuses_redirect_to_private_address():
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(
            302, headers={"Location": "http://internal.example/secret"}
        )

    with pytest.raises(FetchError) as excinfo:
        fetch_page(
            "http://example.com/start",
            transport=httpx.MockTransport(handler),
            resolver=resolver_for(
                {"internal.example": ["192.168.7.7"]}
            ),
        )

    assert paths == ["/start"]
    assert "192.168.7.7" not in str(excinfo.value)


def test_fetch_refuses_redirect_to_refused_scheme():
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(
            302, headers={"Location": "ftp://example.com/file"}
        )

    with pytest.raises(FetchError):
        fetch_page(
            "https://example.com/start",
            transport=httpx.MockTransport(handler),
            resolver=resolver_for(),
        )

    assert paths == ["/start"]


def test_fetch_refuses_too_many_redirects():
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(302, headers={"Location": "/loop"})

    with pytest.raises(FetchError) as excinfo:
        fetch_page(
            "https://example.com/loop",
            transport=httpx.MockTransport(handler),
            resolver=resolver_for(),
        )

    assert len(paths) == 6
    assert "redirect" in str(excinfo.value).casefold()


def test_fetch_refuses_body_over_limit():
    body = b"x" * (3 * 1024 * 1024 + 1)

    def handler(request):
        return httpx.Response(
            200, content=body, headers={"Content-Type": "text/html"}
        )

    with pytest.raises(FetchError) as excinfo:
        fetch_page(
            "https://example.com/big",
            transport=httpx.MockTransport(handler),
            resolver=resolver_for(),
        )

    assert "too large" in str(excinfo.value).casefold()


@pytest.mark.parametrize(
    "content_type",
    ["text/plain", "application/json", "application/octet-stream"],
)
def test_fetch_refuses_wrong_content_type(content_type):
    recorder = Recorder(
        lambda request: html_response("ok", content_type=content_type)
    )

    with pytest.raises(FetchError) as excinfo:
        fetch_page(
            "https://example.com/recipe",
            transport=httpx.MockTransport(recorder),
            resolver=resolver_for(),
        )

    assert "html" in str(excinfo.value).casefold()


@pytest.mark.parametrize(
    "content_type",
    ["text/html", "text/html; charset=UTF-8", "application/xhtml+xml"],
)
def test_fetch_accepts_html_content_types(content_type):
    recorder = Recorder(
        lambda request: html_response("ok", content_type=content_type)
    )

    page = fetch_page(
        "https://example.com/recipe",
        transport=httpx.MockTransport(recorder),
        resolver=resolver_for(),
    )

    assert page.html == "ok"


@pytest.mark.parametrize("status", [404, 500])
def test_fetch_refuses_error_status_without_leaking_details(status):
    recorder = Recorder(
        lambda request: httpx.Response(status, content=b"missing details")
    )

    with pytest.raises(FetchError) as excinfo:
        fetch_page(
            "https://example.com/recipe",
            transport=httpx.MockTransport(recorder),
            resolver=resolver_for(),
        )

    message = str(excinfo.value)
    assert PUBLIC not in message
    assert "missing" not in message.casefold()


def test_fetch_transport_error_is_plain():
    def handler(request):
        raise httpx.ConnectError("dial failed", request=request)

    with pytest.raises(FetchError) as excinfo:
        fetch_page(
            "https://example.com/recipe",
            transport=httpx.MockTransport(handler),
            resolver=resolver_for(),
        )

    assert PUBLIC not in str(excinfo.value)
    assert "dial" not in str(excinfo.value).casefold()


def test_extract_basic_recipe():
    recipe = extract_recipe(
        page_with_payload(base_recipe()), BASE + "/tomato-soup"
    )

    assert recipe is not None
    assert recipe.title == "Tomato Soup"
    assert recipe.recipe_id == "tomato-soup"
    assert recipe.info["Source"] == BASE + "/tomato-soup"
    assert recipe.info["Source relation"] == "Based on"
    assert recipe.info["Servings"] == "4 servings"
    assert recipe.info["Prep time"] == "15 minutes"
    assert recipe.info["Cook time"] == "30 minutes"
    assert recipe.info["Total time"] == "45 minutes"
    assert recipe.ingredients == [
        Ingredient("1", "cup", "flour", None),
        Ingredient(None, None, "salt to taste", None),
        Ingredient("2", "tbsp", "olive oil", "divided"),
    ]
    assert recipe.instructions == [
        "Heat the pot.",
        "Add flour.",
        "Bake it.",
    ]
    assert recipe.story == "A warm & simple soup."
    assert recipe.picture is None
    assert recipe.extra_pictures == []


def test_extract_strips_html_and_decodes_entities():
    payload = base_recipe(
        name="Fish &amp; Chips",
        description="  A\n <p>warm</p> &amp;  cozy soup. ",
        recipeIngredient=["<li>1 cup <b>flour</b></li>"],
        recipeInstructions="<ol><li>Mix &amp; bake.</li></ol>",
    )

    recipe = extract_recipe(page_with_payload(payload), BASE + "/fish")

    assert recipe is not None
    assert recipe.title == "Fish & Chips"
    assert recipe.recipe_id == "fish-chips"
    assert recipe.story == "A warm & cozy soup."
    assert recipe.ingredients == [
        Ingredient("1", "cup", "flour", None)
    ]
    assert recipe.instructions == ["Mix & bake."]


def test_extract_finds_recipes_in_graph_and_top_level_lists():
    graphed_data = base_recipe(name="Graph Soup")
    graphed_data["@type"] = ["Thing", "Recipe"]
    graphed = {
        "@graph": [
            {"@type": "WebPage", "name": "Ignored"},
            graphed_data,
        ]
    }
    listed = [
        {"@type": "WebPage", "name": "Ignored"},
        base_recipe(name="Listed Soup"),
    ]

    graphed_recipe = extract_recipe(
        page_with_payload(graphed), BASE + "/graph"
    )
    listed_recipe = extract_recipe(
        page_with_payload(listed), BASE + "/listed"
    )

    assert graphed_recipe is not None
    assert listed_recipe is not None
    assert graphed_recipe.title == "Graph Soup"
    assert listed_recipe.title == "Listed Soup"


def test_extract_instruction_sections_become_groups():
    payload = base_recipe(
        recipeInstructions=[
            {
                "@type": "HowToSection",
                "name": "Crust:",
                "itemListElement": [
                    {"@type": "HowToStep", "text": "Mix crust."},
                    {"@type": "HowToStep", "text": "Press crust."},
                ],
            },
            {"@type": "HowToStep", "text": "Bake."},
        ]
    )

    recipe = extract_recipe(page_with_payload(payload), BASE + "/pie")

    assert recipe is not None
    assert recipe.instructions == [
        "Mix crust.",
        "Press crust.",
        "Bake.",
    ]
    assert recipe.instruction_groups == {0: "Crust"}
    markdown = render_markdown(recipe)
    assert "### Crust" in markdown
    assert parse_markdown(markdown).instruction_groups == {0: "Crust"}


def test_extract_instruction_string_variants():
    variants = [
        ("Mix well.\nBake.", ["Mix well.", "Bake."]),
        (
            "<ol><li>Mix.</li><li>Bake.</li></ol>",
            ["Mix.", "Bake."],
        ),
    ]

    for value, expected in variants:
        recipe = extract_recipe(
            page_with_payload(base_recipe(recipeInstructions=value)),
            BASE + "/steps",
        )
        assert recipe is not None
        assert recipe.instructions == expected


def test_extract_ingredient_variants_and_fallback_key():
    payload = base_recipe()
    payload.pop("recipeIngredient")
    payload["ingredients"] = (
        "<ul><li>1 cup flour</li><li>2 eggs</li></ul>"
    )

    recipe = extract_recipe(page_with_payload(payload), BASE + "/items")

    assert recipe is not None
    assert [item.name for item in recipe.ingredients] == [
        "flour",
        "eggs",
    ]
    assert recipe.ingredients[0].amount == "1"
    assert recipe.ingredients[0].unit == "cup"

    payload["ingredients"] = "1 cup flour\n2 eggs"
    recipe = extract_recipe(page_with_payload(payload), BASE + "/items")
    assert recipe is not None
    assert [item.name for item in recipe.ingredients] == [
        "flour",
        "eggs",
    ]


def test_extract_yield_and_duration_variants():
    payload = base_recipe(
        recipeYield=4,
        prepTime="PT1H5M",
        cookTime="PT90M",
        totalTime="P1D",
    )

    recipe = extract_recipe(page_with_payload(payload), BASE + "/times")

    assert recipe is not None
    assert recipe.info["Servings"] == "4"
    assert recipe.info["Prep time"] == "1 hour 5 minutes"
    assert recipe.info["Cook time"] == "1 hour 30 minutes"
    assert recipe.info["Total time"] == "1 day"

    payload = base_recipe(
        recipeYield={
            "@type": "QuantitativeValue",
            "value": 12,
            "unitText": "cookies",
        }
    )
    recipe = extract_recipe(page_with_payload(payload), BASE + "/times")
    assert recipe is not None
    assert recipe.info["Servings"] == "12 cookies"


def test_extract_description_is_capped():
    payload = base_recipe(description="word " * 200)

    recipe = extract_recipe(page_with_payload(payload), BASE + "/long")

    assert recipe is not None
    assert recipe.story is not None
    assert len(recipe.story) <= 600
    assert recipe.story.startswith("word")


def test_extract_skips_malformed_json_ld():
    html = (
        '<script type="application/ld+json">{not json</script>'
        '<script data-kind="x" type="Application/LD+JSON">'
        + json.dumps(base_recipe())
        + "</script>"
    )

    recipe = extract_recipe(html, BASE + "/tomato-soup")

    assert recipe is not None
    assert recipe.title == "Tomato Soup"


def test_extract_no_recipe_returns_none():
    assert extract_recipe("<html><body>soup</body></html>", BASE) is None
    assert (
        extract_recipe(
            page_with_payload({"@type": "WebPage", "name": "hi"}), BASE
        )
        is None
    )
    assert (
        extract_recipe(
            '<script type="application/ld+json">{bad</script>', BASE
        )
        is None
    )


def test_extract_caps_list_lengths():
    payload = base_recipe(
        recipeIngredient=[f"item {index}" for index in range(205)],
        recipeInstructions=[
            f"Step {index}." for index in range(205)
        ],
    )

    recipe = extract_recipe(page_with_payload(payload), BASE + "/many")

    assert recipe is not None
    assert len(recipe.ingredients) == 200
    assert len(recipe.instructions) == 200


def test_import_url_success_and_validates():
    recorder = Recorder(
        lambda request: html_response(page_with_payload(base_recipe()))
    )

    result = import_url(
        BASE + "/tomato-soup",
        transport=httpx.MockTransport(recorder),
        resolver=resolver_for(),
    )

    assert result.ok is True
    assert result.problems == ()
    assert result.title == "Tomato Soup"
    assert result.markdown.startswith("# Tomato Soup\n")
    assert (
        "| Source | https://example.com/tomato-soup |"
        in result.markdown
    )
    assert "| Source relation | Based on |" in result.markdown
    assert "## Picture" not in result.markdown
    assert_valid_markdown(result.markdown)
    parsed = parse_markdown(result.markdown)
    assert parsed.recipe_id == "tomato-soup"
    assert parsed.ingredients[0] == Ingredient(
        "1", "cup", "flour", None
    )
    assert parsed.instructions == [
        "Heat the pot.",
        "Add flour.",
        "Bake it.",
    ]


def test_import_url_uses_final_redirect_url_as_source():
    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(
                302, headers={"Location": "/new"}
            )
        return html_response(page_with_payload(base_recipe()))

    result = import_url(
        BASE + "/old",
        transport=httpx.MockTransport(handler),
        resolver=resolver_for(),
    )

    assert result.ok is True
    assert "| Source | https://example.com/new |" in result.markdown
    assert_valid_markdown(result.markdown)


def test_import_url_no_recipe():
    recorder = Recorder(
        lambda request: html_response("<html>no recipe</html>")
    )

    result = import_url(
        BASE + "/nothing",
        transport=httpx.MockTransport(recorder),
        resolver=resolver_for(),
    )

    assert result.ok is False
    assert result.markdown == ""
    assert result.title == ""
    assert result.problems == ("No recipe was found on that page.",)


def test_import_url_never_raises_on_fetch_problems():
    recorder = Recorder(lambda request: httpx.Response(404, content=b"no"))
    cases = [
        (BASE + "/missing", resolver_for()),
        ("ftp://example.com/recipe", resolver_for()),
        (BASE + "/recipe", lambda host: ["127.0.0.1"]),
    ]

    for url, resolver in cases:
        result = import_url(
            url,
            transport=httpx.MockTransport(recorder),
            resolver=resolver,
        )
        assert result.ok is False
        assert result.markdown == ""
        assert result.title == ""
        assert result.problems
        joined = " ".join(result.problems)
        assert PUBLIC not in joined
        assert "127.0.0.1" not in joined
