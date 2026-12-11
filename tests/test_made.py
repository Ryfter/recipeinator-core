"""Tests for Made-it tracking, Top 10 page, and Sheet 'Times made' column."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from fractions import Fraction
import json
from pathlib import Path
import re
import sqlite3
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit
import zipfile

from fastapi.testclient import TestClient
import pytest

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import (
    INFO_FIELDS,
    MADE_EARLIEST,
    MADE_MAX_ENTRIES,
    MADE_PERIODS,
    Ingredient,
    Recipe,
    format_made,
    parse_made,
    period_start,
)
from recipeinator.scale import scale_recipe
from recipeinator.share import apply_import, export_zip, read_zip
from recipeinator.sheet import (
    LEGACY_SHEET_COLUMNS,
    READ_ONLY_COLUMNS,
    SHEET_COLUMNS,
    HttpRequest,
    HttpResponse,
    SheetClient,
    SheetSettings,
    apply_pull,
    plan_pull,
    plan_push,
    push,
    recipe_to_row,
)
from recipeinator.store import MIGRATIONS, SCHEMA_VERSION, MadeStat, open_store
from recipeinator.validate import validate_markdown
from recipeinator.variants import build_variant
from recipeinator.web import create_app


def _make_recipe(
    recipe_id: str,
    title: str,
    *,
    info: dict[str, str] | None = None,
) -> Recipe:
    full_info = {"Recipe ID": recipe_id, "Status": "Untested"}
    if info:
        full_info.update(info)
    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info=full_info,
        ingredients=[Ingredient("1", "cup", "oats", None)],
        instructions=["Cook gently until tender."],
    )


def _open_details_ids(html: str) -> list[str]:
    return re.findall(r'<details\b[^>]*\bid="([^"]+)"[^>]*\bopen\b', html)


# ---------------------------------------------------------------------------
# 1. model.py: INFO_FIELDS, parse_made, format_made, period_start
# ---------------------------------------------------------------------------


def test_model_made_constants_and_parsers() -> None:
    review_idx = INFO_FIELDS.index("Review")
    assert INFO_FIELDS[review_idx + 1] == "Made"
    assert INFO_FIELDS[review_idx + 2] == "Tags"
    assert MADE_MAX_ENTRIES == 1000
    assert MADE_EARLIEST == date(1900, 1, 1)
    assert MADE_PERIODS == (
        ("all", "All time"),
        ("12m", "12 months"),
        ("6m", "6 months"),
        ("90d", "90 days"),
        ("30d", "30 days"),
    )

    assert parse_made(None) == []
    assert parse_made("") == []
    assert parse_made("  , , ") == []
    # Keeps stored order and duplicates; skips blanks, bad formats, impossible dates, pre-1900, compact ISO, Unicode digits
    raw = (
        "2026-05-10, 2026-01-02, 2026-05-10, , 20261120, 2026-02-30, "
        "1899-12-31, 1900-01-01, \u0662\u0660\u0662\u0666-01-01, 2099-12-31"
    )
    parsed = parse_made(raw)
    assert parsed == [
        date(2026, 5, 10),
        date(2026, 1, 2),
        date(2026, 5, 10),
        date(1900, 1, 1),
        date(2099, 12, 31),
    ]
    assert format_made(parsed) == "2026-05-10, 2026-01-02, 2026-05-10, 1900-01-01, 2099-12-31"
    assert format_made([]) == ""


def test_period_start_clamping_and_defaults() -> None:
    assert period_start("all", date(2026, 8, 31)) is None
    assert period_start("", date(2026, 8, 31)) is None
    assert period_start("unknown", date(2026, 8, 31)) is None
    assert period_start("6m", date(2026, 8, 31)) == date(2026, 2, 28)
    assert period_start("12m", date(2028, 2, 29)) == date(2027, 2, 28)
    assert period_start("6m", date(2026, 1, 15)) == date(2025, 7, 15)
    assert period_start("90d", date(2026, 11, 20)) == date(2026, 8, 22)
    assert period_start("30d", date(2026, 11, 20)) == date(2026, 10, 21)


# ---------------------------------------------------------------------------
# 2. validate.py: BAD_MADE
# ---------------------------------------------------------------------------


def test_validate_made_rules() -> None:
    ok_rec = _make_recipe(
        "pear-oats",
        "Pear Oats",
        info={"Made": "2026-05-01, 2026-05-01, 1900-01-01, 2099-01-01"},
    )
    assert validate_markdown(render_markdown(ok_rec)) == []

    at_cap = _make_recipe(
        "cap-ok",
        "Cap Ok",
        info={"Made": ", ".join(["2026-01-01"] * MADE_MAX_ENTRIES)},
    )
    assert validate_markdown(render_markdown(at_cap)) == []

    bad_cases = [
        "2026-05-01, ",
        ", 2026-05-01",
        "2026-05-01,,2026-05-02",
        "20261120",
        "2026-5-1",
        "2026-02-30",
        "1899-12-31",
        ", ".join(["2026-01-01"] * (MADE_MAX_ENTRIES + 1)),
    ]
    for bad_val in bad_cases:
        rec = _make_recipe("bad-made", "Bad Made", info={"Made": bad_val})
        codes = [p.code for p in validate_markdown(render_markdown(rec))]
        assert "BAD_MADE" in codes, f"expected BAD_MADE for {bad_val!r}, got {codes}"


# ---------------------------------------------------------------------------
# 3. store.py: migration 5, search exclusion, sorting, add/undo, top/not_lately
# ---------------------------------------------------------------------------


def test_migration_5_backfills_made_and_recomputes_search_text(tmp_path: Path) -> None:
    assert SCHEMA_VERSION == 11
    db_path = tmp_path / "v4.db"

    r1 = _make_recipe(
        "cider-loaf",
        "Cider Loaf",
        info={"Made": "2026-02-10, 2026-09-15, 2026-04-01"},
    )
    r2 = _make_recipe("plain-bread", "Plain Bread")
    md1 = render_markdown(r1)
    md2 = render_markdown(r2)

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript("\n".join(MIGRATIONS[:4]) + "\nPRAGMA user_version = 4;")
        # Pretend v4 search_text contained the Made dates
        conn.execute(
            """
            INSERT INTO recipes (
                recipe_id, title, category, status, shared_by,
                needs_review, edited_in_app, markdown, search_text, flag, rating
            ) VALUES (?, ?, '', 'Untested', '', 0, 0, ?, ?, '', 0)
            """,
            ("cider-loaf", "Cider Loaf", md1, "Cider Loaf\n2026-09-15\noats"),
        )
        conn.execute(
            """
            INSERT INTO recipes (
                recipe_id, title, category, status, shared_by,
                needs_review, edited_in_app, markdown, search_text, flag, rating
            ) VALUES (?, ?, '', 'Untested', '', 0, 0, ?, ?, '', 0)
            """,
            ("plain-bread", "Plain Bread", md2, "Plain Bread\noats"),
        )
        conn.commit()
    finally:
        conn.close()

    with open_store(db_path) as st:
        rows = {r.recipe_id: r for r in st.list_recipes()}
        assert rows["cider-loaf"].times_made == 3
        assert rows["cider-loaf"].last_made == "2026-09-15"
        assert rows["plain-bread"].times_made == 0
        assert rows["plain-bread"].last_made == ""

        # Recomputed search_text must exclude Made dates
        assert st.list_recipes(text="2026-09-15") == []
        assert [r.recipe_id for r in st.list_recipes(text="Cider")] == ["cider-loaf"]


def test_store_made_operations_sorting_and_update_info_refusal(tmp_path: Path) -> None:
    db_path = tmp_path / "made.db"
    today = date(2026, 11, 20)
    with open_store(db_path) as st:
        for rid, title in (
            ("alpha-soup", "Alpha Soup"),
            ("beta-stew", "Beta Stew"),
            ("gamma-pie", "Gamma Pie"),
            ("delta-cake", "Delta Cake"),
        ):
            assert st.add_markdown(render_markdown(_make_recipe(rid, title))) == []

        # update_info refuses Made
        with pytest.raises(ValueError, match="unsupported info field"):
            st.update_info("alpha-soup", {"Made": "2026-11-20"})

        # Unknown id raises KeyError
        with pytest.raises(KeyError):
            st.add_made("missing-id", today=today)
        with pytest.raises(KeyError):
            st.undo_made("missing-id")

        # Validation errors in add_made
        with pytest.raises(ValueError, match="future"):
            st.add_made("alpha-soup", date(2026, 11, 21), today=today)
        with pytest.raises(ValueError):
            st.add_made("alpha-soup", date(1899, 12, 31), today=today)

        # Append order & repeats counted
        assert st.add_made("alpha-soup", date(2026, 10, 5), today=today) == 1
        assert st.add_made("alpha-soup", date(2026, 9, 1), today=today) == 2
        assert st.add_made("alpha-soup", date(2026, 10, 5), today=today) == 3

        rec = st.get("alpha-soup")
        assert rec is not None
        assert rec.info["Made"] == "2026-10-05, 2026-09-01, 2026-10-05"
        # Search excludes Made
        assert st.list_recipes(text="2026-10-05") == []

        # Undo removes last added entry (even when not the max or when duplicate)
        assert st.add_made("alpha-soup", date(2026, 8, 1), today=today) == 4
        assert st.undo_made("alpha-soup") == date(2026, 8, 1)
        assert st.get("alpha-soup").info["Made"] == "2026-10-05, 2026-09-01, 2026-10-05"  # type: ignore[union-attr]

        # Undo until empty drops the Made field
        assert st.undo_made("beta-stew") is None
        assert st.add_made("beta-stew", today=today) == 1
        assert st.undo_made("beta-stew") == today
        assert "Made" not in st.get("beta-stew").info  # type: ignore[union-attr]
        assert st.undo_made("beta-stew") is None

        # Set up counts/dates for sorting
        st.add_made("beta-stew", date(2026, 11, 1), today=today)
        st.add_made("gamma-pie", date(2026, 11, 1), today=today)
        # alpha-soup: count=3, last=2026-10-05
        # beta-stew: count=1, last=2026-11-01
        # gamma-pie: count=1, last=2026-11-01
        # delta-cake: count=0, last=''

        assert [r.recipe_id for r in st.list_recipes(sort="times_made", descending=False)] == [
            "beta-stew",
            "gamma-pie",
            "alpha-soup",
            "delta-cake",
        ]
        assert [r.recipe_id for r in st.list_recipes(sort="times_made", descending=True)] == [
            "alpha-soup",
            "beta-stew",
            "gamma-pie",
            "delta-cake",
        ]
        assert [r.recipe_id for r in st.list_recipes(sort="last_made", descending=False)] == [
            "alpha-soup",
            "beta-stew",
            "gamma-pie",
            "delta-cake",
        ]
        assert [r.recipe_id for r in st.list_recipes(sort="last_made", descending=True)] == [
            "beta-stew",
            "gamma-pie",
            "alpha-soup",
            "delta-cake",
        ]

        # 1000-entry cap
        cap_rec = _make_recipe(
            "cap-chili",
            "Cap Chili",
            info={"Made": ", ".join(["2026-01-01"] * MADE_MAX_ENTRIES)},
        )
        assert st.add_markdown(render_markdown(cap_rec)) == []
        with pytest.raises(ValueError, match="1000"):
            st.add_made("cap-chili", today=today)


def test_store_add_made_concurrent_transactions_no_lost_update(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent.db"
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(_make_recipe("fast-toast", "Fast Toast"))) == []

    day = date(2026, 11, 20)

    def _worker(_: int) -> int:
        with open_store(db_path) as st:
            return st.add_made("fast-toast", day, today=day)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_worker, range(12)))

    assert sorted(results) == list(range(1, 13))
    with open_store(db_path) as st:
        rows = st.list_recipes()
        assert rows[0].times_made == 12
        assert rows[0].last_made == "2026-11-20"


def test_store_top_made_not_made_lately_and_variants_separate(tmp_path: Path) -> None:
    db_path = tmp_path / "stats.db"
    with open_store(db_path) as st:
        recipes = [
            _make_recipe(
                "pasta-a",
                "Pasta A",
                info={"Made": "2025-01-01, 2025-02-01, 2026-11-01"},
            ),
            _make_recipe(
                "pasta-b",
                "Pasta B",
                info={"Made": "2026-11-10, 2026-11-15"},
            ),
            _make_recipe(
                "pasta-b-instant",
                "Pasta B — Instant Pot",
                info={
                    "Variant of": "pasta-b",
                    "Variant": "Instant Pot",
                    "Made": "2026-11-18, 2026-11-19",
                },
            ),
            _make_recipe(
                "old-soup",
                "Old Soup",
                info={"Made": "2024-03-01"},
            ),
            _make_recipe("unmade-rice", "Unmade Rice"),
        ]
        for r in recipes:
            assert st.add_markdown(render_markdown(r)) == []

        # variants_of populates times_made and last_made
        variants = st.variants_of("pasta-b")
        assert len(variants) == 1
        assert variants[0].times_made == 2
        assert variants[0].last_made == "2026-11-19"

        # All-time top_made: pasta-a (3), pasta-b-instant (2, Nov 19), pasta-b (2, Nov 15), old-soup (1)
        all_top = st.top_made(since=None, limit=10)
        assert all_top == [
            MadeStat("pasta-a", "Pasta A", 3, date(2026, 11, 1)),
            MadeStat("pasta-b-instant", "Pasta B — Instant Pot", 2, date(2026, 11, 19)),
            MadeStat("pasta-b", "Pasta B", 2, date(2026, 11, 15)),
            MadeStat("old-soup", "Old Soup", 1, date(2024, 3, 1)),
        ]

        # Windowed top_made since 2026-11-01 (inclusive): pasta-a has count=1!
        recent = st.top_made(since=date(2026, 11, 1), limit=10)
        assert recent == [
            MadeStat("pasta-b-instant", "Pasta B — Instant Pot", 2, date(2026, 11, 19)),
            MadeStat("pasta-b", "Pasta B", 2, date(2026, 11, 15)),
            MadeStat("pasta-a", "Pasta A", 1, date(2026, 11, 1)),
        ]

        # not_made_lately: oldest last_made first, all-time counts
        lately = st.not_made_lately(limit=10)
        assert lately == [
            MadeStat("old-soup", "Old Soup", 1, date(2024, 3, 1)),
            MadeStat("pasta-a", "Pasta A", 3, date(2026, 11, 1)),
            MadeStat("pasta-b", "Pasta B", 2, date(2026, 11, 15)),
            MadeStat("pasta-b-instant", "Pasta B — Instant Pot", 2, date(2026, 11, 19)),
        ]


# ---------------------------------------------------------------------------
# 4. share.py, scale.py, variants.py
# ---------------------------------------------------------------------------


def test_share_scale_and_variants_made_handling(tmp_path: Path) -> None:
    orig = _make_recipe(
        "ginger-tea",
        "Ginger Tea",
        info={"Servings": "2", "Made": "2026-01-01, 2026-06-15"},
    )

    # Scale keeps Made
    scaled = scale_recipe(orig, Fraction(2))
    assert scaled.recipe.info["Made"] == "2026-01-01, 2026-06-15"

    # Variant drops Made
    pasted = render_markdown(_make_recipe("ginger-tea", "Ginger Tea"))
    var_md, probs = build_variant(
        orig,
        pasted,
        title="Ginger Tea — Instant Pot",
        label="Instant Pot",
        new_id="ginger-tea-instant-pot",
    )
    assert probs == []
    assert var_md is not None
    assert "Made" not in parse_markdown(var_md).info

    # Public export drops Made
    pub_zip = export_zip([orig], public=True)
    pub_bundle = read_zip(pub_zip)
    assert len(pub_bundle.items) == 1
    assert pub_bundle.items[0].problem is None
    assert "Made" not in parse_markdown(pub_bundle.items[0].markdown or "").info

    # Private export keeps Made and store import derives times_made/last_made
    priv_zip = export_zip([orig], public=False)
    priv_bundle = read_zip(priv_zip)
    assert priv_bundle.items[0].problem is None
    db_path = tmp_path / "import.db"
    with open_store(db_path) as st:
        res = apply_import(st, priv_bundle, {})
        assert res.added == ["ginger-tea"]
        row = st.list_recipes()[0]
        assert row.times_made == 2
        assert row.last_made == "2026-06-15"

    # Bad Made value in imported zip gets a problem on the item
    bad_zip_bytes = _tamper_made_in_zip(priv_zip, "not-a-date")
    bad_bundle = read_zip(bad_zip_bytes)
    assert bad_bundle.items[0].problem is not None
    assert "BAD_MADE" in bad_bundle.items[0].problem


def _tamper_made_in_zip(raw_zip: bytes, new_made: str) -> bytes:
    import io

    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zin, zipfile.ZipFile(
        out, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for name in zin.namelist():
            data = zin.read(name)
            if name.startswith("recipes/") and name.endswith(".json"):
                doc = json.loads(data.decode("utf-8"))
                doc["recipeinatorExtension"]["info"]["Made"] = new_made
                data = json.dumps(doc).encode("utf-8")
            zout.writestr(name, data)
    return out.getvalue()


# ---------------------------------------------------------------------------
# 5. sheet.py: Times made, A..U ranges, legacy 20-column header upgrade
# ---------------------------------------------------------------------------


def test_sheet_times_made_and_legacy_20_column_header(tmp_path: Path) -> None:
    assert len(SHEET_COLUMNS) == 21
    assert SHEET_COLUMNS[-2:] == ("Last made", "Times made")
    assert READ_ONLY_COLUMNS == ("Recipe ID", "Last made", "Times made")
    assert LEGACY_SHEET_COLUMNS == (SHEET_COLUMNS[:20],)

    messy_rec = _make_recipe(
        "bean-bowl",
        "Bean Bowl",
        info={"Category": "Lunch", "Made": "1899-01-01, 2026-03-04, 2026-03-04, 20261120"},
    )
    messy_row = recipe_to_row(messy_rec)
    assert messy_row["Last made"] == "2026-03-04"
    assert messy_row["Times made"] == "2"

    rec = _make_recipe(
        "bean-bowl",
        "Bean Bowl",
        info={"Category": "Lunch", "Made": "2026-03-04, 2026-03-04"},
    )
    row = recipe_to_row(rec)
    assert row["Last made"] == "2026-03-04"
    assert row["Times made"] == "2"

    # Build a fake client with a legacy 20-column Sheet
    legacy_header = list(SHEET_COLUMNS[:20])
    legacy_row = [row[col] for col in SHEET_COLUMNS[:20]]
    legacy_row[2] = "Supper"  # edit Category on Sheet

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    key_file = tmp_path / "key.json"
    key_file.write_text(
        json.dumps(
            {
                "type": "service_account",
                "client_email": "bot" + chr(64) + "example.iam.gserviceaccount.com",
                "private_key": pem,
            }
        ),
        encoding="utf-8",
    )

    sheet_rows: list[list[Any]] = [legacy_header, legacy_row]
    captured_ranges: list[str] = []

    def _transport(req: HttpRequest) -> HttpResponse:
        if req.method == "POST":
            return HttpResponse(
                200,
                json.dumps({"access_token": "tok", "expires_in": 3600}).encode(),
            )
        parsed = urlsplit(req.url)
        captured_ranges.append(unquote(parsed.path.rsplit("/", 1)[-1]))
        if req.method == "GET":
            return HttpResponse(200, json.dumps({"values": sheet_rows}).encode())
        if req.method == "PUT":
            body = json.loads((req.body or b"").decode())
            sheet_rows[:] = body["values"]
            return HttpResponse(200, json.dumps({"updatedRows": len(sheet_rows)}).encode())
        return HttpResponse(404, b"")

    settings = SheetSettings(key_file=key_file, sheet_id="S" * 24, tab="Recipes")
    client = SheetClient(settings, _transport)
    db_path = tmp_path / "sheet.db"
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(rec)) == []
        # Seed base matching the app before Sheet edit
        st.replace_sheet_base(
            client.target,
            {"bean-bowl": {c: row[c] for c in SHEET_COLUMNS if c not in READ_ONLY_COLUMNS}},
            pushed_at="2026-11-01T00:00:00Z",
        )

        # Legacy 20-col header accepted on plan_pull; Category change detected cleanly
        pull_plan = plan_pull(st, client)
        assert captured_ranges[-1] == "'Recipes'!A1:U"
        assert len(pull_plan.items) == 1
        assert pull_plan.items[0].kind == "change"
        assert [d.column for d in pull_plan.items[0].diffs] == ["Category"]
        res = apply_pull(st, pull_plan, ["bean-bowl"])
        assert res.applied == ("bean-bowl",)

        # Legacy 20-col header accepted on plan_push with NO header warning
        push_plan = plan_push(st, client)
        assert all(w.kind != "header" for w in push_plan.warnings)
        assert not push_plan.needs_confirm
        push(st, client)
        assert captured_ranges[-1] == "'Recipes'!A1:U2"
        assert sheet_rows[0] == list(SHEET_COLUMNS)
        assert sheet_rows[1][20] == "2"

        # Editing Times made in the Sheet is ignored on push and pull
        sheet_rows[1][20] = "999"
        assert not plan_push(st, client).needs_confirm
        assert plan_pull(st, client).items == ()


# ---------------------------------------------------------------------------
# 6. Web: recipe page (calmed), index table, Top 10
# ---------------------------------------------------------------------------


def test_web_recipe_made_calmed_layout_validation_and_undo(tmp_path: Path) -> None:
    db_path = tmp_path / "web_made.db"
    rec = _make_recipe("lemon-cake", "Lemon Cake", info={"Servings": "4", "Flag": "Thumbs up"})
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(rec)) == []

    fixed_today = date(2026, 11, 20)
    app = create_app(db_path, today=lambda: fixed_today)
    client = TestClient(app)
    token = app.state.csrf_token

    # Initial page: quiet + Made it button in title row; Made history panel inside #menu collapsed
    page0 = client.get("/recipes/lemon-cake")
    assert page0.status_code == 200
    html0 = page0.text
    assert _open_details_ids(html0) == []
    title_row = html0.split('<div class="recipe-title-row">', 1)[1].split("</div>", 1)[0]
    assert 'action="/recipes/lemon-cake/made"' in title_row
    assert "+ Made it" in title_row
    assert "Not made yet" not in title_row

    menu_html = html0.split('<details id="menu"', 1)[1].split("</nav>", 1)[0]
    assert 'href="/top"' in menu_html
    made_panel = menu_html.split('<details id="made-history"', 1)[1].split("</details>", 1)[0]
    assert "Not made yet" in made_panel
    assert 'type="date" name="made_on" max="2026-11-20"' in made_panel
    assert "/recipes/lemon-cake/made/undo" not in made_panel

    # CSRF 403 and 404 checks
    assert client.post("/recipes/lemon-cake/made").status_code == 403
    assert client.post("/recipes/lemon-cake/made/undo").status_code == 403
    assert (
        client.post("/recipes/missing/made", data={"csrf_token": token}).status_code == 404
    )
    assert (
        client.post("/recipes/missing/made/undo", data={"csrf_token": token}).status_code == 404
    )

    # Clicking + Made it once -> "Made once"; twice -> "Made 2 times" (no dedupe), PRG 303 to #made
    r1 = client.post(
        "/recipes/lemon-cake/made",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert r1.status_code == 303
    assert r1.headers["location"] == "/recipes/lemon-cake#made"
    page1 = client.get("/recipes/lemon-cake").text
    assert "Made once" in page1

    r2 = client.post(
        "/recipes/lemon-cake/made",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert r2.status_code == 303
    assert r2.headers["location"] == "/recipes/lemon-cake#made"

    # Add a past date (from inside the menu -> redirects with menu=made-history)
    r_past = client.post(
        "/recipes/lemon-cake/made",
        data={"csrf_token": token, "made_on": "2026-10-05"},
        follow_redirects=False,
    )
    assert r_past.status_code == 303
    assert r_past.headers["location"] == "/recipes/lemon-cake?menu=made-history"

    page3 = client.get("/recipes/lemon-cake").text
    assert "Made 3 times" in page3
    assert '<time datetime="2026-11-20">' in page3
    assert '/recipes/lemon-cake/made/undo' in page3
    # Raw Made row must not appear in #info
    info_sec = page3.split('<details id="info">', 1)[1].split("</details>", 1)[0]
    assert "<th>Made</th>" not in info_sec
    # History list newest first with repeats listed separately
    made_list = page3.split('<ul class="made-list">', 1)[1].split("</ul>", 1)[0]
    times = re.findall(r'<time datetime="([^"]+)">', made_list)
    assert times == ["2026-11-20", "2026-11-20", "2026-10-05"]

    # Scaled page shows the same Made state
    scaled_html = client.get("/recipes/lemon-cake?scale=2").text
    assert "Made 3 times" in scaled_html
    assert "+ Made it" in scaled_html

    # Undo removes last added (2026-10-05) and keeps Made history open in menu
    r_undo = client.post(
        "/recipes/lemon-cake/made/undo",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert r_undo.status_code == 303
    assert r_undo.headers["location"] == "/recipes/lemon-cake?menu=made-history"
    with open_store(db_path) as st:
        assert st.get("lemon-cake").info["Made"] == "2026-11-20, 2026-11-20"  # type: ignore[union-attr]

    # Bad dates -> 400 with form-error inside open #made-history (and #menu)
    for bad_date in ("not-a-date", "2026-02-30", "2026-11-21", "1899-12-31"):
        r_bad = client.post(
            "/recipes/lemon-cake/made",
            data={"csrf_token": token, "made_on": bad_date},
        )
        assert r_bad.status_code == 400
        assert _open_details_ids(r_bad.text) == ["menu", "made-history"]
        panel = r_bad.text.split('<details id="made-history"', 1)[1].split("</details>", 1)[0]
        assert 'class="form-error"' in panel

    # Hitting 1000-entry cap via web -> 400 with #made-history open and "1000" in form-error
    cap_rec = _make_recipe(
        "full-cake",
        "Full Cake",
        info={"Made": ", ".join(["2026-01-01"] * MADE_MAX_ENTRIES)},
    )
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(cap_rec)) == []
    r_cap = client.post("/recipes/full-cake/made", data={"csrf_token": token})
    assert r_cap.status_code == 400
    assert _open_details_ids(r_cap.text) == ["menu", "made-history"]
    cap_panel = r_cap.text.split('<details id="made-history"', 1)[1].split("</details>", 1)[0]
    assert 'class="form-error"' in cap_panel and "1000" in cap_panel


def test_web_table_made_columns_quick_plus_and_top_page(tmp_path: Path) -> None:
    db_path = tmp_path / "web_top.db"
    r1 = _make_recipe("chili-bowl", "Chili & <Bowl>", info={"Category": "Dinner"})
    r2 = _make_recipe("oat-scone", "Oat Scone", info={"Category": "Baking"})
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(r1)) == []
        assert st.add_markdown(render_markdown(r2)) == []

    fixed_today = date(2026, 11, 20)
    app = create_app(db_path, today=lambda: fixed_today)
    client = TestClient(app)
    token = app.state.csrf_token

    # Top 10 empty state when nothing made yet
    top0 = client.get("/top")
    assert top0.status_code == 200
    assert "Nothing made yet" in top0.text
    assert "+ Made it" in top0.text
    assert 'id="top-made"' not in top0.text
    assert 'id="not-made-lately"' not in top0.text
    assert top0.text.count('aria-current="page"') == 1
    assert 'href="/top?period=all" class="is-active" aria-current="page"' in top0.text
    # Unknown period defaults to all
    top_unk = client.get("/top?period=bogus")
    assert 'href="/top?period=all" class="is-active" aria-current="page"' in top_unk.text

    # Main table has Times made / Last made sortable headers, nav link to /top, non-nested per-row forms
    idx0 = client.get("/?category=Dinner&sort=times_made&dir=desc")
    assert idx0.status_code == 200
    assert '<a href="/top">Top 10</a>' in idx0.text
    assert "sort=times_made" in idx0.text
    assert "sort=last_made" in idx0.text
    assert 'data-times-made="0" data-last-made=""' in idx0.text
    assert 'form="made-chili-bowl"' in idx0.text
    assert 'aria-label="Made it today: Chili &amp; &lt;Bowl&gt;"' in idx0.text
    # Forms must not nest: bulk </form> precedes id="made-chili-bowl"
    assert idx0.text.index("</form>") < idx0.text.index('id="made-chili-bowl"')

    # Quick + on filtered/sorted table redirects back to next
    r_plus = client.post(
        "/recipes/chili-bowl/made",
        data={
            "csrf_token": token,
            "next": "/?category=Dinner&sort=times_made&dir=desc",
        },
        follow_redirects=False,
    )
    assert r_plus.status_code == 303
    assert r_plus.headers["location"] == "/?category=Dinner&sort=times_made&dir=desc"

    # Open redirect in next falls back to /
    r_evil = client.post(
        "/recipes/chili-bowl/made",
        data={"csrf_token": token, "next": "https://evil.example/steal"},
        follow_redirects=False,
    )
    assert r_evil.status_code == 303
    assert r_evil.headers["location"] == "/"

    # Add an old make to oat-scone so it's outside 30d window
    with open_store(db_path) as st:
        st.add_made("oat-scone", date(2025, 1, 10), today=fixed_today)
        st.undo_made("chili-bowl")
        st.undo_made("chili-bowl")
        st.add_made("chili-bowl", date(2026, 6, 1), today=fixed_today)

    # Top 10 for 30d: makes exist, but none in last 30 days -> period empty state + not-made-lately still shown
    top_30 = client.get("/top?period=30d")
    assert top_30.status_code == 200
    assert "Nothing made in the last 30 days" in top_30.text
    assert 'href="/top?period=30d" class="is-active" aria-current="page"' in top_30.text
    assert top_30.text.count('aria-current="page"') == 1
    assert 'id="not-made-lately"' in top_30.text
    lately_ol = top_30.text.split('<ol id="not-made-lately"', 1)[1].split("</ol>", 1)[0]
    assert lately_ol.index("oat-scone") < lately_ol.index("chili-bowl")

    # Top 10 all-time shows escaped title, digit counts, and <time>
    top_all = client.get("/top?period=all")
    assert top_all.status_code == 200
    top_ol = top_all.text.split('<ol id="top-made"', 1)[1].split("</ol>", 1)[0]
    assert "Chili &amp; &lt;Bowl&gt;" in top_ol
    assert "1 time" in top_ol
    assert '<time datetime="2026-06-01">' in top_ol
