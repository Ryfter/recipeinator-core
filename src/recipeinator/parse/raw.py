"""Heuristic parser from raw converted recipe text to Recipe."""

from __future__ import annotations

import re
from dataclasses import dataclass

from recipeinator.instructions import group_method_instructions, match_method_prefix
from recipeinator.model import Ingredient, Recipe, source_link
from recipeinator.parse.ingredients import (
    _AMOUNT_RE,
    _UNIT_RE,
    UFRAC,
    parse_ingredient_line,
    split_embedded_ingredients,
    starts_with_amount,
)

_ING_HEADING_RE = re.compile(r"^ingredients?(?:\s+list)?(?:\s*\(.*\))?$")
_INSTR_HEADING_RE = re.compile(
    r"^(?:directions?|instructions?|method|preparation|steps?)(?:\s*\(.*\))?$"
)
_NOTES_HEADING_RE = re.compile(r"^(?:notes?|tips?|comments?)(?:\s*\(.*\))?$")

_ING_PREFIX_HEADING_RE = re.compile(
    r"^ingredients?\s+(?P<label>for\s+.+)$", re.IGNORECASE
)
_ING_SUFFIX_HEADING_RE = re.compile(
    r"^(?P<label>.*\S)\s++ingredients?$", re.IGNORECASE
)
_INSTR_PREFIX_HEADING_RE = re.compile(
    r"^(?:directions?|instructions?|method|steps?)\s+(?P<label>for\s+.+)$",
    re.IGNORECASE,
)
_INSTR_SUFFIX_HEADING_RE = re.compile(
    r"^(?P<label>.*\S)\s++(?:directions?|instructions?|method)$",
    re.IGNORECASE,
)

_PAIRED_BOLD_RE = re.compile(
    r"\*\*([^\s*](?:[^*]*(?:\*(?!\*)[^*]*)*[^\s*])?)\*\*"
)
_PAIRED_UNDER_RE = re.compile(
    r"__([^\s_](?:[^_]*(?:_(?!_)[^_]*)*[^\s_])?)__"
)
_BOLD_ONLY_RE = re.compile(
    r"^(?:\*\*[^\s*](?:[^*]*(?:\*(?!\*)[^*]*)*[^\s*])?\*\*|"
    r"__[^\s_](?:[^_]*(?:_(?!_)[^_]*)*[^\s_])?__)[:;]?$"
)
_HEADING_LABEL_TRIM_CHARS = "-–—:,"
_LABEL_STOPWORDS: frozenset[str] = frozenset(
    {
        "for",
        "the",
        "a",
        "an",
        "and",
        "of",
        "to",
        "your",
        "my",
        "our",
        "these",
        "this",
        "all",
        "you",
        "will",
        "need",
        "recipe",
        "required",
    }
)

_HR_RE = re.compile(r"^(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,})$")
_SEP_CELL_RE = re.compile(r"^:?-+:?$")

_TABLE_HEADER_WORDS: frozenset[str] = frozenset(
    {
        "amount",
        "amounts",
        "qty",
        "quantity",
        "unit",
        "units",
        "measure",
        "measurement",
        "ingredient",
        "ingredients",
        "item",
        "items",
        "name",
        "preparation",
        "prep",
        "note",
        "notes",
        "size",
    }
)

_BULLET_MARKER_RE = re.compile(r"^(?:[-*+–—]\s+|[•·▪◦]\s*)")
_ING_LIST_MARKER_RE = re.compile(r"^(?:\d+[.)]\s+|[-*–—]\s+|\+\s*(?=\S)|[•·▪◦]\s*)")
_CARD_ING_MARKER_RE = re.compile(r"^(?:[-*–—]\s+|\+\s*(?=\S)|[•·▪◦]\s*)")
_STEP_MARKER_RE = re.compile(
    r"^(?:step\s*\d+\s*[.):\-–]?\s*|\d+\s*[.)](?:\s+|$)|\d+\s+[-–]\s+|[-*+]\s+|[•·▪◦]\s*)",
    re.IGNORECASE,
)
_STEP_NUM_RE = re.compile(r"^\d+\s*[.)](?:\s+|$)")
_CARD_STEP_MARKER_RE = re.compile(r"^\d+[.)]\s+")
_TABBED_STEP_MARKER_RE = re.compile(r"^(?:\d+[.)]\s+|step\s*\d+\b)", re.IGNORECASE)

_HAS_DIGIT_RE = re.compile(rf"[\d{UFRAC}]")
_FREE_TEXT_PREFIX_RE = re.compile(r"^(?:[\s>]+|#+(?=\s|$))+")
_LINE_BREAK_RE = re.compile(r"[\r\n\x0b\x0c\x1c-\x1e\x85\u2028\u2029]+")
_HEADING_SYNTAX_RE = re.compile(r"^#+(?:\s+|$)")
_LEADING_HASH_RE = re.compile(r"^#+\s*")
_ONLY_NUMBER_RE = re.compile(r"^\d+$")
_INITIAL_WORD_RE = re.compile(r"^[A-Z]\.$")
_SMALL_TITLE_WORDS: frozenset[str] = frozenset(
    {"a", "an", "and", "or", "of", "the", "with", "in", "on", "for", "to"}
)

_METADATA_LABELS: tuple[tuple[str, str | None, str], ...] = (
    ("main ingredient", None, "Main ingredient"),
    ("prep time", "Prep time", "Prep time"),
    ("cook time", "Cook time", "Cook time"),
    ("total time", "Total time", "Total time"),
    ("difficulty", "Difficulty", "Difficulty"),
    ("category", "Category", "Category"),
    ("servings", "Servings", "Servings"),
    ("cuisine", "Cuisine", "Cuisine"),
    ("course", "Category", "Course"),
    ("serves", "Servings", "Serves"),
    ("yield", "Servings", "Yield"),
)

# A labelled credit line: 'From: Ann Lee', 'Submitted by: Ann Lee'. The colon is required.
_CREDIT_LABEL_RE = re.compile(
    r"^(?:from|submitted\s+by|shared\s+by|contributed\s+by|recipe\s+from)\s*:\s*(?P<name>\S.*)$",
    re.IGNORECASE,
)

_BARE_METADATA_LABEL_RE = re.compile(
    r"^(?:servings|yield|prep time|cook time|total time|serves)\s*+(?::\s*+)?$",
    re.IGNORECASE,
)

_TIME_LABELS: tuple[tuple[str, str | None, str], ...] = (
    ("additional time", None, "Additional time"),
    ("prep time", "Prep time", "Prep time"),
    ("cook time", "Cook time", "Cook time"),
    ("total time", "Total time", "Total time"),
)
_DURATION_AMOUNT = (
    rf"(?:\d+\s+\d+[/\u2044]\d+|\d+\s*[{UFRAC}]|\d+[/\u2044]\d+|"
    rf"[{UFRAC}]|\d+(?:\.\d+)?)"
)
_TIME_VALUE_RE = re.compile(
    rf"^{_DURATION_AMOUNT}\s*(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)"
    rf"(?:(?:\s*,\s*|\s+and\s+|\s+){_DURATION_AMOUNT}\s*"
    rf"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?))*$",
    re.IGNORECASE,
)


@dataclass
class ParseResult:
    recipe: Recipe | None
    missing: list[str]  # subset of ["ingredients", "instructions"], in that order
    several_recipes: bool = False


def _strip_trailing_hashes(text: str) -> str:
    end = text.rstrip()
    without_hashes = end.rstrip("#")
    if (
        len(without_hashes) < len(end)
        and without_hashes
        and without_hashes[-1].isspace()
    ):
        return without_hashes.rstrip()
    return text


def _clean(line: str) -> str:
    text = line
    if "**" in text:
        text = _PAIRED_BOLD_RE.sub(r"\1", text)
    if "__" in text:
        text = _PAIRED_UNDER_RE.sub(r"\1", text)
    return text.strip()


def _unwrap_italics(text: str) -> str:
    """Remove a single whole-line *...* or _..._ italic wrapper in linear time."""
    s = text.strip()
    if len(s) >= 3:
        if (
            s[0] == "*"
            and s[-1] == "*"
            and not s[1].isspace()
            and not s[-2].isspace()
            and "*" not in s[1:-1]
        ):
            return s[1:-1].strip()
        if (
            s[0] == "_"
            and s[-1] == "_"
            and not s[1].isspace()
            and not s[-2].isspace()
            and "_" not in s[1:-1]
        ):
            return s[1:-1].strip()
    return s


def _match_punct_label(
    line: str,
    *,
    max_words: int | None = None,
    allow_for_prefix: bool = False,
    card_chars_only: bool = False,
) -> str | None:
    """Match a sub-recipe label ending in ':' or ';', unwrapping bold and italics."""
    s = _unwrap_italics(_clean(line))
    if not s or s[-1] not in ":;":
        return None
    body = _unwrap_italics(s[:-1].rstrip())
    body = " ".join(body.split())
    if not body or _HAS_DIGIT_RE.search(body):
        return None
    if card_chars_only:
        if len(body) > 60 or not body[0].isalpha():
            return None
        if not all(ch.isalpha() or ch in " '\u2019&-" for ch in body):
            return None
    if max_words is not None:
        if not (allow_for_prefix and body.lower().startswith("for ")):
            if len(body.split()) > max_words:
                return None
    return body


def _extract_label_body(raw: str) -> str:
    text = _clean(raw)
    if _HEADING_SYNTAX_RE.match(text):
        text = _strip_trailing_hashes(text)
        text = _HEADING_SYNTAX_RE.sub("", text)
    text = _unwrap_italics(text)
    text = text.strip().rstrip(":;").strip()
    text = _unwrap_italics(text)
    return " ".join(text.split())


def _extract_label_text(raw: str) -> str | None:
    body = _extract_label_body(raw)
    if not body or len(body) > 60 or body.startswith("#"):
        return None
    return body


def _is_heading_shaped(raw_stripped: str, cleaned: str, text: str) -> bool:
    if raw_stripped.startswith(("#", "**", "__")):
        return True
    if cleaned.endswith(":"):
        return True
    words = text.split()
    if len(words) <= 2 and words and words[0][0].isupper():
        return True
    if len(words) <= 3 and words and all(w[0].isupper() for w in words):
        return True
    return False


def _trim_heading_label(raw_label: str) -> str:
    s = raw_label
    while True:
        nxt = s.strip().strip(_HEADING_LABEL_TRIM_CHARS)
        if nxt == s:
            return s
        s = nxt


def _normalize_heading_label(raw_label: str) -> str | None:
    label = _trim_heading_label(raw_label)
    if not label or len(label) > 40:
        return None
    if not label[0].isalpha():
        return None
    if not all(ch.isalpha() or ch in " '\u2019&-" for ch in label):
        return None
    words = label.split()
    if not (1 <= len(words) <= 4):
        return None
    if all(w.lower() in _LABEL_STOPWORDS for w in words):
        return None
    return label[0].upper() + label[1:]


def _classify_heading_detail(line: str) -> tuple[str, str | None, str] | None:
    raw_stripped = line.strip()
    cleaned = _clean(line)
    text = _LEADING_HASH_RE.sub("", cleaned)
    text = _strip_trailing_hashes(text).strip()
    has_colon = text.endswith(":")
    if has_colon:
        text = text[:-1].strip()
    text = " ".join(text.split())
    if not text:
        return None

    lower = text.lower()
    if _ING_HEADING_RE.fullmatch(lower):
        return ("ingredients", None, "plain")
    if _INSTR_HEADING_RE.fullmatch(lower):
        return ("instructions", None, "plain")
    if _NOTES_HEADING_RE.fullmatch(lower):
        return ("notes", None, "plain")

    for kind, pattern in (
        ("ingredients", _ING_PREFIX_HEADING_RE),
        ("instructions", _INSTR_PREFIX_HEADING_RE),
    ):
        match = pattern.fullmatch(text)
        if match:
            label = _normalize_heading_label(match.group("label"))
            if label is not None:
                return (kind, label, "prefix")
            if has_colon:
                return (kind, None, "prefix")

    if _is_heading_shaped(raw_stripped, cleaned, text):
        for kind, pattern in (
            ("ingredients", _ING_SUFFIX_HEADING_RE),
            ("instructions", _INSTR_SUFFIX_HEADING_RE),
        ):
            match = pattern.fullmatch(text)
            if match:
                label = _normalize_heading_label(match.group("label"))
                if label is not None:
                    return (kind, label, "suffix")

    return None


def _classify_heading(line: str) -> tuple[str, str | None] | None:
    detail = _classify_heading_detail(line)
    if detail is None:
        return None
    return (detail[0], detail[1])


