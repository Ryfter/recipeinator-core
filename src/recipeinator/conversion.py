"""Record that a recipe was converted from another form, and what to double-check."""

from __future__ import annotations

from pathlib import Path

_PHOTO = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".tif", ".tiff", ".bmp")
_DOCUMENT = (".doc", ".docx", ".rtf", ".odt", ".pages")
_TEXT = (".txt", ".md", ".markdown", ".text")
_WEB = (".html", ".htm")


def capture_type(filename: str) -> str:
    """The Capture type for a file name: Photo, PDF, Document, Web page, Text, Other app file, Zip import.

    An empty name means pasted text.
    """
    suffix = Path(filename or "").suffix.lower()
    if not filename or suffix in _TEXT:
        return "Text"
    if suffix in _PHOTO:
        return "Photo"
    if suffix == ".pdf":
        return "PDF"
    if suffix in _WEB:
        return "Web page"
    if suffix == ".zip":
        return "Zip import"
    if suffix in (".paprikarecipes", ".paprikarecipe"):
        return "Other app file"
    return "Document"


def with_capture_type(markdown: str, value: str) -> str:
    """The recipe Markdown with its Capture type set to value; unchanged if it cannot be read."""
    from recipeinator.format import parse_markdown, render_markdown

    try:
        recipe = parse_markdown(markdown)
        if recipe.info.get("Capture type") == value:
            return markdown
        recipe.info["Capture type"] = value
        return render_markdown(recipe)
    except ValueError:
        return markdown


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
