"""Canonical measurement normalization and library cleanup.

Single source of truth for canonical amounts, units, and ingredient-name bullet
stripping across every import/parse path and the Settings > Tidy measurements tool.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import sqlite3
from typing import Any

from recipeinator.format import _format_cell, parse_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import StoreError

# Unicode vulgar fractions -> ASCII "a/b"
_VULGAR_TO_ASCII: dict[str, str] = {
    "¼": "1/4",
    "½": "1/2",
    "¾": "3/4",
    "⅓": "1/3",
    "⅔": "2/3",
    "⅛": "1/8",
    "⅜": "3/8",
    "⅝": "5/8",
    "⅞": "7/8",
    "⅕": "1/5",
    "⅖": "2/5",
    "⅗": "3/5",
    "⅘": "4/5",
    "⅙": "1/6",
    "⅚": "5/6",
}
_VULGAR_CHARS = "".join(_VULGAR_TO_ASCII)

# Decimal fractional parts that equal a common fraction.
_DECIMAL_FRAC_MAP: dict[str, str] = {
    "5": "1/2",
    "25": "1/4",
    "75": "3/4",
    "125": "1/8",
    "375": "3/8",
    "625": "5/8",
    "875": "7/8",
    "33": "1/3",
    "333": "1/3",
    "67": "2/3",
    "667": "2/3",
}

_PAREN_SUFFIX_RE = re.compile(r"^(.*?)\s*(\([^()]*\))$")
_INT_RE = re.compile(r"^[0-9]+$")
_DECIMAL_RE = re.compile(r"^([0-9]*)\.([0-9]+)$")
_FRAC_RE = re.compile(r"^([0-9]+)[/\u2044]([0-9]+)$")
_MIXED_SPACE_RE = re.compile(r"^([0-9]+)\s+([0-9]+)[/\u2044]([0-9]+)$")
_MIXED_HYPHEN_RE = re.compile(r"^([0-9]+)-([0-9]+)[/\u2044]([0-9]+)$")
_GLYPH_RE = re.compile(rf"^(?:([0-9]+)\s*)?([{_VULGAR_CHARS}])$")

_SINGLE_QTY_PAT = (
    rf"(?:"
    rf"[0-9]+\s+[0-9]+[/\u2044][0-9]+"
    rf"|[0-9]+-[0-9]+[/\u2044][0-9]+"
    rf"|[0-9]+\s*[{_VULGAR_CHARS}]"
    rf"|[0-9]+[/\u2044][0-9]+"
    rf"|[{_VULGAR_CHARS}]"
    rf"|[0-9]*\.[0-9]+"
    rf"|[0-9]+"
    rf")"
)
_RANGE_RE = re.compile(
    rf"^(?P<low>{_SINGLE_QTY_PAT})\s*(?:[-–—]\s*|[Tt][Oo]\s+)(?P<high>{_SINGLE_QTY_PAT})$"
)
_EMBEDDED_GLYPH_RE = re.compile(rf"(?:([0-9]+)\s*)?([{_VULGAR_CHARS}])")

# Leading bullets to strip from ingredient names.
_LEADING_BULLET_RE = re.compile(r"^(?:[-*–—•·▪◦]\s+|[•·▪◦]\s*)")

# Ambiguous single-letter teaspoon/tablespoon spellings.
AMBIGUOUS_T_UNITS: frozenset[str] = frozenset({"t", "t.", "T", "T."})

# Canonical unit spellings (all singular, lowercase).
CANONICAL_UNITS: tuple[str, ...] = (
    "cup",
    "tbsp",
    "tsp",
    "fl oz",
    "lb",
    "oz",
    "qt",
    "pt",
    "gal",
    "g",
    "kg",
    "ml",
    "l",
    "can",
    "package",
    "clove",
    "slice",
    "stick",
    "stalk",
    "bunch",
    "dash",
    "pinch",
    "jar",
    "sprig",
    "head",
    "piece",
    "bottle",
    "box",
    "bag",
    "envelope",
    "handful",
)

# Case-insensitive unit aliases (after stripping trailing periods and normalizing spaces).
UNIT_ALIASES: dict[str, str] = {
    # Volume (US)
    "tsp": "tsp",
    "tsps": "tsp",
    "tspn": "tsp",
    "teaspoon": "tsp",
    "teaspoons": "tsp",
    "tbsp": "tbsp",
    "tbsps": "tbsp",
    "tbs": "tbsp",
    "tbl": "tbsp",
    "tblsp": "tbsp",
    "tblsps": "tbsp",
    "tablespoon": "tbsp",
    "tablespoons": "tbsp",
    "c": "cup",
    "cup": "cup",
    "cups": "cup",
    "fl oz": "fl oz",
    "fl. oz": "fl oz",
    "fl.oz": "fl oz",
    "floz": "fl oz",
    "fluid ounce": "fl oz",
    "fluid ounces": "fl oz",
    "pt": "pt",
    "pts": "pt",
    "pint": "pt",
    "pints": "pt",
    "qt": "qt",
    "qts": "qt",
    "quart": "qt",
    "quarts": "qt",
    "gal": "gal",
    "gals": "gal",
    "gallon": "gal",
    "gallons": "gal",
    # Weight (US)
    "oz": "oz",
    "ozs": "oz",
    "ounce": "oz",
    "ounces": "oz",
    "lb": "lb",
    "lbs": "lb",
    "pound": "lb",
    "pounds": "lb",
    # Metric
    "g": "g",
    "gr": "g",
    "gs": "g",
    "gram": "g",
    "grams": "g",
    "gramme": "g",
    "grammes": "g",
    "kg": "kg",
    "kgs": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "kilogramme": "kg",
    "kilogrammes": "kg",
    "ml": "ml",
    "mls": "ml",
    "milliliter": "ml",
    "milliliters": "ml",
    "millilitre": "ml",
    "millilitres": "ml",
    "l": "l",
    "liter": "l",
    "liters": "l",
    "litre": "l",
    "litres": "l",
    # Count / container units (singular canonical)
    "can": "can",
    "cans": "can",
    "package": "package",
    "packages": "package",
    "pkg": "package",
    "pkgs": "package",
    "pkt": "package",
    "pkts": "package",
    "packet": "package",
    "packets": "package",
    "clove": "clove",
    "cloves": "clove",
    "slice": "slice",
    "slices": "slice",
    "stick": "stick",
    "sticks": "stick",
    "stalk": "stalk",
    "stalks": "stalk",
    "bunch": "bunch",
    "bunches": "bunch",
    "dash": "dash",
    "dashes": "dash",
    "pinch": "pinch",
    "pinches": "pinch",
    "jar": "jar",
    "jars": "jar",
    "sprig": "sprig",
    "sprigs": "sprig",
    "head": "head",
    "heads": "head",
    "piece": "piece",
    "pieces": "piece",
    "bottle": "bottle",
    "bottles": "bottle",
    "box": "box",
    "boxes": "box",
    "bag": "bag",
    "bags": "bag",
    "envelope": "envelope",
    "envelopes": "envelope",
    "handful": "handful",
    "handfuls": "handful",
}


def _collapse_ws(text: str) -> str:
    return " ".join(text.replace("\xa0", " ").split())


def case_preserved(source_text: str | None) -> bool:
    """Return True when source_text preserves letter case (not ALL CAPS and not None)."""
    if not source_text:
        return False
    has_alpha = any(ch.isalpha() for ch in source_text)
    if has_alpha and source_text == source_text.upper():
        return False
    return True


def is_ambiguous_t_unit(unit: str | None) -> bool:
    """Return True when unit is an ambiguous single-letter 't'/'t.'/'T'/'T.'."""
    if unit is None:
        return False
    return unit.strip() in AMBIGUOUS_T_UNITS


def _normalize_single_quantity(text: str) -> str | None:
    """Normalize one quantity token to canonical ASCII form, or None if not a quantity."""
    s = _collapse_ws(text)
    if not s:
        return None

    if _INT_RE.match(s):
        return s

    m = _GLYPH_RE.match(s)
    if m:
        whole, glyph = m.group(1), m.group(2)
        frac = _VULGAR_TO_ASCII[glyph]
        return f"{whole} {frac}" if whole else frac

    m = _MIXED_SPACE_RE.match(s)
    if m:
        whole, num, den = m.group(1), m.group(2), m.group(3)
        if int(den) != 0:
            return f"{whole} {num}/{den}"
        return None

    m = _MIXED_HYPHEN_RE.match(s)
    if m:
        whole_i, num_i, den_i = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if whole_i >= 1 and 0 < num_i < den_i:
            return f"{whole_i} {num_i}/{den_i}"
        return None

    m = _FRAC_RE.match(s)
    if m:
        num, den = m.group(1), m.group(2)
        if int(den) != 0:
            return f"{num}/{den}"
        return None

    m = _DECIMAL_RE.match(s)
    if m:
        whole_str, frac_str = m.group(1), m.group(2)
        whole_i = int(whole_str) if whole_str else 0
        key = frac_str.rstrip("0")
        mapped = _DECIMAL_FRAC_MAP.get(frac_str) or _DECIMAL_FRAC_MAP.get(key)
        if mapped is not None:
            return f"{whole_i} {mapped}" if whole_i else mapped
        return s

    return None


def _replace_embedded_glyphs(text: str) -> str:
    def _sub(match: re.Match[str]) -> str:
        whole, glyph = match.group(1), match.group(2)
        frac = _VULGAR_TO_ASCII[glyph]
        return f"{whole} {frac}" if whole else frac

    out = _EMBEDDED_GLYPH_RE.sub(_sub, text)
    return out.replace("\u2044", "/")


def normalize_amount(amount: str | None) -> str | None:
    """Normalize an ingredient amount to canonical ASCII form."""
    if amount is None:
        return None
    s = _collapse_ws(amount)
    if not s:
        return None

    suffix = ""
    pm = _PAREN_SUFFIX_RE.match(s)
    if pm and pm.group(1).strip():
        lead = pm.group(1).strip()
        suffix = f" {_replace_embedded_glyphs(pm.group(2).strip())}"
    else:
        lead = s

    # Try single quantity first (so '1-1/2' is a mixed number, not a range).
    single = _normalize_single_quantity(lead)
    if single is not None:
        return f"{single}{suffix}"

    # Try range 'a - b', 'a–b', 'a—b', 'a to b'.
    rm = _RANGE_RE.match(lead)
    if rm:
        low = _normalize_single_quantity(rm.group("low"))
        high = _normalize_single_quantity(rm.group("high"))
        if low is not None and high is not None:
            return f"{low}-{high}{suffix}"

    # Fallback: replace any unicode vulgar fractions or fraction slashes in free text.
    return f"{_replace_embedded_glyphs(lead)}{suffix}"


def normalize_unit(
    unit: str | None,
    *,
    allow_case_t: bool = False,
    source_text: str | None = None,
) -> str | None:
    """Normalize an ingredient unit to its single canonical spelling.

    Ambiguous 't'/'t.'/'T'/'T.' are never guessed when allow_case_t is False
    (library cleanup) or when source_text does not preserve case (e.g. ALL CAPS).
    """
    if unit is None:
        return None
    cleaned = _collapse_ws(unit)
    if not cleaned:
        return None

    if is_ambiguous_t_unit(cleaned):
        if allow_case_t and case_preserved(source_text):
            return "tsp" if cleaned[0] == "t" else "tbsp"
        return cleaned

    key = cleaned.rstrip(".").strip().casefold()
    key = re.sub(r"\s+", " ", key)
    canonical = UNIT_ALIASES.get(key)
    if canonical is not None:
        return canonical
    # Also handle internal period variants like "fl. oz." -> "fl oz"
    no_dots = re.sub(r"\s+", " ", key.replace(".", " ")).strip()
    canonical = UNIT_ALIASES.get(no_dots)
    if canonical is not None:
        return canonical
    return cleaned


def strip_leading_bullet(name: str) -> str:
    """Strip a leading bullet ('- ', '* ', '• ', '– ', etc.) from an ingredient name."""
    s = _collapse_ws(name)
    stripped = _LEADING_BULLET_RE.sub("", s, count=1).strip()
    return stripped if stripped else s


def normalize_ingredient(
    ingredient: Ingredient,
    *,
    allow_case_t: bool = False,
    source_text: str | None = None,
) -> Ingredient:
    """Return a canonical copy of an Ingredient."""
    amount = normalize_amount(ingredient.amount)
    unit = normalize_unit(
        ingredient.unit, allow_case_t=allow_case_t, source_text=source_text
    )
    name = strip_leading_bullet(ingredient.name)
    prep = _collapse_ws(ingredient.preparation) if ingredient.preparation else None
    return Ingredient(
        amount=amount,
        unit=unit,
        name=name,
        preparation=prep or None,
    )


# ---------------------------------------------------------------------------
# Library cleanup: preview, in-place ingredient-table edit, backup, and apply
# ---------------------------------------------------------------------------

GROUP_KEYS: tuple[str, ...] = ("bullets", "fractions", "units", "ambiguous")
GROUP_LABELS: dict[str, str] = {
    "bullets": "Bullets removed",
    "fractions": "Fractions to ASCII",
    "units": "Units standardised",
    "ambiguous": "Needs your choice",
}

TIDY_BACKUPS_KEPT = 3
_now: Callable[[], datetime] = datetime.now


def markdown_digest(markdown: str) -> str:
    """Stable digest of a recipe's stored Markdown for stale-preview detection."""
    return hashlib.sha256(markdown.encode("utf-8")).hexdigest()[:24]


