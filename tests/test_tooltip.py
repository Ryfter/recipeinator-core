"""Tooltip tests for rating marks on the recipe page and the main list."""

from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

from jinja2 import (
    ChoiceLoader,
    DictLoader,
    Environment,
    FileSystemLoader,
    select_autoescape,
)


def _template_dir() -> Path:
    candidates = [
        Path(__file__).resolve().parent.parent
        / "src"
        / "recipeinator"
        / "web"
        / "templates"
    ]
    try:
        import recipeinator

        candidates.append(
            Path(recipeinator.__file__).resolve().parent / "web" / "templates"
        )
    except Exception:
        pass
    for candidate in candidates:
        if (candidate / "recipe.html").is_file():
            return candidate
    raise AssertionError("recipe templates directory not found")


def _env() -> Environment:
    stub_base = (
        "{% block title %}{% endblock %}"
        "{% block header %}{% endblock %}"
        "{% block content %}{% endblock %}"
    )
    return Environment(
        loader=ChoiceLoader(
            [
                DictLoader({"base.html": stub_base}),
                FileSystemLoader(_template_dir()),
            ]
        ),
        autoescape=select_autoescape(["html", "htm", "xml"]),
    )


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[dict] = []
        self._stack: list[dict] = []

    def handle_starttag(self, tag, attrs):
        el = {"tag": tag, "attrs": dict(attrs), "text": ""}
        self.elements.append(el)
        self._stack.append(el)

    def handle_startendtag(self, tag, attrs):
        self.elements.append({"tag": tag, "attrs": dict(attrs), "text": ""})

    def handle_endtag(self, tag):
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index]["tag"] == tag:
                del self._stack[index:]
                break

    def handle_data(self, data):
        for el in self._stack:
            el["text"] += data


def _elements(html_text: str, tag: str) -> list[dict]:
    parser = _Collector()
    parser.feed(html_text)
    parser.close()
    return [el for el in parser.elements if el["tag"] == tag]


def _render_recipe(*, rating_mark="👍", rating_style="like", current_review=""):
    recipe = SimpleNamespace(
        title="Tooltip Test Recipe",
        recipe_id="tooltip-test-recipe",
        notes="",
        story="",
        source_note="",
    )
    context = {
        "recipe": recipe,
        "menu_open": False,
        "is_scale_error": False,
        "menu_close_url": "/recipes/tooltip-test-recipe",
        "print_scale_params": {},
        "needs_review": False,
        "csrf_token": "test-csrf-token",
        "open_panel": "",
        "form_error": "",
        "status_values": [],
        "source_types": [],
        "source_relations": [],
        "source_detail_meta": [],
        "recipe_info": {},
        "rating_style": rating_style,
        "current_rating": 4 if rating_style == "stars" else 0,
        "current_flag": "Thumbs up" if rating_mark == "👍" else "",
        "current_review": current_review,
        "review_max_chars": 280,
        "rating_style_next": "/recipes/tooltip-test-recipe",
        "made_count": 0,
        "made_last_iso": "",
        "made_last_display": "",
        "today_iso": "2024-01-15",
        "made_entries": [],
        "has_story": False,
        "story_textarea": "",
        "has_managed_pictures": False,
        "picture_items": [],
        "show_pictures": False,
        "pictures_toggle_next": "/recipes/tooltip-test-recipe",
        "print_links": [],
        "download_links": [],
        "rating_mark": rating_mark,
        "rating_mark_label": "Thumbs up",
        "variant_of_id": None,
        "original_recipe": None,
        "variant_label_text": "",
        "is_scaled": False,
        "factor_display": "1",
        "original_servings": "",
        "servings_scaled": False,
        "scaled_servings": "",
        "showing_pictures": False,
        "has_legacy_pictures": False,
        "ingredient_sections": [],
        "ing_cols": {"amount": True, "unit": True, "preparation": True},
        "info_rows": [],
        "ingredient_changes": [],
        "has_notes": False,
        "sous_vide_check": None,
        "proteins": {},
        "story_closed": False,
        "has_source_section": False,
        "source_text": "",
        "source_label": "Source",
        "source_href": "",
        "has_source_note": False,
        "variants": [],
        "scale_input": "",
        "servings_input": "",
    }
    return _env().get_template("recipe.html").render(context)


def _render_table(rows) -> str:
    context = {
        "rows": rows,
        "csrf_token": "test-csrf-token",
        "filters": {
            key: ""
            for key in (
                "category",
                "shared_by",
                "status",
                "tag",
                "cookbook",
                "ingredient",
                "q",
                "review",
                "flag",
                "rating",
            )
        },
        "sort": "title",
        "dir": "asc",
        "sort_links": {
            key: "/?sort=" + key
            for key in (
                "title",
                "category",
                "status",
                "flag",
                "rating",
                "times_made",
                "last_made",
                "shared_by",
            )
        },
        "bulk_suggestions": [],
        "current_table_url": "/",
    }
    return _env().get_template("_table.html").render(context)


