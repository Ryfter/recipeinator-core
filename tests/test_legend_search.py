"""Tests for the cooking-method legend and compact search toolbar on the main recipe list."""

from __future__ import annotations

from pathlib import Path
import re

from fastapi.testclient import TestClient

from csshelp import css_text
from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app, icons


def _recipe(
    recipe_id: str,
    title: str,
    *,
    info: dict[str, str] | None = None,
    ingredients: list[Ingredient] | None = None,
) -> Recipe:
    full_info = {"Recipe ID": recipe_id, "Status": "Regular rotation"}
    if info:
        full_info.update(info)
    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info=full_info,
        ingredients=ingredients or [Ingredient("1", "cup", "chickpeas", None)],
        instructions=["Combine and cook until done."],
    )


def _seed(tmp_path: Path, recipes: list[Recipe]) -> TestClient:
    db_path = tmp_path / "legend_search.db"
    with open_store(db_path) as st:
        for rec in recipes:
            assert st.add_markdown(render_markdown(rec)) == []
    return TestClient(create_app(db_path))


def _legend_html(html: str) -> str:
    match = re.search(r'<details\b[^>]*class="method-legend"[^>]*>.*?</details>', html, re.S)
    assert match is not None, "method-legend <details> not found"
    return match.group(0)


def test_legend_lists_only_used_methods_with_aria_hidden_icons_and_show_all(tmp_path: Path) -> None:
    client = _seed(
        tmp_path,
        [
            _recipe("cedar-trout", "Cedar Trout", info={"Category": "Dinner", "Tags": "Grill, fish"}),
            _recipe("bean-chili", "Bean Chili", info={"Category": "Dinner", "Tags": "Slow cooker, cozy"}),
            _recipe("plain-oats", "Plain Oats", info={"Category": "Breakfast", "Tags": "quick"}),
        ],
    )

    resp = client.get("/")
    assert resp.status_code == 200
    legend = _legend_html(resp.text)

    # Open by default for first visit and works without JS as a native <details>
    assert re.search(r'<details\b[^>]*\bopen\b', legend) is not None
    assert "<summary" in legend

    # Only used methods appear by default
    items = re.findall(r'<a\b[^>]*class="legend-item[^"]*"[^>]*>(.*?)</a>', legend, re.S)
    assert len(items) == 2
    assert "Grill" in items[0]
    assert "Slow cooker" in items[1]
    for unused in ("Oven", "Smoker", "Microwave", "Sous vide", "Air fryer", "Stovetop", "Deep fry", "No cook", "Pressure cooker"):
        assert unused not in legend

    # Every icon in the legend is decorative (aria-hidden) with visible text beside it
    for item_inner in items:
        assert "<svg" in item_inner
        assert 'aria-hidden="true"' in item_inner
        assert "<span>" in item_inner

    # Quiet 'Show all' link appears when any methods are hidden
    assert 'class="legend-toggle"' in legend
    assert ">Show all</a>" in legend
    assert "legend=all" in legend


def test_legend_show_all_and_all_used_hides_toggle(tmp_path: Path) -> None:
    # Partial library: ?legend=all reveals all 11 cooking methods
    client = _seed(
        tmp_path,
        [_recipe("roasted-squash", "Roasted Squash", info={"Tags": "Oven"})],
    )
    all_resp = client.get("/?legend=all")
    assert all_resp.status_code == 200
    legend_all = _legend_html(all_resp.text)
    for method in icons.METHOD_ICON_NAMES:
        assert f"<span>{method}</span>" in legend_all
    assert ">Show used</a>" in legend_all

    # Library using every method: no hidden methods, so no Show all toggle
    all_recipes = [
        _recipe(f"dish-{idx}", f"Dish {idx}", info={"Tags": method})
        for idx, method in enumerate(icons.METHOD_ICON_NAMES)
    ]
    full_client = _seed(tmp_path / "full", all_recipes)
    full_legend = _legend_html(full_client.get("/").text)
    for method in icons.METHOD_ICON_NAMES:
        assert f"<span>{method}</span>" in full_legend
    assert 'class="legend-toggle"' not in full_legend


