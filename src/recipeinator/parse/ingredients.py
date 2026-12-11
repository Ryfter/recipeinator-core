"""Hand-written regex parser for individual ingredient lines."""

from __future__ import annotations

import re

from recipeinator.measurements import (
    UNIT_ALIASES,
    case_preserved,
    normalize_ingredient,
)
from recipeinator.model import Ingredient

UFRAC = "½⅓⅔¼¾⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞"

_BULLET_RE = re.compile(r"^(?:[-*+–—]\s+|[•·▪◦]\s*)")

_SLASH = r"[/\u2044]"
_NUM = (
    rf"(?:\d+\s+\d+{_SLASH}\d+"
    rf"|\d+\s*[{UFRAC}]"
    rf"|\d+{_SLASH}\d+"
    rf"|[{UFRAC}]"
    rf"|\d+(?:\.\d+)?)"
)
_AMOUNT_RE = re.compile(
    rf"^(?P<amount>{_NUM}(?:\s*(?:-|–|—|(?i:to))\s*{_NUM})?(?:\s*\([^()]*\))?)"
)

_CI_UNITS: dict[str, str] = dict(UNIT_ALIASES)

_CS_UNITS: dict[str, str] = {
    "T": "tbsp",
    "t": "tsp",
}

_MEASURE_UNITS: frozenset[str] = frozenset(
    {
        "tsp",
        "tbsp",
        "fl oz",
        "oz",
        "lb",
        "g",
        "kg",
        "ml",
        "l",
        "pt",
        "qt",
        "gal",
        "cup",
    }
)

_SORTED_CI_ALIASES = sorted(_CI_UNITS.keys(), key=len, reverse=True)
_UNIT_ALT = "|".join(
    [*(f"(?i:{re.escape(alias)})" for alias in _SORTED_CI_ALIASES), "T", "t"]
)
_UNIT_RE = re.compile(rf"^\s*(?P<unit>{_UNIT_ALT})\.?(?=\s|,|$)")
_LEADING_OF_RE = re.compile(r"^of\s+", re.IGNORECASE)
_EMBEDDED_AMT_UNIT_RE = re.compile(
    rf"(?<!\S){_NUM}(?:\s*(?:-|–|—|(?i:to))\s*{_NUM})?\s+(?:{_UNIT_ALT})\.?\s+(?=\S)"
)


def _collapse_whitespace(text: str) -> str:
    return " ".join(text.replace("\xa0", " ").split())


def starts_with_amount(text: str) -> bool:
    """Return True if text starts with an amount followed by whitespace and more text."""
    cleaned = _collapse_whitespace(text)
    amt_match = _AMOUNT_RE.match(cleaned)
    if not amt_match:
        return False
    after = cleaned[amt_match.end() :]
    return bool(after) and after[0].isspace() and bool(after.strip())


def _parse_leading_amount_unit(
    cleaned_line: str,
) -> tuple[str | None, str | None, int]:
    """Extract leading (amount, unit, rest_start) from a normalized ingredient line."""
    amt_match = _AMOUNT_RE.match(cleaned_line)
    if not amt_match:
        return None, None, 0

    cand_amount = amt_match.group("amount").strip()
    after_amt_start = amt_match.end()
    after_amt = cleaned_line[after_amt_start:]

    unit_match = _UNIT_RE.match(after_amt)
    if unit_match:
        raw_unit = unit_match.group("unit")
        if raw_unit in _CS_UNITS:
            cand_unit = (
                _CS_UNITS[raw_unit] if case_preserved(cleaned_line) else raw_unit
            )
        else:
            cand_unit = _CI_UNITS[raw_unit.lower()]
        pos = after_amt_start + unit_match.end()
        while pos < len(cleaned_line) and cleaned_line[pos].isspace():
            pos += 1
        if (
            pos < len(cleaned_line)
            and cleaned_line[pos] == ","
            and cand_unit in _MEASURE_UNITS
        ):
            pos += 1
            while pos < len(cleaned_line) and cleaned_line[pos].isspace():
                pos += 1
        of_match = _LEADING_OF_RE.match(cleaned_line[pos:])
        if of_match:
            pos += of_match.end()
            while pos < len(cleaned_line) and cleaned_line[pos].isspace():
                pos += 1
        if pos < len(cleaned_line) and cleaned_line[pos] != ",":
            return cand_amount, cand_unit, pos

    # No unit taken: accept amount only when separated from the remainder
    # by whitespace (or when nothing follows, handled by empty-name fallback).
    if not after_amt or after_amt[0].isspace():
        pos = after_amt_start
        while pos < len(cleaned_line) and cleaned_line[pos].isspace():
            pos += 1
        return cand_amount, None, pos

    return None, None, 0


def _find_top_level_comma(text: str, start: int) -> int:
    """Return index of the first comma outside parentheses from start, or len(text)."""
    depth = 0
    for idx in range(start, len(text)):
        ch = text[idx]
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth > 0:
                depth -= 1
        elif ch == "," and depth == 0:
            return idx
    return len(text)


