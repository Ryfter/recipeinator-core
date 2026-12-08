"""Conservative USDA FSIS sous vide checks.

The requirements are read from the bundled FSIS lethality table.  This
module reports table requirements and problems; it never approves a recipe.
"""

from __future__ import annotations

from dataclasses import dataclass
import functools
from importlib.resources import files
import json
import math
import re
from typing import Any

from .model import Recipe

PROTEINS: dict[str, str] = {
    "meat": "Beef, pork, lamb or veal",
    "chicken": "Chicken",
    "turkey": "Turkey",
    "other-poultry": "Duck, goose or mixed poultry",
    "other": "Something else (fish, eggs, vegetables)",
}

TABLE_MIN_F: dict[str, int] = {
    "meat": 130,
    "chicken": 136,
    "turkey": 136,
    "other-poultry": 136,
}

COME_UP_LIMIT_HOURS = 6

CITATION = (
    "USDA FSIS Cooking Guideline for Meat and Poultry Products "
    "(Revised Appendix A), FSIS-GD-2021-14, Dec. 2021"
)

_TABLE_NAMES: dict[str, str] = {
    "meat": "Table 2",
    "chicken": "Table 3",
    "turkey": "Table 4",
    "other-poultry": "Tables 3 and 4",
}

_SKIP_INGREDIENT_WORDS: tuple[str, ...] = (
    "broth",
    "stock",
    "bouillon",
    "soup",
    "base",
    "fat",
    "drippings",
    "gravy",
)

_WORD_CATEGORIES: dict[str, str] = {
    "beef": "meat",
    "steak": "meat",
    "brisket": "meat",
    "sirloin": "meat",
    "chuck": "meat",
    "ribeye": "meat",
    "pork": "meat",
    "ham": "meat",
    "lamb": "meat",
    "veal": "meat",
    "chicken": "chicken",
    "turkey": "turkey",
    "duck": "other-poultry",
    "goose": "other-poultry",
}

_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)

_NOTES_LINE_RE = re.compile(
    r"^\s*sous vide:\s*(?P<t>\d+(?:\.\d+)?)\s*°?\s*(?P<u>[FC])\b"
    r"(?:\s+for\s+(?P<d>.+))?$",
    re.IGNORECASE,
)

_TEMPERATURE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*°?\s*([FC])\b",
    re.IGNORECASE,
)

_HOUR_UNIT = r"hours?|hrs?|h"
_MINUTE_UNIT = r"minutes?|mins?|m"
_DURATION_RE = re.compile(
    rf"(?P<r_lo>\d+(?:\.\d+)?)\s*(?:-|–|—|\bto\b)\s*"
    rf"(?P<r_hi>\d+(?:\.\d+)?)\s*"
    rf"(?P<r_unit>{_HOUR_UNIT}|{_MINUTE_UNIT})\b"
    rf"|(?P<h>\d+(?:\.\d+)?)\s*(?:{_HOUR_UNIT})\b\s*"
    rf"(?:(?:and|,)\s*)?"
    rf"(?P<m>\d+(?:\.\d+)?)\s*(?:{_MINUTE_UNIT})\b"
    rf"|(?P<v>\d+(?:\.\d+)?)\s*(?P<u>{_HOUR_UNIT}|{_MINUTE_UNIT})\b",
    re.IGNORECASE,
)


@functools.cache
def load_table() -> dict[str, Any]:
    """Load and cache the bundled FSIS lethality table."""
    resource = files("recipeinator").joinpath("data", "fsis_lethality.json")
    with resource.open("r", encoding="utf-8") as handle:
        loaded = json.load(handle)
    if isinstance(loaded, dict):
        return loaded
    return {}


@dataclass(frozen=True)
class DwellRequirement:
    protein: str
    temp_f: int
    seconds: float
    table: str
    column: str


@dataclass(frozen=True)
class BathPlan:
    temp_f: float
    minutes: float | None
    source: str


@dataclass(frozen=True)
class SousVideCheck:
    status: str
    protein: str | None
    plan: BathPlan | None
    requirement: DwellRequirement | None
    messages: tuple[str, ...]
    citation: str


def _validate_protein(protein: str) -> None:
    if protein not in PROTEINS:
        raise ValueError(f"Unknown protein: {protein}")


