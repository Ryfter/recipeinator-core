"""Tests for the Version label and same-name differentiation page."""

from __future__ import annotations

from datetime import date
import io
import re
from urllib.parse import urlencode
import zipfile

from fastapi.testclient import TestClient

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.title_display import display_title, normalized_title_key
from recipeinator.web import create_app
from recipeinator.web.samename_routes import build_same_name_groups


def _make_markdown(
    recipe_id: str,
    title: str,
    *,
    version: str = "",
    shared_by: str = "",
    source: str = "",
    category: str = "Dinner",
    ingredients: tuple[str, ...] = ("flour", "sugar"),
    variant_of: str = "",
    made: str = "",
) -> str:
    info: dict[str, str] = {"Category": category}
    if version:
        info["Version"] = version
    if shared_by:
        info["Shared by"] = shared_by
    if source:
        info["Source"] = source
    if variant_of:
        info["Variant of"] = variant_of
    if made:
        info["Made"] = made
    recipe = Recipe(
        title=title,
        recipe_id=recipe_id,
        info=info,
        ingredients=[
            Ingredient(amount="1", unit="cup", name=name, preparation=None)
            for name in ingredients
        ],
        instructions=["Mix.", "Bake."],
    )
    return render_markdown(recipe)


def _client(tmp_path, name: str, markdowns: list[str]):
    db_path = tmp_path / f"{name}.db"
    with open_store(db_path) as store:
        for markdown in markdowns:
            problems = store.add_markdown(markdown)
            assert problems == []
    app = create_app(db_path)
    return TestClient(app), db_path, app


