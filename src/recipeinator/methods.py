"""Cooking methods: a fixed list stored as ordinary entries in a recipe's Tags.

A method is just a tag spelled the one way this list spells it ('Pressure cooker', never
'instapot'), so the existing tag filter finds it. Guessing uses written rules only, no AI:

- the aliases below, as whole words, in the title, steps, ingredient names and tags;
- 'Oven' only when a step preheats (and names no other appliance), or bakes or roasts
  at an oven temperature;
- 'Stovetop' only for skillet, saute, simmer or boil when nothing else was found;
- never more than three methods, and never for a recipe that already has one (the
  owner has chosen). Guessing only ever adds tags; it never removes or changes one.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterable
from typing import Any

from recipeinator.format import parse_markdown, render_markdown

METHODS: tuple[str, ...] = (
    "Sous vide", "Grill", "Smoker", "Pressure cooker", "Slow cooker", "Air fryer",
    "Oven", "Stovetop", "Deep fry", "No cook", "Microwave",
)
MAX_METHODS = 3

# Spellings that mean a method. Words in a phrase may be split by spaces or a hyphen.
ALIASES: dict[str, tuple[str, ...]] = {
    "Sous vide": ("sous vide",),
    "Grill": ("grill", "grills", "grilling", "grilled", "bbq", "barbecue", "barbecued", "barbeque"),
    "Smoker": ("smoker", "smoke", "smoked", "smoking"),
    "Pressure cooker": (
        "instant pot", "instapot", "pressure cooker", "pressure cook", "pressure cooked",
        "pressure cooking",
    ),
    "Slow cooker": ("crock pot", "crockpot", "slow cooker", "slow cook", "slow cooked", "slow cooking"),
    "Air fryer": ("air fry", "air fryer", "air fried", "air frying"),
    "Deep fry": ("deep fry", "deep fryer", "deep fried", "deep frying"),
    "No cook": ("no cook",),
    "Microwave": ("microwave", "microwaved", "microwaving"),
}

_LOOKUP: dict[str, str] = {
    **{" ".join(alias.split()): method for method, aliases in ALIASES.items() for alias in aliases},
    **{method.casefold(): method for method in METHODS},
}


def _phrase(words: str) -> str:
    return r"[\s\-]+".join(re.escape(w) for w in words.split())


def _alias_re(aliases: Iterable[str]) -> re.Pattern[str]:
    ordered = sorted(aliases, key=len, reverse=True)
    return re.compile(r"(?<![\w])(?:" + "|".join(_phrase(a) for a in ordered) + r")(?![\w])", re.I)


_ALIAS_RES: dict[str, re.Pattern[str]] = {m: _alias_re(a) for m, a in ALIASES.items()}

# Phrases that use a method word without meaning the method.
_NOT_SMOKER_RE = re.compile(
    r"liquid[\s\-]+smoke|smoke[\s\-]+point|smoking[\s\-]+(?:point|hot)"
    r"|(?:until|till|almost|just|nearly|lightly|barely|starts?|begins?|begins?\s+to|starting\s+to)"
    r"\s+(?:to\s+)?smok(?:e|es|ing)"
    r"|smoked[\s\-]+(?:paprika|salt|salmon|trout|sausages?|ham|bacon|turkey|cheese|gouda|cheddar"
    r"|provolone|mozzarella|almonds?|oysters?|kielbasa|pepper|chipotle)",
    re.I,
)
_NOT_GRILL_RE = re.compile(r"grilled[\s\-]+cheese", re.I)

_PREHEAT_RE = re.compile(r"\bpre[\s\-]?heat", re.I)
_OTHER_APPLIANCE_RE = re.compile(
    r"\b(?:grill|grill pan|griddle|smoker|air[\s\-]+fryer|skillet|pan|pot|wok|water[\s\-]+bath"
    r"|sous[\s\-]+vide|pressure|slow[\s\-]+cooker|fryer|oil|broiler|waffle|toaster)\b",
    re.I,
)
_OVEN_WORD_RE = re.compile(r"\boven\b", re.I)
_BAKE_ROAST_RE = re.compile(r"\b(?:bake|baked|bakes|baking|roast|roasted|roasts|roasting)\b", re.I)
_TEMP_RE = re.compile(
    r"\b(\d{3})\s*(?:°|º|degrees?|deg\.?)?\s*([FC])\b|\b(\d{3})\s*(?:°|º)|\b(\d{3})\s+degrees?\b"
    r"|\bgas\s+mark\s+\d",
    re.I,
)
_STOVETOP_RE = re.compile(
    r"\b(?:skillet|saute|sautee|sauteed|sauteing|sauté|sautéed|sautéing|simmer|simmers|simmered"
    r"|simmering|boil|boils|boiled|boiling)\b",
    re.I,
)


def canonical(tag: str) -> str | None:
    """The method a tag or alias names ('instapot' -> 'Pressure cooker'), or None."""
    key = " ".join(str(tag).replace("-", " ").casefold().split())
    return _LOOKUP.get(key)


def split_tags(raw: str | None) -> list[str]:
    return [part.strip() for part in (raw or "").split(",") if part.strip()]


def methods_in_tags(raw: str | None) -> list[str]:
    """The tags that are exactly a method's name (any case), as written in the Tags field."""
    folded = {m.casefold() for m in METHODS}
    return [t for t in split_tags(raw) if t.casefold() in folded]