@dataclass(frozen=True)
class Change:
    recipe_id: str
    recipe_title: str
    ingredient_index: int
    kind: str  # "bullets" | "fractions" | "units" | "ambiguous"
    field: str  # "name" | "amount" | "unit"
    old: str
    new: str | None
    context: str  # short display summary of the ingredient row


@dataclass(frozen=True)
class RecipePlan:
    recipe_id: str
    title: str
    digest: str
    changes: tuple[Change, ...]


@dataclass(frozen=True)
class CleanupPlan:
    recipes: tuple[RecipePlan, ...]
    groups: dict[str, tuple[RecipePlan, ...]]
    recipe_count: int
    change_count: int


@dataclass(frozen=True)
class ApplyResult:
    updated: tuple[tuple[str, str, int], ...]  # (recipe_id, title, changes_applied)
    skipped: tuple[tuple[str, str], ...]  # (recipe_id, title) stale or missing
    failed: tuple[tuple[str, str, str], ...]  # (recipe_id, title, reason)
    backup_path: Path | None


def _row_context(ing: Ingredient) -> str:
    parts = [p for p in (ing.amount, ing.unit, ing.name) if p]
    return " ".join(parts)


def plan_recipe_changes(recipe: Recipe, markdown: str) -> RecipePlan | None:
    """Inspect one recipe and return its planned measurement changes, or None if tidy."""
    changes: list[Change] = []
    for idx, ing in enumerate(recipe.ingredients):
        ctx = _row_context(ing)

        new_name = strip_leading_bullet(ing.name)
        if new_name != ing.name:
            changes.append(
                Change(
                    recipe_id=recipe.recipe_id,
                    recipe_title=recipe.title,
                    ingredient_index=idx,
                    kind="bullets",
                    field="name",
                    old=ing.name,
                    new=new_name,
                    context=ctx,
                )
            )

        if ing.amount is not None:
            new_amount = normalize_amount(ing.amount)
            if new_amount is not None and new_amount != ing.amount:
                changes.append(
                    Change(
                        recipe_id=recipe.recipe_id,
                        recipe_title=recipe.title,
                        ingredient_index=idx,
                        kind="fractions",
                        field="amount",
                        old=ing.amount,
                        new=new_amount,
                        context=ctx,
                    )
                )

        if ing.unit is not None:
            if is_ambiguous_t_unit(ing.unit):
                changes.append(
                    Change(
                        recipe_id=recipe.recipe_id,
                        recipe_title=recipe.title,
                        ingredient_index=idx,
                        kind="ambiguous",
                        field="unit",
                        old=ing.unit,
                        new=None,
                        context=ctx,
                    )
                )
            else:
                new_unit = normalize_unit(ing.unit, allow_case_t=False)
                if new_unit is not None and new_unit != ing.unit:
                    changes.append(
                        Change(
                            recipe_id=recipe.recipe_id,
                            recipe_title=recipe.title,
                            ingredient_index=idx,
                            kind="units",
                            field="unit",
                            old=ing.unit,
                            new=new_unit,
                            context=ctx,
                        )
                    )

    if not changes:
        return None
    return RecipePlan(
        recipe_id=recipe.recipe_id,
        title=recipe.title,
        digest=markdown_digest(markdown),
        changes=tuple(changes),
    )


