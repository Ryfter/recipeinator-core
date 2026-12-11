"""Tests for Brief 21: print style registry, visual styles, settings, and export formats."""

from __future__ import annotations

import io
import json
from pathlib import Path
from urllib.parse import unquote, urlparse
import zipfile

from fastapi.testclient import TestClient
import pytest

from recipeinator import exporters, print_styles, render as render_mod
from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.render import RunResult
from recipeinator.store import open_store
from recipeinator.web import create_app


def _invented_recipe() -> Recipe:
    """Return an invented recipe with ingredient groups, method groups, temps, and times."""
    return Recipe(
        title="Smoked Cedar Lentil Bake",
        recipe_id="smoked-cedar-lentil-bake",
        info={
            "Recipe ID": "smoked-cedar-lentil-bake",
            "Servings": "6",
            "Prep time": "20 minutes",
            "Cook time": "45 minutes",
            "Total time": "1 hour 5 minutes",
            "Category": "Main",
            "Cuisine": "Pacific",
            "Difficulty": "Medium",
            "Version": "REV-2",
            "Cookbooks": "Cabin Favorites",
        },
        story=(
            "Developed during a rainy coastal weekend when only pantry staples and "
            "a cast-iron skillet were on hand. Slow roasting concentrates the broth."
        ),
        ingredients=[
            Ingredient("2", "cups", "green lentils", "rinsed"),
            Ingredient("4", "cups", "vegetable broth", None),
            Ingredient("1", "tsp", "smoked paprika", None),
            Ingredient("3", "tbsp", "olive oil", None),
            Ingredient("1/2", "cup", "toasted breadcrumbs", "coarse"),
            Ingredient("a pinch", None, "flaky salt", None),
        ],
        ingredient_groups={0: "Lentil Base", 3: "Crisp Topping"},
        instructions=[
            "Heat oven to 375°F (190°C) and oil a baking dish.",
            "Simmer lentils and broth with paprika for 25 minutes until tender.",
            "Toss breadcrumbs with olive oil and flaky salt.",
            "Bake uncovered for 18-20 minutes at 400°F until golden, then rest 5 mins.",
        ],
        instruction_groups={0: "Stovetop", 2: "Oven Finish"},
        notes="Reheats well the next day; add a splash of broth if dry.",
        source_note="Adapted from an old harbor kitchen card.",
    )


def _second_invented_recipe() -> Recipe:
    return Recipe(
        title="Ginger Citrus Flatbread",
        recipe_id="ginger-citrus-flatbread",
        info={
            "Recipe ID": "ginger-citrus-flatbread",
            "Servings": "4",
            "Total time": "30 minutes",
            "Category": "Bread",
            "Cookbooks": "Cabin Favorites",
        },
        ingredients=[
            Ingredient("2", "cups", "all-purpose flour", None),
            Ingredient("1", "tbsp", "grated ginger", "fresh"),
            Ingredient("3/4", "cup", "warm water", None),
        ],
        instructions=[
            "Knead flour, ginger, and water for 5 minutes.",
            "Sear on a dry skillet at 425 degrees F for 3 minutes per side.",
        ],
    )


def _seed_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as st:
        for rec in (_invented_recipe(), _second_invented_recipe()):
            problems = st.add_markdown(render_markdown(rec))
            assert problems == [], problems
    return db_path


def _fake_runner():
    captured_argv: list[list[str]] = []
    captured_html: list[str] = []

    def runner(argv, timeout):
        argv_list = list(argv)
        captured_argv.append(argv_list)
        output_path = None
        for arg in argv_list:
            if arg.startswith("--print-to-pdf=") or arg.startswith("--screenshot="):
                output_path = Path(arg.split("=", 1)[1])
        input_path = Path(unquote(urlparse(argv_list[-1]).path))
        captured_html.append(input_path.read_text(encoding="utf-8"))
        if output_path is not None:
            if any(arg.startswith("--print-to-pdf=") for arg in argv_list):
                output_path.write_bytes(b"%PDF-1.4 mock-export\n")
            else:
                output_path.write_bytes(b"\x89PNG\r\n\x1a\nmock-export")
        return RunResult(returncode=0, stderr="")

    return runner, captured_argv, captured_html


