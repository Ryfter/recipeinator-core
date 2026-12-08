"""Recipe variant extraction, construction, and ingredient diffing."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import re

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.prompts import METHODS
from recipeinator.scale import factor_text
from recipeinator.store import is_valid_recipe_id
from recipeinator.validate import Problem, validate_markdown

_COOKING_INFO_FIELDS: tuple[str, ...] = (
    "Servings",
    "Prep time",
    "Cook time",
    "Total time",
    "Difficulty",
)

_EXCLUDED_ORIGINAL_INFO_FIELDS: frozenset[str] = frozenset(
    {
        "Recipe ID",
        "Status",
        "Flag",
        "Rating",
        "Review",
        "Made",
        "Import review",
        "Captured",
        "Variant of",
        "Variant",
        *_COOKING_INFO_FIELDS,
    }
)

_FENCE_OPEN_RE = re.compile(r"^[ \t]*(`{3,})[ \t]*[A-Za-z0-9_+-]*[ \t]*$")


@dataclass(frozen=True)
class IngredientChange:
    kind: str  # "added" | "removed" | "changed"
    name: str
    before: str | None  # original "amount unit" text, None for "added"
    after: str | None  # variant "amount unit" text, None for "removed"


def _normalize_extracted(lines: list[str]) -> str:
    start = 0
    while start < len(lines) and not lines[start].strip():
        start += 1
    end = len(lines)
    while end > start and not lines[end - 1].strip():
        end -= 1
    if start >= end:
        return ""
    return "\n".join(lines[start:end]) + "\n"


def extract_recipe_markdown(pasted: str) -> str:
    """Extract recipe Markdown from an AI reply (fenced block or raw Markdown)."""
    text = pasted.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")

    # 1. Search fenced code blocks for the first block starting with '# '.
    i = 0
    n = len(lines)
    while i < n:
        open_match = _FENCE_OPEN_RE.match(lines[i])
        if open_match:
            fence = open_match.group(1)
            close_re = re.compile(rf"^[ \t]*{re.escape(fence)}[ \t]*$")
            j = i + 1
            while j < n and not close_re.match(lines[j]):
                j += 1
            if j < n:
                block_lines = lines[i + 1 : j]
                first_non_blank = next(
                    (ln for ln in block_lines if ln.strip()), None
                )
                if first_non_blank is not None and first_non_blank.startswith("# "):
                    return _normalize_extracted(block_lines)
                i = j + 1
                continue
        i += 1

    # 2. Fall back to the first line starting with '# ' to the end.
    for idx, line in enumerate(lines):
        if line.startswith("# "):
            return _normalize_extracted(lines[idx:])

    return ""


def variant_label(
    kind: str,
    *,
    method: str | None = None,
    factor: Fraction | None = None,
    elevation_ft: int | None = None,
) -> str:
    """Return the canonical short label for a variant."""
    if kind == "convert":
        if method is None or method not in METHODS:
            raise ValueError(f"Unknown cooking method: {method!r}")
        return METHODS[method]

    if kind == "smart-scale":
        if factor is None or isinstance(factor, bool):
            raise ValueError("Smart-scale variant requires a positive factor.")
        if not isinstance(factor, Fraction):
            factor = Fraction(factor)
        if factor <= 0:
            raise ValueError(f"Scale factor must be positive (got {factor}).")
        return f"Scaled ×{factor_text(factor)}"

    if kind == "altitude":
        if (
            elevation_ft is None
            or isinstance(elevation_ft, bool)
            or not isinstance(elevation_ft, int)
            or not (0 <= elevation_ft <= 15000)
        ):
            raise ValueError(
                f"Elevation must be an integer between 0 and 15,000 feet (got {elevation_ft!r})."
            )
        return f"Altitude {elevation_ft:,} ft"

    raise ValueError(f"Unknown variant kind: {kind!r}")


def build_variant(
    original: Recipe,
    pasted: str,
    *,
    title: str,
    label: str,
    new_id: str,
) -> tuple[str | None, list[Problem]]:
    """Validate pasted AI Markdown and build a canonical linked variant."""
    if not is_valid_recipe_id(new_id):
        raise ValueError(f"Invalid recipe id for variant: {new_id!r}")

    md = extract_recipe_markdown(pasted)
    problems = validate_markdown(md)
    if problems:
        return None, problems

    if any(ch in title for ch in ("\n", "\r")):
        return None, [
            Problem("BAD_TITLE", "Title must be a single line.", None)
        ]
    clean_title = title.strip()
    if not clean_title or clean_title.startswith("#"):
        return None, [
            Problem(
                "BAD_TITLE",
                "Title must not be empty or start with '#'.",
                None,
            )
        ]

    try:
        pasted_recipe = parse_markdown(md)
    except ValueError as exc:
        return None, [Problem("UNPARSEABLE", str(exc), None)]

    info: dict[str, str] = {"Recipe ID": new_id}
    for key, val in original.info.items():
        if key in _EXCLUDED_ORIGINAL_INFO_FIELDS:
            continue
        if val and val.strip():
            info[key] = val.strip()

    for field in _COOKING_INFO_FIELDS:
        val = pasted_recipe.info.get(field)
        if val is not None and val.strip():
            info[field] = val.strip()

    info["Status"] = "Untested"
    info["Import review"] = "Needs review"
    info["Variant of"] = original.recipe_id
    info["Variant"] = label

    variant = Recipe(
        title=clean_title,
        recipe_id=new_id,
        info=info,
        ingredients=list(pasted_recipe.ingredients),
        instructions=list(pasted_recipe.instructions),
        story=None,
        picture=None,  # extra_pictures also defaults to empty; variants drop pictures
        notes=pasted_recipe.notes,
        source_note=(
            f"AI-assisted variant of {original.title}. "
            "Check amounts, times, and temperatures before cooking."
        ),
        ingredient_groups=dict(pasted_recipe.ingredient_groups),
        instruction_groups=dict(pasted_recipe.instruction_groups),
    )

    try:
        canonical = render_markdown(variant)
    except ValueError as exc:
        return None, [Problem("UNPARSEABLE", str(exc), None)]

    return canonical, []


def _format_amount_unit(ing: Ingredient) -> str | None:
    parts = [
        p for p in ((ing.amount or "").strip(), (ing.unit or "").strip()) if p
    ]
    return " ".join(parts) if parts else None


def ingredient_diff(original: Recipe, variant: Recipe) -> list[IngredientChange]:
    """Compare ingredients between original and variant by name (ignoring prep)."""
    variant_by_key: dict[str, list[int]] = {}
    for idx, ing in enumerate(variant.ingredients):
        key = ing.name.strip().casefold()
        variant_by_key.setdefault(key, []).append(idx)

    consumed: dict[str, int] = {}
    matched_variant: set[int] = set()
    changes: list[IngredientChange] = []

    for orig in original.ingredients:
        key = orig.name.strip().casefold()
        indices = variant_by_key.get(key, [])
        pos = consumed.get(key, 0)
        if pos < len(indices):
            v_idx = indices[pos]
            consumed[key] = pos + 1
            matched_variant.add(v_idx)
            var = variant.ingredients[v_idx]
            before = _format_amount_unit(orig)
            after = _format_amount_unit(var)
            if before != after:
                changes.append(
                    IngredientChange(
                        kind="changed",
                        name=orig.name.strip(),
                        before=before,
                        after=after,
                    )
                )
        else:
            changes.append(
                IngredientChange(
                    kind="removed",
                    name=orig.name.strip(),
                    before=_format_amount_unit(orig),
                    after=None,
                )
            )

    for idx, var in enumerate(variant.ingredients):
        if idx not in matched_variant:
            changes.append(
                IngredientChange(
                    kind="added",
                    name=var.name.strip(),
                    before=None,
                    after=_format_amount_unit(var),
                )
            )

    return changes
