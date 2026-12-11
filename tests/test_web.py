"""Tests for recipeinator.web, CSRF/Host protections, HTMX asset, and CLI serve."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
import socket
import subprocess
import sys
from typing import Any

from fastapi.testclient import TestClient
import pytest

from recipeinator.cli import main as cli_main
from recipeinator.format import render_markdown
from recipeinator.loader import load_folder
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import HTMX_SHA256, HTMX_VERSION, create_app


_TIDY_SOURCE = """\
Tessa Vance's <script>Moonberry Fold</script>

Ingredients
2 cups moonberries
1 teaspoon cedar spice

Instructions
Mix the moonberries and cedar spice, then bake.
"""

_TIDY_MARKDOWN = """\
```markdown
# <script>Moonberry Fold</script>

## Recipe Info

| Field | Value |
|---|---|
| Recipe ID | moonberry-fold |

## Ingredient List

| Amount | Unit | Ingredient | Preparation |
|---:|---|---|---|
| 2 | cups | moonberries |  |
| 1 | teaspoon | cedar spice |  |

## Instructions

1. Mix the moonberries and cedar spice, then bake.
```
"""


def _seed_db(tmp_path: Path) -> Path:
    folder = tmp_path / "recipes"
    folder.mkdir()

    r1 = Recipe(
        title="Herb Tart",
        recipe_id="herb-tart",
        info={
            "Recipe ID": "herb-tart",
            "Source": "[Meadow Kitchen](https://example.com/tart)",
            "Category": "Dinner",
            "Shared by": "Tessa Vance",
            "Status": "Regular rotation",
            "Tags": "savory, bake",
            "Import review": "Needs review",
        },
        story="Baked for a crisp autumn evening.",
        picture="images/herb-tart.png",
        ingredients=[
            Ingredient("1", "pinch", "flaky salt", None),
            Ingredient("2", "cups", "pastry flour", "sifted"),
            Ingredient("1", "cup", "ricotta", "drained"),
        ],
        ingredient_groups={1: "Crust", 2: "Filling"},
        instructions=[
            "Heat oven to 375 F.",
            "Mix flour and butter into a dough.",
            "Spread ricotta over dough and bake.",
        ],
        instruction_groups={1: "Prepare crust", 2: "Bake tart"},
        notes="Serve warm or at room temperature.",
        source_note="Adapted from an orchard supper.",
    )

    r2 = Recipe(
        title="Spiced <script>alert(1)</script> Oats",
        recipe_id="spiced-oats",
        info={
            "Recipe ID": "spiced-oats",
            "Source": "<b>Bold</b> [Link](https://example.com)",
            "Category": "Breakfast",
            "Tags": "quick",
        },
        ingredients=[Ingredient("1", "cup", "oats", "</textarea><img src=x onerror=1>")],
        instructions=["Simmer oats with cinnamon."],
    )

    for rec in (r1, r2):
        (folder / f"{rec.recipe_id}.md").write_text(
            render_markdown(rec), encoding="utf-8"
        )

    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as st:
        load_folder(st, folder)
    return db_path


def test_non_web_modules_import_without_fastapi() -> None:
    code = """
import sys
for mod in ("fastapi", "starlette", "uvicorn", "jinja2"):
    sys.modules[mod] = None
