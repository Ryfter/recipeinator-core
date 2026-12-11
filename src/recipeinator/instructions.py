"""Method-grouped instructions and conservative sentence splitting.

Recognises instruction lines prefixed with a cooking-method label (such as
'Oven:' or 'Microwave:'), promotes them into '### <Method>' instruction groups,
and splits multi-sentence steps into one step per sentence using a conservative
splitter that avoids breaking after common cooking abbreviations or list numbers.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Any

from recipeinator import methods
from recipeinator.model import Recipe

# Method labels recognised at the start of an instruction line (followed by ':').
# Kept in display spelling; a label is preserved as written (e.g. 'Stove' stays
# 'Stove' and 'Instant Pot' stays 'Instant Pot').
METHOD_LABELS: tuple[str, ...] = (
    "Oven",
    "Microwave",
    "Stove",
    "Stovetop",
    "Grill",
    "Slow cooker",
    "Instant Pot",
    "Pressure cooker",
    "Air fryer",
    "Smoker",
    "Sous vide",
)

_METHOD_LABEL_CANONICAL: dict[str, str] = {
    label.casefold(): label for label in METHOD_LABELS
}

_METHOD_PREFIX_RE = re.compile(
    r"^(?:\*\*|__|\*|_)?\s*(?P<label>"
    + "|".join(
        re.escape(label)
        for label in sorted(METHOD_LABELS, key=len, reverse=True)
    )
    + r")\s*:(?:\*\*|__|\*|_)?(?:\s+(?P<rest>.*)|\s*)$",
    re.IGNORECASE,
)

# Abbreviations (lowercase, without trailing period) that must not end a sentence.
_NO_SPLIT_ABBREVS: frozenset[str] = frozenset(
    {
        "hr",
        "hrs",
        "min",
        "mins",
        "sec",
        "secs",
        "oz",
        "lb",
        "lbs",
        "approx",
        "tbsp",
        "tsp",
        "pt",
        "qt",
        "gal",
        "pkg",
        "deg",
        "temp",
        "etc",
        "e.g",
        "i.e",
        "vs",
        "no",
        "dr",
        "mr",
        "mrs",
        "ms",
        "st",
    }
)

_PERIOD_SPACE_RE = re.compile(r"\. +(?=\S)")
_NUMBERED_PREFIX_RE = re.compile(r"(?:^|\s)(?:step|no\.?|part|fig\.?|item)\s+\d+$", re.IGNORECASE)
_SHORT_DIGITS_RE = re.compile(r"^\d{1,2}$")


def method_icon_name(label: str | None) -> str | None:
    """Return the icon name in web.icons for a cooking-method group label, or None."""
    if not label:
        return None
    cleaned = " ".join(str(label).replace("-", " ").split())
    if not cleaned:
        return None
    if cleaned.casefold() == "stove":
        return "Stovetop"
    return methods.canonical(cleaned)


def is_method_group_label(label: str | None) -> bool:
    """Return True if label names a cooking method."""
    return method_icon_name(label) is not None


def has_method_groups(instruction_groups: dict[int, str] | None) -> bool:
    """Return True if any instruction group label names a cooking method."""
    if not instruction_groups:
        return False
    return any(is_method_group_label(label) for label in instruction_groups.values())


def match_method_prefix(text: str) -> tuple[str, str] | None:
    """If text starts with '<Method>:', return (label, rest_stripped); else None."""
    stripped = text.strip()
    if not stripped:
        return None
    match = _METHOD_PREFIX_RE.match(stripped)
    if not match:
        return None
    raw_label = " ".join(match.group("label").split())
    canonical_label = _METHOD_LABEL_CANONICAL.get(raw_label.casefold(), raw_label)
    rest = (match.group("rest") or "").strip()
    return canonical_label, rest


def split_sentences(text: str) -> list[str]:
    """Conservatively split text into one sentence per item.

    Splits at '. ' followed by an uppercase letter, never after common cooking
    abbreviations ('hr.', 'min.', 'oz.', 'lb.', 'approx.', 'tbsp.', 'tsp.',
    'Tbsp.', etc.), single-letter initials, ellipses, or short numbers like '1.'.
    """
    cleaned = text.strip()
    if not cleaned:
        return []

    parts: list[str] = []
    seg_start = 0

    for match in _PERIOD_SPACE_RE.finditer(cleaned):
        next_idx = match.end()
        if not cleaned[next_idx].isupper():
            continue

        dot_pos = match.start()
        if dot_pos > 0 and cleaned[dot_pos - 1] == ".":
            continue

        segment = cleaned[seg_start:dot_pos].strip()
        if not segment:
            continue

        # Never split when the entire segment before '.' is just digits (e.g. '1.').
        if segment.isdigit():
            continue

        # Never split after 'Step 1.', 'No. 2.', etc.
        if _NUMBERED_PREFIX_RE.search(segment):
            continue

        last_token = segment.rsplit(None, 1)[-1].lstrip("\"'([{")
        if not last_token:
            continue

        # Never split after 1-2 digit list markers like '1.', '2.', '12.'.
        if _SHORT_DIGITS_RE.fullmatch(last_token):
            continue

        # Never split after single-letter initials (e.g. 'J. Smith').
        if len(last_token) == 1 and last_token.isalpha():
            continue

        # Never split after known abbreviations (case-insensitive).
        if last_token.casefold() in _NO_SPLIT_ABBREVS:
            continue

        parts.append(cleaned[seg_start : dot_pos + 1].strip())
        seg_start = next_idx

    tail = cleaned[seg_start:].strip()
    if tail:
        parts.append(tail)
    return parts


def group_method_instructions(
    steps: list[str], groups: dict[int, str]
) -> tuple[list[str], dict[int, str]]:
    """Promote method-labelled instruction lines to groups and split method steps.

    Steps before the first method label stay shared and untouched. Steps inside
    a method group are split into one step per sentence with ``split_sentences``.
    A label that contradicts its content is left as written.
    """
    if not steps:
        return [], {}

    out_steps: list[str] = []
    out_groups: dict[int, str] = {}
    pending_label: str | None = None
    in_method_group = False

    for idx, step in enumerate(steps):
        if idx in groups:
            pending_label = groups[idx]
            in_method_group = is_method_group_label(pending_label)

        prefixed = match_method_prefix(step)
        if prefixed is not None:
            method_label, rest = prefixed
            if rest:
                pending_label = method_label
                in_method_group = True
                pieces = split_sentences(rest) or [rest]
            elif any(s.strip() for s in steps[idx + 1 :]):
                pending_label = method_label
                in_method_group = True
                continue
            else:
                pieces = [step]
        elif in_method_group:
            pieces = split_sentences(step) or [step]
        else:
            pieces = [step]

        if pending_label is not None and pieces:
            out_groups[len(out_steps)] = pending_label
            pending_label = None
        out_steps.extend(pieces)

    return out_steps, out_groups


def split_recipe_steps(recipe: Recipe) -> Recipe:
    """Return a copy of recipe with every instruction step split into one per sentence."""
    new_steps: list[str] = []
    new_groups: dict[int, str] = {}

    for idx, step in enumerate(recipe.instructions):
        if idx in recipe.instruction_groups:
            new_groups[len(new_steps)] = recipe.instruction_groups[idx]
        pieces = split_sentences(step)
        if pieces:
            new_steps.extend(pieces)
        else:
            new_steps.append(step)

    return dataclasses.replace(
        recipe,
        instructions=new_steps,
        instruction_groups=new_groups,
    )


def build_instruction_blocks(
    instruction_sections: list[tuple[str | None, list[str]]],
) -> list[dict[str, Any]]:
    """Group instruction sections into display blocks for the recipe page.

    Returns a list of dicts with ``kind`` in:
    - ``"shared"``: unlabelled steps (``steps``)
    - ``"group"``: regular non-method subsection (``label``, ``steps``)
    - ``"method_groups"``: one or more consecutive cooking-method subsections
      (``groups`` list of ``{"label", "icon", "steps"}`` and ``choose_one`` bool)
    """
    blocks: list[dict[str, Any]] = []
    method_run: list[dict[str, Any]] = []

    def _flush_methods() -> None:
        if not method_run:
            return
        blocks.append(
            {
                "kind": "method_groups",
                "groups": list(method_run),
                "choose_one": len(method_run) >= 2,
            }
        )
        method_run.clear()

    for label, steps in instruction_sections:
        if label is None:
            _flush_methods()
            blocks.append({"kind": "shared", "steps": steps})
            continue
        icon_name = method_icon_name(label)
        if icon_name is not None:
            method_run.append({"label": label, "icon": icon_name, "steps": steps})
        else:
            _flush_methods()
            blocks.append({"kind": "group", "label": label, "steps": steps})

    _flush_methods()
    return blocks
