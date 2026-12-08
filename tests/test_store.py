"""Tests for recipeinator.store."""

from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest

from recipeinator import config, store
from recipeinator.format import render_markdown
from recipeinator.loader import load_folder
from recipeinator.model import STATUS_VALUES, Ingredient, Recipe
from recipeinator.store import (
    DB_ENV,
    MIGRATIONS,
    SCHEMA_VERSION,
    StoreError,
    default_db_path,
    open_store,
)


def _make_recipe(
    recipe_id: str,
    title: str,
    *,
    category: str | None = None,
    status: str | None = None,
    shared_by: str | None = None,
    tags: str | None = None,
    needs_review: bool = False,
    ingredients: list[Ingredient] | None = None,
    instructions: list[str] | None = None,
    ingredient_groups: dict[int, str] | None = None,
    instruction_groups: dict[int, str] | None = None,
    story: str | None = None,
    picture: str | None = None,
    notes: str | None = None,
    source_note: str | None = None,
    extra_info: dict[str, str] | None = None,
) -> Recipe:
    info: dict[str, str] = {"Recipe ID": recipe_id}
    if category:
        info["Category"] = category
    if status:
        info["Status"] = status
    if shared_by:
        info["Shared by"] = shared_by
    if tags:
        info["Tags"] = tags
    if needs_review:
        info["Import review"] = "Needs review"
    if extra_info:
        info.update(extra_info)
    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info=info,
        ingredients=ingredients
        or [Ingredient("1", "cup", "rolled oats", "toasted")],
        instructions=instructions or ["Stir everything together and serve warm."],
        story=story,
        picture=picture,
        notes=notes,
        source_note=source_note,
        ingredient_groups=ingredient_groups or {},
        instruction_groups=instruction_groups or {},
    )


def _seed_store(tmp_path: Path, recipes: list[Recipe]) -> Path:
    folder = tmp_path / "seed"
    folder.mkdir(parents=True, exist_ok=True)
    for rec in recipes:
        (folder / f"{rec.recipe_id}.md").write_text(
            render_markdown(rec), encoding="utf-8"
        )
    db_path = tmp_path / "nested" / "recipes.db"
    with open_store(db_path) as st:
        load_folder(st, folder)
    return db_path


def test_default_db_path_env_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(DB_ENV, raising=False)
    assert default_db_path() == config.default_config_path().parent / "recipes.db"

    monkeypatch.setenv(DB_ENV, "")
    assert default_db_path() == config.default_config_path().parent / "recipes.db"

    custom = tmp_path / "custom.db"
    monkeypatch.setenv(DB_ENV, str(custom))
    assert default_db_path() == custom


def test_migrations_apply_incrementally_and_reject_newer_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert SCHEMA_VERSION == len(MIGRATIONS)
    db_path = tmp_path / "sub" / "dir" / "recipes.db"

    with open_store(db_path) as st:
        assert st.list_recipes() == []

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    finally:
        conn.close()

    # Monkeypatch an additional migration and verify it runs on next open.
    extended = MIGRATIONS + ("CREATE TABLE extra_meta (k TEXT PRIMARY KEY, v TEXT);",)
    monkeypatch.setattr(store, "MIGRATIONS", extended)
    with open_store(db_path) as st:
        st._conn.execute("INSERT INTO extra_meta (k, v) VALUES ('a', '1')")

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(extended)
    finally:
        conn.close()

    # Restore original MIGRATIONS: DB is now from a newer version -> StoreError.
    monkeypatch.setattr(store, "MIGRATIONS", MIGRATIONS)
    with pytest.raises(StoreError, match="newer"):
        open_store(db_path)

    # Failed migration rolls back without advancing user_version.
    broken = extended + (
        "CREATE TABLE should_rollback (x INT); SELECT * FROM nonexistent_table;",
    )
    monkeypatch.setattr(store, "MIGRATIONS", broken)
    with pytest.raises(StoreError):
        open_store(db_path)

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(extended)
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "should_rollback" not in tables
    finally:
        conn.close()


