from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "src" / "recipeinator" / "web" / "templates"

BASE_HTML = (TEMPLATES / "base.html").read_text(encoding="utf-8")
PRINT_HTML = (TEMPLATES / "print.html").read_text(encoding="utf-8")
CSS = re.search(r"<style>(.*?)</style>", BASE_HTML, re.S).group(1)
MOTION_BLOCK = CSS.split(
    "@media (prefers-reduced-motion: no-preference)", 1
)[1].split("@media (prefers-reduced-motion: reduce)", 1)[0]
FORBIDDEN = {"width", "height", "margin", "padding", "top", "left"}
STAGGER = "--i:{{ loop.index0 if loop.index0 < 12 else 12 }}"


def test_reduced_motion_guard_present():
    assert "@media (prefers-reduced-motion: no-preference)" in CSS
    assert "@media (prefers-reduced-motion: reduce)" in CSS
    reduce_block = CSS.split("@media (prefers-reduced-motion: reduce)", 1)[1]
    assert "animation: none" in reduce_block
    assert "opacity 100ms" in reduce_block


def test_no_transition_or_animation_on_forbidden_properties():
    declarations = re.findall(r"(?:transition|animation)\s*:\s*([^;}]+)", CSS)
    assert declarations
    for declaration in declarations:
        words = set(re.findall(r"[a-z-]+", declaration))
        assert not (words & FORBIDDEN), declaration
    assert "transform 120ms cubic-bezier(0.4, 0, 0.2, 1)" in CSS
    assert "opacity 120ms cubic-bezier(0.4, 0, 0.2, 1)" in CSS
    assert "infinite" not in CSS.lower()


def test_motion_timings_and_panels():
    assert "120ms" in MOTION_BLOCK
    assert "240ms" in MOTION_BLOCK
    assert "400ms" in MOTION_BLOCK
    assert "translateY(10px)" in MOTION_BLOCK
    for selector in (
        ".recipe-menu-panel",
        ".filter-overlay-panel",
        ".export-overlay-panel",
        ".menu-sub-body",
        "details > summary",
    ):
        assert selector in MOTION_BLOCK
    assert "@keyframes motion-settle" in MOTION_BLOCK
    assert "scale(1.05)" in MOTION_BLOCK


def test_recipe_content_is_not_animated():
    for selector in (
        "#ingredients",
        "#instructions",
        ".recipe-picture-lead",
        ".ing-table",
        ".prose",
    ):
        assert selector not in MOTION_BLOCK


def test_print_views_have_no_animation():
    assert not re.search(r"\b(?:animation|transition)\s*:", PRINT_HTML)
    assert "@keyframes" not in PRINT_HTML
    assert "@media print" in CSS
    print_block = CSS.split("@media print", 1)[1]
    assert "animation: none" in print_block
    assert "transition: none" in print_block


def test_row_stagger_variable_is_capped_at_12():
    top_text = (TEMPLATES / "top.html").read_text(encoding="utf-8")
    assert STAGGER in top_text
    table_text = (TEMPLATES / "_table.html").read_text(encoding="utf-8")
    # Main-table rows keep their existing <tr data-...> markup (asserted
    # verbatim by the page tests); their stagger is via nth-child delays
    # in the stylesheet, capped at 12 rows, with no delay beyond that.
    assert '<tr data-flag="{{ row.flag }}"' in table_text
    assert "#recipe-table tbody tr:nth-child(12)" in CSS
    assert "#recipe-table tbody tr:nth-child(2) { animation-delay: 20ms; }" in CSS
    assert "min(var(--i, 0), 11)" in CSS
    assert "* 20ms" in CSS
    assert "nth-child(n+13)" in CSS
    assert ".same-name-card" in CSS
    recipe_text = (TEMPLATES / "recipe.html").read_text(encoding="utf-8")
    assert '<div class="recipe-menu-panel">' in recipe_text
