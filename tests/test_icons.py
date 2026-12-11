"""Icons for cooking methods and source types: the set, the macro, and where they show."""

from __future__ import annotations

from pathlib import Path
import re

from fastapi.testclient import TestClient
from jinja2 import DictLoader, Environment, FileSystemLoader

from recipeinator import methods, page_fields
from recipeinator.format import render_markdown
from recipeinator.model import SOURCE_TYPES, Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app, icons

TEMPLATES = Path(icons.__file__).parent / "templates"


def _recipe(rid: str, title: str, *, tags: str = "", source_type: str = "") -> Recipe:
    info = {"Recipe ID": rid}
    if tags:
        info["Tags"] = tags
    if source_type:
        info["Source type"] = source_type
    return Recipe(
        title=title,
        recipe_id=rid,
        info=info,
        ingredients=[Ingredient("2", "cup", "chickpeas", None)],
        instructions=["Mix.", "Serve."],
    )


def _client(tmp_path: Path, *recipes: Recipe) -> tuple[TestClient, Path, str]:
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as st:
        for recipe in recipes:
            assert st.add_markdown(render_markdown(recipe)) == []
    app = create_app(db_path)
    return TestClient(app), db_path, app.state.csrf_token


def _facts(html: str) -> str:
    match = re.search(r'<p class="recipe-facts".*?</p>', html, re.S)
    return match.group(0) if match else ""


def _row(html: str, rid: str) -> str:
    start = html.index(f'<a href="/recipes/{rid}">')
    return html[start:html.index("</td>", start)]


def _macro_env() -> Environment:
    env = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=True)
    icons.install(env)
    return env


# --- the set ------------------------------------------------------------------

def test_every_method_and_source_type_has_its_own_icon():
    for name in (*methods.METHODS, *SOURCE_TYPES):
        assert name in icons.ICONS, name
        assert icons.icon_key(name) == name
        assert icons.icon_key(name.upper()) == name
    drawings = [icons.ICONS[n] for n in (*methods.METHODS, *SOURCE_TYPES, icons.FALLBACK)]
    assert len(set(drawings)) == len(drawings), "two names share one drawing"


def test_aliases_find_the_icon():
    assert icons.icon_key("instapot") == "Pressure cooker"
    assert icons.icon_key("Recipe book") == "Cookbook"


def test_unknown_or_empty_names_draw_the_fallback():
    for name in ("Campfire", "", None, "  "):
        assert icons.icon_key(name) == icons.FALLBACK
        svg = str(icons.render_icon(name, "Something"))
        assert svg.startswith("<svg") and "icon-fallback" in svg


def test_icons_are_self_contained_line_drawings():
    for name, body in icons.ICONS.items():
        svg = str(icons.render_icon(name))
        assert 'viewBox="0 0 24 24"' in svg
        assert 'stroke="currentColor"' in svg and 'stroke-width="1.75"' in svg
        assert 'stroke-linecap="round"' in svg and 'stroke-linejoin="round"' in svg
        assert 'fill="none"' in svg
        assert "http" not in body and "url(" not in body and "<image" not in body, name
        # Only small dots may be filled, and only with the text colour.
        for fill in re.findall(r'fill="([^"]+)"', body):
            assert fill == "currentColor", name


# --- the macro ----------------------------------------------------------------

def test_macro_with_label_is_a_named_image_with_a_title():
    env = _macro_env()
    tpl = env.from_string('{% from "_icons.html" import icon %}{{ icon("Grill", "Grill") }}')
    out = tpl.render()
    assert 'role="img"' in out and 'aria-label="Grill"' in out
    assert "<title>Grill</title>" in out
    assert "aria-hidden" not in out


def test_macro_without_label_is_hidden_from_screen_readers():
    out = _macro_env().from_string(
        '{% from "_icons.html" import icon %}{{ icon("Video") }}'
    ).render()
    assert 'aria-hidden="true"' in out
    assert 'role="img"' not in out and "<title>" not in out


def test_macro_escapes_labels_and_never_raises_on_unknown_names():
    env = Environment(
        loader=DictLoader({"_icons.html": (TEMPLATES / "_icons.html").read_text()}), autoescape=True
    )
    icons.install(env)
    out = env.from_string(
        '{% from "_icons.html" import icon %}{{ icon("Nope", "<b>x</b>") }}'
    ).render()
    assert "icon-fallback" in out
    assert "<b>" not in out and "&lt;b&gt;x&lt;/b&gt;" in out


# --- the recipe page ------------------------------------------------------------

def test_method_chips_carry_the_icon_and_still_link_to_the_filter(tmp_path):
    client, _db, _t = _client(tmp_path, _recipe("ember-chops", "Ember Chops", tags="weeknight, Grill"))
    facts = _facts(client.get("/recipes/ember-chops").text)
    chip = re.search(r'<a class="method-chip" href="([^"]+)"[^>]*>(.*?)</a>', facts, re.S)
    assert chip is not None
    assert chip.group(1) == "/?tag=Grill"
    assert "<svg" in chip.group(2) and "icon-grill" in chip.group(2)
    assert 'aria-hidden="true"' in chip.group(2)
    assert chip.group(2).endswith("Grill")


def _save(client: TestClient, token: str, fields: list[str]) -> None:
    resp = client.post(
        "/settings/recipe-page",
        data={"csrf_token": token, "field": fields},
        follow_redirects=False,
    )
    assert resp.status_code == 303


