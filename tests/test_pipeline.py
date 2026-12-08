"""Tests for the import pipeline and report rendering."""

from __future__ import annotations

import errno
import json
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

import recipeinator.pipeline as pipeline_mod
import recipeinator.report as report_mod
from recipeinator.format import parse_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.parse.raw import ParseResult
from recipeinator.pipeline import (
    Outcome,
    Report,
    process_file,
    render_report,
    run_import,
)
from recipeinator.plugins.base import AiSupplier, Converter, NeedsManualStep
from recipeinator.plugins.registry import Registry
from recipeinator.report import REPORT_FILENAME
from recipeinator.validate import Problem, validate_markdown


class FakeConverter:
    def __init__(
        self,
        name: str,
        extensions: tuple[str, ...],
        *,
        is_available: bool = True,
        handler: Callable[[Path], object] | None = None,
    ) -> None:
        self.name = name
        self.extensions = extensions
        self._available = is_available
        self._handler = handler
        self.calls: list[Path] = []
        self.available_calls = 0

    def available(self) -> bool:
        self.available_calls += 1
        return self._available

    def convert(self, path: Path) -> str:
        self.calls.append(path)
        if self._handler is not None:
            return self._handler(path)  # type: ignore[return-value]
        return path.read_text(encoding="utf-8")


class FakeAiSupplier:
    def __init__(
        self,
        reply: str | Callable[[str], str] = "{}",
        *,
        name: str = "fake-ai",
        is_available: bool = True,
        error: Exception | None = None,
    ) -> None:
        self.name = name
        self._reply = reply
        self._available = is_available
        self._error = error
        self.prompts: list[str] = []
        self.available_calls = 0

    def available(self) -> bool:
        self.available_calls += 1
        return self._available

    def complete(self, prompt: str, *, images: Sequence[Path] = ()) -> str:
        self.prompts.append(prompt)
        if self._error is not None:
            raise self._error
        if callable(self._reply):
            return self._reply(prompt)
        return self._reply


def _make_text_registry(*extra: Converter) -> Registry:
    reg = Registry()
    reg.register(FakeConverter("text-reader", (".txt", ".md")))
    for conv in extra:
        reg.register(conv)
    return reg


def _simple_recipe_text(title: str = "Lemon Herb Soup") -> str:
    return (
        f"{title}\n\n"
        "Ingredients\n"
        "- 2 cups vegetable broth\n"
        "- 1 tbsp lemon juice\n"
        "- 1 tsp dried thyme\n\n"
        "Instructions\n"
        "1. Bring broth to a simmer.\n"
        "2. Stir in lemon juice and thyme, then serve warm.\n"
    )


def test_reexports_share_identity() -> None:
    assert pipeline_mod.Outcome is report_mod.Outcome
    assert pipeline_mod.Report is report_mod.Report
    assert pipeline_mod.render_report is report_mod.render_report
    assert isinstance(FakeConverter("c", (".txt",)), Converter)
    assert isinstance(FakeAiSupplier(), AiSupplier)


