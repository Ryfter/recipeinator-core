"""Import metadata: closing servings and credit lines, tagged lines, the cookbook source, Capture type, Category."""

from __future__ import annotations

import html
from pathlib import Path

from fastapi.testclient import TestClient

from recipeinator import cookbooks
from recipeinator.ai_providers import ProviderConfig
from recipeinator.categories import infer_category, with_inferred_category
from recipeinator.conversion import capture_type
from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import CAPTURE_TYPES, INFO_FIELDS, SOURCE_TYPES, Ingredient, Recipe, normalize_source_type
from recipeinator.parse.raw import parse_raw
from recipeinator.pipeline import process_file_all
from recipeinator.plugins.registry import discover
from recipeinator.sheet import _normalize_column_value
from recipeinator.store import open_store
from recipeinator.validate import validate_markdown
from recipeinator.web import create_app
from recipeinator.web.photo_routes import TRANSCRIBE

CHOWDER = """CLAM CHOWDER

Ingredients
1 pt. clams, coarsely chopped
2 c. peeled, diced potatoes
2 Tbsp. butter

Instructions
Fry bacon and onion together until lightly browned.
Add clams.
Garnish with parsley; add a small lump of butter to each bowl and serve.

Serves 6.
Jane Q. Doe
"""

OYSTERS = """OYSTER STEW

Ingredients
1 pt. oysters
2 c. milk
1 Tbsp. butter

Instructions
Heat the milk and butter.
Add oysters and simmer until the edges curl.

Serves 4.
Oregon Oyster Farms
"""

STEPS = [
    "Fry bacon and onion together until lightly browned.",
    "Add clams.",
    "Garnish with parsley; add a small lump of butter to each bowl and serve.",
]


def _parse(text: str) -> Recipe:
    result = parse_raw(text, "page.txt")
    assert result.recipe is not None, result.missing
    return result.recipe


# --- 1. The headed path: closing lines -------------------------------------------


def test_headed_page_moves_serves_and_name_to_recipe_info():
    recipe = _parse(CHOWDER)
    assert recipe.instructions == STEPS
    assert recipe.info["Servings"] == "6"
    assert recipe.info["Shared by"] == "Jane Q. Doe"


def test_headed_page_closing_with_a_business_name():
    recipe = _parse(OYSTERS)
    assert recipe.instructions == ["Heat the milk and butter.", "Add oysters and simmer until the edges curl."]
    assert recipe.info["Servings"] == "4"
    assert recipe.info["Shared by"] == "Oregon Oyster Farms"


def test_name_before_serves_and_other_servings_shapes():
    for line, want in (("Serves 6 to 8.", "6 to 8"), ("Makes 2 dozen.", "Makes 2 dozen"), ("Yield: 4", "4")):
        text = CHOWDER.replace("Serves 6.\nJane Q. Doe\n", f"Jane Q. Doe\n{line}\n")
        recipe = _parse(text)
        assert recipe.instructions == STEPS, line
        assert recipe.info["Servings"] == want, line
        assert recipe.info["Shared by"] == "Jane Q. Doe", line


def test_credit_with_an_ampersand_and_a_group_number():
    text = CHOWDER.replace("Jane Q. Doe", "Ann & Bo Lee, Elm Club #4")
    recipe = _parse(text)
    assert recipe.info["Shared by"] == "Ann & Bo Lee, Elm Club #4"
    assert recipe.instructions == STEPS


def test_closing_steps_that_are_not_names_stay_steps():
    for last in ("Serve Hot", "Bake Until Golden", "Enjoy With Friends", "Add the clams and stir."):
        text = CHOWDER.replace("Serves 6.\nJane Q. Doe\n", f"{last}\n")
        recipe = _parse(text)
        assert recipe.instructions[-1] == last, last
        assert "Shared by" not in recipe.info, last