import recipeinator.store
import recipeinator.loader
import recipeinator.cli
print("ok")
"""
    res = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "ok"


def test_vendored_htmx_served_and_hash_matches(tmp_path: Path) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)

    resp = client.get("/static/htmx.min.js")
    assert resp.status_code == 200
    assert "javascript" in resp.headers["content-type"].lower()
    assert hashlib.sha256(resp.content).hexdigest() == HTMX_SHA256
    assert HTMX_VERSION == "2.0.11"


def test_table_page_filtering_sorting_htmx_and_escaping(tmp_path: Path) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)

    resp = client.get("/")
    assert resp.status_code == 200
    html = resp.text
    assert 'id="recipe-table"' in html
    assert '<script src="/static/htmx.min.js"></script>' in html
    assert "http://" not in html.split("<script")[1].split("</script>")[0]
    assert 'href="/recipes/herb-tart"' in html
    assert 'name="ids" value="herb-tart"' in html
    assert "2 recipes" in html
    # XSS escaping on title in table.
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html

    # Empty query params mean no filter.
    resp_empty = client.get("/?category=&q=&tag=&status=&shared_by=&ingredient=&review=")
    assert resp_empty.status_code == 200
    assert "2 recipes" in resp_empty.text

    # HTMX fragment has no <html> and filters correctly.
    frag = client.get(
        "/?category=Dinner&q=orchard",
        headers={"HX-Request": "true"},
    )
    assert frag.status_code == 200
    assert "<html" not in frag.text.lower()
    assert 'id="recipe-table"' in frag.text
    assert "Herb Tart" in frag.text
    assert "spiced-oats" not in frag.text

    # Sort descending puts Spiced Oats before Herb Tart.
    sorted_resp = client.get("/?sort=title&dir=desc", headers={"HX-Request": "true"})
    assert sorted_resp.status_code == 200
    assert sorted_resp.text.index("spiced-oats") < sorted_resp.text.index("herb-tart")


def test_recipe_page_groups_escaping_and_mark_reviewed(tmp_path: Path) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)
    token = app.state.csrf_token

    assert client.get("/recipes/unknown").status_code == 404

    resp = client.get("/recipes/herb-tart")
    assert resp.status_code == 200
    html = resp.text
    assert "<h3>Crust</h3>" in html
    assert "<h3>Filling</h3>" in html
    assert "<h3>Prepare crust</h3>" in html
    assert "<h3>Bake tart</h3>" in html
    # Ungrouped item precedes Crust heading.
    assert html.index("flaky salt") < html.index("<h3>Crust</h3>")
    assert html.index("<h3>Crust</h3>") < html.index("pastry flour")
    assert html.index("pastry flour") < html.index("<h3>Filling</h3>")
    # Picture path shown as text, not served as <img>.
    assert "images/herb-tart.png" in html
    assert "<img" not in html
    # Markdown link in Source shown as plain escaped text.
    assert "[Meadow Kitchen](https://example.com/tart)" in html
    assert 'action="/recipes/herb-tart/reviewed"' in html
    assert 'href="/recipes/herb-tart/edit"' in html

    # Escaping on recipe page for dangerous HTML.
    oats_resp = client.get("/recipes/spiced-oats")
    assert oats_resp.status_code == 200
    assert "<script>alert(1)</script>" not in oats_resp.text
    assert "<b>Bold</b>" not in oats_resp.text
    assert "&lt;b&gt;Bold&lt;/b&gt;" in oats_resp.text

    # Mark reviewed -> 303 and updates DB (keeps menu open).
    rev = client.post(
        "/recipes/herb-tart/reviewed",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert rev.status_code == 303
    assert rev.headers["location"] == "/recipes/herb-tart?menu=open"

    after = client.get("/recipes/herb-tart")
    assert 'action="/recipes/herb-tart/reviewed"' not in after.text

    # Unknown recipe reviewed -> 404 (with valid CSRF).
    assert (
        client.post(
            "/recipes/nope/reviewed",
            data={"csrf_token": token},
            follow_redirects=False,
        ).status_code
        == 404
    )


def test_edit_page_validation_and_textarea_escaping(tmp_path: Path) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)
    token = app.state.csrf_token

    assert client.get("/recipes/nope/edit").status_code == 404

    # Textarea escapes </textarea>.
    edit_oats = client.get("/recipes/spiced-oats/edit")
    assert edit_oats.status_code == 200
    assert "&lt;/textarea&gt;" in edit_oats.text

    # Invalid edit -> 422, shows problem code, line, message, keeps submitted text.
    with open_store(db_path) as st:
        original_md = st.get_markdown("herb-tart")
    bad_md = original_md.replace("| Recipe ID | herb-tart |", "| Recipe ID | wrong-id |")
    resp_422 = client.post(
        "/recipes/herb-tart/edit",
        data={"markdown": bad_md, "csrf_token": token},
        follow_redirects=False,
    )
    assert resp_422.status_code == 422
    assert "ID_CHANGED" in resp_422.text
    assert "wrong-id" in resp_422.text
    with open_store(db_path) as st:
        assert st.get_markdown("herb-tart") == original_md

    # Valid edit -> 303 and saved.
    good_md = original_md.replace("# Herb Tart", "# Savory Herb Tart")
    resp_ok = client.post(
        "/recipes/herb-tart/edit",
        data={"markdown": good_md, "csrf_token": token},
        follow_redirects=False,
    )
    assert resp_ok.status_code == 303
    assert resp_ok.headers["location"] == "/recipes/herb-tart"
    with open_store(db_path) as st:
        assert st.get("herb-tart").title == "Savory Herb Tart"  # type: ignore[union-attr]


def test_bulk_post_redirect_htmx_and_bad_input(tmp_path: Path) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)
    token = app.state.csrf_token

    # Bad input -> 400, nothing changed.
    bad = client.post(
        "/bulk",
        data={
            "ids": ["herb-tart"],
            "field": "status",
            "value": "NotAStatus",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert bad.status_code == 400

    # Plain form POST -> 303 to local path starting with "/".
    ok = client.post(
        "/bulk",
        data={
            "ids": ["herb-tart", "spiced-oats"],
            "field": "tag",
            "value": "weekend",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert ok.status_code == 303
    assert ok.headers["location"].startswith("/")

    # HTMX POST using X-CSRF-Token header -> 200 with table fragment.
    htmx = client.post(
        "/bulk",
        data={"ids": ["spiced-oats"], "field": "category", "value": "Brunch"},
        headers={"HX-Request": "true", "X-CSRF-Token": token},
        follow_redirects=False,
    )
    assert htmx.status_code == 200
    assert "<html" not in htmx.text.lower()
    assert "Brunch" in htmx.text
    assert "weekend" in htmx.text


def test_csrf_origin_and_host_allowlist_protections(tmp_path: Path) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path, allowed_hosts=["127.0.0.1", "localhost"])
    client = TestClient(app, base_url="http://127.0.0.1:8000")
    token = app.state.csrf_token

    # Allowed host succeeds.
    assert client.get("/").status_code == 200

    # Disallowed host rejected with 400 and mentions --allow-host.
    bad_host = client.get("/", headers={"Host": "rebind.example:8000"})
    assert bad_host.status_code == 400
    assert "--allow-host" in bad_host.text

    # Missing or wrong CSRF token -> 403 before anything else (even unknown route/bad body).
    assert (
        client.post("/recipes/herb-tart/reviewed", follow_redirects=False).status_code
        == 403
    )
    assert (
        client.post(
            "/recipes/herb-tart/reviewed",
            data={"csrf_token": "wrong"},
            follow_redirects=False,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/bulk",
            data={"field": "bogus", "value": ""},
            follow_redirects=False,
        ).status_code
        == 403
    )

    # Sec-Fetch-Site: cross-site -> 403 even with valid token.
    assert (
        client.post(
            "/recipes/herb-tart/reviewed",
            data={"csrf_token": token},
            headers={"Sec-Fetch-Site": "cross-site"},
            follow_redirects=False,
        ).status_code
        == 403
    )

    # Bad Origin or Origin: null -> 403 even with valid token.
    for bad_origin in ("null", "http://evil.example:8000", "http://127.0.0.1:9999"):
        assert (
            client.post(
                "/recipes/herb-tart/reviewed",
                data={"csrf_token": token},
                headers={"Origin": bad_origin},
                follow_redirects=False,
            ).status_code
            == 403
        )

    # Bad Referer (when Origin absent) -> 403.
    assert (
        client.post(
            "/recipes/herb-tart/reviewed",
            data={"csrf_token": token},
            headers={"Referer": "http://evil.example/attack"},
            follow_redirects=False,
        ).status_code
        == 403
    )

    # Matching Origin -> 303.
    assert (
        client.post(
            "/recipes/herb-tart/reviewed",
            data={"csrf_token": token},
            headers={"Origin": "http://127.0.0.1:8000"},
            follow_redirects=False,
        ).status_code
        == 303
    )


def test_cli_serve_hosts_and_banner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import uvicorn

    calls: list[dict[str, Any]] = []

    def fake_run(app: Any, *, host: str, port: int) -> None:
        calls.append({"app": app, "host": host, "port": port})

    monkeypatch.setattr(uvicorn, "run", fake_run)
    monkeypatch.setattr(socket, "gethostname", lambda: "KitchenBox.lan")

    db_path = tmp_path / "recipes.db"

    # Loopback bind.
    rc1 = cli_main(["serve", "--db", str(db_path), "--port", "8123"])
    assert rc1 == 0
    out1 = capsys.readouterr().out
    assert "http://127.0.0.1:8123/" in out1
    assert calls[-1]["host"] == "127.0.0.1"
    assert calls[-1]["port"] == 8123

    # Non-loopback bind with --allow-host.
    rc2 = cli_main(
        [
            "serve",
            "--db",
            str(db_path),
            "--host",
            "0.0.0.0",
            "--port",
            "8234",
            "--allow-host",
            "MyBox.ts.net",
        ]
    )
    assert rc2 == 0
    out2 = capsys.readouterr().out
    assert "http://KitchenBox.lan:8234/" in out2
    assert "http://KitchenBox.local:8234/" in out2
    assert "no login" in out2.lower()
    assert "--allow-host" in out2

    # Check allowed hosts on the created app via TestClient.
    lan_client = TestClient(calls[-1]["app"])
    assert lan_client.get("/", headers={"Host": "kitchenbox.lan:8234"}).status_code == 200
    assert lan_client.get("/", headers={"Host": "kitchenbox.local:8234"}).status_code == 200
    assert lan_client.get("/", headers={"Host": "mybox.ts.net:8234"}).status_code == 200
    assert lan_client.get("/", headers={"Host": "0.0.0.0:8234"}).status_code == 400
    assert lan_client.get("/", headers={"Host": "attacker.example:8234"}).status_code == 400


def _seed_stage3_db(tmp_path: Path) -> Path:
    folder = tmp_path / "stage3_recipes"
    folder.mkdir()

    r1 = Recipe(
        title="Maple Oat Bars",
        recipe_id="maple-oat-bars",
        info={
            "Recipe ID": "maple-oat-bars",
            "Source type": "Family",
            "Family": "Kowalczyk",
            "Shared by": "Tessa Vance",
            "Servings": "16",
            "Prep time": "15 minutes",
            "Cook time": "30 minutes",
            "Total time": "45 minutes",
            "Category": "Dessert",
            "Status": "Regular rotation",
            "Tags": "bars, autumn",
            "Cookbooks": "Holiday Bakes",
            "Captured": "2026-10-02",
            "Import review": "Needs review",
        },
        story="Baked for a windy October afternoon.",
        picture="images/maple-bars.jpg",
        ingredients=[
            Ingredient("2", "cups", "rolled oats", None),
            Ingredient("100", "g", "brown sugar", "packed"),
            Ingredient("a pinch", None, "sea salt", None),
            Ingredient(None, None, "butter for greasing", None),
        ],
        ingredient_groups={0: "Oat Base", 2: "Seasoning"},
        instructions=[
            "Heat oven to 350 F.",
            "Press oat mixture into an 8-inch pan and bake 30 minutes.",
        ],
        instruction_groups={0: "Bake"},
        notes="Cool completely before slicing.",
        source_note="From the autumn binder.",
    )
    r2 = Recipe(
        title="Range Soup",
        recipe_id="range-soup",
        info={"Recipe ID": "range-soup", "Servings": "4-6"},
        ingredients=[Ingredient("1", "quart", "broth", None)],
        instructions=["Simmer 20 minutes."],
    )
    for rec in (r1, r2):
        (folder / f"{rec.recipe_id}.md").write_text(
            render_markdown(rec), encoding="utf-8"
        )

    db_path = tmp_path / "stage3.db"
    with open_store(db_path) as st:
        load_folder(st, folder)
    return db_path


def test_recipe_scaling_web_and_original_unchanged(tmp_path: Path) -> None:
    db_path = _seed_stage3_db(tmp_path)
    with open_store(db_path) as st:
        original_md = st.get_markdown("maple-oat-bars")

    app = create_app(db_path)
    client = TestClient(app)

    # Unscaled page has scale form, 6 print links, AI prompts link, no scale banner, no variants section.
    resp = client.get("/recipes/maple-oat-bars")
    assert resp.status_code == 200
    html = resp.text
    assert 'id="scale-banner"' not in html
    assert 'id="variants"' not in html
    assert 'name="scale"' in html
    assert 'name="servings"' in html
    assert 'href="/recipes/maple-oat-bars/prompt"' in html
    assert "/recipes/maple-oat-bars/print?size=card&amp;style=plain" in html
    assert "/recipes/maple-oat-bars/print?size=full&amp;style=cute" in html

    # Scale by servings (16 -> 32 => x2), servings wins over scale.
    scaled = client.get("/recipes/maple-oat-bars?scale=1/2&servings=32")
    assert scaled.status_code == 200
    shtml = scaled.text
    assert 'id="scale-banner"' in shtml
    assert "×2" in shtml
    assert "16" in shtml and "32" in shtml
    assert "original unchanged" in shtml.lower()
    assert "not scaled" in shtml.lower()
    assert 'data-name="rolled oats" data-amount="4" data-scale="scaled"' in shtml
    assert 'data-name="sea salt" data-amount="a pinch" data-scale="unscalable"' in shtml
    assert 'data-name="butter for greasing" data-amount="" data-scale="empty"' in shtml
    assert "<h3>Oat Base</h3>" in shtml
    assert "<h3>Seasoning</h3>" in shtml
    # Print links carry the scale/servings query parameters.
    assert "servings=32" in shtml

    # Scale by 1/3 marks approximate row with data-approx="1" and ≈ prefix.
    third = client.get("/recipes/maple-oat-bars?scale=1/3")
    assert third.status_code == 200
    assert 'data-name="brown sugar" data-amount="33" data-scale="scaled" data-approx="1"' in third.text
    assert "≈ 33" in third.text

    # Factor == 1 returns normal unscaled page.
    one = client.get("/recipes/maple-oat-bars?scale=1")
    assert one.status_code == 200
    assert 'id="scale-banner"' not in one.text

    # Bad scale / non-numeric servings -> 400.
    assert client.get("/recipes/maple-oat-bars?scale=bogus").status_code == 400
    assert client.get("/recipes/maple-oat-bars?scale=0").status_code == 400
    assert client.get("/recipes/maple-oat-bars?scale=101").status_code == 400
    bad_srv = client.get("/recipes/range-soup?servings=8")
    assert bad_srv.status_code == 400
    assert "factor" in bad_srv.text.lower()

    # Original stored markdown is untouched and edited_in_app stays False.
    with open_store(db_path) as st:
        assert st.get_markdown("maple-oat-bars") == original_md
        row = {r.recipe_id: r for r in st.list_recipes()}["maple-oat-bars"]
        assert row.edited_in_app is False


def test_print_views_sizes_styles_scaling_and_constraints(tmp_path: Path) -> None:
    db_path = _seed_stage3_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)

    assert client.get("/recipes/missing/print").status_code == 404
    assert client.get("/recipes/maple-oat-bars/print?size=poster").status_code == 400
    bad_style_resp = client.get("/recipes/maple-oat-bars/print?style=neon")
    assert bad_style_resp.status_code == 200
    assert "style-plain" in bad_style_resp.text
    assert client.get("/recipes/maple-oat-bars/print?scale=bad").status_code == 400

    size_specs = {
        "card": ("6in 4in", ("5.5in 8.5in", "8.5in 11in")),
        "half": ("5.5in 8.5in", ("6in 4in", "8.5in 11in")),
        "full": ("8.5in 11in", ("6in 4in", "5.5in 8.5in")),
    }

    for size, (expected_size, forbidden_sizes) in size_specs.items():
        for style in ("plain", "cute"):
            resp = client.get(
                f"/recipes/maple-oat-bars/print?size={size}&style={style}&scale=1/3"
            )
            assert resp.status_code == 200
            html = resp.text
            assert f'class="print-page size-{size} style-{style}"' in html
            assert f"size: {expected_size}" in html
            for other in forbidden_sizes:
                assert other not in html
            # Standalone: no external links, no htmx, no @import, no overflow: hidden
            assert "htmx" not in html
            assert "<link" not in html.lower()
            assert "@import" not in html.lower()
            assert "overflow: hidden" not in html.lower()
            assert "transform: scale" not in html.lower()
            assert "break-inside: avoid" in html
            assert "break-after: avoid" in html
            assert "counter(page)" in html
            assert 'class="no-print"' in html
            assert "window.print()" in html
            # Scaled attributes & marker
            assert "×⅓" in html
            assert 'data-name="brown sugar" data-amount="33" data-scale="scaled" data-approx="1"' in html
            assert "<h3>Oat Base</h3>" in html
            assert "<h3>Bake</h3>" in html
            # Story and source note only on full
            if size == "full":
                assert "windy October afternoon" in html
                assert "autumn binder" in html
            else:
                assert "windy October afternoon" not in html
                assert "autumn binder" not in html
            # Forbidden metadata never printed
            for hidden in (
                "images/maple-bars.jpg",
                "Regular rotation",
                "bars, autumn",
                "Holiday Bakes",
                "2026-10-02",
                "Needs review",
            ):
                assert hidden not in html


def test_prompt_page_and_variant_save_flow(tmp_path: Path) -> None:
    db_path = _seed_stage3_db(tmp_path)
    with open_store(db_path) as st:
        original_md = st.get_markdown("maple-oat-bars")

    app = create_app(db_path)
    client = TestClient(app)
    token = app.state.csrf_token

    assert client.get("/recipes/nope/prompt").status_code == 404
    assert client.get("/recipes/maple-oat-bars/prompt?kind=bogus").status_code == 400
    assert client.get("/recipes/maple-oat-bars/prompt?kind=convert&method=bogus").status_code == 400
    assert client.get("/recipes/maple-oat-bars/prompt?kind=convert&method=sous-vide&thickness=9").status_code == 400
    assert client.get("/recipes/maple-oat-bars/prompt?kind=altitude&elevation=20000").status_code == 400

    # No kind: form with all named inputs, no prompt textarea.
    blank = client.get("/recipes/maple-oat-bars/prompt")
    assert blank.status_code == 200
    for field in ("kind", "method", "recommend", "thickness", "scale", "servings", "elevation"):
        assert f'name="{field}"' in blank.text
    assert 'id="prompt-text"' not in blank.text

    # Sous vide without thickness -> 200 with message mentioning thickness, no textarea.
    sv_missing = client.get("/recipes/maple-oat-bars/prompt?kind=convert&method=sous-vide")
    assert sv_missing.status_code == 200
    assert "thickness" in sv_missing.text.lower()
    assert 'id="prompt-text"' not in sv_missing.text

    # Smart scale with factor 1 -> 200 missing message, no textarea.
    ss_one = client.get("/recipes/maple-oat-bars/prompt?kind=smart-scale&scale=1")
    assert ss_one.status_code == 200
    assert 'id="prompt-text"' not in ss_one.text

    # Complete Instant Pot prompt -> textarea with prompt, redaction count, paste-back form.
    ip_resp = client.get(
        "/recipes/maple-oat-bars/prompt?kind=convert&method=instant-pot&recommend=1"
    )
    assert ip_resp.status_code == 200
    assert 'id="prompt-text"' in ip_resp.text
    assert "Instant Pot" in ip_resp.text
    assert "Recommendation" in ip_resp.text
    assert "Maple Oat Bars — Instant Pot" in ip_resp.text
    assert 'action="/recipes/maple-oat-bars/variants"' in ip_resp.text
    assert "navigator.clipboard" in ip_resp.text
    assert 'execCommand("copy")' in ip_resp.text

    # POST without CSRF -> 403, nothing saved.
    assert (
        client.post(
            "/recipes/maple-oat-bars/variants",
            data={"kind": "convert", "method": "instant-pot", "markdown": "x"},
            follow_redirects=False,
        ).status_code
        == 403
    )

    # POST missing required fields -> 400.
    assert (
        client.post(
            "/recipes/maple-oat-bars/variants",
            data={"csrf_token": token, "kind": "convert", "markdown": "x"},
            follow_redirects=False,
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/recipes/maple-oat-bars/variants",
            data={"csrf_token": token, "kind": "smart-scale", "scale": "1", "markdown": "x"},
            follow_redirects=False,
        ).status_code
        == 400
    )

    # POST invalid markdown -> 422, shows problem code, keeps pasted text escaped.
    bad_paste = "Not valid </textarea><script>alert(1)</script>"
    resp_422 = client.post(
        "/recipes/maple-oat-bars/variants",
        data={
            "csrf_token": token,
            "kind": "convert",
            "method": "instant-pot",
            "title": "",
            "markdown": bad_paste,
        },
        follow_redirects=False,
    )
    assert resp_422.status_code == 422
    assert "MISSING_TITLE" in resp_422.text
    assert "&lt;/textarea&gt;&lt;script&gt;alert(1)&lt;/script&gt;" in resp_422.text
    assert "<script>alert(1)</script>" not in resp_422.text

    # POST valid fenced AI result -> 303 to new variant id.
    ai_reply = """\