def test_canonical_roundtrip_with_groups_and_defaults(tmp_path: Path) -> None:
    grouped = _make_recipe(
        "berry-galette",
        "Berry Galette",
        ingredients=[
            Ingredient("1", "pinch", "sea salt", None),
            Ingredient("2", "cups", "flour", "chilled"),
            Ingredient("3", "cups", "blackberries", "rinsed"),
        ],
        ingredient_groups={1: "Crust", 2: "Filling"},
        instructions=[
            "Preheat oven to 400 F.",
            "Whisk flour and butter until crumbly.",
            "Toss berries with sugar and pile on dough.",
        ],
        instruction_groups={1: "Make the dough", 2: "Assemble"},
        story="Made on a rainy Sunday.",
        picture="images/galette.jpg",
        notes="Serve with whipped cream.",
        source_note="Adapted from an old notebook.",
        tags="berry,  , dessert , summer",
        needs_review=True,
    )
    expected_md = render_markdown(grouped)
    db_path = _seed_store(tmp_path, [grouped])

    with open_store(db_path) as st:
        assert st.get_markdown("berry-galette") == expected_md
        loaded = st.get("berry-galette")
        assert loaded is not None
        assert loaded.ingredient_groups == {1: "Crust", 2: "Filling"}
        assert loaded.instruction_groups == {1: "Make the dough", 2: "Assemble"}
        assert st.get("missing-id") is None
        with pytest.raises(KeyError):
            st.get_markdown("missing-id")

        rows = st.list_recipes()
        assert len(rows) == 1
        row = rows[0]
        assert row.recipe_id == "berry-galette"
        assert row.title == "Berry Galette"
        assert row.category == ""
        assert row.status == "Untested"
        assert row.shared_by == ""
        assert row.tags == ("berry", "dessert", "summer")
        assert row.needs_review is True
        assert row.edited_in_app is False
        # Default status does not mutate stored Markdown.
        assert "| Status |" not in st.get_markdown("berry-galette")