# ---------------------------------------------------------------------------
# Style registry & helper unit tests
# ---------------------------------------------------------------------------


def test_style_registry_metadata_and_fallback() -> None:
    names = [s.name for s in print_styles.PRINT_STYLES]
    for required in (
        "plain",
        "cute",
        "engineer",
        "index-card",
        "cookbook",
        "large-print",
        "minimal",
        "shopping-slip",
        "wall-poster",
    ):
        assert required in names

    for style in print_styles.PRINT_STYLES:
        assert style.label.strip()
        assert style.description.strip()
        assert style.paper_default in print_styles.VALID_PRINT_SIZES
        assert style.template.endswith(".html")

    assert print_styles.resolve_style("engineer").name == "engineer"
    assert print_styles.resolve_style("INDEX_CARD").name == "index-card"
    assert print_styles.resolve_style("unknown-style").name == "plain"
    assert (
        print_styles.resolve_style("unknown-style", default="cookbook").name
        == "cookbook"
    )


def test_bom_numbering_and_procedure_step_ids() -> None:
    rec = _invented_recipe()
    ing_sections = [
        ("Lentil Base", rec.ingredients[:3]),
        ("Crisp Topping", rec.ingredients[3:]),
    ]
    bom = print_styles.build_bom_sections(ing_sections)
    assert len(bom) == 2
    assert bom[0]["group_code"] == "G01"
    assert bom[0]["label"] == "Lentil Base"
    assert [r["item_no"] for r in bom[0]["rows"]] == ["01", "02", "03"]
    assert bom[1]["group_code"] == "G02"
    assert bom[1]["label"] == "Crisp Topping"
    assert [r["item_no"] for r in bom[1]["rows"]] == ["04", "05", "06"]

    inst_sections = [
        ("Stovetop", rec.instructions[:2]),
        ("Oven Finish", rec.instructions[2:]),
    ]
    proc = print_styles.build_procedure_sections(inst_sections)
    assert [s["step_id"] for s in proc[0]["steps"]] == ["1.1", "1.2"]
    assert [s["step_id"] for s in proc[1]["steps"]] == ["2.1", "2.2"]


def test_critical_parameter_extraction() -> None:
    proc = print_styles.build_procedure_sections(
        [
            (
                "Stovetop",
                [
                    "Preheat to 375°F (190°C) or gas mark 5.",
                    "Simmer for 25 minutes until tender.",
                ],
            ),
            (
                "Oven Finish",
                [
                    "Bake for 18-20 minutes at 400°F, then rest 5 mins.",
                    "Check again after 25 minutes if needed.",
                ],
            ),
        ]
    )
    params = print_styles.extract_critical_parameters(proc)
    temps = [p["value"] for p in params if p["kind"] == "Temperature"]
    times = [p["value"] for p in params if p["kind"] == "Time"]

    assert "375°F" in temps
    assert "190°C" in temps
    assert "gas mark 5" in temps
    assert "400°F" in temps
    assert "25 minutes" in times
    assert "18-20 minutes" in times
    assert "5 mins" in times
    # Duplicate "25 minutes" should only appear once
    assert times.count("25 minutes") == 1
    assert any(p["step_ref"] == "Step 2.1" for p in params)