def _find_entry(protein: str) -> dict[str, Any] | None:
    table_name = _TABLE_NAMES[protein]
    data = load_table()
    direct = data.get(protein)
    if isinstance(direct, dict) and "rows" in direct:
        return direct

    stack: list[Any] = [data]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            if current.get("table") == table_name and "rows" in current:
                found = current
                if isinstance(found, dict):
                    return found
            stack.extend(current.values())
        elif isinstance(current, (list, tuple)):
            stack.extend(current)
    return None


def _rows_by_temp(entry: dict[str, Any]) -> dict[int, Any]:
    rows = entry.get("rows")
    result: dict[int, Any] = {}

    if isinstance(rows, dict):
        for key, value in rows.items():
            try:
                temp = int(float(str(key).strip()))
            except (TypeError, ValueError, OverflowError):
                continue
            result[temp] = value
        return result

    if isinstance(rows, (list, tuple)):
        for item in rows:
            temp_raw: Any = None
            value: Any = None
            if isinstance(item, dict):
                for key in ("temp", "temperature", "temp_f", "temperature_f"):
                    if key in item:
                        temp_raw = item[key]
                        break
                for key in ("values", "dwell_seconds", "seconds", "times"):
                    if key in item:
                        value = item[key]
                        break
                if value is None:
                    numeric = [
                        entry_value
                        for entry_key, entry_value in item.items()
                        if entry_key not in {"temp", "temperature", "temp_f", "temperature_f"}
                    ]
                    value = numeric
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                temp_raw = item[0]
                value = list(item[1:])
                if len(value) == 1 and isinstance(value[0], (list, tuple)):
                    value = value[0]
            if temp_raw is None:
                continue
            try:
                temp = int(float(str(temp_raw).strip()))
            except (TypeError, ValueError, OverflowError):
                continue
            result[temp] = value
    return result


def _column_labels(entry: dict[str, Any]) -> list[str]:
    columns = entry.get("columns")
    labels: list[str] = []
    if isinstance(columns, dict):
        return [str(key) for key in columns]
    if isinstance(columns, (list, tuple)):
        for column in columns:
            if isinstance(column, dict):
                label = (
                    column.get("label")
                    or column.get("name")
                    or column.get("title")
                    or ""
                )
                labels.append(str(label))
            else:
                labels.append(str(column))
    return labels


def _column_index(entry: dict[str, Any], protein: str) -> int:
    labels = _column_labels(entry)
    if not labels:
        return 1

    if protein == "meat":
        for index, label in enumerate(labels):
            normalised = label.casefold().replace(" ", "").replace("_", "")
            if normalised in {"7-log", "7log"}:
                return index
        for index, label in enumerate(labels):
            if "7-log" in label.casefold().replace("_", ""):
                return index
        return min(1, len(labels) - 1)

    for index, label in enumerate(labels):
        normalised = label.casefold().replace(" ", "").replace("_", "")
        if normalised.startswith("12"):
            return index
    for index, label in enumerate(labels):
        if "12" in label:
            return index
    return len(labels) - 1


def _normalised_label(value: Any) -> str:
    return re.sub(r"\s+", "", str(value).casefold()).replace("_", "")


def _seconds_value(value: Any, entry: dict[str, Any], protein: str) -> float:
    index = _column_index(entry, protein)

    if isinstance(value, dict):
        labels = _column_labels(entry)
        candidates: list[Any] = []
        if protein == "meat":
            candidates.extend(["7-log", "7 log", "7log", "7"])
        else:
            candidates.extend(["12% fat", "12%fat", "12 % fat", "12%", "12"])
        candidates.extend(labels[index:index + 1])

        by_normalised = {
            _normalised_label(key): item_value
            for key, item_value in value.items()
        }
        for candidate in candidates:
            normalised = _normalised_label(candidate)
            if normalised in by_normalised:
                return float(by_normalised[normalised])
        for key, item_value in value.items():
            normalised = _normalised_label(key)
            if protein == "meat" and (
                normalised in {"7-log", "7log"} or "7-log" in normalised
            ):
                return float(item_value)
            if protein != "meat" and normalised.startswith("12"):
                return float(item_value)

        numeric = [
            item_value
            for item_value in value.values()
            if isinstance(item_value, (int, float)) and not isinstance(item_value, bool)
        ]
        if numeric:
            bounded_index = max(0, min(index, len(numeric) - 1))
            return float(numeric[bounded_index])
        raise ValueError("FSIS table row has no dwell time")

    if isinstance(value, (list, tuple)):
        if not value:
            raise ValueError("FSIS table row has no dwell time")
        bounded_index = max(0, min(index, len(value) - 1))
        return float(value[bounded_index])

    return float(value)


