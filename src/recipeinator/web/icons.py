"""A small set of line icons for cooking methods and source types, as inline SVG.

Every icon is drawn for this project (own work, MIT like the rest of Recipeinator) on one
grid: a 24x24 viewBox, 1.75 stroke, round caps and joins, ``currentColor``. The only fills are
a few small dots and, on each cooking method, one tinted accent shape (``ic-accent``) that
makes the silhouette easy to tell apart. Nothing is loaded from a file, font or the network.

``render_icon`` never raises: a name it does not know (or an empty one) draws the neutral
fallback. With a ``label`` the SVG is an image with that accessible name and a ``title``
(the hover tooltip); without one it is decorative (``aria-hidden``) because the same words
are already written next to it.
"""

from __future__ import annotations

from markupsafe import Markup, escape

from recipeinator import methods
from recipeinator.model import SOURCE_TYPES, normalize_source_type

FALLBACK = "fallback"

# Inner SVG markup per icon, keyed by the name the app shows (methods.METHODS, SOURCE_TYPES).
_DOT = 'fill="currentColor" stroke="none"'
# Each method has one tinted accent shape (the part that tells it apart: the water, the
# flames, the window, the basket) under its outline, so the silhouettes differ at a glance.
_ACC = 'class="ic-accent" fill="currentColor" fill-opacity=".28"'
ICONS: dict[str, str] = {
    # Cooking methods
    "Sous vide": (  # water bath with an immersion circulator clipped on
        f'<path {_ACC} stroke="none" d="M4 13.5c1.6-1 3.2-1 4.8 0s3.2 1 5.7.3V20H6a2 2 0 0 1-2-2z"/>'
        '<path d="M4 9v9a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9"/>'
        '<path d="M4 13.5c1.6-1 3.2-1 4.8 0s3.2 1 4.2.4"/>'
        f'<rect {_ACC} x="14.5" y="3" width="3.5" height="12.5" rx="1.5"/>'
    ),
    "Grill": (  # kettle grill on legs, grate marks above
        f'<path {_ACC} d="M4.5 10.5a7.5 6.5 0 0 0 15 0z"/>'
        '<path d="M3 10.5h18"/>'
        '<path d="M8.5 16 7 21M15.5 16l1.5 5"/>'
        '<path d="M8 4v3.5M12 3v4.5M16 4v3.5"/>'
    ),
    "Smoker": (  # smoke wisps rising over a box
        f'<rect {_ACC} x="3" y="11" width="18" height="8" rx="2"/>'
        '<path d="M10 15h4M6 19v2M18 19v2"/>'
        '<path d="M8 8.5c-1.4-1.4 1.4-2.6 0-4.5M12 8.5c-1.4-1.4 1.4-2.6 0-4.5M16 8.5c-1.4-1.4 1.4-2.6 0-4.5"/>'
    ),
    "Pressure cooker": (  # straight pot, locked lid with long handle, gauge on top
        f'<path {_ACC} d="M4 11v7a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-7z"/>'
        '<path d="M2.5 11h17"/>'
        '<path d="M5 11c0-1.7 1.5-3 3.5-3h5c2 0 3.5 1.3 3.5 3"/>'
        '<path d="M16.5 9.5h5"/>'
        '<circle cx="11" cy="4.5" r="2"/><path d="M11 6.5V8M11 4.5l1-1"/>'
    ),
    "Slow cooker": (  # round-bellied crock, domed lid and knob, front dial
        f'<path {_ACC} d="M4 11c0 5 1.8 8 4 8h8c2.2 0 4-3 4-8z"/>'
        '<path d="M3 11h18"/>'
        '<path d="M5.5 11a6.5 3.75 0 0 1 13 0"/>'
        '<path d="M12 7.25V5.5M10.5 5.5h3"/>'
        '<circle cx="12" cy="14.5" r="1.25"/>'
    ),
    "Air fryer": (  # tall body, drawer with handle, moving air at the top
        f'<path {_ACC} stroke="none" d="M5 13h14v5a3 3 0 0 1-3 3H8a3 3 0 0 1-3-3z"/>'
        '<rect x="5" y="3" width="14" height="18" rx="3"/>'
        '<path d="M5 13h14M10 16.5h4"/>'
        '<path d="M8.5 6.75c1.2.8 2.3.8 3.5 0s2.3-.8 3.5 0M8.5 9.75c1.2.8 2.3.8 3.5 0s2.3-.8 3.5 0"/>'
    ),
    "Oven": (  # tall box, control strip with knobs, door window
        '<rect x="3.5" y="3" width="17" height="18" rx="2"/>'
        '<path d="M3.5 8h17"/>'
        f'<circle cx="7" cy="5.5" r="1" {_DOT}/><circle cx="10.5" cy="5.5" r="1" {_DOT}/>'
        f'<rect {_ACC} x="7" y="11.5" width="10" height="6" rx="1"/>'
    ),
    "Stovetop": (  # a pan with a handle over burner flames
        '<path d="M3 3.5h13V6a4.5 4.5 0 0 1-4.5 4.5h-4A4.5 4.5 0 0 1 3 6z"/>'
        '<path d="M16 5h5"/>'
        f'<path {_ACC} d="M6.5 18.5a1.6 1.6 0 0 1-1.6-1.6c0-1.6 1.6-3.9 1.6-3.9s1.6 2.3 1.6 3.9a1.6 1.6 0 0 1-1.6 1.6z'
        'M12.5 18.5a1.6 1.6 0 0 1-1.6-1.6c0-1.6 1.6-3.9 1.6-3.9s1.6 2.3 1.6 3.9a1.6 1.6 0 0 1-1.6 1.6z"/>'
        '<path d="M3.5 21h12"/>'
    ),
    "Deep fry": (  # fryer basket with handle, oil line, bubbles rising
        f'<path {_ACC} d="M3.5 11h12l-1.4 7.3a2 2 0 0 1-2 1.7H6.9a2 2 0 0 1-2-1.7z"/>'
        '<path d="M4.4 15h10.2"/>'
        '<path d="M15.5 11 21 5.5"/>'
        '<circle cx="6.5" cy="6.5" r="1.25"/><circle cx="11" cy="5" r="1.5"/>'
    ),
    "No cook": (  # a fresh leaf
        f'<path {_ACC} d="M19.5 4.5C11 4.5 5.5 8.5 5.5 14.5c0 1.6.4 3 1.1 4 1 .7 2.4 1 4 1 6 0 8.9-5.5 8.9-15z"/>'
        '<path d="M4 20l9.5-9.5"/>'
    ),
    "Microwave": (  # wide box, door window, side control panel
        '<rect x="2.5" y="5" width="19" height="14" rx="2"/>'
        f'<rect {_ACC} x="5.5" y="8" width="9.5" height="8" rx="1"/>'
        '<path d="M17.5 5v14"/>'
        f'<circle cx="19.5" cy="9.5" r=".9" {_DOT}/><circle cx="19.5" cy="12.5" r=".9" {_DOT}/>'
    ),
    # Source types
    "Cookbook": (  # an open book
        '<path d="M12 6.5C10 5 7 4.5 3 5v13c4-.5 7 0 9 1.5 2-1.5 5-2 9-1.5V5c-4-.5-7 0-9 1.5z"/>'
        '<path d="M12 6.5v13"/>'
    ),
    "Website": (  # a globe
        '<circle cx="12" cy="12" r="9"/>'
        '<path d="M3 12h18"/>'
        '<path d="M12 3c2.4 2.5 3.5 5.5 3.5 9s-1.1 6.5-3.5 9c-2.4-2.5-3.5-5.5-3.5-9S9.6 5.5 12 3z"/>'
    ),
    "Video": (  # a screen with a play triangle
        '<rect x="3" y="5" width="18" height="14" rx="3"/>'
        '<path d="M10 9.25v5.5L14.75 12z"/>'
    ),
    "Family": (  # a house with a door
        '<path d="M3.5 11.5 12 4l8.5 7.5"/>'
        '<path d="M6 9.5V20h12V9.5"/>'
        '<path d="M10 20v-5h4v5"/>'
    ),
    "Friend": (  # two figures side by side
        '<circle cx="9" cy="8" r="3"/>'
        '<path d="M3 20c0-3.5 2.7-6 6-6s6 2.5 6 6"/>'
        '<circle cx="16.5" cy="9" r="2.5"/>'
        '<path d="M15.6 14.1c.3-.1.6-.1.9-.1 2.8 0 4.5 2.3 4.5 5.5"/>'
    ),
    # Anything else: a plain ring with a dot.
    FALLBACK: f'<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="1.6" {_DOT}/>',
}

