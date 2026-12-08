"""Pure helpers for matching pantry ingredients against saved recipes."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
import re
from typing import Any

from recipeinator.model import Recipe
from recipeinator.titlesort import title_key

__all__ = [
    "DEFAULT_STAPLES",
    "PantryMatch",
    "clean_list",
    "effective_staples",
    "parse_have",
    "rank_recipes",
]


@dataclass(frozen=True)
class PantryMatch:
    recipe_id: str
    title: str
    have: int
    total: int
    missing: tuple[str, ...]


DEFAULT_STAPLES: frozenset[str] = frozenset(
    {"salt", "pepper", "black pepper", "water", "ice", "cooking spray"}
)

_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_SPLIT_RE = re.compile(r"[,;\r\n]+")

_DROP_WORDS: frozenset[str] = frozenset(
    {
        # Articles, prepositions, and conjunctions.
        "a",
        "an",
        "the",
        "of",
        "and",
        "or",
        "with",
        "for",
        "in",
        "on",
        "to",
        "from",
        "per",
        "plus",
        "more",
        # Size descriptors.
        "large",
        "small",
        "medium",
        "big",
        "little",
        "tiny",
        "huge",
        "long",
        "short",
        # Freshness, form, and preparation descriptors.
        "fresh",
        "freshly",
        "chopped",
        "diced",
        "minced",
        "sliced",
        "grated",
        "shredded",
        "crushed",
        "mashed",
        "peeled",
        "cubed",
        "julienned",
        "finely",
        "roughly",
        "coarsely",
        "thinly",
        "thickly",
        "fine",
        "coarse",
        "rough",
        "thin",
        "thick",
        "ground",
        "powdered",
        "cooked",
        "uncooked",
        "raw",
        "prepared",
        "drained",
        "rinsed",
        "washed",
        "cleaned",
        "trimmed",
        "halved",
        "quartered",
        "divided",
        "sifted",
        "beaten",
        "whisked",
        "melted",
        "softened",
        "thawed",
        "frozen",
        "canned",
        "dried",
        "dry",
        "whole",
        "boneless",
        "skinless",
        "pitted",
        "seeded",
        "seedless",
        "squeezed",
        "juiced",
        "ripe",
        # Temperature and serving words.
        "hot",
        "cold",
        "warm",
        "cool",
        "cooled",
        "room",
        "temperature",
        "optional",
        "taste",
        "serving",
        "garnish",
        # Grade and packaging words.
        "extra",
        "virgin",
        "pure",
        "plain",
        "can",
    }
)

_IRREGULAR_PLURALS: dict[str, str] = {
    "tomatoes": "tomato",
    "potatoes": "potato",
    "mangoes": "mango",
    "heroes": "hero",
    "leaves": "leaf",
    "loaves": "loaf",
    "knives": "knife",
    "wives": "wife",
    "halves": "half",
    "cookies": "cookie",
    "brownies": "brownie",
    "shoes": "shoe",
}


def _fold_plural(word: str) -> str:
    if word in _IRREGULAR_PLURALS:
        return _IRREGULAR_PLURALS[word]
    if len(word) <= 2:
        return word
    if word.endswith("ies") and len(word) > 4:
        return f"{word[:-3]}y"
    if word.endswith("oes"):
        return word[:-2]
    if word.endswith(("ches", "shes", "sses", "xes", "zes")):
        return word[:-2]
    if word.endswith("ves"):
        return f"{word[:-3]}f"
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def _significant_words(text: Any) -> frozenset[str]:
    if not isinstance(text, str):
        return frozenset()
    words: set[str] = set()
    for token in _WORD_RE.findall(text.lower()):
        if token in _DROP_WORDS:
            continue
        folded = _fold_plural(token)
        if folded in _DROP_WORDS:
            continue
        words.add(folded)
    return frozenset(words)


def _get_field(obj: Any, name: str) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name)
    return getattr(obj, name, None)


def parse_have(text: str) -> list[str]:
    """Split pantry text on commas, semicolons, and newlines.

    Entries are stripped, lower-cased, blank entries and duplicates are
    dropped, and first-seen order is preserved.
    """
    if not isinstance(text, str) or not text:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for part in _SPLIT_RE.split(text):
        cleaned = " ".join(part.strip().lower().split())
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def clean_list(text: str) -> list[str]:
    """Return cleaned list entries from *text*.

    Entries are split on newlines, commas, and semicolons, lower-cased,
    whitespace-collapsed, de-duplicated with order kept, blank entries
    dropped, each cut to at most 60 characters, and capped at 300 entries.
    """
    if not isinstance(text, str) or not text:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for part in _SPLIT_RE.split(text):
        cleaned = " ".join(part.strip().lower().split())[:60]
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
        if len(result) >= 300:
            break
    return result


def effective_staples(saved: str | None) -> frozenset[str]:
    """Return the staples represented by a saved ``pantry_staples`` value.

    ``None`` (or a missing setting) means :data:`DEFAULT_STAPLES`, the
    single line ``"-"`` means an explicitly empty list, and any other
    value is cleaned with :func:`clean_list`.
    """
    if saved is None:
        return DEFAULT_STAPLES
    if not isinstance(saved, str):
        return DEFAULT_STAPLES
    if saved.strip() == "-":
        return frozenset()
    return frozenset(clean_list(saved))


def rank_recipes(
    have: Sequence[str],
    recipes: Iterable[Recipe],
    *,
    staples: frozenset[str] = DEFAULT_STAPLES,
) -> list[PantryMatch]:
    """Order recipes by how much of each recipe is already on hand.

    An ingredient is covered when the significant words of a have entry are
    a subset of the ingredient-name words, or vice versa. Staple ingredients
    are excluded from both ``total`` and ``missing``. Only recipes with at
    least one covered non-staple ingredient are returned, ordered by fewest
    missing ingredients, then highest have/total ratio, then title
    (case-insensitively), then recipe_id. This function never raises.
    """
    try:
        if have is None or recipes is None:
            return []

        have_entries: Iterable[Any] = [have] if isinstance(have, str) else have
        try:
            have_iterator = iter(have_entries)
        except TypeError:
            return []

        have_sets: list[frozenset[str]] = []
        seen_have_sets: set[frozenset[str]] = set()
        for entry in have_iterator:
            words = _significant_words(entry)
            if words and words not in seen_have_sets:
                seen_have_sets.add(words)
                have_sets.append(words)
        if not have_sets:
            return []

        staple_exact: set[str] = set()
        staple_word_sets: set[frozenset[str]] = set()
        if staples:
            staple_items: Iterable[Any] = (
                [staples] if isinstance(staples, str) else staples
            )
            try:
                staple_iterator = iter(staple_items)
            except TypeError:
                staple_iterator = iter(())
            for staple in staple_iterator:
                if not isinstance(staple, str):
                    continue
                exact = " ".join(staple.strip().lower().split())
                if exact:
                    staple_exact.add(exact)
                staple_words = _significant_words(staple)
                if staple_words:
                    staple_word_sets.add(staple_words)

        try:
            recipe_iterator = iter(recipes)
        except TypeError:
            return []

        matches: list[PantryMatch] = []
        for recipe in recipe_iterator:
            try:
                ingredients = _get_field(recipe, "ingredients")
                if ingredients is None:
                    continue
                if isinstance(ingredients, (str, Mapping)):
                    ingredients = [ingredients]

                total = 0
                have_count = 0
                missing: list[str] = []
                for ingredient in ingredients:
                    if isinstance(ingredient, str):
                        raw_name: Any = ingredient
                    elif isinstance(ingredient, Mapping):
                        raw_name = ingredient.get("name")
                    else:
                        raw_name = getattr(ingredient, "name", None)
                    if raw_name is None:
                        continue
                    name = str(raw_name).strip()
                    if not name:
                        continue

                    exact_name = " ".join(name.lower().split())
                    words = _significant_words(name)
                    if exact_name in staple_exact or (
                        words
                        and any(
                            words <= staple_words or staple_words <= words
                            for staple_words in staple_word_sets
                        )
                    ):
                        continue

                    total += 1
                    covered = bool(words) and any(
                        words <= have_words or have_words <= words
                        for have_words in have_sets
                    )
                    if covered:
                        have_count += 1
                    else:
                        missing.append(name)

                if total == 0 or have_count < 1:
                    continue

                title_value = _get_field(recipe, "title")
                recipe_id_value = _get_field(recipe, "recipe_id")
                matches.append(
                    PantryMatch(
                        recipe_id=(
                            "" if recipe_id_value is None else str(recipe_id_value)
                        ),
                        title="" if title_value is None else str(title_value),
                        have=have_count,
                        total=total,
                        missing=tuple(missing),
                    )
                )
            except Exception:
                continue

        matches.sort(
            key=lambda match: (
                len(match.missing),
                -(match.have / match.total),
                title_key(match.title),
                match.recipe_id,
            )
        )
        return matches
    except Exception:
        return []
