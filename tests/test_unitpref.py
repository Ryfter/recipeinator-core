import re
from dataclasses import MISSING, fields

import pytest
from fastapi.testclient import TestClient

from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app

RECIPE_ID = "unitpref-cake"
CONVERTED_HINT = "Converted for display; the saved recipe is unchanged."


def _recipe_markdown() -> str:
    values = {
        "recipe_id": RECIPE_ID,
        "id": RECIPE_ID,
        "title": "Unitpref Cake",
        "name": "Unitpref Cake",
        "info": {"Servings": "4", "Status": "Untested"},
        "ingredients": [
            Ingredient(amount="1", unit="cup", name="flour", preparation=None),
            Ingredient(amount="2", unit="tbsp", name="sugar", preparation=None),
            Ingredient(amount="8", unit="oz", name="chocolate", preparation=None),
        ],
        "instructions": ["Mix flour and sugar.", "Bake for 20 minutes."],
        "ingredient_groups": {},
        "instruction_groups": {},
        "groups": {},
        "notes": "",
        "story": "",
        "source_note": "",
        "picture": "",
        "pictures": [],
        "version": "",
    }
    kwargs = {}
    for field in fields(Recipe):
        if field.name in values:
            kwargs[field.name] = values[field.name]
        elif field.default is not MISSING or field.default_factory is not MISSING:
            continue
        else:
            annotation = str(field.type).lower()
            if "dict" in annotation or "group" in field.name:
                kwargs[field.name] = {}
            elif "list" in annotation or "ingredient" in field.name or "instruction" in field.name:
                kwargs[field.name] = []
            elif "bool" in annotation:
                kwargs[field.name] = False
            elif "int" in annotation:
                kwargs[field.name] = 0
            else:
                kwargs[field.name] = ""
    recipe = Recipe(**kwargs)
    info = dict(getattr(recipe, "info", {}) or {})
    changed = False
    if not getattr(recipe, "title", ""):
        info.setdefault("Title", "Unitpref Cake")
        changed = True
    if not getattr(recipe, "recipe_id", ""):
        info.setdefault("Recipe ID", RECIPE_ID)
        changed = True
    if changed:
        try:
            recipe.info = info
        except Exception:
            pass
    return render_markdown(recipe)


@pytest.fixture()
def env(tmp_path):
    db_path = tmp_path / "unitpref.db"
    app = create_app(db_path)
    markdown = _recipe_markdown()
    with open_store(db_path) as store:
        problems = store.add_markdown(markdown)
        assert not problems, problems
    client = TestClient(app, raise_server_exceptions=False)
    yield client, app, db_path
    client.close()


def _set_units_cookie(client, value):
    client.cookies.set("units_pref", value)


def _set_cookie_header(response, name="units_pref"):
    get_list = getattr(response.headers, "get_list", None)
    headers = []
    if callable(get_list):
        try:
            headers = list(get_list("set-cookie"))
        except Exception:
            headers = []
    if not headers:
        single = response.headers.get("set-cookie", "")
        headers = [single] if single else []
    for header in headers:
        if header.startswith(name + "="):
            return header
    return ""


def _units_radios(html):
    radios = {}
    for tag in re.findall(r"<input\b[^>]*name=\"units\"[^>]*>", html):
        match = re.search(r"value=\"([^\"]+)\"", tag)
        if match:
            radios[match.group(1)] = "checked" in tag
    return radios


def _units_control(html):
    """The Units choice, which lives in the recipe Menu's Units submenu."""
    menu = html.split('<details id="units"', 1)[1].split("</details>", 1)[0]
    match = re.search(r"class=\"units-control\".*?</p>", menu, re.S)
    assert match is not None
    assert "units-control" not in _ingredients_segment(html)
    return match.group(0)


def _ingredients_segment(html):
    match = re.search(r"id=\"ingredients\".*?</section>", html, re.S)
    assert match is not None
    return match.group(0)


def _control_href(control, label):
    match = re.search(r"href=\"([^\"]+)\"[^>]*>" + label + r"</a>", control)
    return match.group(1) if match else ""


def _recipe_hrefs(html):
    return re.findall(
        r"href=\"(/recipes/" + RECIPE_ID + r"(?:\?[^\"]*)?)\"", html
    )


