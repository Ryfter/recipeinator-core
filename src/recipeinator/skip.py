"""Menu-plan skip detection and duplicate title grouping."""

from __future__ import annotations

from collections.abc import Sequence
import re

from recipeinator.parse.raw import is_recipe_heading

_MENU_TITLE_RE = re.compile(r"^(?:dinner\s+)?menu\b", re.IGNORECASE)
_WEEK_OF_RE = re.compile(r"week\s+of\s+\d{4}-\d{2}-\d{2}", re.IGNORECASE)
_HEADING_RE = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]*)?(?:(?:\*{1,2}|_{1,2})[ \t]*)?"
    r"(?:ingredients|directions|instructions|method|preparation|steps)"
    r"(?:\*{1,2}|_{1,2})?[ \t]*(?::|\r?$)",
    re.IGNORECASE | re.MULTILINE,
)
_WEEKDAY_RE = re.compile(
    r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE,
)
_RECIPE_PREFIX_RE = re.compile(r"^\s*recipe\s*:\s*", re.IGNORECASE)
_PUNCT_OR_SPACE_RE = re.compile(r"[\W_]+")


def is_menu_plan(title: str, text: str) -> bool:
    """Return True if a document looks like a menu plan rather than a recipe."""
    stripped_title = title.strip()
    if _MENU_TITLE_RE.search(stripped_title) or _WEEK_OF_RE.search(stripped_title):
        return True
    if _HEADING_RE.search(text):
        return False
    if any(is_recipe_heading(line) for line in text.splitlines()):
        return False
    weekdays = {match.lower() for match in _WEEKDAY_RE.findall(text)}
    return len(weekdays) >= 3


def normalize_title(title: str) -> str:
    """Normalize a recipe title for duplicate detection."""
    cleaned = _RECIPE_PREFIX_RE.sub("", title.lower())
    return _PUNCT_OR_SPACE_RE.sub(" ", cleaned).strip()


def find_duplicates(titles: Sequence[str]) -> list[list[int]]:
    """Group indexes of titles that share a normalized form (groups of 2+ only)."""
    groups: dict[str, list[int]] = {}
    for index, title in enumerate(titles):
        key = normalize_title(title)
        if not key:
            continue
        groups.setdefault(key, []).append(index)
    return [indexes for indexes in groups.values() if len(indexes) >= 2]