def test_the_only_step_is_never_removed():
    text = "Clam Bake\n\nIngredients\n1 pt. clams\n2 c. water\n\nInstructions\nJane Q. Doe\n"
    recipe = _parse(text)
    assert recipe.instructions == ["Jane Q. Doe"]
    assert "Shared by" not in recipe.info


def test_labelled_lines_after_the_title_in_the_headed_path():
    text = CHOWDER.replace("CLAM CHOWDER\n", "CLAM CHOWDER\nServings: 6\nFrom: Jane Q. Doe\n").replace(
        "\nServes 6.\nJane Q. Doe\n", "\n"
    )
    recipe = _parse(text)
    assert recipe.title == "CLAM CHOWDER"
    assert recipe.info["Servings"] == "6"
    assert recipe.info["Shared by"] == "Jane Q. Doe"
    assert recipe.instructions == STEPS
    assert not recipe.story


def test_labelled_lines_and_the_same_closing_lines_are_not_kept_twice():
    text = CHOWDER.replace("CLAM CHOWDER\n", "CLAM CHOWDER\nServings: 6\nFrom: Jane Q. Doe\n")
    recipe = _parse(text)
    assert recipe.instructions == STEPS
    assert recipe.info["Shared by"] == "Jane Q. Doe" and recipe.info["Servings"] == "6"


def test_every_credit_label_is_read():
    for label in ("Submitted by", "Shared by", "From"):
        text = CHOWDER.replace("Jane Q. Doe", f"{label}: Rosa Lind")
        recipe = _parse(text)
        assert recipe.info["Shared by"] == "Rosa Lind", label
        assert recipe.instructions == STEPS, label


def test_labelled_lines_in_a_headingless_cookbook_page():
    page = (
        "Corn Pudding\nServes: 8\nSubmitted by: Rosa Lind\n"
        "2 c. corn\n2 eggs, beaten\n1 c. milk\n2 Tbsp. sugar\n"
        "Mix everything and pour into a greased dish.\nBake at 350 for 1 hour.\n"
    )
    recipe = _parse(page)
    assert recipe.title == "Corn Pudding"
    assert recipe.info["Servings"] == "8"
    assert recipe.info["Shared by"] == "Rosa Lind"
    assert recipe.instructions == ["Mix everything and pour into a greased dish.", "Bake at 350 for 1 hour."]


def test_from_without_a_colon_is_not_a_label():
    text = CHOWDER.replace("Add clams.", "From the pot, add clams")
    recipe = _parse(text)
    assert "From the pot, add clams" in recipe.instructions


def test_transcribe_prompt_asks_for_servings_and_from_lines():
    assert "'Servings: N'" in TRANSCRIBE
    assert "'From: <name>'" in TRANSCRIBE
    assert "right after the title" in TRANSCRIBE.casefold()
    assert "never invent" in TRANSCRIBE


# --- 2. Tagging lines on the import page -----------------------------------------


def _client(tmp_path: Path, **kwargs):
    app = create_app(tmp_path / "r.db", **kwargs)
    return TestClient(app), app.state.csrf_token, tmp_path / "r.db"


def _fields(page: str) -> dict[str, str]:
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    from test_cookbook_import import fields

    return fields(page)


def _markdowns(form: dict[str, str]) -> list[str]:
    return [form[k] for k in sorted(form) if k.startswith("markdown-") and form[k]]