Recommendation: Baking gives crispier edges, but Instant Pot works for steamed bars.

```markdown
# Maple Oat Bars

## Recipe Info

| Field | Value |
|---|---|
| Recipe ID | variant |
| Servings | 16 |
| Cook time | 18 minutes |

## Ingredient List

| Amount | Unit | Ingredient | Preparation |
|---:|---|---|---|
| 2 | cups | rolled oats |  |
| 120 | g | brown sugar | packed |
| a pinch |  | sea salt |  |
| 1 | cup | water | for pressure pot |

## Instructions

1. Add water to the Instant Pot and pressure cook the covered pan for 18 minutes.

## Notes

Changes from the original: increased brown sugar and added water for steam.
```
"""
    resp_ok = client.post(
        "/recipes/maple-oat-bars/variants",
        data={
            "csrf_token": token,
            "kind": "convert",
            "method": "instant-pot",
            "title": "",
            "markdown": ai_reply,
        },
        follow_redirects=False,
    )
    assert resp_ok.status_code == 303
    assert resp_ok.headers["location"] == "/recipes/maple-oat-bars-instant-pot"

    # Second Instant Pot variant gets -2 suffix.
    resp_ok2 = client.post(
        "/recipes/maple-oat-bars/variants",
        data={
            "csrf_token": token,
            "kind": "convert",
            "method": "instant-pot",
            "title": "Second Try",
            "markdown": ai_reply,
        },
        follow_redirects=False,
    )
    assert resp_ok2.status_code == 303
    assert resp_ok2.headers["location"] == "/recipes/maple-oat-bars-instant-pot-2"

    # Variant page shows "Variant of" link and ingredient changes (#changes).
    vpage = client.get("/recipes/maple-oat-bars-instant-pot")
    assert vpage.status_code == 200
    assert 'href="/recipes/maple-oat-bars"' in vpage.text
    assert 'id="changes"' in vpage.text
    assert "brown sugar" in vpage.text and "100 g" in vpage.text and "120 g" in vpage.text
    assert "water" in vpage.text
    assert "butter for greasing" in vpage.text

    # Original page now lists both variants in #variants, and its Markdown is byte-identical.
    opage = client.get("/recipes/maple-oat-bars")
    assert opage.status_code == 200
    assert 'id="variants"' in opage.text
    assert 'href="/recipes/maple-oat-bars-instant-pot"' in opage.text
    assert 'href="/recipes/maple-oat-bars-instant-pot-2"' in opage.text

    with open_store(db_path) as st:
        assert st.get_markdown("maple-oat-bars") == original_md
        row = {r.recipe_id: r for r in st.list_recipes()}["maple-oat-bars"]
        assert row.edited_in_app is False


def test_variant_no_changes_missing_original_and_xss_in_print(tmp_path: Path) -> None:
    db_path = _seed_stage3_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)
    token = app.state.csrf_token

    # Variant with identical ingredients -> "No ingredient changes".
    same_ing_reply = """\
