"""Tests for batch 2: multi-card splitting, label shapes, untabbed cards, heading variants, and folder category."""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from recipeinator.cli import main as cli_main
from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import Ingredient, Recipe, slug_id
from recipeinator.parse.raw import _parse_card, parse_raw, split_cards
from recipeinator.pipeline import process_file, process_file_all, run_import
from recipeinator.plugins.ai import PromptFile
from recipeinator.plugins.registry import Registry
from recipeinator.report import REPORT_FILENAME, Outcome, Report, render_report
from recipeinator.validate import validate_markdown


class _StubConverter:
    def __init__(self, extensions: tuple[str, ...] = (".doc", ".txt")) -> None:
        self.name = "stub"
        self.extensions = extensions

    def available(self) -> bool:
        return True

    def convert(self, path: Path) -> str:
        return path.read_text(encoding="utf-8")


class _StubAi:
    def __init__(self, reply: str = "{}") -> None:
        self.name = "stub-ai"
        self._reply = reply
        self.prompts: list[str] = []

    def available(self) -> bool:
        return True

    def complete(self, prompt: str, *, images: Sequence[Path] = ()) -> str:
        self.prompts.append(prompt)
        return self._reply


def _stub_registry() -> Registry:
    reg = Registry()
    reg.register(_StubConverter())
    return reg


def _render_and_validate(recipe: Recipe) -> str:
    rid = slug_id(recipe.title, set())
    recipe.recipe_id = rid
    recipe.info["Recipe ID"] = rid
    md = render_markdown(recipe)
    assert validate_markdown(md) == []
    return md


# ---------------------------------------------------------------------------
# Part 1: split_cards, process_file_all, duplicates, report, CLI
# ---------------------------------------------------------------------------


def test_split_cards_unchanged_for_empty_single_headed_and_narrative() -> None:
    assert split_cards("") == [""]

    single = (
        "PLUM CRUMBLE\tAlice Example\n\n"
        "6 med. plums\t1/2 c. flour\n\n"
        "Bake at 350 for 30 minutes.\n"
    )
    assert parse_raw(single, "one.doc").several_recipes is False
    assert split_cards(single) == [single]

    headed = (
        "Berry Tart\n\n"
        "## Ingredients\n"
        "- 1 cup flour\n\n"
        "## Directions\n"
        "1. Mix and bake.\n"
    )
    assert parse_raw(headed, "headed.txt").several_recipes is False
    assert split_cards(headed) == [headed]

    narrative = (
        "Our Trip\tAlice Example\n\n"
        "We walked along the coast.\n\n"
        "Day Two\tBob Example\n\n"
        "We drove home.\n"
    )
    assert parse_raw(narrative, "trip.doc").several_recipes is False
    assert split_cards(narrative) == [narrative]


def test_split_cards_contiguous_slices_and_parenthetical_story() -> None:
    text = (
        "PLUM CRUMBLE\tAlice Example\n"
        "(Great warm)\n\n"
        "6 med. plums\t1/2 c. flour\n"
        "1/2 c. sugar\t1/4 c. butter\n\n"
        "Bake at 350 for 30 minutes.\n\n"
        "APPLE CRISP\tBob Example\n"
        "(Make day before serving)\n\n"
        "4 med. apples\t1 c. oats\n"
        "1/2 c. brown sugar\t1/4 c. butter\n\n"
        "Bake at 375 for 40 minutes.\n\n"
        "Pear Tart\tCarol Example\n"
        "(Make day before serving)\n"
        "3 med. pears\t1 c. flour\n"
        "1/2 c. sugar\t1/4 c. butter\n\n"
        "Bake at 400 for 25 minutes.\n"
    )
    assert parse_raw(text, "three.doc").several_recipes is True
    chunks = split_cards(text)
    assert len(chunks) == 3
    assert [ln for c in chunks for ln in c.splitlines()] == text.splitlines()
    assert chunks[0].startswith("PLUM CRUMBLE\tAlice Example")
    assert chunks[1].startswith("APPLE CRISP\tBob Example")
    assert chunks[2].startswith("Pear Tart\tCarol Example")

    parsed = [parse_raw(c, "three.doc") for c in chunks]
    assert all(r.missing == [] and r.recipe is not None for r in parsed)
    assert [r.recipe.title for r in parsed if r.recipe] == [
        "Plum Crumble",
        "Apple Crisp",
        "Pear Tart",
    ]
    assert parsed[0].recipe is not None and parsed[0].recipe.story == "(Great warm)"
    assert parsed[1].recipe is not None and parsed[1].recipe.story == "(Make day before serving)"
    assert parsed[2].recipe is not None and parsed[2].recipe.story == "(Make day before serving)"


