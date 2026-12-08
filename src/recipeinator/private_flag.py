"""Helpers for the per-recipe Private flag.

Canonical Markdown: a ``Private`` Recipe Info row with value ``Yes`` when
set, and no such row otherwise.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from recipeinator.model import Recipe

# Sheet sync is intentionally unchanged for the Private flag: private
# recipes are kept in sheet push/pull exactly as before, and no read-only
# Private sheet column is added, to avoid changing the established sheet
# layout and pull mapping.
# Validation already whitelists Private via its known-fields set built
# from INFO_FIELDS + ("Private",); there is no second
# "not in INFO_FIELDS" check to update in validate.py.

PRIVATE_FIELD = "Private"
PRIVATE_YES = "Yes"

_TRUE_VALUES: frozenset[str] = frozenset(
    {"yes", "y", "true", "1", "on", "private", "mark private"}
)
_FALSE_VALUES: frozenset[str] = frozenset(
    {
        "no",
        "n",
        "false",
        "0",
        "off",
        "not private",
        "unprivate",
        "clear",
        "none",
        "public",
    }
)

_PRIVATE_ROW_RE = re.compile(r"^\|\s*Private\s*\|.*\|\s*$")
_PRIVATE_VALUE_RE = re.compile(
    r"^\|\s*Private\s*\|\s*((?:\\.|[^|])*)\|\s*$", re.MULTILINE
)
_RECIPE_ID_ROW_RE = re.compile(r"^\|\s*Recipe ID\s*\|")
_INFO_SEPARATOR_RE = re.compile(r"^\|[\s:|-]+\|$")


def parse_private_value(value: object) -> bool | None:
    """Parse a yes/no style private value; None means no usable value."""
    if isinstance(value, bool):
        return value
    if not isinstance(value, str):
        return None
    cleaned = value.strip().casefold()
    if cleaned in _TRUE_VALUES:
        return True
    if cleaned in _FALSE_VALUES:
        return False
    return None


def is_private_info(info: Mapping[str, str] | None) -> bool:
    """Return True when an info mapping has ``Private: Yes``."""
    if not info:
        return False
    raw = info.get(PRIVATE_FIELD, "")
    return isinstance(raw, str) and raw.strip().casefold() == "yes"


def is_private_recipe(recipe: Recipe) -> bool:
    """Return True when *recipe* is marked private."""
    info = getattr(recipe, "info", None)
    if not isinstance(info, Mapping):
        return False
    return is_private_info(info)


def is_private_markdown(markdown: str) -> bool:
    """Return True when canonical Markdown has a ``Private | Yes`` row."""
    if not isinstance(markdown, str):
        return False
    match = _PRIVATE_VALUE_RE.search(markdown)
    if match is None:
        return False
    return match.group(1).strip().replace("\\|", "|").casefold() == "yes"


def set_private_recipe(recipe: Recipe, private: bool) -> Recipe:
    """Set or clear the Private info field on *recipe* in place."""
    if private:
        recipe.info[PRIVATE_FIELD] = PRIVATE_YES
    else:
        recipe.info.pop(PRIVATE_FIELD, None)
    return recipe


def apply_private_to_markdown(markdown: str, private: bool) -> str:
    """Return Markdown with the Private row added (Yes) or removed.

    The row is inserted after Recipe ID when possible. Markdown without a
    recognizable Recipe Info table is returned unchanged so normal
    validation can report the real problem.
    """
    if not isinstance(markdown, str):
        raise TypeError("markdown must be a string")
    lines = markdown.splitlines()
    private_idx: int | None = None
    for idx, line in enumerate(lines):
        if _PRIVATE_ROW_RE.match(line.strip()):
            private_idx = idx
            break

    if private:
        row = "| Private | Yes |"
        if private_idx is not None:
            lines[private_idx] = row
        else:
            insert_idx: int | None = None
            for idx, line in enumerate(lines):
                if _RECIPE_ID_ROW_RE.match(line.strip()):
                    insert_idx = idx + 1
                    break
            if insert_idx is None:
                for idx, line in enumerate(lines):
                    if _INFO_SEPARATOR_RE.match(line.strip()) and idx > 0:
                        if "field" in lines[idx - 1].casefold():
                            insert_idx = idx + 1
                            break
            if insert_idx is None:
                return markdown
            lines.insert(insert_idx, row)
    elif private_idx is not None:
        del lines[private_idx]

    result = "\n".join(lines)
    if markdown.endswith("\n"):
        result += "\n"
    return result
