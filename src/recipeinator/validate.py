"""Validation for imported recipe Markdown documents."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import re

from recipeinator.format import (
    _parse_ingredient_section,
    _split_table_row,
    parse_markdown,
)
from recipeinator.model import (
    CAPTURE_TYPES,
    FLAG_VALUES,
    INFO_FIELDS,
    MADE_EARLIEST,
    MADE_MAX_ENTRIES,
    RATING_VALUES,
    REVIEW_MAX_CHARS,
    SOURCE_RELATIONS,
    SOURCE_TYPES,
    STATUS_VALUES,
    normalize_source_type,
)

_INFO_FIELDS_SET: frozenset[str] = frozenset(INFO_FIELDS + ("Private",))
_INFO_FIELDS_BY_LOWER: dict[str, str] = {f.lower(): f for f in INFO_FIELDS}
_STATUS_VALUES_SET: frozenset[str] = frozenset(STATUS_VALUES)
_SOURCE_TYPES_SET: frozenset[str] = frozenset(SOURCE_TYPES)
_CAPTURE_TYPES_SET: frozenset[str] = frozenset(CAPTURE_TYPES)
_SOURCE_RELATIONS_SET: frozenset[str] = frozenset(SOURCE_RELATIONS)
_FLAG_VALUES_SET: frozenset[str] = frozenset(FLAG_VALUES)
_RATING_VALUES_SET: frozenset[str] = frozenset(RATING_VALUES)

_STRUCTURAL_ERROR_CODES: frozenset[str] = frozenset(
    {
        "MISSING_TITLE",
        "MISSING_RECIPE_ID",
        "NO_INGREDIENTS",
        "NO_INSTRUCTIONS",
        "BAD_INGREDIENT_TABLE",
    }
)

_LINE_NO_RE = re.compile(r"\bline (\d+)\b")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII)


def _validate_made_value(value: str) -> str | None:
    parts = [part.strip() for part in value.split(",")]
    if len(parts) > MADE_MAX_ENTRIES:
        return (
            f"Recipe Info Made has {len(parts)} entries "
            f"(maximum {MADE_MAX_ENTRIES})"
        )
    for part in parts:
        if not part:
            return "Recipe Info Made contains an empty entry"
        if _ISO_DATE_RE.fullmatch(part) is None:
            return f"invalid Recipe Info Made date '{part}'; expected YYYY-MM-DD"
        try:
            parsed = date.fromisoformat(part)
        except ValueError:
            return f"invalid Recipe Info Made date '{part}'; not a real date"
        if parsed < MADE_EARLIEST:
            return (
                f"invalid Recipe Info Made date '{part}'; "
                f"must be on or after {MADE_EARLIEST.isoformat()}"
            )
    return None


@dataclass(frozen=True)
class Problem:
    code: str
    message: str
    line: int | None  # 1-based line in the input text, or None


def _extract_line_number(message: str) -> int | None:
    match = _LINE_NO_RE.search(message)
    return int(match.group(1)) if match else None


def _scan_sections(
    lines: list[str],
) -> dict[str, tuple[int, list[tuple[int, str]]]]:
    """Scan '##' sections independently of parse_markdown.

    Only the first occurrence of each section name counts. Each section body
    runs from the line after its heading up to the next '##' heading or the
    first line starting with '>' or '\\>', whichever comes first.
    """
    sections: dict[str, tuple[int, list[tuple[int, str]]]] = {}
    current_name: str | None = None
    current_line: int = 0
    current_body: list[tuple[int, str]] = []

    for ln_no, ln in enumerate(lines, start=1):
        if ln.startswith("## ") and not ln.startswith("### "):
            if current_name is not None:
                sections[current_name] = (current_line, current_body)
            sec_name = ln[3:].strip()
            if sec_name not in sections:
                current_name = sec_name
                current_line = ln_no
                current_body = []
            else:
                current_name = None
                current_body = []
        elif current_name is not None:
            if ln.startswith(">") or ln.startswith(r"\>"):
                sections[current_name] = (current_line, current_body)
                current_name = None
                current_body = []
            else:
                current_body.append((ln_no, ln))

    if current_name is not None:
        sections[current_name] = (current_line, current_body)

    return sections


def validate_markdown(text: str) -> list[Problem]:
    """Validate a recipe Markdown document and return all problems found.

    Returns an empty list when the document is known-good. Never raises for any
    input string.
    """
    lines = text.splitlines()

    # Step 0: empty or all-blank document
    first_non_blank: tuple[int, str] | None = None
    for ln_no, ln in enumerate(lines, start=1):
        if ln.strip():
            first_non_blank = (ln_no, ln)
            break

    if first_non_blank is None:
        return [
            Problem(
                "MISSING_TITLE",
                "document is empty; expected '# <title>' heading",
                None,
            )
        ]

    problems: list[Problem] = []

    # Step 1: Title
    title_line_no, title_line = first_non_blank
    if not (title_line.startswith("# ") and title_line[2:].strip()):
        problems.append(
            Problem(
                "MISSING_TITLE",
                f"expected '# <title>' heading, found {title_line!r}",
                title_line_no,
            )
        )

    # Step 2: Section scan
    sections = _scan_sections(lines)

    # Step 3: Recipe Info
    if "Recipe Info" not in sections:
        problems.append(
            Problem(
                "MISSING_RECIPE_ID",
                "missing '## Recipe Info' section; required 'Recipe ID' field not found",
                None,
            )
        )
    else:
        info_line, info_body = sections["Recipe Info"]
        pipe_rows = [
            (ln_no, ln) for ln_no, ln in info_body if ln.strip().startswith("|")
        ]
        has_recipe_id = False
        for row_no, row_line in pipe_rows[2:]:
            try:
                cells = _split_table_row(row_line, row_no)
            except ValueError:
                continue
            if len(cells) != 2:
                continue
            field_name, value = cells
            if not field_name:
                continue
            if field_name == "Recipe ID":
                has_recipe_id = True

            if not value:
                problems.append(
                    Problem(
                        "EMPTY_FIELD_ROW",
                        f"Recipe Info field '{field_name}' has an empty value",
                        row_no,
                    )
                )
            elif field_name not in _INFO_FIELDS_SET:
                msg = f"unknown Recipe Info field '{field_name}'"
                suggestion = _INFO_FIELDS_BY_LOWER.get(field_name.lower())
                if suggestion is not None:
                    msg += f" (did you mean '{suggestion}'?)"
                problems.append(Problem("UNKNOWN_FIELD", msg, row_no))
            elif field_name == "Status" and value not in _STATUS_VALUES_SET:
                allowed = ", ".join(STATUS_VALUES)
                problems.append(
                    Problem(
                        "BAD_STATUS",
                        f"invalid Recipe Info Status '{value}'; allowed values: {allowed}",
                        row_no,
                    )
                )
            elif field_name == "Capture type" and value not in _CAPTURE_TYPES_SET:
                allowed = ", ".join(CAPTURE_TYPES)
                problems.append(
                    Problem(
                        "BAD_CAPTURE_TYPE",
                        f"invalid Recipe Info Capture type '{value}'; allowed values: {allowed}",
                        row_no,
                    )
                )
            elif field_name == "Source type" and normalize_source_type(value) not in _SOURCE_TYPES_SET:
                allowed = ", ".join(SOURCE_TYPES)
                problems.append(
                    Problem(
                        "BAD_SOURCE_TYPE",
                        f"invalid Recipe Info Source type '{value}'; allowed values: {allowed}",
                        row_no,
                    )
                )
            elif field_name == "Source relation" and value not in _SOURCE_RELATIONS_SET:
                allowed = ", ".join(SOURCE_RELATIONS)
                problems.append(
                    Problem(
                        "BAD_SOURCE_RELATION",
                        f"invalid Recipe Info Source relation '{value}'; allowed values: {allowed}",
                        row_no,
                    )
                )
            elif field_name == "Flag" and value not in _FLAG_VALUES_SET:
                allowed = ", ".join(FLAG_VALUES)
                problems.append(
                    Problem(
                        "BAD_FLAG",
                        f"invalid Recipe Info Flag '{value}'; allowed values: {allowed}",
                        row_no,
                    )
                )
            elif field_name == "Rating" and value not in _RATING_VALUES_SET:
                allowed = ", ".join(RATING_VALUES)
                problems.append(
                    Problem(
                        "BAD_RATING",
                        f"invalid Recipe Info Rating '{value}'; allowed values: {allowed}",
                        row_no,
                    )
                )
            elif field_name == "Review" and len(value) > REVIEW_MAX_CHARS:
                problems.append(
                    Problem(
                        "REVIEW_TOO_LONG",
                        f"Recipe Info Review exceeds maximum length of {REVIEW_MAX_CHARS} characters",
                        row_no,
                    )
                )
            elif field_name == "Made":
                made_err = _validate_made_value(value)
                if made_err is not None:
                    problems.append(Problem("BAD_MADE", made_err, row_no))

        if not has_recipe_id:
            problems.append(
                Problem(
                    "MISSING_RECIPE_ID",
                    "Recipe Info is missing required 'Recipe ID' field",
                    info_line,
                )
            )

    # Step 4: Ingredient List
    if "Ingredient List" not in sections:
        problems.append(
            Problem(
                "NO_INGREDIENTS",
                "missing '## Ingredient List' section",
                None,
            )
        )
    else:
        ing_line, ing_body = sections["Ingredient List"]
        if not any(ln.strip() for _, ln in ing_body):
            problems.append(
                Problem(
                    "NO_INGREDIENTS",
                    "'## Ingredient List' section is empty",
                    ing_line,
                )
            )
        else:
            try:
                ingredients, _ = _parse_ingredient_section(ing_body, ing_line)
            except ValueError as exc:
                msg = str(exc)
                problems.append(
                    Problem("BAD_INGREDIENT_TABLE", msg, _extract_line_number(msg))
                )
            else:
                if not ingredients:
                    problems.append(
                        Problem(
                            "NO_INGREDIENTS",
                            "'## Ingredient List' table has no ingredient rows",
                            ing_line,
                        )
                    )

    # Step 5: Instructions
    if "Instructions" not in sections:
        problems.append(
            Problem(
                "NO_INSTRUCTIONS",
                "missing '## Instructions' section",
                None,
            )
        )
    else:
        instr_line, instr_body = sections["Instructions"]
        if not any(ln.strip() for _, ln in instr_body):
            problems.append(
                Problem(
                    "NO_INSTRUCTIONS",
                    "'## Instructions' section is empty",
                    instr_line,
                )
            )

    # Step 6: UNPARSEABLE
    if not any(p.code in _STRUCTURAL_ERROR_CODES for p in problems):
        try:
            parse_markdown(text)
        except ValueError as exc:
            msg = str(exc)
            problems.append(Problem("UNPARSEABLE", msg, _extract_line_number(msg)))

    return problems
