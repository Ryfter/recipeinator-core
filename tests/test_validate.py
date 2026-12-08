from pathlib import Path

from recipeinator.model import SOURCE_TYPES, STATUS_VALUES
from recipeinator.validate import Problem, validate_markdown

GOLDEN_PATH = Path(__file__).parent / "fixtures" / "golden_recipe.md"


def _golden() -> str:
    return GOLDEN_PATH.read_text(encoding="utf-8")


def _replace_line(text: str, line_no: int, new_line: str) -> str:
    lines = text.splitlines()
    lines[line_no - 1] = new_line
    return "\n".join(lines) + "\n"


def test_golden_valid():
    assert validate_markdown(_golden()) == []


def test_golden_crlf_valid():
    crlf = _golden().replace("\n", "\r\n")
    assert validate_markdown(crlf) == []


def test_missing_title():
    # Deleting the title line (1) and the blank line after it (2) puts
    # '## Recipe Info' on line 1.
    lines = _golden().splitlines()[2:]
    text = "\n".join(lines) + "\n"
    problems = validate_markdown(text)
    assert {p.code for p in problems} == {"MISSING_TITLE"}
    assert len(problems) == 1
    assert problems[0].line == 1
    assert "## Recipe Info" in problems[0].message


def test_missing_recipe_id():
    # Delete the Recipe ID row (line 7); ## Recipe Info heading is line 3.
    lines = _golden().splitlines()
    del lines[6]
    text = "\n".join(lines) + "\n"
    problems = validate_markdown(text)
    assert {p.code for p in problems} == {"MISSING_RECIPE_ID"}
    assert len(problems) == 1
    assert problems[0].line == 3


def test_empty_field_row():
    # Line 12 is '| Servings | 4 |'.
    text = _replace_line(_golden(), 12, "| Servings |  |")
    problems = validate_markdown(text)
    assert {p.code for p in problems} == {"EMPTY_FIELD_ROW"}
    assert len(problems) == 1
    assert problems[0].line == 12
    assert "Servings" in problems[0].message


def test_unknown_field():
    # Line 19 is '| Status | Untested |'.
    text = _replace_line(_golden(), 19, "| status | Untested |")
    problems = validate_markdown(text)
    assert {p.code for p in problems} == {"UNKNOWN_FIELD"}
    assert len(problems) == 1
    assert problems[0].line == 19
    assert problems[0].message == "unknown Recipe Info field 'status' (did you mean 'Status'?)"


def test_bad_status():
    # Line 19 is '| Status | Untested |'.
    text = _replace_line(_golden(), 19, "| Status | Maybe |")
    problems = validate_markdown(text)
    assert {p.code for p in problems} == {"BAD_STATUS"}
    assert len(problems) == 1
    assert problems[0].line == 19
    assert "Maybe" in problems[0].message
    for allowed in STATUS_VALUES:
        assert allowed in problems[0].message


def test_bad_source_type():
    # Line 8 is '| Source type | Video |'.
    text = _replace_line(_golden(), 8, "| Source type | Blog |")
    problems = validate_markdown(text)
    assert {p.code for p in problems} == {"BAD_SOURCE_TYPE"}
    assert len(problems) == 1
    assert problems[0].line == 8
    assert "Blog" in problems[0].message
    for allowed in SOURCE_TYPES:
        assert allowed in problems[0].message


def test_no_ingredients():
    # Remove ingredient data rows (lines 27-33), keeping header (25) and separator (26).
    lines = _golden().splitlines()
    del lines[26:33]
    text = "\n".join(lines) + "\n"
    problems = validate_markdown(text)
    assert {p.code for p in problems} == {"NO_INGREDIENTS"}
    assert len(problems) == 1
    assert problems[0].line == 23


def test_no_instructions():
    # Remove the Instructions section (lines 35-42), leaving the trailing source note.
    lines = _golden().splitlines()
    del lines[34:43]
    text = "\n".join(lines) + "\n"
    problems = validate_markdown(text)
    assert {p.code for p in problems} == {"NO_INSTRUCTIONS"}
    assert len(problems) == 1
    assert problems[0].line is None


def test_bad_ingredient_table():
    # Replace row 30 with a 3-column row.
    text = _replace_line(_golden(), 30, "| 2 | tbsp | olive oil |")
    problems = validate_markdown(text)
    assert {p.code for p in problems} == {"BAD_INGREDIENT_TABLE"}
    assert len(problems) == 1
    assert problems[0].line == 30


def test_unparseable_unknown_section():
    # Insert an unknown '## Equipment' section right before '## Ingredient List' (line 23).
    lines = _golden().splitlines()
    lines[22:22] = ["## Equipment", "", "Large skillet", ""]
    text = "\n".join(lines) + "\n"
    problems = validate_markdown(text)
    assert {p.code for p in problems} == {"UNPARSEABLE"}
    assert len(problems) == 1
    assert problems[0].line == 23
    assert "Equipment" in problems[0].message