def _oven_temperature(text: str) -> bool:
    for match in _TEMP_RE.finditer(text):
        if match.group(0).casefold().startswith("gas"):
            return True
        number = match.group(1) or match.group(3) or match.group(4)
        scale = (match.group(2) or "F").upper()
        value = int(number)
        if scale == "C" and 120 <= value <= 290:
            return True
        if scale == "F" and 250 <= value <= 550:
            return True
    return False


def _uses_oven(steps: list[str]) -> bool:
    for step in steps:
        if _PREHEAT_RE.search(step):
            if _OVEN_WORD_RE.search(step) or not _OTHER_APPLIANCE_RE.search(step):
                return True
        if _BAKE_ROAST_RE.search(step) and _oven_temperature(step):
            return True
    return False


def _found(method: str, text: str, *, ingredient: bool = False) -> bool:
    if method == "Smoker":
        if ingredient:  # 'smoked paprika', 'liquid smoke': a product, not a way of cooking
            return False
        text = _NOT_SMOKER_RE.sub(" ", text)
    if method == "Grill":
        text = _NOT_GRILL_RE.sub(" ", text)
    return bool(_ALIAS_RES[method].search(text))


def _ingredient_name(ingredient: Any) -> str:
    name = ingredient.get("name") if isinstance(ingredient, dict) else getattr(ingredient, "name", "")
    return str(name or "")


def guess_methods(recipe: Any) -> list[str]:
    """The methods the recipe's words point at, in list order, at most three. Rules only."""
    title = str(getattr(recipe, "title", "") or "")
    steps = [str(s) for s in (getattr(recipe, "instructions", None) or [])]
    info = getattr(recipe, "info", None) or {}
    tags = ", ".join(t for t in split_tags(info.get("Tags")) if canonical(t))
    ingredients = [_ingredient_name(i) for i in (getattr(recipe, "ingredients", None) or [])]
    words = "\n".join([title, *steps, tags])
    found: set[str] = set()
    for method in ALIASES:
        if _found(method, words) or any(_found(method, n, ingredient=True) for n in ingredients):
            found.add(method)
    if info.get("Variant", "").strip() == "Sous vide":
        found.add("Sous vide")
    if _uses_oven(steps):
        found.add("Oven")
    if not found and any(_STOVETOP_RE.search(s) for s in steps):
        found.add("Stovetop")
    return [m for m in METHODS if m in found][:MAX_METHODS]


def methods_to_add(recipe: Any) -> list[str]:
    """What guessing would add: nothing when the recipe already has a method tag."""
    info = getattr(recipe, "info", None) or {}
    if methods_in_tags(info.get("Tags")):
        return []
    have = {t.casefold() for t in split_tags(info.get("Tags"))}
    return [m for m in guess_methods(recipe) if m.casefold() not in have]


def with_added_tags(raw: str | None, additions: Iterable[str]) -> str:
    """The Tags value with additions appended; existing tags are kept as written."""
    tags = split_tags(raw)
    seen = {t.casefold() for t in tags}
    for tag in additions:
        if tag.casefold() not in seen:
            tags.append(tag)
            seen.add(tag.casefold())
    return ", ".join(tags)


def with_guessed_methods(markdown: str) -> str:
    """The recipe Markdown with guessed method tags added (none when it already has one)."""
    try:
        recipe = parse_markdown(markdown)
    except ValueError:
        return markdown
    additions = methods_to_add(recipe)
    if not additions:
        return markdown
    tags = with_added_tags(recipe.info.get("Tags"), additions)
    try:
        return render_markdown(dataclasses.replace(recipe, info={**recipe.info, "Tags": tags}))
    except ValueError:
        return markdown


def edit_method_tags(submitted: str | None, stored: str | None, checked: Iterable[str]) -> str:
    """The Tags value after the Details form's method boxes.

    ``submitted`` is the Tags text the form sent, ``stored`` what the recipe had. A ticked
    method is added; an unticked one is removed only if the recipe had it (so it was shown
    ticked). Every other tag, and a method typed into the text box, is left as written.
    """
    ticked = {canonical(c) for c in checked} - {None}
    had = {m.casefold() for m in methods_in_tags(stored)}
    kept = [
        t for t in split_tags(submitted)
        if not (t.casefold() in had and canonical(t) not in ticked)
    ]
    return with_added_tags(", ".join(kept), [m for m in METHODS if m in ticked])


def plan_library(recipes: Iterable[Any]) -> dict[str, list[tuple[str, str]]]:
    """For each method, the (recipe_id, title) pairs guessing would tag; methods in list order."""
    plan: dict[str, list[tuple[str, str]]] = {m: [] for m in METHODS}
    for recipe in recipes:
        for method in methods_to_add(recipe):
            plan[method].append((str(getattr(recipe, "recipe_id", "")), str(getattr(recipe, "title", ""))))
    return {m: rows for m, rows in plan.items() if rows}