def _row(**overrides):
    values = {
        "recipe_id": "tooltip-test-recipe",
        "title": "Tooltip Test Recipe",
        "category": "Mains",
        "status": "Tested",
        "flag": "",
        "rating": 0,
        "times_made": 0,
        "last_made": "",
        "shared_by": "",
        "tags": (),
        "cookbooks": (),
        "review": "",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _rating_marks(html_text: str) -> list[dict]:
    return [
        el
        for el in _elements(html_text, "span")
        if "recipe-rating-mark" in el["attrs"].get("class", "")
    ]


def _cells_with(html_text: str, needle: str) -> list[dict]:
    return [el for el in _elements(html_text, "td") if needle in el["text"]]


def _titled_cells(html_text: str) -> list[dict]:
    return [
        el for el in _elements(html_text, "td") if "title" in el["attrs"]
    ]


def test_recipe_mark_tooltip_uses_review_when_present():
    html_text = _render_recipe(
        rating_mark="👍",
        rating_style="like",
        current_review="Bright and tangy",
    )
    marks = _rating_marks(html_text)
    assert len(marks) == 1
    assert marks[0]["attrs"]["title"] == "Bright and tangy"
    assert marks[0]["attrs"]["title"] == "Bright and tangy"
    assert "👍" in marks[0]["text"]


def test_recipe_mark_tooltip_uses_review_for_stars_style():
    html_text = _render_recipe(
        rating_mark="★★★★",
        rating_style="stars",
        current_review="Loved the leftovers",
    )
    marks = _rating_marks(html_text)
    assert len(marks) == 1
    assert marks[0]["attrs"]["title"] == "Loved the leftovers"
    assert marks[0]["attrs"]["title"] == "Loved the leftovers"
    assert "★★★★" in marks[0]["text"]


def test_recipe_mark_tooltip_without_review():
    html_text = _render_recipe(
        rating_mark="👎",
        rating_style="like",
        current_review="",
    )
    marks = _rating_marks(html_text)
    assert len(marks) == 1
    assert marks[0]["attrs"]["title"] == "No reason given"
    assert marks[0]["attrs"]["title"] == "No reason given"


def test_recipe_mark_tooltip_escapes_html_special_characters():
    review = 'Tangy <b>& "quoted"</b>'
    html_text = _render_recipe(
        rating_mark="👍",
        rating_style="like",
        current_review=review,
    )
    marks = _rating_marks(html_text)
    assert len(marks) == 1
    assert marks[0]["attrs"]["title"] == review
    assert marks[0]["attrs"]["title"] == review
    assert "&lt;b&gt;" in html_text
    assert "<b>&" not in html_text


def test_unrated_recipe_shows_no_mark_or_tooltip():
    html_text = _render_recipe(
        rating_mark="",
        rating_style="like",
        current_review="A note without a rating",
    )
    assert _rating_marks(html_text) == []
    assert "recipe-rating-mark" not in html_text
    assert 'title="No reason given"' not in html_text
    assert 'title="A note without a rating"' not in html_text


def test_main_list_flag_cell_tooltip_uses_review():
    html_text = _render_table(
        [_row(flag="up", rating=0, review="Bright and tangy")]
    )
    flag_cells = _cells_with(html_text, "👍")
    assert len(flag_cells) == 1
    assert flag_cells[0]["attrs"]["title"] == "Bright and tangy"
    assert flag_cells[0]["attrs"]["title"] == "Bright and tangy"
    assert len(_titled_cells(html_text)) == 1


def test_main_list_rating_cell_tooltip_without_review():
    html_text = _render_table([_row(flag="", rating=4, review="")])
    rating_cells = _cells_with(html_text, "★★★★")
    assert len(rating_cells) == 1
    assert rating_cells[0]["attrs"]["title"] == "No reason given"
    assert rating_cells[0]["attrs"]["title"] == "No reason given"
    assert len(_titled_cells(html_text)) == 1


def test_main_list_cells_escape_html_special_characters_and_share_tooltip():
    review = 'Spicy <i>& "hot"</i>'
    html_text = _render_table(
        [_row(flag="down", rating=2, review=review)]
    )
    flag_cells = _cells_with(html_text, "👎")
    rating_cells = _cells_with(html_text, "★★")
    assert len(flag_cells) == 1
    assert len(rating_cells) == 1
    for cell in (flag_cells[0], rating_cells[0]):
        assert cell["attrs"]["title"] == review
        assert cell["attrs"]["title"] == review
    assert len(_titled_cells(html_text)) == 2
    assert "&lt;i&gt;" in html_text
    assert "<i>&" not in html_text


def test_main_list_unrated_row_has_no_cell_tooltips():
    html_text = _render_table(
        [_row(flag="", rating=0, review="Unused note")]
    )
    assert _titled_cells(html_text) == []
    assert _cells_with(html_text, "👍") == []
    assert _cells_with(html_text, "★★") == []


def test_main_list_row_without_review_attribute_falls_back_to_see_recipe():
    row = _row(flag="up", rating=0)
    del row.review
    html_text = _render_table([row])
    flag_cells = _cells_with(html_text, "👍")
    assert len(flag_cells) == 1
    assert flag_cells[0]["attrs"]["title"] == "See recipe"
    assert flag_cells[0]["attrs"]["title"] == "See recipe"