def is_recipe_heading(line: str) -> bool:
    """Return True if line classifies as an ingredients or instructions heading."""
    detail = _classify_heading_detail(line)
    return detail is not None and detail[0] in ("ingredients", "instructions")


def _looks_like_ingredient_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if stripped.startswith("|"):
        return True
    no_bullet = _BULLET_MARKER_RE.sub("", stripped, count=1)
    cleaned = _clean(no_bullet)
    if not cleaned:
        return False
    try:
        ing = parse_ingredient_line(cleaned)
    except ValueError:
        return False
    return ing.amount is not None


def _title_from_filename(filename: str) -> str:
    base = re.split(r"[/\\]", filename)[-1]
    dot = base.rfind(".")
    if dot > 0:
        base = base[:dot]
    stem = _LINE_BREAK_RE.sub(" ", base.replace("_", " ")).strip()
    return stem or "Untitled recipe"


def _extract_title(
    preamble: list[str],
    filename: str,
    *,
    force_filename_title: bool = False,
) -> tuple[str, list[str]]:
    if force_filename_title:
        return _title_from_filename(filename), preamble
    for idx, line in enumerate(preamble):
        if not line.strip():
            continue
        if _is_bare_metadata_label(line):
            continue
        raw_stripped = line.strip()
        candidate = _clean(line)
        if _HEADING_SYNTAX_RE.match(candidate):
            candidate = _strip_trailing_hashes(candidate)
            candidate = _HEADING_SYNTAX_RE.sub("", candidate).strip()
        if (
            not candidate
            or raw_stripped.startswith("|")
            or candidate.startswith("|")
            or len(candidate) > 80
        ):
            return _title_from_filename(filename), preamble
        return candidate, preamble[:idx] + preamble[idx + 1 :]
    return _title_from_filename(filename), preamble


def _split_pipe_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [_clean(cell) for cell in s.split("|")]


def _parse_ingredient_table_row(line: str) -> list[Ingredient]:
    cells = _split_pipe_row(line)
    non_empty = [c for c in cells if c]
    if not non_empty:
        return []
    if all(_SEP_CELL_RE.fullmatch(c) for c in non_empty):
        return []
    if all(c.lower().rstrip(":") in _TABLE_HEADER_WORDS for c in non_empty):
        return []

    if len(non_empty) >= 2 and all(starts_with_amount(c) for c in non_empty):
        raw_texts = non_empty
    else:
        raw_texts = [" ".join(non_empty)]

    result: list[Ingredient] = []
    for raw_text in raw_texts:
        for piece in split_embedded_ingredients(raw_text):
            try:
                result.append(parse_ingredient_line(piece))
            except ValueError:
                continue
    return result


def _is_amount_or_amount_unit(cell: str) -> bool:
    """Return True if cell is solely an amount, or solely an amount and a unit."""
    s = " ".join(cell.split())
    s = _BULLET_MARKER_RE.sub("", s, count=1).strip()
    if not s:
        return False
    amt_match = _AMOUNT_RE.match(s)
    if not amt_match:
        return False
    after_amt = s[amt_match.end() :]
    if not after_amt.strip():
        return True
    unit_match = _UNIT_RE.match(after_amt)
    if unit_match and not after_amt[unit_match.end() :].strip():
        return True
    return False


def _strip_leading_plus(text: str) -> str:
    """Strip a leading '+' list marker (with optional spaces) when text follows."""
    s = text.strip()
    if s.startswith("+"):
        rest = s[1:].lstrip()
        if rest:
            return rest
    return s


def _parse_tabbed_ingredient_line(line: str) -> list[Ingredient]:
    raw_cells = [_clean(c) for c in line.split("\t")]
    non_empty = [c for c in raw_cells if c]
    if not non_empty:
        return []
    if len(non_empty) == 1:
        try:
            return [parse_ingredient_line(_strip_leading_plus(non_empty[0]))]
        except ValueError:
            return []
    if _is_amount_or_amount_unit(non_empty[0]):
        try:
            return [parse_ingredient_line(_strip_leading_plus(" ".join(non_empty)))]
        except ValueError:
            return []
    result: list[Ingredient] = []
    for cell in non_empty:
        for piece in split_embedded_ingredients(_strip_leading_plus(cell)):
            try:
                result.append(parse_ingredient_line(_strip_leading_plus(piece)))
            except ValueError:
                continue
    return result


def _cell_starts_with_step_marker(cell: str) -> bool:
    cleaned = _unwrap_italics(_clean(cell))
    if not cleaned:
        return False
    if _TABBED_STEP_MARKER_RE.match(cleaned):
        return True
    no_bullet = _CARD_ING_MARKER_RE.sub("", cleaned, count=1).strip()
    return bool(no_bullet) and bool(_TABBED_STEP_MARKER_RE.match(no_bullet))


def _is_tabbed_step_row(line: str) -> bool:
    stripped = line.strip()
    if "\t" not in stripped or stripped.startswith("|"):
        return False
    return any(_cell_starts_with_step_marker(cell) for cell in stripped.split("\t"))


def _has_tabbed_step_row(lines: list[str]) -> bool:
    return any(_is_tabbed_step_row(ln) for ln in lines)


def _parse_ingredients_section(
    lines: list[str], initial_label: str | None = None
) -> tuple[list[Ingredient], dict[int, str]]:
    if _has_tabbed_step_row(lines):
        return [], {}
    entries: list[tuple[str, list[Ingredient]] | tuple[str, str, str | None]] = []

    def _append_label(raw_text: str) -> None:
        body = _extract_label_body(raw_text)
        if not body:
            return
        label = body if len(body) <= 60 and not body.startswith("#") else None
        entries.append(("label", body, label))

    for line in lines:
        stripped = line.strip()
        if not stripped or _HR_RE.fullmatch(stripped):
            continue
        if _is_bare_metadata_label(stripped):
            continue
        if stripped.startswith("|"):
            row_ings = _parse_ingredient_table_row(stripped)
            if row_ings:
                entries.append(("item", row_ings))
            continue

        if "\t" in stripped:
            no_marker_tab = _ING_LIST_MARKER_RE.sub("", stripped, count=1).strip()
            if "\t" in no_marker_tab:
                row_ings = _parse_tabbed_ingredient_line(no_marker_tab)
                if row_ings:
                    entries.append(("item", row_ings))
                continue

        if _HEADING_SYNTAX_RE.match(stripped):
            _append_label(stripped)
            continue
        if (
            stripped.startswith("**") or stripped.startswith("__")
        ) and not _HAS_DIGIT_RE.search(stripped):
            _append_label(stripped)
            continue

        no_marker = _ING_LIST_MARKER_RE.sub("", stripped, count=1).strip()
        if not no_marker:
            continue
        if _HEADING_SYNTAX_RE.match(no_marker):
            _append_label(no_marker)
            continue
        if (
            no_marker.startswith("**") or no_marker.startswith("__")
        ) and not _HAS_DIGIT_RE.search(no_marker):
            _append_label(no_marker)
            continue

        cleaned = _clean(no_marker)
        if not cleaned:
            continue
        if _match_punct_label(no_marker) is not None:
            _append_label(no_marker)
            continue

        try:
            entries.append(("item", [parse_ingredient_line(_strip_leading_plus(cleaned))]))
        except ValueError:
            continue

    ingredients: list[Ingredient] = []
    groups: dict[int, str] = {}
    pending: str | None = initial_label

    def _add(ing: Ingredient) -> None:
        nonlocal pending
        if pending is not None:
            groups[len(ingredients)] = pending
            pending = None
        ingredients.append(ing)

    for idx, entry in enumerate(entries):
        if entry[0] == "item":
            for ing in entry[1]:  # type: ignore[union-attr]
                _add(ing)
        else:
            _, body, label = entry  # type: ignore[misc]
            next_is_item = idx + 1 < len(entries) and entries[idx + 1][0] == "item"
            if label is not None and next_is_item:
                pending = label
            else:
                try:
                    _add(parse_ingredient_line(body))
                except ValueError:
                    continue

    return ingredients, groups


def _parse_instruction_table_row(line: str) -> str | None:
    cells = _split_pipe_row(line)
    non_empty = [c for c in cells if c]
    if not non_empty:
        return None
    if all(_SEP_CELL_RE.fullmatch(c) for c in non_empty):
        return None
    if _ONLY_NUMBER_RE.fullmatch(non_empty[0]):
        non_empty = non_empty[1:]
    if not non_empty:
        return None
    return " ".join(" ".join(non_empty).split()) or None


def _parse_instructions_section(
    lines: list[str], initial_label: str | None = None
) -> tuple[list[str], dict[int, str]]:
    # Raw entries: (kind, text, label) where kind is
    # "marked", "unmarked", "table", "own", or "label".
    raw_entries: list[tuple[str, str, str | None]] = []
    has_marker = False

    for line in lines:
        stripped = line.strip()
        if not stripped or _HR_RE.fullmatch(stripped):
            continue
        if _is_bare_metadata_label(stripped):
            continue
        if stripped.startswith("|"):
            step = _parse_instruction_table_row(stripped)
            if step is not None:
                raw_entries.append(("table", step, None))
            continue

        cleaned = _HEADING_SYNTAX_RE.sub("", _clean(stripped))
        match = _STEP_MARKER_RE.match(cleaned)
        if match:
            has_marker = True
            body = cleaned[match.end() :]
            body = _HEADING_SYNTAX_RE.sub("", body)
            body = " ".join(body.split())
            raw_entries.append(("marked", body, None))
            continue

        is_label = False
        if not _HAS_DIGIT_RE.search(cleaned):
            if _HEADING_SYNTAX_RE.match(stripped):
                is_label = True
            elif _BOLD_ONLY_RE.match(stripped):
                is_label = True
            elif (
                _match_punct_label(cleaned, max_words=2, allow_for_prefix=True)
                is not None
            ):
                is_label = True

        detail = _classify_heading_detail(stripped)
        is_fix2_suffix = (
            detail is not None
            and detail[0] == "ingredients"
            and detail[2] == "suffix"
        )
        if is_fix2_suffix:
            if is_label or not cleaned.endswith((":", ";")):
                body = _extract_label_body(stripped)
                if body:
                    label = (
                        body
                        if len(body) <= 60 and not body.startswith("#")
                        else None
                    )
                    raw_entries.append(("label", body, label))
            else:
                body = " ".join(cleaned.split())
                if body:
                    raw_entries.append(("own", body, None))
            continue

        if is_label:
            body = _extract_label_body(stripped)
            if body:
                label = (
                    body if len(body) <= 60 and not body.startswith("#") else None
                )
                raw_entries.append(("label", body, label))
            continue

        body = " ".join(cleaned.split())
        if body:
            if match_method_prefix(body) is not None:
                raw_entries.append(("own", body, None))
            else:
                raw_entries.append(("unmarked", body, None))

    # Promote label-shaped lines only when the next non-empty entry is a step.
    entries: list[tuple[str, str]] = []
    for idx, (kind, text, label) in enumerate(raw_entries):
        if kind != "label":
            entries.append((kind, text))
            continue

        promoted = False
        if label is not None:
            for nxt_kind, nxt_text, _ in raw_entries[idx + 1 :]:
                if nxt_kind != "label" and not nxt_text:
                    continue
                if nxt_kind != "label":
                    promoted = True
                break

        if promoted and label is not None:
            entries.append(("label", label))
        else:
            entries.append(("own", text))

    if not has_marker:
        steps: list[str] = []
        groups: dict[int, str] = {}
        pending: str | None = initial_label
        for kind, text in entries:
            if kind == "label":
                pending = text
            elif text:
                if pending is not None:
                    groups[len(steps)] = pending
                    pending = None
                steps.append(text)
        return steps, groups

    raw_steps: list[list[str | None]] = []  # [step_text, group_label]
    pending = initial_label
    after_label = False

    for kind, text in entries:
        if kind == "label":
            pending = text
            after_label = True
        elif kind in ("marked", "table", "own"):
            raw_steps.append([text, pending])
            pending = None
            after_label = False
        else:
            if not raw_steps or after_label:
                raw_steps.append([text, pending])
                pending = None
                after_label = False
            elif raw_steps[-1][0]:
                raw_steps[-1][0] = f"{raw_steps[-1][0]} {text}"
            else:
                raw_steps[-1][0] = text

    steps = []
    groups = {}
    carry_label: str | None = None
    for step_text, step_label in raw_steps:
        if step_label is not None:
            carry_label = step_label
        if step_text:
            if carry_label is not None:
                groups[len(steps)] = carry_label
                carry_label = None
            steps.append(step_text)
    return steps, groups


