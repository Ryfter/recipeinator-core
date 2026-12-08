"""Tests for legacy .doc text output, headingless recipe cards, recipe-app exports, and tabbed headed ingredients."""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe, slug_id
from recipeinator.parse.raw import ParseResult, _parse_card, parse_raw
from recipeinator.pipeline import process_file, run_import
from recipeinator.plugins.converters.libreoffice_doc import LibreOfficeDoc
from recipeinator.plugins.registry import Registry
from recipeinator.report import REPORT_FILENAME
from recipeinator.validate import validate_markdown

_WORD4_RE = re.compile(r"[A-Za-z]{4,}")
_UNIT_ABBREVS = frozenset({"tbsp", "tsps", "tbsps", "pkgs", "pkts"})


def _render_and_validate(recipe: Recipe, recipe_id: str | None = None) -> str:
    rid = recipe_id or slug_id(recipe.title, set())
    recipe.recipe_id = rid
    recipe.info["Recipe ID"] = rid
    rendered = render_markdown(recipe)
    assert validate_markdown(rendered) == []
    return rendered


def _assert_all_long_words_present(input_text: str, rendered: str) -> None:
    rendered_low = rendered.lower()
    for line in input_text.splitlines():
        if not line.strip():
            continue
        for word in _WORD4_RE.findall(line):
            low = word.lower()
            if low in _UNIT_ABBREVS:
                continue
            assert low in rendered_low, f"Missing word {word!r} from rendered output"


# ---------------------------------------------------------------------------
# Part 1: LibreOffice .doc -> UTF-8 text converter edge cases
# ---------------------------------------------------------------------------


def test_libreoffice_doc_strips_bom_normalises_cr_and_preserves_tabs(
    tmp_path: Path,
) -> None:
    src = tmp_path / "card.doc"
    src.write_bytes(b"fake doc")

    def fake_run(argv: list[str]) -> None:
        outdir = Path(argv[argv.index("--outdir") + 1])
        out_txt = outdir / "card.txt"
        raw = "\ufeff  TITLE\tAlice Example\r\n1/2 c. flour\t1 t. salt\rBake.\r\n"
        out_txt.write_bytes(raw.encode("utf-8"))

    result = LibreOfficeDoc(run=fake_run).convert(src)
    assert result == "  TITLE\tAlice Example\n1/2 c. flour\t1 t. salt\nBake.\n"


def test_libreoffice_doc_stray_docx_does_not_count(tmp_path: Path) -> None:
    src = tmp_path / "stray.doc"
    src.write_bytes(b"fake doc")

    def fake_run(argv: list[str]) -> None:
        outdir = Path(argv[argv.index("--outdir") + 1])
        (outdir / "stray.docx").write_bytes(b"not a txt file")

    with pytest.raises(RuntimeError) as exc_info:
        LibreOfficeDoc(run=fake_run).convert(src)
    assert "stray.doc" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Part 2: Headingless recipe cards
# ---------------------------------------------------------------------------


def test_card_plum_crumble_example() -> None:
    text = """\
PLUM CRUMBLE\tAlice Example
(a family favorite)

6 med. plums\t1/2 c. flour
1/2 c. sugar\t3/4 c. brown sugar
cinnamon\t1/4 c. butter

Slice plums into a buttered dish.  Bake for 30 minutes at 350.

Frosting:
1/2 c. powdered sugar\t2 t. milk
Mix and spread.
"""
    res = parse_raw(text, "plum_crumble.doc")
    assert res.missing == []
    assert res.several_recipes is False
    assert res.recipe is not None
    recipe = res.recipe

    assert recipe.title == "Plum Crumble"
    assert recipe.info == {"Shared by": "Alice Example"}
    assert recipe.story == "(a family favorite)"
    assert recipe.ingredients == [
        Ingredient("6", None, "med. plums", None),
        Ingredient("1/2", "cup", "flour", None),
        Ingredient("1/2", "cup", "sugar", None),
        Ingredient("3/4", "cup", "brown sugar", None),
        Ingredient(None, None, "cinnamon", None),
        Ingredient("1/4", "cup", "butter", None),
        Ingredient("1/2", "cup", "powdered sugar", None),
        Ingredient("2", "tsp", "milk", None),
    ]
    assert recipe.ingredient_groups == {6: "Frosting"}
    assert recipe.instructions == [
        "Slice plums into a buttered dish. Bake for 30 minutes at 350.",
        "Mix and spread.",
    ]
    assert recipe.instruction_groups == {1: "Frosting"}
    assert recipe.notes is None

    rendered = _render_and_validate(recipe)
    _assert_all_long_words_present(text, rendered)


