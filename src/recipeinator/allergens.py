"""Pure allergen matching for recipe ingredient names."""

from __future__ import annotations

from dataclasses import dataclass
import re


FAMILIES: dict[str, tuple[str, ...]] = {
    "milk": (
        "milk", "butter", "cream", "cheese", "parmesan", "yogurt", "yoghurt",
        "whey", "casein", "ghee", "buttermilk", "sour cream", "half and half",
        "cream cheese", "ice cream", "mozzarella", "cheddar", "feta", "brie",
        "gouda", "ricotta", "mascarpone", "custard", "dairy",
    ),
    "egg": (
        "egg", "mayonnaise", "mayo", "meringue", "aioli", "hollandaise",
        "egg white", "egg yolk", "custard",
    ),
    "peanut": ("peanut", "peanut butter", "satay", "groundnut", "nut"),
    "tree nut": (
        "tree nut", "nut", "almond", "walnut", "pecan", "cashew", "pistachio",
        "hazelnut", "macadamia", "pine nut", "marzipan", "praline", "pesto",
        "chestnut", "brazil nut",
    ),
    "wheat/gluten": (
        "wheat", "gluten", "flour", "bread", "breadcrumb", "pasta", "noodle",
        "soy sauce", "barley", "rye", "cracker", "couscous", "seitan",
        "spaghetti", "macaroni", "baguette", "croissant", "pretzel", "biscuit",
        "pita", "naan",
    ),
    "soy": (
        "soy", "soya", "soybean", "tofu", "edamame", "miso", "tempeh",
        "soy sauce", "soy milk", "soy flour",
    ),
    "fish": (
        "fish", "seafood", "anchovy", "salmon", "tuna", "cod",
        "worcestershire", "fish sauce", "caesar dressing", "sardine",
        "mackerel", "herring", "trout", "tilapia", "halibut", "hake", "sole",
    ),
    "shellfish": (
        "shellfish", "seafood", "shrimp", "prawn", "crab", "lobster", "clam",
        "mussel", "oyster", "scallop", "crawfish", "squid", "crayfish",
        "langoustine",
    ),
    "sesame": ("sesame", "tahini", "hummus", "sesame oil", "sesame seed"),
}

PACKAGED: tuple[str, ...] = (
    "sauce", "broth", "stock", "bouillon", "seasoning", "mix", "dressing",
    "soup", "sausage", "chocolate", "margarine", "spread", "marinade",
    "paste", "can", "canned", "store-bought", "packaged", "prepared",
)

ALIASES: dict[str, tuple[str, ...]] = {
    "dairy": ("milk",),
    "milk": ("milk",),
    "egg": ("egg",),
    "eggs": ("egg",),
    "peanut": ("peanut",),
    "peanuts": ("peanut",),
    "tree nut": ("tree nut",),
    "tree nuts": ("tree nut",),
    "nut": ("tree nut", "peanut"),
    "nuts": ("tree nut", "peanut"),
    "wheat": ("wheat/gluten",),
    "gluten": ("wheat/gluten",),
    "wheat/gluten": ("wheat/gluten",),
    "wheat gluten": ("wheat/gluten",),
    "soy": ("soy",),
    "soya": ("soy",),
    "fish": ("fish",),
    "shellfish": ("shellfish",),
    "shell fish": ("shellfish",),
    "seafood": ("fish", "shellfish"),
    "sesame": ("sesame",),
}

_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)


@dataclass(frozen=True)
class Hit:
    ingredient: str
    allergy: str
    matched: str

    def __getitem__(self, key: str) -> str:
        if key == "ingredient":
            return self.ingredient
        if key == "allergy":
            return self.allergy
        if key == "matched":
            return self.matched
        raise KeyError(key)

    def get(self, key: str, default: object = None) -> object:
        try:
            return self[key]
        except KeyError:
            return default

    def keys(self) -> tuple[str, ...]:
        return ("ingredient", "allergy", "matched")

    def items(self) -> tuple[tuple[str, str], ...]:
        return (
            ("ingredient", self.ingredient),
            ("allergy", self.allergy),
            ("matched", self.matched),
        )

    def values(self) -> tuple[str, str, str]:
        return (self.ingredient, self.allergy, self.matched)


@dataclass(frozen=True)
class Check:
    hits: tuple[Hit, ...] = ()
    unsure: tuple[str, ...] = ()

    def __getitem__(self, key: str) -> tuple[Hit, ...] | tuple[str, ...]:
        if key == "hits":
            return self.hits
        if key == "unsure":
            return self.unsure
        raise KeyError(key)

    def keys(self) -> tuple[str, str]:
        return ("hits", "unsure")