def _clean_free_text(lines: list[str]) -> str | None:
    out: list[str] = []
    for line in lines:
        if _is_bare_metadata_label(line):
            continue
        cleaned = _FREE_TEXT_PREFIX_RE.sub("", _clean(line))
        if not cleaned:
            if out and out[-1] != "":
                out.append("")
        else:
            if cleaned.startswith("#"):
                cleaned = "\\" + cleaned
            out.append(cleaned)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out) if out else None


def _split_trailing_web_link(line: str) -> tuple[str, str] | None:
    """Return the text before a final Markdown/plain HTTP link and the link itself."""
    stripped = line.rstrip()
    if not stripped:
        return None

    trailing_punctuation = ""
    while stripped and stripped[-1] in ".,;:!?":
        trailing_punctuation = stripped[-1] + trailing_punctuation
        stripped = stripped[:-1]

    def story_prefix(before_link: str) -> str:
        prefix = before_link.rstrip()
        if prefix and trailing_punctuation and prefix[-1] not in ".,;:!?":
            prefix += trailing_punctuation
        return prefix

    if stripped.endswith(")"):
        link_start = stripped.rfind("[")
        if link_start != -1:
            candidate = stripped[link_start:]
            _label, href = source_link(candidate)
            if href is not None:
                return story_prefix(stripped[:link_start]), candidate

    token_start = len(stripped)
    while token_start > 0 and not stripped[token_start - 1].isspace():
        token_start -= 1
    candidate = stripped[token_start:]
    _label, href = source_link(candidate)
    if href is None or not candidate.lower().startswith(("http://", "https://")):
        return None
    return story_prefix(stripped[:token_start]), candidate


def _extract_story_source(lines: list[str]) -> tuple[list[str], str | None]:
    for idx in range(len(lines) - 1, -1, -1):
        split = _split_trailing_web_link(lines[idx])
        if split is None:
            continue
        story_text, source = split
        updated = list(lines)
        updated[idx] = story_text
        return updated, source
    return lines, None


def _move_story_source_to_info(
    story_lines: list[str], info: dict[str, str]
) -> list[str]:
    if "Source" in info:
        return story_lines
    updated, source = _extract_story_source(story_lines)
    if source is not None:
        info["Source"] = source
        info["Source type"] = "Website"
    return updated


def _strip_md_images(line: str) -> tuple[str, bool]:
    """Remove every Markdown image ![...](...) from line in linear time."""
    if "![" not in line:
        return line, False

    out: list[str] = []
    emit_from = 0
    search_from = 0
    removed = False
    n = len(line)

    while search_from < n:
        start = line.find("![", search_from)
        if start == -1:
            break
        close_bracket = line.find("]", start + 2)
        if close_bracket == -1:
            break
        if close_bracket + 1 >= n or line[close_bracket + 1] != "(":
            search_from = close_bracket + 1
            continue
        close_paren = line.find(")", close_bracket + 2)
        if close_paren == -1:
            break
        out.append(line[emit_from:start])
        emit_from = close_paren + 1
        search_from = close_paren + 1
        removed = True

    if not removed:
        return line, False
    out.append(line[emit_from:])
    return "".join(out), True


def _strip_label_sep(rest: str) -> str | None:
    """Match leading r'\\s*:?\\s+' in linear time and return the remainder."""
    if not rest:
        return None
    if rest[0] == ":":
        rest = rest[1:]
        if not rest or not rest[0].isspace():
            return None
        return rest.lstrip()
    if rest[0].isspace():
        rest = rest.lstrip()
        if rest.startswith(":"):
            rest = rest[1:]
            if not rest or not rest[0].isspace():
                return None
            return rest.lstrip()
        return rest
    return None


_SOURCE_RELATION_PHRASES: tuple[tuple[str, str, str], ...] = (
    ("based", "on", "Based on"),
    ("inspired", "by", "Inspired by"),
    ("adapted", "from", "Modified from"),
    ("modified", "from", "Modified from"),
)
_U_TAG_RE = re.compile(r"</?u>", re.IGNORECASE)
_MD_ESCAPE_RE = re.compile(r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~])")
_INTERNAL_SENTENCE_BREAK_RE = re.compile(r"[.!?]\s")


def _match_source_relation_lead(text: str) -> tuple[str, str] | None:
    """Match lead phrase + optional 'this/the/a recipe' + separator in linear time."""
    low = text.lower()
    relation: str | None = None
    pos = 0
    for w1, w2, rel in _SOURCE_RELATION_PHRASES:
        if not low.startswith(w1):
            continue
        p = len(w1)
        if p >= len(low) or not low[p].isspace():
            continue
        while p < len(low) and low[p].isspace():
            p += 1
        if not low.startswith(w2, p):
            continue
        relation = rel
        pos = p + len(w2)
        break
    if relation is None:
        return None

    p = pos
    if p < len(low) and low[p].isspace():
        while p < len(low) and low[p].isspace():
            p += 1
        for det in ("this", "the", "a"):
            if low.startswith(det, p):
                p2 = p + len(det)
                if p2 < len(low) and low[p2].isspace():
                    while p2 < len(low) and low[p2].isspace():
                        p2 += 1
                    if low.startswith("recipe", p2):
                        p3 = p2 + len("recipe")
                        if p3 == len(low) or low[p3] == ":" or low[p3].isspace():
                            pos = p3
                            break

    rest = _strip_label_sep(text[pos:])
    if not rest:
        return None
    return relation, rest


def _match_source_relation_line(cleaned: str) -> tuple[str, str] | None:
    """Match a leading 'Based on / Inspired by / Adapted from / Modified from' URL line."""
    text = _clean(cleaned)
    if not text:
        return None
    lead = _match_source_relation_lead(text)
    if lead is None:
        return None
    relation, rest = lead

    if rest.startswith("["):
        idx = 1
        n = len(rest)
        close_bracket = -1
        while idx < n:
            ch = rest[idx]
            if ch == "\\" and idx + 1 < n:
                idx += 2
                continue
            if ch == "]":
                close_bracket = idx
                break
            idx += 1
        if (
            close_bracket == -1
            or close_bracket + 1 >= n
            or rest[close_bracket + 1] != "("
        ):
            return None
        url_start = close_bracket + 2
        depth = 0
        close_paren = -1
        for j in range(url_start, n):
            ch = rest[j]
            if ch.isspace() or ch in '"<>':
                return None
            if ch == "(":
                depth += 1
            elif ch == ")":
                if depth == 0:
                    close_paren = j
                    break
                depth -= 1
        if close_paren != n - 1:
            return None
        url = rest[url_start:close_paren]
        low_url = url.lower()
        if low_url.startswith("https://"):
            scheme_len = 8
        elif low_url.startswith("http://"):
            scheme_len = 7
        else:
            return None
        if len(url) <= scheme_len:
            return None
        return relation, url

    if any(ch.isspace() for ch in rest):
        return None
    bare = _U_TAG_RE.sub("", rest)
    bare = _MD_ESCAPE_RE.sub(r"\1", bare)
    if not bare or any(ch.isspace() or ch in '"<>' for ch in bare):
        return None
    low_bare = bare.lower()
    if low_bare.startswith("https://"):
        scheme_len = 8
    elif low_bare.startswith("http://"):
        scheme_len = 7
    elif low_bare.startswith("www."):
        scheme_len = 4
    else:
        return None
    if len(bare) <= scheme_len:
        return None
    return relation, bare


def _match_source_line(cleaned: str) -> str | None:
    """Match (?i)^source\\s*:?\\s+(https?://\\S+|www\\.\\S+)$ and return the URL."""
    if len(cleaned) <= 6 or cleaned[:6].lower() != "source":
        return None
    url = _strip_label_sep(cleaned[6:])
    if not url:
        return None
    low = url.lower()
    if low.startswith("https://"):
        scheme_len = 8
    elif low.startswith("http://"):
        scheme_len = 7
    elif low.startswith("www."):
        scheme_len = 4
    else:
        return None
    if len(url) <= scheme_len or any(ch.isspace() for ch in url):
        return None
    return url


def _match_metadata_line(cleaned: str) -> tuple[str | None, str, str] | None:
    """Match a recipe-app metadata line; return (info_key_or_None, display_label, value)."""
    if not cleaned:
        return None
    low = cleaned.lower()
    for label_key, info_key, display_label in _METADATA_LABELS:
        if low.startswith(label_key):
            value = _strip_label_sep(cleaned[len(label_key) :])
            if value is None:
                return None
            if not (1 <= len(value) <= 60):
                return None
            if "\t" in value or value[-1] in ".!?":
                return None
            if info_key in {"Prep time", "Cook time", "Total time"} and not (
                _looks_like_time_value(value)
            ):
                return None
            return info_key, display_label, value
    return None


def _match_credit_label(cleaned: str) -> str | None:
    """The name in 'From: Ann Lee' / 'Submitted by: Ann Lee' / 'Shared by: Ann Lee', else None."""
    match = _CREDIT_LABEL_RE.match(cleaned.strip())
    if match is None:
        return None
    name = " ".join(match.group("name").split())
    if not (1 <= len(name) <= 80) or "\t" in name or "|" in name or name[-1] in "!?":
        return None
    return name


def _match_time_metadata_line(
    cleaned: str,
) -> tuple[str | None, str, str] | None:
    """Match a supported web-recipe time label and value on one line."""
    if not cleaned:
        return None
    low = cleaned.lower()
    for label, info_key, display_label in _TIME_LABELS:
        if not low.startswith(label):
            continue
        value = _strip_label_sep(cleaned[len(label) :])
        if value is None or not _looks_like_time_value(value):
            return None
        return info_key, display_label, value
    return None


def _match_bare_time_label(cleaned: str) -> tuple[str | None, str] | None:
    normalized = cleaned.strip().rstrip(":").strip().lower()
    for label, info_key, display_label in _TIME_LABELS:
        if normalized == label:
            return info_key, display_label
    return None


def _looks_like_time_value(value: str) -> bool:
    return (
        1 <= len(value) <= 60
        and "\t" not in value
        and "|" not in value
        and _TIME_VALUE_RE.fullmatch(value) is not None
    )


def _match_inline_time_summary(
    cleaned: str,
) -> list[tuple[str | None, str, str]] | None:
    if "|" not in cleaned:
        return None
    parts = [part.strip() for part in cleaned.split("|")]
    if len(parts) < 2 or any(not part for part in parts):
        return None
    matches = [_match_time_metadata_line(part) for part in parts]
    if any(match is None for match in matches):
        return None
    return [match for match in matches if match is not None]


def _store_time_metadata(
    match: tuple[str | None, str, str],
    meta_info: dict[str, str],
    story_lines: list[tuple[int, str]],
    orig_idx: int,
) -> None:
    info_key, display_label, value = match
    if info_key is None:
        story_lines.append((orig_idx, f"{display_label}: {value}"))
    elif info_key not in meta_info:
        meta_info[info_key] = value
    else:
        story_lines.append((orig_idx, f"{display_label}: {value}"))