def test_source_icon_is_off_to_start_and_shows_only_when_ticked(tmp_path):
    assert "Source icon" in page_fields.PAGE_FIELDS
    assert "Source icon" not in page_fields.DEFAULT_PAGE_FIELDS
    assert "Source icon" not in page_fields.plain_fact_fields(page_fields.PAGE_FIELDS)
    client, _db, token = _client(
        tmp_path, _recipe("paper-scones", "Paper Scones", tags="Oven", source_type="Recipe book")
    )
    assert "recipe-source-type" not in client.get("/recipes/paper-scones").text

    _save(client, token, [*page_fields.DEFAULT_PAGE_FIELDS, "Source icon"])
    facts = _facts(client.get("/recipes/paper-scones").text)
    fact = re.search(r'<span class="recipe-fact recipe-source-type"[^>]*>(.*?)</span>\s*$', facts, re.M | re.S)
    assert fact is not None
    assert "icon-cookbook" in fact.group(1)
    assert "Cookbook" in fact.group(1)


def test_source_icon_ticked_but_no_source_type_shows_nothing(tmp_path):
    client, _db, token = _client(tmp_path, _recipe("bare-toast", "Bare Toast"))
    _save(client, token, ["Source icon"])
    assert "recipe-source-type" not in client.get("/recipes/bare-toast").text


def test_page_without_method_tags_has_no_icon_wrapper(tmp_path):
    client, _db, _t = _client(tmp_path, _recipe("plain-salad", "Plain Salad", tags="picnic"))
    html = client.get("/recipes/plain-salad").text
    assert "recipe-methods" not in html
    assert "method-chip" not in _facts(html)


# --- the recipe list --------------------------------------------------------------

def test_list_rows_show_up_to_three_named_method_icons(tmp_path):
    client, _db, _t = _client(
        tmp_path,
        _recipe("four-ways", "Four Ways Wings", tags="Grill, smoker, party, Oven, Air fryer"),
        _recipe("cold-bowl", "Cold Noodle Bowl", tags="No cook"),
        _recipe("plain-rice", "Plain Rice", tags="side"),
    )
    html = client.get("/").text

    row = _row(html, "four-ways")
    labels = re.findall(r'role="img" aria-label="([^"]+)"><title>([^<]+)</title>', row)
    assert [a for a, _ in labels] == ["Grill", "Smoker", "Oven"]
    assert all(a == t for a, t in labels)

    assert 'aria-label="No cook"' in _row(html, "cold-bowl")

    plain = _row(html, "plain-rice")
    assert "row-methods" not in plain and "<svg" not in plain


def test_htmx_table_partial_also_shows_icons(tmp_path):
    client, _db, _t = _client(tmp_path, _recipe("slow-beans", "Slow Beans", tags="Slow cooker"))
    html = client.get("/?q=beans", headers={"HX-Request": "true"}).text
    assert html.lstrip().startswith('<div id="recipe-table">')
    assert 'aria-label="Slow cooker"' in _row(html, "slow-beans")


# --- large method icons beside the title ------------------------------------------

def _h1(html: str) -> str:
    match = re.search(r"<h1[^>]*>.*?</h1>", html, re.S)
    assert match is not None
    return match.group(0)


def test_title_shows_linked_method_icons_bound_to_the_last_word(tmp_path):
    title = "Grandma's Slow-Roasted Sunday Pot Roast With Root Vegetables"
    client, _db, _t = _client(
        tmp_path, _recipe("pot-roast", title, tags="Slow cooker, family, Oven, Stovetop, Grill")
    )
    h1 = _h1(client.get("/recipes/pot-roast").text)
    assert f'aria-label="{title}"'.replace("'", "&#39;") in h1
    links = re.findall(r'<a class="title-method" href="([^"]+)">(.*?)</a>', h1, re.S)
    assert [href for href, _ in links] == ["/?tag=Slow+cooker", "/?tag=Oven", "/?tag=Stovetop"]
    for (_href, svg), name in zip(links, ["Slow cooker", "Oven", "Stovetop"]):
        assert f'role="img" aria-label="{name}"' in svg and f"<title>{name}</title>" in svg
    # The last word and the icons share one no-wrap span, so the icons never part from the title.
    last = re.search(r'<span class="title-last">(\w+)<span class="title-methods">', h1)
    assert last is not None and last.group(1) == "Vegetables"


def test_one_word_title_and_title_without_methods(tmp_path):
    client, _db, _t = _client(
        tmp_path,
        _recipe("toast", "Toast", tags="Grill"),
        _recipe("plain-rice", "Plain Rice", tags="side"),
    )
    h1 = _h1(client.get("/recipes/toast").text)
    assert '<span class="title-last">Toast<span class="title-methods">' in h1
    assert "<h1>Plain Rice</h1>" in client.get("/recipes/plain-rice").text


def test_title_icons_follow_the_cooking_method_choice(tmp_path):
    client, _db, token = _client(tmp_path, _recipe("toast", "Toast", tags="Grill"))
    _save(client, token, ["Servings"])
    html = client.get("/recipes/toast").text
    assert "title-methods" not in html and "<h1>Toast</h1>" in html


def test_method_icons_have_a_tinted_accent_shape():
    for name in methods.METHODS:
        assert icons.ICONS[name].count('class="ic-accent"') >= 1, name
