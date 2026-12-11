"""Tests for recipe page redesign, source relation, and Lightroom-style ratings."""

from __future__ import annotations

from dataclasses import fields
from fractions import Fraction
import io
import json
from pathlib import Path
import re
import sqlite3
import struct
import zipfile
import zlib

from fastapi.testclient import TestClient
import pytest
from csshelp import css_text

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.media import MediaStore
from recipeinator.model import (
    FLAG_VALUES,
    INFO_FIELDS,
    RATING_VALUES,
    REVIEW_MAX_CHARS,
    SOURCE_DETAIL_FIELDS,
    SOURCE_FOLLOW_UP,
    SOURCE_RELATIONS,
    Ingredient,
    Recipe,
    source_link,
)
from recipeinator.page_fields import DEFAULT_PAGE_FIELDS, save_page_fields
from recipeinator.prompts import PROMPT_INFO_FIELDS
from recipeinator.scale import scale_recipe
from recipeinator.share import (
    EXTENSION_KEY,
    export_zip,
    public_copy,
    read_zip,
    recipe_to_json,
)
from recipeinator.store import (
    MIGRATIONS,
    SCHEMA_VERSION,
    RecipeRow,
    open_store,
)
from recipeinator.validate import validate_markdown
from recipeinator.variants import build_variant
from recipeinator.web import create_app


def _make_png(width: int = 4, height: int = 3, shade: int = 120) -> bytes:
    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + bytes([shade, 80, 40]) * width for _ in range(height))
    idat = zlib.compress(raw)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", idat)
        + chunk(b"IEND", b"")
    )


def _make_recipe(
    recipe_id: str = "clover-soup",
    title: str = "Clover Soup",
    *,
    info: dict[str, str] | None = None,
    ingredients: list[Ingredient] | None = None,
    ingredient_groups: dict[int, str] | None = None,
    instructions: list[str] | None = None,
    story: str | None = None,
    notes: str | None = None,
    source_note: str | None = None,
) -> Recipe:
    full_info: dict[str, str] = {"Recipe ID": recipe_id}
    if info:
        full_info.update(info)
    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info=full_info,
        ingredients=ingredients
        if ingredients is not None
        else [Ingredient("2", "cups", "vegetable broth", "warm")],
        ingredient_groups=ingredient_groups or {},
        instructions=instructions or ["Simmer broth until fragrant."],
        story=story,
        notes=notes,
        source_note=source_note,
    )


def _show_notes_and_story_on_page(db_path: Path) -> None:
    """Tick Notes and Story in 'On the recipe page' (by default they sit in Recipe info)."""
    with open_store(db_path) as st:
        save_page_fields(st, [*DEFAULT_PAGE_FIELDS, "Notes", "Story"])


def _open_details_ids(html: str) -> list[str]:
    return re.findall(r'<details\b[^>]*\bid="([^"]+)"[^>]*\bopen\b', html)


# ---------------------------------------------------------------------------
# Model constants & source_link
# ---------------------------------------------------------------------------


def test_model_constants_and_source_link() -> None:
    assert SOURCE_RELATIONS == ("Based on", "Inspired by", "Modified from")
    assert FLAG_VALUES == ("Thumbs up", "Thumbs down")
    assert RATING_VALUES == ("1", "2", "3", "4", "5")
    assert REVIEW_MAX_CHARS == 280

    assert INFO_FIELDS[INFO_FIELDS.index("Source") + 1] == "Source relation"
    status_idx = INFO_FIELDS.index("Status")
    assert INFO_FIELDS[status_idx + 1 : status_idx + 4] == ("Flag", "Rating", "Review")

    assert SOURCE_DETAIL_FIELDS[SOURCE_DETAIL_FIELDS.index("Source") + 1] == "Source relation"
    assert SOURCE_FOLLOW_UP["Video"] == ("Creator", "Source", "Source relation", "Video timestamp")
    assert SOURCE_FOLLOW_UP["Website"] == ("Source", "Source relation", "Creator")

    assert "Flag" not in PROMPT_INFO_FIELDS
    assert "Rating" not in PROMPT_INFO_FIELDS
    assert "Review" not in PROMPT_INFO_FIELDS

    # source_link cases
    assert source_link(None) == ("", None)
    assert source_link("   ") == ("", None)
    assert source_link("[Meadow Kitchen](https://example.com/tart)") == (
        "Meadow Kitchen",
        "https://example.com/tart",
    )
    assert source_link(r"[<u>Chef\_Lina\*</u>](https://example.com/v?a=1)") == (
        "Chef_Lina*",
        "https://example.com/v?a=1",
    )
    assert source_link("[](https://example.com/empty)") == (
        "https://example.com/empty",
        "https://example.com/empty",
    )
    assert source_link("[<u> </u>](http://example.com/u)") == (
        "http://example.com/u",
        "http://example.com/u",
    )
    assert source_link("https://example.com/bare") == (
        "https://example.com/bare",
        "https://example.com/bare",
    )
    assert source_link("www.example.com/bare") == (
        "www.example.com/bare",
        "https://www.example.com/bare",
    )

    for unsafe in (
        "See [Meadow](https://example.com/tart)",
        "[Meadow](https://example.com/tart) adapted",
        "[a](https://example.com/a)[b](https://example.com/b)",
        "[click](javascript:alert(1))",
        "[click](data:text/html,hi)",
        "[click](ftp://example.com/file)",
        "[click](/relative/path)",
        '[click](https://example.com/a"b)',
        "[click](https://example.com/<a>)",
        "javascript:alert(1)",
        "ftp://example.com/file",
        "/local/file",
        "https://example.com/with space",
        "<b>Bold</b> [Link](https://example.com)",
    ):
        assert source_link(unsafe) == (unsafe, None)


# ---------------------------------------------------------------------------
# Validation, format, scale, variants, share
# ---------------------------------------------------------------------------


