"""Cook's notes: dated one-line additions to a recipe's Notes section."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.store import Store

MAX_NOTE_CHARS = 500


def add_note(store: Store, recipe_id: str, text: str, *, today: date | None = None) -> str:
    """Append one line "- YYYY-MM-DD: <text>" to the recipe's Notes and save it.

    Whitespace and newlines in ``text`` collapse to single spaces. Raises ValueError for an empty or overlong
    note or when the saved recipe would be invalid, and KeyError for an unknown recipe.
    """
    clean = " ".join(str(text).split())
    if not clean:
        raise ValueError("The note is empty.")
    if len(clean) > MAX_NOTE_CHARS:
        raise ValueError(f"A note can be at most {MAX_NOTE_CHARS} characters.")
    recipe = parse_markdown(store.get_markdown(recipe_id))  # KeyError if unknown
    line = f"- {(today or date.today()).isoformat()}: {clean}"
    existing = (recipe.notes or "").strip("\n")
    notes = f"{existing}\n{line}" if existing.strip() else line
    problems = store.save_markdown(recipe_id, render_markdown(replace(recipe, notes=notes)))
    if problems:
        raise ValueError(problems[0].message)
    return line
