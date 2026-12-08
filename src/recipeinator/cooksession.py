"""One shared cook session, stored as JSON in a setting."""

from __future__ import annotations

import json
from typing import Any

SESSION_KEY = "cook_session"


def _load(store: Any) -> dict[str, Any] | None:
    try:
        data = json.loads(store.get_setting(SESSION_KEY) or "")
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    recipe_id = data.get("recipe_id")
    step = data.get("step")
    version = data.get("version")
    if not isinstance(recipe_id, str) or not recipe_id:
        return None
    if isinstance(step, bool) or not isinstance(step, int):
        return None
    if isinstance(version, bool) or not isinstance(version, int):
        return None
    return {"recipe_id": recipe_id, "step": step, "version": version}


def _save(store: Any, recipe_id: str, step: int, version: int) -> None:
    store.set_setting(
        SESSION_KEY,
        json.dumps({"recipe_id": recipe_id, "step": step, "version": version}),
    )


def _state_for(store: Any, saved: dict[str, Any]) -> dict[str, Any] | None:
    recipe = store.get(saved["recipe_id"])
    if recipe is None:
        return None
    instructions = list(recipe.instructions or [])
    if not instructions:
        return None
    step = max(0, min(saved["step"], len(instructions) - 1))
    return {
        "recipe_id": saved["recipe_id"],
        "title": recipe.title,
        "step": step,
        "number": step + 1,
        "total": len(instructions),
        "text": instructions[step],
        "version": saved["version"],
    }


def _last_version(store: Any) -> int:
    """The newest version ever used, so followers never see the number go backwards."""
    try:
        value = json.loads(store.get_setting(SESSION_KEY) or "").get("version")
    except (AttributeError, TypeError, ValueError):
        return 0
    return value if type(value) is int else 0


def state(store: Any) -> dict[str, Any] | None:
    saved = _load(store)
    if saved is None:
        return None
    return _state_for(store, saved)


def start(store: Any, recipe_id: str) -> dict[str, Any]:
    recipe = store.get(recipe_id)
    if recipe is None:
        raise ValueError(f"No recipe with id '{recipe_id}'.")
    if not recipe.instructions:
        raise ValueError("This recipe has no steps.")
    _save(store, recipe_id, 0, _last_version(store) + 1)
    result = state(store)
    if result is None:
        raise ValueError("This recipe has no steps.")
    return result


def move(store: Any, to: str | int) -> dict[str, Any]:
    saved = _load(store)
    current = _state_for(store, saved) if saved is not None else None
    if saved is None or current is None:
        raise ValueError("No cook session is active.")
    word = to.strip().casefold() if isinstance(to, str) else ""
    if isinstance(to, bool):
        raise ValueError('Move to "next", "back", "repeat" or a step number.')
    if isinstance(to, int):
        step = to
    elif word == "next":
        step = current["step"] + 1
    elif word == "back":
        step = current["step"] - 1
    elif word == "repeat":
        step = current["step"]
    else:
        raise ValueError('Move to "next", "back", "repeat" or a step number.')
    step = max(0, min(step, current["total"] - 1))
    _save(store, saved["recipe_id"], step, saved["version"] + 1)
    result = state(store)
    if result is None:
        raise ValueError("No cook session is active.")
    return result


def stop(store: Any) -> None:
    store.set_setting(SESSION_KEY, json.dumps({"version": _last_version(store)}))
