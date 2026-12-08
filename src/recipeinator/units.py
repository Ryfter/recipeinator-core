"""Display-only conversion between metric and US recipe units."""

from __future__ import annotations

from fractions import Fraction
import re

from recipeinator.model import Ingredient
from recipeinator.scale import _parse_amount

__all__ = ["convert_ingredient"]

_US_VOLUME_TO_ML: dict[str, int] = {
    "tsp": 5,
    "teaspoon": 5,
    "teaspoons": 5,
    "tbsp": 15,
    "tbs": 15,
    "tablespoon": 15,
    "tablespoons": 15,
    "cup": 240,
    "cups": 240,
    "fl oz": 30,
    "floz": 30,
    "fluid ounce": 30,
    "fluid ounces": 30,
    "pint": 480,
    "pints": 480,
    "pt": 480,
    "quart": 960,
    "quarts": 960,
    "qt": 960,
    "gallon": 3840,
    "gallons": 3840,
    "gal": 3840,
}

_US_WEIGHT_TO_G: dict[str, int] = {
    "oz": 28,
    "ounce": 28,
    "ounces": 28,
    "lb": 454,
    "lbs": 454,
    "pound": 454,
    "pounds": 454,
}

_METRIC_VOLUME_TO_ML: dict[str, int] = {
    "ml": 1,
    "milliliter": 1,
    "milliliters": 1,
    "millilitre": 1,
    "millilitres": 1,
    "l": 1000,
    "liter": 1000,
    "liters": 1000,
    "litre": 1000,
    "litres": 1000,
}

_METRIC_WEIGHT_TO_G: dict[str, int] = {
    "g": 1,
    "gram": 1,
    "grams": 1,
    "gramme": 1,
    "grammes": 1,
    "kg": 1000,
    "kilogram": 1000,
    "kilograms": 1000,
}

_FRACTION_GLYPHS: dict[Fraction, str] = {
    Fraction(1, 4): "¼",
    Fraction(1, 3): "⅓",
    Fraction(1, 2): "½",
    Fraction(2, 3): "⅔",
    Fraction(3, 4): "¾",
}

_MIXED_CANDIDATES: tuple[Fraction, ...] = (
    Fraction(0, 1),
    Fraction(1, 4),
    Fraction(1, 3),
    Fraction(1, 2),
    Fraction(2, 3),
    Fraction(3, 4),
    Fraction(1, 1),
)


def _normalize_unit(unit: str | None) -> str:
    if unit is None:
        return ""
    cleaned = unit.strip().casefold().replace(".", "").replace("-", " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def _round_metric(value: Fraction) -> int:
    step = 5 if value < 100 else 10
    rounded = int(value / step + Fraction(1, 2)) * step
    if rounded == 0 and value > 0:
        rounded = 5
    return rounded


def _format_decimal(value: Fraction, places: int) -> str:
    scale = 10**places
    rounded = int(value * scale + Fraction(1, 2))
    if rounded == 0 and value > 0:
        rounded = 1
    whole, remainder = divmod(rounded, scale)
    if remainder == 0:
        return str(whole)
    fraction_text = f"{remainder:0{places}d}".rstrip("0")
    return f"{whole}.{fraction_text}"


def _format_mixed_fraction(value: Fraction) -> str:
    whole = value.numerator // value.denominator
    remainder = value - whole
    best = min(
        _MIXED_CANDIDATES,
        key=lambda candidate: (abs(remainder - candidate), candidate.denominator),
    )
    if best == 1:
        whole += 1
        best = Fraction(0, 1)
    if whole == 0 and best == 0 and value > 0:
        best = Fraction(1, 4)
    if best == 0:
        return str(whole)
    glyph = _FRACTION_GLYPHS[best]
    if whole == 0:
        return glyph
    return f"{whole} {glyph}"


def _target_unit(max_base: Fraction, system: str, kind: str) -> str:
    if system == "metric":
        if kind == "volume":
            large, small = "l", "ml"
        else:
            large, small = "kg", "g"
        if max_base >= 1000 or _round_metric(max_base) >= 1000:
            return large
        return small
    if kind == "volume":
        if max_base < 15:
            return "tsp"
        if max_base < 60:
            return "tbsp"
        return "cup"
    if max_base < 454:
        return "oz"
    return "lb"


def _format_converted(
    base: Fraction, system: str, kind: str, target_unit: str
) -> str:
    if system == "metric":
        if target_unit in ("ml", "g"):
            return str(_round_metric(base))
        return _format_decimal(base / 1000, 2)
    if kind == "volume":
        volume_divisors = {"tsp": Fraction(5), "tbsp": Fraction(15), "cup": Fraction(240)}
        return _format_mixed_fraction(base / volume_divisors[target_unit])
    weight_divisors = {"oz": Fraction(28), "lb": Fraction(454)}
    return _format_decimal(base / weight_divisors[target_unit], 1)


def convert_ingredient(ingredient: Ingredient, system: str) -> Ingredient:
    """Return a display copy of ingredient converted to system ("metric" or "us")."""
    if system not in ("metric", "us"):
        raise ValueError(f"Unknown unit system: {system!r}")

    amount = ingredient.amount
    if amount is None or not amount.strip():
        return ingredient

    normalized_unit = _normalize_unit(ingredient.unit)
    if not normalized_unit:
        return ingredient

    factor: int | None = None
    kind = ""
    if system == "metric":
        if (
            normalized_unit in _METRIC_VOLUME_TO_ML
            or normalized_unit in _METRIC_WEIGHT_TO_G
        ):
            return ingredient
        if normalized_unit in _US_VOLUME_TO_ML:
            factor = _US_VOLUME_TO_ML[normalized_unit]
            kind = "volume"
        elif normalized_unit in _US_WEIGHT_TO_G:
            factor = _US_WEIGHT_TO_G[normalized_unit]
            kind = "weight"
    else:
        if (
            normalized_unit in _US_VOLUME_TO_ML
            or normalized_unit in _US_WEIGHT_TO_G
        ):
            return ingredient
        if normalized_unit in _METRIC_VOLUME_TO_ML:
            factor = _METRIC_VOLUME_TO_ML[normalized_unit]
            kind = "volume"
        elif normalized_unit in _METRIC_WEIGHT_TO_G:
            factor = _METRIC_WEIGHT_TO_G[normalized_unit]
            kind = "weight"

    if factor is None:
        return ingredient

    parsed = _parse_amount(amount)
    if parsed is None:
        return ingredient
    low, high, _separator, _is_decimal, paren_suffix = parsed
    if paren_suffix is not None:
        return ingredient

    values = [low] if high is None else [low, high]
    base_values = [value * factor for value in values]
    target_unit = _target_unit(max(base_values), system, kind)
    converted_amount = "-".join(
        _format_converted(base_value, system, kind, target_unit)
        for base_value in base_values
    )
    return Ingredient(
        amount=converted_amount,
        unit=target_unit,
        name=ingredient.name,
        preparation=ingredient.preparation,
    )
