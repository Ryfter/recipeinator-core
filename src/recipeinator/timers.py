"""Pure helpers for finding cooking durations in recipe step text."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import re


@dataclass(frozen=True)
class Timer:
    label: str
    seconds: int
    start: int
    end: int


_MAX_SECONDS = 24 * 60 * 60

_GLYPH_VALUES: dict[str, Fraction] = {
    "½": Fraction(1, 2),
    "⅓": Fraction(1, 3),
    "⅔": Fraction(2, 3),
    "¼": Fraction(1, 4),
    "¾": Fraction(3, 4),
    "⅕": Fraction(1, 5),
    "⅖": Fraction(2, 5),
    "⅗": Fraction(3, 5),
    "⅙": Fraction(1, 6),
    "⅚": Fraction(5, 6),
    "⅛": Fraction(1, 8),
    "⅜": Fraction(3, 8),
    "⅝": Fraction(5, 8),
    "⅞": Fraction(7, 8),
}
_GLYPH_CHARS = "".join(_GLYPH_VALUES)

_MIXED_RE = re.compile(r"(\d+)\s+(\d+)[/⁄](\d+)")
_FRACTION_RE = re.compile(r"(\d+)[/⁄](\d+)")
_DECIMAL_RE = re.compile(r"\d+\.\d+|\.\d+")
_GLYPH_WHOLE_RE = re.compile(rf"(\d+)\s*([{_GLYPH_CHARS}])")
_GLYPH_RE = re.compile(rf"([{_GLYPH_CHARS}])")
_INT_RE = re.compile(r"\d+")

_UNIT_RE = re.compile(
    r"(hours?|hrs?|minutes?|mins?|seconds?|secs?|h|m|s)(?![A-Za-z])",
    re.IGNORECASE,
)
_TIME_UNIT_RE = (
    r"(hours?|hrs?|minutes?|mins?|seconds?|secs?)"
)
_HALF_RE = re.compile(
    rf"half(?:\s+an?)?\s+{_TIME_UNIT_RE}(?![A-Za-z])",
    re.IGNORECASE,
)
_ARTICLE_RE = re.compile(
    rf"an?\s+{_TIME_UNIT_RE}(?![A-Za-z])",
    re.IGNORECASE,
)
_RANGE_SEP_RE = re.compile(r"\s*(?:[-–—]|\bto\b)\s*", re.IGNORECASE)
_COMPOSITE_SEP_RE = re.compile(r"(?:\s*,\s*|\s+)(?:and\s+)?", re.IGNORECASE)
_TOKEN_START_RE = re.compile(
    rf"\bhalf\b|\ban?\b|\d+|\.\d+|[{_GLYPH_CHARS}]",
    re.IGNORECASE,
)


def _unit_info(unit: str) -> tuple[int, Fraction]:
    lowered = unit.lower()
    if lowered.startswith("h"):
        return 0, Fraction(3600)
    if lowered.startswith("m"):
        return 1, Fraction(60)
    return 2, Fraction(1)


def _parse_number_at(text: str, pos: int) -> tuple[Fraction, int] | None:
    match = _MIXED_RE.match(text, pos)
    if match:
        whole = int(match.group(1))
        numerator = int(match.group(2))
        denominator = int(match.group(3))
        if denominator == 0:
            return None
        return Fraction(whole) + Fraction(numerator, denominator), match.end()

    match = _FRACTION_RE.match(text, pos)
    if match:
        numerator = int(match.group(1))
        denominator = int(match.group(2))
        if denominator == 0:
            return None
        return Fraction(numerator, denominator), match.end()

    match = _DECIMAL_RE.match(text, pos)
    if match:
        token = match.group(0)
        if token.startswith("."):
            digits = token[1:]
            return Fraction(int(digits), 10 ** len(digits)), match.end()
        return Fraction(token), match.end()

    match = _GLYPH_WHOLE_RE.match(text, pos)
    if match:
        whole = int(match.group(1))
        return Fraction(whole) + _GLYPH_VALUES[match.group(2)], match.end()

    match = _GLYPH_RE.match(text, pos)
    if match:
        return _GLYPH_VALUES[match.group(1)], match.end()

    match = _INT_RE.match(text, pos)
    if match:
        return Fraction(int(match.group(0))), match.end()

    return None


def _parse_unit_at(text: str, pos: int) -> tuple[int, Fraction, int] | None:
    index = pos
    while index < len(text) and text[index].isspace():
        index += 1
    match = _UNIT_RE.match(text, index)
    if match is None:
        return None
    category, factor = _unit_info(match.group(1))
    return category, factor, match.end()


def _extend_composite(
    text: str,
    end: int,
    seconds: Fraction,
    last_category: int,
) -> tuple[Fraction, int]:
    while True:
        separator = _COMPOSITE_SEP_RE.match(text, end)
        if separator is None:
            break
        parsed_number = _parse_number_at(text, separator.end())
        if parsed_number is None:
            break
        value, number_end = parsed_number
        parsed_unit = _parse_unit_at(text, number_end)
        if parsed_unit is None:
            break
        category, factor, unit_end = parsed_unit
        if category <= last_category:
            break
        seconds += value * factor
        end = unit_end
        last_category = category
    return seconds, end


def _parse_duration_at(
    text: str, start: int
) -> tuple[Fraction, int] | None:
    match = _HALF_RE.match(text, start)
    if match:
        category, factor = _unit_info(match.group(1))
        seconds = Fraction(1, 2) * factor
        return _extend_composite(text, match.end(), seconds, category)

    match = _ARTICLE_RE.match(text, start)
    if match:
        category, factor = _unit_info(match.group(1))
        seconds = factor
        return _extend_composite(text, match.end(), seconds, category)

    parsed_number = _parse_number_at(text, start)
    if parsed_number is None:
        return None
    value, number_end = parsed_number

    separator = _RANGE_SEP_RE.match(text, number_end)
    if separator is not None:
        parsed_second = _parse_number_at(text, separator.end())
        if parsed_second is not None:
            second_value, second_end = parsed_second
            parsed_unit = _parse_unit_at(text, second_end)
            if parsed_unit is not None:
                _category, factor, unit_end = parsed_unit
                return max(value, second_value) * factor, unit_end

    parsed_unit = _parse_unit_at(text, number_end)
    if parsed_unit is None:
        return None
    category, factor, unit_end = parsed_unit
    seconds = value * factor
    return _extend_composite(text, unit_end, seconds, category)


def find_timers(step: str) -> list[Timer]:
    """Find cooking durations in ``step`` without ever raising."""
    if not isinstance(step, str) or not step:
        return []

    timers: list[Timer] = []
    pos = 0
    try:
        while pos < len(step):
            token = _TOKEN_START_RE.search(step, pos)
            if token is None:
                break
            start = token.start()
            parsed = _parse_duration_at(step, start)
            if parsed is None:
                pos = max(token.end(), start + 1)
                continue

            seconds_fraction, end = parsed
            if end <= start:
                pos = start + 1
                continue
            pos = end

            if seconds_fraction <= 0 or seconds_fraction > _MAX_SECONDS:
                continue
            if seconds_fraction.denominator == 1:
                seconds = int(seconds_fraction)
            else:
                seconds = int(seconds_fraction + Fraction(1, 2))
            if seconds <= 0 or seconds > _MAX_SECONDS:
                continue

            timers.append(
                Timer(
                    label=step[start:end],
                    seconds=seconds,
                    start=start,
                    end=end,
                )
            )
    except Exception:
        return timers
    return timers