def _required_single(protein: str, temp_f: float) -> DwellRequirement | None:
    entry = _find_entry(protein)
    if entry is None:
        raise ValueError(f"FSIS table unavailable for protein: {protein}")

    row = math.floor(round(temp_f, 2))
    if row < TABLE_MIN_F[protein]:
        return None

    rows = _rows_by_temp(entry)
    eligible = [temp for temp in rows if temp <= row]
    if not eligible:
        return None
    used_row = max(eligible)
    seconds = _seconds_value(rows[used_row], entry, protein)
    table_value = entry.get("table")
    table = table_value if isinstance(table_value, str) and table_value else _TABLE_NAMES[protein]
    column = "7-log" if protein == "meat" else "12% fat"
    return DwellRequirement(
        protein=protein,
        temp_f=int(used_row),
        seconds=float(seconds),
        table=table,
        column=column,
    )


def required_dwell(protein: str, temp_f: float) -> DwellRequirement | None:
    """Return the conservative FSIS dwell requirement, or None below the table.

    Meat uses the 7-log column.  Chicken and turkey use the 12% fat column,
    the longest poultry column in the table.  Other poultry uses the larger
    of the chicken and turkey requirements.
    """
    _validate_protein(protein)
    if protein == "other":
        return None
    if protein == "other-poultry":
        candidates = [
            required_dwell("chicken", temp_f),
            required_dwell("turkey", temp_f),
        ]
        if any(candidate is None for candidate in candidates):
            return None
        chosen = max(
            (candidate for candidate in candidates if candidate is not None),
            key=lambda candidate: candidate.seconds,
        )
        return DwellRequirement(
            protein=protein,
            temp_f=chosen.temp_f,
            seconds=chosen.seconds,
            table="Tables 3 and 4",
            column="12% fat",
        )
    return _required_single(protein, temp_f)


def format_dwell(seconds: float) -> str:
    """Format a dwell time in seconds for display."""
    if seconds == 0:
        return "no hold time (instant)"
    if seconds < 60:
        return f"{round(seconds, 1):g} seconds"
    minutes = round(seconds / 60, 1)
    if minutes == 1:
        return "1 minute"
    return f"{minutes:g} minutes"


def _ingredient_name(ingredient: Any) -> str:
    if isinstance(ingredient, dict):
        name = ingredient.get("name")
        return str(name) if name is not None else ""
    name = getattr(ingredient, "name", None)
    if name is None:
        name = str(ingredient)
    return str(name)


def guess_protein(recipe: Recipe) -> str | None:
    """Guess the main protein from ingredient names, conservatively.

    Stock, broth and similar supporting ingredients are ignored.  If the
    remaining ingredients point to more than one category, no guess is made.
    """
    ingredients = getattr(recipe, "ingredients", None) or []
    categories: set[str] = set()

    for ingredient in ingredients:
        folded = _ingredient_name(ingredient).casefold()
        if any(word in folded for word in _SKIP_INGREDIENT_WORDS):
            continue
        for token in _WORD_RE.findall(folded):
            category = _WORD_CATEGORIES.get(token)
            if category is not None:
                categories.add(category)

    if len(categories) == 1:
        return next(iter(categories))
    return None


def is_sous_vide(recipe: Recipe) -> bool:
    """Return whether the recipe is marked as a sous vide variant."""
    info = getattr(recipe, "info", None)
    if isinstance(info, dict) and info.get("Variant") == "Sous vide":
        return True
    title = getattr(recipe, "title", "") or ""
    return "sous vide" in str(title).casefold()