def test_multiple_info_problems_in_file_order():
    text = _golden()
    text = _replace_line(text, 8, "| Source type | Blog |")
    text = _replace_line(text, 12, "| Servings |  |")
    text = _replace_line(text, 19, "| Status | Maybe |")
    problems = validate_markdown(text)
    assert [(p.code, p.line) for p in problems] == [
        ("BAD_SOURCE_TYPE", 8),
        ("EMPTY_FIELD_ROW", 12),
        ("BAD_STATUS", 19),
    ]


def test_empty_string():
    problems = validate_markdown("")
    assert problems == [
        Problem(
            "MISSING_TITLE",
            "document is empty; expected '# <title>' heading",
            None,
        )
    ]


def test_blank_only_string():
    problems = validate_markdown("   \n\t\r\n  \n")
    assert problems == [
        Problem(
            "MISSING_TITLE",
            "document is empty; expected '# <title>' heading",
            None,
        )
    ]


def test_empty_recipe_id_counts_as_present():
    # Line 7 is '| Recipe ID | creamy-garlic-chicken |'.
    text = _replace_line(_golden(), 7, "| Recipe ID |  |")
    problems = validate_markdown(text)
    assert [(p.code, p.line) for p in problems] == [("EMPTY_FIELD_ROW", 7)]


def test_status_is_case_sensitive():
    text = _replace_line(_golden(), 19, "| Status | untested |")
    problems = validate_markdown(text)
    assert [(p.code, p.line) for p in problems] == [("BAD_STATUS", 19)]


def test_unknown_field_without_suggestion():
    text = _replace_line(_golden(), 17, "| Pairing | Dry cider |")
    problems = validate_markdown(text)
    assert [(p.code, p.line) for p in problems] == [("UNKNOWN_FIELD", 17)]
    assert problems[0].message == "unknown Recipe Info field 'Pairing'"


def test_unparseable_bad_instruction_line():
    # Replace step line 40 with a non-numbered line.
    text = _replace_line(_golden(), 40, "Stir well.")
    problems = validate_markdown(text)
    assert [(p.code, p.line) for p in problems] == [("UNPARSEABLE", 40)]


def test_empty_instructions_before_source_note():
    # Remove instruction steps (lines 37-42), keeping '## Instructions' (line 35)
    # and the trailing '> **Source note:** ...'.
    lines = _golden().splitlines()
    del lines[36:42]
    text = "\n".join(lines) + "\n"
    problems = validate_markdown(text)
    assert [(p.code, p.line) for p in problems] == [("NO_INSTRUCTIONS", 35)]

    # Same with escaped backslash source note.
    escaped = text.replace("> **Source note:**", r"\> **Source note:**")
    problems_escaped = validate_markdown(escaped)
    assert [(p.code, p.line) for p in problems_escaped] == [("NO_INSTRUCTIONS", 35)]


def test_missing_recipe_info_and_ingredient_sections():
    text = "# Minimal\n\n## Instructions\n\n1. Do nothing.\n"
    problems = validate_markdown(text)
    assert [(p.code, p.line) for p in problems] == [
        ("MISSING_RECIPE_ID", None),
        ("NO_INGREDIENTS", None),
    ]


def test_title_with_leading_space_or_blank_text():
    text_leading = _replace_line(_golden(), 1, " # Creamy Garlic Chicken")
    assert [(p.code, p.line) for p in validate_markdown(text_leading)] == [
        ("MISSING_TITLE", 1)
    ]

    text_empty = _replace_line(_golden(), 1, "#   ")
    assert [(p.code, p.line) for p in validate_markdown(text_empty)] == [
        ("MISSING_TITLE", 1)
    ]


def test_crlf_line_numbers_match_lf():
    mutated = _replace_line(_golden(), 19, "| Status | Maybe |")
    crlf_mutated = mutated.replace("\n", "\r\n")
    assert validate_markdown(crlf_mutated) == validate_markdown(mutated)


def test_never_raises_on_weird_inputs():
    weird_inputs = [
        "> **Source note:** only a note",
        "## ",
        "# T\n## Recipe Info\n| only one cell\n| a | b | c |\n|  | val |\n",
        "# T\n## Ingredient List\n\n\n## Instructions\n\n",
        "\x00\x01\x02",
        "## Recipe Info\n## Recipe Info\n",
    ]
    for sample in weird_inputs:
        result = validate_markdown(sample)
        assert isinstance(result, list)
        assert all(isinstance(p, Problem) for p in result)
