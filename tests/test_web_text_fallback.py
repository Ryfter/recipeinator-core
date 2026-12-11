"""The web import fallback for pages with a recipe in plain text and no schema.org markup."""

from __future__ import annotations

import html
import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient

import recipeinator.web.webimport_routes as routes_module
from recipeinator import aisettings
from recipeinator.ai_providers import ProviderConfig
from recipeinator.format import parse_markdown
from recipeinator.store import open_store
from recipeinator.web.webimport_routes import register_webimport_routes
from recipeinator.webimport import MAX_PAGE_TEXT, import_url, page_text

URL = "https://comics.example/strip/2006-01-20"
RECIPE_PARAGRAPH = (
    "In a heavy skillet with a drizzle of olive oil, SAUTE: 10 bulbs of garlic, peeled and smashed. When soft, "
    "add; 1 sweet onion, peeled and diced finely. Remove from heat and cool. Meanwhile, in a bowl, mix; 1/2 lb. "
    "lean ground beef, 2 eggs well beaten, 3 Tbsp. heavy cream, 2 Tbsp. Worcestershire sauce and 1/2 lb. dried "
    "bread crumbs. Add salt and pepper to taste. Mix well, add cooled onion and garlic, make balls the size of "
    "golf balls. Brown in skillet. Serves one or two."
)
COMIC_PAGE = f"""<!DOCTYPE html>
<html><head><title>Sample Strip - 2006-01-20</title>
<style>body {{ color: black; }}</style><script>var tracker = "do not keep";</script></head>
<body>
<nav><a href="/store">[ Store ]</a> <a href="/forum">[ Forum ]</a></nav>
<div class="date">2006-01-20</div>
<h2>Sample Garlic Meatballs</h2>
<p>{RECIPE_PARAGRAPH}</p>
<div role="navigation">Select Comic: Click to jump to the start of a storyline.
<ul><li><a href="/a">The Fridge Monster!</a></li><li><a href="/b">The Wormhole Gun!</a></li></ul></div>
<form><select><option>Jump to a storyline</option></select><button>Go</button></form>
<footer>[ Support us on Patreon ] All images, text, graphics and characters are Copyright 2002 - 2026.
All rights reserved.</footer>
</body></html>"""

JSON_LD_PAGE = """<html><head><script type="application/ld+json">""" + json.dumps({
    "@context": "https://schema.org", "@type": "Recipe", "name": "Sample Lemon Rice",
    "recipeIngredient": ["1 cup rice", "1 lemon"], "recipeInstructions": ["Cook the rice.", "Add the lemon."],
}) + """</script></head><body><p>Lemon rice.</p></body></html>"""

AI_TEXT = """Sample Garlic Meatballs
Servings: one or two
Ingredients
10 bulbs of garlic, peeled and smashed
1 sweet onion, peeled and diced finely
1/2 lb. lean ground beef
2 eggs well beaten
3 Tbsp. heavy cream
2 Tbsp. Worcestershire sauce
1/2 lb. dried bread crumbs
salt and pepper to taste
Instructions
In a heavy skillet with a drizzle of olive oil, saute the garlic.
When soft, add the onion. Remove from heat and cool.
In a bowl, mix the beef, eggs, cream, Worcestershire sauce and bread crumbs. Add salt and pepper to taste.
Mix well, add the cooled onion and garlic, and make balls the size of golf balls.
Brown in the skillet.
"""


class FakeSupplier:
    def __init__(self, reply=AI_TEXT):
        self.reply = reply
        self.prompts: list[str] = []
        self.images: list = []

    def complete(self, prompt, *, images=()):
        self.prompts.append(prompt)
        self.images.extend(images)
        return self.reply


def importer_for(body):
    def handler(request):
        return httpx.Response(200, content=body.encode("utf-8"), headers={"Content-Type": "text/html; charset=utf-8"})

    def importer(url):
        return import_url(url, transport=httpx.MockTransport(handler), resolver=lambda host: ["93.184.215.14"])

    return importer


@pytest.fixture(autouse=True)
def everyone_awake(monkeypatch):
    monkeypatch.setattr(aisettings, "answers", lambda provider: True)
    aisettings._probe_cache.clear()
    yield
    aisettings._probe_cache.clear()


def make_client(tmp_path, body=COMIC_PAGE, base_url="http://127.0.0.1:1234/v1", reply=AI_TEXT, providers=None):
    app = FastAPI()
    app.state.csrf_token = "test-token"
    templates = Jinja2Templates(directory=str(Path(routes_module.__file__).parent / "templates"))
    fake = FakeSupplier(reply)
    if providers is None:
        providers = (ProviderConfig("p", "Reader", base_url, "m"),)
    db_path = tmp_path / "recipes.db"
    register_webimport_routes(
        app, templates, db_path=db_path, importer=importer_for(body),
        providers=providers, supplier_factory=lambda provider, key: fake,
    )
    return TestClient(app), fake, db_path


def fetch(client):
    return client.post("/import/web", data={"url": URL, "csrf_token": "test-token"})


def token_of(page):
    return page.text.split('name="page_token" value="')[1].split('"')[0]


def act(client, page, action, **fields):
    data = {"csrf_token": "test-token", "page_token": token_of(page), "action": action, **fields}
    return client.post("/import/web/text", data=data)


def review_markdown(page):
    return html.unescape(page.text.split('name="markdown" rows="24">')[1].split("</textarea>")[0])


def test_page_text_keeps_the_recipe_and_drops_menus_scripts_and_footer():
    title, text = page_text(COMIC_PAGE)
    assert title == "Sample Strip - 2006-01-20"
    assert "Sample Garlic Meatballs" in text and "10 bulbs of garlic" in text
    for noise in ("[ Store ]", "tracker", "color: black", "Fridge Monster", "Jump to a storyline", "Copyright"):
        assert noise not in text