def test_good_text_recipe_converted_and_validated(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    inp.mkdir()
    (inp / "soup.txt").write_text(_simple_recipe_text("Garlic Bean Soup"), encoding="utf-8")

    report = run_import(inp, out, _make_text_registry(), ai=None, today="2026-04-15")

    assert len(report.outcomes) == 1
    outcome = report.outcomes[0]
    assert outcome == Outcome(
        source=Path("soup.txt"),
        kind="converted",
        recipe_id="garlic-bean-soup",
        flags=[],
        detail="",
    )
    assert report.duplicates == []

    recipe_file = out / "recipes" / "garlic-bean-soup.md"
    assert recipe_file.is_file()
    md = recipe_file.read_text(encoding="utf-8")
    assert validate_markdown(md) == []
    assert "| Import review | Needs review |" in md
    assert "| Captured | 2026-04-15 |" in md
    assert "| Recipe ID | garlic-bean-soup |" in md
    assert (out / REPORT_FILENAME).is_file()


def test_menu_plan_skipped_and_not_written(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    inp.mkdir()

    # Detected via title candidate with markdown decoration
    (inp / "plan1.txt").write_text(
        "\n***\n## **Dinner Menu - Spring**\nMonday: tacos\nTuesday: soup\n",
        encoding="utf-8",
    )
    # Detected via filename stem
    (inp / "Week of 2026-05-04.txt").write_text(
        _simple_recipe_text("Taco Night"),
        encoding="utf-8",
    )
    # Detected via 3+ weekdays without recipe headings
    (inp / "meals.txt").write_text(
        "Family Meals\nMonday: Pasta\nWednesday: Stir fry\nFriday: Pizza\n",
        encoding="utf-8",
    )

    report = run_import(inp, out, _make_text_registry(), ai=None, today="2026-04-15")

    assert [o.kind for o in report.outcomes] == ["skipped", "skipped", "skipped"]
    assert all(o.recipe_id is None for o in report.outcomes)
    assert all(o.flags == [] for o in report.outcomes)
    assert all(o.detail == "menu plan" for o in report.outcomes)
    assert list((out / "recipes").iterdir()) == []


def test_zero_byte_docx_and_raising_converter_do_not_stop_run(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    inp.mkdir()

    (inp / "01_empty.docx").write_bytes(b"")
    (inp / "02_broken.docx").write_bytes(b"corrupted binary content")
    (inp / "03_good.txt").write_text(_simple_recipe_text("Roasted Carrots"), encoding="utf-8")

    def boom(_path: Path) -> str:
        raise RuntimeError("corrupt archive\nline two")

    docx_conv = FakeConverter("fake-docx", (".docx",), handler=boom)
    reg = _make_text_registry(docx_conv)

    report = run_import(inp, out, reg, ai=None, today="2026-04-15")

    assert len(report.outcomes) == 3

    empty_out, broken_out, good_out = report.outcomes
    assert empty_out == Outcome(
        source=Path("01_empty.docx"),
        kind="failed",
        recipe_id=None,
        flags=[],
        detail="empty file",
    )
    # Converter must not be called for empty file
    assert inp / "01_empty.docx" not in docx_conv.calls

    assert broken_out == Outcome(
        source=Path("02_broken.docx"),
        kind="failed",
        recipe_id=None,
        flags=[],
        detail="conversion failed: fake-docx: RuntimeError: corrupt archive line two",
    )

    assert good_out == Outcome(
        source=Path("03_good.txt"),
        kind="converted",
        recipe_id="roasted-carrots",
        flags=[],
        detail="",
    )
    assert (out / "recipes" / "roasted-carrots.md").is_file()
    assert len(list((out / "recipes").iterdir())) == 1


def test_converter_fallback_and_all_fail_reporting(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    inp.mkdir()

    (inp / "recipe.doc").write_text("placeholder", encoding="utf-8")

    first = FakeConverter(
        "first",
        (".doc",),
        handler=lambda _p: (_ for _ in ()).throw(ValueError("bad header")),
    )
    second = FakeConverter("second", (".doc",), handler=lambda _p: "   \n\t  ")
    third = FakeConverter(
        "third",
        (".doc",),
        handler=lambda _p: _simple_recipe_text("Fallback Stew"),
    )

    reg = Registry()
    reg.register(first)
    reg.register(second)
    reg.register(third)

    report = run_import(inp, out, reg, ai=None, today="2026-04-15")
    assert len(report.outcomes) == 1
    assert report.outcomes[0].kind == "converted"
    assert report.outcomes[0].recipe_id == "fallback-stew"
    assert len(first.calls) == 1
    assert len(second.calls) == 1
    assert len(third.calls) == 1

    # Also test when all converters fail (exception + non-str + whitespace)
    reg_fail = Registry()
    reg_fail.register(
        FakeConverter(
            "c1",
            (".doc",),
            handler=lambda _p: (_ for _ in ()).throw(OSError("io fail")),
        )
    )
    reg_fail.register(FakeConverter("c2", (".doc",), handler=lambda _p: None))
    reg_fail.register(FakeConverter("c3", (".doc",), handler=lambda _p: "  "))

    outcome, md = process_file(
        inp / "recipe.doc", reg_fail, ai=None, taken_ids=set(), today="2026-04-15"
    )
    assert md is None
    assert outcome.kind == "failed"
    assert outcome.detail == (
        "conversion failed: c1: OSError: io fail; "
        "c2: returned no text; c3: returned no text"
    )


def test_no_converter_for_unknown_and_missing_extension(tmp_path: Path) -> None:
    reg = _make_text_registry()
    unknown = tmp_path / "notes.XYZ"
    unknown.write_text("hello", encoding="utf-8")
    no_ext = tmp_path / "README"
    no_ext.write_text("hello", encoding="utf-8")

    o1, md1 = process_file(unknown, reg, ai=None, taken_ids=set(), today="2026-04-15")
    assert md1 is None
    assert o1 == Outcome(unknown, "failed", None, [], "no converter for '.xyz'")

    o2, md2 = process_file(no_ext, reg, ai=None, taken_ids=set(), today="2026-04-15")
    assert md2 is None
    assert o2 == Outcome(no_ext, "failed", None, [], "no converter for ''")


def test_duplicate_titles_get_distinct_ids_and_duplicate_flag(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    (inp / "sub").mkdir(parents=True)

    (inp / "dip_a.txt").write_text(_simple_recipe_text("Spinach Dip"), encoding="utf-8")
    (inp / "sub" / "dip_b.txt").write_text(
        _simple_recipe_text("Spinach Dip"), encoding="utf-8"
    )
    (inp / "other.txt").write_text(_simple_recipe_text("Tomato Salsa"), encoding="utf-8")

    report = run_import(inp, out, _make_text_registry(), ai=None, today="2026-04-15")

    by_src = {o.source: o for o in report.outcomes}
    o_a = by_src[Path("dip_a.txt")]
    o_b = by_src[Path("sub/dip_b.txt")]
    o_other = by_src[Path("other.txt")]

    assert o_a.recipe_id == "spinach-dip"
    assert o_a.flags == ["duplicate"]
    assert o_b.recipe_id == "spinach-dip-2"
    assert o_b.flags == ["duplicate"]
    assert o_other.recipe_id == "tomato-salsa"
    assert o_other.flags == []

    assert report.duplicates == [[Path("dip_a.txt"), Path("sub/dip_b.txt")]]
    assert (out / "recipes" / "spinach-dip.md").is_file()
    assert (out / "recipes" / "spinach-dip-2.md").is_file()
    assert (out / "recipes" / "tomato-salsa.md").is_file()

    report_text = (out / REPORT_FILENAME).read_text(encoding="utf-8")
    assert "## Duplicates (1)\n\n- spinach-dip, spinach-dip-2" in report_text


def test_missing_headings_without_ai_gives_awaiting_ai(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    inp.mkdir()

    (inp / "stew.txt").write_text(
        "Hearty Lentil Stew\n1 cup lentils, 3 cups water, simmer until tender.\n",
        encoding="utf-8",
    )

    report = run_import(inp, out, _make_text_registry(), ai=None, today="2026-04-15")

    assert len(report.outcomes) == 1
    assert report.outcomes[0] == Outcome(
        source=Path("stew.txt"),
        kind="awaiting_ai",
        recipe_id=None,
        flags=[],
        detail="missing: ingredients, instructions",
    )
    assert list((out / "recipes").iterdir()) == []


def test_ai_fallback_success_and_skips_ai_when_parser_succeeds(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    inp.mkdir()

    (inp / "a_structured.txt").write_text(
        _simple_recipe_text("Plain Rice"), encoding="utf-8"
    )
    (inp / "b_unstructured.txt").write_text(
        "Simple Flatbread\n2 cups flour and 1 tsp salt.\nMix with warm water and bake.\n",
        encoding="utf-8",
    )

    ai_reply = json.dumps(
        {
            "title": "Simple Flatbread",
            "servings": "4",
            "ingredients": [
                {"amount": "2", "unit": "cups", "name": "flour", "preparation": None, "group": None},
                {"amount": "1", "unit": "tsp", "name": "salt", "preparation": None, "group": None},
            ],
            "instructions": ["Mix with warm water and bake."],
            "notes": None,
        }
    )
    ai = FakeAiSupplier(ai_reply, is_available=False)  # pipeline must not call ai.available()

    report = run_import(inp, out, _make_text_registry(), ai=ai, today="2026-04-15")

    # AI called only once (for b_unstructured.txt, never for a_structured.txt)
    assert len(ai.prompts) == 1
    assert ai.available_calls == 0

    o_a, o_b = report.outcomes
    assert o_a.kind == "converted"
    assert o_a.flags == []
    assert o_b == Outcome(
        source=Path("b_unstructured.txt"),
        kind="converted",
        recipe_id="simple-flatbread",
        flags=["ai_structured"],
        detail="",
    )

    md = (out / "recipes" / "simple-flatbread.md").read_text(encoding="utf-8")
    assert validate_markdown(md) == []
    assert "| Servings | 4 |" in md
    assert "| Captured | 2026-04-15 |" in md
    assert "| Import review | Needs review |" in md
    assert (
        "| Conversion | Converted and structured by an AI from a .txt file on 2026-04-15. |"
        in md
    )
    rice = (out / "recipes" / "plain-rice.md").read_text(encoding="utf-8")
    assert (
        "| Conversion | Converted by the rule-based converter from a .txt file on 2026-04-15. |"
        in rice
    )


def test_ai_needs_manual_step_gives_awaiting_ai(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    inp.mkdir()
    (inp / "mystery.txt").write_text(
        "Mystery Loaf\nFlour, water, yeast. Bake until golden.\n",
        encoding="utf-8",
    )

    prompt_path = tmp_path / "prompts" / "mystery.prompt.txt"
    ai = FakeAiSupplier(error=NeedsManualStep(prompt_path))

    report = run_import(inp, out, _make_text_registry(), ai=ai, today="2026-04-15")

    assert len(report.outcomes) == 1
    assert report.outcomes[0] == Outcome(
        source=Path("mystery.txt"),
        kind="awaiting_ai",
        recipe_id=None,
        flags=[],
        detail=f"needs manual step: {prompt_path}",
    )
    assert list((out / "recipes").iterdir()) == []


def test_ai_supplier_exception_gives_failed(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    inp.mkdir()
    (inp / "unparsed.txt").write_text(
        "Quick Dip\nYogurt and dill, stir well.\n",
        encoding="utf-8",
    )

    ai = FakeAiSupplier(error=TimeoutError("gateway\ntimed out"))

    report = run_import(inp, out, _make_text_registry(), ai=ai, today="2026-04-15")

    assert report.outcomes == [
        Outcome(
            source=Path("unparsed.txt"),
            kind="failed",
            recipe_id=None,
            flags=[],
            detail="ai supplier error: TimeoutError: gateway timed out",
        )
    ]


def test_ai_rejected_reply_gives_failed_with_flags(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    inp.mkdir()
    (inp / "bad_json.txt").write_text("Plain Oats\n1 cup oats, cook.\n", encoding="utf-8")
    (inp / "hallucinated.txt").write_text("Plain Oats\n1 cup oats, cook.\n", encoding="utf-8")

    replies = iter(
        [
            "not valid json at all",
            json.dumps(
                {
                    "title": "Plain Oats",
                    "ingredients": [
                        {"amount": "1", "unit": "cup", "name": "oats"},
                        {"amount": "2", "unit": "tbsp", "name": "saffron"},
                    ],
                    "instructions": ["Cook oats."],
                }
            ),
        ]
    )
    ai = FakeAiSupplier(reply=lambda _prompt: next(replies))

    report = run_import(inp, out, _make_text_registry(), ai=ai, today="2026-04-15")

    o_json, o_halluc = report.outcomes
    assert o_json == Outcome(
        source=Path("bad_json.txt"),
        kind="failed",
        recipe_id=None,
        flags=["invalid_json"],
        detail="ai output rejected",
    )
    assert o_halluc == Outcome(
        source=Path("hallucinated.txt"),
        kind="failed",
        recipe_id=None,
        flags=["invented_ingredient:saffron", "changed_amount:saffron"],
        detail="ai output rejected",
    )
    assert list((out / "recipes").iterdir()) == []


def test_ai_dropped_group_flag_reaches_report_and_groups_survive(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    inp.mkdir()

    # File parsed via AI with one faithful group ("For the crust") and one unfaithful group ("Magic Topping")
    (inp / "tart.txt").write_text(
        "Berry Tart\nFor the crust: 1 cup flour, 2 tbsp butter. Mix crust and bake.\n",
        encoding="utf-8",
    )
    # File parsed directly via parse_raw with sub-recipe groups
    (inp / "pie.txt").write_text(
        "Apple Pie\n\n"
        "Ingredients\n"
        "For the crust:\n"
        "- 2 cups flour\n"
        "- 1 cup butter\n"
        "For the filling:\n"
        "- 4 apples\n"
        "- 1 tsp cinnamon\n\n"
        "Instructions\n"
        "For the crust:\n"
        "1. Cut butter into flour.\n"
        "For the filling:\n"
        "1. Slice apples and toss with cinnamon.\n",
        encoding="utf-8",
    )

    ai_reply = json.dumps(
        {
            "title": "Berry Tart",
            "ingredients": [
                {"amount": "1", "unit": "cup", "name": "flour", "group": "For the crust"},
                {"amount": "2", "unit": "tbsp", "name": "butter", "group": "Magic Topping"},
            ],
            "instructions": [
                {"text": "Mix crust and bake.", "group": "For the crust"},
            ],
        }
    )
    ai = FakeAiSupplier(ai_reply)

    report = run_import(inp, out, _make_text_registry(), ai=ai, today="2026-04-15")
    by_src = {o.source: o for o in report.outcomes}

    tart_out = by_src[Path("tart.txt")]
    assert tart_out.kind == "converted"
    assert tart_out.flags == ["ai_structured", "dropped_group:Magic Topping"]

    tart_md = (out / "recipes" / "berry-tart.md").read_text(encoding="utf-8")
    assert "### For the crust" in tart_md
    assert "### Magic Topping" not in tart_md
    assert validate_markdown(tart_md) == []

    pie_md = (out / "recipes" / "apple-pie.md").read_text(encoding="utf-8")
    assert "### For the crust" in pie_md
    assert "### For the filling" in pie_md
    parsed_pie = parse_markdown(pie_md)
    assert parsed_pie.ingredient_groups == {0: "For the crust", 2: "For the filling"}
    assert parsed_pie.instruction_groups == {0: "For the crust", 1: "For the filling"}
    assert validate_markdown(pie_md) == []

    report_text = (out / REPORT_FILENAME).read_text(encoding="utf-8")
    assert "- tart.txt -> berry-tart (ai_structured, dropped_group:Magic Topping)" in report_text


def test_validation_problems_fail_and_reserve_no_id_and_write_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    inp.mkdir()
    (inp / "01_first.txt").write_text(_simple_recipe_text("Berry Bowl"), encoding="utf-8")
    (inp / "02_second.txt").write_text(_simple_recipe_text("Berry Bowl"), encoding="utf-8")

    call_count = 0

    def fake_validate(text: str) -> list[Problem]:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return [
                Problem("BAD_STATUS", "bad status", 5),
                Problem("EMPTY_FIELD_ROW", "empty row", 6),
                Problem("BAD_STATUS", "bad status again", 7),
            ]
        return []

    monkeypatch.setattr(pipeline_mod, "validate_markdown", fake_validate)

    report = run_import(inp, out, _make_text_registry(), ai=None, today="2026-04-15")

    o1, o2 = report.outcomes
    assert o1 == Outcome(
        source=Path("01_first.txt"),
        kind="failed",
        recipe_id=None,
        flags=[],
        detail="invalid: BAD_STATUS, EMPTY_FIELD_ROW",
    )
    # First failed so "berry-bowl" was NOT reserved; second gets "berry-bowl" (not -2)
    assert o2 == Outcome(
        source=Path("02_second.txt"),
        kind="converted",
        recipe_id="berry-bowl",
        flags=[],
        detail="",
    )
    assert [p.name for p in (out / "recipes").iterdir()] == ["berry-bowl.md"]


def test_render_error_and_unexpected_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = tmp_path / "r.txt"
    f.write_text("Unstructured\n1 cup oats, cook.\n", encoding="utf-8")
    reg = _make_text_registry()
    ai = FakeAiSupplier(
        json.dumps(
            {
                "title": "Unstructured",
                "ingredients": [{"amount": "1", "unit": "cup", "name": "oats"}],
                "instructions": ["Cook."],
            }
        )
    )

    monkeypatch.setattr(
        pipeline_mod,
        "render_markdown",
        lambda _recipe: (_ for _ in ()).throw(ValueError("bad\nfield")),
    )
    taken: set[str] = set()
    outcome, md = process_file(f, reg, ai=ai, taken_ids=taken, today="2026-04-15")
    assert md is None
    assert taken == set()
    assert outcome == Outcome(
        source=f,
        kind="failed",
        recipe_id=None,
        flags=["ai_structured"],
        detail="render error: bad field",
    )

    monkeypatch.setattr(
        pipeline_mod,
        "parse_raw",
        lambda _text, _name: (_ for _ in ()).throw(KeyError("boom")),
    )
    outcome2, md2 = process_file(f, reg, ai=None, taken_ids=set(), today="2026-04-15")
    assert md2 is None
    assert outcome2 == Outcome(
        source=f,
        kind="failed",
        recipe_id=None,
        flags=[],
        detail="unexpected error: KeyError: 'boom'",
    )


def test_sorted_recursive_order_and_ignored_files(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    out = inp / "out"  # output_dir intentionally inside input_dir
    (inp / "c" / "d").mkdir(parents=True)
    (inp / ".hidden_dir").mkdir()
    (inp / "~$lock_dir").mkdir()
    (out / "prompts").mkdir(parents=True)

    # Active files matching prompt's sort order example: a.txt, B.txt, c/a.txt, c/d/e.txt, c.txt
    active_paths = [
        inp / "c.txt",
        inp / "c" / "d" / "e.txt",
        inp / "B.txt",
        inp / "c" / "a.txt",
        inp / "a.txt",
    ]
    for idx, path in enumerate(active_paths, start=1):
        path.write_text(_simple_recipe_text(f"Dish {idx}"), encoding="utf-8")

    # Ignored files that must not appear anywhere
    (inp / ".DS_Store").write_text("junk", encoding="utf-8")
    (inp / "~$temp.txt").write_text(_simple_recipe_text("Lock File"), encoding="utf-8")
    (inp / ".hidden_dir" / "secret.txt").write_text(_simple_recipe_text("Secret"), encoding="utf-8")
    (inp / "~$lock_dir" / "lock.txt").write_text(_simple_recipe_text("Locked"), encoding="utf-8")
    (out / "prompts" / "prompt.txt").write_text(_simple_recipe_text("Prompt"), encoding="utf-8")

    report = run_import(inp, out, _make_text_registry(), ai=None, today="2026-04-15")

    assert [o.source for o in report.outcomes] == [
        Path("a.txt"),
        Path("B.txt"),
        Path("c/a.txt"),
        Path("c/d/e.txt"),
        Path("c.txt"),
    ]
    report_text = (out / REPORT_FILENAME).read_text(encoding="utf-8")
    for ignored in (".DS_Store", "~$temp.txt", "secret.txt", "lock.txt", "prompt.txt"):
        assert ignored not in report_text


def test_existing_import_raises_file_exists_error_and_leaves_files_untouched(
    tmp_path: Path,
) -> None:
    inp = tmp_path / "in"
    inp.mkdir()
    (inp / "one.txt").write_text(_simple_recipe_text("Chili"), encoding="utf-8")

    # Case 1: import-report.md already exists
    out1 = tmp_path / "out1"
    out1.mkdir()
    existing_report = out1 / REPORT_FILENAME
    existing_report.write_text("previous report\n", encoding="utf-8")

    with pytest.raises(FileExistsError):
        run_import(inp, out1, _make_text_registry(), ai=None, today="2026-04-15")

    assert existing_report.read_text(encoding="utf-8") == "previous report\n"
    assert not (out1 / "recipes").exists()

    # Case 2: recipes/ exists and is non-empty
    out2 = tmp_path / "out2"
    (out2 / "recipes").mkdir(parents=True)
    existing_recipe = out2 / "recipes" / "old.md"
    existing_recipe.write_text("old recipe\n", encoding="utf-8")

    with pytest.raises(FileExistsError):
        run_import(inp, out2, _make_text_registry(), ai=None, today="2026-04-15")

    assert existing_recipe.read_text(encoding="utf-8") == "old recipe\n"
    assert not (out2 / REPORT_FILENAME).exists()

    # Case 3: existing output_dir with prompts/ and empty recipes/ is allowed
    out3 = tmp_path / "out3"
    (out3 / "prompts").mkdir(parents=True)
    (out3 / "recipes").mkdir(parents=True)
    (out3 / "prompts" / "note.txt").write_text("keep me", encoding="utf-8")

    report = run_import(inp, out3, _make_text_registry(), ai=None, today="2026-04-15")
    assert len(report.outcomes) == 1
    assert (out3 / "recipes" / "chili.md").is_file()
    assert (out3 / "prompts" / "note.txt").read_text(encoding="utf-8") == "keep me"


def test_missing_input_dir_raises_file_not_found(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist"
    out = tmp_path / "out"
    with pytest.raises(FileNotFoundError):
        run_import(missing, out, _make_text_registry(), ai=None, today="2026-04-15")
    assert not out.exists()


def test_write_error_marks_outcome_failed_and_skips_duplicate_grouping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    inp.mkdir()
    (inp / "a.txt").write_text(_simple_recipe_text("Herb Bread"), encoding="utf-8")
    (inp / "b.txt").write_text(_simple_recipe_text("Herb Bread"), encoding="utf-8")

    real_open = Path.open

    def flaky_open(self: Path, *args: object, **kwargs: object):
        if self.name == "herb-bread.md":
            raise PermissionError("disk read-only")
        return real_open(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "open", flaky_open)

    report = run_import(inp, out, _make_text_registry(), ai=None, today="2026-04-15")
    o_a, o_b = report.outcomes
    assert o_a == Outcome(
        source=Path("a.txt"),
        kind="failed",
        recipe_id=None,
        flags=[],
        detail="write error: PermissionError: disk read-only",
    )
    assert o_b == Outcome(
        source=Path("b.txt"),
        kind="converted",
        recipe_id="herb-bread-2",
        flags=[],
        detail="",
    )
    assert report.duplicates == []


def test_import_report_lists_every_input_file_exactly_once(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    (inp / "sub").mkdir(parents=True)

    (inp / "alpha.txt").write_text(_simple_recipe_text("Spinach Dip"), encoding="utf-8")
    (inp / "sub" / "beta.txt").write_text(_simple_recipe_text("Spinach Dip"), encoding="utf-8")
    (inp / "gamma.txt").write_text("Dinner Menu\nMonday: Pasta\n", encoding="utf-8")
    (inp / "delta.txt").write_text("No Headings\nFlour and water.\n", encoding="utf-8")
    (inp / "epsilon.docx").write_bytes(b"")

    run_import(inp, out, _make_text_registry(), ai=None, today="2026-04-15")

    report_text = (out / REPORT_FILENAME).read_text(encoding="utf-8")
    for name in ("alpha.txt", "sub/beta.txt", "gamma.txt", "delta.txt", "epsilon.docx"):
        assert report_text.count(name) == 1


def test_exact_report_text_for_hand_built_report() -> None:
    report = Report(
        outcomes=[
            Outcome(Path("dip.txt"), "converted", "spinach-dip", ["duplicate"], ""),
            Outcome(
                Path("sub/dip.txt"),
                "converted",
                "spinach-dip-2",
                ["ai_structured", "duplicate"],
                "",
            ),
            Outcome(
                Path("stew.txt"),
                "awaiting_ai",
                None,
                [],
                "missing: ingredients, instructions",
            ),
            Outcome(Path("plan.txt"), "skipped", None, [], "menu plan"),
            Outcome(
                Path("bad.txt"),
                "failed",
                None,
                ["invalid_json"],
                "ai output rejected",
            ),
            Outcome(Path("broken.docx"), "failed", None, [], "empty file"),
        ],
        duplicates=[[Path("dip.txt"), Path("sub/dip.txt")]],
    )

    expected = (
        "# Import report\n"
        "\n"
        "- Files: 6\n"
        "- Converted: 2\n"
        "- Awaiting AI: 1\n"
        "- Skipped (menu plans): 1\n"
        "- Duplicate groups: 1\n"
        "- Failed: 2\n"
        "\n"
        "## Converted (2)\n"
        "\n"
        "- dip.txt -> spinach-dip (duplicate)\n"
        "- sub/dip.txt -> spinach-dip-2 (ai_structured, duplicate)\n"
        "\n"
        "## Awaiting AI (1)\n"
        "\n"
        "- stew.txt: missing: ingredients, instructions\n"
        "\n"
        "## Skipped: menu plans (1)\n"
        "\n"
        "- plan.txt: menu plan\n"
        "\n"
        "## Duplicates (1)\n"
        "\n"
        "- spinach-dip, spinach-dip-2\n"
        "\n"
        "## Failed (2)\n"
        "\n"
        "- bad.txt (invalid_json): ai output rejected\n"
        "- broken.docx: empty file\n"
    )
    assert render_report(report) == expected


def test_exact_report_text_for_empty_report() -> None:
    report = Report(outcomes=[], duplicates=[])
    expected = (
        "# Import report\n"
        "\n"
        "- Files: 0\n"
        "- Converted: 0\n"
        "- Awaiting AI: 0\n"
        "- Skipped (menu plans): 0\n"
        "- Duplicate groups: 0\n"
        "- Failed: 0\n"
        "\n"
        "## Converted (0)\n"
        "\n"
        "_None._\n"
        "\n"
        "## Awaiting AI (0)\n"
        "\n"
        "_None._\n"
        "\n"
        "## Skipped: menu plans (0)\n"
        "\n"
        "_None._\n"
        "\n"
        "## Duplicates (0)\n"
        "\n"
        "_None._\n"
        "\n"
        "## Failed (0)\n"
        "\n"
        "_None._\n"
    )
    assert render_report(report) == expected


def test_process_file_preserves_info_overwrites_markers_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = tmp_path / "pasta.txt"
    f.write_text("anything", encoding="utf-8")

    existing_info = {
        "Recipe ID": "old-id",
        "Servings": "6",
        "Captured": "2020-01-01",
        "Import review": "Reviewed",
    }
    recipe = Recipe(
        title="Baked Pasta",
        recipe_id="old-id",
        info=existing_info,
        ingredients=[Ingredient("1", "lb", "pasta", None)],
        instructions=["Boil and bake."],
    )
    monkeypatch.setattr(
        pipeline_mod, "parse_raw", lambda _t, _n: ParseResult(recipe=recipe, missing=[])
    )

    taken: set[str] = set()
    outcome, md = process_file(f, _make_text_registry(), ai=None, taken_ids=taken, today="2026-04-15")

    assert outcome.source == f
    assert outcome.kind == "converted"
    assert outcome.recipe_id == "baked-pasta"
    assert taken == {"baked-pasta"}
    assert md is not None
    # Original dict was not mutated
    assert existing_info["Captured"] == "2020-01-01"
    assert "| Servings | 6 |" in md
    assert "| Recipe ID | baked-pasta |" in md
    assert "| Captured | 2026-04-15 |" in md
    assert "| Import review | Needs review |" in md
    # Nothing else created in tmp_path
    assert list(tmp_path.iterdir()) == [f]


def test_long_ai_title_writes_capped_slug_file(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    inp.mkdir()

    (inp / "long.txt").write_text(
        "Skillet Beans\n1 cup beans and 2 cups broth. Simmer until tender.\n",
        encoding="utf-8",
    )
    long_title = "Skillet " * 40
    assert len(long_title) == 320

    ai = FakeAiSupplier(
        json.dumps(
            {
                "title": long_title,
                "ingredients": [
                    {"amount": "1", "unit": "cup", "name": "beans"},
                    {"amount": "2", "unit": "cups", "name": "broth"},
                ],
                "instructions": ["Simmer until tender."],
            }
        )
    )

    report = run_import(inp, out, _make_text_registry(), ai=ai, today="2026-04-15")
    expected_id = "-".join(["skillet"] * 10)
    assert len(expected_id) == 79
    assert len(report.outcomes) == 1
    assert report.outcomes[0].kind == "converted"
    assert report.outcomes[0].recipe_id == expected_id
    out_file = out / "recipes" / f"{expected_id}.md"
    assert out_file.is_file()
    assert validate_markdown(out_file.read_text(encoding="utf-8")) == []


def test_write_error_detail_uses_relative_path_not_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inp = tmp_path / "in"
    out = tmp_path / "out"
    inp.mkdir()
    (inp / "a.txt").write_text(_simple_recipe_text("Herb Loaf"), encoding="utf-8")
    (inp / "b.txt").write_text(_simple_recipe_text("Oat Loaf"), encoding="utf-8")
    (inp / "c.txt").write_text(_simple_recipe_text("Rye Loaf"), encoding="utf-8")

    real_open = Path.open

    def failing_open(self: Path, *args: object, **kwargs: object):
        if self.name == "herb-loaf.md":
            raise OSError(errno.ENAMETOOLONG, "File name too long", str(self))
        if self.name == "oat-loaf.md":
            raise OSError(errno.EIO, None, str(self))
        if self.name == "rye-loaf.md":
            raise OSError(f"cannot write {self}")
        return real_open(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "open", failing_open)

    report = run_import(inp, out, _make_text_registry(), ai=None, today="2026-04-15")
    o_a, o_b, o_c = report.outcomes

    assert o_a.kind == "failed"
    assert o_a.detail == "write error: OSError: File name too long (recipes/herb-loaf.md)"
    assert str(out) not in o_a.detail

    assert o_b.kind == "failed"
    assert o_b.detail == "write error: OSError: could not write file (recipes/oat-loaf.md)"
    assert str(out) not in o_b.detail

    assert o_c.kind == "failed"
    assert o_c.detail == "write error: OSError: cannot write recipes/rye-loaf.md"
    assert str(out) not in o_c.detail

    report_text = (out / REPORT_FILENAME).read_text(encoding="utf-8")
    assert str(out) not in report_text