def test_split_cards_with_nbsp_and_leading_image_preserves_original_lines() -> None:
    text = (
        "![](data:image/png;base64,AAAA)\n\n"
        "FIRST\xa0SOUP\tAlice Example\n"
        "2 c. broth\t1 c. peas\n"
        "Simmer 10 minutes.\n"
        "SECOND\xa0SOUP\tBob Example\n"
        "2 c. broth\t1 c. corn\n"
        "Simmer 15 minutes."
    )
    assert parse_raw(text, "soups.doc").several_recipes is True
    chunks = split_cards(text)
    assert len(chunks) == 2
    assert [ln for c in chunks for ln in c.splitlines()] == text.splitlines()
    assert chunks[1].startswith("SECOND\xa0SOUP\tBob Example")


def test_process_file_rejects_multi_card_without_changing_taken_ids_or_calling_ai(
    tmp_path: Path,
) -> None:
    src = tmp_path / "two.doc"
    src.write_text(
        "PLUM CRUMBLE\tAlice Example\n\n"
        "6 med. plums\t1/2 c. flour\n\n"
        "Bake at 350.\n\n"
        "BAD CARD\tBob Example\n\n"
        "Only prose here.\n",
        encoding="utf-8",
    )
    ai = _StubAi()
    taken = {"existing-id"}
    outcome, md = process_file(src, _stub_registry(), ai, taken, "2026-05-01")
    assert outcome == Outcome(src, "failed", None, [], "several recipes in one file")
    assert md is None
    assert taken == {"existing-id"}
    assert ai.prompts == []


def test_process_file_all_preserves_siblings_and_scopes_ai_and_prompt_file(
    tmp_path: Path,
) -> None:
    src = tmp_path / "mixed.doc"
    original_text = (
        "PLUM CRUMBLE\tAlice Example\n\n"
        "6 med. plums\t1/2 c. flour\n\n"
        "Bake at 350.\n\n"
        "PEAR CRISP\tBob Example\n\n"
        "Toss 4 sliced pears with 1 cup oats and bake until bubbling.\n"
    )
    src.write_text(original_text, encoding="utf-8")

    # 1. Without AI
    taken1: set[str] = set()
    res_no_ai = process_file_all(src, _stub_registry(), None, taken1, "2026-05-01")
    assert len(res_no_ai) == 2
    assert res_no_ai[0][0] == Outcome(src, "converted", "plum-crumble", [], "")
    assert res_no_ai[0][1] is not None
    assert res_no_ai[1][0] == Outcome(
        src, "awaiting_ai", None, [], "card 2 of 2: missing: ingredients, instructions"
    )
    assert res_no_ai[1][1] is None
    assert taken1 == {"plum-crumble"}

    # 2. With PromptFile: writes a prompt containing ONLY card 2's text
    out_prompt = tmp_path / "out_prompt"
    pf = PromptFile(out_prompt)
    taken2: set[str] = set()
    res_pf = process_file_all(src, _stub_registry(), pf, taken2, "2026-05-01")
    assert res_pf[0][0].kind == "converted"
    assert res_pf[1][0].kind == "awaiting_ai"
    assert res_pf[1][0].detail.startswith("card 2 of 2: needs manual step: ")
    prompt_files = list((out_prompt / "prompts").glob("*.md"))
    assert len(prompt_files) == 1
    prompt_text = prompt_files[0].read_text(encoding="utf-8")
    assert "PEAR CRISP" in prompt_text
    assert "PLUM CRUMBLE" not in prompt_text

    # 3. With AI returning valid JSON for card 2
    ai_reply = json.dumps(
        {
            "title": "Pear Crisp",
            "ingredients": [
                {"amount": "4", "unit": None, "name": "pears", "preparation": "sliced"},
                {"amount": "1", "unit": "cup", "name": "oats", "preparation": None},
            ],
            "instructions": ["Toss pears with oats and bake until bubbling."],
        }
    )
    ai = _StubAi(ai_reply)
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    (in_dir / "mixed.doc").write_text(original_text, encoding="utf-8")

    report = run_import(in_dir, out_dir, _stub_registry(), ai, today="2026-05-01")
    assert len(ai.prompts) == 1
    assert "PEAR CRISP" in ai.prompts[0]
    assert "PLUM CRUMBLE" not in ai.prompts[0]
    assert len(report.outcomes) == 2
    report_text = (out_dir / REPORT_FILENAME).read_text(encoding="utf-8")
    assert "- Files: 1" in report_text
    assert "- Converted: 2" in report_text
    assert "- mixed.doc -> plum-crumble, pear-crisp (ai_structured)" in report_text
    assert src.read_text(encoding="utf-8") == original_text


