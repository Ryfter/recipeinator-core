"""Export and import Recipeinator share zip archives (schema.org Recipe JSON)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
import io
import json
import re
from typing import Any
import unicodedata
import zipfile
import zlib

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.private_flag import is_private_recipe
from recipeinator.media import (
    MAX_IMAGE_BYTES,
    MAX_PICTURES,
    MediaError,
    MediaStore,
    clean_image,
    is_managed_path,
)
from recipeinator.model import (
    INFO_FIELDS,
    SLUG_MAX,
    Ingredient,
    Recipe,
    recipe_pictures,
    slug_id,
)
from recipeinator.prompts import NAME_PLACEHOLDER, redaction_pattern, redaction_terms
from recipeinator.share_size import (
    SHARE_ZIP_LIMIT_BYTES,
    ExportReport,
    estimate_zip_size,
    over_limit_message,
)
from recipeinator.store import Store, StoreError, is_valid_recipe_id
from recipeinator.title_display import normalized_title_key, normalized_version_key
from recipeinator.validate import validate_markdown

EXTENSION_KEY = "recipeinatorExtension"
FORMAT_NAME = "recipeinator-share"
FORMAT_VERSION = 1
MAX_TEXT = 20_000
MAX_ITEMS = 500

_PERSONAL_SOURCE_TYPES: frozenset[str] = frozenset({"family", "friend"})
_PUBLIC_DROP_ALWAYS: frozenset[str] = frozenset(
    {"Family", "Friend of", "Shared by", "Import review", "Review", "Made", "Private"}
)
_PUBLIC_DROP_PERSONAL: frozenset[str] = frozenset(
    {"Creator", "Source", "Source relation"}
)
_VALID_CHOICES: frozenset[str] = frozenset({"skip", "keep", "replace"})

_HOURS_MINS_RE = re.compile(
    r"^\s*(\d+)\s+(?:hours?|hrs?)\s+(\d+)\s+(?:minutes?|mins?)\s*$",
    re.IGNORECASE,
)
_HOURS_RE = re.compile(r"^\s*(\d+)\s+(?:hours?|hrs?)\s*$", re.IGNORECASE)
_MINS_RE = re.compile(r"^\s*(\d+)\s+(?:minutes?|mins?)\s*$", re.IGNORECASE)

_ZIP_ERRORS = (
    zipfile.BadZipFile,
    OSError,
    EOFError,
    zlib.error,
    RuntimeError,
    NotImplementedError,
    ValueError,
)


class ShareError(ValueError):
    """Raised when a share zip archive as a whole is refused."""


@dataclass(frozen=True)
class ShareLimits:
    max_zip_bytes: int = SHARE_ZIP_LIMIT_BYTES
    max_entries: int = 2000
    max_entry_bytes: int = 1024 * 1024
    max_total_bytes: int = 64 * 1024 * 1024
    max_image_bytes: int = MAX_IMAGE_BYTES


DEFAULT_LIMITS = ShareLimits()


@dataclass(frozen=True)
class ImportItem:
    entry: str
    recipe_id: str | None
    title: str | None
    markdown: str | None
    problem: str | None
    pictures: tuple[tuple[str, bytes], ...] = ()
    picture_problems: tuple[str, ...] = ()


@dataclass(frozen=True)
class ImportBundle:
    public: bool
    items: tuple[ImportItem, ...]
    ignored: tuple[str, ...]


@dataclass
class ImportResult:
    added: list[str]
    replaced: list[str]
    kept_both: list[tuple[str, str]]
    skipped: list[str]
    failed: list[tuple[str, str]]
    pictures_added: int = 0
    picture_failures: list[tuple[str, str]] = field(default_factory=list)
    needs_version: list[str] = field(default_factory=list)

    @property
    def needs_a_version(self) -> list[str]:
        """Recipes added alongside a same-title recipe."""
        return self.needs_version

    @property
    def needs_versions(self) -> list[str]:
        """Alias for ``needs_version``."""
        return self.needs_version


def _to_iso_duration(raw: str | None) -> str | None:
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    m = _HOURS_MINS_RE.match(text)
    if m:
        hours = int(m.group(1))
        minutes = int(m.group(2))
        if hours == 0 and minutes == 0:
            return None
        parts = ["PT"]
        if hours > 0:
            parts.append(f"{hours}H")
        if minutes > 0:
            parts.append(f"{minutes}M")
        return "".join(parts)
    m = _HOURS_RE.match(text)
    if m:
        hours = int(m.group(1))
        return f"PT{hours}H" if hours > 0 else None
    m = _MINS_RE.match(text)
    if m:
        minutes = int(m.group(1))
        return f"PT{minutes}M" if minutes > 0 else None
    return None


def _clean_opt(val: str | None) -> str | None:
    if val is None:
        return None
    stripped = val.strip()
    return stripped if stripped else None


def _format_ingredient_string(ing: Ingredient) -> str:
    parts = [
        part.strip()
        for part in (ing.amount, ing.unit, ing.name)
        if part is not None and part.strip()
    ]
    base = " ".join(parts)
    prep = _clean_opt(ing.preparation)
    if prep is not None:
        return f"{base}, {prep}"
    return base


def _canonical_ext_info(info: Mapping[str, str]) -> dict[str, str]:
    known = set(INFO_FIELDS)
    result: dict[str, str] = {}
    for key in INFO_FIELDS:
        if key == "Recipe ID":
            continue
        raw = info.get(key)
        if raw is not None and raw.strip():
            result[key] = raw.strip()
    for key, raw in info.items():
        if key in known:
            continue
        if raw is not None and raw.strip():
            result[key] = raw.strip()
    version_raw = info.get("Version")
    if version_raw is not None and version_raw.strip():
        result["Version"] = version_raw.strip()
    return result


def _build_recipe_instructions(
    steps: list[str], groups: Mapping[int, str]
) -> list[dict[str, Any]]:
    if not groups:
        return [{"@type": "HowToStep", "text": step} for step in steps]
    ordered = sorted(groups.items(), key=lambda pair: pair[0])
    out: list[dict[str, Any]] = []
    first_start = ordered[0][0]
    for step in steps[:first_start]:
        out.append({"@type": "HowToStep", "text": step})
    for pos, (start, label) in enumerate(ordered):
        end = ordered[pos + 1][0] if pos + 1 < len(ordered) else len(steps)
        out.append(
            {
                "@type": "HowToSection",
                "name": label,
                "itemListElement": [
                    {"@type": "HowToStep", "text": step} for step in steps[start:end]
                ],
            }
        )
    return out


def recipe_to_json(
    recipe: Recipe, *, pictures: Sequence[str] = ()
) -> dict[str, Any]:
    """Serialize a Recipe to a schema.org Recipe dict with recipeinatorExtension."""
    validated_pictures: list[str] = []
    for pic_path in pictures:
        if not isinstance(pic_path, str) or not is_managed_path(
            pic_path, recipe.recipe_id
        ):
            raise ValueError(
                f"invalid picture path {pic_path!r} for recipe {recipe.recipe_id!r}"
            )
        validated_pictures.append(pic_path)

    doc: dict[str, Any] = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "identifier": recipe.recipe_id,
        "name": recipe.title,
    }

    story_clean = (
        recipe.story.strip("\n")
        if recipe.story is not None and recipe.story.strip()
        else None
    )
    if story_clean is not None:
        doc["description"] = story_clean

    for info_key, schema_key in (
        ("Servings", "recipeYield"),
        ("Category", "recipeCategory"),
        ("Cuisine", "recipeCuisine"),
        ("Tags", "keywords"),
    ):
        val = _clean_opt(recipe.info.get(info_key))
        if val is not None:
            doc[schema_key] = val

    for info_key, schema_key in (
        ("Prep time", "prepTime"),
        ("Cook time", "cookTime"),
        ("Total time", "totalTime"),
    ):
        iso = _to_iso_duration(recipe.info.get(info_key))
        if iso is not None:
            doc[schema_key] = iso

    source_type_cf = recipe.info.get("Source type", "").strip().casefold()
    creator = _clean_opt(recipe.info.get("Creator"))
    if creator is not None and source_type_cf not in _PERSONAL_SOURCE_TYPES:
        doc["author"] = {"@type": "Person", "name": creator}

    doc["recipeIngredient"] = [
        _format_ingredient_string(ing) for ing in recipe.ingredients
    ]
    doc["recipeInstructions"] = _build_recipe_instructions(
        recipe.instructions, recipe.instruction_groups
    )

    notes_clean = (
        recipe.notes.strip("\n")
        if recipe.notes is not None and recipe.notes.strip()
        else None
    )
    source_note_clean = (
        recipe.source_note.strip()
        if recipe.source_note is not None and recipe.source_note.strip()
        else None
    )

    ext: dict[str, Any] = {
        "version": FORMAT_VERSION,
        "info": _canonical_ext_info(recipe.info),
        "ingredients": [
            {
                "amount": _clean_opt(ing.amount),
                "unit": _clean_opt(ing.unit),
                "name": ing.name.strip(),
                "preparation": _clean_opt(ing.preparation),
            }
            for ing in recipe.ingredients
        ],
        "ingredientGroups": [
            {"start": start, "label": label}
            for start, label in sorted(
                recipe.ingredient_groups.items(), key=lambda pair: pair[0]
            )
        ],
        "story": story_clean,
        "notes": notes_clean,
        "sourceNote": source_note_clean,
    }
    if validated_pictures:
        ext["pictures"] = validated_pictures
    doc[EXTENSION_KEY] = ext
    return doc


def _check_str(
    val: object, field_name: str, *, allow_none: bool = False
) -> str | None:
    if val is None and allow_none:
        return None
    if not isinstance(val, str):
        raise ValueError(f"{field_name} must be a string")
    if len(val) > MAX_TEXT:
        raise ValueError(f"{field_name} exceeds maximum length of {MAX_TEXT}")
    return val


def recipe_from_json(data: object) -> Recipe:
    """Validate and deserialize a schema.org Recipe dict into a canonical Recipe."""
    if not isinstance(data, dict):
        raise ValueError("recipe JSON must be an object")

    if data.get("@type") != "Recipe":
        raise ValueError(f"expected @type 'Recipe', got {data.get('@type')!r}")

    ext = data.get(EXTENSION_KEY)
    if not isinstance(ext, dict):
        raise ValueError(f"missing or invalid {EXTENSION_KEY!r} object")

    version = ext.get("version")
    if isinstance(version, bool) or version != FORMAT_VERSION:
        raise ValueError(
            f"unsupported {EXTENSION_KEY} version {version!r} (expected {FORMAT_VERSION})"
        )

    identifier = data.get("identifier")
    if not isinstance(identifier, str):
        raise ValueError("identifier must be a string")
    if len(identifier) > SLUG_MAX or not is_valid_recipe_id(identifier):
        raise ValueError(
            f"invalid identifier {identifier!r} (must be a safe slug up to {SLUG_MAX} chars)"
        )

    title = _check_str(data.get("name"), "name")
    assert title is not None

    raw_instructions = data.get("recipeInstructions")
    if not isinstance(raw_instructions, list):
        raise ValueError("recipeInstructions must be a list")
    if len(raw_instructions) > MAX_ITEMS:
        raise ValueError(f"recipeInstructions exceeds maximum of {MAX_ITEMS} items")

    steps: list[str] = []
    instruction_groups: dict[int, str] = {}
    seen_section = False
    section_count = 0

    for entry in raw_instructions:
        if not isinstance(entry, dict):
            raise ValueError("each recipeInstructions entry must be an object")
        entry_type = entry.get("@type")
        if entry_type == "HowToStep":
            if seen_section:
                raise ValueError(
                    "HowToStep cannot follow HowToSection at top level of recipeInstructions"
                )
            step_text = _check_str(entry.get("text"), "instruction step text")
            assert step_text is not None
            steps.append(step_text)
            if len(steps) > MAX_ITEMS:
                raise ValueError(f"instructions exceed maximum of {MAX_ITEMS} steps")
        elif entry_type == "HowToSection":
            seen_section = True
            section_count += 1
            if section_count > MAX_ITEMS:
                raise ValueError(
                    f"instruction sections exceed maximum of {MAX_ITEMS} groups"
                )
            sec_name = _check_str(entry.get("name"), "instruction section name")
            assert sec_name is not None
            sec_items = entry.get("itemListElement")
            if not isinstance(sec_items, list) or len(sec_items) == 0:
                raise ValueError(
                    f"instruction section {sec_name!r} must contain at least one step"
                )
            if len(sec_items) > MAX_ITEMS:
                raise ValueError(
                    f"instruction section {sec_name!r} exceeds maximum of {MAX_ITEMS} steps"
                )
            instruction_groups[len(steps)] = sec_name
            for sub in sec_items:
                if not isinstance(sub, dict) or sub.get("@type") != "HowToStep":
                    raise ValueError(
                        "every item in HowToSection itemListElement must be a HowToStep"
                    )
                step_text = _check_str(sub.get("text"), "instruction step text")
                assert step_text is not None
                steps.append(step_text)
                if len(steps) > MAX_ITEMS:
                    raise ValueError(
                        f"instructions exceed maximum of {MAX_ITEMS} steps"
                    )
        else:
            raise ValueError(
                f"unsupported recipeInstructions entry @type {entry_type!r}"
            )

    raw_info = ext.get("info")
    if not isinstance(raw_info, dict):
        raise ValueError(f"{EXTENSION_KEY}.info must be an object")
    if len(raw_info) > MAX_ITEMS:
        raise ValueError(f"{EXTENSION_KEY}.info exceeds maximum of {MAX_ITEMS} entries")

    info: dict[str, str] = {"Recipe ID": identifier}
    for k, v in raw_info.items():
        key_str = _check_str(k, "info key")
        assert key_str is not None
        if key_str == "Recipe ID":
            continue
        val_str = _check_str(v, f"info[{key_str!r}]")
        assert val_str is not None
        info[key_str] = val_str

    raw_ingredients = ext.get("ingredients")
    if not isinstance(raw_ingredients, list):
        raise ValueError(f"{EXTENSION_KEY}.ingredients must be a list")
    if len(raw_ingredients) > MAX_ITEMS:
        raise ValueError(
            f"{EXTENSION_KEY}.ingredients exceeds maximum of {MAX_ITEMS} items"
        )

    ingredients: list[Ingredient] = []
    for idx, item in enumerate(raw_ingredients):
        if not isinstance(item, dict):
            raise ValueError(f"ingredient {idx} must be an object")
        amount = _check_str(
            item.get("amount"), f"ingredient {idx} amount", allow_none=True
        )
        unit = _check_str(
            item.get("unit"), f"ingredient {idx} unit", allow_none=True
        )
        ing_name = _check_str(
            item.get("name"), f"ingredient {idx} name", allow_none=False
        )
        assert ing_name is not None
        prep = _check_str(
            item.get("preparation"), f"ingredient {idx} preparation", allow_none=True
        )
        ingredients.append(
            Ingredient(amount=amount, unit=unit, name=ing_name, preparation=prep)
        )

    raw_ing_groups = ext.get("ingredientGroups", [])
    if not isinstance(raw_ing_groups, list):
        raise ValueError(f"{EXTENSION_KEY}.ingredientGroups must be a list")
    if len(raw_ing_groups) > MAX_ITEMS:
        raise ValueError(
            f"{EXTENSION_KEY}.ingredientGroups exceeds maximum of {MAX_ITEMS} groups"
        )

    ingredient_groups: dict[int, str] = {}
    for idx, grp in enumerate(raw_ing_groups):
        if not isinstance(grp, dict):
            raise ValueError(f"ingredientGroups[{idx}] must be an object")
        start = grp.get("start")
        if isinstance(start, bool) or not isinstance(start, int):
            raise ValueError(f"ingredientGroups[{idx}].start must be an int")
        if start < 0 or start >= len(ingredients):
            raise ValueError(
                f"ingredientGroups[{idx}].start ({start}) out of range for {len(ingredients)} ingredients"
            )
        if start in ingredient_groups:
            raise ValueError(f"duplicate ingredient group start {start}")
        label = _check_str(grp.get("label"), f"ingredientGroups[{idx}].label")
        assert label is not None
        ingredient_groups[start] = label

    story = _check_str(ext.get("story"), "story", allow_none=True)
    notes = _check_str(ext.get("notes"), "notes", allow_none=True)
    source_note = _check_str(ext.get("sourceNote"), "sourceNote", allow_none=True)

    recipe = Recipe(
        title=title,
        recipe_id=identifier,
        info=info,
        ingredients=ingredients,
        instructions=steps,
        story=story,
        picture=None,
        notes=notes,
        source_note=source_note,
        ingredient_groups=ingredient_groups,
        instruction_groups=instruction_groups,
    )

    canonical = render_markdown(recipe)
    problems = [
        problem
        for problem in validate_markdown(canonical)
        if not (
            problem.code == "UNKNOWN_FIELD" and "Private" in problem.message
        )
    ]
    if problems:
        summary = "; ".join(f"{p.code}: {p.message}" for p in problems)
        raise ValueError(f"recipe failed validation: {summary}")

    return parse_markdown(canonical)


def public_id(recipe_id: str, terms: Iterable[str]) -> str:
    """Strip tokens matching any private term (or term + 's') from a slug id."""
    drop: set[str] = set()
    for term in terms:
        cleaned = term.strip()
        if not cleaned:
            continue
        cf = cleaned.casefold()
        drop.add(cf)
        drop.add(f"{cf}s")
        folded = (
            unicodedata.normalize("NFKD", cleaned)
            .encode("ascii", "ignore")
            .decode()
        )
        folded = re.sub(r"['\u2019\"]", "", folded).casefold()
        if folded and folded not in drop:
            drop.add(folded)
            drop.add(f"{folded}s")

    kept = [tok for tok in recipe_id.split("-") if tok and tok.casefold() not in drop]
    return "-".join(kept) if kept else "recipe"


def _is_private_version(value: str, private_terms: Iterable[str]) -> bool:
    """True when *value* equals or contains a private name (case-insensitive)."""
    version_cf = value.strip().casefold()
    if not version_cf:
        return False
    for term in private_terms:
        if not isinstance(term, str):
            continue
        term_cf = term.strip().casefold()
        if not term_cf:
            continue
        start = version_cf.find(term_cf)
        while start != -1:
            end = start + len(term_cf)
            left_ok = start == 0 or not version_cf[start - 1].isalnum()
            if left_ok:
                if end == len(version_cf) or not version_cf[end].isalnum():
                    return True
                if version_cf[end] == "s" and (
                    end + 1 == len(version_cf)
                    or not version_cf[end + 1].isalnum()
                ):
                    return True
            start = version_cf.find(term_cf, start + 1)
    return False


def public_copy(recipe: Recipe, private_names: Iterable[str] = ()) -> Recipe:
    """Return a new Recipe stripped of personal fields and redacted for public sharing."""
    source_type_cf = recipe.info.get("Source type", "").strip().casefold()
    is_personal = source_type_cf in _PERSONAL_SOURCE_TYPES

    if private_names is None:
        private_name_list: list[str] = []
    else:
        private_name_list = [
            name
            for name in private_names
            if isinstance(name, str) and name.strip()
        ]

    raw_terms = redaction_terms(
        recipe, private_name_list, include_creator=is_personal
    )
    if raw_terms is None:
        terms: list[str] = []
    elif isinstance(raw_terms, str):
        terms = [raw_terms]
    else:
        terms = list(raw_terms)
    pattern = redaction_pattern(terms)

    version_private_terms: list[str] = []
    _seen_version_terms: set[str] = set()

    def _add_version_term(raw: object) -> None:
        if not isinstance(raw, str):
            return
        cleaned = raw.strip()
        if not cleaned:
            return
        folded = cleaned.casefold()
        if folded in _seen_version_terms:
            return
        _seen_version_terms.add(folded)
        version_private_terms.append(cleaned)

    for _private_name in private_name_list:
        _add_version_term(_private_name)
    for _term in terms:
        _add_version_term(_term)
    for _field in ("Shared by", "Family", "Friend of"):
        _add_version_term(recipe.info.get(_field))
    if is_personal:
        _add_version_term(recipe.info.get("Creator"))

    def _redact(text: str) -> str:
        if pattern is None or not text:
            return text
        return pattern.sub(NAME_PLACEHOLDER, text)

    def _redact_opt(text: str | None) -> str | None:
        if text is None:
            return None
        return _redact(text)

    new_id = public_id(recipe.recipe_id, terms)
    drop_fields = (
        _PUBLIC_DROP_ALWAYS | _PUBLIC_DROP_PERSONAL
        if is_personal
        else _PUBLIC_DROP_ALWAYS
    )

    new_info: dict[str, str] = {"Recipe ID": new_id}
    for key, val in recipe.info.items():
        if key == "Recipe ID" or key in drop_fields:
            continue
        if key == "Version" and (
            _is_private_version(val, version_private_terms)
            or (pattern is not None and pattern.search(val) is not None)
        ):
            continue
        if key == "Variant of":
            if val.strip():
                new_info[key] = public_id(val.strip(), terms)
            continue
        new_info[key] = _redact(val)

    new_ingredients = [
        Ingredient(
            amount=_redact_opt(ing.amount),
            unit=_redact_opt(ing.unit),
            name=_redact(ing.name),
            preparation=_redact_opt(ing.preparation),
        )
        for ing in recipe.ingredients
    ]
    new_ing_groups = {
        idx: _redact(label) for idx, label in recipe.ingredient_groups.items()
    }
    new_instructions = [_redact(step) for step in recipe.instructions]
    new_instr_groups = {
        idx: _redact(label) for idx, label in recipe.instruction_groups.items()
    }

    return Recipe(
        title=_redact(recipe.title),
        recipe_id=new_id,
        info=new_info,
        ingredients=new_ingredients,
        instructions=new_instructions,
        story=_redact_opt(recipe.story),
        picture=None,  # extra_pictures also defaults to empty; public copies drop pictures
        notes=_redact_opt(recipe.notes),
        source_note=_redact_opt(recipe.source_note),
        ingredient_groups=new_ing_groups,
        instruction_groups=new_instr_groups,
    )


def _collect_batch_private_names(
    recipes: Iterable[Recipe], extra: Iterable[str]
) -> list[str]:
    names: list[str] = [n for n in extra if n and n.strip()]
    for rec in recipes:
        for field in ("Shared by", "Family", "Friend of"):
            val = rec.info.get(field)
            if val and val.strip():
                names.append(val.strip())
        st_cf = rec.info.get("Source type", "").strip().casefold()
        if st_cf in _PERSONAL_SOURCE_TYPES:
            creator = rec.info.get("Creator")
            if creator and creator.strip():
                names.append(creator.strip())
    return names


def _export_zip_impl(
    recipes: Iterable[Recipe],
    *,
    public: bool = False,
    private_names: Iterable[str] = (),
    today: str | None = None,
    media: MediaStore | None = None,
    include_pictures: bool | None = None,
    limit_bytes: int = SHARE_ZIP_LIMIT_BYTES,
) -> tuple[bytes, int, int, bool]:
    """Build a share zip; also return its pre-write estimated size."""
    unique: list[Recipe] = []
    seen_ids: set[str] = set()
    for rec in recipes:
        if rec.recipe_id in seen_ids:
            continue
        seen_ids.add(rec.recipe_id)
        unique.append(rec)

    exported_date = today if today is not None else date.today().isoformat()
    include = (not public) if include_pictures is None else bool(include_pictures)

    excluded_private_count = 0
    excluded_private_ids: set[str] = set()
    exportable = unique
    if public:
        exportable = []
        for rec in unique:
            if is_private_recipe(rec):
                excluded_private_count += 1
                excluded_private_ids.add(rec.recipe_id)
            else:
                exportable.append(rec)

    if public:
        combined_private = _collect_batch_private_names(unique, private_names)
        taken: set[str] = set()
        id_map: dict[str, str] = {}
        staged: list[tuple[Recipe, str, str, Recipe]] = []
        for orig in exportable:
            pub = public_copy(orig, combined_private)
            assigned_id = slug_id(pub.recipe_id, taken)
            taken.add(assigned_id)
            id_map[orig.recipe_id] = assigned_id
            orig_variant_of = orig.info.get("Variant of", "").strip()
            staged.append((orig, orig_variant_of, assigned_id, pub))

        final_pairs: list[tuple[Recipe, Recipe]] = []
        for orig, orig_variant_of, assigned_id, pub in staged:
            pub.recipe_id = assigned_id
            pub.info["Recipe ID"] = assigned_id
            if orig_variant_of and orig_variant_of in id_map:
                pub.info["Variant of"] = id_map[orig_variant_of]
            elif orig_variant_of:  # a link to a recipe that is not in this export could name a private one
                pub.info.pop("Variant of", None)
            final_pairs.append((orig, pub))
    else:
        final_pairs = [(rec, rec) for rec in unique]

    final_pairs.sort(key=lambda pair: pair[1].recipe_id)
    final_recipes = [pub for _, pub in final_pairs]

    manifest = {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "public": bool(public),
        "exported": exported_date,
        "count": len(final_recipes),
        "recipes": [r.recipe_id for r in final_recipes],
    }
    if excluded_private_count:
        manifest["excluded_private_count"] = excluded_private_count
        manifest["private_excluded_count"] = excluded_private_count

    recipe_entries: list[tuple[str, bytes]] = []
    picture_entries: list[tuple[str, bytes]] = []

    for orig, rec in final_pairs:
        exported_pics: list[str] = []
        if include and media is not None:
            seen_zip_pics: set[str] = set()
            for pic_path in recipe_pictures(orig):
                if not is_managed_path(pic_path, orig.recipe_id):
                    continue
                if not media.exists(pic_path):
                    continue
                try:
                    raw_img = media.read(pic_path)
                    cleaned_img, cleaned_ext = clean_image(raw_img)
                except (MediaError, OSError):
                    continue
                filename = pic_path.rsplit("/", 1)[1]
                if not filename.endswith(f".{cleaned_ext}"):
                    continue
                zip_pic_path = f"pictures/{rec.recipe_id}/{filename}"
                if zip_pic_path in seen_zip_pics:
                    continue
                seen_zip_pics.add(zip_pic_path)
                exported_pics.append(zip_pic_path)
                picture_entries.append((zip_pic_path, cleaned_img))

        payload = json.dumps(
            recipe_to_json(rec, pictures=exported_pics),
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8")
        recipe_entries.append((f"recipes/{rec.recipe_id}.json", payload))

    manifest_bytes = json.dumps(
        manifest, ensure_ascii=False, indent=2
    ).encode("utf-8")
    # Estimate the final zip size before writing any entries. Callers
    # can warn when this is over the limit, but the export still succeeds.
    estimated_size = estimate_zip_size(
        [("manifest.json", manifest_bytes), *recipe_entries, *picture_entries]
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", manifest_bytes)
        for name, payload in recipe_entries:
            zf.writestr(name, payload)
        for name, img_bytes in picture_entries:
            zf.writestr(name, img_bytes)

    data = buf.getvalue()
    return data, estimated_size, limit_bytes, include


def export_zip(
    recipes: Iterable[Recipe],
    *,
    public: bool = False,
    private_names: Iterable[str] = (),
    today: str | None = None,
    media: MediaStore | None = None,
    include_pictures: bool | None = None,
) -> bytes:
    """Export recipes to a Recipeinator share zip archive (UTF-8 JSON, ZIP_DEFLATED)."""
    data, _estimated_size, _limit_bytes, _include_pictures = _export_zip_impl(
        recipes,
        public=public,
        private_names=private_names,
        today=today,
        media=media,
        include_pictures=include_pictures,
    )
    return data


def export_zip_with_report(
    recipes: Iterable[Recipe],
    *,
    public: bool = False,
    private_names: Iterable[str] = (),
    today: str | None = None,
    media: MediaStore | None = None,
    include_pictures: bool | None = None,
    limit_bytes: int = SHARE_ZIP_LIMIT_BYTES,
) -> ExportReport:
    """Export like :func:`export_zip`, reporting the estimated final size."""
    data, estimated_size, resolved_limit, resolved_include = _export_zip_impl(
        recipes,
        public=public,
        private_names=private_names,
        today=today,
        media=media,
        include_pictures=include_pictures,
        limit_bytes=limit_bytes,
    )
    return ExportReport(
        data=data,
        estimated_size=estimated_size,
        limit_bytes=resolved_limit,
        include_pictures=resolved_include,
    )


export_zip_detailed = export_zip_with_report


def _validate_entry_name(name: str) -> None:
    if not name:
        raise ShareError("zip contains an empty entry name")
    if name.startswith("/"):
        raise ShareError(f"unsafe absolute zip entry name: {name!r}")
    if "\\" in name or ":" in name or "\x00" in name:
        raise ShareError(f"unsafe characters in zip entry name: {name!r}")
    trimmed = name[:-1] if name.endswith("/") else name
    if not trimmed:
        raise ShareError(f"unsafe zip entry name: {name!r}")
    for seg in trimmed.split("/"):
        if seg in ("", ".", ".."):
            raise ShareError(f"unsafe path segment in zip entry name: {name!r}")


def _read_entry_bounded(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    max_entry_bytes: int,
    remaining_total: int,
) -> bytes:
    cap = min(max_entry_bytes, remaining_total)
    try:
        with zf.open(info, "r") as fp:
            chunk = fp.read(cap + 1)
    except _ZIP_ERRORS as exc:
        raise ShareError(
            f"failed to read zip entry {info.filename!r}: {exc}"
        ) from exc
    if len(chunk) > max_entry_bytes:
        raise ShareError(
            f"zip entry {info.filename!r} exceeds maximum uncompressed size ({max_entry_bytes} bytes)"
        )
    if len(chunk) > remaining_total:
        raise ShareError(
            "zip total uncompressed size exceeds maximum allowed limit"
        )
    return chunk


def read_zip(
    data: bytes, *, limits: ShareLimits = DEFAULT_LIMITS
) -> ImportBundle:
    """Safely inspect and parse a hostile Recipeinator share zip in memory."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise ShareError("zip payload must be bytes")
    if len(data) > limits.max_zip_bytes:
        raise ShareError(over_limit_message(len(data), limits.max_zip_bytes))

    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(data), "r")
    except _ZIP_ERRORS as exc:
        raise ShareError(f"invalid zip archive: {exc}") from exc

    with zf_ctx as zf:
        try:
            infos = zf.infolist()
        except _ZIP_ERRORS as exc:
            raise ShareError(f"invalid zip directory: {exc}") from exc

        if len(infos) > limits.max_entries:
            raise ShareError(
                f"zip has too many entries ({len(infos)} > {limits.max_entries})"
            )

        seen_names: set[str] = set()
        declared_total = 0
        for info in infos:
            orig_name = getattr(info, "orig_filename", info.filename)
            if isinstance(orig_name, str) and (
                "\x00" in orig_name or orig_name != info.filename
            ):
                raise ShareError(f"unsafe NUL byte in zip entry name: {orig_name!r}")
            name = info.filename
            _validate_entry_name(name)
            if name in seen_names:
                raise ShareError(f"duplicate zip entry name: {name!r}")
            seen_names.add(name)

            if info.flag_bits & 0x1:
                raise ShareError(f"encrypted zip entry is not allowed: {name!r}")
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ShareError(
                    f"unsupported compression method ({info.compress_type}) for {name!r}"
                )
            entry_cap = (
                limits.max_image_bytes
                if name.startswith("pictures/")
                else limits.max_entry_bytes
            )
            if info.file_size < 0 or info.file_size > entry_cap:
                raise ShareError(
                    f"zip entry {name!r} declared size exceeds limit ({entry_cap} bytes)"
                )
            declared_total += info.file_size
            if declared_total > limits.max_total_bytes:
                raise ShareError(
                    f"zip declared total size exceeds limit ({limits.max_total_bytes} bytes)"
                )

        if "manifest.json" not in seen_names:
            raise ShareError("zip is missing manifest.json")

        running_total = 0
        raw_by_name: dict[str, bytes] = {}
        for info in infos:
            remaining = limits.max_total_bytes - running_total
            entry_cap = (
                limits.max_image_bytes
                if info.filename.startswith("pictures/")
                else limits.max_entry_bytes
            )
            content = _read_entry_bounded(zf, info, entry_cap, remaining)
            running_total += len(content)
            raw_by_name[info.filename] = content

    # Validate manifest.json
    manifest_bytes = raw_by_name["manifest.json"]
    try:
        manifest_text = manifest_bytes.decode("utf-8")
        manifest_obj = json.loads(manifest_text)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ShareError(f"invalid manifest.json: {exc}") from exc

    if not isinstance(manifest_obj, dict):
        raise ShareError("manifest.json must be a JSON object")
    if manifest_obj.get("format") != FORMAT_NAME:
        raise ShareError(
            f"unsupported archive format {manifest_obj.get('format')!r} (expected {FORMAT_NAME!r})"
        )

    version = manifest_obj.get("version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ShareError(f"invalid manifest version: {version!r}")
    if version > FORMAT_VERSION:
        raise ShareError(
            f"archive version {version} came from a newer recipeinator (supported: {FORMAT_VERSION})"
        )
    if version != FORMAT_VERSION:
        raise ShareError(f"unsupported archive version: {version}")

    raw_public = manifest_obj.get("public", False)
    if not isinstance(raw_public, bool):
        raise ShareError("manifest.json 'public' field must be a boolean")

    items: list[ImportItem] = []
    used_picture_entries: set[str] = set()
    recipe_entry_names: set[str] = set()

    for info in infos:
        name = info.filename
        if name == "manifest.json":
            continue

        if (
            name.startswith("recipes/")
            and name.endswith(".json")
            and "/" not in name[len("recipes/") :]
            and len(name) > len("recipes/.json")
        ):
            recipe_entry_names.add(name)
            stem = name[len("recipes/") : -len(".json")]
            raw_bytes = raw_by_name[name]
            try:
                text = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                items.append(
                    ImportItem(
                        entry=name,
                        recipe_id=None,
                        title=None,
                        markdown=None,
                        problem="file is not valid UTF-8",
                    )
                )
                continue

            try:
                parsed_json = json.loads(text)
            except (ValueError, RecursionError) as exc:
                items.append(
                    ImportItem(
                        entry=name,
                        recipe_id=None,
                        title=None,
                        markdown=None,
                        problem=f"invalid JSON: {exc}",
                    )
                )
                continue

            raw_id = (
                parsed_json.get("identifier")
                if isinstance(parsed_json, dict)
                and isinstance(parsed_json.get("identifier"), str)
                else None
            )
            raw_title = (
                parsed_json.get("name")
                if isinstance(parsed_json, dict)
                and isinstance(parsed_json.get("name"), str)
                else None
            )

            try:
                recipe = recipe_from_json(parsed_json)
            except ValueError as exc:
                items.append(
                    ImportItem(
                        entry=name,
                        recipe_id=raw_id,
                        title=raw_title,
                        markdown=None,
                        problem=str(exc),
                    )
                )
                continue

            if recipe.recipe_id != stem:
                items.append(
                    ImportItem(
                        entry=name,
                        recipe_id=recipe.recipe_id,
                        title=recipe.title,
                        markdown=None,
                        problem=(
                            f"recipe identifier {recipe.recipe_id!r} does not match "
                            f"entry filename {stem!r}"
                        ),
                    )
                )
                continue

            item_pictures: list[tuple[str, bytes]] = []
            pic_problems: list[str] = []
            ext_obj = parsed_json.get(EXTENSION_KEY)
            if isinstance(ext_obj, dict) and "pictures" in ext_obj:
                raw_pics = ext_obj["pictures"]
                if not isinstance(raw_pics, list):
                    pic_problems.append(f"{EXTENSION_KEY}.pictures must be a list")
                else:
                    if len(raw_pics) > MAX_PICTURES:
                        pic_problems.append(
                            f"too many pictures ({len(raw_pics)} > {MAX_PICTURES}); "
                            f"keeping first {MAX_PICTURES}"
                        )
                        raw_pics_capped = raw_pics[:MAX_PICTURES]
                    else:
                        raw_pics_capped = raw_pics

                    seen_pic_paths: set[str] = set()
                    for idx, pic_entry in enumerate(raw_pics_capped):
                        if not isinstance(pic_entry, str):
                            pic_problems.append(
                                f"picture {idx} path must be a string"
                            )
                            continue
                        if not is_managed_path(pic_entry, recipe.recipe_id):
                            pic_problems.append(
                                f"invalid picture path {pic_entry!r} for {recipe.recipe_id!r}"
                            )
                            continue
                        if pic_entry in seen_pic_paths:
                            continue
                        seen_pic_paths.add(pic_entry)
                        if pic_entry not in raw_by_name:
                            pic_problems.append(
                                f"missing picture entry {pic_entry!r} in zip"
                            )
                            continue
                        used_picture_entries.add(pic_entry)
                        try:
                            cleaned_bytes, detected_ext = clean_image(
                                raw_by_name[pic_entry]
                            )
                        except MediaError as exc:
                            pic_problems.append(f"{pic_entry}: {exc}")
                            continue
                        declared_ext = pic_entry.rsplit(".", 1)[1]
                        if detected_ext != declared_ext:
                            pic_problems.append(
                                f"{pic_entry}: detected type {detected_ext!r} does not "
                                f"match extension '.{declared_ext}'"
                            )
                            continue
                        item_pictures.append((pic_entry, cleaned_bytes))

            recipe.info.setdefault("Capture type", "Zip import")
            items.append(
                ImportItem(
                    entry=name,
                    recipe_id=recipe.recipe_id,
                    title=recipe.title,
                    markdown=render_markdown(recipe),
                    problem=None,
                    pictures=tuple(item_pictures),
                    picture_problems=tuple(pic_problems),
                )
            )

    ignored = [
        info.filename
        for info in infos
        if info.filename != "manifest.json"
        and info.filename not in recipe_entry_names
        and info.filename not in used_picture_entries
    ]

    if not items:
        raise ShareError("zip contains no recipe entries")

    return ImportBundle(
        public=raw_public,
        items=tuple(items),
        ignored=tuple(ignored),
    )


def _same_name_key(title: str, version: str) -> tuple[str, str]:
    return (
        normalized_title_key(title or ""),
        normalized_version_key(version or ""),
    )


def _build_same_name_index(
    rows: Iterable[Any], store: Store | None = None
) -> dict[tuple[str, str], set[str]]:
    index: dict[tuple[str, str], set[str]] = {}
    for row in rows:
        recipe_id = str(getattr(row, "recipe_id", "") or "")
        if not recipe_id:
            continue
        title = str(getattr(row, "title", "") or "")
        version = str(getattr(row, "version", "") or "")
        variant = str(getattr(row, "variant_of", "") or "")
        if store is not None:
            try:
                recipe = store.get(recipe_id)
            except (AttributeError, KeyError, TypeError, ValueError):
                recipe = None
            if recipe is not None:
                title = recipe.title
                version = recipe.info.get("Version", "")
                variant = recipe.info.get("Variant of", "")
        if variant.strip() or not title.strip():
            continue
        index.setdefault(_same_name_key(title, version), set()).add(recipe_id)
    return index


def _discard_same_name_id(
    index: dict[tuple[str, str], set[str]], recipe_id: str
) -> None:
    for ids in index.values():
        ids.discard(recipe_id)


def _record_same_name(
    index: dict[tuple[str, str], set[str]],
    key: tuple[str, str],
    recipe_id: str,
) -> None:
    index.setdefault(key, set()).add(recipe_id)


def _item_same_name(item: ImportItem) -> tuple[tuple[str, str], bool]:
    title = item.title or ""
    version = ""
    is_variant = False
    if item.markdown:
        try:
            parsed = parse_markdown(item.markdown)
        except ValueError:
            parsed = None
        if parsed is not None:
            title = parsed.title
            version = parsed.info.get("Version", "")
            is_variant = bool(parsed.info.get("Variant of", "").strip())
    return _same_name_key(title, version), is_variant


def _rewrite_markdown(
    markdown: str,
    *,
    new_id: str | None = None,
    kept_map: Mapping[str, str],
) -> str:
    if new_id is None and not kept_map:
        return markdown
    recipe = parse_markdown(markdown)
    changed = False
    if new_id is not None and recipe.recipe_id != new_id:
        recipe.recipe_id = new_id
        recipe.info["Recipe ID"] = new_id
        changed = True
    variant_of = recipe.info.get("Variant of", "").strip()
    if variant_of and variant_of in kept_map:
        recipe.info["Variant of"] = kept_map[variant_of]
        changed = True
    return render_markdown(recipe) if changed else markdown


def apply_import(
    store: Store,
    bundle: ImportBundle,
    choices: Mapping[str, str] | None = None,
    *,
    default: str = "skip",
    media: MediaStore | None = None,
) -> ImportResult:
    """Apply an ImportBundle to a Store according to per-ID conflict choices."""
    if default not in _VALID_CHOICES:
        raise ValueError(
            f"invalid default choice {default!r}; expected skip, keep, or replace"
        )
    choice_map: dict[str, str] = {}
    if choices is not None:
        for rid, action in choices.items():
            if action not in _VALID_CHOICES:
                raise ValueError(
                    f"invalid choice {action!r} for {rid!r}; expected skip, keep, or replace"
                )
            choice_map[rid] = action

    existing_rows = list(store.list_recipes())
    existing_ids: set[str] = {row.recipe_id for row in existing_rows}
    same_name_index = _build_same_name_index(existing_rows, store)
    taken: set[str] = set(existing_ids)
    for item in bundle.items:
        if item.recipe_id is not None:
            taken.add(item.recipe_id)

    plan: list[tuple[str, ImportItem, str | None]] = []
    kept_map: dict[str, str] = {}

    for item in bundle.items:
        if item.problem is not None or item.markdown is None or item.recipe_id is None:
            plan.append(("failed", item, None))
            continue

        rid = item.recipe_id
        if rid not in existing_ids:
            plan.append(("add", item, None))
            existing_ids.add(rid)
        else:
            action = choice_map.get(rid, default)
            if action == "skip":
                plan.append(("skip", item, None))
            elif action == "replace":
                plan.append(("replace", item, None))
            else:  # keep
                new_id = slug_id(rid, taken)
                taken.add(new_id)
                kept_map[rid] = new_id
                plan.append(("keep", item, new_id))

    result = ImportResult(
        added=[], replaced=[], kept_both=[], skipped=[], failed=[]
    )

    def _save_item_pictures(final_id: str, item: ImportItem) -> None:
        if media is None or not item.pictures:
            return
        for orig_path, blob in item.pictures:
            try:
                rel = media.save(final_id, blob)
                store.add_picture(final_id, rel)
            except (MediaError, ValueError, KeyError, OSError, StoreError) as exc:
                result.picture_failures.append((orig_path, str(exc)))
            else:
                result.pictures_added += 1

    def _note_added_same_name(final_id: str, item: ImportItem) -> None:
        key, is_variant = _item_same_name(item)
        if is_variant:
            return
        if same_name_index.get(key, set()) - {final_id}:
            result.needs_version.append(final_id)
        _record_same_name(same_name_index, key, final_id)

    for action, item, new_id in plan:
        if action == "failed":
            result.failed.append(
                (item.recipe_id or item.entry, item.problem or "invalid recipe")
            )
            continue

        assert item.recipe_id is not None and item.markdown is not None
        rid = item.recipe_id

        if action == "skip":
            result.skipped.append(rid)
            continue

        try:
            if action == "keep":
                assert new_id is not None
                md = _rewrite_markdown(
                    item.markdown, new_id=new_id, kept_map=kept_map
                )
                problems = store.add_markdown(md)
                if problems:
                    result.failed.append(
                        (rid, "; ".join(p.message for p in problems))
                    )
                else:
                    result.kept_both.append((rid, new_id))
                    _note_added_same_name(new_id, item)
                    _save_item_pictures(new_id, item)
            elif action == "add":
                md = _rewrite_markdown(item.markdown, kept_map=kept_map)
                problems = store.add_markdown(md)
                if problems:
                    result.failed.append(
                        (rid, "; ".join(p.message for p in problems))
                    )
                else:
                    result.added.append(rid)
                    _note_added_same_name(rid, item)
                    _save_item_pictures(rid, item)
            elif action == "replace":
                old_rec = store.get(rid)
                old_pics = recipe_pictures(old_rec) if old_rec is not None else []
                md = _rewrite_markdown(item.markdown, kept_map=kept_map)
                problems = store.save_markdown(rid, md)
                if problems:
                    result.failed.append(
                        (rid, "; ".join(p.message for p in problems))
                    )
                else:
                    result.replaced.append(rid)
                    replaced_key, replaced_is_variant = _item_same_name(item)
                    _discard_same_name_id(same_name_index, rid)
                    if not replaced_is_variant:
                        _record_same_name(same_name_index, replaced_key, rid)
                    if media is not None:
                        if not item.pictures:
                            if old_pics:
                                restored = store.get(rid)
                                if restored is not None:
                                    restored.picture = old_pics[0]
                                    restored.extra_pictures = old_pics[1:]
                                    store.save_markdown(
                                        rid, render_markdown(restored)
                                    )
                        else:
                            failures_before = len(result.picture_failures)
                            _save_item_pictures(rid, item)
                            if len(result.picture_failures) > failures_before:
                                # A replacement did not land: keep the old photos.
                                for old_p in old_pics:
                                    try:
                                        store.add_picture(rid, old_p)
                                    except (ValueError, KeyError, StoreError):
                                        pass
                                continue
                            current_rec = store.get(rid)
                            current_pics = (
                                set(recipe_pictures(current_rec))
                                if current_rec is not None
                                else set()
                            )
                            for old_p in old_pics:
                                if (
                                    is_managed_path(old_p, rid)
                                    and old_p not in current_pics
                                ):
                                    try:
                                        media.delete(old_p)
                                    except (MediaError, OSError):
                                        pass
        except (ValueError, KeyError, StoreError) as exc:
            result.failed.append((rid, str(exc)))

    return result