def test_card_title_untabbed_caps_split_and_small_words() -> None:
    text = """\
APPLE AND OAT BARS   Carol Example

2 c. oats\t1/2 c. brown sugar
1/2 c. butter\t3 apples

Press into pan and bake for 25 minutes.
"""
    res = parse_raw(text, "bars.doc")
    assert res.recipe is not None
    assert res.recipe.title == "Apple and Oat Bars"
    assert res.recipe.info == {"Shared by": "Carol Example"}
    rendered = _render_and_validate(res.recipe)
    _assert_all_long_words_present(text, rendered)


def test_card_title_untabbed_mixed_case_not_split() -> None:
    text = """\
Quick Oat Bars   Carol Example

2 c. oats\t1/2 c. brown sugar

Press into pan and bake for 25 minutes.
"""
    res = parse_raw(text, "bars.doc")
    assert res.recipe is not None
    assert res.recipe.title == "Quick Oat Bars Carol Example"
    assert res.recipe.info == {}
    rendered = _render_and_validate(res.recipe)
    _assert_all_long_words_present(text, rendered)


def test_card_title_all_caps_apostrophe_and_small_first_word() -> None:
    text = """\
THE BEST MOM'S PIE\tJ. R. Example

2 c. flour\t1/2 c. butter

Mix crust and bake until golden.
"""
    res = parse_raw(text, "pie.doc")
    assert res.recipe is not None
    assert res.recipe.title == "The Best Mom's Pie"
    assert res.recipe.info == {"Shared by": "J. R. Example"}
    rendered = _render_and_validate(res.recipe)
    _assert_all_long_words_present(text, rendered)


def test_card_title_missing_when_first_line_starts_with_amount() -> None:
    text = """\
2 c. flour\t1/2 c. sugar
1 egg\t1 c. milk

Whisk together and cook on a hot griddle.
"""
    res = parse_raw(text, "sunday_pancakes.doc")
    assert res.recipe is not None
    assert res.recipe.title == "sunday pancakes"
    assert res.recipe.info == {}
    assert len(res.recipe.ingredients) == 4
    assert res.recipe.instructions == ["Whisk together and cook on a hot griddle."]
    rendered = _render_and_validate(res.recipe)
    _assert_all_long_words_present(text, rendered)


def test_card_embedded_ingredients_and_adjacent_single_cell_lines() -> None:
    text = """\
SAVORY CASSEROLE\tDana Example

salt and pepper
1 lb. ground turkey\t1 c. rice
shredded mozzarella
1 egg 1/2 c. milk

Layer ingredients in a baking dish
and bake covered at 350 for 45 minutes.
"""
    res = parse_raw(text, "casserole.doc")
    assert res.recipe is not None
    assert res.recipe.title == "Savory Casserole"
    assert res.recipe.ingredients == [
        Ingredient(None, None, "salt and pepper", None),
        Ingredient("1", "lb", "ground turkey", None),
        Ingredient("1", "cup", "rice", None),
        Ingredient(None, None, "shredded mozzarella", None),
        Ingredient("1", None, "egg", None),
        Ingredient("1/2", "cup", "milk", None),
    ]
    assert res.recipe.instructions == [
        "Layer ingredients in a baking dish and bake covered at 350 for 45 minutes."
    ]
    rendered = _render_and_validate(res.recipe)
    _assert_all_long_words_present(text, rendered)