def test_validation_format_scale_variants_and_share() -> None:
    rec = _make_recipe(
        "cider-cake",
        "Cider Cake",
        info={
            "Source type": "Website",
            "Source": "[Orchard Table](https://example.com/cider)",
            "Source relation": "Modified from",
            "Creator": "Nora Finch",
            "Servings": "8",
            "Status": "Regular rotation",
            "Flag": "Thumbs up",
            "Rating": "5",
            "Review": "Moist crumb, spice balance spot on",
        },
    )
    md = render_markdown(rec)
    assert validate_markdown(md) == []
    assert parse_markdown(md) == rec
    # Canonical INFO_FIELDS order
    assert md.index("| Source |") < md.index("| Source relation |")
    assert md.index("| Status |") < md.index("| Flag |") < md.index("| Rating |") < md.index("| Review |")

    # Validation error codes
    bad_rel = md.replace("| Source relation | Modified from |", "| Source relation | Copied from |")
    assert [p.code for p in validate_markdown(bad_rel)] == ["BAD_SOURCE_RELATION"]

    bad_flag = md.replace("| Flag | Thumbs up |", "| Flag | Sideways |")
    assert [p.code for p in validate_markdown(bad_flag)] == ["BAD_FLAG"]

    bad_rating = md.replace("| Rating | 5 |", "| Rating | 6 |")
    assert [p.code for p in validate_markdown(bad_rating)] == ["BAD_RATING"]

    long_review = md.replace(
        "| Review | Moist crumb, spice balance spot on |",
        f"| Review | {'a' * (REVIEW_MAX_CHARS + 1)} |",
    )
    assert [p.code for p in validate_markdown(long_review)] == ["REVIEW_TOO_LONG"]

    # Scaling keeps all three rating fields and Source relation
    scaled = scale_recipe(rec, Fraction(2)).recipe
    assert scaled.info["Source relation"] == "Modified from"
    assert scaled.info["Flag"] == "Thumbs up"
    assert scaled.info["Rating"] == "5"
    assert scaled.info["Review"] == "Moist crumb, spice balance spot on"

    # Variants do NOT inherit Flag, Rating, Review, but DO inherit Source relation
    pasted = render_markdown(_make_recipe("variant", "Cider Cake (Air Fryer)"))
    var_md, probs = build_variant(
        rec,
        pasted,
        title="Cider Cake — Air Fryer",
        label="Air Fryer",
        new_id="cider-cake-air-fryer",
    )
    assert probs == [] and var_md is not None
    var_rec = parse_markdown(var_md)
    assert var_rec.info["Source relation"] == "Modified from"
    assert "Flag" not in var_rec.info
    assert "Rating" not in var_rec.info
    assert "Review" not in var_rec.info

    # Share: private keeps all; public drops Review (keeps Flag & Rating); no aggregateRating
    priv_doc = recipe_to_json(rec)
    assert "aggregateRating" not in priv_doc
    assert priv_doc[EXTENSION_KEY]["info"]["Review"] == "Moist crumb, spice balance spot on"
    assert priv_doc[EXTENSION_KEY]["info"]["Flag"] == "Thumbs up"
    assert priv_doc[EXTENSION_KEY]["info"]["Rating"] == "5"
    assert priv_doc[EXTENSION_KEY]["info"]["Source relation"] == "Modified from"

    pub_web = public_copy(rec)
    assert "Review" not in pub_web.info
    assert pub_web.info["Flag"] == "Thumbs up"
    assert pub_web.info["Rating"] == "5"
    assert pub_web.info["Source relation"] == "Modified from"

    # Public export drops Source relation for Family/Friend recipes (same as Source)
    fam_rec = _make_recipe(
        "family-loaf",
        "Family Loaf",
        info={
            "Source type": "Family",
            "Source": "https://example.com/private",
            "Source relation": "Based on",
            "Family": "Bramwell",
            "Flag": "Thumbs down",
            "Rating": "2",
            "Review": "Too dry for us",
        },
    )
    pub_fam = public_copy(fam_rec)
    assert "Source" not in pub_fam.info
    assert "Source relation" not in pub_fam.info
    assert "Review" not in pub_fam.info
    assert pub_fam.info["Flag"] == "Thumbs down"
    assert pub_fam.info["Rating"] == "2"

    # Export/import zip round-trip
    zip_bytes = export_zip([rec], public=False, today="2026-12-05")
    bundle = read_zip(zip_bytes)
    assert len(bundle.items) == 1 and bundle.items[0].problem is None
    assert bundle.items[0].markdown is not None
    rt = parse_markdown(bundle.items[0].markdown)
    assert rt.info["Flag"] == "Thumbs up"
    assert rt.info["Rating"] == "5"
    assert rt.info["Review"] == "Moist crumb, spice balance spot on"
    assert rt.info["Source relation"] == "Modified from"

    pub_zip = export_zip([rec], public=True, today="2026-12-05")
    with zipfile.ZipFile(io.BytesIO(pub_zip), "r") as zf:
        doc = json.loads(zf.read("recipes/cider-cake.json"))
        assert "aggregateRating" not in doc
        assert "Review" not in doc[EXTENSION_KEY]["info"]
        assert doc[EXTENSION_KEY]["info"]["Flag"] == "Thumbs up"
        assert doc[EXTENSION_KEY]["info"]["Rating"] == "5"


# ---------------------------------------------------------------------------
# Store: migration 3, backfill, filters, sorting, update_info, bulk flag
# ---------------------------------------------------------------------------


def test_store_migration_v3_backfill_filters_sorts_and_bulk_flag(tmp_path: Path) -> None:
    assert SCHEMA_VERSION >= 3
    row_fields = [f.name for f in fields(RecipeRow)]
    assert row_fields[-5:-1] == ["flag", "rating", "times_made", "last_made"]

    # Build a v2 database with valid and invalid hand-edited Flag/Rating rows
    db_path = tmp_path / "v2.db"
    r_up = _make_recipe("apple-tart", "Apple Tart", info={"Flag": "Thumbs up", "Rating": "5"})
    r_down = _make_recipe("beet-soup", "Beet Soup", info={"Flag": "Thumbs down", "Rating": "2"})
    r_bad = _make_recipe("carrot-cake", "Carrot Cake", info={"Flag": "Maybe", "Rating": "7"})
    r_none = _make_recipe("dill-bread", "Dill Bread")

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(MIGRATIONS[0] + "\n" + MIGRATIONS[1] + "\nPRAGMA user_version = 2;")
        for rec in (r_up, r_down, r_bad, r_none):
            md = render_markdown(rec)
            conn.execute(
                """
                INSERT INTO recipes (
                    recipe_id, title, category, status, shared_by,
                    needs_review, edited_in_app, markdown, search_text
                ) VALUES (?, ?, '', 'Untested', '', 0, 0, ?, ?)
                """,
                (rec.recipe_id, rec.title, md, rec.title),
            )
        conn.commit()
    finally:
        conn.close()

    with open_store(db_path) as st:
        by_id = {r.recipe_id: r for r in st.list_recipes()}
        assert by_id["apple-tart"].flag == "up" and by_id["apple-tart"].rating == 5
        assert by_id["beet-soup"].flag == "down" and by_id["beet-soup"].rating == 2
        # Invalid hand-edited values derive to "" / 0 without failing
        assert by_id["carrot-cake"].flag == "" and by_id["carrot-cake"].rating == 0
        assert by_id["dill-bread"].flag == "" and by_id["dill-bread"].rating == 0

        # Filtering by flag
        assert [r.recipe_id for r in st.list_recipes(flag="up")] == ["apple-tart"]
        assert [r.recipe_id for r in st.list_recipes(flag="down")] == ["beet-soup"]
        assert [r.recipe_id for r in st.list_recipes(flag="none")] == ["carrot-cake", "dill-bread"]
        assert len(st.list_recipes(flag="bogus")) == 4

        # Filtering by rating (minimum stars or none)
        assert [r.recipe_id for r in st.list_recipes(rating="5")] == ["apple-tart"]
        assert [r.recipe_id for r in st.list_recipes(rating="2")] == ["apple-tart", "beet-soup"]
        assert [r.recipe_id for r in st.list_recipes(rating="none")] == ["carrot-cake", "dill-bread"]
        assert len(st.list_recipes(rating="99")) == 4

        # Sorting by flag (unflagged always last)
        assert [r.recipe_id for r in st.list_recipes(sort="flag", descending=False)] == [
            "apple-tart",
            "beet-soup",
            "carrot-cake",
            "dill-bread",
        ]
        assert [r.recipe_id for r in st.list_recipes(sort="flag", descending=True)] == [
            "beet-soup",
            "apple-tart",
            "carrot-cake",
            "dill-bread",
        ]

        # Sorting by rating (unrated always last)
        assert [r.recipe_id for r in st.list_recipes(sort="rating", descending=False)] == [
            "beet-soup",
            "apple-tart",
            "carrot-cake",
            "dill-bread",
        ]
        assert [r.recipe_id for r in st.list_recipes(sort="rating", descending=True)] == [
            "apple-tart",
            "beet-soup",
            "carrot-cake",
            "dill-bread",
        ]

        # update_info for Source relation, Flag, Rating (0 clears), Review
        st.update_info(
            "dill-bread",
            {
                "Source relation": "Inspired by",
                "Flag": "Thumbs up",
                "Rating": "4",
                "Review": "  Crisp crust  ",
            },
        )
        dill = st.get("dill-bread")
        assert dill is not None
        assert dill.info["Source relation"] == "Inspired by"
        assert dill.info["Flag"] == "Thumbs up"
        assert dill.info["Rating"] == "4"
        assert dill.info["Review"] == "Crisp crust"
        dill_row = {r.recipe_id: r for r in st.list_recipes()}["dill-bread"]
        assert dill_row.flag == "up" and dill_row.rating == 4

        # Clearing rating with "0" and flag/review/source relation with ""
        st.update_info("dill-bread", {"Rating": "0", "Flag": "", "Review": "", "Source relation": ""})
        dill_cleared = st.get("dill-bread")
        assert dill_cleared is not None
        for k in ("Rating", "Flag", "Review", "Source relation"):
            assert k not in dill_cleared.info

        # Validation errors on update_info
        for bad in (
            {"Source relation": "Stolen from"},
            {"Flag": "Maybe"},
            {"Rating": "6"},
            {"Review": "line1\nline2"},
            {"Review": "x" * (REVIEW_MAX_CHARS + 1)},
        ):
            with pytest.raises(ValueError):
                st.update_info("dill-bread", bad)

        # bulk_apply flag (case-insensitive Thumbs up, Thumbs down, Clear)
        st.bulk_apply(["dill-bread", "beet-soup"], field="flag", value="thumbs up")
        rows_after = {r.recipe_id: r for r in st.list_recipes()}
        assert rows_after["dill-bread"].flag == "up"
        assert rows_after["beet-soup"].flag == "up"

        st.bulk_apply(["dill-bread"], field="flag", value="CLEAR")
        rows_clear = {r.recipe_id: r for r in st.list_recipes()}
        assert rows_clear["dill-bread"].flag == ""
        assert "Flag" not in (st.get("dill-bread").info)  # type: ignore[union-attr]

        with pytest.raises(ValueError):
            st.bulk_apply(["dill-bread"], field="flag", value="invalid")
        with pytest.raises(ValueError, match="flag"):
            st.bulk_apply(["dill-bread"], field="bogus", value="x")