def plan_library(store: Any) -> CleanupPlan:
    """Preview-only scan of every recipe in store; writes nothing."""
    recipe_plans: list[RecipePlan] = []
    for row in store.list_recipes():
        try:
            md = store.get_markdown(row.recipe_id)
            recipe = parse_markdown(md)
        except (KeyError, ValueError):
            continue
        plan = plan_recipe_changes(recipe, md)
        if plan is not None:
            recipe_plans.append(plan)

    groups: dict[str, tuple[RecipePlan, ...]] = {}
    for key in GROUP_KEYS:
        grouped_recipes: list[RecipePlan] = []
        for rp in recipe_plans:
            matching = tuple(c for c in rp.changes if c.kind == key)
            if matching:
                grouped_recipes.append(
                    RecipePlan(
                        recipe_id=rp.recipe_id,
                        title=rp.title,
                        digest=rp.digest,
                        changes=matching,
                    )
                )
        groups[key] = tuple(grouped_recipes)

    return CleanupPlan(
        recipes=tuple(recipe_plans),
        groups=groups,
        recipe_count=len(recipe_plans),
        change_count=sum(len(rp.changes) for rp in recipe_plans),
    )


_ING_HEADER_LINE = "| Amount | Unit | Ingredient | Preparation |"
_SEP_ROW_RE = re.compile(r"^\|\s*:?-+:?\s*\|\s*:?-+:?\s*\|\s*:?-+:?\s*\|\s*:?-+:?\s*\|$")