def prompt_guidance(thickness: str, protein: str | None) -> str:
    """Return the sous vide paragraph for a conversion prompt."""
    if protein is not None:
        _validate_protein(protein)

    parts = [
        f"The cut thickness is {thickness} inches.",
        (
            "Provide the water-bath temperature and time for that thickness, "
            "plus any finishing or searing step."
        ),
    ]

    if protein in TABLE_MIN_F:
        label = PROTEINS[protein].lower()
        parts.append(
            f"Use a water-bath temperature of at least {TABLE_MIN_F[protein]}°F, "
            f"the lowest temperature in the USDA FSIS table for {label}."
        )
    else:
        parts.append(
            "The USDA FSIS tables cover beef, pork, lamb, veal, chicken and "
            "turkey only."
        )

    parts.extend(
        [
            (
                "USDA FSIS dwell times begin only once the center of the food "
                "reaches the temperature, not when the bag goes in, so include "
                "the time it takes to heat through."
            ),
            (
                "Keep the total time the food spends between 50°F and 130°F "
                "to 6 hours or less."
            ),
            (
                "Remind the cook that pasteurization depends on thickness, "
                "temperature and time, and to check a thermometer in the "
                "thickest part."
            ),
            (
                'In the Notes section, after the changes list, add one line '
                'exactly like "Sous vide: 140°F for 2 hours" with your '
                "temperature and time."
            ),
        ]
    )
    return " ".join(parts)


def _to_fahrenheit(value: float, unit: str) -> float:
    if unit.upper() == "C":
        return value * 9 / 5 + 32
    return float(value)


def _is_plausible_fahrenheit(value: float) -> bool:
    return 32 <= value <= 212


def _first_duration_minutes(text: str) -> float | None:
    match = _DURATION_RE.search(text)
    if match is None:
        return None

    groups = match.groupdict()
    if groups.get("r_lo") is not None:
        amount = float(groups["r_lo"])
        unit = str(groups.get("r_unit") or "").casefold()
        return amount * 60 if unit.startswith("h") else amount
    if groups.get("h") is not None and groups.get("m") is not None:
        return float(groups["h"]) * 60 + float(groups["m"])
    amount = float(groups["v"])
    unit = str(groups.get("u") or "").casefold()
    return amount * 60 if unit.startswith("h") else amount


def _notes_lines(recipe: Recipe) -> list[str]:
    notes = getattr(recipe, "notes", None)
    if notes is None:
        return []
    if isinstance(notes, str):
        return notes.splitlines()
    if isinstance(notes, (list, tuple)):
        return [str(line) for line in notes]
    return [str(notes)]


def _instruction_steps(recipe: Recipe) -> list[str]:
    steps = getattr(recipe, "instructions", None) or []
    if isinstance(steps, str):
        return [steps]
    return [str(step) for step in steps]


def _temperatures_in(text: str) -> list[tuple[float, float]]:
    temperatures: list[tuple[float, float]] = []
    for match in _TEMPERATURE_RE.finditer(text):
        value = float(match.group(1))
        converted = _to_fahrenheit(value, match.group(2))
        if _is_plausible_fahrenheit(converted):
            temperatures.append((round(converted, 1), converted))
    return temperatures


def find_bath_plan(recipe: Recipe) -> BathPlan | None:
    """Find a water-bath temperature from Notes first, then instructions."""
    for line in _notes_lines(recipe):
        match = _NOTES_LINE_RE.match(line)
        if match is None:
            continue
        temp_f = _to_fahrenheit(float(match.group("t")), match.group("u"))
        if not _is_plausible_fahrenheit(temp_f):
            continue
        duration_text = match.group("d")
        minutes = (
            _first_duration_minutes(duration_text)
            if duration_text is not None
            else None
        )
        return BathPlan(temp_f=float(temp_f), minutes=minutes, source="notes-line")

    relevant: list[tuple[str, list[tuple[float, float]]]] = []
    distinct: dict[float, float] = {}
    for step in _instruction_steps(recipe):
        folded = step.casefold()
        if "sous vide" not in folded and "water bath" not in folded:
            continue
        temperatures = _temperatures_in(step)
        relevant.append((step, temperatures))
        for key, raw_value in temperatures:
            distinct.setdefault(key, raw_value)

    if len(distinct) != 1:
        return None

    key = next(iter(distinct))
    minutes: float | None = None
    for step, temperatures in relevant:
        if any(temp_key == key for temp_key, _raw in temperatures):
            minutes = _first_duration_minutes(step)
            break
    return BathPlan(temp_f=float(key), minutes=minutes, source="instructions")


