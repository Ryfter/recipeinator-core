"""One display-title helper for recipes, list rows, and made statistics."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _version_value(version: Any) -> str:
    """Return the plain Version text from a string, info mapping, recipe, or row."""
    if version is None:
        return ""
    if isinstance(version, Mapping):
        value = version.get("Version", "")
        return str(value or "").strip()
    if hasattr(version, "info"):
        info = getattr(version, "info")
        if isinstance(info, Mapping):
            return str(info.get("Version", "") or "").strip()
        return ""
    if hasattr(version, "version"):
        return str(getattr(version, "version") or "").strip()
    return str(version).strip()


def display_title(title: Any, version: Any = None) -> str:
    """Return ``Title (Version)`` when a Version is present, otherwise ``Title``.

    Templates call this one function with a stored title plus a version
    string/info mapping, a Recipe, a RecipeRow, or a MadeStat. Stored titles
    are never changed by this helper.
    """
    if hasattr(title, "title") and not isinstance(title, str):
        title_text = str(getattr(title, "title") or "")
        if version is None:
            version_text = _version_value(title)
        else:
            version_text = _version_value(version)
    else:
        title_text = str(title or "")
        version_text = _version_value(version)

    cleaned_title = title_text.strip()
    if cleaned_title and version_text:
        return f"{cleaned_title} ({version_text})"
    return cleaned_title


def normalized_title_key(title: Any) -> str:
    """Return a title key ignoring case, punctuation, and spacing."""
    if hasattr(title, "title") and not isinstance(title, str):
        text = str(getattr(title, "title") or "")
    else:
        text = str(title or "")
    return "".join(char for char in text.casefold() if char.isalnum())


def normalized_version_key(version: Any) -> str:
    """Return a Version comparison key (blank versions compare equal)."""
    return _version_value(version).casefold()