# ---------------------------------------------------------------------------
# Rendering every style + print/PDF/PNG dispatch + settings + fallback
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("style_name", "markers"),
    [
        ("plain", ("style-plain", "Lentil Base", "Stovetop")),
        ("cute", ("style-cute", "Lentil Base", "Oven Finish")),
        (
            "engineer",
            (
                "RECIPE SPECIFICATION SHEET",
                "BILL OF MATERIALS",
                "CRITICAL PARAMETERS",
                "PROCEDURE",
                "NOTES / REVISION LOG",
                "G01 — Lentil Base",
                "G02 — Crisp Topping",
                "1.1",
                "2.1",
                "375°F",
                "25 minutes",
            ),
        ),
        (
            "index-card",
            ("sheet-index-card", "FRONT", "BACK", "Lentil Base", "Oven Finish"),
        ),
        (
            "cookbook",
            ("sheet-cookbook", "cb-headnote", "cb-columns", "Lentil Base", "Stovetop"),
        ),
        (
            "large-print",
            ("sheet-large-print", "18pt", "Lentil Base", "Oven Finish"),
        ),
        (
            "minimal",
            ("sheet-minimal", "min-ing-cols", "Lentil Base", "Stovetop"),
        ),
        (
            "shopping-slip",
            ("SHOPPING SLIP", "slip-checkbox", "Lentil Base", "Crisp Topping"),
        ),
        (
            "wall-poster",
            ("sheet-wall-poster", "poster-title", "Lentil Base", "Oven Finish"),
        ),
    ],
)
def test_every_style_renders_valid_standalone_html(
    tmp_path: Path, style_name: str, markers: tuple[str, ...]
) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)

    resp = client.get(f"/recipes/smoked-cedar-lentil-bake/print?style={style_name}")
    assert resp.status_code == 200
    html = resp.text
    assert "<!doctype html>" in html.lower()
    assert f"style-{style_name}" in html
    for marker in markers:
        assert marker in html, f"Expected {marker!r} in {style_name} style HTML"

    # Standalone print guarantees
    assert "<link" not in html.lower()
    assert "@import" not in html.lower()
    assert 'style="' not in html
    assert "overflow: hidden" not in html.lower()
    assert "transform: scale" not in html.lower()
    assert "break-inside: avoid" in html
    assert "break-after: avoid" in html

    # A4 paper support via @page
    a4_resp = client.get(
        f"/recipes/smoked-cedar-lentil-bake/print?style={style_name}&size=a4"
    )
    assert a4_resp.status_code == 200
    if style_name not in ("plain", "cute"):
        assert "210mm 297mm" in a4_resp.text


def test_shopping_slip_scales_ingredients_and_omits_steps(tmp_path: Path) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)

    resp = client.get(
        "/recipes/smoked-cedar-lentil-bake/print?style=shopping-slip&scale=2"
    )
    assert resp.status_code == 200
    html = resp.text
    assert "Scaled ×2" in html
    assert 'data-name="green lentils" data-amount="4"' in html
    assert "Heat oven to 375°F" not in html


def test_pdf_and_png_downloads_respect_style_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _seed_db(tmp_path)
    runner, captured_argv, captured_html = _fake_runner()
    monkeypatch.setattr(render_mod, "find_browser", lambda configured=None: Path("/fake/chrome"))
    app = create_app(db_path, render_runner=runner)
    client = TestClient(app)

    # Engineer PDF
    pdf_resp = client.get(
        "/recipes/smoked-cedar-lentil-bake/print/download?format=pdf&style=engineer"
    )
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"] == "application/pdf"
    assert "engineer.pdf" in pdf_resp.headers["content-disposition"]
    assert "BILL OF MATERIALS" in captured_html[-1]

    # Index card 5x8 PNG
    png_resp = client.get(
        "/recipes/smoked-cedar-lentil-bake/print/download?format=png&style=index-card&size=card58"
    )
    assert png_resp.status_code == 200
    assert png_resp.headers["content-type"] == "image/png"
    assert "card58-index-card.png" in png_resp.headers["content-disposition"]
    assert "--window-size=768,480" in captured_argv[-1]
    assert "sheet-index-card" in captured_html[-1]

    # Unknown style falls back to default (plain) instead of failing
    fb_resp = client.get(
        "/recipes/smoked-cedar-lentil-bake/print/download?format=pdf&style=nonexistent"
    )
    assert fb_resp.status_code == 200
    assert "-plain.pdf" in fb_resp.headers["content-disposition"]
    assert "style-plain" in captured_html[-1]


