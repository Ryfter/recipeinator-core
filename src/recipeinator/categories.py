"""Guess an imported recipe's Category from its title, using only categories already in the library.

No new category is ever made up: the vocabulary is the list of categories the owner's
recipes already use. A title word matches a category by name ('Soup' for 'Tomato Soup')
or through a small group of kindred words ('Clam Chowder' is a soup). When the title
points at more than one category, no guess is made.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterable

from recipeinator.format import parse_markdown, render_markdown

# Kindred words: a title word in a group matches a library category named by any word of it.
_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"soup", "chowder", "stew", "bisque", "broth", "gumbo", "chili", "consomme"}),
    frozenset({"salad", "slaw", "coleslaw"}),
    frozenset({"bread", "loaf", "roll", "bun", "muffin", "biscuit", "scone", "focaccia", "bagel"}),
    frozenset({
        "dessert", "cake", "cupcake", "pie", "cookie", "brownie", "pudding", "cobbler", "crisp",
        "tart", "fudge", "candy", "cheesecake", "torte", "sweet",
    }),
    frozenset({"appetizer", "dip", "starter", "snack", "spread"}),
    frozenset({"breakfast", "pancake", "waffle", "omelet", "omelette", "granola", "frittata"}),
    frozenset({"drink", "beverage", "punch", "smoothie", "lemonade", "cocktail", "tea"}),
    frozenset({"sauce", "gravy", "dressing", "marinade", "salsa", "relish"}),
    frozenset({"casserole", "bake", "hotdish"}),
)
# Words too general to name a category on their own ('Main Dishes', 'Side Dishes').
_GENERIC = frozenset({"dish", "main", "side", "recipe", "food", "other", "misc", "and", "the", "of", "a", "my"})
_WORD_RE = re.compile(r"[a-z]+")


def _singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("ches", "shes", "sses", "xes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def _words(text: str) -> set[str]:
    return {_singular(w) for w in _WORD_RE.findall(text.casefold())} - _GENERIC


_GROUP_WORDS: tuple[frozenset[str], ...] = tuple(frozenset(_singular(w) for w in g) for g in _GROUPS)


def infer_category(title: str, vocabulary: Iterable[str]) -> str | None:
    """The one library category the title points at, or None."""
    title_words = _words(title)
    if not title_words:
        return None
    named: dict[str, set[str]] = {}
    for category in vocabulary:
        clean = " ".join(str(category).split())
        if clean and clean.casefold() not in {c.casefold() for c in named}:
            named[clean] = _words(clean)
    direct = {c for c, words in named.items() if words & title_words}
    if direct:
        return next(iter(direct)) if len(direct) == 1 else None
    kindred: set[str] = set()
    for group in _GROUP_WORDS:
        if group & title_words:
            kindred.update(c for c, words in named.items() if words & group)
    return next(iter(kindred)) if len(kindred) == 1 else None


def with_inferred_category(markdown: str, vocabulary: Iterable[str]) -> str:
    """The recipe Markdown with a Category guessed from its title when it has none."""
    try:
        recipe = parse_markdown(markdown)
    except ValueError:
        return markdown
    if recipe.info.get("Category", "").strip():
        return markdown
    category = infer_category(recipe.title, vocabulary)
    if category is None:
        return markdown
    try:
        return render_markdown(dataclasses.replace(recipe, info={**recipe.info, "Category": category}))
    except ValueError:
        return markdown