def test_same_file_variants_not_duplicates_but_cross_file_group_kept_whole(
    tmp_path: Path,
) -> None:
    variants_text = (
        "PLUM CRUMBLE\tAlice Example\n\n"
        "6 med. plums\t1/2 c. flour\n\n"
        "Bake at 350 for 30 minutes.\n\n"
        "PLUM CRUMBLE\tBob Example\n\n"
        "8 med. plums\t1 c. oats\n\n"
        "Bake at 375 for 35 minutes.\n"
    )

    # Case A: only variants.doc -> NOT duplicates
    in_a = tmp_path / "in_a"
    out_a = tmp_path / "out_a"
    in_a.mkdir()
    (in_a / "variants.doc").write_text(variants_text, encoding="utf-8")

    rep_a = run_import(in_a, out_a, _stub_registry(), None, today="2026-05-01")
    assert [o.recipe_id for o in rep_a.outcomes] == ["plum-crumble", "plum-crumble-2"]
    assert all(o.flags == [] for o in rep_a.outcomes)
    assert rep_a.duplicates == []
    assert rep_a.duplicate_ids == []
    text_a = (out_a / REPORT_FILENAME).read_text(encoding="utf-8")
    assert "- Files: 1" in text_a
    assert "- Converted: 2" in text_a
    assert "- Duplicate groups: 0" in text_a
    assert "- variants.doc -> plum-crumble, plum-crumble-2" in text_a

    # Case B: variants.doc + other.doc with same title -> group of 3 kept whole
    in_b = tmp_path / "in_b"
    out_b = tmp_path / "out_b"
    in_b.mkdir()
    (in_b / "other.doc").write_text(
        "PLUM CRUMBLE\tCarol Example\n\n"
        "5 med. plums\t1/2 c. sugar\n\n"
        "Bake at 350.\n",
        encoding="utf-8",
    )
    (in_b / "variants.doc").write_text(variants_text, encoding="utf-8")

    rep_b = run_import(in_b, out_b, _stub_registry(), None, today="2026-05-01")
    assert [o.recipe_id for o in rep_b.outcomes] == [
        "plum-crumble",
        "plum-crumble-2",
        "plum-crumble-3",
    ]
    assert all("duplicate" in o.flags for o in rep_b.outcomes)
    assert rep_b.duplicates == [[Path("other.doc"), Path("variants.doc"), Path("variants.doc")]]
    assert rep_b.duplicate_ids == [["plum-crumble", "plum-crumble-2", "plum-crumble-3"]]
    text_b = (out_b / REPORT_FILENAME).read_text(encoding="utf-8")
    assert "- Files: 2" in text_b
    assert "- Converted: 3" in text_b
    assert "- Duplicate groups: 1" in text_b
    assert "## Duplicates (1)\n\n- plum-crumble, plum-crumble-2, plum-crumble-3" in text_b
    assert (
        "- variants.doc -> plum-crumble-2 (duplicate), plum-crumble-3 (duplicate)"
        in text_b
    )


