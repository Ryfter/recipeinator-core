"""Pure helpers for dinner invitations and guest replies."""

from __future__ import annotations

import json
import secrets
from datetime import date
from typing import Any

from recipeinator import mealplan

_KEY = "invites"
_MAX_INVITES = 200
_COMING_VALUES = ("yes", "no", "maybe")

def _load(store: Any) -> list[dict[str, Any]]:
    raw = store.get_setting(_KEY)
    if not raw: return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list): return []
    invites: list[dict[str, Any]] = []
    for entry in data:
        if not isinstance(entry, dict): continue
        recipes = entry.get("recipes")
        if not isinstance(recipes, list): recipes = []
        coming = entry.get("coming")
        if coming not in _COMING_VALUES: coming = ""
        invites.append({
            "id": entry.get("id", ""), "token": str(entry.get("token") or ""),
            "day": str(entry.get("day") or ""), "guest": str(entry.get("guest") or ""),
            "recipes": [str(item) for item in recipes if str(item).strip()],
            "note": str(entry.get("note") or ""), "coming": coming,
            "feedback": str(entry.get("feedback") or "")[:1000],
            "replied_on": str(entry.get("replied_on") or ""),
        })
    return invites

def _day_text(invite: dict[str, Any]) -> str: return str(invite.get("day") or "")

def _newest_first(items: list[dict[str, Any]]) -> list[dict[str, Any]]: return sorted(reversed(items), key=_day_text, reverse=True)

def _save(store: Any, items: list[dict[str, Any]]) -> None: store.set_setting(_KEY, json.dumps(_newest_first(items)[:_MAX_INVITES]))

def _find(items: list[dict[str, Any]], token: object) -> dict[str, Any] | None:
    needle = str(token or "")
    if not needle: return None
    for item in items:
        stored = str(item.get("token") or "")
        if stored and secrets.compare_digest(stored.encode("utf-8"), needle.encode("utf-8")): return item
    return None

def create(store: Any, day: date, guest: str, recipes: list[str] | None = None, note: str = "") -> dict[str, Any]:
    if isinstance(day, str):
        try: clean_day = date.fromisoformat(day.strip())
        except ValueError: raise ValueError("Day must be a date like 2026-12-31.") from None
    elif isinstance(day, date): clean_day = day
    else: raise ValueError("Day must be a date like 2026-12-31.")
    if not isinstance(guest, str) or not guest.strip(): raise ValueError("Guest name is required.")
    if recipes is None:
        plan = mealplan.parse_plan(store.get_setting("meal_plan") or "")
        raw_recipes = plan.get(clean_day.isoformat(), [])
    elif isinstance(recipes, str): raw_recipes = [recipes]
    else: raw_recipes = list(recipes)
    chosen: list[str] = []
    seen: set[str] = set()
    for raw_id in raw_recipes:
        clean_id = str(raw_id).strip() if raw_id is not None else ""
        if clean_id and clean_id not in seen:
            seen.add(clean_id)
            chosen.append(clean_id)
    if not chosen: raise ValueError("At least one recipe is required.")
    for recipe_id in chosen:
        if store.get(recipe_id) is None: raise ValueError(f"No recipe with id '{recipe_id}'.")
    items = _load(store)
    highest = 0
    for item in items:
        try: highest = max(highest, int(str(item.get("id")).strip()))
        except (TypeError, ValueError): continue
    token = secrets.token_urlsafe(16)
    while token in {str(item.get("token") or "") for item in items}:
        token = secrets.token_urlsafe(16)
    invite = {
        "id": highest + 1, "token": token, "day": clean_day.isoformat(),
        "guest": guest.strip(), "recipes": chosen, "note": str(note or "").strip(),
        "coming": "", "feedback": "", "replied_on": "",
    }
    items.append(invite)
    _save(store, items)
    return invite

def all_invites(store: Any) -> list[dict[str, Any]]: return _newest_first(_load(store))[:_MAX_INVITES]

def by_token(store: Any, token: str) -> dict[str, Any] | None: return _find(_load(store), token)

def reply(store: Any, token: str, coming: str, feedback: str = "") -> bool:
    if coming not in _COMING_VALUES: raise ValueError("Coming must be yes, no or maybe.")
    items = _load(store)
    invite = _find(items, token)
    if invite is None: return False
    invite["coming"] = coming
    invite["feedback"] = str(feedback or "").strip()[:1000]
    invite["replied_on"] = date.today().isoformat()
    _save(store, items)
    return True

def remove(store: Any, invite_id: object) -> bool:
    target = str(invite_id).strip() if invite_id is not None else ""
    items = _load(store)
    for item in items:
        if target and str(item.get("id")) == target:
            items.remove(item)
            _save(store, items)
            return True
    return False

def message(store: Any, invite: dict[str, Any], link: str) -> str:
    guest = str(invite.get("guest") or "")
    day = str(invite.get("day") or "")
    recipes = invite.get("recipes") or []
    if isinstance(recipes, str): recipes = [recipes]
    if not isinstance(recipes, (list, tuple)): recipes = []
    lines = [f"Hi {guest},", "", f"You are invited on {day}.", ""]
    if recipes:
        lines.append("Menu:")
        for recipe_id in recipes:
            recipe = store.get(recipe_id)
            if recipe is None: title = recipe_id
            elif isinstance(recipe, dict): title = recipe.get("title") or recipe_id
            else: title = getattr(recipe, "title", recipe_id) or recipe_id
            lines.append(f"- {title}")
        lines.append("")
    note = str(invite.get("note") or "").strip()
    if note:
        lines.append(note)
        lines.append("")
    lines.append(f"Please reply here: {link}")
    return "\n".join(lines)