def test_card_step_lines_inside_ingredient_block_and_double_labels() -> None:
    text = """\
CORNBREAD MUFFINS

1 c. cornmeal\t1 c. flour
1/2 c. milk\t1 egg
Stir batter together until just combined in a bowl
and pour into greased muffin cups.

Optional:
Honey Butter:
1/4 c. butter\t2 T. honey
Whip butter and honey together until light and fluffy
and serve warm.
"""
    res = parse_raw(text, "cornbread.doc")
    assert res.recipe is not None
    assert res.recipe.title == "Cornbread Muffins"
    assert res.recipe.info == {}
    assert len(res.recipe.ingredients) == 6
    assert res.recipe.ingredient_groups == {4: "Honey Butter"}
    assert res.recipe.instructions == [
        "Stir batter together until just combined in a bowl and pour into greased muffin cups.",
        "Whip butter and honey together until light and fluffy and serve warm.",
    ]
    assert res.recipe.instruction_groups == {1: "Honey Butter"}
    assert res.recipe.notes == "Optional:"
    rendered = _render_and_validate(res.recipe)
    _assert_all_long_words_present(text, rendered)


def test_card_with_metadata_image_source_and_initials_contributor() -> None:
    text = """\
![](data:image/jpeg;base64,AAAA)

APPLE PIE   J. R. Example
Course Dessert
Main ingredient Apples

6 apples\t1 c. sugar
2 T. flour\t1 t. cinnamon

Fill crust and bake at 400 for 45 minutes.

Source https://example.com/apple-pie
"""
    res = parse_raw(text, "apple_pie.doc")
    assert res.recipe is not None
    assert res.recipe.title == "Apple Pie"
    assert res.recipe.info == {"Category": "Dessert", "Shared by": "J. R. Example"}
    assert res.recipe.notes == "Main ingredient: Apples"
    assert res.recipe.source_note == "https://example.com/apple-pie"
    _render_and_validate(res.recipe)


def test_card_no_blank_line_before_all_caps_second_card_and_non_recipe_two_headers() -> None:
    two_cards_tight = """\
FIRST SOUP\tAlice Example
2 c. broth\t1 c. peas
Simmer 10 minutes.
SECOND SOUP\tBob Example
2 c. broth\t1 c. corn
Simmer 15 minutes.
"""
    res = parse_raw(two_cards_tight, "tight.doc")
    assert res.recipe is None
    assert res.missing != []
    assert res.several_recipes is True

    prose_two_headers = """\
Our Trip\tAlice Example

We walked along the river and enjoyed the sun.

Day Two\tBob Example

We drove home through the hills.
"""
    res2 = parse_raw(prose_two_headers, "prose.doc")
    assert res2.recipe is None
    assert res2.missing == ["ingredients", "instructions"]
    assert res2.several_recipes is False


def test_card_amount_only_block_prose_only_label_and_trailing_orphan_label() -> None:
    text = """\
LAYERED BERRY TRIFLE\tEve Example

2 c. cream\t1/4 c. sugar

Whip cream and sugar to soft peaks.

Berry Layer:
2 c. strawberries
1 c. blueberries

Assembly:
Spoon cream and berries into bowls.

Garnish:
"""
    res = parse_raw(text, "trifle.doc")
    assert res.recipe is not None
    assert res.recipe.ingredients == [
        Ingredient("2", "cup", "cream", None),
        Ingredient("1/4", "cup", "sugar", None),
        Ingredient("2", "cup", "strawberries", None),
        Ingredient("1", "cup", "blueberries", None),
    ]
    assert res.recipe.ingredient_groups == {2: "Berry Layer"}
    assert res.recipe.instructions == [
        "Whip cream and sugar to soft peaks.",
        "Spoon cream and berries into bowls.",
    ]
    assert res.recipe.instruction_groups == {1: "Assembly"}
    assert res.recipe.notes == "Garnish:"
    rendered = _render_and_validate(res.recipe)
    _assert_all_long_words_present(text, rendered)