# ---------------------------------------------------------------------------
# Web: redesigned recipe page, panels, errors, compact ingredients, source, ratings, table
# ---------------------------------------------------------------------------


def test_recipe_page_layout_panels_compact_ingredients_and_source(tmp_path: Path) -> None:
    db_path = tmp_path / "page.db"
    media_dir = tmp_path / "media"

    # Recipe with no unit and no preparation on any ingredient -> those columns omitted
    simple = _make_recipe(
        "simple-salad",
        "Simple Salad",
        info={
            "Source type": "Website",
            "Source": r"[<u>Green\_Bowl</u>](https://example.com/salad)",
            "Source relation": "Based on",
            "Servings": "4",
        },
        ingredients=[
            Ingredient("1", None, "lettuce", None),
            Ingredient("2", None, "tomatoes", None),
        ],
        ingredient_groups={0: "Greens", 1: "Topping"},
        story="Light summer lunch.",
        notes="Chill plates first.",
        source_note="Great with fresh herbs.",
    )
    bare = _make_recipe(
        "bare-toast",
        "Bare Toast",
        ingredients=[Ingredient(None, None, "sourdough slice", None)],
    )
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(simple)) == []
        assert st.add_markdown(render_markdown(bare)) == []
    _show_notes_and_story_on_page(db_path)

    app = create_app(db_path, media_dir=media_dir)
    client = TestClient(app)
    token = app.state.csrf_token

    resp = client.get("/recipes/simple-salad")
    assert resp.status_code == 200
    html = resp.text

    # Single <h1>, slim bar replaces brand header; no old <h2>Recipe Info</h2> or <h2>Picture</h2>
    assert html.count("<h1") == 1
    assert '<header class="topbar">' not in html
    assert 'class="brand"' not in html
    assert '<a class="recipe-back" href="/">‹ Recipes</a>' in html
    assert "<h2>Recipe Info</h2>" not in html
    assert "<h2>Picture</h2>" not in html
    assert "<h2>Pictures</h2>" not in html

    # Other pages keep the brand header
    for other_url in ("/", "/import", "/recipes/simple-salad/edit", "/recipes/simple-salad/prompt"):
        other_resp = client.get(other_url)
        assert other_resp.status_code == 200
        assert '<header class="topbar">' in other_resp.text
        assert '<a class="brand" href="/">Recipeinator</a>' in other_resp.text

    # DOM order check
    positions = [
        html.index('<nav class="recipe-bar"'),
        html.index('<details id="menu"'),
        html.index('<div class="recipe-title-row"'),
        html.index("<h1>Simple Salad</h1>"),
        html.index('<div class="recipe-top"'),
        html.index('<div class="recipe-lead"'),
        html.index('<section id="ingredients"'),
        html.index('<aside class="recipe-side"'),
        html.index('<section id="pictures"'),
        html.index('<details id="info">'),
        html.index('<section id="instructions"'),
        html.index('<section id="notes"'),
        html.index('<section id="story"'),
        html.index('<section id="source"'),
    ]
    assert positions == sorted(positions)

    # Menu panels and #info are closed by default; #story-disclosure is expanded when a story exists
    assert _open_details_ids(html) == ["story-disclosure"]
    for panel_id in ("menu", "scale", "print", "ai", "details", "rate", "story-edit", "picture-edit", "info", "story-disclosure"):
        assert f'id="{panel_id}"' in html
    assert "matchMedia" not in html
    assert 'class="table-wrap table-wrap-plain"' in html
    assert 'href="/import"' in html

    # Compact ingredients: Amount and Ingredient shown; Unit and Preparation omitted
    ing_sec = html.split('<section id="ingredients">', 1)[1].split("</section>", 1)[0]
    assert "<th>Amount</th>" in ing_sec
    assert "<th>Ingredient</th>" in ing_sec
    assert "<th>Unit</th>" not in ing_sec
    assert "<th>Preparation</th>" not in ing_sec

    # Source section shows relation + safe link + source note; raw Source still in info table
    src_sec = html.split('<section id="source">', 1)[1].split("</section>", 1)[0]
    assert 'Based on: <a href="https://example.com/salad" rel="noopener noreferrer" target="_blank">Green_Bowl</a>' in src_sec
    assert "Great with fresh herbs." in src_sec
    info_sec = html.split('<details id="info">', 1)[1].split("</details>", 1)[0]
    assert r"[&lt;u&gt;Green\_Bowl&lt;/u&gt;](https://example.com/salad)" in info_sec

    # Bare recipe omits Amount, Unit, Preparation, #notes, #story, #source, and has no <img>
    bare_resp = client.get("/recipes/bare-toast")
    assert bare_resp.status_code == 200
    bhtml = bare_resp.text
    assert "<img" not in bhtml
    assert 'id="source"' not in bhtml
    assert 'id="notes"' not in bhtml
    assert 'id="story"' not in bhtml
    assert 'id="story-edit"' in bhtml
    assert _open_details_ids(bhtml) == []
    bing = bhtml.split('<section id="ingredients">', 1)[1].split("</section>", 1)[0]
    assert "<th>Ingredient</th>" in bing
    assert "<th>Amount</th>" not in bing
    assert "<th>Unit</th>" not in bing
    assert "<th>Preparation</th>" not in bing

    # Details form has source_relation select and clears it when switching to Family
    assert '<select name="source_relation">' in html
    r_fam = client.post(
        "/recipes/simple-salad/details",
        data={
            "csrf_token": token,
            "source_type": "Family",
            "family": "Linden",
            "source_relation": "Based on",
        },
        follow_redirects=False,
    )
    assert r_fam.status_code == 303
    with open_store(db_path) as st:
        rec = st.get("simple-salad")
        assert rec is not None
        assert "Source" not in rec.info
        assert "Source relation" not in rec.info

    # Upload 2 pictures -> lead on top, extra in thumbs, manage forms inside #picture-edit
    p1 = _make_png(4, 4, shade=50)
    p2 = _make_png(5, 5, shade=200)
    up = client.post(
        "/recipes/simple-salad/pictures",
        data={"csrf_token": token},
        files=[("file", ("a.png", p1, "image/png")), ("file", ("b.png", p2, "image/png"))],
        follow_redirects=False,
    )
    assert up.status_code == 303
    after_pic = client.get("/recipes/simple-salad").text
    assert 'class="recipe-picture-lead"' in after_pic
    assert 'class="recipe-picture-thumb"' in after_pic
    assert _open_details_ids(after_pic) == ["story-disclosure"]