def test_import_url_keeps_page_text_only_when_there_is_no_markup():
    missing = importer_for(COMIC_PAGE)(URL)
    assert missing.ok is False and missing.problems == ("No recipe was found on that page.",)
    assert "10 bulbs of garlic" in missing.page_text and missing.page_url == URL
    found = importer_for(JSON_LD_PAGE)(URL)
    assert found.ok is True and found.page_text == ""


def test_json_ld_page_goes_straight_to_review(tmp_path):
    client, fake, _ = make_client(tmp_path, body=JSON_LD_PAGE)
    page = fetch(client)
    assert "Sample Lemon Rice" in page.text and "Save recipe" in page.text
    assert "No recipe markup" not in page.text and not fake.prompts


def test_page_without_markup_offers_a_choice(tmp_path):
    client, fake, _ = make_client(tmp_path)
    page = fetch(client)
    assert page.status_code == 200
    assert "No recipe markup was found on that page. This page may still contain a recipe in its text." in page.text
    assert "Read the page text with AI" in page.text and "Show me the page text" in page.text
    assert "data-busy=" in page.text
    assert not fake.prompts


def test_ai_reading_reaches_review_with_the_web_source(tmp_path):
    client, fake, db_path = make_client(tmp_path)
    page = act(client, fetch(client), "ai")
    assert "Save recipe" in page.text
    markdown = review_markdown(page)
    recipe = parse_markdown(markdown)
    assert recipe.title == "Sample Garlic Meatballs"
    assert recipe.info["Source type"] == "Website"
    assert recipe.info["Source"] == URL
    assert recipe.info["Capture type"] == "Web page"
    assert any("ground beef" in ingredient.name for ingredient in recipe.ingredients)
    # Only the page's visible text and its address were sent.
    assert len(fake.prompts) == 1 and not fake.images
    prompt = fake.prompts[0]
    assert "10 bulbs of garlic" in prompt and URL in prompt and "NO RECIPE" in prompt
    assert "[ Store ]" not in prompt and "tracker" not in prompt and "Copyright" not in prompt
    with open_store(db_path) as store:
        assert not list(store.list_recipes())  # nothing saved before review
        assert store.get_setting("photo_last_reader") == "p"
    saved = client.post("/import/web/save", data={"csrf_token": "test-token", "markdown": markdown},
                        follow_redirects=False)
    assert saved.status_code == 303


def test_no_recipe_reply_is_explained(tmp_path):
    client, fake, _ = make_client(tmp_path, reply="NO RECIPE")
    page = act(client, fetch(client), "ai")
    assert "found no recipe" in page.text and "Show me the page text" in page.text
    assert "Save recipe" not in page.text


def test_show_text_needs_no_ai(tmp_path):
    client, fake, _ = make_client(tmp_path)
    page = act(client, fetch(client), "show")
    assert 'aria-label="Page text"' in page.text
    assert "10 bulbs of garlic" in page.text and "Fridge Monster" not in page.text
    assert "Copy the recipe part into" in page.text and "Paste text" in page.text
    assert not fake.prompts


def test_internet_reader_needs_approval(tmp_path):
    client, fake, db_path = make_client(tmp_path, base_url="https://api.example.com/v1")
    choice = fetch(client)
    warned = act(client, choice, "ai", reader="p")
    assert "api.example.com" in warned.text and "Approve" in warned.text and not fake.prompts
    page = act(client, warned, "ai", reader="p", confirm_cloud="1", remember="1")
    assert "Save recipe" in page.text and len(fake.prompts) == 1
    with open_store(db_path) as store:
        assert "api.example.com" in (store.get_setting("photo_cloud_hosts") or "")


def test_internet_reader_is_never_picked_without_a_choice(tmp_path):
    client, fake, _ = make_client(tmp_path, base_url="https://api.example.com/v1")
    page = act(client, fetch(client), "ai")
    assert "No reader computer is awake" in page.text and not fake.prompts


def test_no_reader_awake_says_so_and_offers_the_text(tmp_path, monkeypatch):
    monkeypatch.setattr(aisettings, "answers", lambda provider: False)
    client, fake, _ = make_client(tmp_path, base_url="http://192.168.1.50:1234/v1")
    page = act(client, fetch(client), "ai")
    assert "No reader computer is awake" in page.text and "Show me the page text" in page.text
    assert not fake.prompts


def test_no_readers_at_all_still_offers_the_text(tmp_path):
    client, fake, _ = make_client(tmp_path, providers=())
    page = fetch(client)
    assert "No reader computer is awake" in page.text and "Show me the page text" in page.text
    assert "10 bulbs of garlic" in act(client, page, "show").text


def test_page_text_is_capped(tmp_path):
    long_page = "<html><body><p>" + ("salt and pepper " * 5000) + "</p><p>" + RECIPE_PARAGRAPH + "</p></body></html>"
    _, text = page_text(long_page)
    assert len(text) <= MAX_PAGE_TEXT
    client, fake, _ = make_client(tmp_path, body=long_page)
    act(client, fetch(client), "ai")
    sent = fake.prompts[0].split("Web page text:\n", 1)[1]
    assert len(sent) <= MAX_PAGE_TEXT and "10 bulbs of garlic" not in sent


def test_unknown_page_token_is_friendly(tmp_path):
    client, fake, _ = make_client(tmp_path)
    page = client.post("/import/web/text", data={"csrf_token": "test-token", "page_token": "gone", "action": "ai"})
    assert "Fetch it again" in page.text and not fake.prompts
