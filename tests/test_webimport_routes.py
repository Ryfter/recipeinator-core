"""Tests for the web page import routes."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi.templating import Jinja2Templates

from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web.webimport_routes import register_webimport_routes
import recipeinator.web.webimport_routes as routes_module
from recipeinator.webimport import Result


MARKDOWN = render_markdown(
    Recipe(
        title="Test Soup",
        recipe_id="test-soup",
        info={"Servings": "2"},
        ingredients=[
            Ingredient(amount="1", unit="cup", name="Flour", preparation=None)
        ],
        instructions=["Mix and cook."],
        story="A simple soup for tests.",
        instruction_groups={},
    )
)


def make_client(tmp_path, importer):
    app = FastAPI()
    app.state.csrf_token = "test-token"
    templates = Jinja2Templates(
        directory=str(Path(routes_module.__file__).parent / "templates")
    )
    db_path = tmp_path / "recipes.db"
    register_webimport_routes(app, templates, db_path=db_path, importer=importer)
    return TestClient(app), db_path


def ok_importer(url):
    return Result(True, MARKDOWN, "Test Soup", ())


def failing_importer(url):
    return Result(False, "", "", ("No recipe was found on that page.",))


def seed(db_path, markdown=MARKDOWN):
    with open_store(db_path) as store:
        store.add_markdown(markdown)


def test_get_import_web_form(tmp_path):
    client, _db_path = make_client(tmp_path, ok_importer)
    response = client.get("/import/web")
    assert response.status_code == 200
    assert 'name="url"' in response.text
    assert 'type="url"' in response.text
    assert 'name="csrf_token"' in response.text
    assert "Fetch recipe" in response.text
    assert "nothing is saved until" in response.text.casefold()
    assert "cook reviews it" in response.text.casefold()


def test_post_failure_lists_problems(tmp_path):
    client, _db_path = make_client(tmp_path, failing_importer)
    response = client.post(
        "/import/web",
        data={"url": "https://example.com/recipe", "csrf_token": "test-token"},
    )
    assert response.status_code == 200
    assert "No recipe was found on that page." in response.text
    assert 'name="url"' in response.text
    assert 'name="csrf_token"' in response.text


def test_post_success_shows_review(tmp_path):
    client, _db_path = make_client(tmp_path, ok_importer)
    response = client.post(
        "/import/web",
        data={"url": "https://example.com/recipe", "csrf_token": "test-token"},
    )
    assert response.status_code == 200
    assert "Test Soup" in response.text
    assert 'name="markdown"' in response.text
    assert "Flour" in response.text
    assert "Save recipe" in response.text
    assert "/import/web/save" in response.text
    assert 'name="csrf_token"' in response.text


def test_post_success_duplicate_notice(tmp_path):
    client, db_path = make_client(tmp_path, ok_importer)
    seed(db_path)
    response = client.post(
        "/import/web",
        data={"url": "https://example.com/recipe", "csrf_token": "test-token"},
    )
    assert response.status_code == 200
    assert "test-soup" in response.text
    assert "already exists" in response.text
    assert "new id" in response.text


def test_save_new_recipe_redirects(tmp_path):
    client, _db_path = make_client(tmp_path, ok_importer)
    response = client.post(
        "/import/web/save",
        data={"markdown": MARKDOWN, "csrf_token": "test-token"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/recipes/test-soup"


def test_save_duplicate_gets_new_id(tmp_path):
    client, db_path = make_client(tmp_path, ok_importer)
    seed(db_path)
    first = client.post(
        "/import/web/save",
        data={"markdown": MARKDOWN, "csrf_token": "test-token"},
        follow_redirects=False,
    )
    assert first.status_code == 303
    assert first.headers["location"] == "/recipes/test-soup-2"
    second = client.post(
        "/import/web/save",
        data={"markdown": MARKDOWN, "csrf_token": "test-token"},
        follow_redirects=False,
    )
    assert second.status_code == 303
    assert second.headers["location"] == "/recipes/test-soup-3"


def test_save_duplicate_preserves_edited_markdown(tmp_path):
    client, db_path = make_client(tmp_path, ok_importer)
    seed(db_path)
    edited = MARKDOWN.replace("Flour", "Oat flour")
    assert edited != MARKDOWN
    response = client.post(
        "/import/web/save",
        data={"markdown": edited, "csrf_token": "test-token"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/recipes/test-soup-2"


def test_save_problems_returns_review_page(tmp_path):
    client, _db_path = make_client(tmp_path, ok_importer)
    response = client.post(
        "/import/web/save",
        data={"markdown": "", "csrf_token": "test-token"},
        follow_redirects=False,
    )
    assert response.status_code == 200
    assert 'name="markdown"' in response.text
    assert 'name="csrf_token"' in response.text
    assert "Problems" in response.text
    assert "Save recipe" in response.text


def test_csrf_field_present(tmp_path):
    client, _db_path = make_client(tmp_path, ok_importer)
    get_response = client.get("/import/web")
    assert 'name="csrf_token"' in get_response.text
    review_response = client.post(
        "/import/web",
        data={"url": "https://example.com/recipe", "csrf_token": "test-token"},
    )
    assert review_response.status_code == 200
    assert 'name="csrf_token"' in review_response.text
