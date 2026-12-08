"""Record that a recipe was converted from another form, and what to double-check."""

from __future__ import annotations

from pathlib import Path

_FLAG_TEXT = {
    "no_ingredients": "no ingredients were found",
    "no_instructions": "no instructions were found",
    "unrenderable": "the result could not be rendered cleanly",
}


def describe_flag(flag: str) -> str:
    """Plain-English text for a conversion flag."""
    if flag in _FLAG_TEXT:
        return _FLAG_TEXT[flag]
    if flag.startswith("dropped_group:"):
        label = flag.split(":", 1)[1].strip() or "a section"
        return f"the section heading '{label}' was not in the original and was dropped"
    return flag.replace("_", " ")


def conversion_note(method: str, filename: str, today: str, flags: list[str]) -> str:
    """One-line origin note: how it was converted, from what, and any discrepancies.

    An empty filename means the source was pasted text.
    """
    suffix = Path(filename).suffix.lower().lstrip(".")
    if not filename:
        source = "pasted text"
    else:
        source = f"a .{suffix} file" if suffix else "another format"
    note = f"{method} from {source} on {today}."
    problems = [describe_flag(f) for f in flags if f != "ai_structured"]
    if problems:
        note += " Check: " + "; ".join(problems) + "."
    return " ".join(note.split())