def test_tagged_servings_and_submitter_go_to_recipe_info(tmp_path):
    client, token, db = _client(tmp_path)
    files = [("file", ("chowder.txt", CHOWDER.encode(), "text/plain")),
             ("file", ("oysters.txt", OYSTERS.encode(), "text/plain"))]
    page = client.post("/import", data={"csrf_token": token, "cookbook": "new", "cookbook_title": "Harbor Kitchen"},
                       files=files)
    assert page.status_code == 200
    lines = cookbooks.page_lines(CHOWDER)
    serves, name = lines.index("Serves 6."), lines.index("Jane Q. Doe")
    assert f'<label for="role-{name}">Jane Q. Doe</label>' in page.text

    form = _fields(page.text)
    form.update({f"role-{serves}": "servings", f"role-{name}": "submitter"})
    applied = client.post("/import/files/layout", data=form)
    assert applied.status_code == 200
    form = _fields(applied.text)
    recipes = {parse_markdown(md).title: parse_markdown(md) for md in _markdowns(form)}
    assert set(recipes) == {"CLAM CHOWDER", "OYSTER STEW"}
    chowder, stew = recipes["CLAM CHOWDER"], recipes["OYSTER STEW"]
    assert chowder.info["Servings"] == "6" and chowder.info["Shared by"] == "Jane Q. Doe"
    assert chowder.instructions == STEPS
    assert stew.info["Servings"] == "4" and stew.info["Shared by"] == "Oregon Oyster Farms"
    assert all("Serves" not in s and "Oregon" not in s for s in stew.instructions)
    for recipe in (chowder, stew):
        assert recipe.info["Source type"] == "Cookbook"
        assert recipe.info["Book"] == "Harbor Kitchen"
        assert "Cookbooks" not in recipe.info
        assert recipe.info["Capture type"] == "Text"

    saved = client.post("/import/files/save", data=form, follow_redirects=False)
    assert saved.status_code == 303
    with open_store(db) as store:
        stored = [store.get(row.recipe_id) for row in store.list_recipes()]
    assert {r.info["Shared by"] for r in stored} == {"Jane Q. Doe", "Oregon Oyster Farms"}


def test_apply_rebuilds_the_first_page_from_its_own_tags(tmp_path):
    client, token, _ = _client(tmp_path)
    page = client.post("/import", data={"csrf_token": token},
                       files=[("file", ("chowder.txt", CHOWDER.encode(), "text/plain"))])
    lines = cookbooks.page_lines(CHOWDER)
    form = _fields(page.text)
    form[f"role-{lines.index('Add clams.')}"] = "note"
    form[f"role-{lines.index('Jane Q. Doe')}"] = "submitter"
    form[f"role-{lines.index('Serves 6.')}"] = "servings"
    applied = client.post("/import/files/layout", data=form)
    [markdown] = _markdowns(_fields(applied.text))
    recipe = parse_markdown(markdown)
    assert recipe.notes == "Add clams."
    assert recipe.instructions == [STEPS[0], STEPS[2]]
    assert recipe.info["Shared by"] == "Jane Q. Doe" and recipe.info["Servings"] == "6"


def test_labelled_lines_are_guessed_as_servings_and_submitter():
    text = "Corn Pudding\nServings: 8\nFrom: Rosa Lind\n2 c. corn\n2 eggs\nMix and bake.\n"
    lines = cookbooks.page_lines(text)
    roles = cookbooks.guess_roles(lines)
    assert roles[1] == "servings" and roles[2] == "submitter"
    markdown = cookbooks.build_markdown(lines, roles, "x.txt", set(), "2026-12-10")
    recipe = parse_markdown(markdown)
    assert recipe.info["Servings"] == "8" and recipe.info["Shared by"] == "Rosa Lind"


def test_photo_import_marks_capture_type_photo(tmp_path):
    class Reader:
        def complete(self, prompt, *, images=()):
            return CHOWDER

    png = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4"
           b"\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82")
    client, token, _ = _client(tmp_path, ai_providers=(ProviderConfig("p", "Model", "http://127.0.0.1:1/v1", "m"),),
                               ai_supplier_factory=lambda provider, key: Reader())
    page = client.post("/import/photo", data={"csrf_token": token, "reader": "p"},
                       files={"photo": ("card.png", png, "image/png")})
    markdown = html.unescape(page.text.split('aria-label="Recipe 1">')[1].split("</textarea>")[0])
    recipe = parse_markdown(markdown)
    assert recipe.info["Capture type"] == "Photo"
    assert recipe.info["Servings"] == "6" and recipe.info["Shared by"] == "Jane Q. Doe"


