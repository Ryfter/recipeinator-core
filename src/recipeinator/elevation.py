"""Offline US zip-to-elevation lookup for altitude prompts.

Data sources (public domain): United States Census Bureau 2026 ZCTA
Gazetteer internal points, sampled on NOAA NCEI ETOPO 2022 15-arc-second
relief. The elevation is the zip area's interior point,
not the owner's house; large rural mountain zip areas can be off by
hundreds of feet, and PO-box or business-only zip codes are missing
from the table.
"""

from __future__ import annotations

import csv
import functools
import gzip
import re
from dataclasses import dataclass
from importlib.resources import files

__all__ = [
    "CREDIT",
    "DATA_NAME",
    "MAX_FEET",
    "ElevationChoice",
    "choose_elevation",
    "lookup_elevation",
    "normalize_zip",
    "table_size",
]

DATA_NAME = "zip_elevation.csv.gz"
MAX_FEET = 15000
CREDIT = (
    "United States Census Bureau 2026 ZCTA Gazetteer internal points sampled on "
    "NOAA NCEI ETOPO 2022 relief (both public domain)."
)

_ZIP_RE = re.compile(r"[0-9]{5}(?:-[0-9]{4})?")


def normalize_zip(raw: str) -> str:
    """Return the 5-digit form of a zip code, or raise without echoing input."""
    if not isinstance(raw, str):
        raise ValueError("Zip code must be 5 digits, or ZIP+4.")
    stripped = raw.strip()
    if _ZIP_RE.fullmatch(stripped) is None:
        raise ValueError("Zip code must be 5 digits, or ZIP+4.")
    return stripped[:5]


@functools.cache
def _load_table() -> dict[str, int]:
    resource = files("recipeinator").joinpath("data", DATA_NAME)
    with resource.open("rb") as raw, gzip.GzipFile(fileobj=raw, mode="rb") as gz:
        text = gz.read().decode("utf-8-sig")
    table: dict[str, int] = {}
    for row in csv.DictReader(text.splitlines()):
        code = row["zip"]
        raw_feet = row["elevation_ft"]
        if not code or raw_feet in (None, ""):
            continue
        table[code] = int(raw_feet)
    return table


def table_size() -> int:
    """Return the number of zip codes in the bundled table."""
    return len(_load_table())


def lookup_elevation(zip_code: str) -> int | None:
    """Return clamped elevation in feet for a zip code, or None if absent."""
    code = normalize_zip(zip_code)
    value = _load_table().get(code)
    if value is None:
        return None
    return max(0, min(MAX_FEET, value))


@dataclass(frozen=True)
class ElevationChoice:
    elevation_ft: int | None
    source: str
    message: str | None


def choose_elevation(manual_ft: int | None, home_zip: str | None) -> ElevationChoice:
    """Choose manual elevation first, then a saved zip code, then neither."""
    if manual_ft is not None:
        return ElevationChoice(elevation_ft=manual_ft, source="manual", message=None)
    if not home_zip:
        return ElevationChoice(
            elevation_ft=None,
            source="none",
            message=(
                "Please enter an elevation in feet to build an altitude prompt, or save "
                "home_zip in your config file to fill it in from your zip code."
            ),
        )
    elevation_ft = lookup_elevation(home_zip)
    if elevation_ft is None:
        return ElevationChoice(
            elevation_ft=None,
            source="none",
            message=(
                "Your saved zip code is not in the bundled table (some PO box and "
                "business zip codes are missing). Please enter the elevation in feet."
            ),
        )
    return ElevationChoice(
        elevation_ft=elevation_ft,
        source="zip",
        message=(
            f"Using {elevation_ft:,} ft looked up from your saved zip code. This is the middle of "
            "the zip area, not your house; enter feet to override."
        ),
    )