def test_list_recipes_filters_sorting_and_facets(tmp_path: Path) -> None:
    recipes = [
        _make_recipe(
            "apple-crisp",
            "Apple Crisp",
            category="Dessert",
            status="Regular rotation",
            shared_by="Tessa Vance",
            tags="bar, autumn",
            needs_review=False,
            ingredients=[Ingredient("4", "whole", "honeycrisp apples", "peeled")],
            instructions=["Bake until golden."],
            story="Crisp orchard fruit.",
        ),
        _make_recipe(
            "lemon-bars",
            "lemon bars",
            category="dessert",
            shared_by="Owen Hollis",
            tags="bars, citrus",
            needs_review=True,
            ingredients=[Ingredient("3", "whole", "lemons", "zested")],
            ingredient_groups={0: "Shortbread Base"},
            instructions=["Whisk curd."],
            notes="Dust with powdered sugar.",
            source_note="From the meadow kitchen.",
        ),
        _make_recipe(
            "garlic-soup",
            "Garlic Soup",
            category="Dinner",
            status="Occasional",
            tags="soup, weeknight",
            needs_review=True,
            ingredients=[Ingredient("8", "cloves", "roasted garlic", "mashed")],
            instructions=["Simmer gently for 20 minutes."],
        ),
        _make_recipe(
            "plain-toast",
            "Plain Toast",
            needs_review=False,
            ingredients=[Ingredient("2", "slices", "sourdough bread", None)],
            instructions=["Toast until crisp."],
        ),
    ]
    db_path = _seed_store(tmp_path, recipes)

    with open_store(db_path) as st:
        # Facets deduplicate case-insensitively and sort by casefold.
        facets = st.facets()
        assert facets["status"] == list(STATUS_VALUES)
        assert [c.casefold() for c in facets["category"]] == ["dessert", "dinner"]
        assert facets["shared_by"] == ["Owen Hollis", "Tessa Vance"]
        assert facets["tag"] == ["autumn", "bar", "bars", "citrus", "soup", "weeknight"]

        # Exact case-insensitive filters & empty/None ignored.
        assert [r.recipe_id for r in st.list_recipes(category="", text="")] == [
            "apple-crisp",
            "garlic-soup",
            "lemon-bars",
            "plain-toast",
        ]
        assert [r.recipe_id for r in st.list_recipes(category="DESSERT")] == [
            "apple-crisp",
            "lemon-bars",
        ]
        assert [r.recipe_id for r in st.list_recipes(shared_by="tessa vance")] == [
            "apple-crisp"
        ]
        # Effective status "Untested" matches recipes with no Status row.
        assert [r.recipe_id for r in st.list_recipes(status="untested")] == [
            "lemon-bars",
            "plain-toast",
        ]
        # Whole tag match: "bar" does not match "bars".
        assert [r.recipe_id for r in st.list_recipes(tag="bar")] == ["apple-crisp"]
        assert [r.recipe_id for r in st.list_recipes(tag="BARS")] == ["lemon-bars"]
        # Ingredient substring.
        assert [r.recipe_id for r in st.list_recipes(ingredient="GARLIC")] == [
            "garlic-soup"
        ]
        # Review filter.
        assert [r.recipe_id for r in st.list_recipes(review="needs")] == [
            "garlic-soup",
            "lemon-bars",
        ]
        assert [r.recipe_id for r in st.list_recipes(review="done")] == [
            "apple-crisp",
            "plain-toast",
        ]
        assert len(st.list_recipes(review="ignored")) == 4

        # Text search covers values, preparations, groups, story, notes, source_note,
        # and ignores Markdown table headers / field names.
        assert [r.recipe_id for r in st.list_recipes(text="Preparation")] == []
        assert [r.recipe_id for r in st.list_recipes(text="Recipe ID")] == []
        assert [r.recipe_id for r in st.list_recipes(text="peeled")] == ["apple-crisp"]
        assert [r.recipe_id for r in st.list_recipes(text="Shortbread Base")] == [
            "lemon-bars"
        ]
        assert [r.recipe_id for r in st.list_recipes(text="orchard")] == ["apple-crisp"]
        assert [r.recipe_id for r in st.list_recipes(text="powdered sugar")] == [
            "lemon-bars"
        ]
        assert [r.recipe_id for r in st.list_recipes(text="meadow kitchen")] == [
            "lemon-bars"
        ]
        assert [r.recipe_id for r in st.list_recipes(text="simmer gently")] == [
            "garlic-soup"
        ]

        # Sorting: empty values come last in BOTH directions.
        asc_cat = [r.recipe_id for r in st.list_recipes(sort="category")]
        assert asc_cat == ["apple-crisp", "lemon-bars", "garlic-soup", "plain-toast"]
        desc_cat = [
            r.recipe_id for r in st.list_recipes(sort="category", descending=True)
        ]
        assert desc_cat == ["garlic-soup", "apple-crisp", "lemon-bars", "plain-toast"]

        asc_shared = [r.recipe_id for r in st.list_recipes(sort="shared_by")]
        assert asc_shared == ["lemon-bars", "apple-crisp", "garlic-soup", "plain-toast"]
        desc_shared = [
            r.recipe_id for r in st.list_recipes(sort="shared_by", descending=True)
        ]
        assert desc_shared == [
            "apple-crisp",
            "lemon-bars",
            "garlic-soup",
            "plain-toast",
        ]

        # Unknown sort falls back to title.
        assert [r.recipe_id for r in st.list_recipes(sort="bogus", descending=True)] == [
            "plain-toast",
            "lemon-bars",
            "garlic-soup",
            "apple-crisp",
        ]

        # Review sort groups needs_review and reverses on descending.
        rev_asc = [r.needs_review for r in st.list_recipes(sort="review")]
        rev_desc = [
            r.needs_review for r in st.list_recipes(sort="review", descending=True)
        ]
        assert rev_asc == [True, True, False, False]
        assert rev_desc == [False, False, True, True]