def replace_ingredient_cells_in_markdown(
    markdown: str,
    original_ingredients: list[Ingredient],
    updated_ingredients: list[Ingredient],
) -> str:
    """Replace only changed ingredient table rows in markdown, leaving all else untouched."""
    if len(original_ingredients) != len(updated_ingredients):
        raise ValueError("ingredient count mismatch")

    lines = markdown.splitlines(keepends=True)
    out: list[str] = []
    in_ingredients = False
    ing_idx = 0

    for line in lines:
        stripped = line.strip()
        if stripped == "## Ingredient List":
            in_ingredients = True
            out.append(line)
            continue
        if in_ingredients and stripped.startswith("## ") and stripped != "## Ingredient List":
            in_ingredients = False
            out.append(line)
            continue

        if (
            in_ingredients
            and stripped.startswith("|")
            and stripped != _ING_HEADER_LINE
            and not _SEP_ROW_RE.match(stripped)
        ):
            if ing_idx >= len(updated_ingredients):
                raise ValueError("more ingredient table rows than parsed ingredients")
            orig = original_ingredients[ing_idx]
            upd = updated_ingredients[ing_idx]
            if upd != orig:
                ending = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
                row_text = (
                    f"| {_format_cell(upd.amount)} | {_format_cell(upd.unit)} "
                    f"| {_format_cell(upd.name)} | {_format_cell(upd.preparation)} |"
                )
                out.append(row_text + ending)
            else:
                out.append(line)
            ing_idx += 1
        else:
            out.append(line)

    if ing_idx != len(updated_ingredients):
        raise ValueError(
            f"expected {len(updated_ingredients)} ingredient table rows, found {ing_idx}"
        )
    return "".join(out)


