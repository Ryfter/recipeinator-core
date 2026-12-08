"""Rule-based suggestions for the weekly meal plan."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from fractions import Fraction
import re

from recipeinator.mealplan import MealPlan, week_days
from recipeinator.model import Recipe
from recipeinator.pantry import DEFAULT_STAPLES
from recipeinator.scale import _parse_amount, format_quantity, servings_number
from recipeinator.shopping import _canonical_unit, _clean_name, _name_key

__all__ = ["Advice", "advise", "item_key"]


@dataclass(frozen=True)
class Advice:
    kind: str
    day: date | None
    recipe_ids: tuple[str, ...]
    text: str


def item_key(name: object) -> str:
    """Return the shopping-style folded key for an ingredient/recipe name."""
    if name is None:
        return ""
    try:
        cleaned = _clean_name(str(name))
    except Exception:
        return ""
    if not cleaned:
        return ""
    try:
        return _name_key(cleaned)
    except Exception:
        return ""


def _make_staple_keys() -> frozenset[str]:
    keys: set[str] = set()
    for staple in DEFAULT_STAPLES:
        text = str(staple)
        exact = " ".join(text.strip().casefold().split())
        if exact:
            keys.add(exact)
        cleaned = _clean_name(text)
        if cleaned:
            keys.add(cleaned.casefold())
            keys.add(_name_key(cleaned))
            keys.add(item_key(cleaned))
    return frozenset(keys)


_STAPLE_KEYS = _make_staple_keys()
_KIND_ORDER = {"leftovers": 0, "shared": 1, "component": 2}
_GENERIC_VERSION_PATTERNS = (
    r"\s*[-–—]\s*version\b.*$",
    r"\s*\(version\b[^)]*\)\s*$",
    r"\s+version\s+[^()\s]+\s*$",
)


def _coerce_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return date.fromisoformat(text)
        except Exception:
            return None
    return None


def _day_label(day: date) -> str:
    return f"{day:%a %b} {day.day}"


def _format_number(value: Fraction | int) -> str:
    try:
        number = value if isinstance(value, Fraction) else Fraction(value)
    except Exception:
        return str(value)
    if number.denominator == 1:
        return str(number.numerator)
    try:
        return format_quantity(number, decimal=False)[0]
    except Exception:
        return str(float(number))


def _field(obj: object, name: str) -> object:
    if obj is None:
        return None
    if isinstance(obj, Mapping):
        return obj.get(name)
    return getattr(obj, name, None)


def _title(recipe: object) -> str:
    raw = _field(recipe, "title")
    if raw is None:
        return ""
    return str(raw).strip()


def _strip_generic_version(title: str) -> str:
    result = title
    for pattern in _GENERIC_VERSION_PATTERNS:
        try:
            stripped = re.sub(pattern, "", result, flags=re.IGNORECASE)
        except Exception:
            continue
        if stripped.strip():
            result = stripped.strip()
    return result


def _title_without_version(recipe: object) -> str:
    title = _title(recipe)
    if not title:
        return ""
    result = _strip_generic_version(title)

    version = ""
    info = _field(recipe, "info")
    if isinstance(info, Mapping):
        raw_version = info.get("Version")
        version = "" if raw_version is None else str(raw_version).strip()
    elif info is not None:
        try:
            raw_version = info.get("Version")  # type: ignore[attr-defined]
        except Exception:
            raw_version = None
        version = "" if raw_version is None else str(raw_version).strip()

    if version and result.casefold() != version.casefold():
        escaped = re.escape(version)
        patterns = (
            rf"\s*\(\s*(?:version\s+)?{escaped}\s*\)\s*$",
            rf"(?:\s+|[-–—(]\s*){escaped}\s*\)?\s*$",
        )
        for pattern in patterns:
            try:
                stripped = re.sub(pattern, "", result, flags=re.IGNORECASE)
            except Exception:
                continue
            if stripped.strip() and stripped != result:
                result = stripped.strip().rstrip("-–—( ").strip()
                break

    result = _strip_generic_version(result)
    return result.strip() or title


def _servings_for(recipe: object) -> Fraction | None:
    info = _field(recipe, "info")
    if not isinstance(info, Mapping):
        return None
    try:
        raw = info.get("Servings")
    except Exception:
        return None
    if raw is None or not isinstance(raw, str):
        return None
    try:
        value = servings_number(raw)
    except Exception:
        return None
    if value is None:
        return None
    try:
        return Fraction(value)
    except Exception:
        return None


def _ingredients(recipe: object) -> list[object]:
    raw = _field(recipe, "ingredients")
    if raw is None:
        return []
    if isinstance(raw, (str, Mapping)):
        return [raw]
    try:
        return list(raw)  # type: ignore[arg-type]
    except Exception:
        return []


def _ingredient_name(ingredient: object) -> str:
    raw = _field(ingredient, "name")
    if raw is None:
        return ""
    try:
        return _clean_name(str(raw))
    except Exception:
        return ""


def _ingredient_text(ingredient: object, name: str) -> str:
    raw = _field(ingredient, name)
    if raw is None:
        return ""
    return str(raw).strip()


def _is_staple(cleaned: str, key: str) -> bool:
    return cleaned.casefold() in _STAPLE_KEYS or key in _STAPLE_KEYS


def _coerce_lunch_days(days: object) -> set[date]:
    result: set[date] = set()
    if days is None:
        return result
    if isinstance(days, (date, str)):
        parsed = _coerce_date(days)
        if parsed is not None:
            result.add(parsed)
        return result
    try:
        iterator = iter(days)  # type: ignore[arg-type]
    except Exception:
        return result
    for item in iterator:
        parsed = _coerce_date(item)
        if parsed is not None:
            result.add(parsed)
    return result


def _coerce_household(value: object) -> int:
    if isinstance(value, bool):
        return 4
    try:
        if isinstance(value, float) and not value.is_integer():
            return 4
        number = int(value)  # type: ignore[arg-type]
    except Exception:
        return 4
    return number if number >= 1 else 4


def _coerce_recipes(recipes: object) -> dict[str, object]:
    result: dict[str, object] = {}
    if isinstance(recipes, Mapping):
        for key, recipe in recipes.items():
            if recipe is None:
                continue
            recipe_key = str(key).strip()
            if recipe_key:
                result[recipe_key] = recipe
        return result
    if recipes is None:
        return result
    try:
        iterator = iter(recipes)  # type: ignore[arg-type]
    except Exception:
        return result
    for recipe in iterator:
        raw_id = _field(recipe, "recipe_id") or _field(recipe, "id")
        if raw_id is None:
            continue
        recipe_key = str(raw_id).strip()
        if recipe_key:
            result[recipe_key] = recipe
    return result


def advise(
    plan: MealPlan,
    lunch_days: Iterable[date],
    recipes: Mapping[str, Recipe],
    *,
    household: int = 4,
    start: date,
) -> list[Advice]:
    """Return deterministic plain-language suggestions for one week.

    The function is defensive about odd stored data: recipes absent from
    ``recipes`` are skipped and malformed values never propagate errors.
    """
    start_day = _coerce_date(start)
    if start_day is None or not isinstance(plan, Mapping):
        return []

    household_size = _coerce_household(household)
    lunch_set = _coerce_lunch_days(lunch_days)
    recipes_by_id = _coerce_recipes(recipes)
    if not recipes_by_id:
        return []

    try:
        days = week_days(start_day)
    except Exception:
        return []

    planned: list[tuple[date, str, object]] = []
    seen_occurrences: set[tuple[date, str]] = set()
    try:
        for day in days:
            raw_ids = plan.get(day.isoformat(), [])
            if raw_ids is None:
                continue
            if isinstance(raw_ids, str):
                raw_id_list: Iterable[object] = [raw_ids]
            elif isinstance(raw_ids, (list, tuple)):
                raw_id_list = raw_ids
            else:
                try:
                    raw_id_list = list(raw_ids)  # type: ignore[arg-type]
                except Exception:
                    continue
            for raw_id in raw_id_list:
                if not isinstance(raw_id, str):
                    continue
                recipe_id = raw_id.strip()
                if not recipe_id or (day, recipe_id) in seen_occurrences:
                    continue
                recipe = recipes_by_id.get(recipe_id)
                if recipe is None:
                    continue
                seen_occurrences.add((day, recipe_id))
                planned.append((day, recipe_id, recipe))
    except Exception:
        return []

    if not planned:
        return []

    advices: list[Advice] = []

    planned_day_set = {day for day, _recipe_id, _recipe in planned}
    planned_days_by_alias: dict[str, list[date]] = {}
    for day, recipe_id, recipe in planned:
        aliases = {recipe_id}
        raw_alias = _field(recipe, "recipe_id") or _field(recipe, "id")
        if raw_alias:
            aliases.add(str(raw_alias).strip())
        for alias in aliases:
            if not alias:
                continue
            alias_days = planned_days_by_alias.setdefault(alias, [])
            if day not in alias_days:
                alias_days.append(day)

    # 1. Leftovers for a lunch day with no planned recipe of its own.
    try:
        for day, recipe_id, recipe in planned:
            next_day = day + timedelta(days=1)
            if next_day not in lunch_set or next_day in planned_day_set:
                continue
            servings = _servings_for(recipe)
            if servings is None:
                continue
            leftover = servings - household_size
            if leftover < 1:
                continue
            title = _title(recipe) or recipe_id
            text = (
                f"Cook {title} on {_day_label(day)}: it serves "
                f"{_format_number(servings)} and you are {household_size}, so "
                f"about {_format_number(leftover)} servings can be lunch on "
                f"{_day_label(next_day)}."
            )
            advices.append(
                Advice(
                    kind="leftovers",
                    day=day,
                    recipe_ids=(recipe_id,),
                    text=text,
                )
            )
    except Exception:
        pass

    # 2. Ingredients shared by two or more different planned recipes.
    try:
        buckets: dict[str, dict[str, object]] = {}
        for day, recipe_id, recipe in planned:
            for ingredient in _ingredients(recipe):
                cleaned = _ingredient_name(ingredient)
                if not cleaned:
                    continue
                key = _name_key(cleaned)
                if not key or _is_staple(cleaned, key):
                    continue
                amount_text = _ingredient_text(ingredient, "amount")
                unit_text = _ingredient_text(ingredient, "unit")
                unit_key = _canonical_unit(unit_text) if amount_text else ""
                bucket = buckets.get(key)
                if bucket is None:
                    bucket = {
                        "name": cleaned,
                        "unit": unit_key,
                        "entries": [],
                        "recipe_ids": [],
                    }
                    buckets[key] = bucket
                entries = bucket["entries"]
                assert isinstance(entries, list)
                entries.append(
                    (
                        day,
                        recipe_id,
                        _title(recipe) or recipe_id,
                        amount_text,
                        unit_key,
                    )
                )
                recipe_ids = bucket["recipe_ids"]
                assert isinstance(recipe_ids, list)
                if recipe_id not in recipe_ids:
                    recipe_ids.append(recipe_id)

        for bucket in buckets.values():
            recipe_ids_obj = bucket["recipe_ids"]
            entries_obj = bucket["entries"]
            if not isinstance(recipe_ids_obj, list) or not isinstance(entries_obj, list):
                continue
            if len(recipe_ids_obj) < 2:
                continue

            first_by_recipe: dict[str, tuple[date, str, str, str, str]] = {}
            ordered_recipe_ids: list[str] = []
            for entry in entries_obj:
                entry_recipe_id = entry[1]
                if entry_recipe_id not in first_by_recipe:
                    first_by_recipe[entry_recipe_id] = entry
                    ordered_recipe_ids.append(entry_recipe_id)

            parts = [
                f"{first_by_recipe[rid][2]} ({_day_label(first_by_recipe[rid][0])})"
                for rid in ordered_recipe_ids
            ]
            if len(parts) == 2:
                joined = f"{parts[0]} and {parts[1]}"
            elif len(parts) > 2:
                joined = ", ".join(parts[:-1]) + f" and {parts[-1]}"
            else:
                continue

            display_name = str(bucket["name"])
            text = f"{display_name} is in {joined}: buy it once"

            total: Fraction | None = None
            entry_units = {entry[4] for entry in entries_obj}
            if (
                entries_obj
                and len(entry_units) == 1
                and all(entry[3] for entry in entries_obj)
            ):
                running_total = Fraction(0, 1)
                parseable = True
                for entry in entries_obj:
                    try:
                        parsed = _parse_amount(entry[3])
                    except Exception:
                        parsed = None
                    if parsed is None or parsed[1] is not None or parsed[4] is not None:
                        parseable = False
                        break
                    running_total += parsed[0]
                if parseable:
                    total = running_total

            if total is not None:
                quantity = _format_number(total)
                unit = (
                    next(iter(entry_units))
                    if entry_units
                    else str(bucket["unit"])
                )
                if unit:
                    text += f" (about {quantity} {unit} in total)."
                else:
                    text += f" (about {quantity} in total)."
            else:
                text += "."

            earliest_day = min(entry[0] for entry in entries_obj)
            advices.append(
                Advice(
                    kind="shared",
                    day=earliest_day,
                    recipe_ids=tuple(ordered_recipe_ids),
                    text=text,
                )
            )
    except Exception:
        pass

    # 3. Cook-once components: a saved recipe used as an ingredient.
    try:
        candidates_by_key: dict[str, list[tuple[str, object, str]]] = {}
        for candidate_id, candidate_recipe in recipes_by_id.items():
            candidate_title = _title_without_version(candidate_recipe)
            candidate_key = item_key(candidate_title)
            if not candidate_key:
                continue
            candidates_by_key.setdefault(candidate_key, []).append(
                (candidate_id, candidate_recipe, candidate_title)
            )
        for candidates in candidates_by_key.values():
            candidates.sort(key=lambda item: (item[2].casefold(), item[0]))

        seen_pairs: set[tuple[str, str]] = set()
        for b_day, b_id, b_recipe in planned:
            b_title = _title_without_version(b_recipe) or _title(b_recipe) or b_id
            b_recipe_id_attr = str(
                _field(b_recipe, "recipe_id") or _field(b_recipe, "id") or ""
            ).strip()
            for ingredient in _ingredients(b_recipe):
                cleaned = _ingredient_name(ingredient)
                if not cleaned:
                    continue
                ingredient_key = _name_key(cleaned)
                if not ingredient_key:
                    continue
                for a_id, a_recipe, a_title in candidates_by_key.get(
                    ingredient_key, []
                ):
                    a_recipe_id_attr = str(
                        _field(a_recipe, "recipe_id") or _field(a_recipe, "id") or ""
                    ).strip()
                    if (
                        a_id == b_id
                        or a_recipe is b_recipe
                        or (a_recipe_id_attr and a_recipe_id_attr == b_id)
                        or (b_recipe_id_attr and a_recipe_id_attr == b_recipe_id_attr)
                        or (b_recipe_id_attr and a_id == b_recipe_id_attr)
                    ):
                        continue
                    pair = (a_id, b_id)
                    if pair in seen_pairs:
                        continue

                    a_days: list[date] = []
                    for alias in (a_id, a_recipe_id_attr):
                        if not alias:
                            continue
                        for a_day in planned_days_by_alias.get(alias, []):
                            if a_day not in a_days:
                                a_days.append(a_day)
                    recent_days = [
                        a_day
                        for a_day in a_days
                        if 1 <= (b_day - a_day).days <= 3
                    ]

                    if recent_days:
                        a_day = max(recent_days)
                        text = (
                            f"{b_title} ({_day_label(b_day)}) can use leftover "
                            f"{a_title} from {_day_label(a_day)}: make extra {a_title}."
                        )
                    else:
                        text = (
                            f"{b_title} uses {cleaned}: make a double batch of "
                            f"{a_title} a day or two earlier."
                        )

                    seen_pairs.add(pair)
                    advices.append(
                        Advice(
                            kind="component",
                            day=b_day,
                            recipe_ids=(a_id, b_id),
                            text=text,
                        )
                    )
    except Exception:
        pass

    return sorted(
        advices,
        key=lambda advice: (
            advice.day or date.min,
            _KIND_ORDER.get(advice.kind, len(_KIND_ORDER)),
        ),
    )