def test_card_cheddar_cheese_green_onions_not_card_header() -> None:
    text = """\
BAKED POTATOES\tFrank Example

4 baking potatoes\t1/4 c. butter
Cheddar Cheese\tGreen Onions

Bake potatoes at 400 until tender, then top and serve.
"""
    res = parse_raw(text, "potatoes.doc")
    assert res.several_recipes is False
    assert res.recipe is not None
    assert [i.name for i in res.recipe.ingredients] == [
        "baking potatoes",
        "butter",
        "Cheddar Cheese",
        "Green Onions",
    ]
    rendered = _render_and_validate(res.recipe)
    _assert_all_long_words_present(text, rendered)


def test_card_prose_article_falls_back_to_missing() -> None:
    text = """\
Our Trip\tJane Doe

We visited the coast and watched the sunset over the water.

The next morning we walked to the bakery and bought fresh bread.
"""
    res = parse_raw(text, "trip.doc")
    assert res.recipe is None
    assert res.missing == ["ingredients", "instructions"]
    assert res.several_recipes is False


def test_card_no_steps_falls_back_to_missing() -> None:
    text = """\
GROCERY LIST\tAlice Example

2 c. flour\t1 c. sugar
1 lb. butter\t3 eggs
"""
    res = parse_raw(text, "groceries.doc")
    assert res.recipe is None
    assert res.missing == ["ingredients", "instructions"]
    assert res.several_recipes is False


def test_parse_card_callable_directly_with_two_args() -> None:
    lines = [
        "OATMEAL COOKIES\tGrace Example",
        "",
        "1 c. oats\t1/2 c. flour",
        "",
        "Mix and bake at 350 for 10 minutes.",
    ]
    res = _parse_card(lines, "cookies.doc")
    assert isinstance(res, ParseResult)
    assert res.recipe is not None
    assert res.recipe.title == "Oatmeal Cookies"
    assert res.recipe.info == {"Shared by": "Grace Example"}


# ---------------------------------------------------------------------------
# Part 2: Several cards in one file + pipeline integration
# ---------------------------------------------------------------------------


def test_several_cards_all_caps_second_header() -> None:
    text = """\
PLUM CRUMBLE\tAlice Example

6 med. plums\t1/2 c. flour
1/2 c. sugar\t1/4 c. butter

Bake at 350 for 30 minutes.

APPLE CRISP\tBob Example

4 med. apples\t1 c. oats
1/2 c. brown sugar\t1/4 c. butter

Bake at 350 for 40 minutes.
"""
    res = parse_raw(text, "two.doc")
    assert res.recipe is None
    assert res.missing != []
    assert res.several_recipes is True


def test_several_cards_title_case_second_header_after_step() -> None:
    text = """\
Plum Crumble\tAlice Example

6 med. plums\t1/2 c. flour

Bake at 350 for 30 minutes.

Apple Crisp\tBob Example

4 med. apples\t1 c. oats

Bake at 350 for 40 minutes.
"""
    res = parse_raw(text, "two_title.doc")
    assert res.recipe is None
    assert res.missing != []
    assert res.several_recipes is True


def test_pipeline_several_recipes_fails_without_calling_ai(tmp_path: Path) -> None:
    class StubDocConverter:
        name = "stub_doc"
        extensions = (".doc",)

        def available(self) -> bool:
            return True

        def convert(self, path: Path) -> str:
            return path.read_text(encoding="utf-8")

    ai_called = False

    class ForbiddenAi:
        name = "forbidden"

        def available(self) -> bool:
            return True

        def complete(self, prompt: str) -> str:
            nonlocal ai_called
            ai_called = True
            return "{}"

    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    two_doc = in_dir / "two.doc"
    two_doc.write_text(
        "PLUM CRUMBLE\tAlice Example\n\n"
        "6 med. plums\t1/2 c. flour\n\n"
        "Bake at 350.\n\n"
        "APPLE CRISP\tBob Example\n\n"
        "4 apples\t1 c. oats\n\n"
        "Bake at 350.\n",
        encoding="utf-8",
    )

    registry = Registry()
    registry.register(StubDocConverter())
    outcome, md = process_file(two_doc, registry, ForbiddenAi(), set(), "2026-01-01")
    assert outcome.kind == "failed"
    assert outcome.detail == "several recipes in one file"
    assert md is None
    assert ai_called is False

    report = run_import(in_dir, out_dir, registry, ForbiddenAi(), today="2026-01-01")
    assert ai_called is False
    report_text = (out_dir / REPORT_FILENAME).read_text(encoding="utf-8")
    assert len(report.outcomes) == 2
    assert [o.kind for o in report.outcomes] == ["converted", "converted"]
    assert [o.recipe_id for o in report.outcomes] == ["plum-crumble", "apple-crisp"]
    assert (out_dir / "recipes" / "plum-crumble.md").is_file()
    assert (out_dir / "recipes" / "apple-crisp.md").is_file()
    assert "- Files: 1" in report_text
    assert "- Converted: 2" in report_text
    assert "- two.doc -> plum-crumble, apple-crisp" in report_text