# --- 3. The cookbook source, the Source type rename, Category -----------------------


def _recipe(title: str, info: dict[str, str]) -> Recipe:
    rid = title.lower().replace(" ", "-")
    return Recipe(
        title=title, recipe_id=rid, info={"Recipe ID": rid, **info},
        ingredients=[Ingredient("1", "cup", "water", None)], instructions=["Heat the water."],
    )


def test_source_type_cookbook_and_the_old_name_still_reads():
    assert "Cookbook" in SOURCE_TYPES and "Recipe book" not in SOURCE_TYPES
    assert normalize_source_type("Recipe book") == "Cookbook"
    assert normalize_source_type("recipe BOOK") == "Cookbook"
    old = render_markdown(_recipe("Old Soup", {"Source type": "Website"})).replace("Website", "Recipe book")
    assert "| Source type | Recipe book |" in old
    assert validate_markdown(old) == []
    assert parse_markdown(old).info["Source type"] == "Cookbook"
    assert _normalize_column_value("Source type", "Recipe book") == "Cookbook"
    assert _normalize_column_value("Source type", "cookbook") == "Cookbook"


def test_store_accepts_the_old_source_type_and_saves_the_new_one(tmp_path):
    with open_store(tmp_path / "r.db") as store:
        assert store.add_markdown(render_markdown(_recipe("Bean Soup", {}))) == []
        store.update_info("bean-soup", {"Source type": "Recipe book", "Book": "Harbor Kitchen"})
        assert "| Source type | Cookbook |" in store.get_markdown("bean-soup")


def test_recipe_page_shows_one_cookbook_field(tmp_path):
    client, _, db = _client(tmp_path)
    with open_store(db) as store:
        for recipe in (
            _recipe("Bean Soup", {"Source type": "Cookbook", "Book": "Harbor Kitchen", "Cookbooks": "Harbor Kitchen"}),
            _recipe("Pea Soup", {"Source type": "Cookbook"}),
            _recipe("Corn Soup", {"Source type": "Website", "Cookbooks": "Weeknights"}),
        ):
            assert store.add_markdown(render_markdown(recipe)) == []
    info = client.get("/recipes/bean-soup").text.split('id="info"')[1].split("</details>")[0]
    assert "<th>Cookbook</th>" in info and "<td>Harbor Kitchen</td>" in info
    assert "<th>Book</th>" not in info and "<th>Cookbooks</th>" not in info
    info = client.get("/recipes/pea-soup").text.split('id="info"')[1].split("</details>")[0]
    assert "<th>Cookbook</th>" in info and "<td>Unknown</td>" in info
    info = client.get("/recipes/corn-soup").text.split('id="info"')[1].split("</details>")[0]
    assert "<th>Cookbooks</th>" in info and "<th>Cookbook</th>" not in info


def test_details_form_offers_cookbook_and_keeps_shared_by(tmp_path):
    client, token, db = _client(tmp_path)
    with open_store(db) as store:
        assert store.add_markdown(render_markdown(_recipe("Bean Soup", {}))) == []
    page = client.get("/recipes/bean-soup").text
    assert '<option value="Cookbook"' in page and "Recipe book" not in page
    assert 'name="capture_type"' in page
    posted = client.post("/recipes/bean-soup/details", follow_redirects=False, data={
        "csrf_token": token, "status": "Untested", "source_type": "Cookbook", "book": "Harbor Kitchen",
        "shared_by": "Jane Q. Doe", "capture_type": "Photo", "family": "", "creator": "",
    })
    assert posted.status_code == 303
    with open_store(db) as store:
        info = store.get("bean-soup").info
    assert info["Book"] == "Harbor Kitchen" and info["Shared by"] == "Jane Q. Doe"
    assert info["Capture type"] == "Photo"