```markdown
# Maple Oat Bars

## Recipe Info

| Field | Value |
|---|---|
| Recipe ID | variant |
| Servings | 16 |

## Ingredient List

| Amount | Unit | Ingredient | Preparation |
|---:|---|---|---|
| 2 | cups | rolled oats |  |
| 100 | g | brown sugar | packed |
| a pinch |  | sea salt |  |
|  |  | butter for greasing |  |

## Instructions

1. Bake at 365 F for 25 minutes at 5,280 feet.

## Notes

Changes from the original: raised oven temperature for altitude.
```
"""
    resp = client.post(
        "/recipes/maple-oat-bars/variants",
        data={
            "csrf_token": token,
            "kind": "altitude",
            "elevation": "5,280 ft",
            "title": "",
            "markdown": same_ing_reply,
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/recipes/maple-oat-bars-altitude"

    vpage = client.get("/recipes/maple-oat-bars-altitude")
    assert vpage.status_code == 200
    assert 'id="changes"' in vpage.text
    assert "No ingredient changes" in vpage.text

    # Smart-scale variant via servings.
    ss_resp = client.post(
        "/recipes/maple-oat-bars/variants",
        data={
            "csrf_token": token,
            "kind": "smart-scale",
            "servings": "32",
            "title": "",
            "markdown": same_ing_reply,
        },
        follow_redirects=False,
    )
    assert ss_resp.status_code == 303
    assert ss_resp.headers["location"] == "/recipes/maple-oat-bars-scaled"

    # Orphan variant (original missing) shows plain text "Variant of" without link.
    orphan = Recipe(
        title="Orphan <script>alert(2)</script> Soup",
        recipe_id="orphan-soup",
        info={
            "Recipe ID": "orphan-soup",
            "Variant of": "deleted-original",
            "Variant": "Smoker",
        },
        ingredients=[Ingredient("1", "cup", "broth", None)],
        instructions=["Simmer gently."],
    )
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(orphan)) == []

    orphan_page = client.get("/recipes/orphan-soup")
    assert orphan_page.status_code == 200
    assert "Variant of" in orphan_page.text
    assert "deleted-original" in orphan_page.text
    assert 'href="/recipes/deleted-original"' not in orphan_page.text
    assert "<script>alert(2)</script>" not in orphan_page.text

    # Print page escapes recipe text and never puts recipe text inside <style> or style="".
    print_resp = client.get("/recipes/orphan-soup/print?size=card&style=cute")
    assert print_resp.status_code == 200
    assert "<script>alert(2)</script>" not in print_resp.text
    assert "&lt;script&gt;alert(2)&lt;/script&gt;" in print_resp.text
    style_block = print_resp.text.split("<style>", 1)[1].split("</style>", 1)[0]
    assert "Orphan" not in style_block
    assert "alert(2)" not in style_block
    assert 'style="' not in print_resp.text


def test_cookbooks_web_filter_column_and_bulk(tmp_path: Path) -> None:
    db_path = _seed_db(tmp_path)
    with open_store(db_path) as st:
        st.update_info("herb-tart", {"Cookbooks": "Autumn Feast, Family Favorites"})

    app = create_app(db_path)
    client = TestClient(app)
    token = app.state.csrf_token

    resp = client.get("/")
    assert resp.status_code == 200
    assert '<select name="cookbook">' in resp.text
    assert "<th>Cookbooks</th>" in resp.text
    assert "Autumn Feast, Family Favorites" in resp.text
    assert '<option value="cookbook">Cookbook</option>' in resp.text

    # Filter by cookbook (case-insensitive)
    filtered = client.get("/?cookbook=autumn+feast", headers={"HX-Request": "true"})
    assert filtered.status_code == 200
    assert "Herb Tart" in filtered.text
    assert "spiced-oats" not in filtered.text
    assert 'name="_f_cookbook" value="autumn feast"' in filtered.text

    # Empty state uses colspan="11"
    empty = client.get("/?cookbook=Nonexistent")
    assert empty.status_code == 200
    assert 'colspan="11"' in empty.text

    # Bulk apply cookbook
    bulk_resp = client.post(
        "/bulk",
        data={
            "csrf_token": token,
            "ids": ["spiced-oats"],
            "field": "cookbook",
            "value": "Morning Quick",
            "_f_cookbook": "Morning Quick",
        },
        headers={"HX-Request": "true"},
    )
    assert bulk_resp.status_code == 200
    assert "spiced-oats" in bulk_resp.text
    assert "Morning Quick" in bulk_resp.text


def test_recipe_details_form_and_source_type_cleanup(tmp_path: Path) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)
    token = app.state.csrf_token

    page = client.get("/recipes/herb-tart")
    assert page.status_code == 200
    assert 'action="/recipes/herb-tart/details"' in page.text
    assert '<select name="status">' in page.text
    assert 'name="cookbooks"' in page.text
    assert 'name="source_type"' in page.text

    # Set Family source type + family fields
    r1 = client.post(
        "/recipes/herb-tart/details",
        data={
            "csrf_token": token,
            "status": "Occasional",
            "category": "Supper",
            "tags": "savory, Savory, fall",
            "cookbooks": "Holiday, holiday, Winter",
            "source_type": "Family",
            "family": "Ostrander",
            "shared_by": "Tessa Vance",
            "book": "Should Be Stripped",
        },
        follow_redirects=False,
    )
    assert r1.status_code == 303
    assert r1.headers["location"] == "/recipes/herb-tart?menu=details"

    with open_store(db_path) as st:
        rec = st.get("herb-tart")
        assert rec is not None
        assert rec.info["Status"] == "Occasional"
        assert rec.info["Category"] == "Supper"
        assert rec.info["Tags"] == "savory, fall"
        assert rec.info["Cookbooks"] == "Holiday, Winter"
        assert rec.info["Source type"] == "Family"
        assert rec.info["Family"] == "Ostrander"
        assert rec.info["Shared by"] == "Tessa Vance"
        assert "Book" not in rec.info
        assert "Source" not in rec.info

    # Absent fields stay unchanged
    r2 = client.post(
        "/recipes/herb-tart/details",
        data={"csrf_token": token, "category": "Dinner"},
        follow_redirects=False,
    )
    assert r2.status_code == 303
    with open_store(db_path) as st:
        rec = st.get("herb-tart")
        assert rec is not None
        assert rec.info["Category"] == "Dinner"
        assert rec.info["Family"] == "Ostrander"
        assert rec.info["Cookbooks"] == "Holiday, Winter"

    # Switching source_type to Video clears Family & Shared by even if submitted
    r3 = client.post(
        "/recipes/herb-tart/details",
        data={
            "csrf_token": token,
            "source_type": "Video",
            "creator": "Chef Marco",
            "source": "https://example.com/clip",
            "video_timestamp": "01:00-02:30",
            "family": "Should Not Stay",
        },
        follow_redirects=False,
    )
    assert r3.status_code == 303
    with open_store(db_path) as st:
        rec = st.get("herb-tart")
        assert rec is not None
        assert rec.info["Source type"] == "Video"
        assert rec.info["Creator"] == "Chef Marco"
        assert rec.info["Video timestamp"] == "01:00-02:30"
        assert "Family" not in rec.info
        assert "Shared by" not in rec.info

    # Empty source_type keeps submitted follow-ups
    r4 = client.post(
        "/recipes/herb-tart/details",
        data={"csrf_token": token, "source_type": "", "book": "Loose Card"},
        follow_redirects=False,
    )
    assert r4.status_code == 303
    with open_store(db_path) as st:
        rec = st.get("herb-tart")
        assert rec is not None
        assert "Source type" not in rec.info
        assert rec.info["Book"] == "Loose Card"

    # Invalid value -> 400 plain text, nothing written; unknown id -> 404
    bad = client.post(
        "/recipes/herb-tart/details",
        data={"csrf_token": token, "status": "Nope"},
    )
    assert bad.status_code == 400
    assert client.post(
        "/recipes/no-such-recipe/details",
        data={"csrf_token": token, "category": "Dinner"},
    ).status_code == 404


def test_manifest_and_home_screen_icons(tmp_path: Path) -> None:
    import struct

    db_path = _seed_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)

    home = client.get("/")
    assert home.status_code == 200
    assert '<link rel="manifest" href="/manifest.webmanifest">' in home.text
    assert '<link rel="apple-touch-icon" href="/static/apple-touch-icon.png">' in home.text
    assert '<link rel="icon" type="image/png" href="/static/icon-192.png">' in home.text
    assert '<meta name="theme-color" content="#1d5d8f">' in home.text
    assert "serviceWorker" not in home.text

    mf = client.get("/manifest.webmanifest")
    assert mf.status_code == 200
    assert "application/manifest+json" in mf.headers["content-type"]
    data = mf.json()
    assert data["name"] == "Recipeinator"
    assert data["short_name"] == "Recipes"
    assert data["start_url"] == "/"
    assert data["scope"] == "/"
    assert data["display"] == "standalone"
    assert data["theme_color"] == "#1d5d8f"
    icon_srcs = {i["src"]: i["sizes"] for i in data["icons"]}
    assert icon_srcs["/static/icon-192.png"] == "192x192"
    assert icon_srcs["/static/icon-512.png"] == "512x512"

    for path, expected_dim in (
        ("/static/icon-192.png", (192, 192)),
        ("/static/icon-512.png", (512, 512)),
        ("/static/apple-touch-icon.png", (180, 180)),
    ):
        resp = client.get(path)
        assert resp.status_code == 200
        assert resp.content[:8] == b"\x89PNG\r\n\x1a\n"
        w, h = struct.unpack(">II", resp.content[16:24])
        assert (w, h) == expected_dim


def test_body_size_cap_and_middleware_check_order(tmp_path: Path) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path, allowed_hosts=["testserver"], max_upload_bytes=128)
    client = TestClient(app)
    token = app.state.csrf_token

    big_payload = "x=" + ("a" * 300)

    # Size cap beats CSRF (returns 413 even without CSRF token)
    r_size = client.post(
        "/bulk",
        content=big_payload.encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert r_size.status_code == 413

    # Size cap applies even with valid X-CSRF-Token header
    r_hdr = client.post(
        "/bulk",
        content=big_payload.encode(),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-CSRF-Token": token,
        },
    )
    assert r_hdr.status_code == 413

    # Origin check beats size cap (returns 403)
    r_origin = client.post(
        "/bulk",
        content=big_payload.encode(),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": "http://evil.example",
        },
    )
    assert r_origin.status_code == 403

    # Host check beats Origin (returns 400)
    r_host = client.post(
        "/bulk",
        content=big_payload.encode(),
        headers={
            "Host": "evil.example",
            "Origin": "http://evil.example",
        },
    )
    assert r_host.status_code == 400


def test_web_export_and_import_flow(tmp_path: Path) -> None:
    import io
    import re
    import zipfile

    db_path = _seed_db(tmp_path)
    with open_store(db_path) as st:
        st.update_info("herb-tart", {"Cookbooks": "Autumn Table", "Source type": "Family", "Family": "Ostrander"})

    app = create_app(db_path)
    client = TestClient(app)
    token = app.state.csrf_token

    # Index has export form outside HTMX bulk form and link to /import
    idx = client.get("/")
    assert 'id="export-form"' in idx.text
    assert 'action="/export"' in idx.text
    assert 'href="/import"' in idx.text

    # Empty export -> 400
    assert client.post("/export", data={"csrf_token": token}).status_code == 400

    # Export by cookbook (ignores ids, case-insensitive, never puts cookbook name in header)
    exp_cb = client.post(
        "/export",
        data={
            "csrf_token": token,
            "cookbook": "autumn table",
            "ids": ["spiced-oats"],
        },
    )
    assert exp_cb.status_code == 200
    assert exp_cb.headers["content-type"] == "application/zip"
    cd = exp_cb.headers["content-disposition"]
    assert re.match(
        r'^attachment; filename="recipeinator-export-\d{4}-\d{2}-\d{2}\.zip"$', cd
    )
    assert "autumn" not in cd.lower()
    with zipfile.ZipFile(io.BytesIO(exp_cb.content), "r") as zf:
        assert "recipes/herb-tart.json" in zf.namelist()
        assert "recipes/spiced-oats.json" not in zf.namelist()

    # Public export strips private names
    exp_pub = client.post(
        "/export",
        data={"csrf_token": token, "ids": ["herb-tart"], "public": "1"},
    )
    assert exp_pub.status_code == 200
    assert "recipeinator-public-" in exp_pub.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(exp_pub.content), "r") as zf:
        for name in zf.namelist():
            text = zf.read(name).decode("utf-8")
            assert "ostrander" not in text.casefold()
            assert "tessa" not in text.casefold()

    # GET /import
    imp_get = client.get("/import")
    assert imp_get.status_code == 200
    assert 'enctype="multipart/form-data"' in imp_get.text

    # POST /import missing file -> 400; hostile zip -> 400 & nothing stored
    assert client.post("/import", data={"csrf_token": token}).status_code == 400
    bad_up = client.post(
        "/import",
        data={"csrf_token": token},
        files={"file": ("evil.zip", b"not a zip", "application/zip")},
    )
    assert bad_up.status_code == 400
    assert len(app.state.pending_imports) == 0

    # Upload zip into a fresh store with one conflict and one new recipe
    target_db = tmp_path / "target.db"
    target_app = create_app(target_db)
    target_client = TestClient(target_app)
    t_token = target_app.state.csrf_token

    # Seed target with herb-tart so importing both produces 1 conflict + 1 new
    with open_store(target_db) as st:
        with open_store(db_path) as src_st:
            assert st.add_markdown(src_st.get_markdown("herb-tart")) == []

    exp_all = client.post(
        "/export",
        data={"csrf_token": token, "ids": ["herb-tart", "spiced-oats"]},
    )
    assert exp_all.status_code == 200

    preview = target_client.post(
        "/import",
        data={"csrf_token": t_token},
        files={"file": ("share.zip", exp_all.content, "application/zip")},
    )
    assert preview.status_code == 200
    assert 'action="/import/confirm"' in preview.text
    assert 'name="choice-herb-tart"' in preview.text
    assert "<script>alert(1)</script>" not in preview.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in preview.text

    # Pending cap of 8 drops oldest
    first_tok = next(iter(target_app.state.pending_imports))
    for _ in range(9):
        r = target_client.post(
            "/import",
            data={"csrf_token": t_token},
            files={"file": ("share.zip", exp_all.content, "application/zip")},
        )
        assert r.status_code == 200
    assert len(target_app.state.pending_imports) == 8
    assert first_tok not in target_app.state.pending_imports

    # Bad choice -> 400, nothing written
    bad_tok = next(iter(target_app.state.pending_imports))
    bad_conf = target_client.post(
        "/import/confirm",
        data={
            "csrf_token": t_token,
            "token": bad_tok,
            "choice-herb-tart": "obliterate",
        },
    )
    assert bad_conf.status_code == 400
    with open_store(target_db) as st:
        assert st.get("spiced-oats") is None

    # Reused/unknown token -> 400 asking to upload again
    reuse = target_client.post(
        "/import/confirm",
        data={"csrf_token": t_token, "token": bad_tok},
    )
    assert reuse.status_code == 400
    assert "upload the zip again" in reuse.text.lower()

    # Valid confirm
    good_tok = next(iter(target_app.state.pending_imports))
    confirmed = target_client.post(
        "/import/confirm",
        data={
            "csrf_token": t_token,
            "token": good_tok,
            "choice-herb-tart": "keep",
        },
    )
    assert confirmed.status_code == 200
    assert "Added: 1" in confirmed.text
    assert "Replaced: 0" in confirmed.text
    assert "Kept both: 1" in confirmed.text
    assert "Skipped: 0" in confirmed.text
    assert "Failed: 0" in confirmed.text
    assert 'href="/recipes/spiced-oats"' in confirmed.text

    # Confirming same token a second time -> 400
    second = target_client.post(
        "/import/confirm",
        data={"csrf_token": t_token, "token": good_tok},
    )
    assert second.status_code == 400


def test_import_tidy_copy_paste_preview_requires_explicit_confirm(
    tmp_path: Path,
) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)
    csrf = app.state.csrf_token

    prompt_response = client.post(
        "/import/tidy/prompt",
        data={"csrf_token": csrf, "source_text": _TIDY_SOURCE},
    )
    assert prompt_response.status_code == 200
    prompt_match = re.search(
        r'<textarea id="tidy-prompt"[^>]*>(.*?)</textarea>',
        prompt_response.text,
        re.DOTALL,
    )
    assert prompt_match is not None
    prompt_html = prompt_match.group(1)
    assert "Tessa Vance" not in prompt_html
    assert "[name]" in prompt_html
    assert "Do not add, remove, substitute, or change any ingredient" in prompt_html
    assert "&lt;script&gt;" in prompt_response.text
    assert "<script>Moonberry Fold</script>" not in prompt_response.text
    source_token_match = re.search(
        r'name="source_token" value="([^"]+)"', prompt_response.text
    )
    assert source_token_match is not None
    source_token = source_token_match.group(1)

    assert (
        client.post(
            "/import/tidy/preview",
            data={"source_text": _TIDY_SOURCE, "markdown": _TIDY_MARKDOWN},
        ).status_code
        == 403
    )

    preview = client.post(
        "/import/tidy/preview",
        data={
            "csrf_token": csrf,
                "source_token": source_token,
            "markdown": _TIDY_MARKDOWN,
        },
    )
    assert preview.status_code == 200
    assert "Preview AI-tidied import" in preview.text
    assert "Differences from source text" in preview.text
    assert 'action="/import/tidy/confirm"' in preview.text
    assert "&lt;script&gt;Moonberry Fold&lt;/script&gt;" in preview.text
    assert "<script>Moonberry Fold</script>" not in preview.text
    token_match = re.search(r'name="token" value="([^"]+)"', preview.text)
    assert token_match is not None
    pending_token = token_match.group(1)

    with open_store(db_path) as st:
        assert st.get("moonberry-fold") is None

    assert (
        client.post(
            "/import/tidy/confirm",
            data={"token": pending_token},
            follow_redirects=False,
        ).status_code
        == 403
    )
    with open_store(db_path) as st:
        assert st.get("moonberry-fold") is None

    confirmed = client.post(
        "/import/tidy/confirm",
        data={"csrf_token": csrf, "token": pending_token},
        follow_redirects=False,
    )
    assert confirmed.status_code == 303
    assert confirmed.headers["location"] == "/recipes/moonberry-fold"
    with open_store(db_path) as st:
        saved = st.get("moonberry-fold")
        assert saved is not None
        assert saved.title == "<script>Moonberry Fold</script>"


@pytest.mark.parametrize(
    ("changed_markdown", "reason"),
    [
        (
            _TIDY_MARKDOWN.replace("| 2 | cups | moonberries |", "| 3 | cups | moonberries |"),
            "changed amount for moonberries",
        ),
        (
            _TIDY_MARKDOWN.replace("| 1 | teaspoon | cedar spice |  |\n", ""),
            "dropped 1 ingredient",
        ),
        (
            _TIDY_MARKDOWN.replace(
                "| 1 | teaspoon | cedar spice |  |",
                "| 1 | teaspoon | cedar spice |  |\n| 4 | leaves | silver mint |  |",
            ),
            "added ingredient silver mint",
        ),
    ],
)
def test_import_tidy_rejects_changed_dropped_or_added_ingredients(
    tmp_path: Path, changed_markdown: str, reason: str
) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)
    prompt_response = client.post(
        "/import/tidy/prompt",
        data={"csrf_token": app.state.csrf_token, "source_text": _TIDY_SOURCE},
    )
    source_token_match = re.search(
        r'name="source_token" value="([^"]+)"', prompt_response.text
    )
    assert source_token_match is not None

    response = client.post(
        "/import/tidy/preview",
        data={
            "csrf_token": app.state.csrf_token,
            "source_token": source_token_match.group(1),
            "markdown": changed_markdown,
        },
    )

    assert response.status_code == 422
    assert reason in response.text.lower()
    assert "Confirm and save" not in response.text
    with open_store(db_path) as st:
        assert st.get("moonberry-fold") is None


def test_import_tidy_preview_uses_server_held_prompt_source(tmp_path: Path) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)
    csrf = app.state.csrf_token
    prompt_response = client.post(
        "/import/tidy/prompt",
        data={"csrf_token": csrf, "source_text": _TIDY_SOURCE},
    )
    source_token_match = re.search(
        r'name="source_token" value="([^"]+)"', prompt_response.text
    )
    assert source_token_match is not None
    changed = _TIDY_MARKDOWN.replace(
        "| 2 | cups | moonberries |", "| 3 | cups | moonberries |"
    )

    response = client.post(
        "/import/tidy/preview",
        data={
            "csrf_token": csrf,
            "source_token": source_token_match.group(1),
            "source_text": _TIDY_SOURCE.replace("2 cups", "3 cups"),
            "markdown": changed,
        },
    )

    assert response.status_code == 422
    assert "changed amount for moonberries" in response.text.lower()


def test_variant_form_preserves_thickness_and_recommend_on_422(tmp_path: Path) -> None:
    db_path = _seed_db(tmp_path)
    app = create_app(db_path)
    client = TestClient(app)
    token = app.state.csrf_token

    # Prompt page includes hidden thickness and recommend inside variant form
    prompt_resp = client.get(
        "/recipes/herb-tart/prompt?kind=convert&method=sous-vide&thickness=1.5&recommend=1"
    )
    assert prompt_resp.status_code == 200
    assert 'type="hidden" name="thickness" value="1.5"' in prompt_resp.text
    assert 'type="hidden" name="recommend" value="1"' in prompt_resp.text

    # Failed variant save (422) preserves raw stripped thickness and recommend in both forms
    fail_resp = client.post(
        "/recipes/herb-tart/variants",
        data={
            "csrf_token": token,
            "kind": "convert",
            "method": "sous-vide",
            "thickness": "  1.75 in  ",
            "recommend": "1",
            "title": "Herb Tart — Sous vide",
            "markdown": "not valid recipe markdown",
        },
    )
    assert fail_resp.status_code == 422
    assert 'name="thickness" value="1.75 in"' in fail_resp.text
    assert 'type="hidden" name="thickness" value="1.75 in"' in fail_resp.text
    assert 'type="hidden" name="recommend" value="1"' in fail_resp.text
    assert 'name="recommend" value="1" checked' in fail_resp.text