# ---------------------------------------------------------------------------
# Part 3: Recipe-app Word exports (pre-pass)
# ---------------------------------------------------------------------------


def test_app_export_honey_oat_muffins_example() -> None:
    text = """\
![](data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD)

Honey Oat Muffins

Course Breakfast

Main ingredient Oats

Servings Makes 6

## Ingredients

- 2 cups oats
- 1 cup milk

## Directions

1. Mix.
2. Bake 20 minutes.

Source https://example.com/honey-oat-muffins
"""
    res = parse_raw(text, "honey oat muffins.docx")
    assert res.missing == []
    assert res.recipe is not None
    recipe = res.recipe

    assert recipe.title == "Honey Oat Muffins"
    assert slug_id(recipe.title, set()) == "honey-oat-muffins"
    assert recipe.info == {"Category": "Breakfast", "Servings": "Makes 6"}
    assert recipe.notes == "Main ingredient: Oats"
    assert recipe.source_note == "https://example.com/honey-oat-muffins"
    assert recipe.instructions == ["Mix.", "Bake 20 minutes."]
    assert recipe.story is None
    _render_and_validate(recipe)


def test_app_export_metadata_on_line_one_uses_filename_for_title() -> None:
    text = """\
![](data:image/png;base64,iVBORw0KGgo)

Course Dessert

A light summer treat.

## Ingredients
- 2 cups berries

## Directions
1. Chill and serve.
"""
    res = parse_raw(text, "summer_berry_bowl.docx")
    assert res.recipe is not None
    assert res.recipe.title == "summer berry bowl"
    assert res.recipe.info == {"Category": "Dessert"}
    assert res.recipe.story == "A light summer treat."
    _render_and_validate(res.recipe)


def test_app_export_all_metadata_keys_duplicates_notes_and_multiple_sources() -> None:
    text = """\
**Source:** https://example.com/one

Lemon Pasta

**Course:** Dinner
Category Pasta
Cuisine Italian
Serves 4
Yield: 4 bowls
Prep time: 10 min
Cook time 15 min
Total time: 25 min
Difficulty: Easy
Main ingredient: Pasta

## Ingredients
- 1 lb pasta
- 1 lemon ![icon](inline.png)

## Directions
1. Boil pasta.
2. Toss with lemon.
Source https://example.com/two

## Notes
Great with herbs.
"""
    res = parse_raw(text, "lemon_pasta.docx")
    assert res.recipe is not None
    recipe = res.recipe

    assert recipe.title == "Lemon Pasta"
    assert recipe.info == {
        "Category": "Dinner",
        "Cuisine": "Italian",
        "Servings": "4",
        "Prep time": "10 min",
        "Cook time": "15 min",
        "Total time": "25 min",
        "Difficulty": "Easy",
    }
    assert recipe.notes == (
        "Category: Pasta\n"
        "Yield: 4 bowls\n"
        "Main ingredient: Pasta\n\n"
        "Great with herbs."
    )
    assert recipe.source_note == "https://example.com/one https://example.com/two"
    assert recipe.ingredients == [
        Ingredient("1", "lb", "pasta", None),
        Ingredient("1", None, "lemon", None),
    ]
    assert recipe.instructions == ["Boil pasta.", "Toss with lemon."]
    _render_and_validate(recipe)