def _preprocess_lines_with_map(
    raw_lines: list[str],
) -> tuple[list[str], list[int], dict[str, str], list[str], str | None, bool]:
    """Run pre-pass, keeping a mapping from output line index to raw_lines index."""
    after_images: list[tuple[int, str]] = []
    for orig_idx, line in enumerate(raw_lines):
        stripped_img, removed = _strip_md_images(line)
        if removed:
            stripped_img = stripped_img.rstrip()
            if not stripped_img:
                continue
            after_images.append((orig_idx, stripped_img))
        else:
            after_images.append((orig_idx, line))

    kept: list[str] = []
    orig_map: list[int] = []
    meta_info: dict[str, str] = {}
    meta_notes: list[str] = []
    source_urls: list[str] = []
    seen_non_blank = False
    first_was_metadata = False
    has_source_relation = False

    idx = 0
    while idx < len(after_images):
        orig_idx, line = after_images[idx]
        if not line.strip():
            kept.append(line)
            orig_map.append(orig_idx)
            idx += 1
            continue

        is_first = not seen_non_blank
        seen_non_blank = True

        cleaned = _clean(line)

        inline_times = _match_inline_time_summary(cleaned)
        if inline_times is not None:
            if is_first:
                first_was_metadata = True
            time_story_lines: list[tuple[int, str]] = []
            for match in inline_times:
                _store_time_metadata(match, meta_info, time_story_lines, orig_idx)
            for story_orig_idx, story_line in time_story_lines:
                kept.append(story_line)
                orig_map.append(story_orig_idx)
            idx += 1
            continue

        bare_time = _match_bare_time_label(cleaned)
        if bare_time is not None:
            value_idx = idx + 1
            while (
                value_idx < len(after_images)
                and not after_images[value_idx][1].strip()
            ):
                value_idx += 1
            if value_idx < len(after_images):
                value_orig_idx, value_line = after_images[value_idx]
                value = _clean(value_line)
                if _looks_like_time_value(value):
                    if is_first:
                        first_was_metadata = True
                    info_key, display_label = bare_time
                    time_story_lines = []
                    _store_time_metadata(
                        (info_key, display_label, value),
                        meta_info,
                        time_story_lines,
                        value_orig_idx,
                    )
                    for story_orig_idx, story_line in time_story_lines:
                        kept.append(story_line)
                        orig_map.append(story_orig_idx)
                    idx = value_idx + 1
                    continue

        time_meta = _match_time_metadata_line(cleaned)
        if time_meta is not None:
            if is_first:
                first_was_metadata = True
            time_story_lines = []
            _store_time_metadata(time_meta, meta_info, time_story_lines, orig_idx)
            for story_orig_idx, story_line in time_story_lines:
                kept.append(story_line)
                orig_map.append(story_orig_idx)
            idx += 1
            continue

        src_url = _match_source_line(cleaned)
        if src_url is not None:
            source_urls.append(src_url)
            idx += 1
            continue

        if not has_source_relation:
            src_rel = _match_source_relation_line(cleaned)
            if src_rel is not None:
                relation, source = src_rel
                meta_info["Source relation"] = relation
                meta_info["Source"] = source
                has_source_relation = True
                # A document that opens with this line has no title of its own.
                if is_first:
                    first_was_metadata = True
                idx += 1
                continue

        credit = _match_credit_label(cleaned)
        if credit is not None:
            if is_first:
                first_was_metadata = True
            meta_info.setdefault("Shared by", credit)
            idx += 1
            continue

        meta = _match_metadata_line(cleaned)
        if meta is not None:
            if is_first:
                first_was_metadata = True
            info_key, display_label, value = meta
            if info_key is None:
                meta_notes.append(f"{display_label}: {value}")
            elif info_key not in meta_info:
                meta_info[info_key] = value
            else:
                meta_notes.append(f"{display_label}: {value}")
            idx += 1
            continue

        kept.append(line)
        orig_map.append(orig_idx)
        idx += 1

    source_note = " ".join(source_urls) if source_urls else None
    return kept, orig_map, meta_info, meta_notes, source_note, first_was_metadata


def _preprocess_lines(
    raw_lines: list[str],
) -> tuple[list[str], dict[str, str], list[str], str | None, bool]:
    """Run pre-pass: remove Markdown images, Source lines, and metadata lines."""
    kept, _orig_map, meta_info, meta_notes, source_note, first_was_metadata = (
        _preprocess_lines_with_map(raw_lines)
    )
    return kept, meta_info, meta_notes, source_note, first_was_metadata


_INLINE_HEADING_KEYWORDS: tuple[tuple[str, bool], ...] = (
    ("directions", False),
    ("instructions", False),
    ("comments", True),
    ("comment", True),
)


def _split_inline_heading(line: str) -> tuple[str, str] | None:
    """Split 'Directions[:] Text' or 'Comments[:] Text' into (heading, rest) in linear time."""
    if _classify_heading_detail(line) is not None:
        return None
    cleaned = _clean(line)
    if not cleaned:
        return None
    low = cleaned.lower()
    for kw, allow_lower_after_colon in _INLINE_HEADING_KEYWORDS:
        kw_len = len(kw)
        if len(cleaned) <= kw_len or not low.startswith(kw):
            continue
        after_kw = cleaned[kw_len:]
        has_colon = after_kw.lstrip().startswith(":")
        rest = _strip_label_sep(after_kw)
        if not rest:
            return None
        if rest[0].isupper() or (allow_lower_after_colon and has_colon):
            return cleaned[:kw_len], rest
        return None
    return None


def _expand_inline_headings_with_map(
    lines: list[str], orig_map: list[int]
) -> tuple[list[str], list[int]]:
    """Expand inline Directions/Instructions/Comments lines before section splitting."""
    out_lines: list[str] = []
    out_map: list[int] = []
    for line, orig_idx in zip(lines, orig_map):
        split = _split_inline_heading(line)
        if split is not None:
            heading_word, rest = split
            out_lines.append(heading_word)
            out_map.append(orig_idx)
            out_lines.append(rest)
            out_map.append(orig_idx)
        else:
            out_lines.append(line)
            out_map.append(orig_idx)
    return out_lines, out_map


def _expand_inline_notes_only(lines: list[str]) -> list[str]:
    """Expand inline Comments lines when _parse_card is called directly."""
    out: list[str] = []
    for line in lines:
        split = _split_inline_heading(line)
        if split is not None and _is_notes_heading(split[0]):
            out.append(split[0])
            out.append(split[1])
        else:
            out.append(line)
    return out


def _card_cells(line: str) -> list[str]:
    return [c.strip() for c in line.split("\t") if c.strip()]


def _is_tabbed_row(line: str) -> bool:
    return "\t" in line and bool(_card_cells(line))


def _is_sentence_like(text: str) -> bool:
    s = text.strip()
    if not s:
        return False
    return s[-1] in ".!?" or len(s.split()) > 6


def _is_notes_heading(line: str) -> bool:
    detail = _classify_heading_detail(line)
    return detail is not None and detail[0] == "notes"


def _is_parenthetical_line(line: str) -> bool:
    if "\t" in line:
        return False
    s = line.strip()
    return len(s) >= 2 and s[0] == "(" and s[-1] == ")"


def _match_card_label(line: str) -> str | None:
    if "\t" in line:
        return None
    return _match_punct_label(line, max_words=3, card_chars_only=True)


def _is_amount_line(line: str) -> bool:
    if "\t" in line:
        return False
    s = line.strip()
    if not s:
        return False
    no_marker = _CARD_ING_MARKER_RE.sub("", s, count=1).strip()
    if not no_marker or _STEP_NUM_RE.match(no_marker):
        return False
    return starts_with_amount(no_marker) and not _is_sentence_like(no_marker)


def _has_amount_run(lines: list[str], min_run: int = 3) -> bool:
    run = 0
    for ln in lines:
        if not ln.strip():
            continue
        if _is_amount_line(ln):
            run += 1
            if run >= min_run:
                return True
        else:
            run = 0
    return False


def _has_tabbed_step_cell(lines: list[str]) -> bool:
    for ln in lines:
        if "\t" not in ln:
            continue
        for cell in _card_cells(ln):
            if _TABBED_STEP_MARKER_RE.match(cell):
                return True
    return False


def _is_short_ingredient_line(line: str) -> bool:
    if "\t" in line:
        return False
    text = line.strip()
    if not text:
        return False
    if _match_card_label(line) is not None:
        return False
    if _STEP_NUM_RE.match(text):
        return False
    unwrapped = _unwrap_italics(_clean(text))
    if unwrapped.endswith((":", ";")):
        return False
    if _is_sentence_like(text):
        return False
    if _classify_heading_detail(line) is not None:
        return False
    return len(text.split()) <= 5


def _is_contributor_name(text: str) -> bool:
    s = text.strip()
    if not s or "\t" in s:
        return False
    if not all(ch.isalpha() or ch in " .'-\u2019" for ch in s):
        return False
    words = s.split()
    if not (2 <= len(words) <= 4):
        return False
    if not all(w[0].isupper() for w in words):
        return False
    return any(ch.islower() for ch in s)


def _is_all_caps(text: str) -> bool:
    letters = 0
    for ch in text:
        if ch.isalpha():
            letters += 1
            if not ch.isupper() and (ch.islower() or ch.istitle()):
                return False
    return letters >= 2


def _cap_first_letter(word: str) -> str:
    low = word.lower()
    for idx, ch in enumerate(low):
        if ch.isalpha():
            return low[:idx] + ch.upper() + low[idx + 1 :]
    return low


def _title_case_all_caps(text: str) -> str:
    words = text.split()
    out: list[str] = []
    for idx, word in enumerate(words):
        low = word.lower()
        if idx > 0 and low in _SMALL_TITLE_WORDS:
            out.append(low)
        else:
            out.append(_cap_first_letter(word))
    return " ".join(out)


def _is_title_case(text: str) -> bool:
    words = text.split()
    if not words or not any(ch.isalpha() for ch in text):
        return False
    for idx, word in enumerate(words):
        first_alpha: str | None = None
        for ch in word:
            if ch.isalpha():
                first_alpha = ch
                break
        if first_alpha is None:
            continue
        if idx == 0:
            if not first_alpha.isupper():
                return False
        elif word.lower() in _SMALL_TITLE_WORDS:
            continue
        elif not first_alpha.isupper():
            return False
    return True


def _split_caps_title_and_contributor(line: str) -> tuple[str, str | None]:
    """Split an untabbed title line if it is ALL CAPS words followed by a contributor name."""
    words = line.split()
    if len(words) < 3:
        return " ".join(words), None

    caps_end = 0
    while caps_end < len(words) and not any(ch.islower() for ch in words[caps_end]):
        caps_end += 1

    if caps_end == 0 or caps_end == len(words):
        return " ".join(words), None

    left = " ".join(words[:caps_end])
    right = " ".join(words[caps_end:])
    if _is_all_caps(left) and _is_contributor_name(right):
        return left, right

    # Allow initials like "J. R." before a surname ("J. R. Smith").
    split_at = caps_end
    while (
        split_at > 1
        and _INITIAL_WORD_RE.fullmatch(words[split_at - 1])
        and len(words) - (split_at - 1) <= 4
    ):
        split_at -= 1

    if split_at != caps_end:
        left2 = " ".join(words[:split_at])
        right2 = " ".join(words[split_at:])
        if _is_all_caps(left2) and _is_contributor_name(right2):
            return left2, right2

    return " ".join(words), None


def _split_title_and_contributor(line: str) -> tuple[str, str | None]:
    """Split an untabbed title line by ALL CAPS rule or by a run of 4+ spaces."""
    left, contributor = _split_caps_title_and_contributor(line)
    if contributor is not None:
        return left, contributor

    s = line.strip()
    idx = s.rfind("    ")
    if idx != -1:
        left_end = idx
        while left_end > 0 and s[left_end - 1] == " ":
            left_end -= 1
        right_start = idx + 4
        while right_start < len(s) and s[right_start] == " ":
            right_start += 1
        cand_left = " ".join(s[:left_end].split())
        cand_right = " ".join(s[right_start:].split())
        if (
            cand_left
            and cand_right
            and not _is_amount_line(cand_left)
            and _is_contributor_name(cand_right)
        ):
            return cand_left, cand_right

    return left, None


def _is_card_header_line(
    line: str, *, is_block_start: bool, has_steps: bool
) -> bool:
    if "\t" not in line:
        return False
    cells = _card_cells(line)
    if len(cells) != 2:
        return False
    first, second = cells
    if _HAS_DIGIT_RE.search(first) or any(ch.isdigit() for ch in first):
        return False
    if starts_with_amount(first):
        return False
    if not _is_contributor_name(second):
        return False
    if _is_all_caps(first):
        return True
    if is_block_start and has_steps and _is_title_case(first):
        return True
    return False


def _classify_ingredient_block(block_lines: list[str]) -> tuple[bool, int]:
    """Return (is_ingredient_block, trailing_short_lines_used)."""
    if any(_is_tabbed_row(ln) for ln in block_lines):
        return True, 0
    k = 0
    while k < len(block_lines) and _is_amount_line(block_lines[k]):
        k += 1
    if k == 0:
        return False, 0
    tail = block_lines[k:]
    if not tail:
        return True, 0
    if len(tail) <= 2 and all(_is_short_ingredient_line(ln) for ln in tail):
        return True, len(tail)
    return False, 0


def _is_ingredient_block(block_lines: list[str]) -> bool:
    is_ing, _ = _classify_ingredient_block(block_lines)
    return is_ing


def _has_confident_tabbed_row(lines: list[str]) -> bool:
    for ln in lines:
        if "\t" not in ln:
            continue
        cells = _card_cells(ln)
        if len(cells) >= 2 and any(starts_with_amount(c) for c in cells):
            return True
    return False


