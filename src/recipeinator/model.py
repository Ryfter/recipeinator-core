"""Recipe data model and safe identifiers."""

from __future__ import annotations

from collections.abc import Iterable
import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta
import re
import unicodedata

INFO_FIELDS: tuple[str, ...] = (
    "Recipe ID", "Source type", "Source", "Source relation", "Creator", "Family",
    "Friend of", "Shared by", "Book", "Page", "Video timestamp", "Servings",
    "Prep time", "Cook time", "Total time", "Category", "Cuisine", "Difficulty",
    "Status", "Flag", "Rating", "Review", "Made", "Tags", "Cookbooks", "Variant of",
    "Variant", "Version", "Captured", "Capture type", "Conversion", "Import review",
)

# How a recipe first came in. Set by the importers; shown in Recipe Info.
CAPTURE_TYPES: tuple[str, ...] = (
    "Photo", "Web page", "PDF", "Document", "Text", "Video", "Typed", "Other app file", "Zip import",
)

# Display labels for stored Recipe Info keys whose stored name stays (it is also a Sheet column).
INFO_LABELS: dict[str, str] = {"Book": "Cookbook"}

STATUS_VALUES: tuple[str, ...] = (
    "Untested", "Regular rotation", "Occasional rotation", "Occasional", "Do not use",
)

FLAG_VALUES: tuple[str, ...] = ("Thumbs up", "Thumbs down")
RATING_VALUES: tuple[str, ...] = ("1", "2", "3", "4", "5")
REVIEW_MAX_CHARS = 280
VERSION_MAX_CHARS = 60

MADE_MAX_ENTRIES = 1000
MADE_EARLIEST = date(1900, 1, 1)
MADE_PERIODS: tuple[tuple[str, str], ...] = (
    ("all", "All time"),
    ("12m", "12 months"),
    ("6m", "6 months"),
    ("90d", "90 days"),
    ("30d", "30 days"),
)

_MADE_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII)

SOURCE_TYPES: tuple[str, ...] = ("Family", "Friend", "Video", "Website", "Cookbook")

# Older names still read (old recipes, Sheet rows); each one becomes the current name.
SOURCE_TYPE_ALIASES: dict[str, str] = {"recipe book": "Cookbook"}


def normalize_source_type(value: str) -> str:
    """The current name for a Source type: 'Recipe book' (any case) becomes 'Cookbook'."""
    text = (value or "").strip()
    alias = SOURCE_TYPE_ALIASES.get(text.casefold())
    if alias is not None:
        return alias
    for name in SOURCE_TYPES:
        if name.casefold() == text.casefold():
            return name
    return text

SOURCE_RELATIONS: tuple[str, ...] = ("Based on", "Inspired by", "Modified from")

SOURCE_DETAIL_FIELDS: tuple[str, ...] = (
    "Source",
    "Source relation",
    "Creator",
    "Family",
    "Friend of",
    "Shared by",
    "Book",
    "Page",
    "Video timestamp",
)

SOURCE_FOLLOW_UP: dict[str, tuple[str, ...]] = {
    "Family": ("Family", "Shared by"),
    "Friend": ("Friend of", "Shared by"),
    "Video": ("Creator", "Source", "Source relation", "Video timestamp"),
    "Website": ("Source", "Source relation", "Creator"),
    "Cookbook": ("Book", "Page", "Creator", "Shared by"),
}

SLUG_MAX = 80

_WINDOWS_RESERVED: frozenset[str] = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)


@dataclass(frozen=True)
class Ingredient:
    amount: str | None
    unit: str | None
    name: str
    preparation: str | None


@dataclass
class Recipe:
    title: str
    recipe_id: str
    info: dict[str, str] = field(default_factory=dict)
    ingredients: list[Ingredient] = field(default_factory=list)
    instructions: list[str] = field(default_factory=list)
    story: str | None = None
    picture: str | None = None
    notes: str | None = None
    source_note: str | None = None
    ingredient_groups: dict[int, str] = field(default_factory=dict)
    instruction_groups: dict[int, str] = field(default_factory=dict)
    extra_pictures: list[str] = field(default_factory=list)