def test_edits_mark_reviewed_bulk_apply_and_save_markdown(tmp_path: Path) -> None:
    r1 = _make_recipe("oat-porridge", "Oat Porridge", tags="breakfast", needs_review=True)
    r2 = _make_recipe("herb-omelet", "Herb Omelet", category="Breakfast", needs_review=False)
    db_path = _seed_store(tmp_path, [r1, r2])

    with open_store(db_path) as st:
        # Unknown recipe raises KeyError.
        with pytest.raises(KeyError):
            st.mark_reviewed("nope")
        with pytest.raises(KeyError):
            st.save_markdown("nope", render_markdown(r1))

        # No-op mark_reviewed on already-reviewed recipe keeps edited_in_app=False.
        st.mark_reviewed("herb-omelet")
        rows = {r.recipe_id: r for r in st.list_recipes()}
        assert rows["herb-omelet"].edited_in_app is False

        # Real mark_reviewed removes Import review and sets edited_in_app=True.
        st.mark_reviewed("oat-porridge")
        rows = {r.recipe_id: r for r in st.list_recipes()}
        assert rows["oat-porridge"].needs_review is False
        assert rows["oat-porridge"].edited_in_app is True
        assert "Import review" not in st.get_markdown("oat-porridge")

        # bulk_apply validation rejects bad inputs before changing anything.
        for bad_kwargs in (
            {"field": "cookbooks", "value": "Winter"},
            {"field": "tag", "value": "   "},
            {"field": "tag", "value": "line1\nline2"},
            {"field": "tag", "value": "one, two"},
            {"field": "status", "value": "Favorite"},
        ):
            with pytest.raises(ValueError):
                st.bulk_apply(["herb-omelet"], **bad_kwargs)
        assert st.list_recipes(category="Breakfast")[0].edited_in_app is False

        # bulk_apply tag skips unknown ids, counts already-tagged, avoids dupes.
        count = st.bulk_apply(
            ["oat-porridge", "herb-omelet", "unknown-id"],
            field="tag",
            value="  Breakfast ",
        )
        assert count == 2
        rows = {r.recipe_id: r for r in st.list_recipes()}
        assert rows["oat-porridge"].tags == ("breakfast",)
        assert rows["herb-omelet"].tags == ("Breakfast",)
        assert rows["herb-omelet"].edited_in_app is True

        # bulk_apply category and status.
        assert st.bulk_apply(["oat-porridge"], field="category", value="Morning") == 1
        assert (
            st.bulk_apply(["oat-porridge"], field="status", value="Regular rotation")
            == 1
        )
        row = {r.recipe_id: r for r in st.list_recipes()}["oat-porridge"]
        assert row.category == "Morning"
        assert row.status == "Regular rotation"

        # save_markdown: no-op edit on unmodified recipe leaves edited_in_app False.
        r3 = _make_recipe("plain-broth", "Plain Broth")
        folder = tmp_path / "extra"
        folder.mkdir()
        (folder / "plain-broth.md").write_text(render_markdown(r3), encoding="utf-8")
        load_folder(st, folder)
        md3 = st.get_markdown("plain-broth")
        assert st.save_markdown("plain-broth", md3) == []
        assert {r.recipe_id: r for r in st.list_recipes()}["plain-broth"].edited_in_app is False

        # save_markdown: ID_CHANGED rejected without saving.
        changed_id_md = md3.replace("| Recipe ID | plain-broth |", "| Recipe ID | other-broth |")
        probs = st.save_markdown("plain-broth", changed_id_md)
        assert [p.code for p in probs] == ["ID_CHANGED"]
        assert probs[0].line is not None
        assert st.get_markdown("plain-broth") == md3

        # save_markdown: invalid markdown returns validate_markdown problems.
        bad_md = "# Broken Only Title\n"
        probs = st.save_markdown("plain-broth", bad_md)
        assert any(p.code == "MISSING_RECIPE_ID" for p in probs)
        assert st.get_markdown("plain-broth") == md3

        # save_markdown: render_markdown ValueError becomes UNPARSEABLE.
        bad_story_md = md3.replace(
            "## Ingredient List",
            "## Story\n\n# Not allowed inside story\n\n## Ingredient List",
        )
        probs_render = st.save_markdown("plain-broth", bad_story_md)
        assert [p.code for p in probs_render] == ["UNPARSEABLE"]
        assert probs_render[0].line is None
        assert st.get_markdown("plain-broth") == md3

        # save_markdown: valid edit saves canonical Markdown and updates search index.
        edited_md = md3.replace("# Plain Broth", "# Herbed Vegetable Broth")
        assert st.save_markdown("plain-broth", edited_md) == []
        assert [r.recipe_id for r in st.list_recipes(text="Herbed Vegetable")] == [
            "plain-broth"
        ]
        assert {r.recipe_id: r for r in st.list_recipes()}["plain-broth"].edited_in_app is True