def _parse_card_prose_block(block_lines: list[str]) -> list[str]:
    """Parse a card prose block, splitting on leading numbered step markers."""
    block_lines = [ln for ln in block_lines if not _is_bare_metadata_label(ln)]
    has_marker = any(_CARD_STEP_MARKER_RE.match(ln.strip()) for ln in block_lines)
    if not has_marker:
        step = " ".join(" ".join(block_lines).split())
        return [step] if step else []

    steps: list[str] = []
    for ln in block_lines:
        s = ln.strip()
        if not s:
            continue
        match = _CARD_STEP_MARKER_RE.match(s)
        if match:
            body = " ".join(s[match.end() :].split())
            if body:
                steps.append(body)
        else:
            collapsed = " ".join(s.split())
            if collapsed:
                if steps:
                    steps[-1] = f"{steps[-1]} {collapsed}"
                else:
                    steps.append(collapsed)
    return steps


def _card_first_and_body_start(
    lines: list[str], *, force_filename_title: bool
) -> tuple[int, int] | None:
    first_idx: int | None = None
    for idx, ln in enumerate(lines):
        if ln.strip() and not _is_bare_metadata_label(ln):
            first_idx = idx
            break
    if first_idx is None:
        return None
    first_cells = _card_cells(lines[first_idx])
    if force_filename_title or (first_cells and starts_with_amount(first_cells[0])):
        body_start = first_idx
    else:
        body_start = first_idx + 1
    return first_idx, body_start


def _build_card_items(
    lines: list[str], body_start: int
) -> list[
    tuple[str, str, str]
    | tuple[str, int, str]
    | tuple[str, list[tuple[int, str, bool]], bool]
]:
    """Split card body into raw blocks separated by blank lines, then split at notes/labels."""
    raw_blocks: list[tuple[list[tuple[int, str]], bool]] = []
    cur_raw: list[tuple[int, str]] = []
    saw_blank = False
    for rel_idx, ln in enumerate(lines[body_start:]):
        abs_idx = body_start + rel_idx
        if not ln.strip():
            if cur_raw:
                raw_blocks.append((cur_raw, saw_blank))
                cur_raw = []
            saw_blank = True
        else:
            cur_raw.append((abs_idx, ln))
    if cur_raw:
        raw_blocks.append((cur_raw, saw_blank))

    items: list[
        tuple[str, str, str]
        | tuple[str, int, str]
        | tuple[str, list[tuple[int, str, bool]], bool]
    ] = []
    for raw_block, preceded_by_blank in raw_blocks:
        cur_sub: list[tuple[int, str, bool]] = []
        sub_preceded_by_blank = preceded_by_blank
        for pos, (abs_idx, ln) in enumerate(raw_block):
            if _is_notes_heading(ln):
                if cur_sub:
                    items.append(("subblock", cur_sub, sub_preceded_by_blank))
                    cur_sub = []
                items.append(("notes_heading", abs_idx, ln.strip()))
                sub_preceded_by_blank = False
                continue
            label_text = _match_card_label(ln)
            if label_text is not None:
                if cur_sub:
                    items.append(("subblock", cur_sub, sub_preceded_by_blank))
                    cur_sub = []
                items.append(("label", label_text, ln.strip()))
                sub_preceded_by_blank = False
            else:
                cur_sub.append((abs_idx, ln, pos == 0))
        if cur_sub:
            items.append(("subblock", cur_sub, sub_preceded_by_blank))
    return items


def _scan_card_headers(
    lines: list[str], *, force_filename_title: bool = False
) -> list[int]:
    """Return indices in lines where subsequent recipe cards start (empty if single card)."""
    pos = _card_first_and_body_start(lines, force_filename_title=force_filename_title)
    if pos is None:
        return []
    first_idx, body_start = pos

    if _has_tabbed_step_cell(lines[first_idx:]):
        return []

    body_lines = lines[body_start:]
    has_confident = _has_confident_tabbed_row(body_lines) or _has_amount_run(
        body_lines, min_run=3
    )
    if not has_confident:
        return []

    items = _build_card_items(lines, body_start)
    split_indices: list[int] = []
    seen_ingredient_block = False
    has_steps = False
    in_notes = False
    trailing_short_budget = 0

    for item in items:
        if item[0] == "notes_heading":
            in_notes = True
            trailing_short_budget = 0
            continue
        if item[0] == "label":
            if not in_notes:
                trailing_short_budget = 0
            continue

        _, line_entries, _ = item  # type: ignore[misc]
        segment: list[tuple[int, str, bool]] = []
        for line_idx, ln, is_raw_start in line_entries:
            if line_idx > first_idx and _is_card_header_line(
                ln, is_block_start=is_raw_start, has_steps=has_steps
            ):
                split_indices.append(line_idx)
                segment = []
                seen_ingredient_block = False
                has_steps = False
                in_notes = False
                trailing_short_budget = 0
            else:
                segment.append((line_idx, ln, is_raw_start))

        if not segment or in_notes:
            continue

        seg_lines = [ln for _, ln, _ in segment]
        if not seen_ingredient_block:
            p = 0
            while p < len(seg_lines) and _is_parenthetical_line(seg_lines[p]):
                p += 1
            seg_lines = seg_lines[p:]
            if not seg_lines:
                continue

        is_ing_block, trailing_used = _classify_ingredient_block(seg_lines)
        if is_ing_block:
            seen_ingredient_block = True
            if any(_is_tabbed_row(ln) for ln in seg_lines):
                tabbed_flags = [_is_tabbed_row(ln) for ln in seg_lines]
                for idx_b, ln_b in enumerate(seg_lines):
                    if tabbed_flags[idx_b]:
                        continue
                    adj = (idx_b > 0 and tabbed_flags[idx_b - 1]) or (
                        idx_b + 1 < len(seg_lines) and tabbed_flags[idx_b + 1]
                    )
                    if not _is_amount_line(ln_b) and not (
                        adj and _is_short_ingredient_line(ln_b)
                    ):
                        if ln_b.strip():
                            has_steps = True
                trailing_short_budget = 0
            else:
                trailing_short_budget = 2 - trailing_used
        elif (
            seen_ingredient_block
            and not has_steps
            and trailing_short_budget > 0
            and len(seg_lines) == 1
            and _is_short_ingredient_line(seg_lines[0])
        ):
            trailing_short_budget -= 1
        elif seen_ingredient_block:
            has_steps = True
            trailing_short_budget = 0

    return split_indices


def _split_sections(
    lines: list[str],
) -> tuple[list[str], list[tuple[str, str | None, list[str]]]]:
    preamble: list[str] = []
    sections: list[tuple[str, str | None, list[str]]] = []
    current_kind: str | None = None
    current_label: str | None = None
    current_lines: list[str] = []

    for idx, line in enumerate(lines):
        heading = _classify_heading_detail(line)
        if heading is not None:
            kind, label, form = heading
            if (
                current_kind == "instructions"
                and kind == "ingredients"
                and form == "suffix"
            ):
                next_non_blank: str | None = None
                for look_ahead in lines[idx + 1 :]:
                    if look_ahead.strip():
                        next_non_blank = look_ahead
                        break
                if next_non_blank is None or not _looks_like_ingredient_line(
                    next_non_blank
                ):
                    current_lines.append(line)
                    continue

            if current_kind is not None:
                sections.append((current_kind, current_label, current_lines))
            current_kind, current_label = kind, label
            current_lines = []
        elif current_kind is None:
            preamble.append(line)
        else:
            current_lines.append(line)

    if current_kind is not None:
        sections.append((current_kind, current_label, current_lines))

    return preamble, sections


def _is_bare_metadata_label(line: str) -> bool:
    """Return whether a resolved line is an exact metadata label with no value."""
    return _BARE_METADATA_LABEL_RE.fullmatch(_clean(line)) is not None


def split_cards(text: str) -> list[str]:
    """Split a multi-card text into contiguous original line chunks, or return [text]."""
    if not text:
        return [text]

    raw_lines = [ln.replace("\xa0", " ") for ln in text.splitlines()]
    pre_lines, pre_map, _mi, _mn, _sn, first_was_metadata = _preprocess_lines_with_map(
        raw_lines
    )
    lines, orig_map = _expand_inline_headings_with_map(pre_lines, pre_map)
    _preamble, sections = _split_sections(lines)
    if any(kind in ("ingredients", "instructions") for kind, _, _ in sections):
        return [text]

    split_indices = _scan_card_headers(lines, force_filename_title=first_was_metadata)
    if not split_indices:
        return [text]

    orig_cuts = sorted({orig_map[idx] for idx in split_indices if orig_map[idx] > 0})
    if not orig_cuts:
        return [text]

    orig_lines_ke = text.splitlines(keepends=True)
    chunks: list[str] = []
    start = 0
    for cut in orig_cuts:
        chunks.append("".join(orig_lines_ke[start:cut]))
        start = cut
    chunks.append("".join(orig_lines_ke[start:]))
    return chunks


