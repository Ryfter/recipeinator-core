"""Import Paprika recipes as text and export recipes as Cooklang."""

from __future__ import annotations

import gzip
import io
import json
import zipfile
from typing import Any

_MAX_ENTRIES = 2000
_MAX_ENTRY_BYTES = 2 * 1024 * 1024
_MAX_TOTAL_BYTES = 50 * 1024 * 1024
_REMOVED = "@#~{}%"


def _field_text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(_field_text(item) for item in value)
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def _lines(value: Any) -> list[str]:
    return [line.strip() for line in _field_text(value).splitlines() if line.strip()]


def _one_line(value: Any) -> str:
    return " ".join(_field_text(value).splitlines()).strip()


def paprika_to_text(data: bytes) -> list[tuple[str, str]]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except Exception as exc:
        raise ValueError("not a Paprika recipes file") from exc
    results: list[tuple[str, str]] = []
    total = 0
    with archive:
        for info in archive.infolist()[:_MAX_ENTRIES]:
            if info.is_dir():
                continue
            try:
                with archive.open(info) as entry:
                    raw = entry.read(_MAX_ENTRY_BYTES + 1)
                if len(raw) > _MAX_ENTRY_BYTES:
                    continue
                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gzipped:
                    payload = gzipped.read(_MAX_ENTRY_BYTES + 1)
                if len(payload) > _MAX_ENTRY_BYTES:
                    continue
                total += len(payload)
                if total > _MAX_TOTAL_BYTES:
                    break
                parsed = json.loads(payload.decode("utf-8-sig"))
            except Exception:
                continue
            if not isinstance(parsed, dict):
                continue
            title = _one_line(parsed.get("name") or parsed.get("title"))
            if not title:
                continue
            notes = _lines(parsed.get("notes"))
            servings = _one_line(parsed.get("servings"))
            source = _one_line(parsed.get("source"))
            for label, value in (("Servings", servings), ("Source", source)):
                if value:
                    notes.append(f"{label}: {value}")
            lines = [title, "", "Ingredients", *_lines(parsed.get("ingredients")), "", "Instructions", *_lines(parsed.get("directions"))]
            if notes:
                lines.extend(["", "Notes", *notes])
            results.append((title, "\n".join(lines)))
    if not results:
        raise ValueError("no recipes found in Paprika file")
    return results


def _clean(value: Any) -> str:
    return "" if value is None else "".join(char for char in str(value) if char not in _REMOVED)


def to_cooklang(recipe: Any) -> str:
    info = getattr(recipe, "info", None) or {}
    servings = _one_line(info.get("Servings")) if isinstance(info, dict) else ""
    source = _one_line(info.get("Source")) if isinstance(info, dict) else ""
    if not source:
        source = _one_line(getattr(recipe, "source_note", ""))
    front = [f">> title: {_one_line(getattr(recipe, 'title', ''))}"]
    for key, value in (("servings", servings), ("source", source)):
        if value:
            front.append(f">> {key}: {value}")
    ingredients: list[str] = []
    for ingredient in getattr(recipe, "ingredients", None) or []:
        name = " ".join(_clean(getattr(ingredient, "name", "")).split())
        if not name:
            continue
        amount_value = getattr(ingredient, "amount", None)
        amount = "" if amount_value is None else str(amount_value).strip()
        unit = " ".join(_clean(getattr(ingredient, "unit", "")).split())
        if amount and unit:
            inner = f"{amount}%{unit}"
        elif amount:
            inner = amount
        elif unit:
            inner = f"%{unit}"
        else:
            inner = ""
        ingredients.append(f"@{name}{{{inner}}}")
    steps: list[str] = []
    for step in getattr(recipe, "instructions", None) or []:
        cleaned = _clean(step).strip()
        if cleaned:
            steps.append(cleaned)
    sections = ["\n".join(front)]
    for block in ("\n".join(ingredients), "\n\n".join(steps)):
        if block:
            sections.append(block)
    return "\n\n".join(sections) + "\n"
