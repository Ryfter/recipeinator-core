"""Single-recipe and collection export formatters (Markdown, plain text, JSON, ZIP)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
import io
import json
from typing import Any
import zipfile

from recipeinator.format import render_markdown
from recipeinator.model import Recipe

__all__ = [
    "recipe_to_text",
    "recipe_to_json_dict",
    "recipe_to_json",
    "build_collection_zip",
]


def _group_items(
    items: Sequence[Any], groups: dict[int, str]
) -> list[tuple[str | None, list[Any]]]:
    """Split a flat list by 0-based group heading indices."""
    if not items:
        return []
    if not groups:
        return [(None, list(items))]
    sections: list[tuple[str | None, list[Any]]] = []
    current_label: str | None = None
    current_items: list[Any] = []
    for idx, item in enumerate(items):
        if idx in groups:
            if current_items:
                sections.append((current_label, current_items))
            current_label = groups[idx]
            current_items = []
        current_items.append(item)
    if current_items:
        sections.append((current_label, current_items))
    return sections


def recipe_to_text(recipe: Recipe) -> str:
    """Format a Recipe as clean, readable plain text."""
    lines: list[str] = [recipe.title, "=" * max(len(recipe.title), 3), ""]

    meta_keys = (
        "Servings",
        "Prep time",
        "Cook time",
        "Total time",
        "Category",
        "Cuisine",
        "Difficulty",
        "Source",
    )
    meta_lines = [
        f"{key}: {recipe.info[key].strip()}"
        for key in meta_keys
        if recipe.info.get(key, "").strip()
    ]
    if meta_lines:
        lines.extend(meta_lines)
        lines.append("")

    if recipe.story and recipe.story.strip():
        lines.append("STORY")
        lines.append("-----")
        lines.append(recipe.story.strip())
        lines.append("")

    lines.append("INGREDIENTS")
    lines.append("-----------")
    for label, group_ings in _group_items(recipe.ingredients, recipe.ingredient_groups):
        if label:
            lines.append(f"[{label}]")
        for ing in group_ings:
            parts: list[str] = []
            if ing.amount and ing.amount.strip():
                parts.append(ing.amount.strip())
            if ing.unit and ing.unit.strip():
                parts.append(ing.unit.strip())
            parts.append(ing.name.strip())
            line = " ".join(parts)
            if ing.preparation and ing.preparation.strip():
                line = f"{line}, {ing.preparation.strip()}"
            lines.append(f"- {line}")
        lines.append("")

    lines.append("INSTRUCTIONS")
    lines.append("------------")
    step_num = 1
    for label, group_steps in _group_items(
        recipe.instructions, recipe.instruction_groups
    ):
        if label:
            lines.append(f"[{label}]")
        for step in group_steps:
            lines.append(f"{step_num}. {step.strip()}")
            step_num += 1
        lines.append("")

    if recipe.notes and recipe.notes.strip():
        lines.append("NOTES")
        lines.append("-----")
        lines.append(recipe.notes.strip())
        lines.append("")

    if recipe.source_note and recipe.source_note.strip():
        lines.append(f"Source note: {recipe.source_note.strip()}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def recipe_to_json_dict(recipe: Recipe) -> dict[str, Any]:
    """Convert a Recipe into a clean structured JSON-serializable dictionary."""
    ingredients_out: list[dict[str, Any]] = []
    current_group: str | None = None
    for idx, ing in enumerate(recipe.ingredients):
        if idx in recipe.ingredient_groups:
            current_group = recipe.ingredient_groups[idx]
        entry: dict[str, Any] = {
            "amount": ing.amount or "",
            "unit": ing.unit or "",
            "name": ing.name,
            "preparation": ing.preparation or "",
        }
        if current_group is not None:
            entry["group"] = current_group
        ingredients_out.append(entry)

    instructions_out: list[dict[str, Any]] = []
    current_step_group: str | None = None
    for idx, step in enumerate(recipe.instructions):
        if idx in recipe.instruction_groups:
            current_step_group = recipe.instruction_groups[idx]
        step_entry: dict[str, Any] = {
            "step": idx + 1,
            "text": step,
        }
        if current_step_group is not None:
            step_entry["group"] = current_step_group
        instructions_out.append(step_entry)

    return {
        "recipe_id": recipe.recipe_id,
        "title": recipe.title,
        "info": dict(recipe.info),
        "story": recipe.story or "",
        "ingredients": ingredients_out,
        "instructions": instructions_out,
        "notes": recipe.notes or "",
        "source_note": recipe.source_note or "",
        "picture": recipe.picture or "",
        "extra_pictures": list(recipe.extra_pictures),
    }


def recipe_to_json(recipe: Recipe) -> str:
    """Serialize a Recipe to pretty-printed UTF-8 JSON."""
    return json.dumps(recipe_to_json_dict(recipe), indent=2, ensure_ascii=False) + "\n"


def build_collection_zip(
    recipes: Sequence[tuple[Recipe, str | None]],
    *,
    cookbook_html: str,
    cookbook_pdf: bytes | None = None,
    pdf_note: str | None = None,
    collection_title: str = "Recipe Collection",
    style_name: str = "plain",
    today: str | None = None,
) -> bytes:
    """Build a ZIP archive containing Markdown files plus a combined printable cookbook."""
    buf = io.BytesIO()
    date_str = today or date.today().isoformat()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        used_names: set[str] = set()
        for recipe, raw_markdown in recipes:
            md_text = raw_markdown if raw_markdown is not None else render_markdown(recipe)
            base_id = recipe.recipe_id or "recipe"
            entry_name = f"recipes/{base_id}.md"
            n = 2
            while entry_name in used_names:
                entry_name = f"recipes/{base_id}-{n}.md"
                n += 1
            used_names.add(entry_name)
            zf.writestr(entry_name, md_text.encode("utf-8"))

        zf.writestr("cookbook.html", cookbook_html.encode("utf-8"))
        if cookbook_pdf is not None:
            zf.writestr("cookbook.pdf", cookbook_pdf)
        elif pdf_note:
            zf.writestr(
                "README.txt",
                (
                    f"{collection_title} ({date_str}, style: {style_name})\n\n"
                    f"{pdf_note}\n"
                    "Open cookbook.html in any browser and choose Print -> Save as PDF.\n"
                ).encode("utf-8"),
            )
    return buf.getvalue()
