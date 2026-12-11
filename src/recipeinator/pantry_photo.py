"""Prompt, strict JSON validation, and preview helpers for pantry photo imports."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
import json
import re
from typing import Any

PANTRY_PHOTO_FORMAT = "recipeinator-pantry-1"
MAX_ITEMS = 200
MAX_ITEM_CHARS = 80

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FENCE_RE = re.compile(r"```(?:json)?\s*\n?(.*?)```", re.DOTALL | re.IGNORECASE)

PANTRY_PHOTO_PROMPT = (
    "Look at this photo (a fridge, pantry shelf, or grocery receipt). "
    "List only the food items that are clearly visible. "
    "Never guess brands or amounts you cannot read. "
    "Reply with ONLY a single JSON object in this exact shape:\n"
    '{"format": "recipeinator-pantry-1", '
    '"have": ["milk", "eggs"], '
    '"use_soon": [{"item": "yogurt", "day": "2026-12-14"}], '
    '"unsure": ["something in a jar"]}\n'
    "Rules:\n"
    '- Keep "format" as "recipeinator-pantry-1".\n'
    '- Put clearly visible items in "have".\n'
    '- Put an item in "use_soon" ONLY when a use-by or best-by date is printed on the package, '
    'with "day" in YYYY-MM-DD format; otherwise omit it from "use_soon".\n'
    '- Put unclear or partially hidden items in "unsure".\n'
    "- Keep each item name under 80 characters and the total list under 200 items.\n"
    "- Reply with the JSON only, no extra commentary."
)


@dataclass(frozen=True)
class PreviewItem:
    """One item parsed from a pantry photo reply, ready for owner confirmation."""

    item: str
    day: str = ""
    unsure: bool = False

    @property
    def checked(self) -> bool:
        return not self.unsure


@dataclass(frozen=True)
class PantryPhotoResult:
    """Validated preview items extracted from one or more pantry photo replies."""

    items: tuple[PreviewItem, ...]

    @property
    def have_count(self) -> int:
        return sum(1 for entry in self.items if not entry.unsure)

    @property
    def unsure_count(self) -> int:
        return sum(1 for entry in self.items if entry.unsure)


def _clean_item(raw: Any, *, field_name: str) -> str:
    if not isinstance(raw, str):
        raise ValueError(f'Each entry in "{field_name}" must be text.')
    cleaned = " ".join(raw.split())
    if len(cleaned) > MAX_ITEM_CHARS:
        raise ValueError(
            f'Each item in "{field_name}" must be {MAX_ITEM_CHARS} characters or fewer.'
        )
    return cleaned


def _parse_iso_day(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError('Each "use_soon" entry needs a "day" in YYYY-MM-DD format.')
    text = raw.strip()
    if not _ISO_DATE_RE.match(text):
        raise ValueError(
            f'Date "{text}" is not valid. Use YYYY-MM-DD (for example, 2026-12-31).'
        )
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise ValueError(
            f'Date "{text}" is not a real calendar date. Use YYYY-MM-DD.'
        ) from None


def extract_json_text(raw: str) -> str:
    """Extract a JSON object from *raw*, tolerating code fences and surrounding prose."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Paste the JSON reply from your AI first.")
    text = raw.strip()

    # Check fenced code blocks first.
    for match in _FENCE_RE.finditer(text):
        candidate = match.group(1).strip()
        if candidate.startswith("{"):
            return candidate

    # Otherwise find the first JSON object using raw_decode.
    decoder = json.JSONDecoder()
    pos = 0
    while True:
        start = text.find("{", pos)
        if start == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            pos = start + 1
            continue
        if isinstance(obj, dict):
            return text[start:end]
        pos = start + 1

    raise ValueError(
        'Could not find a JSON object in the reply. Make sure it starts with "{" and ends with "}".'
    )


def parse_pantry_reply(raw: str) -> PantryPhotoResult:
    """Strictly validate a pantry photo JSON reply and return preview items.

    Raises ``ValueError`` with a plain sentence explaining what to fix when invalid.
    """
    json_text = extract_json_text(raw)
    try:
        data = json.loads(json_text)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"The reply is not valid JSON (near line {exc.lineno}, column {exc.colno}). "
            "Check for missing quotes or commas."
        ) from None

    if not isinstance(data, dict):
        raise ValueError("The reply must be a JSON object.")

    marker = data.get("format")
    if marker != PANTRY_PHOTO_FORMAT:
        raise ValueError(
            f'The reply must include "format": "{PANTRY_PHOTO_FORMAT}".'
        )

    raw_have = data.get("have", [])
    raw_use_soon = data.get("use_soon", [])
    raw_unsure = data.get("unsure", [])

    if not isinstance(raw_have, list):
        raise ValueError('"have" must be a list of item names.')
    if not isinstance(raw_use_soon, list):
        raise ValueError('"use_soon" must be a list of {"item", "day"} objects.')
    if not isinstance(raw_unsure, list):
        raise ValueError('"unsure" must be a list of item names.')

    if len(raw_have) + len(raw_use_soon) + len(raw_unsure) > MAX_ITEMS:
        raise ValueError(
            f"Too many items in one reply (maximum {MAX_ITEMS}). Trim the list and try again."
        )

    by_key: dict[str, PreviewItem] = {}
    order: list[str] = []

    for entry in raw_have:
        name = _clean_item(entry, field_name="have")
        if not name:
            continue
        key = name.casefold()
        if key not in by_key:
            by_key[key] = PreviewItem(item=name, day="", unsure=False)
            order.append(key)

    for entry in raw_use_soon:
        if not isinstance(entry, dict):
            raise ValueError('Each entry in "use_soon" must be an object with "item" and "day".')
        name = _clean_item(entry.get("item"), field_name="use_soon")
        if not name:
            raise ValueError('Each entry in "use_soon" needs a non-empty "item" name.')
        day = _parse_iso_day(entry.get("day"))
        key = name.casefold()
        if key in by_key:
            existing = by_key[key]
            chosen_day = min(existing.day, day) if existing.day else day
            by_key[key] = PreviewItem(item=existing.item, day=chosen_day, unsure=False)
        else:
            by_key[key] = PreviewItem(item=name, day=day, unsure=False)
            order.append(key)

    for entry in raw_unsure:
        name = _clean_item(entry, field_name="unsure")
        if not name:
            continue
        key = name.casefold()
        if key not in by_key:
            by_key[key] = PreviewItem(item=name, day="", unsure=True)
            order.append(key)

    if len(order) > MAX_ITEMS:
        raise ValueError(f"Too many items (maximum {MAX_ITEMS}).")

    return PantryPhotoResult(items=tuple(by_key[key] for key in order))


def merge_pantry_results(results: Sequence[PantryPhotoResult]) -> PantryPhotoResult:
    """Merge multiple validated pantry photo replies, preserving order and capping at MAX_ITEMS."""
    by_key: dict[str, PreviewItem] = {}
    order: list[str] = []
    for result in results:
        for entry in result.items:
            key = entry.item.casefold()
            if key in by_key:
                existing = by_key[key]
                unsure = existing.unsure and entry.unsure
                if existing.day and entry.day:
                    day = min(existing.day, entry.day)
                else:
                    day = existing.day or entry.day
                by_key[key] = PreviewItem(item=existing.item, day=day, unsure=unsure)
            elif len(order) < MAX_ITEMS:
                by_key[key] = entry
                order.append(key)
    return PantryPhotoResult(items=tuple(by_key[key] for key in order))