def test_recipe_page_errors_keep_owning_panel_open(tmp_path: Path) -> None:
    db_path = tmp_path / "errors.db"
    media_dir = tmp_path / "media"
    rec = _make_recipe("oat-porridge", "Oat Porridge", info={"Servings": "4"})
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(rec)) == []

    app = create_app(db_path, media_dir=media_dir)
    client = TestClient(app)
    token = app.state.csrf_token

    # 1. Bad scale -> 400, #menu and #scale open, unscaled, input preserved
    r_scale = client.get("/recipes/oat-porridge?scale=bogus")
    assert r_scale.status_code == 400
    assert _open_details_ids(r_scale.text) == ["menu", "scale"]
    assert '<p class="form-error" role="alert">' in r_scale.text
    assert 'id="scale-banner"' not in r_scale.text
    assert 'name="scale" value="bogus"' in r_scale.text

    # 2. Bad details -> 400, #menu and #details open, nothing written
    r_det = client.post(
        "/recipes/oat-porridge/details",
        data={"csrf_token": token, "source_relation": "InvalidRel"},
    )
    assert r_det.status_code == 400
    assert _open_details_ids(r_det.text) == ["menu", "details"]
    assert '<p class="form-error" role="alert">' in r_det.text
    with open_store(db_path) as st:
        assert "Source relation" not in st.get("oat-porridge").info  # type: ignore[union-attr]

    # 3. Bad story -> 400, #menu and #story-edit open, submitted text refilled escaped
    bad_story = "# Heading </textarea><script>alert(1)</script>"
    r_story = client.post(
        "/recipes/oat-porridge/story",
        data={"csrf_token": token, "story": bad_story},
    )
    assert r_story.status_code == 400
    assert _open_details_ids(r_story.text) == ["menu", "story-edit"]
    assert '<p class="form-error" role="alert">' in r_story.text
    assert "&lt;/textarea&gt;&lt;script&gt;alert(1)&lt;/script&gt;" in r_story.text
    assert "<script>alert(1)</script>" not in r_story.text

    # 4. Bad picture upload / lead / delete -> 400, #menu and #picture-edit open
    r_pic = client.post(
        "/recipes/oat-porridge/pictures",
        data={"csrf_token": token},
        files={"file": ("bad.svg", b"<svg></svg>", "image/svg+xml")},
    )
    assert r_pic.status_code == 400
    assert _open_details_ids(r_pic.text) == ["menu", "picture-edit"]
    assert '<p class="form-error" role="alert">' in r_pic.text

    r_lead = client.post(
        "/recipes/oat-porridge/pictures/lead",
        data={"csrf_token": token, "path": "pictures/oat-porridge/0000000000000000.png"},
    )
    assert r_lead.status_code == 400
    assert _open_details_ids(r_lead.text) == ["menu", "picture-edit"]

    r_del = client.post(
        "/recipes/oat-porridge/pictures/delete",
        data={"csrf_token": token, "path": "pictures/oat-porridge/0000000000000000.png"},
    )
    assert r_del.status_code == 400
    assert _open_details_ids(r_del.text) == ["menu", "picture-edit"]

    # 5. Bad rating / review -> 400, #menu and #rate open, nothing written
    r_rat = client.post(
        "/recipes/oat-porridge/rating",
        data={"csrf_token": token, "review": "x" * (REVIEW_MAX_CHARS + 1)},
    )
    assert r_rat.status_code == 400
    assert _open_details_ids(r_rat.text) == ["menu", "rate"]
    assert '<p class="form-error" role="alert">' in r_rat.text
    with open_store(db_path) as st:
        assert "Review" not in st.get("oat-porridge").info  # type: ignore[union-attr]


def test_ratings_web_flow_and_index_table_columns_filters_sort_bulk(tmp_path: Path) -> None:
    db_path = tmp_path / "ratings.db"
    r1 = _make_recipe("alpha-chili", "Alpha Chili")
    r2 = _make_recipe("beta-pasta", "Beta Pasta")
    r3 = _make_recipe("gamma-rice", "Gamma Rice")
    with open_store(db_path) as st:
        for r in (r1, r2, r3):
            assert st.add_markdown(render_markdown(r)) == []

    app = create_app(db_path)
    client = TestClient(app)
    token = app.state.csrf_token

    # Unknown recipe & missing CSRF on /rating
    assert client.post("/recipes/alpha-chili/rating", data={"flag": "Thumbs up"}).status_code == 403
    assert (
        client.post(
            "/recipes/missing/rating",
            data={"csrf_token": token, "flag": "Thumbs up"},
        ).status_code
        == 404
    )

    # Set flag, rating, review independently
    assert (
        client.post(
            "/recipes/alpha-chili/rating",
            data={"csrf_token": token, "flag": "Thumbs up"},
            follow_redirects=False,
        ).status_code
        == 303
    )
    assert (
        client.post(
            "/recipes/alpha-chili/rating",
            data={"csrf_token": token, "rating": "4"},
            follow_redirects=False,
        ).status_code
        == 303
    )
    assert (
        client.post(
            "/recipes/alpha-chili/rating",
            data={"csrf_token": token, "review": "Rich and smoky"},
            follow_redirects=False,
        ).status_code
        == 303
    )

    # Default style is 'like': title row shows thumbs up only, Rate panel shows thumbs only (no stars)
    page = client.get("/recipes/alpha-chili").text
    title_row = page.split('<div class="recipe-title-row">', 1)[1].split("</div>", 1)[0]
    assert 'class="recipe-rating-mark" aria-label="Thumbs up">👍</span>' in title_row
    assert "★" not in title_row
    assert "☆" not in title_row
    assert 'name="flag" value="" aria-pressed="true" aria-label="Thumbs up">👍' in page
    assert 'name="flag" value="Thumbs down" aria-pressed="false" aria-label="Thumbs down">👎' in page
    assert 'name="rating"' not in page
    assert 'name="review"' in page and 'value="Rich and smoky"' in page

    # Switch to 'stars' style: title row shows filled stars only, Rate panel shows stars only (no thumbs)
    sw = client.post(
        "/preferences/rating-style",
        data={"csrf_token": token, "rating_style": "stars", "next": "/recipes/alpha-chili"},
        follow_redirects=False,
    )
    assert sw.status_code == 303
    stars_page = client.get("/recipes/alpha-chili").text
    stars_title_row = stars_page.split('<div class="recipe-title-row">', 1)[1].split("</div>", 1)[0]
    assert 'class="recipe-rating-mark is-stars" aria-label="4 stars">★★★★</span>' in stars_title_row
    assert "👍" not in stars_title_row
    assert "☆" not in stars_title_row
    assert 'name="rating" value="0" aria-pressed="true" aria-label="4 stars">★' in stars_page
    assert 'name="rating" value="5" aria-pressed="false" aria-label="5 stars">☆' in stars_page
    assert 'name="flag"' not in stars_page

    # Clicking pressed star (value=0) clears rating without touching flag/review
    assert (
        client.post(
            "/recipes/alpha-chili/rating",
            data={"csrf_token": token, "rating": "0"},
            follow_redirects=False,
        ).status_code
        == 303
    )
    with open_store(db_path) as st:
        info = st.get("alpha-chili").info  # type: ignore[union-attr]
        assert "Rating" not in info
        assert info["Flag"] == "Thumbs up"
        assert info["Review"] == "Rich and smoky"

    # Set ratings for table testing
    with open_store(db_path) as st:
        st.update_info("alpha-chili", {"Rating": "5"})
        st.update_info("beta-pasta", {"Flag": "Thumbs down", "Rating": "2"})

    idx = client.get("/").text
    assert '<select name="flag">' in idx
    assert '<select name="rating">' in idx
    assert '<option value="flag">Flag</option>' in idx
    assert 'value="Thumbs up"' in idx and 'value="Thumbs down"' in idx and 'value="Clear"' in idx
    assert '<tr data-flag="up" data-rating="5" data-times-made="0" data-last-made="">' in idx
    assert '<tr data-flag="down" data-rating="2" data-times-made="0" data-last-made="">' in idx
    assert '<tr data-flag="" data-rating="0" data-times-made="0" data-last-made="">' in idx
    assert "👍" in idx and "👎" in idx
    assert "★★★★★" in idx and "★★" in idx

    # Filter by flag & rating
    f_up = client.get("/?flag=up", headers={"HX-Request": "true"}).text
    assert "alpha-chili" in f_up and "beta-pasta" not in f_up and "gamma-rice" not in f_up
    assert 'name="_f_flag" value="up"' in f_up

    f_r3 = client.get("/?rating=3", headers={"HX-Request": "true"}).text
    assert "alpha-chili" in f_r3 and "beta-pasta" not in f_r3
    assert 'name="_f_rating" value="3"' in f_r3

    f_unrated = client.get("/?rating=none", headers={"HX-Request": "true"}).text
    assert "gamma-rice" in f_unrated and "alpha-chili" not in f_unrated

    # Sort by rating descending puts 5 -> 2 -> unrated
    s_desc = client.get("/?sort=rating&dir=desc", headers={"HX-Request": "true"}).text
    assert s_desc.index("alpha-chili") < s_desc.index("beta-pasta") < s_desc.index("gamma-rice")

    # Sort by flag descending puts down -> up -> unflagged
    s_flag = client.get("/?sort=flag&dir=desc", headers={"HX-Request": "true"}).text
    assert s_flag.index("beta-pasta") < s_flag.index("alpha-chili") < s_flag.index("gamma-rice")

    # Bulk flag via web
    bulk = client.post(
        "/bulk",
        data={
            "csrf_token": token,
            "ids": ["gamma-rice"],
            "field": "flag",
            "value": "Thumbs up",
        },
        headers={"HX-Request": "true"},
    )
    assert bulk.status_code == 200
    assert '<tr data-flag="up" data-rating="0" data-times-made="0" data-last-made="">' in bulk.text