def _tokens(text: object) -> tuple[str, ...]:
    return tuple(_WORD_RE.findall(str(text).casefold()))


def _token_eq(left: str, right: str) -> bool:
    if left == right:
        return True
    if left + "s" == right or right + "s" == left:
        return True
    if left + "es" == right or right + "es" == left:
        return True
    if left.endswith("ies") and left[:-3] + "y" == right:
        return True
    if right.endswith("ies") and right[:-3] + "y" == left:
        return True
    return False


def _phrase_start(
    tokens: tuple[str, ...], phrase: tuple[str, ...], phrase_text: str = ""
) -> int:
    if not phrase or len(phrase) > len(tokens):
        return -1
    for start in range(len(tokens) - len(phrase) + 1):
        if phrase_text == "milk" and start > 0 and tokens[start - 1] in ("coconut", "almond"):
            continue
        if phrase_text == "butter" and start > 0 and tokens[start - 1] in ("cocoa", "peanut"):
            continue
        matched = True
        for offset in range(len(phrase)):
            if not _token_eq(tokens[start + offset], phrase[offset]):
                matched = False
                break
        if matched:
            return start
    return -1


def _term_order(term: str) -> tuple[int, int, str]:
    tokens = _tokens(term)
    return (-len(tokens), -len(term), term)


def _candidate_order(pair: tuple[str, tuple[str, ...]]) -> tuple[int, int, str]:
    term, tokens = pair
    return (-len(tokens), -len(term), term)


_PREPARED_FAMILIES: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {
    family: tuple((term, _tokens(term)) for term in sorted(terms, key=_term_order))
    for family, terms in FAMILIES.items()
}
_PREPARED_PACKAGED: tuple[tuple[str, tuple[str, ...]], ...] = tuple(
    (word, _tokens(word)) for word in PACKAGED
)


def _families_for(allergy: str) -> tuple[str, ...]:
    cleaned = " ".join(allergy.strip().casefold().split())
    if cleaned in FAMILIES:
        return (cleaned,)
    if cleaned in ALIASES:
        return ALIASES[cleaned]
    token_key = " ".join(_tokens(allergy))
    if token_key in FAMILIES:
        return (token_key,)
    if token_key in ALIASES:
        return ALIASES[token_key]
    return ()


def _ingredient_values(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    values: list[str] = []
    for item in value:
        text = str(item)
        if text.strip():
            values.append(text)
    return values


def _allergy_values(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        values: list[str] = []
        for part in re.split(r"[\n,;]+", value):
            clean = part.strip()
            if clean:
                values.append(clean)
        return values
    values = []
    for item in value:
        for part in str(item).splitlines():
            clean = part.strip()
            if clean:
                values.append(clean)
    return values


def check(ingredient_names: object, allergies: object) -> Check:
    ingredients = _ingredient_values(ingredient_names)
    allergy_list = _allergy_values(allergies)
    hits: list[Hit] = []
    hit_indexes: set[int] = set()

    for index, ingredient in enumerate(ingredients):
        tokens = _tokens(ingredient)
        if not tokens:
            continue
        for allergy in allergy_list:
            families = _families_for(allergy)
            matched = ""
            if families:
                candidates: list[tuple[str, tuple[str, ...]]] = []
                for family in families:
                    candidates.extend(_PREPARED_FAMILIES[family])
                candidates.sort(key=_candidate_order)
                for term, phrase in candidates:
                    if _phrase_start(tokens, phrase, term) >= 0:
                        matched = term
                        break
            else:
                phrase = _tokens(allergy)
                if phrase and _phrase_start(tokens, phrase, allergy.strip().casefold()) >= 0:
                    matched = allergy.strip()
            if matched:
                hits.append(Hit(ingredient, allergy, matched))
                hit_indexes.add(index)

    unsure: list[str] = []
    seen_unsure: set[str] = set()
    for index, ingredient in enumerate(ingredients):
        if index in hit_indexes or ingredient in seen_unsure:
            continue
        tokens = _tokens(ingredient)
        for _word, phrase in _PREPARED_PACKAGED:
            if _phrase_start(tokens, phrase) >= 0:
                unsure.append(ingredient)
                seen_unsure.add(ingredient)
                break

    return Check(tuple(hits), tuple(unsure))