def split_embedded_ingredients(text: str) -> list[str]:
    """Split table-row ingredient text at embedded amount+unit runs in the name region."""
    current = _collapse_whitespace(text)
    if not current:
        return []

    pieces: list[str] = []
    while current:
        bullet_match = _BULLET_RE.match(current)
        content_start = bullet_match.end() if bullet_match else 0
        sub = current[content_start:]
        if not sub:
            pieces.append(current)
            break

        _, _, rel_name_start = _parse_leading_amount_unit(sub)
        name_start = content_start + rel_name_start
        name_end = _find_top_level_comma(current, name_start)

        split_at: int | None = None
        depth = 0
        cursor = name_start
        for match in _EMBEDDED_AMT_UNIT_RE.finditer(current, name_start, name_end):
            m_start = match.start()
            for idx in range(cursor, m_start):
                ch = current[idx]
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    if depth > 0:
                        depth -= 1
            cursor = m_start
            if depth == 0 and current[name_start:m_start].strip():
                split_at = m_start
                break

        if split_at is None:
            pieces.append(current)
            break

        pieces.append(current[:split_at].strip())
        current = current[split_at:].strip()

    return pieces


def _split_top_level_comma(text: str) -> tuple[str, str | None]:
    """Split text at the first comma outside parentheses.

    Does not split if the left side would be empty.
    """
    depth = 0
    for idx, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth > 0:
                depth -= 1
        elif ch == "," and depth == 0:
            left = text[:idx].strip()
            if not left:
                return text.strip(), None
            right = text[idx + 1 :].strip()
            return left, right or None
    return text.strip(), None


# Words that describe how an ingredient is prepared. A trailing one with no comma
# ("1 pound bacon chopped") is moved to preparation; the wider set also covers
# descriptors written before the noun ("2 c. peeled, diced potatoes").
_TRAILING_PREP_WORDS: frozenset[str] = frozenset(
    {
        "chopped", "diced", "minced", "sliced", "grated", "melted", "softened",
        "peeled", "crushed", "shredded", "cubed",
    }
)
_LEADING_PREP_WORDS: frozenset[str] = _TRAILING_PREP_WORDS | frozenset(
    {
        "cooked", "beaten", "sifted", "toasted", "drained", "pitted", "seeded",
        "cored", "trimmed", "halved", "quartered", "mashed", "cooled", "chilled",
        "finely", "coarsely", "thinly", "roughly", "freshly", "lightly", "and",
    }
)
# "1 tablespoon each: black beans, lentils" or "1/4 cup following beans: white, pinto":
# a colon list that must stay one ingredient instead of splitting at its first comma.
_COLON_LIST_RE = re.compile(r"\b(?:each|following)\b[^,:]*:", re.IGNORECASE)


def _all_prep_words(text: str) -> bool:
    words = text.lower().split()
    return bool(words) and all(w in _LEADING_PREP_WORDS for w in words)


def _move_leading_descriptors(
    name: str, preparation: str | None
) -> tuple[str, str | None]:
    """Turn ('peeled', 'diced potatoes') into ('potatoes', 'peeled, diced')."""
    if preparation is None or not _all_prep_words(name):
        return name, preparation
    head, tail = _split_top_level_comma(preparation)
    words = head.split()
    cut = 0
    while cut < len(words) and words[cut].lower() in _LEADING_PREP_WORDS:
        cut += 1
    if cut == 0 or cut == len(words):
        return name, preparation
    noun = " ".join(words[cut:])
    descriptors = [name, " ".join(words[:cut])]
    if tail:
        descriptors.append(tail)
    return noun, ", ".join(descriptors)


def _move_trailing_prep_word(
    name: str, preparation: str | None
) -> tuple[str, str | None]:
    """Turn ('bacon chopped', None) into ('bacon', 'chopped')."""
    if preparation is not None or "(" in name:
        return name, preparation
    words = name.split()
    if len(words) < 2 or words[-1].lower() not in _TRAILING_PREP_WORDS:
        return name, preparation
    if words[-2].lower() in _LEADING_PREP_WORDS or not words[-2][-1].isalpha():
        return name, preparation
    if not words[0][0].isalnum():
        return name, preparation
    return " ".join(words[:-1]), words[-1]


def parse_ingredient_line(line: str) -> Ingredient:
    """Parse a single ingredient line into a canonical Ingredient."""
    cleaned_line = _collapse_whitespace(line)
    cleaned_line = _BULLET_RE.sub("", cleaned_line, count=1).strip()
    if not cleaned_line:
        raise ValueError("ingredient line is empty")

    amount, unit, rest_start = _parse_leading_amount_unit(cleaned_line)
    rest = cleaned_line[rest_start:]

    colon_list = _COLON_LIST_RE.search(rest)
    if colon_list is not None and colon_list.end() <= _find_top_level_comma(rest, 0):
        return normalize_ingredient(
            Ingredient(amount=amount, unit=unit, name=rest.strip(), preparation=None),
            allow_case_t=True,
            source_text=cleaned_line,
        )

    name, preparation = _split_top_level_comma(rest)
    if not name:
        return normalize_ingredient(
            Ingredient(None, None, cleaned_line, None),
            allow_case_t=True,
            source_text=cleaned_line,
        )

    name, preparation = _move_leading_descriptors(name, preparation)
    name, preparation = _move_trailing_prep_word(name, preparation)
    return normalize_ingredient(
        Ingredient(amount=amount, unit=unit, name=name, preparation=preparation),
        allow_case_t=True,
        source_text=cleaned_line,
    )