def _parse_card(
    lines: list[str],
    filename: str,
    *,
    meta_info: dict[str, str] | None = None,
    meta_notes: list[str] | None = None,
    source_note: str | None = None,
    force_filename_title: bool = False,
) -> ParseResult | None:
    """Parse a headingless recipe card, returning None to fall back to default behavior."""
    lines = _expand_inline_notes_only(lines)
    pos = _card_first_and_body_start(lines, force_filename_title=force_filename_title)
    if pos is None:
        return None
    first_idx, body_start = pos

    if _has_tabbed_step_cell(lines[first_idx:]):
        return None

    first_line = lines[first_idx]
    first_cells = _card_cells(first_line)
    contributor: str | None = None

    if body_start == first_idx:
        title = _title_from_filename(filename)
    else:
        if "\t" in first_line:
            raw_title = " ".join(first_cells[0].split())
            rest_cells = [" ".join(c.split()) for c in first_cells[1:]]
            contributor = " ".join(rest_cells) or None
        else:
            raw_title, contributor = _split_title_and_contributor(first_line)
        title = _title_case_all_caps(raw_title) if _is_all_caps(raw_title) else raw_title

    body_lines = lines[body_start:]
    has_confident = _has_confident_tabbed_row(body_lines) or _has_amount_run(
        body_lines, min_run=3
    )
    if not has_confident:
        return None

    if _scan_card_headers(lines, force_filename_title=force_filename_title):
        return ParseResult(
            recipe=None,
            missing=["ingredients", "instructions"],
            several_recipes=True,
        )

    items = _build_card_items(lines, body_start)

    ingredients: list[Ingredient] = []
    ingredient_groups: dict[int, str] = {}
    instructions: list[str] = []
    instruction_groups: dict[int, str] = {}
    story_lines: list[str] = []
    card_notes_lines: list[str] = []

    seen_ingredient_block = False
    trailing_short_budget = 0
    pending_ing_label: str | None = None
    pending_step_label: str | None = None
    current_label_raw: str | None = None
    current_label_used = False

    def _add_ingredient(ing: Ingredient) -> None:
        nonlocal pending_ing_label, current_label_used
        if pending_ing_label is not None:
            ingredient_groups[len(ingredients)] = pending_ing_label
            pending_ing_label = None
            current_label_used = True
        ingredients.append(ing)

    def _add_step(step_text: str) -> None:
        nonlocal pending_ing_label, pending_step_label, current_label_used
        if pending_step_label is not None:
            instruction_groups[len(instructions)] = pending_step_label
            pending_step_label = None
            pending_ing_label = None
            current_label_used = True
        instructions.append(step_text)

    def _flush_unused_label() -> None:
        nonlocal current_label_raw, current_label_used
        if current_label_raw is not None and not current_label_used:
            card_notes_lines.append(current_label_raw)
        current_label_raw = None
        current_label_used = False

    for item in items:
        if item[0] == "notes_heading":
            _, notes_line_idx, _ = item  # type: ignore[misc]
            _flush_unused_label()
            rest_notes = lines[notes_line_idx + 1 :]
            if any(ln.strip() for ln in rest_notes):
                if card_notes_lines:
                    card_notes_lines.append("")
                card_notes_lines.extend(rest_notes)
            break

        if item[0] == "label":
            _, label_text, raw_label_line = item  # type: ignore[misc]
            _flush_unused_label()
            if _is_bare_metadata_label(raw_label_line):
                continue
            pending_ing_label = label_text
            pending_step_label = label_text
            current_label_raw = raw_label_line
            current_label_used = False
            trailing_short_budget = 0
            continue

        _, line_entries, preceded_by_blank = item  # type: ignore[misc]
        block_lines = [ln for _, ln, _ in line_entries]

        # Parenthetical lines right after the header (before any ingredients) go to story
        # even if there is no blank line before the first ingredient row.
        if not seen_ingredient_block and block_lines and _is_parenthetical_line(block_lines[0]):
            p = 0
            while p < len(block_lines) and _is_parenthetical_line(block_lines[p]):
                p += 1
            if p < len(block_lines) and _is_ingredient_block(block_lines[p:]):
                if story_lines and preceded_by_blank:
                    story_lines.append("")
                for ln in block_lines[:p]:
                    story_lines.append(ln.strip())
                block_lines = block_lines[p:]

        is_ing_block, trailing_used = _classify_ingredient_block(block_lines)
        if is_ing_block:
            seen_ingredient_block = True
            block_lines = [
                ln for ln in block_lines if not _is_bare_metadata_label(ln)
            ]
            tabbed_flags = [_is_tabbed_row(ln) for ln in block_lines]
            has_tabbed = any(tabbed_flags)

            if has_tabbed:
                step_buf: list[str] = []

                def _flush_step_buf() -> None:
                    if step_buf:
                        for step in _parse_card_prose_block(step_buf):
                            _add_step(step)
                        step_buf.clear()

                for idx, ln in enumerate(block_lines):
                    if tabbed_flags[idx]:
                        _flush_step_buf()
                        for cell in _card_cells(ln):
                            for piece in split_embedded_ingredients(
                                _strip_leading_plus(cell)
                            ):
                                try:
                                    _add_ingredient(
                                        parse_ingredient_line(_strip_leading_plus(piece))
                                    )
                                except ValueError:
                                    continue
                    else:
                        text = ln.strip()
                        is_amount_ing = _is_amount_line(ln)
                        adj_tabbed = (idx > 0 and tabbed_flags[idx - 1]) or (
                            idx + 1 < len(block_lines) and tabbed_flags[idx + 1]
                        )
                        is_adj_ing = adj_tabbed and _is_short_ingredient_line(ln)
                        if is_amount_ing:
                            _flush_step_buf()
                            cleaned_amt = _CARD_ING_MARKER_RE.sub("", text, count=1).strip()
                            for piece in split_embedded_ingredients(cleaned_amt):
                                try:
                                    _add_ingredient(
                                        parse_ingredient_line(_strip_leading_plus(piece))
                                    )
                                except ValueError:
                                    continue
                        elif is_adj_ing:
                            _flush_step_buf()
                            try:
                                _add_ingredient(
                                    parse_ingredient_line(_strip_leading_plus(text))
                                )
                            except ValueError:
                                continue
                        else:
                            collapsed = " ".join(text.split())
                            if collapsed:
                                step_buf.append(collapsed)

                _flush_step_buf()
                trailing_short_budget = 0
            else:
                for ln in block_lines:
                    text = ln.strip()
                    if _is_amount_line(ln):
                        cleaned_amt = _CARD_ING_MARKER_RE.sub("", text, count=1).strip()
                        for piece in split_embedded_ingredients(cleaned_amt):
                            try:
                                _add_ingredient(
                                    parse_ingredient_line(_strip_leading_plus(piece))
                                )
                            except ValueError:
                                continue
                    else:
                        cleaned_short = _CARD_ING_MARKER_RE.sub("", text, count=1).strip()
                        try:
                            _add_ingredient(
                                parse_ingredient_line(_strip_leading_plus(cleaned_short))
                            )
                        except ValueError:
                            continue
                trailing_short_budget = 2 - trailing_used
        elif (
            seen_ingredient_block
            and not instructions
            and trailing_short_budget > 0
            and len(block_lines) == 1
            and _is_short_ingredient_line(block_lines[0])
            and not _is_bare_metadata_label(block_lines[0])
        ):
            cleaned_short = _CARD_ING_MARKER_RE.sub(
                "", block_lines[0].strip(), count=1
            ).strip()
            try:
                _add_ingredient(parse_ingredient_line(_strip_leading_plus(cleaned_short)))
            except ValueError:
                pass
            trailing_short_budget -= 1
        elif not seen_ingredient_block:
            if story_lines and preceded_by_blank:
                story_lines.append("")
            for ln in block_lines:
                if not _is_bare_metadata_label(ln):
                    story_lines.append(ln.strip())
        else:
            trailing_short_budget = 0
            for step in _parse_card_prose_block(block_lines):
                _add_step(step)

    _flush_unused_label()

    if not ingredients or not instructions:
        return None

    info = dict(meta_info) if meta_info else {}
    story_text = [ln for ln in story_lines if ln.strip()]
    if contributor is None and len(story_text) == 1:
        byline = _match_byline(story_text[0])
        if byline is not None:
            contributor = byline
            story_lines = []
    if contributor:
        info["Shared by"] = contributor
    _pull_servings(instructions, info)
    story_lines = _move_story_source_to_info(story_lines, info)

    combined_notes: list[str] = []
    if meta_notes:
        combined_notes.extend(meta_notes)
    if card_notes_lines:
        if combined_notes:
            combined_notes.append("")
        combined_notes.extend(card_notes_lines)

    instructions, instruction_groups = group_method_instructions(
        instructions, instruction_groups
    )

    recipe = Recipe(
        title=title,
        recipe_id="",
        info=info,
        ingredients=ingredients,
        instructions=instructions,
        story=_clean_free_text(story_lines),
        picture=None,
        notes=_clean_free_text(combined_notes),
        source_note=source_note,
        ingredient_groups=ingredient_groups,
        instruction_groups=instruction_groups,
    )
    return ParseResult(recipe=recipe, missing=[])


# --- Community cookbook pages (photo OCR) -----------------------------------
# A page reads: title, the submitter's byline, ingredient lines (some wrapped onto a
# second line), then one or two prose paragraphs, often ending "Serves 6." and a
# word of advice. Used only when every other reading of a headingless text fails.

_BYLINE_GROUP_RE = re.compile(
    r"^(?P<name>[^,]*[^,\s])\s*+,\s*+(?P<group>[A-Z][A-Za-z.'’\- ]*+#\s*+\d+)$"
)
_NOT_A_NAME_FIRST_WORDS = frozenset(
    {
        "serve", "serves", "bake", "enjoy", "chill", "cool", "stir", "mix", "top",
        "garnish", "makes", "yield", "yields", "add", "cook", "heat", "fry", "boil",
        "salt", "pepper", "fresh", "chopped", "sliced", "diced",
    }
)
_SERVINGS_SENTENCE_RE = re.compile(
    r"(?:^|(?<=[.!?;])\s++)(?P<label>serves|makes|yields?)\s*+(?::\s*+)?"
    r"(?P<value>(?:about\s++)?\d[^.!?;]{0,30}?)\s*+(?:[.!?]++\s*+)?$",
    re.IGNORECASE,
)
_COMMENTARY_LEAD_RE = re.compile(
    r"^(?:you\s+(?:can|could|may|might)|i\s+(?:think|like|use|prefer|usually|often|"
    r"always|find|add)|in\s+place\s+of|instead\s+of|we\s+(?:like|prefer|usually)|"
    r"my\s+(?:family|kids|husband|wife|mother|grandmother)|this\s+(?:is|recipe)|"
    r"notes?\b|tips?\b)",
    re.IGNORECASE,
)
_TERMINAL_RE = re.compile(r"[.!?][\"'”)]*$")


def _match_byline(text: str) -> str | None:
    """Return a submitter byline ('Ann Lee' or 'Ann Lee, Elm Club #4'), else None."""
    s = " ".join(text.split())
    if not s or s.endswith("."):
        return None
    group_match = _BYLINE_GROUP_RE.match(s)
    if group_match is not None:
        name = group_match.group("name")
        group = " ".join(group_match.group("group").split())
        if _is_contributor_name(name):
            return f"{name}, {group}"
        return None
    if not _is_contributor_name(s):
        return None
    if s.split()[0].lower() in _NOT_A_NAME_FIRST_WORDS:
        return None
    return s


def _pull_servings(steps: list[str], info: dict[str, str]) -> None:
    """Move a trailing 'Serves 6.' / 'Makes 2 dozen' sentence from the last step to info.

    When Servings is already known, a last step that is only a servings line is dropped.
    """
    if not steps:
        return
    match = _SERVINGS_SENTENCE_RE.search(steps[-1])
    if match is None:
        return
    if match.start() == 0 and len(steps) == 1:
        return
    if "Servings" in info:
        if match.start() == 0:
            steps.pop()
        return
    label = match.group("label").lower()
    value = match.group("value").strip()
    info["Servings"] = f"Makes {value}" if label == "makes" else value
    rest = steps[-1][: match.start()].strip()
    if rest:
        steps[-1] = rest
    else:
        steps.pop()


_CREDIT_JOIN_WORDS = frozenset({"of", "and", "the", "de", "van", "von", "la", "le", "du"})
_CREDIT_WORD_RE = re.compile(r"^(?:&|[A-Z][A-Za-z.'’\-]*|[A-Z]\.)$")
_CREDIT_ABBREVIATIONS = frozenset({"jr.", "sr.", "inc.", "co.", "ltd.", "st."})


def _match_trailing_credit(text: str) -> str | None:
    """A closing credit line: 'Jane Q. Doe', 'Oregon Oyster Farms', 'Ann & Bo Lee, Elm Club #4', else None.

    Two to six capitalised words (with '&', initials and apostrophes allowed), not a
    cooking step, and not a sentence: it may end with a period only after an initial.
    """
    s = " ".join(text.split())
    if not s or len(s) > 80:
        return None
    name, suffix = s, ""
    group_match = _BYLINE_GROUP_RE.match(s)
    if group_match is not None:
        name = group_match.group("name").strip()
        suffix = ", " + " ".join(group_match.group("group").split())
    words = name.split()
    if not (2 <= len(words) <= 6):
        return None
    if words[0].lower().strip(".,") in _NOT_A_NAME_FIRST_WORDS or words[0] == "&":
        return None
    if name.endswith(".") and not (
        _INITIAL_WORD_RE.match(words[-1]) or words[-1].lower() in _CREDIT_ABBREVIATIONS
    ):
        return None
    for word in words:
        if word.lower() in _CREDIT_JOIN_WORDS and word is not words[0]:
            continue
        if _CREDIT_WORD_RE.match(word) is None:
            return None
    if not any(ch.islower() for ch in name):
        return None
    return name + suffix


def _pull_trailing_credit(steps: list[str], info: dict[str, str]) -> bool:
    """Move a closing credit line (the last step) to Shared by; never the only step."""
    if len(steps) < 2:
        return False
    credit = _match_trailing_credit(steps[-1])
    if credit is None:
        return False
    known = info.get("Shared by", "").strip()
    if known and known.casefold() != credit.casefold():
        return False
    info.setdefault("Shared by", credit)
    steps.pop()
    return True


def _pull_trailing_meta(steps: list[str], info: dict[str, str]) -> None:
    """Move closing 'Serves 6.' and credit lines, in either order, from the steps to info."""
    for _ in range(2):
        before = len(steps), steps[-1] if steps else ""
        _pull_trailing_credit(steps, info)
        _pull_servings(steps, info)
        if (len(steps), steps[-1] if steps else "") == before:
            break


def _is_cookbook_prose(text: str) -> bool:
    core = _strip_parentheticals(text).strip()
    words = core.split()
    if starts_with_amount(core):
        return len(words) > 10 or (len(words) > 4 and _TERMINAL_RE.search(core) is not None)
    return len(words) > 6 or _TERMINAL_RE.search(core) is not None