def test_infer_category_uses_only_the_library_vocabulary():
    assert infer_category("Clam Chowder", ["Soup", "Dessert"]) == "Soup"
    assert infer_category("Clam Chowder", ["Soups & Stews", "Desserts"]) == "Soups & Stews"
    assert infer_category("Beef Stew", ["soup"]) == "soup"
    assert infer_category("Apple Pie", ["Soup", "Desserts"]) == "Desserts"
    assert infer_category("Clam Chowder", []) is None  # never invented
    assert infer_category("Clam Chowder", ["Dessert", "Main Dishes"]) is None
    assert infer_category("Mystery Bake Sale", ["Soup"]) is None


def test_inferred_category_never_overrides_one_already_there():
    with_cat = render_markdown(_recipe("Clam Chowder", {"Category": "Dinner"}))
    assert with_inferred_category(with_cat, ["Soup", "Dinner"]) == with_cat
    without = render_markdown(_recipe("Clam Chowder", {}))
    assert parse_markdown(with_inferred_category(without, ["Soup"])).info["Category"] == "Soup"


def test_import_fills_category_from_the_library(tmp_path):
    client, token, db = _client(tmp_path)
    with open_store(db) as store:
        assert store.add_markdown(render_markdown(_recipe("Tomato Soup", {"Category": "Soup"}))) == []
    page = client.post("/import", data={"csrf_token": token},
                       files=[("file", ("chowder.txt", CHOWDER.encode(), "text/plain"))])
    [markdown] = _markdowns(_fields(page.text))
    assert parse_markdown(markdown).info["Category"] == "Soup"


# --- 4. No origin warning; Capture type instead ---------------------------------


def test_capture_type_is_a_known_field_with_fixed_values():
    assert "Capture type" in INFO_FIELDS
    assert CAPTURE_TYPES == (
        "Photo", "Web page", "PDF", "Document", "Text", "Video", "Typed", "Other app file", "Zip import",
    )
    good = render_markdown(_recipe("Bean Soup", {"Capture type": "PDF"}))
    assert validate_markdown(good) == []
    bad = good.replace("| Capture type | PDF |", "| Capture type | Fax |")
    assert [p.code for p in validate_markdown(bad)] == ["BAD_CAPTURE_TYPE"]


def test_capture_type_from_the_file_name():
    assert capture_type("card.JPG") == "Photo"
    assert capture_type("menu.pdf") == "PDF"
    assert capture_type("letter.docx") == "Document"
    assert capture_type("page.html") == "Web page"
    assert capture_type("note.txt") == "Text"
    assert capture_type("") == "Text"
    assert capture_type("box.paprikarecipes") == "Other app file"


def test_pipeline_sets_capture_type_next_to_the_conversion_note(tmp_path):
    source = tmp_path / "chowder.txt"
    source.write_text(CHOWDER, encoding="utf-8")
    [(outcome, markdown)] = process_file_all(source, discover(), None, set(), "2026-12-10")
    assert outcome.kind == "converted"
    info = parse_markdown(markdown).info
    assert info["Capture type"] == "Text" and info["Conversion"]


def test_recipe_page_has_no_origin_warning_but_shows_capture_type(tmp_path):
    client, _, db = _client(tmp_path)
    with open_store(db) as store:
        recipe = _recipe("Bean Soup", {
            "Capture type": "Photo", "Import review": "Needs review",
            "Conversion": "Converted by the rule-based converter from a photo on 2026-12-10.",
        })
        assert store.add_markdown(render_markdown(recipe)) == []
    page = client.get("/recipes/bean-soup").text
    assert 'id="origin-box"' not in page
    assert "compare it with your original" not in page
    assert "Something may have changed" not in page
    assert "<th>Capture type</th>" in page and "<td>Photo</td>" in page
    listed = client.get("/?review=needs").text
    assert "Bean Soup" in listed  # the Needs review filter still works
