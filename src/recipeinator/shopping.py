"""Merge scaled recipe ingredients into one tidy shopping list."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from fractions import Fraction
import re

from recipeinator.model import Recipe
from recipeinator.scale import _parse_amount, format_quantity, scale_recipe
from recipeinator.units import _format_converted, _target_unit


@dataclass(frozen=True)
class Alternative:
    amount: str
    unit: str


@dataclass(frozen=True)
class ShoppingLine:
    name: str
    amount: str
    unit: str
    recipes: tuple[str, ...]
    alternatives: tuple[Alternative, ...] = ()


_UNIT_ALIASES: dict[str, str] = {
    "tsp": "tsp",
    "tsps": "tsp",
    "teaspoon": "tsp",
    "teaspoons": "tsp",
    "tbsp": "tbsp",
    "tbsps": "tbsp",
    "tbs": "tbsp",
    "tblsp": "tbsp",
    "tblsps": "tbsp",
    "tablespoon": "tbsp",
    "tablespoons": "tbsp",
    "cup": "cup",
    "cups": "cup",
    "c": "cup",
    "oz": "oz",
    "ounce": "oz",
    "ounces": "oz",
    "lb": "lb",
    "lbs": "lb",
    "pound": "lb",
    "pounds": "lb",
    "g": "g",
    "gram": "g",
    "grams": "g",
    "gr": "g",
    "gs": "g",
    "kg": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "kilogramme": "kg",
    "kilogrammes": "kg",
    "mg": "mg",
    "milligram": "mg",
    "milligrams": "mg",
    "milligramme": "mg",
    "milligrammes": "mg",
    "ml": "ml",
    "milliliter": "ml",
    "milliliters": "ml",
    "millilitre": "ml",
    "millilitres": "ml",
    "l": "l",
    "liter": "l",
    "liters": "l",
    "litre": "l",
    "litres": "l",
    "clove": "clove",
    "cloves": "clove",
    "can": "can",
    "cans": "can",
    "pinch": "pinch",
    "pinches": "pinch",
    "fl oz": "fl oz",
    "floz": "fl oz",
    "fluid ounce": "fl oz",
    "fluid ounces": "fl oz",
    "pint": "pint",
    "pints": "pint",
    "pt": "pint",
    "quart": "quart",
    "quarts": "quart",
    "qt": "quart",
    "gallon": "gallon",
    "gallons": "gallon",
    "gal": "gallon",
}


_VOLUME_TO_ML: dict[str, Fraction] = {
    "tsp": Fraction(5, 1),
    "tbsp": Fraction(15, 1),
    "fl oz": Fraction(30, 1),
    "cup": Fraction(240, 1),
    "pint": Fraction(480, 1),
    "quart": Fraction(960, 1),
    "gallon": Fraction(3840, 1),
    "ml": Fraction(1, 1),
    "l": Fraction(1000, 1),
}

_WEIGHT_TO_G: dict[str, Fraction] = {
    "oz": Fraction(28, 1),
    "lb": Fraction(454, 1),
    "g": Fraction(1, 1),
    "kg": Fraction(1000, 1),
}

_METRIC_VOLUME_UNITS = frozenset({"ml", "l"})
_METRIC_WEIGHT_UNITS = frozenset({"g", "kg"})

_VOLUME_CANDIDATES: tuple[tuple[str, Fraction], ...] = (
    ("tsp", Fraction(5, 1)),
    ("tbsp", Fraction(15, 1)),
    ("cup", Fraction(240, 1)),
    ("ml", Fraction(1, 1)),
    ("l", Fraction(1000, 1)),
)

_WEIGHT_CANDIDATES: tuple[tuple[str, Fraction], ...] = (
    ("oz", Fraction(28, 1)),
    ("lb", Fraction(454, 1)),
    ("g", Fraction(1, 1)),
    ("kg", Fraction(1000, 1)),
)

# A quarter of each unit's smallest cook-friendly display step:
# 1/4 for mixed fractions, 0.1 for oz/lb, 5 for ml/g, and 0.01 for l/kg.
_MINIMUM_ALTERNATIVE_VALUES: dict[str, Fraction] = {
    "tsp": Fraction(1, 16),
    "tbsp": Fraction(1, 16),
    "cup": Fraction(1, 16),
    "ml": Fraction(5, 4),
    "l": Fraction(1, 400),
    "oz": Fraction(1, 40),
    "lb": Fraction(1, 40),
    "g": Fraction(5, 4),
    "kg": Fraction(1, 400),
}


@dataclass
class _Bucket:
    kind: str
    name: str
    name_key: str
    unit: str
    total: Fraction | None = None
    amount: str = ""
    recipes: set[str] = field(default_factory=set)
    measure_kind: str = ""
    units: set[str] = field(default_factory=set)
    unit_totals: dict[str, Fraction] = field(default_factory=dict)
    base_total: Fraction = Fraction(0, 1)
    all_metric: bool = True


def _singular_word(word: str) -> str:
    """Fold a trailing plural ``s``/``es`` for an already-lower-cased word."""
    if len(word) <= 2:
        return word
    if word.endswith(("oes", "ches", "shes", "sses", "xes", "zes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _clean_name(name: str | None) -> str:
    """Collapse whitespace and drop preparation notes from an ingredient name."""
    if not name:
        return ""
    text = name.split(",", 1)[0].strip()
    text = re.sub(r"\s*\([^()]*\)\s*$", "", text).strip()
    text = " ".join(text.split())
    if text.casefold().endswith(" to taste"):
        text = text[: -len(" to taste")].rstrip()
    return text.rstrip(".").strip()


def _name_key(cleaned: str) -> str:
    parts = cleaned.casefold().split(" ")
    if parts:
        parts[-1] = _singular_word(parts[-1])
    return " ".join(parts)


def _canonical_unit(unit: str | None) -> str:
    if not unit:
        return ""
    text = " ".join(unit.strip().lower().replace(".", " ").split())
    if not text:
        return ""
    alias = _UNIT_ALIASES.get(text)
    if alias is not None:
        return alias
    parts = text.split(" ")
    parts[-1] = _singular_word(parts[-1])
    return " ".join(parts)


def _make_alternatives(
    base_total: Fraction, kind: str, display_unit: str
) -> tuple[Alternative, ...]:
    candidates = _VOLUME_CANDIDATES if kind == "volume" else _WEIGHT_CANDIDATES
    alternatives: list[Alternative] = []
    for unit, divisor in candidates:
        if unit == display_unit:
            continue
        exact = base_total / divisor
        if exact <= 0 or exact > 10000:
            continue
        if exact < _MINIMUM_ALTERNATIVE_VALUES.get(unit, Fraction(0, 1)):
            continue
        system = (
            "metric"
            if unit in _METRIC_VOLUME_UNITS or unit in _METRIC_WEIGHT_UNITS
            else "us"
        )
        amount = _format_converted(base_total, system, kind, unit)
        if amount.strip() in {"", "0", "0.0", "0.00"}:
            continue
        alternatives.append(Alternative(amount=amount, unit=unit))
    return tuple(alternatives)


def _mixed_amount_and_unit(
    base_total: Fraction, kind: str, all_metric: bool
) -> tuple[str, str]:
    system = "metric" if all_metric else "us"
    unit = _target_unit(base_total, system, kind)
    amount = _format_converted(base_total, system, kind, unit)
    return amount, unit


def merge_ingredients(
    entries: Iterable[tuple[Recipe, Fraction]],
) -> list[ShoppingLine]:
    """Merge scaled ingredients from several recipes into shopping lines."""
    buckets: dict[tuple, _Bucket] = {}
    text_counter = 0

    for recipe, factor_value in entries:
        try:
            factor = (
                factor_value
                if isinstance(factor_value, Fraction)
                else Fraction(factor_value)  # type: ignore[arg-type]
            )
        except Exception:
            factor = Fraction(1, 1)
        if factor <= 0:
            factor = Fraction(1, 1)

        try:
            scaled_result = scale_recipe(recipe, factor)
            scaled_ingredients = scaled_result.recipe.ingredients
            unscalable = set(scaled_result.unscalable)
        except Exception:
            scaled_ingredients = list(recipe.ingredients)
            unscalable = set()

        for index, ingredient in enumerate(scaled_ingredients):
            cleaned = _clean_name(ingredient.name)
            if not cleaned:
                continue
            display_name = cleaned
            name_key = _name_key(cleaned)
            title = recipe.title or ""
            scaled_amount = (ingredient.amount or "").strip()
            unit = _canonical_unit(ingredient.unit)
            original_amount = ""
            if 0 <= index < len(recipe.ingredients):
                original_amount = recipe.ingredients[index].amount or ""

            if not scaled_amount or scaled_amount.casefold() == "to taste":
                key = ("empty", name_key)
                bucket = buckets.get(key)
                if bucket is None:
                    bucket = _Bucket(
                        kind="empty",
                        name=display_name,
                        name_key=name_key,
                        unit="",
                    )
                    buckets[key] = bucket
                bucket.recipes.add(title)
                continue

            parsed = None
            if index not in unscalable:
                if original_amount.strip():
                    parsed = _parse_amount(original_amount)
                else:
                    parsed = _parse_amount(scaled_amount)

            if (
                index in unscalable
                or parsed is None
                or parsed[1] is not None
                or parsed[4] is not None
            ):
                text_counter += 1
                key = ("text", text_counter)
                bucket = _Bucket(
                    kind="text",
                    name=display_name,
                    name_key=name_key,
                    unit=unit,
                    amount=scaled_amount,
                )
                bucket.recipes.add(title)
                buckets[key] = bucket
                continue

            exact_amount = parsed[0] * factor
            if unit in _VOLUME_TO_ML:
                measure_kind = "volume"
                base_amount = exact_amount * _VOLUME_TO_ML[unit]
                is_metric = unit in _METRIC_VOLUME_UNITS
                key = ("qty", name_key, "volume")
            elif unit in _WEIGHT_TO_G:
                measure_kind = "weight"
                base_amount = exact_amount * _WEIGHT_TO_G[unit]
                is_metric = unit in _METRIC_WEIGHT_UNITS
                key = ("qty", name_key, "weight")
            else:
                measure_kind = "count"
                base_amount = exact_amount
                is_metric = False
                key = ("qty", name_key, unit)
            bucket = buckets.get(key)
            if bucket is None:
                bucket = _Bucket(
                    kind="qty",
                    name=display_name,
                    name_key=name_key,
                    unit=unit,
                    total=Fraction(0, 1),
                    measure_kind=measure_kind,
                )
                buckets[key] = bucket
            bucket.total = (bucket.total or Fraction(0, 1)) + exact_amount
            bucket.base_total += base_amount
            bucket.units.add(unit)
            bucket.unit_totals[unit] = (
                bucket.unit_totals.get(unit, Fraction(0, 1)) + exact_amount
            )
            if measure_kind in ("volume", "weight") and not is_metric:
                bucket.all_metric = False
            bucket.recipes.add(title)

    lines: list[ShoppingLine] = []

    for bucket in buckets.values():
        titles = tuple(sorted(bucket.recipes))
        if bucket.kind == "empty":
            lines.append(
                ShoppingLine(name=bucket.name, amount="", unit="", recipes=titles)
            )
        elif bucket.kind == "text":
            lines.append(
                ShoppingLine(
                    name=bucket.name,
                    amount=bucket.amount,
                    unit=bucket.unit,
                    recipes=titles,
                )
            )
        elif bucket.measure_kind in ("volume", "weight"):
            if len(bucket.units) == 1:
                display_unit = next(iter(bucket.units))
                display_total = bucket.unit_totals.get(
                    display_unit,
                    bucket.total if bucket.total is not None else Fraction(0, 1),
                )
                amount_text, _approximate = format_quantity(
                    display_total, decimal=False
                )
                lines.append(
                    ShoppingLine(
                        name=bucket.name,
                        amount=amount_text,
                        unit=display_unit,
                        recipes=titles,
                        alternatives=(),
                    )
                )
            else:
                amount_text, display_unit = _mixed_amount_and_unit(
                    bucket.base_total, bucket.measure_kind, bucket.all_metric
                )
                lines.append(
                    ShoppingLine(
                        name=bucket.name,
                        amount=amount_text,
                        unit=display_unit,
                        recipes=titles,
                        alternatives=_make_alternatives(
                            bucket.base_total, bucket.measure_kind, display_unit
                        ),
                    )
                )
        else:
            total = bucket.total if bucket.total is not None else Fraction(0, 1)
            amount_text, _approximate = format_quantity(total, decimal=False)
            lines.append(
                ShoppingLine(
                    name=bucket.name,
                    amount=amount_text,
                    unit=bucket.unit,
                    recipes=titles,
                )
            )

    lines.sort(
        key=lambda line: (
            line.name.casefold(),
            line.unit.casefold(),
            line.amount.casefold(),
        )
    )
    return lines


def skip_key(name: object) -> str:
    """Return the comparison key for an ingredient name in a skip list."""
    return " ".join(str(name or "").split()).casefold()


def clean_skip(value: object) -> list[str]:
    """Return the distinct, non-empty ingredient names of a saved skip list."""
    if not isinstance(value, (list, tuple)):
        return []
    names: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            continue
        name = " ".join(item.split())
        key = skip_key(name)
        if key and key not in seen:
            seen.add(key)
            names.append(name)
    return names


def without_skipped(recipe: Recipe, skip: Iterable[str]) -> Recipe:
    """Return recipe without the ingredients named in skip (unchanged if empty)."""
    keys = {skip_key(name) for name in skip or ()}
    keys.discard("")
    if not keys:
        return recipe
    return replace(
        recipe,
        ingredients=[
            ingredient
            for ingredient in recipe.ingredients
            if skip_key(ingredient.name) not in keys
        ],
        ingredient_groups={},
    )