def test_default_print_style_and_paper_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _seed_db(tmp_path)
    runner, _argv, captured_html = _fake_runner()
    monkeypatch.setattr(render_mod, "find_browser", lambda configured=None: Path("/fake/chrome"))
    app = create_app(db_path, render_runner=runner)
    client = TestClient(app)

    settings_page = client.get("/settings")
    assert settings_page.status_code == 200
    assert "Default print style" in settings_page.text
    assert 'id="printing-settings"' in settings_page.text

    post = client.post(
        "/settings/printing",
        data={
            "csrf_token": app.state.csrf_token,
            "default_print_style": "engineer",
            "default_print_paper": "a4",
        },
        follow_redirects=False,
    )
    assert post.status_code == 303

    # Omitting ?style= and ?size= now uses Engineer + A4
    print_resp = client.get("/recipes/smoked-cedar-lentil-bake/print")
    assert print_resp.status_code == 200
    assert "BILL OF MATERIALS" in print_resp.text
    assert "210mm 297mm" in print_resp.text

    # Bad ?style= falls back to owner's saved default (engineer)
    bad_resp = client.get("/recipes/smoked-cedar-lentil-bake/print?style=bogus")
    assert bad_resp.status_code == 200
    assert "BILL OF MATERIALS" in bad_resp.text

    # PDF download without ?style= uses saved default too
    pdf_resp = client.get(
        "/recipes/smoked-cedar-lentil-bake/print/download?format=pdf"
    )
    assert pdf_resp.status_code == 200
    assert "a4-engineer.pdf" in pdf_resp.headers["content-disposition"]
    assert "BILL OF MATERIALS" in captured_html[-1]


# ---------------------------------------------------------------------------
# New export formats + Recipe menu + Collection export
# ---------------------------------------------------------------------------


def test_single_recipe_export_formats_and_headers(tmp_path: Path) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)

    with open_store(db_path) as st:
        expected_md = st.get_markdown("smoked-cedar-lentil-bake")

    # Markdown (as-is)
    md_resp = client.get("/recipes/smoked-cedar-lentil-bake/export/markdown")
    assert md_resp.status_code == 200
    assert md_resp.headers["content-type"].startswith("text/markdown")
    assert 'filename="smoked-cedar-lentil-bake.md"' in md_resp.headers["content-disposition"]
    assert md_resp.text == expected_md

    # Plain text (with scale)
    txt_resp = client.get("/recipes/smoked-cedar-lentil-bake/export/text?scale=2")
    assert txt_resp.status_code == 200
    assert txt_resp.headers["content-type"].startswith("text/plain")
    assert 'filename="smoked-cedar-lentil-bake.txt"' in txt_resp.headers["content-disposition"]
    assert "Smoked Cedar Lentil Bake (×2)" in txt_resp.text
    assert "[Lentil Base]" in txt_resp.text
    assert "- 4 cups green lentils, rinsed" in txt_resp.text
    assert "[Oven Finish]" in txt_resp.text

    # JSON
    json_resp = client.get("/recipes/smoked-cedar-lentil-bake/export/json")
    assert json_resp.status_code == 200
    assert json_resp.headers["content-type"].startswith("application/json")
    assert 'filename="smoked-cedar-lentil-bake.json"' in json_resp.headers["content-disposition"]
    payload = json.loads(json_resp.text)
    assert payload["recipe_id"] == "smoked-cedar-lentil-bake"
    assert payload["title"] == "Smoked Cedar Lentil Bake"
    assert payload["ingredients"][0]["group"] == "Lentil Base"
    assert payload["ingredients"][3]["group"] == "Crisp Topping"
    assert payload["instructions"][2]["group"] == "Oven Finish"

    # Existing Cooklang still works
    cook_resp = client.get("/recipes/smoked-cedar-lentil-bake/cooklang")
    assert cook_resp.status_code == 200
    assert 'filename="smoked-cedar-lentil-bake.cook"' in cook_resp.headers["content-disposition"]

    # Missing recipe returns 404 on all formats
    for path in (
        "/recipes/no-such-recipe/export/markdown",
        "/recipes/no-such-recipe/export/text",
        "/recipes/no-such-recipe/export/json",
    ):
        assert client.get(path).status_code == 404