def test_add_markdown_variants_of_and_private_names(tmp_path: Path) -> None:
    r_family = _make_recipe(
        "maple-oat-bars",
        "Maple Oat Bars",
        shared_by="Tessa Vance",
        extra_info={
            "Source type": "Family",
            "Family": "Kowalczyk",
            "Creator": "Aunt Bea Kowalczyk",
        },
    )
    r_friend = _make_recipe(
        "citrus-loaf",
        "Citrus Loaf",
        shared_by="tessa vance",  # case-insensitive dup of Tessa Vance
        extra_info={
            "Source type": "Friend",
            "Friend of": "Hollis",
            "Creator": "Maren Solis",
        },
    )
    r_video = _make_recipe(
        "garlic-pasta",
        "Garlic Pasta",
        extra_info={
            "Source type": "Video",
            "Creator": "Public Chef Channel",
        },
    )
    db_path = _seed_store(tmp_path, [r_family, r_friend, r_video])

    with open_store(db_path) as st:
        # private_names excludes Video Creator, deduplicates case-insensitively, sorts by casefold.
        names = st.private_names()
        assert len(names) == 5
        assert [n.casefold() for n in names] == [
            "aunt bea kowalczyk",
            "hollis",
            "kowalczyk",
            "maren solis",
            "tessa vance",
        ]
        assert "Public Chef Channel" not in names

        # add_markdown: validation error returns problems and writes nothing.
        assert st.add_markdown("# Incomplete\n")[0].code == "MISSING_RECIPE_ID"

        # add_markdown: BAD_RECIPE_ID rejected.
        bad_id_rec = _make_recipe("Bad_ID", "Bad ID")
        probs_bad_id = st.add_markdown(render_markdown(bad_id_rec))
        assert [p.code for p in probs_bad_id] == ["BAD_RECIPE_ID"]
        assert probs_bad_id[0].line is not None
        assert st.get("Bad_ID") is None

        # add_markdown: ID_EXISTS rejected.
        probs_exists = st.add_markdown(render_markdown(r_family))
        assert [p.code for p in probs_exists] == ["ID_EXISTS"]
        assert probs_exists[0].line is not None

        # add_markdown: valid variant inserts with edited_in_app=True and no source_path/hash.
        v1 = _make_recipe(
            "maple-oat-bars-smoker",
            "Maple Oat Bars — Smoker",
            tags="bars",
            extra_info={"Variant of": "maple-oat-bars", "Variant": "Smoker"},
        )
        v2 = _make_recipe(
            "maple-oat-bars-air-fryer",
            "Maple Oat Bars — Air fryer",
            tags="bars, crisp",
            extra_info={"Variant of": "maple-oat-bars", "Variant": "Air fryer"},
        )
        assert st.add_markdown(render_markdown(v1)) == []
        assert st.add_markdown(render_markdown(v2)) == []

        state = st._get_load_state("maple-oat-bars-smoker")
        assert state is not None
        assert state.edited_in_app is True
        assert state.source_path is None
        assert state.source_hash is None

        # Loading a different file with the same ID reports conflict (never silent overwrite).
        conflict_dir = tmp_path / "conflict_load"
        conflict_dir.mkdir()
        alt_v1 = _make_recipe(
            "maple-oat-bars-smoker",
            "Different Title",
            extra_info={"Variant of": "maple-oat-bars", "Variant": "Smoker"},
        )
        (conflict_dir / "maple-oat-bars-smoker.md").write_text(
            render_markdown(alt_v1), encoding="utf-8"
        )
        rep = load_folder(st, conflict_dir)
        assert rep.counts()["conflict"] == 1
        assert st.get("maple-oat-bars-smoker").title == "Maple Oat Bars — Smoker"  # type: ignore[union-attr]

        # variants_of returns linked variants sorted by casefolded title then id.
        variants = st.variants_of("maple-oat-bars")
        assert [v.recipe_id for v in variants] == [
            "maple-oat-bars-air-fryer",
            "maple-oat-bars-smoker",
        ]
        assert variants[0].tags == ("bars", "crisp")
        assert st.variants_of("citrus-loaf") == []
        assert st.variants_of("nonexistent") == []


