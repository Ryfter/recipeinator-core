"""Saved previous versions of recipes."""

from __future__ import annotations

from dataclasses import dataclass
import difflib
import re

from recipeinator.format import parse_markdown
from recipeinator.store import Store
from recipeinator.validate import Problem


@dataclass(frozen=True)
class Entry:
    """One saved previous version of a recipe."""

    id: int
    recipe_id: str
    markdown: str
    reason: str
    saved_at: str
    title: str = ""


def _title_of(markdown: str) -> str:
    try:
        return parse_markdown(markdown).title
    except Exception:
        match = re.search(r"^#\s+(.+?)\s*$", markdown, re.MULTILINE)
        return match.group(1) if match else ""


def _entry_from_row(row: object) -> Entry:
    markdown = str(row["markdown"])  # type: ignore[index]
    return Entry(
        id=int(row["id"]),  # type: ignore[index]
        recipe_id=str(row["recipe_id"]),  # type: ignore[index]
        markdown=markdown,
        reason=str(row["reason"]),  # type: ignore[index]
        saved_at=str(row["saved_at"]),  # type: ignore[index]
        title=_title_of(markdown),
    )


def list_history(store: Store, recipe_id: str) -> list[Entry]:
    """Return saved versions of recipe_id, newest first."""
    rows = store._conn.execute(
        """
        SELECT id, recipe_id, markdown, reason, saved_at
          FROM recipe_history
         WHERE recipe_id = ?
         ORDER BY id DESC
        """,
        (recipe_id,),
    ).fetchall()
    return [_entry_from_row(row) for row in rows]


def deleted_recipes(store: Store) -> list[Entry]:
    """Return the latest deleted version of each recipe that no longer exists."""
    rows = store._conn.execute(
        """
        SELECT h.id, h.recipe_id, h.markdown, h.reason, h.saved_at
          FROM recipe_history AS h
         WHERE h.reason = 'deleted'
           AND NOT EXISTS (
               SELECT 1 FROM recipes AS r WHERE r.recipe_id = h.recipe_id
           )
           AND h.id IN (
               SELECT MAX(id) FROM recipe_history
                WHERE reason = 'deleted'
                GROUP BY recipe_id
           )
         ORDER BY h.id DESC
        """
    ).fetchall()
    return [_entry_from_row(row) for row in rows]


def diff_lines(old: str, new: str) -> list[tuple[str, str]]:
    """Return a line diff as ('same' | 'removed' | 'added', line) tuples."""
    old_lines = old.splitlines()
    new_lines = new.splitlines()
    matcher = difflib.SequenceMatcher(
        None, old_lines, new_lines, autojunk=False
    )
    result: list[tuple[str, str]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            result.extend(("same", line) for line in old_lines[i1:i2])
        if tag in ("delete", "replace"):
            result.extend(("removed", line) for line in old_lines[i1:i2])
        if tag in ("insert", "replace"):
            result.extend(("added", line) for line in new_lines[j1:j2])
    return result


def restore(store: Store, entry_id: int) -> list[Problem]:
    """Restore a history entry; raise KeyError for an unknown entry."""
    row = store._conn.execute(
        "SELECT recipe_id, markdown FROM recipe_history WHERE id = ?",
        (entry_id,),
    ).fetchone()
    if row is None:
        raise KeyError(entry_id)
    recipe_id = str(row["recipe_id"])
    markdown = str(row["markdown"])
    try:
        store.get_markdown(recipe_id)
    except KeyError:
        return store.add_markdown(markdown)
    return store.save_markdown(recipe_id, markdown)
