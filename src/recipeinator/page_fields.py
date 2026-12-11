"""Which recipe details show on the main recipe page (the rest stay in Recipe info).

The owner's choice is stored in the settings table under ``recipe_page_fields`` as a
JSON list of item names. When it was never saved, ``DEFAULT_PAGE_FIELDS`` applies.
Cook's notes (the dated lines added with 'Add a note') are always shown and are not
an item here.
"""

from __future__ import annotations

import json
import re
from typing import Any

SETTING_KEY = "recipe_page_fields"

# Every item the owner can tick, in the order the facts block and Settings list them.
PAGE_FIELDS: tuple[str, ...] = (
    "Creator", "Shared by", "Status", "Cooking method", "Tags", "Category", "Cuisine", "Difficulty",
    "Servings", "Cost per serving", "Prep time", "Cook time", "Total time", "Rating", "Cookbook",
    "Source", "Source icon", "Capture type", "Notes", "Story",
)

DEFAULT_PAGE_FIELDS: tuple[str, ...] = ("Cooking method", "Servings", "Total time", "Rating")

# Items that are whole page sections, not one-line facts.
SECTION_FIELDS: frozenset[str] = frozenset({"Notes", "Story"})

# Items not shown as a plain 'label: value' fact (Rating keeps its mark in the title row;
# Source is built from the source link; Cooking method is the method tags, as filter links;
# Source icon is the Source type's icon with its name, and is off to start with;
# Cost per serving is computed from recorded purchase prices and is off to start with).
_NOT_PLAIN_FACTS: frozenset[str] = (
    frozenset({"Rating", "Source", "Cooking method", "Source icon", "Cost per serving"}) | SECTION_FIELDS
)

# A cook's note line as notes.add_note writes it: "- YYYY-MM-DD: text".
_COOK_NOTE_RE = re.compile(r"^\s*-\s+(\d{4}-\d{2}-\d{2}):\s+(.+?)\s*$", re.ASCII)


def parse_page_fields(raw: str | None) -> tuple[str, ...]:
    """The chosen items from a stored value; the defaults when unset or unreadable."""
    if not raw:
        return DEFAULT_PAGE_FIELDS
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return DEFAULT_PAGE_FIELDS
    if not isinstance(data, list):
        return DEFAULT_PAGE_FIELDS
    chosen = {item for item in data if isinstance(item, str)}
    return tuple(name for name in PAGE_FIELDS if name in chosen)


def dump_page_fields(names: Any) -> str:
    """The stored value for a choice; unknown names are dropped. An empty choice stays '[]'."""
    chosen = {str(n) for n in names or ()}
    return json.dumps([name for name in PAGE_FIELDS if name in chosen])


def load_page_fields(store: Any) -> tuple[str, ...]:
    """The owner's chosen items from the store."""
    try:
        raw = store.get_setting(SETTING_KEY)
    except Exception:
        raw = None
    return parse_page_fields(raw)


def save_page_fields(store: Any, names: Any) -> tuple[str, ...]:
    """Store the owner's choice and return it as it will be read back."""
    value = dump_page_fields(names)
    store.set_setting(SETTING_KEY, value)
    return parse_page_fields(value)


def split_notes(text: str | None) -> tuple[str, list[dict[str, str]]]:
    """Split a recipe's Notes into its own text and the cook's notes lines.

    Returns (own_notes_text, [{"date": "YYYY-MM-DD", "text": "..."}]) in written order.
    """
    own: list[str] = []
    cook: list[dict[str, str]] = []
    for line in (text or "").splitlines():
        match = _COOK_NOTE_RE.match(line)
        if match:
            cook.append({"date": match.group(1), "text": match.group(2)})
        else:
            own.append(line)
    return "\n".join(own).strip(), cook


def plain_fact_fields(chosen: tuple[str, ...]) -> list[str]:
    """Chosen items shown as plain 'label: value' facts, in PAGE_FIELDS order."""
    return [name for name in chosen if name not in _NOT_PLAIN_FACTS]
