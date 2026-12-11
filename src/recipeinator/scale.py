"""Arithmetic recipe scaling for quantities, amounts, servings, and recipes."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import re
from typing import NamedTuple

from recipeinator.model import Ingredient, Recipe

METRIC_UNITS: frozenset[str] = frozenset(
    {
        "g",
        "gram",
        "grams",
        "kg",
        "mg",
        "ml",
        "milliliter",
        "milliliters",
        "millilitre",
        "millilitres",
        "l",
        "liter",
        "liters",
        "litre",
        "litres",
        "cl",
        "dl",
    }
)

_VULGAR_TO_FRACTION: dict[str, Fraction] = {
    "½": Fraction(1, 2),
    "⅓": Fraction(1, 3),
    "⅔": Fraction(2, 3),
    "¼": Fraction(1, 4),
    "¾": Fraction(3, 4),
    "⅕": Fraction(1, 5),
    "⅖": Fraction(2, 5),
    "⅗": Fraction(3, 5),
    "⅘": Fraction(4, 5),
    "⅙": Fraction(1, 6),
    "⅚": Fraction(5, 6),
    "⅛": Fraction(1, 8),
    "⅜": Fraction(3, 8),
    "⅝": Fraction(5, 8),
    "⅞": Fraction(7, 8),
}

_FRACTION_TO_GLYPH: dict[Fraction, str] = {
    Fraction(1, 2): "½",
    Fraction(1, 3): "⅓",
    Fraction(2, 3): "⅔",
    Fraction(1, 4): "¼",
    Fraction(3, 4): "¾",
    Fraction(1, 8): "⅛",
    Fraction(3, 8): "⅜",
    Fraction(5, 8): "⅝",
    Fraction(7, 8): "⅞",
}

_FRAC_CANDIDATES: tuple[Fraction, ...] = (
    Fraction(0, 1),
    Fraction(1, 8),
    Fraction(1, 4),
    Fraction(3, 8),
    Fraction(1, 2),
    Fraction(5, 8),
    Fraction(3, 4),
    Fraction(7, 8),
    Fraction(1, 1),
    Fraction(1, 3),
    Fraction(2, 3),
)

_GLYPH_CHARS = "".join(_VULGAR_TO_FRACTION)

_DECIMAL_RE = re.compile(r"^[0-9]+\.[0-9]+$")
_INT_RE = re.compile(r"^[0-9]+$")
_GLYPH_RE = re.compile(rf"^(?:([0-9]+)\s*)?([{_GLYPH_CHARS}])$")
_MIXED_SPACE_RE = re.compile(r"^([0-9]+)\s+([0-9]+)[/\u2044]([0-9]+)$")
_MIXED_HYPHEN_RE = re.compile(r"^([0-9]+)-([0-9]+)[/\u2044]([0-9]+)$")
_FRAC_RE = re.compile(r"^([0-9]+)[/\u2044]([0-9]+)$")

_QTY_TOKEN = (
    rf"(?:"
    rf"[0-9]+\.[0-9]+"
    rf"|[0-9]+-[0-9]+[/\u2044][0-9]+"
    rf"|[0-9]+\s+[0-9]+[/\u2044][0-9]+"
    rf"|[0-9]+[/\u2044][0-9]+"
    rf"|(?:[0-9]+\s*)?[{_GLYPH_CHARS}]"
    rf"|[0-9]+"
    rf")"
)

_PAREN_SUFFIX_RE = re.compile(r"^(.*\S|)\s*+(\([^()]*\))$")
_RANGE_FULL_RE = re.compile(
    rf"^({_QTY_TOKEN})\s*(?:([-–—])\s*|([Tt][Oo])\s+)({_QTY_TOKEN})$"
)

_SERVINGS_PREFIX_RE = re.compile(
    r"^(\s*(?:(?:Serves|Makes|Yields?)(?:\s*:\s*|\s+))?)",
    re.IGNORECASE,
)
_SERVINGS_RANGE_RE = re.compile(
    rf"^((?P<low>{_QTY_TOKEN})\s*(?:(?P<dash>[-–—])\s*|(?P<to>[Tt][Oo])\s+)(?P<high>{_QTY_TOKEN}))(?=$|\s)(?P<tail>.*)$"
)
_SERVINGS_SINGLE_RE = re.compile(
    rf"^(?P<qty>{_QTY_TOKEN})(?=$|\s)(?P<tail>.*)$"
)

_FACTOR_MARKERS = ("x", "X", "×")


class ScaledAmount(NamedTuple):
    text: str | None
    status: str  # "scaled" | "unscalable" | "empty"
    approximate: bool


@dataclass(frozen=True)
class ScaleResult:
    recipe: Recipe
    factor: Fraction
    unscalable: tuple[int, ...]
    approximate: tuple[int, ...]
    servings_scaled: bool


def _parse_single_quantity(text: str) -> tuple[Fraction, bool] | None:
    """Parse one quantity string into (Fraction, is_decimal), or None."""
    s = text.strip()
    if not s:
        return None

    if _DECIMAL_RE.match(s):
        return Fraction(s), True

    if _INT_RE.match(s):
        return Fraction(int(s), 1), False

    m = _GLYPH_RE.match(s)
    if m:
        whole = int(m.group(1)) if m.group(1) else 0
        return Fraction(whole) + _VULGAR_TO_FRACTION[m.group(2)], False

    m = _MIXED_SPACE_RE.match(s)
    if m:
        whole = int(m.group(1))
        num = int(m.group(2))
        den = int(m.group(3))
        if den == 0:
            return None
        return Fraction(whole) + Fraction(num, den), False

    m = _MIXED_HYPHEN_RE.match(s)
    if m:
        whole = int(m.group(1))
        num = int(m.group(2))
        den = int(m.group(3))
        if whole >= 1 and 0 < num < den:
            return Fraction(whole) + Fraction(num, den), False
        return None

    m = _FRAC_RE.match(s)
    if m:
        num = int(m.group(1))
        den = int(m.group(2))
        if den == 0:
            return None
        return Fraction(num, den), False

    return None


def parse_factor(text: str) -> Fraction:
    """Parse a scaling factor such as '2', '×1.5', '1/2x', or '1 ½'."""
    s = text.strip()
    if not s:
        raise ValueError("Scale factor must not be empty.")

    starts_marker = s[0] in _FACTOR_MARKERS
    ends_marker = len(s) > 1 and s[-1] in _FACTOR_MARKERS
    if starts_marker and ends_marker:
        raise ValueError(f"Invalid scale factor: {text!r}")
    if starts_marker:
        s = s[1:].strip()
    elif ends_marker:
        s = s[:-1].strip()

    parsed = _parse_single_quantity(s)
    if parsed is None:
        raise ValueError(f"Invalid scale factor: {text!r}")

    value, _ = parsed
    if value <= 0 or value > 100:
        raise ValueError(
            f"Scale factor must be greater than 0 and at most 100 (got {text!r})."
        )
    return value


def format_quantity(value: Fraction, *, decimal: bool = False) -> tuple[str, bool]:
    """Format a non-negative Fraction as (text, approximate)."""
    if not isinstance(value, Fraction):
        value = Fraction(value)
    if value < 0:
        raise ValueError(f"Quantity must not be negative (got {value}).")
    if value == 0:
        return "0", False

    if decimal:
        if value >= 10:
            rounded_int = int(value + Fraction(1, 2))
            return str(rounded_int), Fraction(rounded_int) != value
        hundredths = int(value * 100 + Fraction(1, 2))
        if hundredths == 0:
            hundredths = 1
        rounded_val = Fraction(hundredths, 100)
        whole, frac = divmod(hundredths, 100)
        if frac == 0:
            text = str(whole)
        else:
            text = f"{whole}.{frac:02d}".rstrip("0")
        return text, rounded_val != value

    # Fraction mode
    if value.denominator == 1:
        return str(value.numerator), False

    if value < Fraction(1, 8):
        if value < Fraction(3, 32):
            return "1/16", value != Fraction(1, 16)
        return "⅛", value != Fraction(1, 8)

    whole = value.numerator // value.denominator
    rem = value - whole
    best = min(_FRAC_CANDIDATES, key=lambda c: (abs(rem - c), c.denominator))
    if best == 1:
        whole += 1
        best = Fraction(0)

    rounded_val = Fraction(whole) + best
    approx = rounded_val != value

    if best == 0:
        return str(whole), approx
    glyph = _FRACTION_TO_GLYPH[best]
    if whole == 0:
        return glyph, approx
    return f"{whole} {glyph}", approx


def factor_text(factor: Fraction) -> str:
    """Format a scale factor nicely: exact fraction when exact, else decimal."""
    if not isinstance(factor, Fraction):
        factor = Fraction(factor)
    text, approx = format_quantity(factor, decimal=False)
    if not approx:
        return text
    dec_text, _ = format_quantity(factor, decimal=True)
    return dec_text


def _parse_amount(
    text: str,
) -> tuple[Fraction, Fraction | None, str | None, bool, str | None] | None:
    """Parse an amount cell into (low, high_or_None, sep_kind, is_decimal, paren)."""
    s = text.strip()
    if not s:
        return None

    paren: str | None = None
    m_paren = _PAREN_SUFFIX_RE.match(s)
    if m_paren:
        core = m_paren.group(1).strip()
        paren = m_paren.group(2)
    else:
        core = s

    if not core:
        return None

    single = _parse_single_quantity(core)
    if single is not None:
        val, is_dec = single
        return val, None, None, is_dec, paren

    m_range = _RANGE_FULL_RE.match(core)
    if m_range:
        low_parsed = _parse_single_quantity(m_range.group(1))
        high_parsed = _parse_single_quantity(m_range.group(4))
        if low_parsed is None or high_parsed is None:
            return None
        low_val, low_dec = low_parsed
        high_val, high_dec = high_parsed
        if low_val > high_val:
            return None
        sep_kind = "to" if m_range.group(3) else "dash"
        return low_val, high_val, sep_kind, (low_dec or high_dec), paren

    return None


def scale_amount(
    amount: str | None, unit: str | None, factor: Fraction
) -> ScaledAmount:
    """Scale one ingredient amount cell by factor."""
    if not isinstance(factor, Fraction):
        factor = Fraction(factor)
    if factor <= 0:
        raise ValueError(f"Scale factor must be positive (got {factor}).")

    if amount is None or not amount.strip():
        return ScaledAmount(None, "empty", False)

    parsed = _parse_amount(amount)
    if parsed is None:
        return ScaledAmount(amount, "unscalable", False)

    if factor == 1:
        return ScaledAmount(amount, "scaled", False)

    low, high, sep_kind, is_dec, paren = parsed
    use_decimal = is_dec or (
        unit is not None and unit.strip().casefold() in METRIC_UNITS
    )

    low_text, low_approx = format_quantity(low * factor, decimal=use_decimal)
    if high is not None:
        high_text, high_approx = format_quantity(high * factor, decimal=use_decimal)
        sep = " to " if sep_kind == "to" else "–"
        body = f"{low_text}{sep}{high_text}"
        approx = low_approx or high_approx
    else:
        body = low_text
        approx = low_approx

    if paren is not None:
        body = f"{body} {paren}"

    return ScaledAmount(body, "scaled", approx)


def _parse_servings(
    text: str,
) -> tuple[str, Fraction, Fraction | None, str | None, bool, str] | None:
    """Parse a Servings string into (prefix, low, high_or_None, sep_kind, is_dec, tail)."""
    m_prefix = _SERVINGS_PREFIX_RE.match(text)
    prefix = m_prefix.group(1) if m_prefix else ""
    rest = text[len(prefix) :]
    if not rest:
        return None

    m_range = _SERVINGS_RANGE_RE.match(rest)
    if m_range:
        matched_span = m_range.group(1)
        # Disambiguate hyphen mixed number (e.g. "1-1/2 loaves") from a range.
        as_single = _parse_single_quantity(matched_span)
        if as_single is not None:
            val, is_dec = as_single
            return prefix, val, None, None, is_dec, m_range.group("tail")
        low_parsed = _parse_single_quantity(m_range.group("low"))
        high_parsed = _parse_single_quantity(m_range.group("high"))
        if low_parsed is None or high_parsed is None:
            return None
        low_val, low_dec = low_parsed
        high_val, high_dec = high_parsed
        if low_val > high_val:
            return None
        sep_kind = "to" if m_range.group("to") else "dash"
        return (
            prefix,
            low_val,
            high_val,
            sep_kind,
            (low_dec or high_dec),
            m_range.group("tail"),
        )

    m_single = _SERVINGS_SINGLE_RE.match(rest)
    if m_single:
        parsed = _parse_single_quantity(m_single.group("qty"))
        if parsed is None:
            return None
        val, is_dec = parsed
        return prefix, val, None, None, is_dec, m_single.group("tail")

    return None


def servings_number(text: str) -> Fraction | None:
    """Return the single numeric servings value, or None for ranges / non-numeric."""
    parsed = _parse_servings(text)
    if parsed is None:
        return None
    _, low, high, _, _, _ = parsed
    if high is not None:
        return None
    return low


def scale_servings(text: str, factor: Fraction) -> str | None:
    """Scale the leading quantity or range of a Servings string, or return None."""
    if not isinstance(factor, Fraction):
        factor = Fraction(factor)
    if factor <= 0:
        raise ValueError(f"Scale factor must be positive (got {factor}).")

    parsed = _parse_servings(text)
    if parsed is None:
        return None
    if factor == 1:
        return text

    prefix, low, high, sep_kind, is_dec, tail = parsed
    low_text, _ = format_quantity(low * factor, decimal=is_dec)
    if high is not None:
        high_text, _ = format_quantity(high * factor, decimal=is_dec)
        sep = " to " if sep_kind == "to" else "–"
        scaled = f"{low_text}{sep}{high_text}"
    else:
        scaled = low_text

    return f"{prefix}{scaled}{tail}"


def scale_recipe(recipe: Recipe, factor: Fraction) -> ScaleResult:
    """Return a deep-copied Recipe scaled arithmetically by factor."""
    if not isinstance(factor, Fraction):
        factor = Fraction(factor)
    if factor <= 0:
        raise ValueError(f"Scale factor must be positive (got {factor}).")

    scaled_ingredients: list[Ingredient] = []
    unscalable: list[int] = []
    approximate: list[int] = []

    for idx, ing in enumerate(recipe.ingredients):
        sa = scale_amount(ing.amount, ing.unit, factor)
        scaled_ingredients.append(
            Ingredient(
                amount=sa.text,
                unit=ing.unit,
                name=ing.name,
                preparation=ing.preparation,
            )
        )
        if sa.status == "unscalable":
            unscalable.append(idx)
        if sa.approximate:
            approximate.append(idx)

    new_info = dict(recipe.info)
    servings_scaled = False
    raw_servings = new_info.get("Servings")
    if raw_servings is not None and raw_servings.strip():
        scaled_srv = scale_servings(raw_servings, factor)
        if scaled_srv is not None:
            new_info["Servings"] = scaled_srv
            servings_scaled = True

    new_recipe = Recipe(
        title=recipe.title,
        recipe_id=recipe.recipe_id,
        info=new_info,
        ingredients=scaled_ingredients,
        instructions=list(recipe.instructions),
        story=recipe.story,
        picture=recipe.picture,
        extra_pictures=list(recipe.extra_pictures),
        notes=recipe.notes,
        source_note=recipe.source_note,
        ingredient_groups=dict(recipe.ingredient_groups),
        instruction_groups=dict(recipe.instruction_groups),
    )
    return ScaleResult(
        recipe=new_recipe,
        factor=factor,
        unscalable=tuple(unscalable),
        approximate=tuple(approximate),
        servings_scaled=servings_scaled,
    )
