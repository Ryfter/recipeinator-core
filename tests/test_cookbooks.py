"""Cookbooks taught by example: guesses, rules, building recipes, storage and the examples file."""

from __future__ import annotations

import json

import pytest

from recipeinator import cookbooks
from recipeinator.cli import main
from recipeinator.format import parse_markdown
from recipeinator.store import open_store

HAM_LOAF = """MAIN DISHES
Ham Loaf
MARJORIE PELL
1 lb. ground ham
1 lb. ground pork
2 eggs
1 c. cracker crumbs
Mix all together and shape into a loaf.
Bake at 350 for 1 1/2 hours.
Serves 8
"""

CHICKEN_BAKE = """MAIN DISHES
Chicken Bake
ROSE ANN VOSS
2 c. cooked chicken
1 can cream of celery soup
1 c. cooked rice
Mix and bake at 350 for 1 hour.
Serves 6
"""


def _taught_roles(lines: list[str]) -> list[str]:
    roles = cookbooks.guess_roles(lines)
    roles[0], roles[1], roles[2] = "ignore", "title", "submitter"
    return roles


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("978-0-306-40615-7", "9780306406157"),
        ("ISBN 0-306-40615-2", "0306406152"),
        ("080442957x", "080442957X"),
        ("  ", ""),
    ],
)
def test_isbn_checksums_and_digits_only(raw, expected):
    assert cookbooks.normalize_isbn(raw) == expected


@pytest.mark.parametrize("raw", ["9780306406158", "0306406153", "12345", "97803064061577"])
def test_wrong_isbn_is_refused(raw):
    with pytest.raises(ValueError):
        cookbooks.normalize_isbn(raw)


def test_general_guess_reads_a_plain_page():
    lines = cookbooks.page_lines("Bean Soup\nMarjorie Pell\n1 c. beans\n2 c. water\n1 tsp. salt\nSoak overnight. Cook 2 hours.\nServes 4\n")
    assert cookbooks.guess_roles(lines) == [
        "title", "submitter", "ingredient", "ingredient", "ingredient", "step", "servings",
    ]


def test_corrections_become_rules_that_fit_the_next_page():
    lines = cookbooks.page_lines(HAM_LOAF)
    guessed = cookbooks.guess_roles(lines)
    assert guessed[:3] == ["title", "submitter", "note"]  # the header fools the plain guess
    rules = cookbooks.rules_from_corrections(lines, _taught_roles(lines))
    assert {(r["role"], r["from"], r["offset"]) for r in rules} == {
        ("ignore", "title", -1), ("title", "top", 1), ("submitter", "title", 1),
    }
    assert json.loads(json.dumps(rules)) == rules  # plain data

    other = cookbooks.page_lines(CHICKEN_BAKE)
    roles = cookbooks.apply_rules(other, rules)
    assert roles[:3] == ["ignore", "title", "submitter"]
    assert roles[-1] == "servings"


def test_a_rule_skips_a_line_of_a_different_shape():
    rule = {"role": "submitter", "from": "last", "offset": 0, "shape": cookbooks.shape("Marjorie Pell")}
    lines = cookbooks.page_lines("Fudge\n2 c. sugar\n1 c. milk\n1 tsp. vanilla\nBoil to soft ball, then beat until thick.\n")
    assert cookbooks.apply_rules(lines, [rule])[-1] == "step"


def test_built_recipe_has_submitter_servings_and_cookbook():
    lines = cookbooks.page_lines(CHICKEN_BAKE)
    rules = cookbooks.rules_from_corrections(cookbooks.page_lines(HAM_LOAF), _taught_roles(cookbooks.page_lines(HAM_LOAF)))
    markdown = cookbooks.build_markdown(lines, cookbooks.apply_rules(lines, rules), "page.png", set(), "2026-12-10")
    assert markdown is not None
    markdown = cookbooks.with_cookbook(markdown, "Maple Grove Kitchen", "9780306406157")
    recipe = parse_markdown(markdown)
    assert recipe.title == "Chicken Bake"
    assert recipe.info["Shared by"] == "ROSE ANN VOSS"
    assert recipe.info["Servings"] == "6"
    assert recipe.info["Book"] == "Maple Grove Kitchen (ISBN 9780306406157)"
    assert recipe.info["Source type"] == "Cookbook"
    assert "Cookbooks" not in recipe.info  # the owner's own collections are left alone
    assert [i.name for i in recipe.ingredients][0] == "cooked chicken"
    assert recipe.instructions == ["Mix and bake at 350 for 1 hour."]
    assert "MAIN DISHES" not in markdown


def test_not_a_recipe_without_ingredients():
    lines = ["Fudge", "Boil it."]
    assert cookbooks.build_markdown(lines, ["title", "step"], "x.txt", set(), "2026-12-10") is None


def test_bad_rules_are_dropped():
    raw = json.dumps([{"role": "boss", "from": "title", "offset": 1, "shape": {}},
                      {"role": "note", "from": "title", "offset": "x", "shape": {}},
                      {"role": "note", "from": "last", "offset": 0, "shape": {"words": 3}}])
    assert cookbooks.parse_rules(raw) == [
        {"role": "note", "from": "last", "offset": 0,
         "shape": {"comma": False, "number": False, "caps": False, "digits": False, "serves": False, "words": 3}},
    ]
    assert cookbooks.parse_rules("not json") == []


def test_cookbooks_and_examples_are_stored(tmp_path):
    with open_store(tmp_path / "r.db") as store:
        book = cookbooks.save_cookbook(store, "Maple Grove Kitchen", "0306406152")
        assert cookbooks.find_cookbook(store, "maple grove kitchen") == book
        again = cookbooks.save_cookbook(store, "Maple Grove Kitchen", "", [{"role": "note"}])
        assert again.id == book.id and again.isbn == "0306406152"
        cookbooks.add_example(store, cookbook_id=book.id, source_text="Ham Loaf", guessed_markdown="g", final_markdown="f")
        cookbooks.add_example(store, cookbook_id=None, source_text="Fudge", guessed_markdown="", final_markdown="f2")
        assert cookbooks.count_examples(store) == 2


def test_export_examples_command_writes_jsonl_and_never_overwrites(tmp_path, capsys):
    db = tmp_path / "r.db"
    with open_store(db) as store:
        book = cookbooks.save_cookbook(store, "Maple Grove Kitchen")
        cookbooks.add_example(store, cookbook_id=book.id, source_text="Ham Loaf", guessed_markdown="g", final_markdown="f")
    out = tmp_path / "examples.jsonl"
    assert main(["export-examples", str(out), "--db", str(db)]) == 0
    [line] = out.read_text(encoding="utf-8").splitlines()
    assert json.loads(line) == {"input": "Ham Loaf", "output": "f", "guess": "g", "cookbook": "Maple Grove Kitchen"}
    assert main(["export-examples", str(out), "--db", str(db)]) != 0
    assert "already exists" in capsys.readouterr().err
    assert out.read_text(encoding="utf-8").count("\n") == 1