def backup_before_tidy(conn: sqlite3.Connection, db_path: Path) -> Path:
    """Copy the open database beside itself before tidying; keep only the newest 3 copies."""
    stamp = _now().strftime("%Y%m%d%H%M%S")
    final = db_path.with_name(f"{db_path.name}.pre-tidy-{stamp}.bak")
    if final.exists():
        n = 1
        while db_path.with_name(f"{db_path.name}.pre-tidy-{stamp}-{n}.bak").exists():
            n += 1
        final = db_path.with_name(f"{db_path.name}.pre-tidy-{stamp}-{n}.bak")
    partial = final.with_name(final.name + ".partial")
    try:
        target = sqlite3.connect(partial)
        try:
            conn.backup(target)
        finally:
            target.close()
        os.replace(partial, final)
    except (sqlite3.Error, OSError) as exc:
        partial.unlink(missing_ok=True)
        raise StoreError(f"could not copy the database before tidying: {exc}") from exc
    older = sorted(
        db_path.parent.glob(f"{db_path.name}.pre-tidy-*.bak"),
        key=lambda p: (p.stat().st_mtime, p.name),
    )
    for stale in older[:-TIDY_BACKUPS_KEPT]:
        stale.unlink(missing_ok=True)
    return final


def apply_cleanup(
    store: Any,
    db_path: Path | str,
    selected_ids: Iterable[str],
    digests: dict[str, str],
    ambiguous_choices: dict[tuple[str, int], str] | None = None,
) -> ApplyResult:
    """Apply measurement cleanup to selected recipes via store.save_markdown.

    - Creates '<db>.pre-tidy-<timestamp>.bak' (keeping newest 3) before the first write.
    - Skips any recipe whose stored Markdown no longer matches the preview digest.
    - Edits only ingredient table cells; never touches instructions or other sections.
    """
    choices = ambiguous_choices or {}
    seen: set[str] = set()
    ordered_ids: list[str] = []
    for rid in selected_ids:
        if rid and rid not in seen:
            seen.add(rid)
            ordered_ids.append(rid)

    updated: list[tuple[str, str, int]] = []
    skipped: list[tuple[str, str]] = []
    failed: list[tuple[str, str, str]] = []
    pending_writes: list[tuple[str, str, str, int]] = []

    for rid in ordered_ids:
        try:
            current_md = store.get_markdown(rid)
        except KeyError:
            skipped.append((rid, rid))
            continue

        expected_digest = digests.get(rid, "")
        if not expected_digest or markdown_digest(current_md) != expected_digest:
            try:
                title = parse_markdown(current_md).title
            except ValueError:
                title = rid
            skipped.append((rid, title))
            continue

        try:
            recipe = parse_markdown(current_md)
        except ValueError as exc:
            failed.append((rid, rid, str(exc)))
            continue

        new_ingredients: list[Ingredient] = []
        change_count = 0
        for idx, ing in enumerate(recipe.ingredients):
            new_name = strip_leading_bullet(ing.name)
            new_amount = normalize_amount(ing.amount) if ing.amount is not None else None
            if is_ambiguous_t_unit(ing.unit):
                picked = choices.get((rid, idx), "leave")
                new_unit = picked if picked in ("tsp", "tbsp") else ing.unit
            else:
                new_unit = normalize_unit(ing.unit, allow_case_t=False)

            if new_name != ing.name:
                change_count += 1
            if new_amount != ing.amount:
                change_count += 1
            if new_unit != ing.unit:
                change_count += 1

            new_ingredients.append(
                Ingredient(
                    amount=new_amount,
                    unit=new_unit,
                    name=new_name,
                    preparation=ing.preparation,
                )
            )

        if change_count == 0:
            continue

        try:
            new_md = replace_ingredient_cells_in_markdown(
                current_md, recipe.ingredients, new_ingredients
            )
        except ValueError as exc:
            failed.append((rid, recipe.title, str(exc)))
            continue

        pending_writes.append((rid, recipe.title, new_md, change_count))

    backup_path: Path | None = None
    if pending_writes and str(db_path) != ":memory:":
        backup_path = backup_before_tidy(store._conn, Path(db_path))

    for rid, title, new_md, count in pending_writes:
        problems = store.save_markdown(rid, new_md)
        if problems:
            failed.append((rid, title, "; ".join(p.message for p in problems)))
        else:
            updated.append((rid, title, count))

    return ApplyResult(
        updated=tuple(updated),
        skipped=tuple(skipped),
        failed=tuple(failed),
        backup_path=backup_path,
    )