def test_no_picture_layout_and_show_pictures_cookie_toggle(tmp_path: Path) -> None:
    db_path = tmp_path / "pic_toggle.db"
    media_dir = tmp_path / "media"
    rec = _make_recipe("lemon-curd", "Lemon Curd", info={"Servings": "4"})
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(rec)) == []

    app = create_app(db_path, media_dir=media_dir)
    client = TestClient(app)
    token = app.state.csrf_token

    # 1. Recipe with no picture: no <img>, no empty column (.recipe-top.no-pictures),
    #    collapsed #picture-edit still available.
    empty_resp = client.get("/recipes/lemon-curd")
    assert empty_resp.status_code == 200
    assert "<img" not in empty_resp.text
    assert '<div class="recipe-top" data-no-pictures="1">' in empty_resp.text
    assert 'id="picture-edit"' in empty_resp.text
    assert 'action="/preferences/pictures"' in empty_resp.text
    assert 'aria-pressed="true">Show pictures: On<' in empty_resp.text

    # Upload 2 pictures (lead + extra)
    p1 = _make_png(4, 4, shade=40)
    p2 = _make_png(5, 5, shade=180)
    up = client.post(
        "/recipes/lemon-curd/pictures",
        data={"csrf_token": token},
        files=[
            ("file", ("lead.png", p1, "image/png")),
            ("file", ("extra.png", p2, "image/png")),
        ],
        follow_redirects=False,
    )
    assert up.status_code == 303

    # With pictures and default cookie: 2-column layout, lead + extra <img> shown
    with_pics = client.get("/recipes/lemon-curd")
    assert with_pics.status_code == 200
    assert '<div class="recipe-top">' in with_pics.text
    assert '<div class="recipe-top" data-no-pictures="1">' not in with_pics.text
    assert 'class="recipe-picture-lead"' in with_pics.text
    assert 'class="recipe-picture-thumb"' in with_pics.text

    # Scaled page preserves query string in toggle next (and keeps menu open)
    scaled_page = client.get("/recipes/lemon-curd?scale=2")
    assert scaled_page.status_code == 200
    assert 'name="next" value="/recipes/lemon-curd?scale=2&amp;menu=open"' in scaled_page.text
    assert 'name="next" value="/recipes/lemon-curd?scale=2&amp;menu=rate"' in scaled_page.text

    # CSRF protection on POST /preferences/pictures
    assert (
        client.post(
            "/preferences/pictures",
            data={"show_pictures": "0", "next": "/recipes/lemon-curd"},
            follow_redirects=False,
        ).status_code
        == 403
    )

    # Bad show_pictures value -> 400
    assert (
        client.post(
            "/preferences/pictures",
            data={"csrf_token": token, "show_pictures": "maybe"},
            follow_redirects=False,
        ).status_code
        == 400
    )

    # Open-redirect values fall back to "/"
    for bad_next in ("https://evil.example/phish", "//evil.example/phish", r"/\evil"):
        r_redir = client.post(
            "/preferences/pictures",
            data={"csrf_token": token, "show_pictures": "1", "next": bad_next},
            follow_redirects=False,
        )
        assert r_redir.status_code == 303
        assert r_redir.headers["location"] == "/"

    # Turn pictures OFF -> 303, sets show_pictures=0 cookie
    off = client.post(
        "/preferences/pictures",
        data={
            "csrf_token": token,
            "show_pictures": "0",
            "next": "/recipes/lemon-curd",
        },
        follow_redirects=False,
    )
    assert off.status_code == 303
    assert off.headers["location"] == "/recipes/lemon-curd"
    assert client.cookies.get("show_pictures") == "0"
    assert "show_pictures=0" in off.headers["set-cookie"]

    # When off: NO <img> anywhere, ingredients take full width (.no-pictures),
    # upload/management forms stay available inside collapsed #picture-edit
    hidden = client.get("/recipes/lemon-curd")
    assert hidden.status_code == 200
    assert "<img" not in hidden.text
    assert '<div class="recipe-top" data-no-pictures="1">' in hidden.text
    assert 'aria-pressed="false">Show pictures: Off<' in hidden.text
    assert 'id="picture-edit"' in hidden.text
    assert _open_details_ids(hidden.text) == []
    assert 'action="/recipes/lemon-curd/pictures"' in hidden.text
    assert 'action="/recipes/lemon-curd/pictures/lead"' in hidden.text
    assert 'action="/recipes/lemon-curd/pictures/delete"' in hidden.text

    # Error re-render while show_pictures=0 also renders no <img> and opens #menu + #scale
    err_hidden = client.get("/recipes/lemon-curd?scale=bogus")
    assert err_hidden.status_code == 400
    assert "<img" not in err_hidden.text
    assert _open_details_ids(err_hidden.text) == ["menu", "scale"]

    # Turn pictures back ON -> <img> returns and 2-column layout resumes
    on = client.post(
        "/preferences/pictures",
        data={
            "csrf_token": token,
            "show_pictures": "1",
            "next": "/recipes/lemon-curd",
        },
        follow_redirects=False,
    )
    assert on.status_code == 303
    assert client.cookies.get("show_pictures") == "1"
    shown = client.get("/recipes/lemon-curd")
    assert shown.status_code == 200
    assert '<div class="recipe-top">' in shown.text
    assert '<div class="recipe-top" data-no-pictures="1">' not in shown.text
    assert 'class="recipe-picture-lead"' in shown.text
    assert 'class="recipe-picture-thumb"' in shown.text



def test_source_link_keeps_parentheses_in_url() -> None:
    from recipeinator.model import source_link

    url = "https://example.org/wiki/Curry_(dish)"
    assert source_link(f"[Curry]({url})") == ("Curry", url)


