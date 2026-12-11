"""Cookbooks taught by example: a guessed role per line, corrections kept as plain rules.

A page of text is shown line by line with a guessed role. When the owner changes a role,
the change becomes a rule: the role, where the line sits (counted from the title line, or
the last line), and the line's shape. Rules re-run on the other pages of a batch and are
saved on a cookbook, so the next import from the same book starts from them. No AI.
"""

from __future__ import annotations

import dataclasses
import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from recipeinator.conversion import capture_type, conversion_note
from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import Ingredient, Recipe, slug_id
from recipeinator.parse.ingredients import (
    parse_ingredient_line,
    split_embedded_ingredients,
    starts_with_amount,
)
from recipeinator.parse.raw import (
    _COMMENTARY_LEAD_RE,
    _is_cookbook_prose,
    _match_byline,
    _match_credit_label,
    _match_trailing_credit,
    is_recipe_heading,
)
from recipeinator.validate import validate_markdown

ROLES: tuple[str, ...] = ("title", "submitter", "servings", "ingredient", "step", "note", "ignore")
MAX_RULES = 60
MAX_TITLE = 120
_SERVES_RE = re.compile(r"^(?:serves\b|servings\s*:|makes\b|yields?\b)", re.IGNORECASE)
_SERVES_VALUE_RE = re.compile(
    r"^(?P<label>servings|serves|makes|yields?)\s*:?\s*(?P<value>.+?)[.!]*$", re.IGNORECASE
)
_NUMBER_TAG_RE = re.compile(r"#\s*\d")
_TERMINAL_RE = re.compile(r"[.!?][\"'”)]*$")
_JOIN_WORDS = frozenset({"and", "or", "each", "of", "to", "with"})


# --- ISBN ---------------------------------------------------------------------


def normalize_isbn(raw: str) -> str:
    """Return the ISBN as digits only (an ISBN-10 may end in X), '' when blank; raise ValueError if wrong."""
    text = re.sub(r"[\s-]", "", raw or "").upper()
    if text.startswith("ISBN"):
        text = text[4:].lstrip(":")
    if not text:
        return ""
    if re.fullmatch(r"\d{13}", text):
        total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(text[:12]))
        if (10 - total % 10) % 10 == int(text[12]):
            return text
    elif re.fullmatch(r"\d{9}[\dX]", text):
        total = sum((10 - i) * (10 if d == "X" else int(d)) for i, d in enumerate(text))
        if total % 11 == 0:
            return text
    raise ValueError("That ISBN is not right: check the 10 or 13 digits on the back cover.")


# --- Lines, guesses and shapes --------------------------------------------------


def page_lines(text: str) -> list[str]:
    """The non-blank lines of a page, with spacing tidied; positions count only these."""
    return [" ".join(line.split()) for line in (text or "").splitlines() if line.strip()]


def guess_roles(lines: list[str]) -> list[str]:
    """A plain first guess at each line's role, in the shape of a community cookbook page."""
    roles: list[str] = []
    phase = "head"
    for index, line in enumerate(lines):
        if index == 0:
            roles.append("title")
            continue
        if is_recipe_heading(line):
            roles.append("ignore")
            continue
        if _SERVES_RE.match(line) and len(line.split()) <= 6:
            roles.append("servings")
            continue
        if _match_credit_label(line) is not None:
            roles.append("submitter")
            continue
        if phase == "head" and _match_byline(line) is not None:
            roles.append("submitter")
            continue
        amount = starts_with_amount(line) and not _is_cookbook_prose(line)
        if amount and phase in ("head", "ingredients"):
            roles.append("ingredient")
            phase = "ingredients"
            continue
        if phase == "ingredients" and not _is_cookbook_prose(line):
            roles.append("ingredient")
            continue
        if phase == "head":
            roles.append("note")
            continue
        if phase == "notes" or (phase == "steps" and _COMMENTARY_LEAD_RE.match(line)):
            roles.append("note")
            phase = "notes"
            continue
        roles.append("step")
        phase = "steps"
    if len(lines) > 2 and roles[-1] in ("step", "note"):
        if _match_byline(lines[-1]) is not None or _match_trailing_credit(lines[-1]) is not None:
            roles[-1] = "submitter"
    return roles


def shape(line: str) -> dict[str, Any]:
    """What a line looks like, as plain data."""
    words = line.split()
    letters = [w for w in words if w[:1].isalpha()]
    return {
        "words": len(words),
        "comma": "," in line,
        "number": _NUMBER_TAG_RE.search(line) is not None,
        "caps": bool(letters) and all(w[0].isupper() for w in letters),
        "digits": any(ch.isdigit() for ch in line),
        "serves": _SERVES_RE.match(line) is not None,
    }


def shape_matches(want: dict[str, Any], line: str) -> bool:
    """True when the line looks close enough to the taught one: one small difference is allowed."""
    have = shape(line)
    if bool(want.get("serves")) != have["serves"]:
        return False
    misses = sum(1 for key in ("comma", "number", "caps", "digits") if bool(want.get(key)) != have[key])
    if abs(int(want.get("words", 0)) - have["words"]) > 2:
        misses += 1
    return misses <= 1


