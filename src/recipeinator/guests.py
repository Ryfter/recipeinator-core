"""Store helpers for guests and their allergies and dislikes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from recipeinator import allergens


@dataclass(frozen=True)
class Guest:
    id: int
    name: str
    allergies: tuple[str, ...] = ()
    dislikes: tuple[str, ...] = ()
    note: str = ""

    @property
    def allergies_text(self) -> str:
        return "\n".join(self.allergies)

    @property
    def dislikes_text(self) -> str:
        return "\n".join(self.dislikes)

    def __getitem__(self, key: str) -> object:
        if key == "id":
            return self.id
        if key == "name":
            return self.name
        if key == "allergies":
            return self.allergies
        if key == "dislikes":
            return self.dislikes
        if key == "note":
            return self.note
        raise KeyError(key)

    def get(self, key: str, default: object = None) -> object:
        try:
            return self[key]
        except KeyError:
            return default

    def keys(self) -> tuple[str, ...]:
        return ("id", "name", "allergies", "dislikes", "note")

    def items(self) -> tuple[tuple[str, object], ...]:
        return tuple((key, self[key]) for key in self.keys())

    def values(self) -> tuple[object, ...]:
        return tuple(self[key] for key in self.keys())

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "allergies": list(self.allergies),
            "dislikes": list(self.dislikes),
            "note": self.note,
        }

    def to_dict(self) -> dict[str, Any]:
        return self.as_dict()


class _HitDict(dict):
    def __init__(self, hit: allergens.Hit) -> None:
        super().__init__(
            ingredient=hit.ingredient, allergy=hit.allergy, matched=hit.matched
        )
        self.ingredient = hit.ingredient
        self.allergy = hit.allergy
        self.matched = hit.matched


def parse_lines(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        parts: list[str] = value.splitlines()
    else:
        parts = []
        for item in value:
            parts.extend(str(item).splitlines())
    seen: set[str] = set()
    lines: list[str] = []
    for part in parts:
        clean = str(part).strip()
        if not clean:
            continue
        key = clean.casefold()
        if key in seen:
            continue
        seen.add(key)
        lines.append(clean)
    return tuple(lines)


def _stored_lines(text: object) -> tuple[str, ...]:
    lines: list[str] = []
    for part in str(text or "").splitlines():
        clean = part.strip()
        if clean:
            lines.append(clean)
    return tuple(lines)


def _clean_name(name: object) -> str:
    if not isinstance(name, str):
        raise ValueError("guest name must be text")
    clean = name.strip()
    if not 1 <= len(clean) <= 80:
        raise ValueError("guest name must be 1 to 80 characters")
    return clean


def _clean_note(note: object) -> str:
    if note is None:
        return ""
    return str(note).strip()


def _row_guest(row: Any) -> Guest:
    return Guest(
        id=int(row["id"]),
        name=str(row["name"]),
        allergies=_stored_lines(row["allergies"]),
        dislikes=_stored_lines(row["dislikes"]),
        note=str(row["note"] or ""),
    )


def _parse_id(guest_id: object) -> int | None:
    try:
        return int(str(guest_id).strip())
    except (TypeError, ValueError):
        return None


def list_guests(store: Any) -> list[Guest]:
    rows = store._conn.execute(
        "SELECT id, name, allergies, dislikes, note FROM guests "
        "ORDER BY name COLLATE NOCASE, id"
    ).fetchall()
    return [_row_guest(row) for row in rows]


def get_guest(store: Any, guest_id: object) -> Guest | None:
    parsed = _parse_id(guest_id)
    if parsed is None:
        return None
    row = store._conn.execute(
        "SELECT id, name, allergies, dislikes, note FROM guests WHERE id = ?",
        (parsed,),
    ).fetchone()
    if row is None:
        return None
    return _row_guest(row)


def find_guest_by_name(store: Any, name: str) -> Guest | None:
    target = name.strip().casefold()
    if not target:
        return None
    for guest in list_guests(store):
        if guest.name.casefold() == target:
            return guest
    return None


def add_guest(
    store: Any,
    name: str,
    allergies: object = (),
    dislikes: object = (),
    note: str = "",
) -> int:
    clean_name = _clean_name(name)
    allergies_text = "\n".join(parse_lines(allergies))
    dislikes_text = "\n".join(parse_lines(dislikes))
    clean_note = _clean_note(note)
    with store._transaction():
        cursor = store._conn.execute(
            "INSERT INTO guests (name, allergies, dislikes, note) VALUES (?, ?, ?, ?)",
            (clean_name, allergies_text, dislikes_text, clean_note),
        )
    return int(cursor.lastrowid)


def update_guest(
    store: Any,
    guest_id: object,
    name: str | None = None,
    allergies: object = None,
    dislikes: object = None,
    note: str | None = None,
) -> bool:
    existing = get_guest(store, guest_id)
    if existing is None:
        return False
    clean_name = existing.name if name is None else _clean_name(name)
    allergies_text = (
        existing.allergies_text if allergies is None else "\n".join(parse_lines(allergies))
    )
    dislikes_text = (
        existing.dislikes_text if dislikes is None else "\n".join(parse_lines(dislikes))
    )
    clean_note = existing.note if note is None else _clean_note(note)
    with store._transaction():
        cursor = store._conn.execute(
            "UPDATE guests SET name = ?, allergies = ?, dislikes = ?, note = ? WHERE id = ?",
            (clean_name, allergies_text, dislikes_text, clean_note, existing.id),
        )
    return cursor.rowcount > 0


def delete_guest(store: Any, guest_id: object) -> bool:
    parsed = _parse_id(guest_id)
    if parsed is None:
        return False
    with store._transaction():
        cursor = store._conn.execute("DELETE FROM guests WHERE id = ?", (parsed,))
    return cursor.rowcount > 0


def _dislikes_found(
    dislikes: tuple[str, ...], ingredient_names: list[str]
) -> list[str]:
    found: list[str] = []
    for dislike in dislikes:
        result = allergens.check(ingredient_names, (dislike,))
        if result.hits:
            found.append(dislike)
    return found


def check_recipe(
    store: Any, recipe_id: str, guest_ids: object = None
) -> list[dict[str, Any]]:
    recipe = store.get(recipe_id)
    if recipe is None:
        raise KeyError(recipe_id)
    ingredient_names = [ing.name for ing in recipe.ingredients if ing.name]

    if guest_ids is None:
        selected = list_guests(store)
    else:
        if isinstance(guest_ids, (int, str)):
            raw_ids: list[object] = [guest_ids]
        else:
            raw_ids = list(guest_ids)
        selected = []
        seen_ids: set[int] = set()
        for raw_id in raw_ids:
            guest = get_guest(store, raw_id)
            if guest is not None and guest.id not in seen_ids:
                seen_ids.add(guest.id)
                selected.append(guest)

    results: list[dict[str, Any]] = []
    for guest in selected:
        checked = allergens.check(ingredient_names, guest.allergies)
        hits = [_HitDict(hit) for hit in checked.hits]
        warnings = [
            "Contains " + hit.ingredient + ": " + hit.allergy for hit in checked.hits
        ]
        results.append(
            {
                "id": guest.id,
                "name": guest.name,
                "allergies": list(guest.allergies),
                "hits": hits,
                "warnings": warnings,
                "dislikes_found": _dislikes_found(guest.dislikes, ingredient_names),
                "unsure": list(checked.unsure),
            }
        )
    return results
