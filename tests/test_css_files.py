import pytest
from fastapi.testclient import TestClient

from csshelp import base_html
from recipeinator.store import open_store
from recipeinator.web import create_app
from test_unitpref import RECIPE_ID, _recipe_markdown


@pytest.fixture()
def client(tmp_path):
    db_path = tmp_path / "css.db"
    app = create_app(db_path)
    with open_store(db_path) as store:
        assert not store.add_markdown(_recipe_markdown())
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def test_base_html_has_no_inline_style_block():
    assert "<style" not in base_html()


def test_app_css_loads_before_theme_css():
    html = base_html()
    assert html.index("/static/app.css") < html.index("/static/theme.css")


def test_static_css_is_served_with_etag(client):
    r = client.get("/static/app.css")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/css")
    assert "etag" in r.headers


def test_every_page_links_app_css(client):
    paths = ["/", "/settings", "/recipes/" + RECIPE_ID]
    assert len(paths) == 3
    for path in paths:
        r = client.get(path)
        assert r.status_code == 200, path
        assert "/static/app.css" in r.text, path