def test_calm_rating_mark_style_cookie_and_menu_contents(tmp_path: Path) -> None:
    db_path = tmp_path / "calm_rating.db"
    unrated = _make_recipe(
        "plain-broth",
        "Plain Broth",
        info={"Import review": "Needs review"},
    )
    both_rated = _make_recipe(
        "spiced-pear",
        "Spiced Pear",
        info={"Flag": "Thumbs down", "Rating": "3", "Review": "Needs more ginger"},
    )
    stars_only = _make_recipe(
        "honey-bun",
        "Honey Bun",
        info={"Rating": "5"},
    )
    flag_only = _make_recipe(
        "mint-tea",
        "Mint Tea",
        info={"Flag": "Thumbs up"},
    )
    with open_store(db_path) as st:
        for rec in (unrated, both_rated, stars_only, flag_only):
            assert st.add_markdown(render_markdown(rec)) == []

    app = create_app(db_path)
    client = TestClient(app)
    token = app.state.csrf_token

    def _title_row(html: str) -> str:
        return html.split('<div class="recipe-title-row">', 1)[1].split("</div>", 1)[0]

    # 1. Unrated recipe in default 'like' style: no rating mark, quiet + Made it button only
    r_unrated = client.get("/recipes/plain-broth")
    assert r_unrated.status_code == 200
    tr_unrated = _title_row(r_unrated.text)
    assert "recipe-rating-mark" not in tr_unrated
    assert 'class="btn-secondary made-quick-btn">+ Made it</button>' in tr_unrated
    assert 'name="flag"' not in tr_unrated and 'name="rating"' not in tr_unrated
    assert "👍" not in tr_unrated and "👎" not in tr_unrated
    assert "★" not in tr_unrated and "☆" not in tr_unrated

    # Menu contains all expected items when Import review is set
    menu_html = r_unrated.text.split('<details id="menu"', 1)[1].split("</nav>", 1)[0]
    for expected in (
        'href="/recipes/plain-broth/edit"',
        'action="/recipes/plain-broth/reviewed"',
        'id="scale"',
        'id="print"',
        'id="ai"',
        'id="details"',
        'id="rate"',
        'id="made-history"',
        'id="picture-edit"',
        'action="/preferences/pictures"',
        'href="/top"',
        'href="/import"',
    ):
        assert expected in menu_html

    # Recipe without Import review omits Mark reviewed
    r_both_like = client.get("/recipes/spiced-pear")
    assert 'action="/recipes/spiced-pear/reviewed"' not in r_both_like.text

    # 2. Default 'like' style: shows Flag thumb only (never stars); stars-only recipe shows nothing
    tr_both_like = _title_row(r_both_like.text)
    assert 'aria-label="Thumbs down">👎</span>' in tr_both_like
    assert "★" not in tr_both_like and "☆" not in tr_both_like
    assert 'name="flag"' in r_both_like.text and 'name="rating"' not in r_both_like.text
    assert 'name="flag"' not in tr_both_like and 'name="rating"' not in tr_both_like

    tr_stars_only_in_like = _title_row(client.get("/recipes/honey-bun").text)
    assert "recipe-rating-mark" not in tr_stars_only_in_like
    assert "★" not in tr_stars_only_in_like

    # 3. POST /preferences/rating-style requires CSRF, rejects bad values, blocks open redirects
    assert (
        client.post(
            "/preferences/rating-style",
            data={"rating_style": "stars", "next": "/recipes/spiced-pear"},
            follow_redirects=False,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/preferences/rating-style",
            data={"csrf_token": token, "rating_style": "hearts"},
            follow_redirects=False,
        ).status_code
        == 400
    )
    for bad_next in ("https://evil.example/x", "//evil.example/x", r"/\evil"):
        r_bad = client.post(
            "/preferences/rating-style",
            data={"csrf_token": token, "rating_style": "stars", "next": bad_next},
            follow_redirects=False,
        )
        assert r_bad.status_code == 303
        assert r_bad.headers["location"] == "/"

    # 4. Switch to 'stars': sets cookie, redirects to recipe, shows filled stars only (never thumbs)
    r_sw_stars = client.post(
        "/preferences/rating-style",
        data={
            "csrf_token": token,
            "rating_style": "stars",
            "next": "/recipes/spiced-pear",
        },
        follow_redirects=False,
    )
    assert r_sw_stars.status_code == 303
    assert r_sw_stars.headers["location"] == "/recipes/spiced-pear"
    assert client.cookies.get("rating_style") == "stars"
    assert "rating_style=stars" in r_sw_stars.headers["set-cookie"]

    r_both_stars = client.get("/recipes/spiced-pear")
    tr_both_stars = _title_row(r_both_stars.text)
    assert 'aria-label="3 stars">★★★</span>' in tr_both_stars
    assert "👍" not in tr_both_stars and "👎" not in tr_both_stars and "☆" not in tr_both_stars
    assert 'name="flag"' not in tr_both_stars and 'name="rating"' not in tr_both_stars
    assert 'name="rating"' in r_both_stars.text and 'name="flag"' not in r_both_stars.text

    # Unrated and flag-only recipes show nothing in 'stars' style
    assert "recipe-rating-mark" not in _title_row(client.get("/recipes/plain-broth").text)
    assert "recipe-rating-mark" not in _title_row(client.get("/recipes/mint-tea").text)

    # 5. Switching back to 'like' preserves both stored Flag and Rating without erasing either
    r_sw_like = client.post(
        "/preferences/rating-style",
        data={
            "csrf_token": token,
            "rating_style": "like",
            "next": "/recipes/spiced-pear",
        },
        follow_redirects=False,
    )
    assert r_sw_like.status_code == 303
    assert client.cookies.get("rating_style") == "like"
    with open_store(db_path) as st:
        stored = st.get("spiced-pear")
        assert stored is not None
        assert stored.info["Flag"] == "Thumbs down"
        assert stored.info["Rating"] == "3"
        assert stored.info["Review"] == "Needs more ginger"
    assert 'aria-label="Thumbs down">👎</span>' in _title_row(client.get("/recipes/spiced-pear").text)

    # 6. Info is collapsed by default and desktop CSS never hides #info > summary
    assert _open_details_ids(r_both_stars.text) == []
    assert '<details id="info">' in r_both_stars.text
    assert ".recipe-top[data-no-pictures=\"1\"]" in css_text()
    assert "@media (min-width: 641px)" not in css_text()


# ---------------------------------------------------------------------------
# Sticky menu, Close button, ?menu= state, collapsible Story, optional sections
# ---------------------------------------------------------------------------


def test_sticky_menu_close_button_and_no_outside_dismiss(tmp_path: Path) -> None:
    db_path = tmp_path / "sticky_menu.db"
    rec = _make_recipe("barley-stew", "Barley Stew", info={"Servings": "4"})
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(rec)) == []

    app = create_app(db_path)
    client = TestClient(app)

    # Default page: menu closed, Close button visible inside overlay panel
    resp = client.get("/recipes/barley-stew")
    assert resp.status_code == 200
    html = resp.text
    assert _open_details_ids(html) == []
    menu_panel = html.split('<div class="recipe-menu-panel">', 1)[1].split("</nav>", 1)[0]
    assert 'id="menu-close-form"' in menu_panel
    assert 'action="/recipes/barley-stew"' in menu_panel
    assert 'data-close-url="/recipes/barley-stew"' in menu_panel
    assert 'class="btn-secondary menu-close-btn"' in menu_panel
    assert ">Close</button>" in menu_panel
    # Native <details> overlay has no document click listener closing it on outside clicks
    script = html.split("<script>", 1)[1].split("</script>", 1)[0]
    assert 'document.addEventListener("click"' not in script
    assert "window.history.replaceState" in script

    # Scaled page with ?menu=rate: Close form preserves scale=2 and omits menu
    scaled_open = client.get("/recipes/barley-stew?scale=2&menu=rate")
    assert scaled_open.status_code == 200
    assert _open_details_ids(scaled_open.text) == ["menu", "rate"]
    scaled_panel = scaled_open.text.split('<div class="recipe-menu-panel">', 1)[1].split("</nav>", 1)[0]
    assert 'data-close-url="/recipes/barley-stew?scale=2"' in scaled_panel
    assert '<input type="hidden" name="scale" value="2">' in scaled_panel

    # Following the Close form target removes ?menu=... so reload shows menu closed
    closed = client.get("/recipes/barley-stew?scale=2")
    assert closed.status_code == 200
    assert _open_details_ids(closed.text) == []
    assert 'id="scale-banner"' in closed.text