def test_recipe_menu_groups_print_and_export_with_style_choice(tmp_path: Path) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)

    resp = client.get("/recipes/smoked-cedar-lentil-bake")
    assert resp.status_code == 200
    html = resp.text
    assert "<summary>Print and export</summary>" in html
    assert 'name="style"' in html
    assert 'value="engineer"' in html
    assert "/recipes/smoked-cedar-lentil-bake/export/markdown" in html
    assert "/recipes/smoked-cedar-lentil-bake/export/text" in html
    assert "/recipes/smoked-cedar-lentil-bake/export/json" in html
    assert "/recipes/smoked-cedar-lentil-bake/cooklang" in html


def test_collection_export_zip_with_markdown_toc_and_cookbook_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _seed_db(tmp_path)
    runner, _argv, captured_html = _fake_runner()
    monkeypatch.setattr(render_mod, "find_browser", lambda configured=None: Path("/fake/chrome"))
    app = create_app(db_path, render_runner=runner)
    client = TestClient(app)

    # Export whole library in Engineer style
    resp = client.post(
        "/export/collection",
        data={
            "csrf_token": app.state.csrf_token,
            "scope": "all",
            "style": "engineer",
        },
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    assert "engineer" in resp.headers["content-disposition"]

    with zipfile.ZipFile(io.BytesIO(resp.content), "r") as zf:
        names = set(zf.namelist())
        assert "recipes/smoked-cedar-lentil-bake.md" in names
        assert "recipes/ginger-citrus-flatbread.md" in names
        assert "cookbook.html" in names
        assert "cookbook.pdf" in names
        assert zf.read("cookbook.pdf").startswith(b"%PDF-")
        cb_html = zf.read("cookbook.html").decode("utf-8")
        assert "Table of Contents" in cb_html
        assert "Smoked Cedar Lentil Bake" in cb_html
        assert "Ginger Citrus Flatbread" in cb_html
        assert "BILL OF MATERIALS" in cb_html

    assert "Table of Contents" in captured_html[-1]

    # Selected recipes only
    sel_resp = client.post(
        "/export/collection",
        data={
            "csrf_token": app.state.csrf_token,
            "scope": "selected",
            "ids": ["ginger-citrus-flatbread"],
            "style": "cookbook",
        },
    )
    assert sel_resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(sel_resp.content), "r") as zf:
        names = set(zf.namelist())
        assert "recipes/ginger-citrus-flatbread.md" in names
        assert "recipes/smoked-cedar-lentil-bake.md" not in names
        assert "cookbook.pdf" in names

    # Graceful fallback when no browser is available
    monkeypatch.setattr(
        render_mod,
        "find_browser",
        lambda configured=None: (_ for _ in ()).throw(
            render_mod.BrowserNotFound("No browser installed")
        ),
    )
    no_browser_resp = client.post(
        "/export/collection",
        data={
            "csrf_token": app.state.csrf_token,
            "scope": "all",
            "style": "minimal",
        },
    )
    assert no_browser_resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(no_browser_resp.content), "r") as zf:
        names = set(zf.namelist())
        assert "cookbook.html" in names
        assert "README.txt" in names
        assert "cookbook.pdf" not in names
