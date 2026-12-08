import io
import json
from urllib.parse import urlencode
import zipfile

import pytest
from fastapi.testclient import TestClient

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.private_flag import apply_private_to_markdown, is_private_recipe
from recipeinator.share import export_zip, public_copy
from recipeinator.store import open_store
from recipeinator.web import create_app


def make_md(recipe_id, title, *, private=False, variant_of=None):
    info = [
        f"| Recipe ID | {recipe_id} |",
        "| Status | Untested |",
    ]
    if variant_of:
        info.append(f"| Variant of | {variant_of} |")
    if private:
        info.append("| Private | Yes |")
    return (
        f"# {title}\n\n"
        "## Recipe Info\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        + "\n".join(info)
        + "\n\n## Ingredient List\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n"
        "|---:|---|---|---|\n"
        "| 1 | cup | Flour | |\n\n"
        "## Instructions\n\n"
        "1. Mix well.\n"
    )


def add_recipe(db_path, markdown):
    with open_store(db_path) as store:
        problems = store.add_markdown(markdown)
    assert problems == []


def stored_markdown(db_path, recipe_id):
    with open_store(db_path) as store:
        return store.get_markdown(recipe_id)


def make_client(tmp_path):
    db_path = tmp_path / "recipes.db"
    app = create_app(db_path)
    client = TestClient(app)
    return db_path, app, client


def zip_texts(data):
    texts = {}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            texts[name] = archive.read(name).decode("utf-8", errors="ignore")
    return texts


def test_canonical_private_yes_and_absent_otherwise():
    private_recipe = parse_markdown(make_md("secretzebra-soup", "Secretzebra Soup", private=True))
    rendered = render_markdown(private_recipe)
    assert "| Private | Yes |" in rendered
    assert is_private_recipe(private_recipe)

    not_private = parse_markdown(
        make_md("secretzebra-soup", "Secretzebra Soup", private=True).replace(
            "| Private | Yes |", "| Private | No |"
        )
    )
    rendered_not_private = render_markdown(not_private)
    assert "| Private |" not in rendered_not_private
    assert not is_private_recipe(not_private)


def test_private_value_maybe_is_rejected_by_render():
    recipe = parse_markdown(
        make_md("secretzebra-soup", "Secretzebra Soup", private=True).replace(
            "| Private | Yes |", "| Private | Maybe |"
        )
    )
    with pytest.raises(ValueError):
        render_markdown(recipe)


def test_apply_private_to_markdown_insert_and_remove():
    plain = make_md("plain-stew", "Plain Stew")
    marked = apply_private_to_markdown(plain, True)
    assert "| Private | Yes |" in marked
    unmarked = apply_private_to_markdown(marked, False)
    assert "| Private |" not in unmarked


def test_store_private_filter_and_update_info(tmp_path):
    db_path = tmp_path / "recipes.db"
    add_recipe(db_path, make_md("secretzebra-soup", "Secretzebra Soup", private=True))
    add_recipe(db_path, make_md("yellow-stew", "Yellow Public Stew"))

    with open_store(db_path) as store:
        yes_rows = store.list_recipes(private="yes")
        no_rows = store.list_recipes(private="no")
        bool_rows = store.list_recipes(private=True)
        all_rows = store.list_recipes()
        assert [row.recipe_id for row in yes_rows] == ["secretzebra-soup"]
        assert [row.recipe_id for row in bool_rows] == ["secretzebra-soup"]
        assert [row.recipe_id for row in no_rows] == ["yellow-stew"]
        assert {row.recipe_id for row in all_rows} == {"secretzebra-soup", "yellow-stew"}

        store.set_private("yellow-stew", True)
        assert store.get("yellow-stew").info.get("Private") == "Yes"
        store.update_info("yellow-stew", {"Private": ""})
        assert "Private" not in store.get("yellow-stew").info
        with pytest.raises(ValueError):
            store.update_info("yellow-stew", {"Private": "Maybe"})


def test_store_bulk_private(tmp_path):
    db_path = tmp_path / "recipes.db"
    add_recipe(db_path, make_md("secretzebra-soup", "Secretzebra Soup"))
    add_recipe(db_path, make_md("yellow-stew", "Yellow Public Stew"))

    with open_store(db_path) as store:
        applied = store.bulk_apply(
            ["secretzebra-soup", "yellow-stew"], field="private", value="Yes"
        )
        assert applied == 2
        assert store.get("secretzebra-soup").info.get("Private") == "Yes"
        assert store.get("yellow-stew").info.get("Private") == "Yes"

        store.bulk_apply(["secretzebra-soup"], field="private", value="Not private")
        assert "Private" not in store.get("secretzebra-soup").info
        with pytest.raises(ValueError):
            store.bulk_apply(["yellow-stew"], field="private", value="Maybe")