def _is_cookbook_amount_line(text: str) -> bool:
    return starts_with_amount(text) and not _is_cookbook_prose(text)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _parse_cookbook_page(
    lines: list[str],
    filename: str,
    *,
    meta_info: dict[str, str] | None = None,
    meta_notes: list[str] | None = None,
    source_note: str | None = None,
    force_filename_title: bool = False,
) -> ParseResult | None:
    """Parse a headingless community-cookbook page, or return None."""
    if any("\t" in ln or ln.strip().startswith("|") for ln in lines):
        return None
    pos = _card_first_and_body_start(lines, force_filename_title=force_filename_title)
    if pos is None:
        return None
    first_idx, body_start = pos

    contributor: str | None = None
    if body_start == first_idx:
        title = _title_from_filename(filename)
    else:
        raw_title, contributor = _split_title_and_contributor(lines[first_idx])
        title = _title_case_all_caps(raw_title) if _is_all_caps(raw_title) else raw_title

    body = [(idx, lines[idx]) for idx in range(body_start, len(lines)) if lines[idx].strip()]
    amount_positions = [
        pos_ for pos_, (_, ln) in enumerate(body) if _is_cookbook_amount_line(ln.strip())
    ]
    if len(amount_positions) < 3:
        return None
    first_amt, last_amt = amount_positions[0], amount_positions[-1]

    # A byline closing the page ("... serve. Serves 6." then "Ann Lee").
    if body and contributor is None and len(body) - 1 > last_amt:
        trailing = _match_byline(body[-1][1]) or _match_trailing_credit(body[-1][1])
        if trailing is not None:
            contributor = trailing
            body = body[:-1]

    story_lines: list[str] = []
    for _, ln in body[:first_amt]:
        byline = _match_byline(ln) if contributor is None else None
        if byline is not None:
            contributor = byline
        else:
            story_lines.append(ln.strip())

    # Ingredient region: first..last amount line, plus short plain lines right after.
    end = last_amt + 1
    while end < len(body) and not _is_cookbook_prose(body[end][1].strip()):
        end += 1
    region = body[first_amt:end]
    if any(_is_cookbook_prose(ln.strip()) for _, ln in region):
        return None

    base_indent = _indent(region[0][1])
    joined: list[str] = []
    for _, ln in region:
        text = " ".join(ln.split())
        if joined and not starts_with_amount(text):
            prev = joined[-1]
            if (
                prev.endswith((",", ":"))
                or prev.split()[-1].lower() in {"and", "or", "each"}
                or _indent(ln) > base_indent
                or text[0].islower()
            ):
                joined[-1] = f"{prev} {text}"
                continue
        joined.append(text)

    ingredients: list[Ingredient] = []
    for text in joined:
        for piece in split_embedded_ingredients(text):
            try:
                ingredients.append(parse_ingredient_line(piece))
            except ValueError:
                continue

    # Instructions: a step ends at a blank line or at a line closing a sentence.
    steps: list[str] = []
    current: list[str] = []
    instr_start = body[end][0] if end < len(body) else len(lines)
    instr_stop = body[-1][0] + 1 if body else len(lines)
    for ln in lines[instr_start:instr_stop]:
        text = " ".join(ln.split())
        if text:
            current.append(text)
        if current and (not text or _TERMINAL_RE.search(text)):
            steps.append(" ".join(current))
            current = []
    if current:
        steps.append(" ".join(current))
    if not ingredients or not steps:
        return None
    if any(_is_cookbook_amount_line(s) for s in steps):
        return None

    notes_lines: list[str] = []
    for pos_ in range(1, len(steps)):
        if _COMMENTARY_LEAD_RE.match(steps[pos_]):
            notes_lines = [" ".join(steps[pos_:])]
            steps = steps[:pos_]
            break

    info = dict(meta_info) if meta_info else {}
    _pull_servings(steps, info)
    if contributor:
        info.setdefault("Shared by", contributor)
    story_lines = _move_story_source_to_info(story_lines, info)

    combined_notes: list[str] = list(meta_notes or [])
    if notes_lines:
        if combined_notes:
            combined_notes.append("")
        combined_notes.extend(notes_lines)

    steps, step_groups = group_method_instructions(steps, {})

    recipe = Recipe(
        title=title,
        recipe_id="",
        info=info,
        ingredients=ingredients,
        instructions=steps,
        story=_clean_free_text(story_lines),
        picture=None,
        notes=_clean_free_text(combined_notes),
        source_note=source_note,
        ingredient_groups={},
        instruction_groups=step_groups,
    )
    return ParseResult(recipe=recipe, missing=[])


def _strip_parentheticals(text: str) -> str:
    """Replace matched (...) groups with a single space in linear time."""
    if "(" not in text:
        return text
    stack: list[int] = []
    spans: list[tuple[int, int]] = []
    for idx, ch in enumerate(text):
        if ch == "(":
            stack.append(idx)
        elif ch == ")" and stack:
            start = stack.pop()
            while spans and spans[-1][0] > start:
                spans.pop()
            spans.append((start, idx + 1))
    if not spans:
        return text
    out: list[str] = []
    pos = 0
    for start, end in spans:
        out.append(text[pos:start])
        out.append(" ")
        pos = end
    out.append(text[pos:])
    return "".join(out)


def _is_plus_ingredient_line(line: str) -> bool:
    """Match a preamble '+ingredient' line (+ immediately followed by text, <= 6 words, not sentence-like)."""
    if "\t" in line:
        return False
    s = line.strip()
    if len(s) < 2 or s[0] != "+" or s[1].isspace():
        return False
    if not any(ch.isalnum() for ch in s[1:]):
        return False
    if s.endswith((":", ";")):
        return False
    return not _is_sentence_like(s)


def _is_long_amount_line(line: str) -> bool:
    """Match a preamble amount-led ingredient line that is too long or punctuated for _is_amount_line."""
    if "\t" in line:
        return False
    s = line.strip()
    if not s:
        return False
    no_marker = _CARD_ING_MARKER_RE.sub("", s, count=1).strip()
    if not no_marker or _STEP_NUM_RE.match(no_marker):
        return False
    if not starts_with_amount(no_marker) or not _is_sentence_like(no_marker):
        return False

    core = _strip_parentheticals(no_marker).strip()
    if core.endswith("."):
        core = core[:-1].rstrip()
    if not core or core[-1] in "!?:":
        return False
    if _INTERNAL_SENTENCE_BREAK_RE.search(core):
        return False
    if len(core.split()) > 8:
        return False

    try:
        ing = parse_ingredient_line(no_marker)
    except ValueError:
        return False
    if ing.unit is not None:
        return True

    collapsed = " ".join(no_marker.replace("\xa0", " ").split())
    amt_match = _AMOUNT_RE.match(collapsed)
    if amt_match is None:
        return False
    after_first = collapsed[amt_match.end() :].strip()
    return starts_with_amount(after_first)


def _extract_preamble_ingredients(
    remaining_preamble: list[str],
) -> tuple[list[Ingredient], list[str]]:
    """Extract ingredients from preamble when Instructions heading exists but Ingredients does not."""
    non_pipe = [ln for ln in remaining_preamble if not ln.strip().startswith("|")]
    if _has_tabbed_step_row(non_pipe):
        return [], remaining_preamble
    has_tab = _has_confident_tabbed_row(non_pipe)

    non_blank: list[tuple[int, str]] = []
    for idx, line in enumerate(remaining_preamble):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("|"):
            kind = "pipe"
        elif _is_tabbed_row(line):
            kind = "tabbed"
        elif _is_plus_ingredient_line(line):
            kind = "plus"
        elif _is_amount_line(line):
            kind = "amount"
        elif _is_long_amount_line(line):
            kind = "long"
        elif _is_short_ingredient_line(line):
            kind = "short"
        else:
            kind = "other"
        non_blank.append((idx, kind))

    ing_kind_by_idx: dict[int, str] = {}
    i = 0
    n = len(non_blank)
    while i < n:
        idx, kind = non_blank[i]
        if kind == "pipe":
            ing_kind_by_idx[idx] = "pipe"
            i += 1
            continue
        if kind in ("amount", "long", "tabbed"):
            j = i
            amount_count = 0
            saw_tabbed = False
            while j < n:
                kj = non_blank[j][1]
                if kj in ("amount", "long", "tabbed"):
                    if kj == "amount":
                        amount_count += 1
                    elif kj == "tabbed":
                        saw_tabbed = True
                    j += 1
                elif (
                    kj in ("short", "plus")
                    and amount_count >= 2
                    and j + 1 < n
                    and non_blank[j + 1][1] in ("amount", "long", "tabbed")
                ):
                    j += 1
                else:
                    break
            if amount_count >= 2 or (saw_tabbed and has_tab):
                for k in range(i, j):
                    ing_kind_by_idx[non_blank[k][0]] = non_blank[k][1]
                # Take all consecutive plus lines and up to 2 short lines after the run
                short_taken = 0
                while j < n:
                    if non_blank[j][1] == "plus":
                        ing_kind_by_idx[non_blank[j][0]] = "plus"
                        j += 1
                    elif non_blank[j][1] == "short" and short_taken < 2:
                        ing_kind_by_idx[non_blank[j][0]] = "short"
                        short_taken += 1
                        j += 1
                    else:
                        break
            i = j
            continue
        i += 1

    ingredients: list[Ingredient] = []
    story_lines: list[str] = []
    for idx, line in enumerate(remaining_preamble):
        kind = ing_kind_by_idx.get(idx)
        if kind is None:
            story_lines.append(line)
        elif kind == "pipe":
            ingredients.extend(_parse_ingredient_table_row(line.strip()))
        elif kind == "tabbed":
            no_marker_tab = _ING_LIST_MARKER_RE.sub("", line.strip(), count=1).strip()
            ingredients.extend(_parse_tabbed_ingredient_line(no_marker_tab))
        elif kind in ("amount", "long"):
            cleaned_amt = _CARD_ING_MARKER_RE.sub("", line.strip(), count=1).strip()
            for piece in split_embedded_ingredients(cleaned_amt):
                try:
                    ingredients.append(
                        parse_ingredient_line(_strip_leading_plus(piece))
                    )
                except ValueError:
                    continue
        elif kind in ("short", "plus"):
            cleaned_short = _CARD_ING_MARKER_RE.sub("", line.strip(), count=1).strip()
            try:
                ingredients.append(
                    parse_ingredient_line(_strip_leading_plus(cleaned_short))
                )
            except ValueError:
                story_lines.append(line)

    return ingredients, story_lines


def _is_ingredients_section_label(line: str) -> bool:
    stripped = line.strip()
    if not stripped or _HR_RE.fullmatch(stripped):
        return False
    if _HEADING_SYNTAX_RE.match(stripped):
        return True
    if (
        stripped.startswith("**") or stripped.startswith("__")
    ) and not _HAS_DIGIT_RE.search(stripped):
        if not _is_sentence_like(_clean(stripped)):
            return True
    no_marker = _ING_LIST_MARKER_RE.sub("", stripped, count=1).strip()
    if not no_marker:
        return False
    if _HEADING_SYNTAX_RE.match(no_marker):
        return True
    if (
        no_marker.startswith("**") or no_marker.startswith("__")
    ) and not _HAS_DIGIT_RE.search(no_marker):
        if not _is_sentence_like(_clean(no_marker)):
            return True
    return _match_punct_label(no_marker) is not None


def _split_trailing_instructions(body: list[str]) -> tuple[list[str], list[str]]:
    """Split trailing prose instructions from an ingredients body when no instructions heading exists."""
    last_amount_idx = -1
    for idx, ln in enumerate(body):
        stripped = ln.strip()
        if not stripped:
            continue
        if _is_amount_line(ln) or _is_tabbed_row(ln) or stripped.startswith("|"):
            last_amount_idx = idx

    for idx in range(last_amount_idx + 1, len(body)):
        ln = body[idx]
        stripped = ln.strip()
        if not stripped or _HR_RE.fullmatch(stripped):
            continue
        if _is_amount_line(ln) or _is_ingredients_section_label(ln):
            continue
        if _is_sentence_like(_clean(stripped)):
            return body[:idx], body[idx:]

    return body, []


# --- Sectioned documents: stray ingredients, intro notes, shared subheadings --

# Words that open a step, never an ingredient line ("Season with salt and pepper").
_IMPERATIVE_VERBS: frozenset[str] = frozenset(
    {
        "add", "allow", "arrange", "bake", "baste", "beat", "begin", "blanch",
        "blend", "boil", "braise", "bring", "broil", "brown", "brush", "chill",
        "chop", "coat", "combine", "continue", "cook", "cool", "cover", "crank",
        "cream", "crush", "cut", "dice", "discard", "dissolve", "divide", "drain",
        "drizzle", "dry", "fill", "finally", "first", "flip", "fold", "freeze",
        "fry", "garnish", "grate", "grease", "grill", "heat", "keep", "knead",
        "layer", "let", "line", "make", "marinate", "mash", "measure", "melt",
        "mince", "mix", "next", "pat", "peel", "place", "pour", "preheat",
        "prepare", "process", "puree", "purée", "put", "reduce", "refrigerate",
        "remove", "repeat", "reserve", "return", "rinse", "roast", "roll", "rub",
        "saute", "sauté", "scoop", "sear", "season", "serve", "set", "shake",
        "simmer", "slice", "soak", "spoon", "spread", "sprinkle", "squeeze",
        "start", "steam", "stir", "store", "strain", "stuff", "take", "then",
        "toast", "top", "toss", "transfer", "trim", "turn", "use", "warm",
        "wash", "whisk", "wrap",
    }
)
# Second words that make an amount-led line a time, yield or anecdote, not food.
_NOT_FOOD_AFTER_AMOUNT: frozenset[str] = frozenset(
    {
        "minute", "minutes", "min", "mins", "hour", "hours", "hr", "hrs",
        "second", "seconds", "day", "days", "week", "weeks", "year", "years",
        "serving", "servings", "people", "persons", "portions", "times", "more",
    }
)
_FIRST_PERSON_RE = re.compile(r"\b(?:i|i'm|i've|my|me|we|our|us|you|your)\b", re.IGNORECASE)
_SEASONING_RE = re.compile(
    r"\bsalt\b.*\bpepper\b|\bpepper\b.*\bsalt\b|\bto taste\b|\bas needed\b",
    re.IGNORECASE,
)
_INTRO_NOTE_RE = re.compile(
    r"^(?:(?:this|it)\s+is\s+|this'?s\s+|here\s+is\s+|it'?s\s+)?"
    r"(?:my|our)\s+(?:own\s+)?(?:variation|version|take|twist|riff|adaptation|spin)"
    r"\s+(?:of|on)\b"
    r"|^(?:this\s+(?:recipe\s+)?(?:is\s+|was\s+)?)?adapted\s+from\b"
    r"|^i\s+adapted\s+(?:this|it)\b",
    re.IGNORECASE,
)