METHOD_ICON_NAMES: tuple[str, ...] = methods.METHODS
SOURCE_ICON_NAMES: tuple[str, ...] = SOURCE_TYPES


def icon_key(name: object) -> str:
    """The ICONS key for a method or source type as written (any case or alias), else FALLBACK."""
    text = str(name or "").strip()
    if not text:
        return FALLBACK
    method = methods.canonical(text)
    if method in ICONS:
        return method
    source = normalize_source_type(text)
    if source in SOURCE_TYPES and source in ICONS:
        return source
    return FALLBACK


def render_icon(name: object, label: object = None) -> Markup:
    """Inline SVG for ``name``. With ``label``: an image named by it, with a title tooltip.

    Without ``label`` the SVG is decorative (aria-hidden): the caller writes the words next to it.
    """
    key = icon_key(name)
    slug = key.casefold().replace(" ", "-")
    label_text = str(label).strip() if label is not None else ""
    head = (
        '<svg class="icon icon-{slug}" viewBox="0 0 24 24" width="24" height="24" fill="none" '
        'stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" '
        'focusable="false"'
    ).format(slug=escape(slug))
    if label_text:
        safe = escape(label_text)
        return Markup(f'{head} role="img" aria-label="{safe}"><title>{safe}</title>{ICONS[key]}</svg>')
    return Markup(f'{head} aria-hidden="true">{ICONS[key]}</svg>')


def row_methods(tags: object, limit: int = methods.MAX_METHODS) -> list[str]:
    """The method names (canonical spelling) in a list row's tags, at most ``limit``."""
    if isinstance(tags, str):
        raw = tags
    else:
        raw = ", ".join(str(t) for t in (tags or ()))
    found: list[str] = []
    for tag in methods.methods_in_tags(raw):
        name = methods.canonical(tag)
        if name and name not in found:
            found.append(name)
    return found[:limit]


def install(env: object) -> None:
    """Make the icon helpers available to every template (the _icons.html macro uses them)."""
    env.globals["icon_svg"] = render_icon  # type: ignore[attr-defined]
    env.globals["row_methods"] = row_methods  # type: ignore[attr-defined]