_MD_LINK_RE = re.compile(
    r"^\[((?:\\.|[^\]])*)\]\((https?://(?:[^\s\"<>()]|\([^\s\"<>()]*\))+)\)$"
)
_BARE_HTTP_RE = re.compile(r"^https?://[^\s\"<>]+$")
_BARE_WWW_RE = re.compile(r"^www\.[^\s\"<>]+$")
_U_TAG_RE = re.compile(r"</?u>", re.IGNORECASE)
_MD_ESCAPE_RE = re.compile(r"\\([!\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~])")


def source_link(value: str | None) -> tuple[str, str | None]:
    """(display text, safe href or None) for a Source value."""
    if value is None:
        return ("", None)
    text = value.strip()
    if not text:
        return ("", None)

    match = _MD_LINK_RE.match(text)
    if match:
        raw_label, url = match.group(1), match.group(2)
        cleaned = _U_TAG_RE.sub("", raw_label)
        cleaned = _MD_ESCAPE_RE.sub(r"\1", cleaned).strip()
        return (cleaned or url, url)

    if _BARE_HTTP_RE.match(text):
        return (text, text)

    if _BARE_WWW_RE.match(text):
        return (text, f"https://{text}")

    return (text, None)


def _subtract_months(day: date, months: int) -> date:
    total = day.year * 12 + (day.month - 1) - months
    year, zero_month = divmod(total, 12)
    month = zero_month + 1
    max_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, max_day))


def parse_made(value: str | None) -> list[date]:
    """Leniently parse a comma-separated Made value into valid dates in stored order."""
    if not value:
        return []
    result: list[date] = []
    for part in value.split(","):
        cleaned = part.strip()
        if not cleaned or _MADE_ISO_RE.fullmatch(cleaned) is None:
            continue
        try:
            parsed = date.fromisoformat(cleaned)
        except ValueError:
            continue
        if parsed < MADE_EARLIEST:
            continue
        result.append(parsed)
    return result


def format_made(dates: Iterable[date]) -> str:
    """Format an iterable of dates into the canonical comma-separated Made value."""
    return ", ".join(d.isoformat() for d in dates)


def period_start(period: str, today: date) -> date | None:
    """Return the inclusive start date for a Top 10 period, or None for all time."""
    if period == "12m":
        return _subtract_months(today, 12)
    if period == "6m":
        return _subtract_months(today, 6)
    if period == "90d":
        return today - timedelta(days=90)
    if period == "30d":
        return today - timedelta(days=30)
    return None


def recipe_pictures(recipe: Recipe) -> list[str]:
    """All picture paths, lead (recipe.picture) first, then extra_pictures; blanks dropped, stripped."""
    pics: list[str] = []
    if recipe.picture is not None:
        lead = recipe.picture.strip()
        if lead:
            pics.append(lead)
    for raw in recipe.extra_pictures:
        if raw is None:
            continue
        cleaned = raw.strip()
        if cleaned:
            pics.append(cleaned)
    return pics


def slug_id(title: str, taken: set[str]) -> str:
    """Lowercase ASCII slug; capped, Windows-safe, adds -2, -3 on collision; never empty."""
    folded = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    folded = re.sub(r"['\u2019\"]", "", folded)
    base = re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-") or "recipe"
    if len(base) > SLUG_MAX:
        if base[SLUG_MAX] == "-":
            base = base[:SLUG_MAX]
        else:
            cut = base.rfind("-", 0, SLUG_MAX)
            base = base[:cut] if cut > 0 else base[:SLUG_MAX]
        base = base.rstrip("-")
    if base in _WINDOWS_RESERVED:
        base = f"{base}-recipe"
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"