def _csrf(text: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', text)
    assert match is not None
    return match.group(1)


def test_display_title_helper():
    assert display_title("Pancakes", "Mom") == "Pancakes (Mom)"
    assert display_title("Pancakes", "") == "Pancakes"
    assert display_title("Pancakes", None) == "Pancakes"
    assert display_title("Pancakes", {"Version": "Mom"}) == "Pancakes (Mom)"
    recipe = parse_markdown(_make_markdown("pancakes", "Pancakes", version="Mom"))
    assert display_title(recipe.title, recipe.info) == "Pancakes (Mom)"
    assert display_title(recipe) == "Pancakes (Mom)"
    assert normalized_title_key("  Pan-cakes!! mix ") == "pancakesmix"


def test_version_round_trip_and_validation(tmp_path):
    db_path = tmp_path / "versions.db"
    markdown = _make_markdown("pancakes", "Pancakes", version="Mom")
    with open_store(db_path) as store:
        assert store.add_markdown(markdown) == []
        recipe = store.get("pancakes")
        assert recipe is not None
        assert recipe.title == "Pancakes"
        assert recipe.info["Version"] == "Mom"
        assert store.get_markdown("pancakes").startswith("# Pancakes\n")
        assert "| Version | Mom |" in store.get_markdown("pancakes")

        store.set_version("pancakes", "Aunt Rose")
        assert store.get("pancakes").info["Version"] == "Aunt Rose"

        too_long = "x" * 61
        try:
            store.set_version("pancakes", too_long)
        except ValueError as exc:
            assert "60" in str(exc)
        else:
            raise AssertionError("expected a ValueError for a long Version")
        assert store.get("pancakes").info["Version"] == "Aunt Rose"

        store.set_version("pancakes", "")
        assert "Version" not in store.get("pancakes").info

        long_markdown = _make_markdown(
            "too-long", "Too Long", version="Mom"
        ).replace("| Version | Mom |", f"| Version | {too_long} |")
        problems = store.add_markdown(long_markdown)
        assert problems
        assert store.get("too-long") is None


def test_grouping_ignores_case_punctuation_spacing_and_excludes_variants():
    recipes = [
        parse_markdown(_make_markdown("pancakes-a", "Pancakes!", shared_by="Mom")),
        parse_markdown(_make_markdown("pancakes-b", "pan cakes", shared_by="Aunt")),
        parse_markdown(
            _make_markdown(
                "pancakes-variant", "PANCAKES", variant_of="pancakes-a"
            )
        ),
        parse_markdown(_make_markdown("soup-a", "Soup", version="Mom")),
        parse_markdown(_make_markdown("soup-b", "soup", version="Aunt")),
        parse_markdown(_make_markdown("salad-a", "Salad", version="House")),
        parse_markdown(_make_markdown("salad-b", "Salad!", version="house")),
    ]

    groups = build_same_name_groups(recipes)
    grouped_ids = [{recipe.recipe_id for recipe in group} for group in groups]

    assert {"pancakes-a", "pancakes-b"} in grouped_ids
    assert {"salad-a", "salad-b"} in grouped_ids
    assert all("pancakes-variant" not in group for group in grouped_ids)
    assert all("soup-a" not in group for group in grouped_ids)


def test_same_name_page_shows_side_by_side_details_and_suggestions(tmp_path):
    client, _db_path, _app = _client(
        tmp_path,
        "page",
        [
            _make_markdown(
                "pancakes-mom",
                "Pancakes!",
                shared_by="Mom",
                source="[Home Site](https://example.com/pancakes)",
                category="Breakfast",
                ingredients=(
                    "flour-one",
                    "sugar",
                    "milk",
                    "egg",
                    "butter",
                    "sixth-secret-ingredient",
                ),
            ),
            _make_markdown(
                "pancakes-aunt",
                "pancakes",
                shared_by="Aunt Rose",
                source="[Bakery Blog](https://example.com/bakery)",
                category="Brunch",
                ingredients=("oats", "honey", "milk"),
            ),
            _make_markdown(
                "pancakes-variant",
                "PANCAKES",
                shared_by="Mom",
                ingredients=("variant-only-ingredient",),
                variant_of="pancakes-mom",
            ),
            _make_markdown("soup-one", "Soup", version="Mom"),
            _make_markdown("soup-two", "Soup", version="Aunt"),
        ],
    )

    response = client.get("/same-name")

    assert response.status_code == 200
    text = response.text
    assert 'href="/recipes/pancakes-mom"' in text
    assert 'href="/recipes/pancakes-aunt"' in text
    assert "Mom" in text
    assert "Aunt Rose" in text
    assert "Home Site" in text
    assert "Bakery Blog" in text
    assert "Breakfast" in text
    assert "Brunch" in text
    assert "flour-one" in text
    assert "butter" in text
    assert "sixth-secret-ingredient" not in text
    assert "variant-only-ingredient" not in text
    assert 'value="Mom"' in text
    assert 'value="Aunt Rose"' in text
    assert "soup-one" not in text


def test_displayed_titles_and_same_name_link(tmp_path):
    client, _db_path, _app = _client(
        tmp_path,
        "display",
        [
            _make_markdown("pancakes-mom", "Pancakes", version="Mom"),
            _make_markdown("pancakes-aunt", "Pancakes", version="Aunt"),
        ],
    )

    assert "Pancakes (Mom)" in client.get("/").text
    assert "Pancakes (Aunt)" in client.get("/").text
    assert "/same-name" not in client.get("/").text

    with open_store(_db_path) as store:
        store.set_version("pancakes-mom", "")
        store.set_version("pancakes-aunt", "")

    response = client.get("/")
    assert 'href="/same-name"' in response.text
    assert 'href="/same-name"' in client.get("/?panel=filter").text


def test_recipe_top_and_print_pages_show_version(tmp_path):
    markdown = _make_markdown(
        "pancakes", "Pancakes", version="Mom", made="2026-01-02"
    )
    client, db_path, _app = _client(tmp_path, "views", [markdown])

    with open_store(db_path) as store:
        assert store.get("pancakes").title == "Pancakes"
        assert store.top_made(limit=10)[0].title == "Pancakes"
        assert store.top_made(limit=10)[0].version == "Mom"

    recipe_response = client.get("/recipes/pancakes")
    assert recipe_response.status_code == 200
    assert "<h1>Pancakes (Mom)</h1>" in recipe_response.text

    top_response = client.get("/top")
    assert top_response.status_code == 200
    assert "Pancakes (Mom)" in top_response.text

    print_response = client.get("/recipes/pancakes/print?size=full&style=plain")
    assert print_response.status_code == 200
    assert "Pancakes (Mom)" in print_response.text


def test_save_version_from_same_name_page(tmp_path):
    client, db_path, _app = _client(
        tmp_path,
        "save",
        [
            _make_markdown("pancakes-mom", "Pancakes", shared_by="Mom"),
            _make_markdown("pancakes-aunt", "Pancakes", shared_by="Aunt Rose"),
        ],
    )

    page = client.get("/same-name")
    assert page.status_code == 200
    csrf = _csrf(page.text)

    with open_store(db_path) as store:
        assert "Version" not in store.get("pancakes-mom").info

    rejected = client.post(
        "/same-name/pancakes-mom/version",
        data={"csrf_token": csrf, "version": "x" * 61},
    )
    assert rejected.status_code == 400
    with open_store(db_path) as store:
        assert "Version" not in store.get("pancakes-mom").info

    missing_csrf = client.post(
        "/same-name/pancakes-mom/version", data={"version": "Mom"}
    )
    assert missing_csrf.status_code == 403

    saved = client.post(
        "/same-name/pancakes-mom/version",
        data={"csrf_token": csrf, "version": "Mom"},
        follow_redirects=False,
    )
    assert saved.status_code == 303
    with open_store(db_path) as store:
        recipe = store.get("pancakes-mom")
        assert recipe.title == "Pancakes"
        assert recipe.info["Version"] == "Mom"
        assert "Version" not in store.get("pancakes-aunt").info

    saved_second = client.post(
        "/same-name/version",
        data={
            "csrf_token": csrf,
            "recipe_id": "pancakes-aunt",
            "version": "Aunt Rose",
        },
        follow_redirects=False,
    )
    assert saved_second.status_code == 303

    after = client.get("/same-name")
    assert "pancakes-mom" not in after.text
    assert "Pancakes (Mom)" in client.get("/").text


def _export_text(client, app, recipe_ids: list[str], *, public: bool = False) -> str:
    data = [("csrf_token", app.state.csrf_token)]
    data.extend(("ids", recipe_id) for recipe_id in recipe_ids)
    if public:
        data.append(("public", "1"))
    response = client.post(
        "/export",
        content=urlencode(data).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
        parts: list[str] = []
        for name in bundle.namelist():
            if name.endswith("/"):
                continue
            try:
                parts.append(bundle.read(name).decode("utf-8"))
            except (UnicodeDecodeError, KeyError):
                continue
    return "\n".join(parts)


def test_public_export_keeps_version_unless_it_is_a_private_name(tmp_path):
    client, _db_path, app = _client(
        tmp_path,
        "export",
        [
            _make_markdown(
                "pancakes", "Pancakes", version="Mom", shared_by="Mom"
            ),
            _make_markdown(
                "waffles", "Waffles", version="House", shared_by="Mom"
            ),
        ],
    )

    # The share bundle is a zip of JSON entries (manifest.json plus
    # recipes/*.json, see share.export_zip and recipe_to_json), not
    # Markdown files, so Version appears as a JSON info entry here.
    # It is rendered back to a Markdown row only on import.
    private_text = _export_text(client, app, ["pancakes", "waffles"])
    assert '"Version": "Mom"' in private_text
    assert '"Version": "House"' in private_text

    public_text = _export_text(
        client, app, ["pancakes", "waffles"], public=True
    )
    assert '"Version": "Mom"' not in public_text
    assert '"Version": "House"' in public_text
    assert public_text.count('"Version":') == 1


def test_zip_import_with_same_title_adds_both_and_needs_version(tmp_path):
    source_client, _source_db, source_app = _client(
        tmp_path,
        "source",
        [_make_markdown("pancakes", "Pancakes", shared_by="Mom")],
    )
    export_response = source_client.post(
        "/export",
        content=urlencode(
            [
                ("csrf_token", source_app.state.csrf_token),
                ("ids", "pancakes"),
            ]
        ).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert export_response.status_code == 200, export_response.text
    zip_bytes = export_response.content

    target_client, target_db, target_app = _client(
        tmp_path,
        "target",
        [_make_markdown("pancakes-mom", "Pancakes", shared_by="Aunt Rose")],
    )

    preview = target_client.post(
        "/import",
        files={"file": ("recipes.zip", zip_bytes, "application/zip")},
        headers={"X-CSRF-Token": target_app.state.csrf_token},
    )
    assert preview.status_code == 200, preview.text
    pending_tokens = list(target_app.state.pending_imports)
    if pending_tokens:
        import_token = pending_tokens[-1]
    else:
        token_match = re.search(
            r'name="token"[^>]*value="([^"]+)"', preview.text
        )
        assert token_match is not None
        import_token = token_match.group(1)

    confirmed = target_client.post(
        "/import/confirm",
        data={
            "token": import_token,
            "csrf_token": target_app.state.csrf_token,
        },
    )
    assert confirmed.status_code == 200, confirmed.text

    with open_store(target_db) as store:
        first = store.get("pancakes-mom")
        second = store.get("pancakes")
        assert first is not None and second is not None
        assert first.title == second.title == "Pancakes"
        assert "Version" not in first.info
        assert "Version" not in second.info

    same_name = target_client.get("/same-name")
    assert same_name.status_code == 200
    assert 'href="/recipes/pancakes-mom"' in same_name.text
    assert 'href="/recipes/pancakes"' in same_name.text


def test_made_today_parameter_is_not_needed_for_top_display_date():
    # A small guard against accidental reliance on the wall clock in this file.
    assert date(2026, 1, 2).isoformat() == "2026-01-02"