def test_app_export_metadata_rejects_sentence_tab_and_overlong_values() -> None:
    overlong = "a" * 61
    text = f"""\
Check Metadata Limits

Course: Breakfast.
Cuisine: Italian!
Difficulty: Easy?
Servings: 4\t6
Category: {overlong}

## Ingredients
- 1 cup oats

## Directions
1. Cook.
"""
    res = parse_raw(text, "limits.docx")
    assert res.recipe is not None
    assert res.recipe.info == {}
    assert res.recipe.story is not None
    assert "Course: Breakfast." in res.recipe.story
    assert overlong in res.recipe.story


def test_headed_title_not_title_cased() -> None:
    text = """\
GRANDMA'S CHILI

## Ingredients
- 1 lb beef

## Directions
1. Simmer.
"""
    res = parse_raw(text, "chili.txt")
    assert res.recipe is not None
    assert res.recipe.title == "GRANDMA'S CHILI"


# ---------------------------------------------------------------------------
# Added requirement: Tabbed lines inside a headed ingredients section
# ---------------------------------------------------------------------------


def test_headed_ingredients_tabbed_two_ingredients_per_row() -> None:
    text = """\
Savory Soup

## Ingredients
1 c. broth\t1 t. salt
2 T. butter\t\t1/2 c. onion, diced
- 1 c. carrots\t- 1/2 t. thyme

## Directions
1. Simmer all ingredients for 30 minutes.
"""
    res = parse_raw(text, "soup.doc")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients == [
        Ingredient("1", "cup", "broth", None),
        Ingredient("1", "tsp", "salt", None),
        Ingredient("2", "tbsp", "butter", None),
        Ingredient("1/2", "cup", "onion", "diced"),
        Ingredient("1", "cup", "carrots", None),
        Ingredient("1/2", "tsp", "thyme", None),
    ]
    _render_and_validate(res.recipe)


def test_headed_ingredients_tabbed_amount_or_amount_unit_joins_one_ingredient() -> None:
    text = """\
Simple Bread

## Ingredients
2\tcups\tflour
1/2\tc.\tsugar
1 t.\tsalt
1 T.\tbutter, melted
1 (15 oz) can\ttomatoes

## Directions
1. Mix and bake.
"""
    res = parse_raw(text, "bread.doc")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients == [
        Ingredient("2", "cups", "flour", None),
        Ingredient("1/2", "cup", "sugar", None),
        Ingredient("1", "tsp", "salt", None),
        Ingredient("1", "tbsp", "butter", "melted"),
        Ingredient("1 (15 oz)", "can", "tomatoes", None),
    ]
    _render_and_validate(res.recipe)


# ---------------------------------------------------------------------------
# Performance: linear-time parsing on 40,000-character lines
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "adversarial_line",
    [
        "![" * 20_000,
        "![alt](" * 5_800,
        "![](data:image/jpeg;base64," + "A" * 40_000 + ")",
        "Source" + " " * 40_000 + "https://example.com",
        "Source" + " " * 40_000 + "not-a-url",
        "Course" + " " * 40_000 + "Breakfast.",
        "A" * 40_000 + ":",
        "A " * 20_000 + "Carol Example",
        "1/2 c. flour\t" + "x" * 40_000,
    ],
)
def test_linear_time_on_40k_char_lines(adversarial_line: str) -> None:
    doc = (
        f"SPEED CARD\tAlice Example\n\n"
        f"{adversarial_line}\n\n"
        f"1 c. flour\t1/2 c. sugar\n\n"
        f"Mix and bake at 350.\n"
    )
    start = time.monotonic()
    parse_raw(doc, "speed.doc")
    elapsed = time.monotonic() - start
    assert elapsed < 0.5, f"Took {elapsed:.3f}s on 40k-char line"