def _format_temperature(value: float) -> str:
    return f"{value:g}"


def _additional_plan_messages(plan: BathPlan) -> list[str]:
    messages = [
        (
            "The dwell time starts only once the center (the thickest part) "
            "reaches the temperature, not when the bag goes in."
        ),
        (
            "Heating time depends on thickness and starting temperature, and "
            "the app does not estimate it."
        ),
        "Use a thermometer in the thickest part.",
        (
            "Keep the total time the food spends between 50°F and 130°F to "
            "6 hours or less (FSIS come-up-time limit)."
        ),
    ]
    if (
        plan.temp_f <= 130
        and plan.minutes is not None
        and plan.minutes > COME_UP_LIMIT_HOURS * 60
    ):
        messages.append(
            f"The bath is at {_format_temperature(plan.temp_f)}°F, so the "
            "center never rises above 130°F; a bath longer than 6 hours "
            "goes over that limit."
        )
    return messages


def check_recipe(recipe: Recipe, protein: str | None) -> SousVideCheck:
    """Check a recipe against the FSIS table without approving it.

    The result reports the table requirement and any problems found.  It
    does not confirm that a recipe meets the requirement.
    """
    if protein is not None:
        _validate_protein(protein)

    plan = find_bath_plan(recipe)

    if protein is None:
        return SousVideCheck(
            status="not-checked",
            protein=None,
            plan=plan,
            requirement=None,
            messages=("Choose the main protein to check this recipe.",),
            citation=CITATION,
        )

    if protein == "other":
        return SousVideCheck(
            status="not-checked",
            protein=protein,
            plan=plan,
            requirement=None,
            messages=(
                "The USDA FSIS tables cover beef, pork, lamb, veal, chicken "
                "and turkey only, so the app cannot check it.",
            ),
            citation=CITATION,
        )

    if plan is None:
        return SousVideCheck(
            status="not-checked",
            protein=protein,
            plan=None,
            requirement=None,
            messages=(
                "No water-bath temperature was found. Add a Notes line like "
                "`Sous vide: 140°F for 2 hours` to check it.",
            ),
            citation=CITATION,
        )

    requirement = required_dwell(protein, plan.temp_f)

    if requirement is None:
        below_message = (
            f"The bath temperature {_format_temperature(plan.temp_f)}°F is "
            f"below the lowest temperature in USDA FSIS {_TABLE_NAMES[protein]} "
            f"({TABLE_MIN_F[protein]}°F), so there is no USDA time for it "
            "and the app cannot check it."
        )
        return SousVideCheck(
            status="below-table",
            protein=protein,
            plan=plan,
            requirement=None,
            messages=tuple([below_message, *_additional_plan_messages(plan)]),
            citation=CITATION,
        )

    if plan.minutes is not None and plan.minutes * 60 < requirement.seconds:
        too_short_message = (
            f"The recipe gives {format_dwell(plan.minutes * 60)} for the bath, "
            f"which is shorter than the {format_dwell(requirement.seconds)} "
            f"the table needs at {requirement.temp_f}°F, even before the "
            "center has heated up."
        )
        return SousVideCheck(
            status="too-short",
            protein=protein,
            plan=plan,
            requirement=requirement,
            messages=tuple(
                [too_short_message, *_additional_plan_messages(plan)]
            ),
            citation=CITATION,
        )

    messages: list[str] = [
        (
            f"USDA FSIS {requirement.table} needs the center at "
            f"{requirement.temp_f}°F or above for "
            f"{format_dwell(requirement.seconds)}."
        ),
        "This shows the USDA requirement; it does not confirm this recipe meets it.",
    ]
    if plan.minutes is None:
        messages.append(
            "The recipe gives no time to compare with the USDA requirement."
        )
    messages.extend(_additional_plan_messages(plan))

    return SousVideCheck(
        status="dwell",
        protein=protein,
        plan=plan,
        requirement=requirement,
        messages=tuple(messages),
        citation=CITATION,
    )