def test_public_export_excludes_private_entirely_and_counts(tmp_path):
    private_recipe = parse_markdown(
        make_md("secretzebra-soup", "Secretzebra Hidden Soup", private=True)
    )
    public_recipe = parse_markdown(make_md("yellow-stew", "Yellow Public Stew"))
    variant_recipe = parse_markdown(
        make_md(
            "variant-public-stew",
            "Variant Public Stew",
            variant_of="secretzebra-soup",
        )
    )

    data = export_zip(
        [private_recipe, public_recipe, variant_recipe],
        public=True,
        today="2026-01-02",
    )
    texts = zip_texts(data)
    manifest = json.loads(texts["manifest.json"])
    joined = "\n".join(texts.values())

    assert manifest["count"] == 2
    assert manifest["excluded_private_count"] == 1
    assert manifest["private_excluded_count"] == 1
    assert manifest["recipes"] == ["variant-public-stew", "yellow-stew"]
    assert "secretzebra" not in joined
    assert "Secretzebra Hidden Soup" not in joined
    assert "Variant of" not in texts["recipes/variant-public-stew.json"]


def test_normal_export_includes_private():
    private_recipe = parse_markdown(
        make_md("secretzebra-soup", "Secretzebra Hidden Soup", private=True)
    )
    public_recipe = parse_markdown(make_md("yellow-stew", "Yellow Public Stew"))

    data = export_zip([private_recipe, public_recipe], public=False, today="2026-01-02")
    texts = zip_texts(data)
    manifest = json.loads(texts["manifest.json"])

    assert manifest["count"] == 2
    assert manifest.get("excluded_private_count", 0) == 0
    assert "secretzebra-soup" in manifest["recipes"]
    assert "| Private | Yes |" not in texts["recipes/secretzebra-soup.json"]
    assert '"Private": "Yes"' in texts["recipes/secretzebra-soup.json"]


def test_public_copy_drops_private_field():
    recipe = parse_markdown(make_md("secretzebra-soup", "Secretzebra Soup", private=True))
    copied = public_copy(recipe)
    assert "Private" not in copied.info


def test_web_recipe_page_badge_and_edit_checkbox(tmp_path):
    db_path, app, client = make_client(tmp_path)
    add_recipe(db_path, make_md("secretzebra-soup", "Secretzebra Soup", private=True))
    add_recipe(db_path, make_md("yellow-stew", "Yellow Public Stew"))

    page = client.get("/recipes/secretzebra-soup")
    assert page.status_code == 200
    assert 'class="private-badge">Private</span>' in page.text
    assert 'name="private" value="yes" checked' in page.text

    public_page = client.get("/recipes/yellow-stew")
    assert 'class="private-badge"' not in public_page.text
    assert 'name="private" value="yes" checked' not in public_page.text

    edit_page = client.get("/recipes/secretzebra-soup/edit")
    assert edit_page.status_code == 200
    assert 'name="private" value="yes" checked' in edit_page.text

    plain_edit = client.get("/recipes/yellow-stew/edit")
    assert 'name="private" value="yes" checked' not in plain_edit.text


def test_web_edit_checkbox_saves_private(tmp_path):
    db_path, app, client = make_client(tmp_path)
    add_recipe(db_path, make_md("plain-stew", "Plain Stew"))
    token = app.state.csrf_token
    original = stored_markdown(db_path, "plain-stew")

    response = client.post(
        "/recipes/plain-stew/edit",
        data={
            "csrf_token": token,
            "markdown": original,
            "private_form": "1",
            "private": "yes",
        },
    )
    assert response.status_code == 200
    assert "| Private | Yes |" in stored_markdown(db_path, "plain-stew")

    current = stored_markdown(db_path, "plain-stew")
    response = client.post(
        "/recipes/plain-stew/edit",
        data={
            "csrf_token": token,
            "markdown": current,
            "private_form": "1",
        },
    )
    assert response.status_code == 200
    assert "| Private |" not in stored_markdown(db_path, "plain-stew")