def test_menu_posts_keep_menu_and_panel_open_and_validate_query(tmp_path: Path) -> None:
    db_path = tmp_path / "menu_posts.db"
    media_dir = tmp_path / "media"
    rec = _make_recipe(
        "fennel-soup",
        "Fennel Soup",
        info={"Servings": "4", "Import review": "Needs review"},
    )
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(rec)) == []

    app = create_app(db_path, media_dir=media_dir)
    client = TestClient(app)
    token = app.state.csrf_token

    # Allow-listed ?menu= values open #menu and the matching panel
    for panel in ("scale", "print", "ai", "details", "rate", "made-history", "story-edit", "picture-edit"):
        r = client.get(f"/recipes/fennel-soup?menu={panel}")
        assert r.status_code == 200
        assert _open_details_ids(r.text) == ["menu", panel]
    r_open = client.get("/recipes/fennel-soup?menu=open")
    assert r_open.status_code == 200
    assert _open_details_ids(r_open.text) == ["menu"]

    # Unknown / hostile ?menu= values are ignored (menu stays closed, no XSS)
    for bad_menu in ("", "bogus", "info", "story-disclosure", "../etc", "<script>alert(1)</script>"):
        r_bad = client.get("/recipes/fennel-soup", params={"menu": bad_menu})
        assert r_bad.status_code == 200
        assert _open_details_ids(r_bad.text) == []
        assert "<script>alert(1)</script>" not in r_bad.text

    # 1. Rating style POST (using rendered next hidden input) -> stays on #rate
    page0 = client.get("/recipes/fennel-soup").text
    assert 'name="next" value="/recipes/fennel-soup?menu=rate"' in page0
    assert 'name="next" value="/recipes/fennel-soup?menu=open"' in page0
    r_style = client.post(
        "/preferences/rating-style",
        data={
            "csrf_token": token,
            "rating_style": "stars",
            "next": "/recipes/fennel-soup?menu=rate",
        },
        follow_redirects=False,
    )
    assert r_style.status_code == 303
    assert r_style.headers["location"] == "/recipes/fennel-soup?menu=rate"
    assert _open_details_ids(client.get(r_style.headers["location"]).text) == ["menu", "rate"]

    # 2. Rating POST -> stays on #rate
    r_rating = client.post(
        "/recipes/fennel-soup/rating",
        data={"csrf_token": token, "rating": "4"},
        follow_redirects=False,
    )
    assert r_rating.status_code == 303
    assert r_rating.headers["location"] == "/recipes/fennel-soup?menu=rate"
    assert _open_details_ids(client.get(r_rating.headers["location"]).text) == ["menu", "rate"]

    # 3. Review POST -> stays on #rate
    r_review = client.post(
        "/recipes/fennel-soup/rating",
        data={"csrf_token": token, "review": "Bright and silky"},
        follow_redirects=False,
    )
    assert r_review.status_code == 303
    assert r_review.headers["location"] == "/recipes/fennel-soup?menu=rate"
    assert _open_details_ids(client.get(r_review.headers["location"]).text) == ["menu", "rate"]

    # 4. Pictures toggle POST (using rendered next hidden input) -> stays on #menu
    r_pic_toggle = client.post(
        "/preferences/pictures",
        data={
            "csrf_token": token,
            "show_pictures": "0",
            "next": "/recipes/fennel-soup?menu=open",
        },
        follow_redirects=False,
    )
    assert r_pic_toggle.status_code == 303
    assert r_pic_toggle.headers["location"] == "/recipes/fennel-soup?menu=open"
    assert _open_details_ids(client.get(r_pic_toggle.headers["location"]).text) == ["menu"]

    # 5. Mark reviewed POST -> stays on #menu
    r_rev = client.post(
        "/recipes/fennel-soup/reviewed",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert r_rev.status_code == 303
    assert r_rev.headers["location"] == "/recipes/fennel-soup?menu=open"
    assert _open_details_ids(client.get(r_rev.headers["location"]).text) == ["menu"]

    # 6. Picture upload, make lead, delete -> each stays on #picture-edit
    p1 = _make_png(4, 4, shade=60)
    p2 = _make_png(5, 5, shade=190)
    r_up = client.post(
        "/recipes/fennel-soup/pictures",
        data={"csrf_token": token},
        files=[("file", ("a.png", p1, "image/png")), ("file", ("b.png", p2, "image/png"))],
        follow_redirects=False,
    )
    assert r_up.status_code == 303
    assert r_up.headers["location"] == "/recipes/fennel-soup?menu=picture-edit"
    assert _open_details_ids(client.get(r_up.headers["location"]).text) == ["menu", "picture-edit"]

    with open_store(db_path) as st:
        pics = st.get("fennel-soup")
        assert pics is not None
        from recipeinator.model import recipe_pictures
        pic_paths = recipe_pictures(pics)
    assert len(pic_paths) == 2

    r_lead = client.post(
        "/recipes/fennel-soup/pictures/lead",
        data={"csrf_token": token, "path": pic_paths[1]},
        follow_redirects=False,
    )
    assert r_lead.status_code == 303
    assert r_lead.headers["location"] == "/recipes/fennel-soup?menu=picture-edit"
    assert _open_details_ids(client.get(r_lead.headers["location"]).text) == ["menu", "picture-edit"]

    r_del = client.post(
        "/recipes/fennel-soup/pictures/delete",
        data={"csrf_token": token, "path": pic_paths[0]},
        follow_redirects=False,
    )
    assert r_del.status_code == 303
    assert r_del.headers["location"] == "/recipes/fennel-soup?menu=picture-edit"
    assert _open_details_ids(client.get(r_del.headers["location"]).text) == ["menu", "picture-edit"]

    # 7. Details POST -> stays on #details
    r_det = client.post(
        "/recipes/fennel-soup/details",
        data={"csrf_token": token, "category": "Soup"},
        follow_redirects=False,
    )
    assert r_det.status_code == 303
    assert r_det.headers["location"] == "/recipes/fennel-soup?menu=details"
    assert _open_details_ids(client.get(r_det.headers["location"]).text) == ["menu", "details"]

    # 8. Story POST -> stays on #story-edit (Story sits in Recipe info by default, so no
    # #story-disclosure on the page)
    r_story = client.post(
        "/recipes/fennel-soup/story",
        data={"csrf_token": token, "story": "First made on a rainy Tuesday."},
        follow_redirects=False,
    )
    assert r_story.status_code == 303
    assert r_story.headers["location"] == "/recipes/fennel-soup?menu=story-edit"
    assert _open_details_ids(client.get(r_story.headers["location"]).text) == [
        "menu",
        "story-edit",
    ]
    # Clear story again so remaining assertions check menu ids cleanly
    r_clear_story = client.post(
        "/recipes/fennel-soup/story",
        data={"csrf_token": token, "story": ""},
        follow_redirects=False,
    )
    assert r_clear_story.status_code == 303
    assert r_clear_story.headers["location"] == "/recipes/fennel-soup?menu=story-edit"
    assert _open_details_ids(client.get(r_clear_story.headers["location"]).text) == [
        "menu",
        "story-edit",
    ]

    # 9. Made from inside menu (with menu=made-history, even blank date) and Made undo -> #made-history
    r_made_menu = client.post(
        "/recipes/fennel-soup/made",
        data={"csrf_token": token, "menu": "made-history", "made_on": ""},
        follow_redirects=False,
    )
    assert r_made_menu.status_code == 303
    assert r_made_menu.headers["location"] == "/recipes/fennel-soup?menu=made-history"
    assert _open_details_ids(client.get(r_made_menu.headers["location"]).text) == [
        "menu",
        "made-history",
    ]

    # Outside-menu + Made it button (no menu/made_on) keeps menu closed; bogus menu ignored
    r_made_quick = client.post(
        "/recipes/fennel-soup/made",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert r_made_quick.status_code == 303
    assert r_made_quick.headers["location"] == "/recipes/fennel-soup#made"

    r_made_bogus = client.post(
        "/recipes/fennel-soup/made",
        data={"csrf_token": token, "menu": "evil"},
        follow_redirects=False,
    )
    assert r_made_bogus.status_code == 303
    assert r_made_bogus.headers["location"] == "/recipes/fennel-soup#made"

    r_undo = client.post(
        "/recipes/fennel-soup/made/undo",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert r_undo.status_code == 303
    assert r_undo.headers["location"] == "/recipes/fennel-soup?menu=made-history"
    assert _open_details_ids(client.get(r_undo.headers["location"]).text) == [
        "menu",
        "made-history",
    ]

    # Reloading without ?menu=... (after Close) shows menu closed
    assert _open_details_ids(client.get("/recipes/fennel-soup").text) == []


def test_story_in_menu_and_collapsible_story_section_with_cookie(tmp_path: Path) -> None:
    db_path = tmp_path / "story_ui.db"
    rec = _make_recipe("ginger-biscuits", "Ginger Biscuits")
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(rec)) == []
    _show_notes_and_story_on_page(db_path)

    app = create_app(db_path)
    client = TestClient(app)
    token = app.state.csrf_token

    # No story: menu has "Add story"; page body renders NO Story section, heading, box, or edit link
    resp0 = client.get("/recipes/ginger-biscuits")
    assert resp0.status_code == 200
    html0 = resp0.text
    menu0 = html0.split('<details id="menu"', 1)[1].split("</nav>", 1)[0]
    body0 = html0.split("</nav>", 1)[1]
    assert 'id="story-edit"' in menu0
    assert "<summary>Add story</summary>" in menu0
    assert 'action="/recipes/ginger-biscuits/story"' in menu0
    assert 'id="story"' not in body0
    assert "<h2>Story</h2>" not in body0
    assert 'id="story-disclosure"' not in body0
    assert 'id="story-edit"' not in body0
    assert "Add story" not in body0
    assert "Edit story" not in body0

    # Add a story -> menu switches to "Edit story", page renders expanded <details open> with ^ control
    r_add = client.post(
        "/recipes/ginger-biscuits/story",
        data={"csrf_token": token, "story": "Baked for winter solstice."},
        follow_redirects=False,
    )
    assert r_add.status_code == 303
    assert r_add.headers["location"] == "/recipes/ginger-biscuits?menu=story-edit"

    resp1 = client.get("/recipes/ginger-biscuits")
    assert resp1.status_code == 200
    html1 = resp1.text
    menu1 = html1.split('<details id="menu"', 1)[1].split("</nav>", 1)[0]
    body1 = html1.split("</nav>", 1)[1]
    assert "<summary>Edit story</summary>" in menu1
    assert "Baked for winter solstice." in menu1
    assert '<section id="story">' in body1
    story_sec = body1.split('<section id="story">', 1)[1].split("</section>", 1)[0]
    assert '<details id="story-disclosure" class="story-disclosure" open>' in story_sec
    assert "<h2>Story</h2>" in story_sec
    assert 'class="story-chevron"' in story_sec
    assert '<div class="prose">Baked for winter solstice.</div>' in story_sec
    assert "<form" not in story_sec
    assert "Edit story" not in story_sec
    # Inline JS updates story_closed cookie on toggle without a page jump
    assert 'story_closed=1; path=/; max-age=31536000; SameSite=Lax' in body1
    assert 'story_closed=; path=/; max-age=0; SameSite=Lax' in body1

    # Cookie story_closed=1 renders Story section collapsed (no `open` attribute on #story-disclosure)
    client.cookies.set("story_closed", "1")
    resp_closed = client.get("/recipes/ginger-biscuits")
    assert resp_closed.status_code == 200
    story_closed_sec = resp_closed.text.split('<section id="story">', 1)[1].split("</section>", 1)[0]
    assert '<details id="story-disclosure" class="story-disclosure">' in story_closed_sec
    assert '<details id="story-disclosure" class="story-disclosure" open>' not in story_closed_sec
    assert _open_details_ids(resp_closed.text) == []

    # Non-'1' cookie values keep Story expanded
    client.cookies.set("story_closed", "0")
    resp_reopen = client.get("/recipes/ginger-biscuits")
    assert _open_details_ids(resp_reopen.text) == ["story-disclosure"]

    # Clearing story removes the Story section completely and returns menu summary to "Add story"
    r_clr = client.post(
        "/recipes/ginger-biscuits/story",
        data={"csrf_token": token, "story": "   "},
        follow_redirects=False,
    )
    assert r_clr.status_code == 303
    resp_empty = client.get("/recipes/ginger-biscuits")
    assert 'id="story"' not in resp_empty.text
    assert "<h2>Story</h2>" not in resp_empty.text
    assert "<summary>Add story</summary>" in resp_empty.text


def test_optional_sections_not_rendered_when_empty(tmp_path: Path) -> None:
    db_path = tmp_path / "optional_sections.db"

    empty_rec = _make_recipe("plain-broth", "Plain Broth")
    whitespace_rec = _make_recipe(
        "blank-fields",
        "Blank Fields",
        info={"Source relation": "Inspired by"},
        notes="   \n  ",
        story="   \n  ",
        source_note="   \n  ",
    )
    source_only_rec = _make_recipe(
        "source-only",
        "Source Only",
        info={"Source": "https://example.com/broth"},
        source_note="   ",
    )
    source_note_only_rec = _make_recipe(
        "source-note-only",
        "Source Note Only",
        source_note="Adapted from handwritten card.",
    )
    full_rec = _make_recipe(
        "full-loaf",
        "Full Loaf",
        info={"Source": "[Hearth Book](https://example.com/loaf)", "Source relation": "Based on"},
        notes="Cool completely before slicing.",
        story="Sunday afternoon staple.",
        source_note="Reduced sugar slightly.",
    )
    variant_rec = _make_recipe(
        "full-loaf-air-fryer",
        "Full Loaf — Air Fryer",
        info={"Variant of": "full-loaf", "Variant": "Air Fryer"},
    )

    with open_store(db_path) as st:
        for rec in (
            empty_rec,
            whitespace_rec,
            source_only_rec,
            source_note_only_rec,
            full_rec,
            variant_rec,
        ):
            assert st.add_markdown(render_markdown(rec)) == []
    _show_notes_and_story_on_page(db_path)

    app = create_app(db_path)
    client = TestClient(app)

    # Empty and whitespace-only recipes render NONE of Notes, Story, Source, Variants
    for rid in ("plain-broth", "blank-fields"):
        html = client.get(f"/recipes/{rid}").text
        for forbidden in (
            'id="notes"',
            "<h2>Notes</h2>",
            'id="story"',
            "<h2>Story</h2>",
            'id="source"',
            "<h2>Source</h2>",
            'id="variants"',
            "<h2>Variants</h2>",
        ):
            assert forbidden not in html, f"unexpected {forbidden!r} on {rid}"

    # Source with whitespace-only source_note renders source-line but omits empty blockquote
    src_only_html = client.get("/recipes/source-only").text
    assert '<section id="source">' in src_only_html
    assert 'class="source-line"' in src_only_html
    assert 'class="source-note"' not in src_only_html

    # Source note without Source renders blockquote but omits empty source-line
    sn_only_html = client.get("/recipes/source-note-only").text
    assert '<section id="source">' in sn_only_html
    assert 'class="source-line"' not in sn_only_html
    assert 'class="source-note"' in sn_only_html

    # Recipe with all four optional sections renders all four
    full_html = client.get("/recipes/full-loaf").text
    for expected in (
        '<section id="notes">',
        "<h2>Notes</h2>",
        '<section id="story">',
        "<h2>Story</h2>",
        '<section id="source">',
        "<h2>Source</h2>",
        '<section id="variants">',
        "<h2>Variants</h2>",
        "Full Loaf — Air Fryer",
    ):
        assert expected in full_html