def test_cookbooks_migration_v2_backfill_filtering_facets_and_bulk(
    tmp_path: Path,
) -> None:
    assert SCHEMA_VERSION >= 2
    db_path = tmp_path / "v1.db"

    # Create a v1 database manually with two recipes carrying Cookbooks.
    r1 = _make_recipe(
        "autumn-stew",
        "Autumn Stew",
        extra_info={"Cookbooks": "Holiday Table, Weeknight"},
    )
    r2 = _make_recipe(
        "summer-salad",
        "Summer Salad",
        extra_info={"Cookbooks": "weeknight, Porch Suppers"},
    )
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(MIGRATIONS[0] + "\nPRAGMA user_version = 1;")
        for rec in (r1, r2):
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

    # Opening with open_store migrates to v2 and backfills recipe_cookbooks.
    with open_store(db_path) as st:
        rows = st.list_recipes()
        by_id = {r.recipe_id: r for r in rows}
        assert by_id["autumn-stew"].cookbooks == ("Holiday Table", "Weeknight")
        assert by_id["summer-salad"].cookbooks == ("weeknight", "Porch Suppers")

        # Case-insensitive exact match filter
        assert [r.recipe_id for r in st.list_recipes(cookbook="WEEKNIGHT")] == [
            "autumn-stew",
            "summer-salad",
        ]
        assert [r.recipe_id for r in st.list_recipes(cookbook="holiday table")] == [
            "autumn-stew"
        ]
        assert st.list_recipes(cookbook="Week") == []

        # Facets include cookbook, case-insensitively deduplicated and sorted
        facets = st.facets()
        assert [c.casefold() for c in facets["cookbook"]] == [
            "holiday table",
            "porch suppers",
            "weeknight",
        ]

        # bulk_apply cookbook appends without case-insensitive duplicates and rejects commas
        st.bulk_apply(["autumn-stew", "summer-salad"], field="cookbook", value="Holiday Table")
        by_id = {r.recipe_id: r for r in st.list_recipes()}
        assert by_id["autumn-stew"].cookbooks == ("Holiday Table", "Weeknight")
        assert by_id["summer-salad"].cookbooks == (
            "weeknight",
            "Porch Suppers",
            "Holiday Table",
        )

        with pytest.raises(ValueError, match="comma"):
            st.bulk_apply(["autumn-stew"], field="cookbook", value="A, B")

        with pytest.raises(ValueError, match="category, cookbook, status, tag"):
            st.bulk_apply(["autumn-stew"], field="nope", value="x")

        # variants_of populates cookbooks
        var = _make_recipe(
            "autumn-stew-ip",
            "Autumn Stew — Instant Pot",
            extra_info={
                "Variant of": "autumn-stew",
                "Variant": "Instant Pot",
                "Cookbooks": "Pressure Cooking",
            },
        )
        assert st.add_markdown(render_markdown(var)) == []
        variants = st.variants_of("autumn-stew")
        assert len(variants) == 1
        assert variants[0].cookbooks == ("Pressure Cooking",)


def test_update_info_validation_normalization_and_noop(tmp_path: Path) -> None:
    rec = _make_recipe(
        "garlic-beans",
        "Garlic Beans",
        category="Sides",
        status="Untested",
        tags="quick",
        extra_info={"Source type": "Family", "Family": "Ostrander", "Shared by": "Tessa"},
    )
    db_path = _seed_store(tmp_path, [rec])

    with open_store(db_path) as st:
        before_md = st.get_markdown("garlic-beans")

        # No-op does not flip edited_in_app
        st.update_info("garlic-beans", {"Category": "Sides", "Status": "Untested"})
        assert st.list_recipes()[0].edited_in_app is False
        assert st.get_markdown("garlic-beans") == before_md

        # Unknown id raises KeyError
        with pytest.raises(KeyError):
            st.update_info("no-such-id", {"Category": "Dinner"})

        # Validation errors leave database untouched
        for bad_changes in (
            {"Recipe ID": "other"},
            {"Unknown": "val"},
            {"Status": ""},
            {"Status": "Invalid Status"},
            {"Source type": "Carrier pigeon"},
            {"Category": "Dinner\nLunch"},
        ):
            with pytest.raises(ValueError):
                st.update_info("garlic-beans", bad_changes)
        assert st.get_markdown("garlic-beans") == before_md
        assert st.list_recipes()[0].edited_in_app is False

        # Valid update normalizes Tags and Cookbooks and removes empty fields
        st.update_info(
            "garlic-beans",
            {
                "Status": "Regular rotation",
                "Category": "Dinner",
                "Tags": "  Quick, quick, Savory , , QUICK ",
                "Cookbooks": "Winter, winter, Everyday, ",
                "Source type": "Website",
                "Source": "https://example.com/beans",
                "Creator": "Meadow Blog",
                "Family": "",
                "Shared by": "   ",
            },
        )
        updated = st.get("garlic-beans")
        assert updated is not None
        assert updated.info["Status"] == "Regular rotation"
        assert updated.info["Category"] == "Dinner"
        assert updated.info["Tags"] == "Quick, Savory"
        assert updated.info["Cookbooks"] == "Winter, Everyday"
        assert updated.info["Source type"] == "Website"
        assert updated.info["Source"] == "https://example.com/beans"
        assert updated.info["Creator"] == "Meadow Blog"
        assert "Family" not in updated.info
        assert "Shared by" not in updated.info
        row = st.list_recipes()[0]
        assert row.edited_in_app is True
        assert row.tags == ("Quick", "Savory")
        assert row.cookbooks == ("Winter", "Everyday")