def test_web_private_route_and_csrf(tmp_path):
    db_path, app, client = make_client(tmp_path)
    add_recipe(db_path, make_md("plain-stew", "Plain Stew"))
    token = app.state.csrf_token

    blocked = client.post(
        "/recipes/plain-stew/private",
        data={"private": "yes"},
        follow_redirects=False,
    )
    assert blocked.status_code == 403
    assert "| Private |" not in stored_markdown(db_path, "plain-stew")

    response = client.post(
        "/recipes/plain-stew/private",
        data={"csrf_token": token, "private": "yes"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "| Private | Yes |" in stored_markdown(db_path, "plain-stew")

    response = client.post(
        "/recipes/plain-stew/private",
        data={"csrf_token": token, "private": "no"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "| Private |" not in stored_markdown(db_path, "plain-stew")


def test_web_filter_private_yes_no(tmp_path):
    db_path, app, client = make_client(tmp_path)
    add_recipe(db_path, make_md("secretzebra-soup", "Secretzebra Unique Soup", private=True))
    add_recipe(db_path, make_md("yellow-stew", "Yellowoptics Unique Stew"))

    home = client.get("/")
    assert home.status_code == 200
    assert 'name="private"' in home.text
    assert 'value="yes"' in home.text
    assert 'value="no"' in home.text

    yes_page = client.get("/?private=yes")
    assert "Secretzebra Unique Soup" in yes_page.text
    assert "Yellowoptics Unique Stew" not in yes_page.text

    no_page = client.get("/?private=no")
    assert "Yellowoptics Unique Stew" in no_page.text
    assert "Secretzebra Unique Soup" not in no_page.text


def test_web_bulk_existing_endpoint_private(tmp_path):
    db_path, app, client = make_client(tmp_path)
    add_recipe(db_path, make_md("plain-stew", "Plain Stew"))
    token = app.state.csrf_token

    response = client.post(
        "/bulk",
        data={
            "csrf_token": token,
            "ids": "plain-stew",
            "field": "private",
            "value": "Yes",
        },
    )
    assert response.status_code == 200
    assert "| Private | Yes |" in stored_markdown(db_path, "plain-stew")

    response = client.post(
        "/bulk",
        data={
            "csrf_token": token,
            "ids": "plain-stew",
            "field": "private",
            "value": "No",
        },
    )
    assert response.status_code == 200
    assert "| Private |" not in stored_markdown(db_path, "plain-stew")


def test_web_bulk_private_route_and_csrf(tmp_path):
    db_path, app, client = make_client(tmp_path)
    add_recipe(db_path, make_md("plain-stew", "Plain Stew"))
    token = app.state.csrf_token

    blocked = client.post(
        "/bulk/private",
        data={"ids": "plain-stew", "private": "yes"},
        follow_redirects=False,
    )
    assert blocked.status_code == 403

    response = client.post(
        "/bulk/private",
        data={
            "csrf_token": token,
            "ids": "plain-stew",
            "private": "yes",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "| Private | Yes |" in stored_markdown(db_path, "plain-stew")

    response = client.post(
        "/bulk/private",
        data={
            "csrf_token": token,
            "ids": "plain-stew",
            "private": "no",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "| Private |" not in stored_markdown(db_path, "plain-stew")


def test_web_public_export_excludes_and_reports_count(tmp_path):
    db_path, app, client = make_client(tmp_path)
    add_recipe(db_path, make_md("secretzebra-soup", "Secretzebra Hidden Soup", private=True))
    add_recipe(db_path, make_md("yellow-stew", "Yellow Public Stew"))
    token = app.state.csrf_token

    public_response = client.post(
        "/export",
        content=urlencode([
            ("csrf_token", token),
            ("ids", "secretzebra-soup"),
            ("ids", "yellow-stew"),
            ("public", "1"),
        ]),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert public_response.status_code == 200
    assert public_response.headers["X-Excluded-Private-Count"] == "1"
    texts = zip_texts(public_response.content)
    manifest = json.loads(texts["manifest.json"])
    assert manifest["count"] == 1
    assert manifest["excluded_private_count"] == 1
    assert "secretzebra" not in "\n".join(texts.values())

    normal_response = client.post(
        "/export",
        content=urlencode([
            ("csrf_token", token),
            ("ids", "secretzebra-soup"),
            ("ids", "yellow-stew"),
        ]),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert normal_response.status_code == 200
    assert normal_response.headers["X-Excluded-Private-Count"] == "0"
    normal_texts = zip_texts(normal_response.content)
    normal_manifest = json.loads(normal_texts["manifest.json"])
    assert normal_manifest["count"] == 2
    assert "secretzebra-soup" in normal_manifest["recipes"]
