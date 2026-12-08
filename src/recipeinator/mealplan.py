"""Pure helpers for the weekly meal plan.

A plan maps ISO date text (``"2026-12-07"``) to recipe ids in the order
they were added to that day.  This module is intentionally pure: it does
no I/O and never raises for malformed stored data.
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

MealPlan = dict[str, list[str]]

MAX_PER_DAY = 6

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII)


def week_start(day: date) -> date:
    """Return the Monday of ``day``'s week."""
    return day - timedelta(days=day.weekday())


def week_days(start: date) -> list[date]:
    """Return seven consecutive dates beginning at ``start``."""
    return [start + timedelta(days=offset) for offset in range(7)]


def _parse_iso_date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if _ISO_DATE_RE.fullmatch(text) is None:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _copy_plan(plan: MealPlan) -> MealPlan:
    copied: MealPlan = {}
    if not plan:
        return copied
    for key, recipe_ids in plan.items():
        if isinstance(recipe_ids, (list, tuple)):
            copied[key] = list(recipe_ids)
        elif recipe_ids is None:
            copied[key] = []
        else:
            copied[key] = [recipe_ids]  # type: ignore[list-item]
    return copied


def parse_plan(raw: str | None) -> MealPlan:
    """Tolerantly parse stored meal-plan JSON.

    ``None``, empty input, bad JSON, and non-object JSON all produce an
    empty plan.  Invalid dates, non-list day values, blank or non-string
    recipe ids, and duplicate ids within a day are dropped.
    """
    try:
        if raw is None or not isinstance(raw, str) or not raw.strip():
            return {}
        try:
            data = json.loads(raw)
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}

        result: MealPlan = {}
        for key, value in data.items():
            parsed = _parse_iso_date(key)
            if parsed is None:
                continue
            if not isinstance(value, list):
                continue
            recipe_ids: list[str] = []
            seen: set[str] = set()
            for item in value:
                if not isinstance(item, str):
                    continue
                cleaned = item.strip()
                if not cleaned or cleaned in seen:
                    continue
                seen.add(cleaned)
                recipe_ids.append(cleaned)
            if recipe_ids:
                result[parsed.isoformat()] = recipe_ids
        return result
    except Exception:
        return {}


def dump_plan(plan: MealPlan) -> str:
    """Serialize ``plan`` with sorted keys, dropping empty days.

    Returns ``""`` when there is nothing left to store, matching the
    empty representation used for other settings in the app.
    """
    if not plan:
        return ""
    cleaned: MealPlan = {}
    for key, recipe_ids in plan.items():
        if not recipe_ids:
            continue
        if isinstance(recipe_ids, (list, tuple)):
            cleaned[str(key)] = list(recipe_ids)
        else:
            cleaned[str(key)] = [recipe_ids]  # type: ignore[list-item]
    if not cleaned:
        return ""
    return json.dumps(cleaned, sort_keys=True)


def add_entry(plan: MealPlan, day: date, recipe_id: str) -> MealPlan:
    """Return a new plan with ``recipe_id`` added to ``day``.

    Duplicate ids within a day are ignored, as is a seventh id for a
    day (the maximum is six).  The input plan is never mutated.
    """
    result = _copy_plan(plan)
    if not isinstance(recipe_id, str):
        return result
    cleaned = recipe_id.strip()
    if not cleaned:
        return result
    try:
        key = day.isoformat()
    except Exception:
        return result

    existing = result.get(key)
    if existing is None:
        result[key] = [cleaned]
        return result
    if cleaned in existing or len(existing) >= MAX_PER_DAY:
        return result
    existing.append(cleaned)
    return result


def remove_entry(plan: MealPlan, day: date, recipe_id: str) -> MealPlan:
    """Return a new plan without ``recipe_id`` on ``day``.

    Missing days and missing ids are ignored.  A day left empty by the
    removal is removed from the returned plan.
    """
    result = _copy_plan(plan)
    if not isinstance(recipe_id, str):
        return result
    cleaned = recipe_id.strip()
    if not cleaned:
        return result
    try:
        key = day.isoformat()
    except Exception:
        return result
    if key not in result:
        return result

    remaining = [
        item
        for item in result[key]
        if item != recipe_id and item != cleaned
    ]
    if remaining:
        result[key] = remaining
    else:
        del result[key]
    return result


def recipe_ids_for_week(plan: MealPlan, start: date) -> list[str]:
    """Return unique recipe ids for the seven days from ``start``.

    Ids appear in day order, keeping only their first occurrence.
    """
    result: list[str] = []
    if not plan:
        return result
    seen: set[str] = set()
    try:
        days = week_days(start)
    except Exception:
        return result
    for day in days:
        for recipe_id in plan.get(day.isoformat(), []):
            if not isinstance(recipe_id, str) or recipe_id in seen:
                continue
            seen.add(recipe_id)
            result.append(recipe_id)
    return result