# --- Rules ----------------------------------------------------------------------


def _title_index(roles: list[str]) -> int:
    return roles.index("title") if "title" in roles else 0


def rule_for(lines: list[str], roles: list[str], index: int) -> dict[str, Any]:
    """The rule for one corrected line: its role, its place and its shape."""
    role = roles[index]
    if role == "title":
        place: dict[str, Any] = {"from": "top", "offset": index}
    elif index == len(lines) - 1:
        place = {"from": "last", "offset": 0}
    else:
        place = {"from": "title", "offset": index - _title_index(roles)}
    return {"role": role, **place, "shape": shape(lines[index])}


def rules_from_corrections(lines: list[str], final: list[str]) -> list[dict[str, Any]]:
    """A rule for every line whose chosen role differs from the plain guess."""
    guessed = guess_roles(lines)
    return [rule_for(lines, final, i) for i in range(len(lines)) if final[i] != guessed[i]]


def merge_rules(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """New rules replace old ones at the same place; the newest are kept when there are too many."""
    places = {(r["from"], r["offset"]) for r in new}
    kept = [r for r in old if (r["from"], r["offset"]) not in places]
    return (kept + new)[-MAX_RULES:]


def parse_rules(raw: str | None) -> list[dict[str, Any]]:
    """Rules from JSON, keeping only well-formed ones; anything else gives []."""
    try:
        data = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    rules: list[dict[str, Any]] = []
    for item in data[:MAX_RULES]:
        if not isinstance(item, dict):
            continue
        role, where, offset = item.get("role"), item.get("from"), item.get("offset")
        found = item.get("shape")
        if role not in ROLES or where not in ("top", "title", "last"):
            continue
        if not isinstance(offset, int) or isinstance(offset, bool) or abs(offset) > 500:
            continue
        if not isinstance(found, dict):
            continue
        clean = {k: bool(found.get(k)) for k in ("comma", "number", "caps", "digits", "serves")}
        words = found.get("words")
        clean["words"] = words if isinstance(words, int) and not isinstance(words, bool) else 0
        rules.append({"role": role, "from": where, "offset": offset, "shape": clean})
    return rules


def apply_rules(lines: list[str], rules: list[dict[str, Any]]) -> list[str]:
    """The plain guess, then every rule whose line is in place and looks right."""
    roles = guess_roles(lines)
    if not lines:
        return roles

    def put(index: int, rule: dict[str, Any]) -> None:
        if 0 <= index < len(lines) and shape_matches(rule["shape"], lines[index]):
            roles[index] = rule["role"]

    title_rules = [r for r in rules if r["from"] == "top"]
    for rule in title_rules:
        put(rule["offset"], rule)
    taught = {r["offset"] for r in title_rules if r["offset"] < len(lines) and roles[r["offset"]] == "title"}
    if taught and 0 not in taught:
        roles[0] = "ignore"  # the guessed title moved down; a rule below may still name this line
    anchor = _title_index(roles)
    for rule in rules:
        if rule["from"] == "title":
            put(anchor + rule["offset"], rule)
        elif rule["from"] == "last":
            put(len(lines) - 1 + rule["offset"], rule)
    return roles


# --- Building a recipe from roles ---------------------------------------------


def _join_ingredients(lines: list[str]) -> list[str]:
    joined: list[str] = []
    for text in lines:
        if joined and not starts_with_amount(text):
            prev = joined[-1]
            if prev.endswith((",", ":")) or prev.split()[-1].lower() in _JOIN_WORDS or text[:1].islower():
                joined[-1] = f"{prev} {text}"
                continue
        joined.append(text)
    return joined


def _servings(lines: list[str]) -> str:
    for line in lines:
        match = _SERVES_VALUE_RE.match(line)
        if match:
            value = match.group("value").strip()
            return f"Makes {value}" if match.group("label").lower() == "makes" else value
        if line.strip():
            return line.strip().rstrip(".")
    return ""


def book_label(title: str, isbn: str = "") -> str:
    """How the cookbook reads in a recipe's Book field."""
    return f"{title} (ISBN {isbn})" if isbn else title


def with_cookbook(markdown: str, title: str, isbn: str = "") -> str:
    """Name the cookbook as the recipe's source (Source type Cookbook, the Book field shown as Cookbook).

    The Cookbooks list is left alone: those are the owner's own collections.
    """
    try:
        recipe = parse_markdown(markdown)
    except ValueError:
        return markdown
    info = dict(recipe.info)
    info.setdefault("Source type", "Cookbook")
    if not info.get("Book", "").strip():
        info["Book"] = book_label(title, isbn)
    try:
        return render_markdown(dataclasses.replace(recipe, info=info))
    except ValueError:
        return markdown


def build_markdown(
    lines: list[str], roles: list[str], filename: str, taken: set[str], today: str
) -> str | None:
    """Recipe Markdown made from lines and their roles, or None when it is not a recipe yet."""
    picked: dict[str, list[str]] = {role: [] for role in ROLES}
    steps: list[str] = []
    current: list[str] = []
    for line, role in zip(lines, roles):
        if role != "step" and current:
            steps.append(" ".join(current))
            current = []
        if role == "step":
            current.append(line)
            if _TERMINAL_RE.search(line):
                steps.append(" ".join(current))
                current = []
        else:
            picked.setdefault(role, []).append(line)
    if current:
        steps.append(" ".join(current))

    ingredients: list[Ingredient] = []
    for text in _join_ingredients(picked["ingredient"]):
        for piece in split_embedded_ingredients(text):
            try:
                ingredients.append(parse_ingredient_line(piece))
            except ValueError:
                continue
    if not ingredients or not steps:
        return None
    title = " ".join(picked["title"]).strip()[:MAX_TITLE] or Path(filename).stem or "Recipe"
    info: dict[str, str] = {}
    if picked["submitter"]:
        info["Shared by"] = ", ".join((_match_credit_label(s) or s).strip(" ,") for s in picked["submitter"])
    servings = _servings(picked["servings"])
    if servings:
        info["Servings"] = servings
    recipe_id = slug_id(title, taken)
    info["Recipe ID"] = recipe_id
    info["Captured"] = today
    info["Import review"] = "Needs review"
    info["Capture type"] = capture_type(filename)
    info["Conversion"] = conversion_note("Converted by the rule-based converter, lines tagged by hand,", filename, today, [])
    recipe = Recipe(
        title=title,
        recipe_id=recipe_id,
        info=info,
        ingredients=ingredients,
        instructions=steps,
        notes="\n".join(picked["note"]) or None,
    )
    try:
        markdown = render_markdown(recipe)
    except ValueError:
        return None
    if validate_markdown(markdown):
        return None
    taken.add(recipe_id)
    return markdown


# --- Storage --------------------------------------------------------------------


@dataclass(frozen=True)
class Cookbook:
    id: int
    title: str
    isbn: str
    rules: list[dict[str, Any]]


def _conn(store: Any) -> sqlite3.Connection:
    return store._conn


def _row(row: Any) -> Cookbook:
    return Cookbook(int(row["id"]), str(row["title"]), str(row["isbn"]), parse_rules(row["rules_json"]))


def list_cookbooks(store: Any) -> list[Cookbook]:
    rows = _conn(store).execute("SELECT * FROM cookbooks ORDER BY title COLLATE NOCASE").fetchall()
    return [_row(r) for r in rows]


def get_cookbook(store: Any, cookbook_id: int) -> Cookbook | None:
    row = _conn(store).execute("SELECT * FROM cookbooks WHERE id = ?", (cookbook_id,)).fetchone()
    return _row(row) if row else None


def find_cookbook(store: Any, title: str) -> Cookbook | None:
    row = _conn(store).execute("SELECT * FROM cookbooks WHERE title = ? COLLATE NOCASE", (title.strip(),)).fetchone()
    return _row(row) if row else None


def save_cookbook(store: Any, title: str, isbn: str = "", rules: list[dict[str, Any]] | None = None) -> Cookbook:
    """Create the cookbook, or update it: a new ISBN and new rules replace the old ones."""
    clean = " ".join(title.split())[:MAX_TITLE]
    if not clean:
        raise ValueError("A cookbook needs a title.")
    conn = _conn(store)
    found = find_cookbook(store, clean)
    if found is None:
        conn.execute(
            "INSERT INTO cookbooks (title, isbn, rules_json) VALUES (?, ?, ?)",
            (clean, isbn, json.dumps(rules or [])),
        )
    else:
        conn.execute(
            "UPDATE cookbooks SET isbn = ?, rules_json = ? WHERE id = ?",
            (isbn or found.isbn, json.dumps(rules if rules is not None else found.rules), found.id),
        )
    result = find_cookbook(store, clean)
    assert result is not None
    return result


def add_example(
    store: Any, *, cookbook_id: int | None, source_text: str, guessed_markdown: str, final_markdown: str
) -> None:
    """Keep one corrected import: the text read, the importer's guess and the saved answer."""
    _conn(store).execute(
        "INSERT INTO import_examples (cookbook_id, source_text, guessed_markdown, final_markdown) VALUES (?, ?, ?, ?)",
        (cookbook_id, source_text, guessed_markdown, final_markdown),
    )


def count_examples(store: Any) -> int:
    return int(_conn(store).execute("SELECT COUNT(*) FROM import_examples").fetchone()[0])


def export_examples(store: Any, path: Path) -> int:
    """Write one JSON object per line (input, output, guess, cookbook); never overwrite a file."""
    rows = _conn(store).execute(
        "SELECT e.source_text, e.final_markdown, e.guessed_markdown, c.title AS cookbook "
        "FROM import_examples e LEFT JOIN cookbooks c ON c.id = e.cookbook_id ORDER BY e.id"
    ).fetchall()
    with Path(path).open("x", encoding="utf-8") as handle:
        for row in rows:
            item = {
                "input": row["source_text"],
                "output": row["final_markdown"],
                "guess": row["guessed_markdown"],
                "cookbook": row["cookbook"],
            }
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")
    return len(rows)