def _first_word(text: str) -> str:
    words = text.split()
    return words[0].strip(".,;:!?\"'()").casefold() if words else ""


def _amount_led_food(text: str) -> Ingredient | None:
    """Parse an amount-led line as an ingredient unless it reads as a time, yield or sentence."""
    if not starts_with_amount(text) or _STEP_NUM_RE.match(text):
        return None
    core = _strip_parentheticals(text).strip().rstrip(".").rstrip()
    if not core or core[-1] in "!?:" or _INTERNAL_SENTENCE_BREAK_RE.search(core):
        return None
    if _FIRST_PERSON_RE.search(core):
        return None
    collapsed = " ".join(core.split())
    amt = _AMOUNT_RE.match(collapsed)
    if amt is None:
        return None
    if _first_word(collapsed[amt.end() :]) in _NOT_FOOD_AFTER_AMOUNT:
        return None
    try:
        ing = parse_ingredient_line(text)
    except ValueError:
        return None
    return ing if ing.name else None


def _preamble_ingredient(line: str) -> Ingredient | None:
    """An amount-led line sitting above the first heading, read as an ingredient."""
    if "\t" in line:
        return None
    text = _CARD_ING_MARKER_RE.sub("", line.strip(), count=1).strip()
    text = _clean(text)
    if not text or len(text.split()) > 20:
        return None
    ing = _amount_led_food(text)
    if ing is None:
        return None
    # Without a unit, only a short list-shaped line counts ("3 Roma tomatoes").
    if ing.unit is None and _is_sentence_like(text):
        return None
    return ing


def _is_intro_note(line: str) -> bool:
    """A one-sentence intro that only says what the recipe is ('This is my version of X')."""
    text = _clean(line.strip())
    if not text or len(text.split()) > 20:
        return False
    if _INTERNAL_SENTENCE_BREAK_RE.search(text.rstrip(".!?")):
        return False
    return _INTRO_NOTE_RE.match(text) is not None


def _instruction_line_as_ingredient(text: str) -> Ingredient | None:
    """A step-position line that is really an ingredient (amount + food, or seasoning)."""
    text = _clean(text.strip())
    if not text or len(text.split()) > 14:
        return None
    if _first_word(text) in _IMPERATIVE_VERBS:
        return None
    if _INTERNAL_SENTENCE_BREAK_RE.search(text.rstrip(".!?")):
        return None
    if starts_with_amount(text):
        return _amount_led_food(text)
    if _SEASONING_RE.search(text) and len(text.split()) <= 10 and text[-1] not in "!?":
        try:
            return parse_ingredient_line(text.rstrip("."))
        except ValueError:
            return None
    return None


def _plain_subheading_key(line: str) -> str | None:
    """Key of a plain short line that could be a subsection name ('Mojo', 'For the Sauce')."""
    stripped = line.strip()
    if not stripped or "\t" in stripped or stripped.startswith(("|", "#", "**", "__")):
        return None
    if _CARD_ING_MARKER_RE.match(stripped) or _STEP_MARKER_RE.match(stripped):
        return None
    text = stripped.rstrip(":").strip()
    if not text or not text[0].isalpha() or _HAS_DIGIT_RE.search(text):
        return None
    if text[-1] in ".!?,;" or len(text.split()) > 4:
        return None
    if _classify_heading_detail(line) is not None:
        return None
    return text.casefold()


def _mark_shared_subheadings(
    sections: list[tuple[str, str | None, list[str]]],
) -> list[tuple[str, str | None, list[str]]]:
    """Bold a plain line that names a subsection in both the ingredients and the instructions."""
    ing_keys: set[str] = set()
    instr_keys: set[str] = set()
    for kind, _label, body in sections:
        target = ing_keys if kind == "ingredients" else instr_keys if kind == "instructions" else None
        if target is None:
            continue
        for line in body:
            key = _plain_subheading_key(line)
            if key is not None:
                target.add(key)
    shared = ing_keys & instr_keys
    if not shared:
        return sections
    out: list[tuple[str, str | None, list[str]]] = []
    for kind, label, body in sections:
        if kind in ("ingredients", "instructions"):
            body = [
                f"**{ln.strip().rstrip(':').strip()}**"
                if _plain_subheading_key(ln) in shared
                else ln
                for ln in body
            ]
        out.append((kind, label, body))
    return out


def _group_spans(groups: dict[int, str], total: int) -> list[tuple[int, int, str]]:
    starts = sorted(groups)
    return [
        (s, starts[n + 1] if n + 1 < len(starts) else total, groups[s])
        for n, s in enumerate(starts)
    ]


def _move_instruction_ingredients(
    ingredients: list[Ingredient],
    ingredient_groups: dict[int, str],
    instructions: list[str],
    instruction_groups: dict[int, str],
) -> tuple[dict[int, str], dict[int, str]]:
    """Move ingredient-shaped lines opening an instructions subsection into its ingredient group.

    Applies only when the instructions subsection shares its name with an ingredient group,
    and only to the lines before the first real step; the subsection must keep a step.
    """
    handled: set[str] = set()
    while True:
        moved_any = False
        ing_spans = {
            label.casefold(): (start, end)
            for start, end, label in _group_spans(ingredient_groups, len(ingredients))
        }
        for start, end, label in _group_spans(instruction_groups, len(instructions)):
            key = label.casefold()
            if key in handled or key not in ing_spans:
                continue
            handled.add(key)
            found: list[Ingredient] = []
            idx = start
            while idx < end:
                ing = _instruction_line_as_ingredient(instructions[idx])
                if ing is None:
                    break
                found.append(ing)
                idx += 1
            if not found or idx >= end:
                continue
            count = len(found)
            del instructions[start:idx]
            instruction_groups = {
                (i - count if i > start else i): g for i, g in instruction_groups.items()
            }
            insert_at = ing_spans[key][1]
            ingredients[insert_at:insert_at] = found
            ingredient_groups = {
                (i + count if i >= insert_at else i): g
                for i, g in ingredient_groups.items()
            }
            moved_any = True
            break
        if not moved_any:
            return ingredient_groups, instruction_groups


def parse_raw(text: str, filename: str) -> ParseResult:
    """Parse raw converted recipe text into a Recipe or report missing required sections."""
    raw_lines = [ln.replace("\xa0", " ") for ln in text.splitlines()]
    (
        pre_lines,
        pre_map,
        meta_info,
        meta_notes,
        source_note,
        first_was_metadata,
    ) = _preprocess_lines_with_map(raw_lines)
    lines, _orig_map = _expand_inline_headings_with_map(pre_lines, pre_map)
    preamble, sections = _split_sections(lines)

    if not any(kind in ("ingredients", "instructions") for kind, _, _ in sections):
        card_result = _parse_card(
            lines,
            filename,
            meta_info=meta_info,
            meta_notes=meta_notes,
            source_note=source_note,
            force_filename_title=first_was_metadata,
        )
        if card_result is not None:
            return card_result
        page_result = _parse_cookbook_page(
            lines,
            filename,
            meta_info=meta_info,
            meta_notes=meta_notes,
            source_note=source_note,
            force_filename_title=first_was_metadata,
        )
        if page_result is not None:
            return page_result

    title, remaining_preamble = _extract_title(
        preamble, filename, force_filename_title=first_was_metadata
    )
    has_ingredients_heading = any(kind == "ingredients" for kind, _, _ in sections)
    has_instructions_heading = any(kind == "instructions" for kind, _, _ in sections)

    if has_ingredients_heading and not has_instructions_heading:
        last_ing_sec_idx = max(
            idx for idx, (kind, _, _) in enumerate(sections) if kind == "ingredients"
        )
        sec_kind, sec_label, sec_body = sections[last_ing_sec_idx]
        ing_body, instr_body = _split_trailing_instructions(sec_body)
        if instr_body:
            sections = (
                sections[:last_ing_sec_idx]
                + [(sec_kind, sec_label, ing_body), ("instructions", None, instr_body)]
                + sections[last_ing_sec_idx + 1 :]
            )

    ingredients: list[Ingredient] = []
    ingredient_groups: dict[int, str] = {}
    instructions: list[str] = []
    instruction_groups: dict[int, str] = {}
    story_lines: list[str] = []
    notes_lines: list[str] = []
    tabbed_step_in_ingredients = False

    if not has_ingredients_heading and has_instructions_heading:
        if _has_tabbed_step_row(preamble):
            tabbed_step_in_ingredients = True
            story_lines.extend(remaining_preamble)
        else:
            pre_ings, pre_story = _extract_preamble_ingredients(remaining_preamble)
            ingredients.extend(pre_ings)
            story_lines.extend(pre_story)
    else:
        for line in remaining_preamble:
            if not has_ingredients_heading and line.strip().startswith("|"):
                ingredients.extend(_parse_ingredient_table_row(line.strip()))
                continue
            pre_ing = _preamble_ingredient(line) if has_ingredients_heading else None
            if pre_ing is not None:
                ingredients.append(pre_ing)
            else:
                story_lines.append(line)

    sections = _mark_shared_subheadings(sections)

    for kind, heading_label, body in sections:
        if kind == "ingredients":
            if _has_tabbed_step_row(body):
                tabbed_step_in_ingredients = True
                continue
            base = len(ingredients)
            sec_items, sec_groups = _parse_ingredients_section(body, heading_label)
            ingredients.extend(sec_items)
            for idx, label in sec_groups.items():
                ingredient_groups[base + idx] = label
        elif kind == "instructions":
            base = len(instructions)
            sec_steps, sec_groups = _parse_instructions_section(body, heading_label)
            instructions.extend(sec_steps)
            for idx, label in sec_groups.items():
                instruction_groups[base + idx] = label
        elif kind == "notes":
            if notes_lines:
                notes_lines.append("")
            notes_lines.extend(body)

    missing: list[str] = []
    if tabbed_step_in_ingredients or not ingredients:
        missing.append("ingredients")
    if not instructions:
        missing.append("instructions")

    if missing:
        return ParseResult(recipe=None, missing=missing)

    ingredient_groups, instruction_groups = _move_instruction_ingredients(
        ingredients, ingredient_groups, instructions, instruction_groups
    )

    intro_notes = [ln for ln in story_lines if _is_intro_note(ln)]
    if intro_notes:
        story_lines = [ln for ln in story_lines if not _is_intro_note(ln)]

    combined_notes: list[str] = []
    if meta_notes:
        combined_notes.extend(meta_notes)
    if intro_notes:
        if combined_notes:
            combined_notes.append("")
        combined_notes.extend(ln.strip() for ln in intro_notes)
    if notes_lines:
        if combined_notes:
            combined_notes.append("")
        combined_notes.extend(notes_lines)

    _pull_trailing_meta(instructions, meta_info)
    instruction_groups = {i: g for i, g in instruction_groups.items() if i < len(instructions)}
    instructions, instruction_groups = group_method_instructions(
        instructions, instruction_groups
    )
    story_lines = _move_story_source_to_info(story_lines, meta_info)

    recipe = Recipe(
        title=title,
        recipe_id="",
        info=dict(meta_info),
        ingredients=ingredients,
        instructions=instructions,
        story=_clean_free_text(story_lines),
        picture=None,
        notes=_clean_free_text(combined_notes),
        source_note=source_note,
        ingredient_groups=ingredient_groups,
        instruction_groups=instruction_groups,
    )
    return ParseResult(recipe=recipe, missing=[])