def test_settings_page_radios_default_and_saved_cookie(env):
    client, app, db_path = env
    response = client.get("/settings")
    assert response.status_code == 200
    html = response.text
    assert "<legend>Units</legend>" in html
    assert "As written in the recipe (default)" in html
    assert "Recipes convert automatically. You can switch any recipe back for one cook from its Units control." in html
    assert _units_radios(html) == {"original": True, "metric": False, "us": False}

    _set_units_cookie(client, "us")
    html = client.get("/settings").text
    assert _units_radios(html) == {"original": False, "metric": False, "us": True}


def test_settings_form_saves_each_units_choice(env):
    client, app, db_path = env
    token = app.state.csrf_token
    for value in ("metric", "us", "original"):
        response = client.post(
            "/settings",
            data={"csrf_token": token, "units": value},
            follow_redirects=False,
        )
        assert response.status_code == 303
        header = _set_cookie_header(response)
        assert header.startswith("units_pref=" + value)
        assert "31536000" in header
        assert "Path=/" in header
        assert "samesite=lax" in header.lower()
        assert "httponly" in header.lower()
        _set_units_cookie(client, value)
        html = client.get("/settings").text
        radios = _units_radios(html)
        assert radios[value] is True
        assert sum(1 for checked in radios.values() if checked) == 1


def test_settings_invalid_units_value_becomes_original(env):
    client, app, db_path = env
    token = app.state.csrf_token
    for bad_value in ("bogus-value", ""):
        response = client.post(
            "/settings",
            data={"csrf_token": token, "units": bad_value},
            follow_redirects=False,
        )
        assert response.status_code == 303
        header = _set_cookie_header(response)
        assert header.startswith("units_pref=original")
    _set_units_cookie(client, "original")
    html = client.get("/settings").text
    assert _units_radios(html) == {"original": True, "metric": False, "us": False}


def test_recipe_cookie_metric_converts_with_saved_hint(env):
    client, app, db_path = env
    _set_units_cookie(client, "metric")
    response = client.get("/recipes/" + RECIPE_ID)
    assert response.status_code == 200
    segment = _ingredients_segment(response.text)
    assert "240" in segment
    assert "ml" in segment
    assert "cup" not in segment
    assert "Shown in metric (your saved setting). Choose Original to see it as written." in segment
    assert CONVERTED_HINT not in segment
    control = _units_control(response.text)
    assert "units=original" in _control_href(control, "Original")
    assert _control_href(control, "Metric") == ""
    assert "units=us" in _control_href(control, "US")


def test_recipe_cookie_us_hint(env):
    client, app, db_path = env
    _set_units_cookie(client, "us")
    html = client.get("/recipes/" + RECIPE_ID).text
    assert "Shown in US (your saved setting). Choose Original to see it as written." in html


def test_units_original_param_overrides_metric_cookie_and_keeps_scale(env):
    client, app, db_path = env
    _set_units_cookie(client, "metric")
    response = client.get("/recipes/" + RECIPE_ID + "?units=original&scale=2")
    assert response.status_code == 200
    segment = _ingredients_segment(response.text)
    assert "cup" in segment
    assert "240" not in segment
    assert CONVERTED_HINT not in segment
    assert "your saved setting" not in segment
    control = _units_control(response.text)
    assert _control_href(control, "Original") == ""
    metric_href = _control_href(control, "Metric")
    assert "units=metric" in metric_href
    assert "scale=2" in metric_href
    assert "units=us" in _control_href(control, "US")


def test_cookie_metric_original_link_keeps_scale(env):
    client, app, db_path = env
    _set_units_cookie(client, "metric")
    html = client.get("/recipes/" + RECIPE_ID + "?scale=2").text
    segment = _ingredients_segment(html)
    assert "480" in segment
    original_href = _control_href(_units_control(html), "Original")
    assert "units=original" in original_href
    assert "scale=2" in original_href


def test_units_us_param_overrides_metric_cookie(env):
    client, app, db_path = env
    _set_units_cookie(client, "metric")
    html = client.get("/recipes/" + RECIPE_ID + "?units=us").text
    segment = _ingredients_segment(html)
    assert "cup" in segment
    assert "240" not in segment
    assert CONVERTED_HINT in segment
    assert "your saved setting" not in segment
    control = _units_control(html)
    assert _control_href(control, "US") == ""
    assert "units=original" in _control_href(control, "Original")
    assert "units=metric" in _control_href(control, "Metric")


