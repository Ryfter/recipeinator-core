"""Tossed-out log helpers over the store's ``tossed_log`` setting."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from recipeinator import shoplist

_KEY = "tossed_log"
_MAX_ENTRIES = 500
_MAX_TEXT = 200

def _clean(value: Any) -> str: return "" if value is None else (value if isinstance(value, str) else str(value)).strip()[:_MAX_TEXT]

def _load(store: Any) -> list[dict[str, Any]]:
    raw = store.get_setting(_KEY)
    if raw is None: return []
    if isinstance(raw, str):
        if not raw.strip(): return []
        try: data = json.loads(raw)
        except ValueError: return []
    else: data = raw
    if not isinstance(data, list): return []
    loaded: list[dict[str, Any]] = []
    for raw_entry in data:
        if not isinstance(raw_entry, dict): continue
        item = _clean(raw_entry.get("item", ""))
        if not item: continue
        try: entry_id = int(raw_entry.get("id") or 0)
        except (TypeError, ValueError): entry_id = 0
        reorder = raw_entry.get("reorder", False)
        if not isinstance(reorder, bool): reorder = str(reorder).casefold() in {"1", "true", "yes", "on"}
        loaded.append({
            "id": entry_id, "item": item, "who": _clean(raw_entry.get("who", "")),
            "on": str(raw_entry.get("on") or ""), "reorder": bool(reorder),
            "note": _clean(raw_entry.get("note", "")),
        })
    return loaded

def _save(store: Any, loaded: list[dict[str, Any]]) -> None: store.set_setting(_KEY, json.dumps(loaded, ensure_ascii=False))

def _id_key(entry: dict[str, Any]) -> int: return entry["id"]
def entries(store: Any) -> list[dict[str, Any]]:
    return sorted(_load(store), key=_id_key, reverse=True)

def _on_text(today: Any) -> str:
    if today is None: return date.today().isoformat()
    if isinstance(today, str): return today.strip()
    return today.isoformat() if hasattr(today, "isoformat") else str(today)

def add(store: Any, item: Any, who: Any = "", reorder: Any = False, note: Any = "", today: Any = None) -> dict[str, Any]:
    clean_item = _clean(item)
    if not clean_item: raise ValueError("An item is required.")
    loaded = _load(store)
    next_id = 1
    for existing in loaded:
        next_id = max(next_id, existing["id"] + 1)
    entry = {
        "id": next_id, "item": clean_item, "who": _clean(who), "on": _on_text(today),
        "reorder": bool(reorder), "note": _clean(note),
    }
    loaded.append(entry)
    _save(store, loaded[-_MAX_ENTRIES:])
    if entry["reorder"]: shoplist.add_extra(store, clean_item)
    return dict(entry)

def remove(store: Any, entry_id: Any) -> bool:
    if isinstance(entry_id, bool): return False
    try: wanted = int(entry_id.strip()) if isinstance(entry_id, str) else int(entry_id)
    except (TypeError, ValueError): return False
    loaded = _load(store)
    remaining = [entry for entry in loaded if entry["id"] != wanted]
    if len(remaining) == len(loaded): return False
    _save(store, remaining)
    return True

def _frequent_key(row: tuple[str, int]) -> tuple[int, str]: return (-row[1], row[0].casefold())
def frequent(store: Any) -> list[tuple[str, int]]:
    grouped: dict[str, list[Any]] = {}
    for entry in _load(store):
        key = entry["item"].casefold()
        if key in grouped: grouped[key][1] += 1
        else: grouped[key] = [entry["item"], 1]
    rows = [(str(display), int(count)) for display, count in grouped.values() if count >= 2]
    rows.sort(key=_frequent_key)
    return rows