def test_legend_links_filter_recipes_and_mark_active_method(tmp_path: Path) -> None:
    client = _seed(
        tmp_path,
        [
            _recipe("cedar-trout", "Cedar Trout", info={"Category": "Dinner", "Tags": "Grill, fish"}),
            _recipe("bean-chili", "Bean Chili", info={"Category": "Dinner", "Tags": "Slow cooker"}),
        ],
    )

    home = client.get("/").text
    legend = _legend_html(home)
    assert 'href="/?tag=Grill"' in legend
    assert 'href="/?tag=Slow+cooker"' in legend

    # Follow the plain link (works without JS)
    filtered = client.get("/?tag=Slow+cooker")
    assert filtered.status_code == 200
    assert "bean-chili" in filtered.text
    assert "cedar-trout" not in filtered.text

    filtered_legend = _legend_html(filtered.text)
    assert re.search(
        r'<a\b[^>]*class="legend-item is-active"[^>]*href="/\?tag=Slow\+cooker"[^>]*aria-current="true"',
        filtered_legend,
    ) is not None
    assert "recipeinator.methodLegendOpen" in filtered.text


def test_compact_search_layout_no_js_and_all_existing_filters(tmp_path: Path) -> None:
    client = _seed(
        tmp_path,
        [
            _recipe(
                "herb-stew",
                "Herb Stew",
                info={
                    "Category": "Dinner",
                    "Status": "Regular rotation",
                    "Shared by": "Morgan Vale",
                    "Tags": "Slow cooker, hearty",
                    "Cookbooks": "Winter Bowl",
                    "Flag": "Thumbs up",
                    "Rating": "5",
                    "Import review": "Needs review",
                    "Private": "Yes",
                },
                ingredients=[Ingredient("2", "cloves", "garlic", "minced")],
            ),
            _recipe(
                "berry-parfait",
                "Berry Parfait",
                info={
                    "Category": "Breakfast",
                    "Status": "Untested",
                    "Tags": "No cook, sweet",
                    "Cookbooks": "Morning Table",
                    "Rating": "3",
                },
                ingredients=[Ingredient("1", "cup", "yogurt", None)],
            ),
        ],
    )

    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text

    # Primary compact row has search box, category, tag, sort, and a visible Search submit button
    form_html = html.split('<form id="filter-form"', 1)[1].split("</form>", 1)[0]
    primary_row = form_html.split('<details id="filter-menu"', 1)[0]
    assert 'type="search" name="q"' in primary_row
    assert '<select name="category"' in primary_row
    assert '<select name="tag"' in primary_row
    assert '<select name="sort"' in primary_row
    assert '<button type="submit" class="toolbar-submit">Search</button>' in primary_row

    # Less-used filters live inside 'More filters' <details id="filter-menu">
    more_panel = form_html.split('<details id="filter-menu"', 1)[1].split("</details>", 1)[0]
    assert "More filters" in more_panel
    for field_name in ("ingredient", "status", "shared_by", "cookbook", "review", "flag", "rating", "private"):
        assert f'name="{field_name}"' in more_panel

    # Every existing filter and sort query parameter still works (plain GET, no JS required)
    checks = [
        ("/?q=stew", "herb-stew", "berry-parfait"),
        ("/?category=Breakfast", "berry-parfait", "herb-stew"),
        ("/?tag=No+cook", "berry-parfait", "herb-stew"),
        ("/?ingredient=garlic", "herb-stew", "berry-parfait"),
        ("/?status=Untested", "berry-parfait", "herb-stew"),
        ("/?shared_by=Morgan+Vale", "herb-stew", "berry-parfait"),
        ("/?cookbook=Winter+Bowl", "herb-stew", "berry-parfait"),
        ("/?review=needs", "herb-stew", "berry-parfait"),
        ("/?flag=up", "herb-stew", "berry-parfait"),
        ("/?rating=5", "herb-stew", "berry-parfait"),
        ("/?private=yes", "herb-stew", "berry-parfait"),
    ]
    for url, want, reject in checks:
        r = client.get(url)
        assert r.status_code == 200, url
        assert want in r.text, url
        assert reject not in r.text, url

    # Sort parameter works
    r_sort = client.get("/?sort=rating&dir=desc")
    assert r_sort.status_code == 200
    assert r_sort.text.index("herb-stew") < r_sort.text.index("berry-parfait")
    assert '<option value="rating" selected>' in r_sort.text

    # Labelled CSS block exists in app.css
    styles = css_text()
    assert ".method-legend" in styles
    assert "select.toolbar-select" in styles