def test_cookie_original_keeps_todays_links(env):
    client, app, db_path = env
    _set_units_cookie(client, "original")
    html = client.get("/recipes/" + RECIPE_ID).text
    segment = _ingredients_segment(html)
    assert "cup" in segment
    assert CONVERTED_HINT not in segment
    control = _units_control(html)
    assert _control_href(control, "Original") == ""
    assert "units=original" not in control
    assert "units=metric" in _control_href(control, "Metric")
    assert "units=us" in _control_href(control, "US")


def test_no_cookie_defaults_to_original(env):
    client, app, db_path = env
    html = client.get("/recipes/" + RECIPE_ID).text
    assert "cup" in _ingredients_segment(html)
    control = _units_control(html)
    assert _control_href(control, "Original") == ""
    assert "units=original" not in control


def test_cook_mode_link_carries_units_only_when_param_present(env):
    client, app, db_path = env
    _set_units_cookie(client, "metric")
    html = client.get("/recipes/" + RECIPE_ID).text
    cook_match = re.search(r"href=\"([^\"]*/cook[^\"]*)\"[^>]*>Cook mode</a>", html)
    assert cook_match is not None
    assert "units=" not in cook_match.group(1)

    html = client.get("/recipes/" + RECIPE_ID + "?units=us&scale=2").text
    cook_match = re.search(r"href=\"([^\"]*/cook[^\"]*)\"[^>]*>Cook mode</a>", html)
    assert cook_match is not None
    assert "units=us" in cook_match.group(1)
    assert "scale=2" in cook_match.group(1)


def test_print_page_honors_cookie_and_param(env):
    client, app, db_path = env
    _set_units_cookie(client, "metric")
    html = client.get("/recipes/" + RECIPE_ID + "/print?size=full&style=plain").text
    assert "240" in html
    assert "ml" in html
    hrefs = _recipe_hrefs(html)
    assert hrefs
    assert all("units=" not in href for href in hrefs)

    html = client.get(
        "/recipes/" + RECIPE_ID + "/print?size=full&style=plain&units=original"
    ).text
    assert "cup" in html
    assert "240" not in html
    assert any("units=original" in href for href in _recipe_hrefs(html))

    html = client.get(
        "/recipes/" + RECIPE_ID + "/print?size=full&style=plain&units=us"
    ).text
    assert "cup" in html
    assert any("units=us" in href for href in _recipe_hrefs(html))


def test_cook_page_honors_cookie_param_and_scaling(env):
    client, app, db_path = env
    _set_units_cookie(client, "metric")
    html = re.sub(
        r"<style\b[^>]*>.*?</style>", "", client.get("/recipes/" + RECIPE_ID + "/cook").text, flags=re.S
    )
    assert "240" in html
    assert "ml" in html
    hrefs = _recipe_hrefs(html)
    assert hrefs
    assert all("units=" not in href for href in hrefs)

    html = re.sub(
        r"<style\b[^>]*>.*?</style>",
        "",
        client.get("/recipes/" + RECIPE_ID + "/cook?units=original").text,
        flags=re.S,
    )
    assert "cup" in html
    assert "240" not in html
    assert any("units=original" in href for href in _recipe_hrefs(html))

    _set_units_cookie(client, "original")
    html = re.sub(
        r"<style\b[^>]*>.*?</style>",
        "",
        client.get("/recipes/" + RECIPE_ID + "/cook?scale=2&units=metric").text,
        flags=re.S,
    )
    assert "480" in html
    assert "ml" in html
    assert any(
        "scale=2" in href and "units=metric" in href for href in _recipe_hrefs(html)
    )


def test_invalid_units_param_falls_back_to_cookie(env):
    client, app, db_path = env
    _set_units_cookie(client, "metric")
    html = client.get("/recipes/" + RECIPE_ID + "?units=bogus-value").text
    segment = _ingredients_segment(html)
    assert "240" in segment
    assert "ml" in segment


def test_stored_markdown_unchanged_after_converted_views(env):
    client, app, db_path = env
    _set_units_cookie(client, "metric")
    client.get("/recipes/" + RECIPE_ID)
    client.get("/recipes/" + RECIPE_ID + "?units=us")
    client.get("/recipes/" + RECIPE_ID + "/print?size=full&style=plain")
    client.get("/recipes/" + RECIPE_ID + "/cook")
    with open_store(db_path) as store:
        recipe = store.get(RECIPE_ID)
        markdown = store.get_markdown(RECIPE_ID)
    assert recipe is not None
    assert [item.unit for item in recipe.ingredients] == ["cup", "tbsp", "oz"]
    assert [item.amount for item in recipe.ingredients] == ["1", "2", "8"]
    assert "cup" in markdown
