"""Tests for the recipes-first main list: compact toolbar, Filter/Export overlays, and floating bulk bar."""

from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
import re

from fastapi.testclient import TestClient
from csshelp import css_text

from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app


def _make_recipe(
    recipe_id: str,
    title: str,
    *,
    info: dict[str, str] | None = None,
    ingredients: list[Ingredient] | None = None,
) -> Recipe:
    full_info = {"Recipe ID": recipe_id, "Status": "Untested"}
    if info:
        full_info.update(info)
    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info=full_info,
        ingredients=ingredients or [Ingredient("1", "cup", "red lentils", None)],
        instructions=["Simmer until tender."],
    )


def _open_details_ids(html: str) -> list[str]:
    return re.findall(r'<details\b[^>]*\bid="([^"]+)"[^>]*\bopen\b', html)


class _FormNestingChecker(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.depth = 0
        self.max_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "form":
            self.depth += 1
            if self.depth > self.max_depth:
                self.max_depth = self.depth

    def handle_endtag(self, tag: str) -> None:
        if tag == "form" and self.depth > 0:
            self.depth -= 1


def _seed_app(tmp_path: Path) -> tuple[Path, TestClient, str]:
    db_path = tmp_path / "main_list.db"
    recipes = [
        _make_recipe(
            "thyme-lentil-soup",
            "Thyme Lentil Soup",
            info={
                "Category": "Dinner",
                "Status": "Regular rotation",
                "Shared by": "Nora Vance",
                "Tags": "savory, soup",
                "Cookbooks": "Winter Bowl",
                "Flag": "Thumbs up",
                "Rating": "5",
                "Import review": "Needs review",
            },
            ingredients=[
                Ingredient("1", "cup", "red lentils", None),
                Ingredient("2", "tsp", "fresh thyme", "chopped"),
            ],
        ),
        _make_recipe(
            "maple-oat-scones",
            "Maple Oat Scones",
            info={
                "Category": "Breakfast",
                "Status": "Untested",
                "Tags": "baking",
                "Cookbooks": "Morning Table",
                "Rating": "3",
            },
            ingredients=[Ingredient("2", "cups", "rolled oats", None)],
        ),
    ]
    with open_store(db_path) as st:
        for rec in recipes:
            assert st.add_markdown(render_markdown(rec)) == []
    app = create_app(db_path)
    return db_path, TestClient(app), app.state.csrf_token


def test_main_page_default_toolbar_closed_overlays_and_valid_forms(tmp_path: Path) -> None:
    _, client, _ = _seed_app(tmp_path)

    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text

    # Compact list page body class and preserved brand header
    assert '<body class="page-list"' in html
    assert '<header class="topbar">' in html

    # Only search input + Filter button + Export button visible by default; both overlays closed
    assert _open_details_ids(html) == []
    toolbar = html.split('<div class="list-toolbar">', 1)[1].split('<form id="filter-close-form"', 1)[0]
    assert 'type="search" name="q"' in toolbar
    assert '<details id="filter-menu"' in toolbar
    assert '<details id="export-menu"' in toolbar
    # Active filter badge and one-click Clear are hidden by default
    assert 'id="filter-active-badge" class="filter-badge" hidden' in toolbar
    assert 'id="filter-clear-quick" class="btn btn-secondary toolbar-clear" href="/" hidden' in toolbar

    # Primary row holds category, tag, and sort; less-used filters live inside #filter-menu
    for field_name in ("category", "tag", "sort"):
        assert f'name="{field_name}"' in toolbar
    filter_panel = toolbar.split('<details id="filter-menu"', 1)[1].split("</details>", 1)[0]
    assert 'class="recipe-menu-panel filter-overlay-panel"' in filter_panel
    assert 'class="recipe-menu-header"' in filter_panel
    assert 'class="btn-secondary menu-close-btn"' in filter_panel
    assert ">Close</button>" in filter_panel
    for field_name in (
        "ingredient",
        "status",
        "shared_by",
        "cookbook",
        "review",
        "flag",
        "rating",
    ):
        assert f'name="{field_name}"' in filter_panel

    # All export options live inside #export-menu's recipe-menu-panel overlay
    export_panel = toolbar.split('<details id="export-menu"', 1)[1].split("</details>", 1)[0]
    assert 'class="recipe-menu-panel export-overlay-panel"' in export_panel
    assert 'class="recipe-menu-header"' in export_panel
    assert 'class="btn-secondary menu-close-btn"' in export_panel
    assert ">Close</button>" in export_panel
    assert 'id="export-form"' in export_panel
    assert 'action="/export"' in export_panel
    assert 'name="csrf_token"' in export_panel
    assert 'id="export-cookbook" name="cookbook"' in export_panel
    assert 'name="public" value="1"' in export_panel
    assert 'name="public_pictures" value="1"' in export_panel
    assert "Export zip" in export_panel
    assert 'href="/import"' in export_panel

    # Overlay positioning does not push the table down (absolute panels + fixed bulk bar)
    assert "position: absolute;" in css_text()
    assert ".bulk-bar {" in css_text()
    assert "position: fixed;" in css_text()
    assert '#recipe-table form:has(input[name="ids"]:checked) .bulk-bar' in css_text()

    # No nested <form> tags anywhere on the page
    checker = _FormNestingChecker()
    checker.feed(html)
    assert checker.max_depth == 1
    assert checker.depth == 0


def test_filter_and_export_overlays_sticky_close_and_panel_validation(tmp_path: Path) -> None:
    _, client, _ = _seed_app(tmp_path)

    # Allow-listed ?panel= values open the matching overlay only
    r_filter = client.get("/?category=Dinner&sort=rating&dir=desc&panel=filter")
    assert r_filter.status_code == 200
    assert _open_details_ids(r_filter.text) == ["filter-menu"]
    # Close form preserves active filter & sort while omitting panel
    close_form = r_filter.text.split('<form id="filter-close-form"', 1)[1].split("</form>", 1)[0]
    assert 'data-close-url="/?category=Dinner&amp;sort=rating&amp;dir=desc"' in close_form
    assert '<input type="hidden" name="category" value="Dinner">' in close_form
    assert '<input type="hidden" name="sort" value="rating">' in close_form
    assert '<input type="hidden" name="dir" value="desc">' in close_form
    assert 'name="panel"' not in close_form

    r_export = client.get("/?category=Dinner&panel=export")
    assert r_export.status_code == 200
    assert _open_details_ids(r_export.text) == ["export-menu"]
    exp_close = r_export.text.split('<form id="export-close-form"', 1)[1].split("</form>", 1)[0]
    assert 'data-close-url="/?category=Dinner"' in exp_close
    assert '<input type="hidden" name="category" value="Dinner">' in exp_close
    assert 'name="panel"' not in exp_close

    # Following the Close URL closes the overlay while keeping filters active
    r_closed = client.get("/?category=Dinner&sort=rating&dir=desc")
    assert r_closed.status_code == 200
    assert _open_details_ids(r_closed.text) == []
    assert "thyme-lentil-soup" in r_closed.text
    assert "maple-oat-scones" not in r_closed.text

    # Unknown or hostile ?panel= values are ignored with no XSS
    for bad_panel in ("", "bogus", "menu", "bulk", "../etc", "<script>alert(1)</script>"):
        r_bad = client.get("/", params={"panel": bad_panel})
        assert r_bad.status_code == 200
        assert _open_details_ids(r_bad.text) == []
        assert "<script>alert(1)</script>" not in r_bad.text

    # Page script has no outside-click dismiss for overlays and strips ?panel via replaceState
    idx_script = r_filter.text.split("<script>", 1)[1].split("</script>", 1)[0]
    assert 'document.addEventListener("click"' not in idx_script
    assert "window.history.replaceState" in idx_script


def test_active_filter_mark_and_one_click_clear(tmp_path: Path) -> None:
    _, client, _ = _seed_app(tmp_path)

    # Search-only (visible in search box) does not mark advanced filters as active
    r_search = client.get("/?q=lentil")
    assert r_search.status_code == 200
    assert 'id="filter-active-badge" class="filter-badge" hidden' in r_search.text
    assert 'id="filter-clear-quick" class="btn btn-secondary toolbar-clear" href="/" hidden' in r_search.text
    assert 'value="lentil"' in r_search.text

    # Whitespace-only advanced filter does not count as active
    r_ws = client.get("/?ingredient=+++")
    assert r_ws.status_code == 200
    assert 'id="filter-active-badge" class="filter-badge" hidden' in r_ws.text

    # Single active advanced filter shows mark "1" and visible one-click Clear
    r_one = client.get("/?category=Dinner")
    assert r_one.status_code == 200
    assert 'class="btn btn-secondary toolbar-btn is-active"' in r_one.text
    assert 'id="filter-active-badge" class="filter-badge" aria-label="1 active filter">1</span>' in r_one.text
    assert '<a id="filter-clear-quick" class="btn btn-secondary toolbar-clear" href="/">Clear</a>' in r_one.text

    # Multiple active advanced filters show exact count
    r_multi = client.get("/?category=Dinner&tag=savory&rating=4&ingredient=thyme")
    assert r_multi.status_code == 200
    assert 'id="filter-active-badge" class="filter-badge" aria-label="4 active filters">4</span>' in r_multi.text
    assert "thyme-lentil-soup" in r_multi.text
    assert "maple-oat-scones" not in r_multi.text

    # Non-matching filter still shows active mark and one-click Clear to recover
    r_none = client.get("/?cookbook=NoSuchBook")
    assert r_none.status_code == 200
    assert 'id="filter-active-badge" class="filter-badge" aria-label="1 active filter">1</span>' in r_none.text
    assert '<a id="filter-clear-quick" class="btn btn-secondary toolbar-clear" href="/">Clear</a>' in r_none.text
    assert "No recipes found." in r_none.text

    # One-click Clear returns to "/" with all recipes and no active mark
    r_cleared = client.get("/")
    assert r_cleared.status_code == 200
    assert "2 recipes" in r_cleared.text
    assert 'id="filter-active-badge" class="filter-badge" hidden' in r_cleared.text
    assert 'id="filter-clear-quick" class="btn btn-secondary toolbar-clear" href="/" hidden' in r_cleared.text


def test_bulk_bar_hidden_by_default_and_overlay_state_after_posts(tmp_path: Path) -> None:
    _, client, token = _seed_app(tmp_path)

    # Full page GET: bulk bar is hidden by default
    page = client.get("/")
    assert page.status_code == 200
    assert '<div id="bulk-bar" class="bulk-bar" hidden>' in page.text
    assert 'id="bulk-selected-count"' in page.text
    assert 'id="bulk-clear-selection"' in page.text

    # HTMX filter GET returns table fragment with hidden bulk bar
    frag = client.get("/?category=Dinner", headers={"HX-Request": "true"})
    assert frag.status_code == 200
    assert "<html" not in frag.text.lower()
    assert '<div id="bulk-bar" class="bulk-bar" hidden>' in frag.text

    # Bulk POST without CSRF -> 403
    assert (
        client.post(
            "/bulk",
            data={"ids": ["maple-oat-scones"], "field": "tag", "value": "weekend"},
            follow_redirects=False,
        ).status_code
        == 403
    )

    # Plain bulk POST preserves filters/sort and redirects without ?panel= (overlays closed, bulk hidden)
    r_bulk = client.post(
        "/bulk",
        data={
            "csrf_token": token,
            "ids": ["thyme-lentil-soup"],
            "field": "tag",
            "value": "cozy",
            "_f_category": "Dinner",
            "_f_sort": "rating",
            "_f_dir": "desc",
        },
        follow_redirects=False,
    )
    assert r_bulk.status_code == 303
    assert r_bulk.headers["location"] == "/?category=Dinner&sort=rating&dir=desc"
    after_bulk = client.get(r_bulk.headers["location"])
    assert after_bulk.status_code == 200
    assert _open_details_ids(after_bulk.text) == []
    assert '<div id="bulk-bar" class="bulk-bar" hidden>' in after_bulk.text
    assert 'id="filter-active-badge" class="filter-badge" aria-label="1 active filter">1</span>' in after_bulk.text
    assert "cozy" in after_bulk.text

    # HTMX bulk POST returns table fragment with bulk bar hidden again
    r_bulk_htmx = client.post(
        "/bulk",
        data={
            "ids": ["maple-oat-scones"],
            "field": "tag",
            "value": "weekend",
        },
        headers={"HX-Request": "true", "X-CSRF-Token": token},
    )
    assert r_bulk_htmx.status_code == 200
    assert "<html" not in r_bulk_htmx.text.lower()
    assert '<div id="bulk-bar" class="bulk-bar" hidden>' in r_bulk_htmx.text
    assert "weekend" in r_bulk_htmx.text

    # Export POST enforces CSRF and works for cookbook and selected recipes
    assert client.post("/export", data={"cookbook": "Winter Bowl"}).status_code == 403
    r_exp = client.post(
        "/export",
        data={"csrf_token": token, "cookbook": "Winter Bowl"},
    )
    assert r_exp.status_code == 200
    assert r_exp.headers["content-type"] == "application/zip"