def test_cli_summary_counts_distinct_files_for_multi_card(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    (in_dir / "two.txt").write_text(
        "PLUM CRUMBLE\tAlice Example\n\n"
        "6 med. plums\t1/2 c. flour\n\n"
        "Bake at 350.\n\n"
        "APPLE CRISP\tBob Example\n\n"
        "4 apples\t1 c. oats\n\n"
        "Bake at 350.\n",
        encoding="utf-8",
    )

    code = cli_main(["import", str(in_dir), str(out_dir)])
    captured = capsys.readouterr()
    assert code == 0
    assert "Files: 1" in captured.out.splitlines()
    assert "Converted: 2" in captured.out.splitlines()


def test_hand_built_report_without_duplicate_ids_falls_back() -> None:
    report = Report(
        outcomes=[
            Outcome(Path("a.txt"), "converted", "soup-a", ["duplicate"], ""),
            Outcome(Path("b.txt"), "converted", "soup-b", ["duplicate"], ""),
        ],
        duplicates=[[Path("a.txt"), Path("b.txt")]],
    )
    rendered = render_report(report)
    assert "## Duplicates (1)\n\n- soup-a, soup-b" in rendered


# ---------------------------------------------------------------------------
# Part 2: Sub-recipe label shapes (semicolon and italics)
# ---------------------------------------------------------------------------


def test_label_shapes_in_card_mode() -> None:
    text = """\
LAYERED FUDGE\tAlice Example

2 c. sugar\t1/2 c. milk
2 T. butter\t1/4 c. cocoa

Boil for 5 minutes.
Remove from heat and add;

*Alice Additions:*
1 t. vanilla\t1/2 c. walnuts
Beat until glossy.

Filling;
1/2 c. marshmallow creme\t1/4 c. cream
Swirl in gently.
"""
    res = parse_raw(text, "fudge.doc")
    assert res.missing == []
    assert res.recipe is not None
    recipe = res.recipe
    assert recipe.ingredient_groups == {4: "Alice Additions", 6: "Filling"}
    assert recipe.instruction_groups == {1: "Alice Additions", 2: "Filling"}
    assert "Remove from heat and add;" in recipe.instructions[0]
    _render_and_validate(recipe)


def test_semicolon_line_never_adjacent_short_ingredient_in_card_mode() -> None:
    text = """\
QUICK SAUCE\tAlice Example

2 T. butter\t2 T. flour
Remove from heat and add;
1 c. milk\t1/2 t. salt
Whisk until smooth.
"""
    res = parse_raw(text, "sauce.doc")
    assert res.missing == []
    assert res.recipe is not None
    assert all("Remove from heat" not in ing.name for ing in res.recipe.ingredients)
    assert res.recipe.instructions[0] == "Remove from heat and add;"
    assert res.recipe.instructions[1] == "Whisk until smooth."
    _render_and_validate(res.recipe)


def test_label_shapes_in_headed_ingredients_and_instructions() -> None:
    text = """\
Spiced Cake

## Ingredients
- 2 cups flour
- 1 cup sugar
Remove from heat and add;
- 1 tsp vanilla
*Alice Additions:*
- 1/2 cup pecans
_Glaze;_
- 1/2 cup powdered sugar

## Directions
1. Mix dry ingredients.
_For the glaze;_
2. Whisk sugar with milk.
*Alice Additions:*
3. Fold in pecans.
Filling;
4. Spread between layers.
Remove from heat and add;
5. Serve warm.
"""
    res = parse_raw(text, "cake.txt")
    assert res.missing == []
    assert res.recipe is not None
    recipe = res.recipe
    assert recipe.ingredient_groups == {
        2: "Remove from heat and add",
        3: "Alice Additions",
        4: "Glaze",
    }
    assert recipe.instruction_groups == {
        1: "For the glaze",
        2: "Alice Additions",
        3: "Filling",
    }
    assert any("Remove from heat and add;" in step for step in recipe.instructions)
    _render_and_validate(recipe)


# ---------------------------------------------------------------------------
# Part 3: Headingless lists without tabs (card mode)
# ---------------------------------------------------------------------------


def test_card_title_split_on_four_spaces_preserves_mixed_case_and_keeps_three_unsplit() -> None:
    text4 = """\
Quick Oat Bars    Carol Example

2 c. oats
1/2 c. brown sugar
1/2 c. butter

Press into pan and bake for 25 minutes.
"""
    res4 = parse_raw(text4, "bars4.doc")
    assert res4.recipe is not None
    assert res4.recipe.title == "Quick Oat Bars"
    assert res4.recipe.info == {"Shared by": "Carol Example"}
    _render_and_validate(res4.recipe)

    text3 = """\
Quick Oat Bars   Carol Example

2 c. oats
1/2 c. brown sugar
1/2 c. butter

Press into pan and bake for 25 minutes.
"""
    res3 = parse_raw(text3, "bars3.doc")
    assert res3.recipe is not None
    assert res3.recipe.title == "Quick Oat Bars Carol Example"
    assert res3.recipe.info == {}

    # Left part is an amount line -> do not split title/contributor
    text_amt = """\
2 c. oats    Carol Example
1/2 c. brown sugar
1/2 c. butter

Press into pan and bake.
"""
    res_amt = parse_raw(text_amt, "oat_bars.doc")
    assert res_amt.recipe is not None
    assert res_amt.recipe.title == "oat bars"
    assert res_amt.recipe.info == {}


def test_untabbed_card_amount_run_trailing_short_lines_plus_marker_and_numbered_prose() -> None:
    text = """\
ROASTED CARROTS    Dana Example

2 lb. carrots
2 T. olive oil
1 t. salt
Pepper to taste
+paprika

1. Toss carrots with oil, salt, pepper,
and paprika in a large bowl.
2) Spread on a baking sheet and roast at 400 for 25 minutes.
"""
    res = parse_raw(text, "carrots.doc")
    assert res.missing == []
    assert res.recipe is not None
    recipe = res.recipe
    assert recipe.title == "Roasted Carrots"
    assert recipe.info == {"Shared by": "Dana Example"}
    assert recipe.ingredients == [
        Ingredient("2", "lb", "carrots", None),
        Ingredient("2", "tbsp", "olive oil", None),
        Ingredient("1", "tsp", "salt", None),
        Ingredient(None, None, "Pepper to taste", None),
        Ingredient(None, None, "paprika", None),
    ]
    assert recipe.instructions == [
        "Toss carrots with oil, salt, pepper, and paprika in a large bowl.",
        "Spread on a baking sheet and roast at 400 for 25 minutes.",
    ]
    _render_and_validate(recipe)


def test_untabbed_card_trailing_short_lines_as_separate_one_line_blocks() -> None:
    text = """\
Spiced Soup

4 c. broth

2 c. squash

1/2 c. cream

Pepper to taste

+paprika

Simmer until tender and blend until smooth.
"""
    res = parse_raw(text, "soup.doc")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients == [
        Ingredient("4", "cup", "broth", None),
        Ingredient("2", "cup", "squash", None),
        Ingredient("1/2", "cup", "cream", None),
        Ingredient(None, None, "Pepper to taste", None),
        Ingredient(None, None, "paprika", None),
    ]
    assert res.recipe.instructions == ["Simmer until tender and blend until smooth."]
    _render_and_validate(res.recipe)


def test_narrative_texts_and_numbered_only_and_tabbed_step_cells_stay_missing() -> None:
    two_lines_narrative = """\
Garden Notes

2 rows of beans
3 tomato plants

We watered them every morning and harvested baskets all summer.
"""
    res1 = parse_raw(two_lines_narrative, "garden.doc")
    assert res1.recipe is None
    assert res1.missing == ["ingredients", "instructions"]

    sentence_lines = """\
Summer Story

3 cousins came along and we swam every day.
2 aunts brought picnic baskets to the lake.
4 boats drifted past the wooden pier.

Everyone went home tired and happy.
"""
    res2 = parse_raw(sentence_lines, "story.doc")
    assert res2.recipe is None
    assert res2.missing == ["ingredients", "instructions"]

    numbered_only = """\
Quick Steps

1. Melt butter in a skillet.
2. Add onions and cook 5 minutes.
3. Season and serve warm.
"""
    res3 = parse_raw(numbered_only, "steps_only.doc")
    assert res3.recipe is None
    assert res3.missing == ["ingredients", "instructions"]

    tabbed_steps = """\
OATMEAL\tEve Example

1. Bring to boil\t1 1/2 c. water
2. Stir in oats\t1 c. oats

Simmer for 5 minutes.
"""
    assert _parse_card(tabbed_steps.splitlines(), "oatmeal.doc") is None
    res4 = parse_raw(tabbed_steps, "oatmeal.doc")
    assert res4.recipe is None
    assert res4.missing == ["ingredients", "instructions"]


# ---------------------------------------------------------------------------
# Part 4: Heading variants in headed documents
# ---------------------------------------------------------------------------


def test_inline_directions_and_preamble_amount_run_and_comments_and_www_source() -> None:
    text = """\
Golden Fried Onions

A favorite burger topping.

2 large onions
2 T. butter
1/2 t. salt
Pepper to taste
+paprika

**Directions:** Fry the onions slowly in butter until deep golden brown.
Season with salt, pepper, and paprika.

Comments: Great on burgers and baked potatoes.
Source www.example.com/fried-onions
"""
    res = parse_raw(text, "onions.doc")
    assert res.missing == []
    assert res.recipe is not None
    recipe = res.recipe
    assert recipe.title == "Golden Fried Onions"
    assert recipe.story == "A favorite burger topping."
    assert len(recipe.ingredients) == 5
    assert recipe.ingredients[-1] == Ingredient(None, None, "paprika", None)
    assert recipe.instructions == [
        "Fry the onions slowly in butter until deep golden brown.",
        "Season with salt, pepper, and paprika.",
    ]
    assert recipe.notes == "Great on burgers and baked potatoes."
    assert recipe.source_note == "www.example.com/fried-onions"
    _render_and_validate(recipe)


def test_inline_directions_does_not_break_labelled_heading() -> None:
    text = """\
Apple Pie

## Ingredients
- 2 cups flour
- 4 apples

Directions For The Crust
1. Cut butter into flour.
2. Chill 30 minutes.
"""
    res = parse_raw(text, "pie.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.instruction_groups == {0: "For The Crust"}
    assert res.recipe.instructions == ["Cut butter into flour.", "Chill 30 minutes."]


def test_preamble_with_fewer_than_two_amount_lines_keeps_missing_ingredients() -> None:
    text = """\
Short Note

1 pot is all you need

## Directions
1. Boil water.
"""
    res = parse_raw(text, "short.txt")
    assert res.recipe is None
    assert res.missing == ["ingredients"]


def test_ingredients_heading_without_instructions_heading_splits_trailing_prose() -> None:
    text = """\
Skillet Corn

## Ingredients
- 2 cups corn
- 2 tbsp butter
- 1/2 tsp salt

Melt butter in a skillet over medium heat.
Add corn and salt and cook for 8 minutes until lightly browned.

Comments Serve right away with lime.
"""
    res = parse_raw(text, "corn.txt")
    assert res.missing == []
    assert res.recipe is not None
    recipe = res.recipe
    assert len(recipe.ingredients) == 3
    assert recipe.instructions == [
        "Melt butter in a skillet over medium heat.",
        "Add corn and salt and cook for 8 minutes until lightly browned.",
    ]
    assert recipe.notes == "Serve right away with lime."
    _render_and_validate(recipe)


def test_card_mode_stops_at_notes_or_comments_heading() -> None:
    text = """\
BERRY CRISP\tAlice Example

4 c. berries\t1/2 c. sugar
1 c. oats\t1/4 c. butter

Bake at 350 for 35 minutes.

Notes:
Best served warm with cream.
Keeps two days covered.
"""
    res = parse_raw(text, "crisp.doc")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.instructions == ["Bake at 350 for 35 minutes."]
    assert res.recipe.notes == "Best served warm with cream.\nKeeps two days covered."
    _render_and_validate(res.recipe)

    text_comments = """\
BERRY CRISP\tAlice Example

4 c. berries\t1/2 c. sugar
1 c. oats\t1/4 c. butter

Bake at 350 for 35 minutes.
Comments: Can also use peaches.
"""
    res2 = parse_raw(text_comments, "crisp2.doc")
    assert res2.missing == []
    assert res2.recipe is not None
    assert res2.recipe.instructions == ["Bake at 350 for 35 minutes."]
    assert res2.recipe.notes == "Can also use peaches."
    _render_and_validate(res2.recipe)


# ---------------------------------------------------------------------------
# Part 5: Category from the input folder
# ---------------------------------------------------------------------------


def test_folder_category_applied_and_explicit_course_wins(tmp_path: Path) -> None:
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    (in_dir / "Dessert" / "Pies").mkdir(parents=True)
    (in_dir / "Main   Dishes").mkdir(parents=True)

    # Root-level file: no Category set
    (in_dir / "root_soup.txt").write_text(
        "Root Soup\n\n## Ingredients\n- 2 cups broth\n\n## Directions\n1. Simmer.\n",
        encoding="utf-8",
    )
    # Nested folder: top-level subfolder "Dessert" wins
    (in_dir / "Dessert" / "Pies" / "apple.txt").write_text(
        "Apple Pie\n\n## Ingredients\n- 4 apples\n\n## Directions\n1. Bake.\n",
        encoding="utf-8",
    )
    # Explicit Course Dinner overrides folder "Dessert"
    (in_dir / "Dessert" / "savory.txt").write_text(
        "Savory Tart\nCourse Dinner\n\n## Ingredients\n- 2 eggs\n\n## Directions\n1. Bake.\n",
        encoding="utf-8",
    )
    # AI-structured file in folder with extra whitespace gets collapsed category
    (in_dir / "Main   Dishes" / "stew.txt").write_text(
        "Quick Stew\nSimmer 1 lb beef with 2 cups broth until tender.\n",
        encoding="utf-8",
    )

    ai_reply = json.dumps(
        {
            "title": "Quick Stew",
            "ingredients": [
                {"amount": "1", "unit": "lb", "name": "beef"},
                {"amount": "2", "unit": "cups", "name": "broth"},
            ],
            "instructions": ["Simmer beef with broth until tender."],
        }
    )
    report = run_import(in_dir, out_dir, _stub_registry(), _StubAi(ai_reply), today="2026-05-01")
    assert all(o.kind == "converted" for o in report.outcomes)

    root_rec = parse_markdown((out_dir / "recipes" / "root-soup.md").read_text(encoding="utf-8"))
    assert "Category" not in root_rec.info

    apple_rec = parse_markdown((out_dir / "recipes" / "apple-pie.md").read_text(encoding="utf-8"))
    assert apple_rec.info["Category"] == "Dessert"

    savory_rec = parse_markdown((out_dir / "recipes" / "savory-tart.md").read_text(encoding="utf-8"))
    assert savory_rec.info["Category"] == "Dinner"

    stew_rec = parse_markdown((out_dir / "recipes" / "quick-stew.md").read_text(encoding="utf-8"))
    assert stew_rec.info["Category"] == "Main Dishes"


def test_multi_card_folder_category_and_process_file_category_and_presplit_failures(
    tmp_path: Path,
) -> None:
    # Multi-card in subfolder: card 1 explicit Course wins, card 2 inherits folder category
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    (in_dir / "Dessert").mkdir(parents=True)
    (in_dir / "Dessert" / "pair.doc").write_text(
        "OAT BAKE\tAlice Example\n"
        "Course Breakfast\n\n"
        "2 c. oats\t1 c. milk\n\n"
        "Bake at 350 for 25 minutes.\n\n"
        "BERRY CRISP\tBob Example\n\n"
        "4 c. berries\t1/2 c. sugar\n\n"
        "Bake at 375 for 30 minutes.\n",
        encoding="utf-8",
    )
    report = run_import(in_dir, out_dir, _stub_registry(), None, today="2026-05-01")
    assert [o.recipe_id for o in report.outcomes] == ["oat-bake", "berry-crisp"]
    oat = parse_markdown((out_dir / "recipes" / "oat-bake.md").read_text(encoding="utf-8"))
    berry = parse_markdown((out_dir / "recipes" / "berry-crisp.md").read_text(encoding="utf-8"))
    assert oat.info["Category"] == "Breakfast"
    assert berry.info["Category"] == "Dessert"

    # process_file with category kwarg
    single = tmp_path / "single.txt"
    single.write_text(
        "Quick Broth\n\n## Ingredients\n- 4 cups water\n\n## Directions\n1. Simmer.\n",
        encoding="utf-8",
    )
    outcome, md = process_file(
        single, _stub_registry(), None, set(), "2026-05-01", category="  Soups   & Stews  "
    )
    assert outcome.kind == "converted" and md is not None
    assert parse_markdown(md).info["Category"] == "Soups & Stews"

    # Pre-split failures on process_file_all give 1 outcome with no card prefix
    empty = tmp_path / "empty.txt"
    empty.write_bytes(b"")
    res_empty = process_file_all(empty, _stub_registry(), None, set(), "2026-05-01")
    assert res_empty == [(Outcome(empty, "failed", None, [], "empty file"), None)]

    menu = tmp_path / "menu.txt"
    menu.write_text("Dinner Menu\nMonday: Soup\nTuesday: Salad\n", encoding="utf-8")
    res_menu = process_file_all(menu, _stub_registry(), None, set(), "2026-05-01")
    assert res_menu == [(Outcome(menu, "skipped", None, [], "menu plan"), None)]


def test_multiple_ingredients_sections_without_instructions_and_tabbed_preamble() -> None:
    multi_ing = """\
Berry Pie

## Crust Ingredients
- 2 cups flour
- 1/2 cup butter

## Filling Ingredients
- 4 cups berries
- 1/2 cup sugar

Toss berries with sugar, pour into the crust, and bake at 400 for 45 minutes.
"""
    res = parse_raw(multi_ing, "pie.txt")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredient_groups == {0: "Crust", 2: "Filling"}
    assert len(res.recipe.ingredients) == 4
    assert res.recipe.instructions == [
        "Toss berries with sugar, pour into the crust, and bake at 400 for 45 minutes."
    ]
    _render_and_validate(res.recipe)

    tabbed_pre = """\
Herb Dip

1 c. sour cream\t1 t. dill
1/2 c. mayo\t1 t. chives
Pepper to taste

Directions Mix everything together and chill one hour before serving.
"""
    res2 = parse_raw(tabbed_pre, "dip.doc")
    assert res2.missing == []
    assert res2.recipe is not None
    assert len(res2.recipe.ingredients) == 5
    assert res2.recipe.instructions == [
        "Mix everything together and chill one hour before serving."
    ]
    _render_and_validate(res2.recipe)


def test_tabbed_step_cell_in_ingredients_section_waits_for_ai() -> None:
    cases = [
        # Step marker in first cell
        (
            "Oatmeal\n\n"
            "## Ingredients\n"
            "1. Bring to boil\t1 1/2 c. water\n"
            "2. Stir in oats\t1 c. oats\n\n"
            "## Directions\n"
            "Simmer for 5 minutes.\n"
        ),
        # Step marker in second cell
        (
            "Oatmeal\n\n"
            "## Ingredients\n"
            "1 1/2 c. water\t1. Bring to boil\n"
            "1 c. oats\t2) Stir in oats\n\n"
            "## Directions\n"
            "Simmer for 5 minutes.\n"
        ),
        # "Step N" marker in either cell (with optional formatting/bullet)
        (
            "Oatmeal\n\n"
            "## Ingredients\n"
            "1 1/2 c. water\t**Step 1:** Bring to boil\n\n"
            "## Directions\n"
            "Simmer for 5 minutes.\n"
        ),
        # Mixed with ordinary ingredients in the same section
        (
            "Oatmeal\n\n"
            "## Ingredients\n"
            "- 1/2 tsp salt\n"
            "- 1. Bring to boil\t1 1/2 c. water\n\n"
            "## Directions\n"
            "Simmer for 5 minutes.\n"
        ),
        # Multiple ingredients sections where a later section has a tabbed step row
        (
            "Layered Oatmeal\n\n"
            "## Base Ingredients\n"
            "- 1 cup milk\n"
            "- 1/2 tsp salt\n\n"
            "## Topping Ingredients\n"
            "1. Bring to boil\t1 1/2 c. water\n\n"
            "## Directions\n"
            "Serve warm.\n"
        ),
        # Ingredients heading without Directions heading (trailing prose instructions)
        (
            "Oatmeal\n\n"
            "## Ingredients\n"
            "1. Bring to boil\t1 1/2 c. water\n"
            "2. Stir in oats\t1 c. oats\n\n"
            "Simmer for 5 minutes until creamy.\n"
        ),
    ]
    for idx, doc in enumerate(cases):
        res = parse_raw(doc, f"ing_step_{idx}.doc")
        assert res.recipe is None, f"case {idx} should not drop step cell"
        assert res.missing == ["ingredients"], f"case {idx} unexpected missing={res.missing}"


def test_tabbed_step_cell_in_preamble_ingredients_waits_for_ai(tmp_path: Path) -> None:
    cases = [
        # Step marker in first cell before Directions heading
        (
            "Oatmeal\n\n"
            "1. Bring to boil\t1 1/2 c. water\n"
            "2. Stir in oats\t1 c. oats\n\n"
            "## Directions\n"
            "Simmer for 5 minutes.\n"
        ),
        # Step marker in second cell before inline Directions
        (
            "Oatmeal\n\n"
            "1 1/2 c. water\tStep 1: Bring to boil\n"
            "1 c. oats\tStep 2: Stir in oats\n\n"
            "Directions: Simmer for 5 minutes.\n"
        ),
        # Mixed with a normal amount run in preamble
        (
            "Oatmeal\n\n"
            "1 c. milk\n"
            "1/2 t. salt\n"
            "1. Bring to boil\t1 1/2 c. water\n\n"
            "## Directions\n"
            "Simmer for 5 minutes.\n"
        ),
        # No title line above the tabbed step row
        (
            "1. Bring to boil\t1 1/2 c. water\n"
            "1 c. milk\n"
            "1/2 t. salt\n\n"
            "## Directions\n"
            "Simmer for 5 minutes.\n"
        ),
    ]
    for idx, doc in enumerate(cases):
        res = parse_raw(doc, f"pre_step_{idx}.doc")
        assert res.recipe is None, f"case {idx} should not drop step cell"
        assert res.missing == ["ingredients"], f"case {idx} unexpected missing={res.missing}"

    # Verify pipeline waits for AI without losing text
    src = tmp_path / "tabbed_step.doc"
    src.write_text(cases[0], encoding="utf-8")
    outcomes = process_file_all(src, _stub_registry(), None, set(), "2026-05-01")
    assert outcomes == [(Outcome(src, "awaiting_ai", None, [], "missing: ingredients"), None)]


def test_numbered_single_cell_and_normal_tabbed_ingredients_unaffected() -> None:
    text = """\
Simple Porridge

## Ingredients
1.\t1 1/2 c. water
\t2. 1 c. oats
1/2 t. salt\t1 T. butter

## Directions
1. Simmer together for 5 minutes.
"""
    res = parse_raw(text, "porridge.doc")
    assert res.missing == []
    assert res.recipe is not None
    assert res.recipe.ingredients == [
        Ingredient("1 1/2", "cup", "water", None),
        Ingredient("1", "cup", "oats", None),
        Ingredient("1/2", "tsp", "salt", None),
        Ingredient("1", "tbsp", "butter", None),
    ]
    _render_and_validate(res.recipe)


# ---------------------------------------------------------------------------
# Performance: 40,000-character lines on all new code paths
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "adversarial_line",
    [
        "Directions" + " " * 40_000 + "Fry the onions.",
        "Directions" + " " * 40_000 + "lowercase text",
        "Comments" + " " * 40_000 + "Great dish.",
        "Source" + " " * 40_000 + "www.example.com/recipe",
        "Source" + " " * 40_000 + "www.",
        "*" + "a" * 39_998 + "*:",
        "_" + "a" * 39_998 + "_;",
        "Quick Oat Bars" + " " * 40_000 + "Carol Example",
        "1." + " " * 40_000 + "Melt butter.",
        "+" + " " * 40_000 + "paprika",
    ],
)
def test_linear_time_batch2_on_40k_char_lines(adversarial_line: str) -> None:
    doc = (
        f"{adversarial_line}\n\n"
        "1 c. flour\n"
        "1/2 c. sugar\n"
        "1 t. salt\n\n"
        "Mix and bake at 350.\n"
    )
    start = time.monotonic()
    parse_raw(doc, "speed2.doc")
    split_cards(doc)
    elapsed = time.monotonic() - start
    assert elapsed < 0.5, f"Took {elapsed:.3f}s on 40k-char line"
