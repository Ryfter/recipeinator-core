"""Copy-paste AI prompt builders with allowlist filtering and name redaction."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
import re

from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.scale import factor_text, scale_recipe
from recipeinator.sous_vide import prompt_guidance

METHODS: dict[str, str] = {
    "slow-cooker": "Slow cooker",
    "instant-pot": "Instant Pot",
    "smoker": "Smoker",
    "grill": "Grill",
    "sous-vide": "Sous vide",
    "air-fryer": "Air fryer",
}

PROMPT_INFO_FIELDS: tuple[str, ...] = (
    "Servings",
    "Prep time",
    "Cook time",
    "Total time",
    "Category",
    "Cuisine",
    "Difficulty",
)

NAME_PLACEHOLDER = "[name]"

HONORIFICS: frozenset[str] = frozenset(
    {
        "aunt",
        "auntie",
        "uncle",
        "grandma",
        "grandpa",
        "granny",
        "gramma",
        "nana",
        "nanna",
        "papa",
        "pop",
        "mom",
        "mum",
        "mother",
        "dad",
        "father",
        "grandmother",
        "grandfather",
        "mrs",
        "miss",
        "sister",
        "brother",
        "cousin",
        "family",
        "friend",
        "the",
        "and",
        "chef",
        "kitchen",
    }
)

_PRIVATE_INFO_FIELDS: tuple[str, ...] = (
    "Shared by",
    "Family",
    "Friend of",
    "Creator",
)

_NAME_WORD_RE = re.compile(r"[^\W\d_]{3,}", re.UNICODE)

_METHOD_GUIDANCE: dict[str, str] = {
    "slow-cooker": (
        "Account for minimal evaporation in a slow cooker (reduce added liquid if needed), "
        "specify LOW or HIGH heat and cook time, layer dense vegetables on the bottom, "
        "and note target safe internal temperatures for any meat."
    ),
    "instant-pot": (
        "Ensure there is enough thin liquid to reach pressure (minimum liquid for the pot, "
        "typically at least 1 cup for a 6-quart cooker), avoid scorching dairy or thickeners "
        "under pressure, specify pressure level and cook time, and state natural release vs "
        "quick release timing."
    ),
    "smoker": (
        "Specify smoker temperature, wood choice if helpful, any wrapping or resting steps, "
        "and target internal temperatures for safe doneness."
    ),
    "grill": (
        "Specify direct vs indirect heat zones, grill preheating, approximate timing per side, "
        "and target internal temperatures for safe doneness."
    ),
    "air-fryer": (
        "Adjust oven temperature and time for convection airflow, note preheating if needed, "
        "and specify cooking in single-layer basket batches without overcrowding."
    ),
}

_REPLY_FORMAT_INSTRUCTIONS = """\
Reply format:
Return one complete recipe in exactly this Markdown format inside one fenced code block marked ```markdown:
- `# Title`
- `## Recipe Info` with a `| Field | Value |` table, `Recipe ID` set to `variant`, and only the fields `Servings`, `Prep time`, `Cook time`, `Total time`, and `Difficulty` (omit any blank row)
- `## Ingredient List` with the header `| Amount | Unit | Ingredient | Preparation |` and separator `|---:|---|---|---|` (`### label` sub-recipe groups are allowed)
- `## Instructions` as a numbered list (`### label` sub-recipe groups are allowed)
- `## Notes` starting with `Changes from the original:` listing every change you made
Put no other text inside the fenced code block."""


@dataclass(frozen=True)
class Prompt:
    kind: str  # "convert" | "smart-scale" | "altitude"
    text: str
    redactions: int  # name replacements made in the recipe text


def redaction_terms(
    recipe: Recipe,
    private_names: Iterable[str] = (),
    *,
    include_creator: bool = True,
) -> list[str]:
    """Return deduplicated redaction terms (longest-first) for a recipe."""
    raw_values: list[str] = []
    for name in private_names:
        if name and name.strip():
            raw_values.append(name.strip())
    fields = (
        _PRIVATE_INFO_FIELDS
        if include_creator
        else ("Shared by", "Family", "Friend of")
    )
    for field in fields:
        val = recipe.info.get(field)
        if val and val.strip():
            raw_values.append(val.strip())

    terms_by_cf: dict[str, str] = {}
    for val in raw_values:
        cf = val.casefold()
        if cf not in HONORIFICS and cf not in terms_by_cf:
            terms_by_cf[cf] = val
        for word in _NAME_WORD_RE.findall(val):
            wcf = word.casefold()
            if wcf not in HONORIFICS and wcf not in terms_by_cf:
                terms_by_cf[wcf] = word

    return sorted(terms_by_cf.values(), key=lambda t: (-len(t), t.casefold()))


def redaction_pattern(terms: Iterable[str]) -> re.Pattern[str] | None:
    """Compile a case-insensitive whole-word redaction regex for terms, or None."""
    terms_by_cf: dict[str, str] = {}
    for term in terms:
        if term and term.strip():
            cleaned = term.strip()
            cf = cleaned.casefold()
            if cf not in terms_by_cf:
                terms_by_cf[cf] = cleaned

    if not terms_by_cf:
        return None

    sorted_terms = sorted(
        terms_by_cf.values(), key=lambda t: (-len(t), t.casefold())
    )
    joined = "|".join(re.escape(term) for term in sorted_terms)
    return re.compile(rf"(?<!\w)(?:{joined})(?!\w)", re.IGNORECASE)


def _build_redaction_pattern(
    recipe: Recipe, private_names: Iterable[str]
) -> re.Pattern[str] | None:
    return redaction_pattern(
        redaction_terms(recipe, private_names, include_creator=True)
    )


def _redact_recipe(
    recipe: Recipe, private_names: Iterable[str] = ()
) -> tuple[Recipe, str, int]:
    pattern = _build_redaction_pattern(recipe, private_names)
    total_redactions = 0

    def _redact(text: str) -> str:
        nonlocal total_redactions
        if pattern is None or not text:
            return text
        replaced, count = pattern.subn(NAME_PLACEHOLDER, text)
        total_redactions += count
        return replaced

    def _redact_opt(text: str | None) -> str | None:
        if text is None:
            return None
        return _redact(text)

    title = _redact(recipe.title)

    info: dict[str, str] = {"Recipe ID": "original"}
    for field in PROMPT_INFO_FIELDS:
        val = recipe.info.get(field)
        if val is not None and val.strip():
            info[field] = _redact(val.strip())

    ingredients = [
        Ingredient(
            amount=_redact_opt(ing.amount),
            unit=_redact_opt(ing.unit),
            name=_redact(ing.name),
            preparation=_redact_opt(ing.preparation),
        )
        for ing in recipe.ingredients
    ]
    ingredient_groups = {
        idx: _redact(label) for idx, label in recipe.ingredient_groups.items()
    }
    instructions = [_redact(step) for step in recipe.instructions]
    instruction_groups = {
        idx: _redact(label) for idx, label in recipe.instruction_groups.items()
    }

    safe_recipe = Recipe(
        title=title,
        recipe_id="original",
        info=info,
        ingredients=ingredients,
        instructions=instructions,
        story=None,
        picture=None,
        notes=None,
        source_note=None,
        ingredient_groups=ingredient_groups,
        instruction_groups=instruction_groups,
    )
    return safe_recipe, render_markdown(safe_recipe), total_redactions


def recipe_for_prompt(
    recipe: Recipe, private_names: Iterable[str] = ()
) -> tuple[str, int]:
    """Build allowlisted, name-redacted canonical Markdown for an AI prompt."""
    _, markdown, redactions = _redact_recipe(recipe, private_names)
    return markdown, redactions


def tidy_import_prompt(
    raw_text: str, private_names: Iterable[str] = ()
) -> Prompt:
    """Build a redacted copy-paste prompt for canonicalizing imported text."""
    placeholder = Recipe(title="", recipe_id="")
    pattern = redaction_pattern(redaction_terms(placeholder, private_names))
    if pattern is None:
        safe_text = raw_text
        redactions = 0
    else:
        safe_text, redactions = pattern.subn(NAME_PLACEHOLDER, raw_text)

    import_format = _REPLY_FORMAT_INSTRUCTIONS.replace(
        "`Recipe ID` set to `variant`",
        "`Recipe ID` set to a lowercase hyphenated ID based on the title",
    ).replace(
        "- `## Notes` starting with `Changes from the original:` listing every change you made",
        "- an optional `## Notes` section only when the source contains notes",
    )
    parts = [
        "Rewrite the pasted recipe text into Recipeinator's canonical Markdown format.",
        (
            "Do not add, remove, substitute, or change any ingredient. "
            "Keep every amount exactly as written, including fractions and units. "
            "Keep all instructions faithful to the source; reorganize and format only."
        ),
        (
            "If the source is ambiguous, preserve its wording instead of guessing. "
            "Do not include commentary outside the fenced recipe block."
        ),
        import_format,
        "Source recipe text:\n\n" + safe_text.rstrip("\n"),
    ]
    return Prompt(
        kind="tidy-import",
        text="\n\n".join(parts) + "\n",
        redactions=redactions,
    )


def conversion_prompt(
    recipe: Recipe,
    method: str,
    *,
    recommend: bool = False,
    thickness: str | None = None,
    protein: str | None = None,
    private_names: Iterable[str] = (),
) -> Prompt:
    """Build a copy-paste prompt to convert recipe to another cooking method."""
    if method not in METHODS:
        raise ValueError(f"Unknown cooking method: {method!r}")

    thickness_clean: str | None = None
    if method == "sous-vide":
        if thickness is None or not str(thickness).strip():
            raise ValueError("Sous vide conversion requires thickness in inches.")
        thickness_clean = str(thickness).strip()

    method_label = METHODS[method]
    recipe_md, redactions = recipe_for_prompt(recipe, private_names)

    parts: list[str] = [
        f"Convert the recipe below for a {method_label}.",
        (
            f"Adjust cooking times, temperatures, liquid amounts, and the order of steps "
            f"as needed for the {method_label}."
        ),
    ]

    if method == "sous-vide":
        parts.append(prompt_guidance(thickness_clean or "", protein))
    else:
        parts.append(_METHOD_GUIDANCE[method])

    parts.append(
        "Keep every ingredient and amount unless the new method truly needs a change, "
        "and list every change you make in the `## Notes` section starting with "
        "`Changes from the original:`."
    )

    if recommend:
        parts.append(
            f"Before the fenced recipe block, include a short section headed "
            f"`Recommendation` (one short paragraph) saying whether a different cooking "
            f"method would suit this dish better and why. Then still convert the recipe "
            f"to the requested method ({method_label}) in the fenced code block."
        )

    parts.append(_REPLY_FORMAT_INSTRUCTIONS)
    parts.append("Original recipe:\n\n" + recipe_md.rstrip("\n"))

    return Prompt(kind="convert", text="\n\n".join(parts) + "\n", redactions=redactions)


def smart_scale_prompt(
    recipe: Recipe,
    factor: Fraction,
    *,
    private_names: Iterable[str] = (),
) -> Prompt:
    """Build a copy-paste prompt to tune non-linear parts of an arithmetically scaled recipe."""
    if not isinstance(factor, Fraction):
        factor = Fraction(factor)
    if factor <= 0:
        raise ValueError(f"Scale factor must be positive (got {factor}).")

    scaled = scale_recipe(recipe, factor)
    safe_recipe, recipe_md, redactions = _redact_recipe(
        scaled.recipe, private_names
    )
    f_text = factor_text(factor)

    parts: list[str] = [
        (
            f"The recipe below has already been scaled ×{f_text} arithmetically by the app. "
            f"Adjust only what does not scale linearly: cooking times, pan or pot size, "
            f"seasoning, leavening, and liquid loss."
        ),
        (
            "Keep every ingredient and amount from the scaled recipe unless the new batch "
            "size truly needs a change, and list every change you make in the `## Notes` "
            "section starting with `Changes from the original:`."
        ),
    ]

    if scaled.unscalable:
        names = ", ".join(safe_recipe.ingredients[i].name for i in scaled.unscalable)
        parts.append(f"The app could not scale these amounts: {names}.")

    parts.append(_REPLY_FORMAT_INSTRUCTIONS)
    parts.append("Scaled recipe:\n\n" + recipe_md.rstrip("\n"))

    return Prompt(
        kind="smart-scale", text="\n\n".join(parts) + "\n", redactions=redactions
    )


def altitude_prompt(
    recipe: Recipe,
    elevation_ft: int,
    *,
    private_names: Iterable[str] = (),
) -> Prompt:
    """Build a copy-paste prompt to adjust a recipe for elevation in feet."""
    if (
        isinstance(elevation_ft, bool)
        or not isinstance(elevation_ft, int)
        or not (0 <= elevation_ft <= 15000)
    ):
        raise ValueError(
            f"Elevation must be an integer between 0 and 15,000 feet (got {elevation_ft!r})."
        )

    recipe_md, redactions = recipe_for_prompt(recipe, private_names)

    parts: list[str] = [
        f"Adjust the recipe below for cooking at an elevation of {elevation_ft:,} feet.",
        (
            "Account for altitude effects where relevant: lower boiling point and longer "
            "simmering or braising times, baking adjustments (leavening, sugar, liquid, "
            "and oven temperature), and pressure-cooking time (about 5% more per 1,000 ft "
            "above 2,000 ft as a rough rule)."
        ),
        (
            "Label the adjusted recipe clearly as a starting point and remind the cook to "
            "check doneness early and rely on texture or internal temperature rather than "
            "the clock alone."
        ),
        (
            "Keep every ingredient and amount unless the altitude truly needs a change, "
            "and list every change you make in the `## Notes` section starting with "
            "`Changes from the original:`."
        ),
        _REPLY_FORMAT_INSTRUCTIONS,
        "Original recipe:\n\n" + recipe_md.rstrip("\n"),
    ]

    return Prompt(
        kind="altitude", text="\n\n".join(parts) + "\n", redactions=redactions
    )
