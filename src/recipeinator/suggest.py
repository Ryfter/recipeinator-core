"""Suggestions drawn from the cook's own recipes (pure, no I/O)."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime
import random
from typing import Any

from recipeinator.store import RecipeRow
from recipeinator.titlesort import title_key

__all__ = ["Suggestion", "suggest", "pick_random"]


@dataclass(frozen=True)
class Suggestion:
    recipe_id: str
    title: str
    reason: str


def _field(row: Any, name: str, default: Any = "") -> Any:
    if isinstance(row, dict):
        return row.get(name, default)
    return getattr(row, name, default)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def _int(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            return int(float(value))  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            return 0


def _parse_last_made(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _text(value).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _display_title(row: Any) -> str:
    title = _text(_field(row, "title", ""))
    version = _text(_field(row, "version", "")).strip()
    if version:
        return f"{title} ({version})"
    return title


def _recipe_id(row: Any) -> str:
    return _text(_field(row, "recipe_id", ""))


def _flag(row: Any) -> str:
    return _text(_field(row, "flag", ""))


def _is_thumbs_up(row: Any) -> bool:
    return _flag(row).strip().casefold() in {"up", "thumbs up"}


def _is_thumbs_down(row: Any) -> bool:
    return _flag(row).strip().casefold() in {"down", "thumbs down"}


def _rating(row: Any) -> int:
    return _int(_field(row, "rating", 0))


def _times_made(row: Any) -> int:
    return _int(_field(row, "times_made", 0))


def suggest(
    rows: Sequence[RecipeRow],
    today: date,
    *,
    seed: int | None = None,
    per_group: int = 3,
) -> list[tuple[str, list[Suggestion]]]:
    """Return up to three groups of suggestions, with empty groups omitted."""
    if isinstance(today, datetime):
        today = today.date()
    if rows is None:
        return []
    rows_list = list(rows)
    if not rows_list:
        return []

    try:
        limit = max(0, int(per_group))
    except (TypeError, ValueError, OverflowError):
        limit = 3

    if seed is not None:
        rng = random.Random(seed)
        shuffle = rng.shuffle
        choice = rng.choice
    else:
        shuffle = random.shuffle
        choice = random.choice

    seen: set[str] = set()
    groups: list[tuple[str, list[Suggestion]]] = []

    favorites: list[tuple[Any, date | None, int | None, int]] = []
    for row in rows_list:
        if _is_thumbs_down(row):
            continue
        rating = _rating(row)
        if not _is_thumbs_up(row) and rating < 4:
            continue
        last_made = _parse_last_made(_field(row, "last_made", ""))
        if last_made is None:
            days: int | None = None
        else:
            days = (today - last_made).days
            if days < 60:
                continue
        favorites.append((row, last_made, days, rating))

    favorites.sort(
        key=lambda item: (
            0 if item[1] is None else 1,
            item[1] if item[1] is not None else date.min,
            -item[3],
            title_key(_text(_field(item[0], "title", ""))),
        )
    )

    favorite_suggestions: list[Suggestion] = []
    for row, _last_made, days, _rating_value in favorites:
        if len(favorite_suggestions) >= limit:
            break
        recipe_id = _recipe_id(row)
        if recipe_id in seen:
            continue
        reason = "Liked, never made" if days is None else f"Not made in {days} days"
        favorite_suggestions.append(
            Suggestion(
                recipe_id=recipe_id,
                title=_display_title(row),
                reason=reason,
            )
        )
        seen.add(recipe_id)
    if favorite_suggestions:
        groups.append(("Favorites you have not made lately", favorite_suggestions))

    if limit > 0:
        never_candidates = [
            row
            for row in rows_list
            if not _is_thumbs_down(row)
            and _times_made(row) == 0
            and _recipe_id(row) not in seen
        ]
        shuffle(never_candidates)
        never_suggestions: list[Suggestion] = []
        for row in never_candidates:
            if len(never_suggestions) >= limit:
                break
            recipe_id = _recipe_id(row)
            if recipe_id in seen:
                continue
            never_suggestions.append(
                Suggestion(
                    recipe_id=recipe_id,
                    title=_display_title(row),
                    reason="Not made yet",
                )
            )
            seen.add(recipe_id)
        if never_suggestions:
            groups.append(("Never made", never_suggestions))

    pool: list[Any] = []
    pool_ids: set[str] = set()
    for row in rows_list:
        if _is_thumbs_down(row):
            continue
        recipe_id = _recipe_id(row)
        if recipe_id in seen or recipe_id in pool_ids:
            continue
        pool.append(row)
        pool_ids.add(recipe_id)
    if pool:
        chosen = choice(pool)
        groups.append(
            (
                "Pick for tonight",
                [
                    Suggestion(
                        recipe_id=_recipe_id(chosen),
                        title=_display_title(chosen),
                        reason="Chosen at random",
                    )
                ],
            )
        )

    return groups


def pick_random(
    rows: Sequence[RecipeRow],
    *,
    pool: str = "any",
    allowed_ids: Collection[str] | None = None,
    seed: int | None = None,
    exclude: Collection[str] = (),
) -> RecipeRow | None:
    """Pick one eligible row at random, or return None if none are eligible."""
    if rows is None:
        return None

    pool_name = str(pool).strip().casefold() if pool else "any"
    if pool_name not in {"any", "never", "made", "top"}:
        pool_name = "any"

    if allowed_ids is None:
        allowed: set[str] | None = None
    elif isinstance(allowed_ids, str):
        allowed = {allowed_ids}
    else:
        allowed = set(allowed_ids)

    if exclude is None:
        excluded: set[str] = set()
    elif isinstance(exclude, str):
        excluded = {exclude}
    else:
        excluded = set(exclude)

    eligible: list[Any] = []
    for row in list(rows):
        if _is_thumbs_down(row):
            continue
        if allowed is not None and _recipe_id(row) not in allowed:
            continue
        if pool_name == "never" and _times_made(row) != 0:
            continue
        if pool_name == "made" and _times_made(row) < 1:
            continue
        if pool_name == "top" and _rating(row) < 4:
            continue
        eligible.append(row)

    if not eligible:
        return None

    if excluded:
        filtered = [row for row in eligible if _recipe_id(row) not in excluded]
        if filtered:
            eligible = filtered

    eligible.sort(
        key=lambda row: (
            title_key(_text(_field(row, "title", ""))),
            _recipe_id(row),
        )
    )
    if seed is not None:
        return random.Random(seed).choice(eligible)
    return random.choice(eligible)
