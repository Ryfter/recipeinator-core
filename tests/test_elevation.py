"""Tests for recipeinator.elevation, using entries picked from the bundled table."""

from __future__ import annotations

import csv
import dataclasses
import gzip
from importlib.resources import files
from pathlib import Path

import pytest

import recipeinator.elevation as elevation
from recipeinator.elevation import (
    CREDIT,
    ElevationChoice,
    choose_elevation,
    lookup_elevation,
    normalize_zip,
    table_size,
)


def _rows() -> list[tuple[str, int]]:
    resource = files("recipeinator").joinpath("data", elevation.DATA_NAME)
    with resource.open("rb") as raw, gzip.GzipFile(fileobj=raw, mode="rb") as gz:
        text = gz.read().decode("utf-8-sig")
    return [
        (row["zip"], int(row["elevation_ft"]))
        for row in csv.DictReader(text.splitlines())
    ]


def _clamped(value: int) -> int:
    return max(0, min(elevation.MAX_FEET, value))


def _missing_code() -> str:
    known = {code for code, _feet in _rows()}
    candidate = 0
    while True:
        code = f"{candidate:05d}"
        if code not in known:
            return code
        candidate += 1


def _zip_choice_example() -> tuple[str, int, str]:
    for code, raw_feet in _rows():
        feet = _clamped(raw_feet)
        message = (
            f"Using {feet:,} ft looked up from your saved zip code. This is the middle of "
            "the zip area, not your house; enter feet to override."
        )
        if code not in message:
            return code, feet, message
    raise AssertionError("no table entry suitable for a choice test")


def test_credit_names_sources_in_one_sentence() -> None:
    assert "Census" in CREDIT
    assert "ZCTA" in CREDIT
    assert "Gazetteer" in CREDIT
    assert "NOAA" in CREDIT
    assert "ETOPO 2022" in CREDIT
    assert "public domain" in CREDIT
    assert CREDIT.count(".") == 1
    assert CREDIT.endswith(".")


def test_module_docstring_credits_sources_and_limits() -> None:
    doc = elevation.__doc__ or ""
    assert "Census" in doc
    assert "ETOPO 2022" in doc
    assert "public domain" in doc
    assert "interior point" in doc
    assert "not the owner's house" in doc


def test_constants() -> None:
    assert elevation.DATA_NAME == "zip_elevation.csv.gz"
    assert isinstance(elevation.MAX_FEET, int)
    assert elevation.MAX_FEET > 0


def test_normalize_accepts_plain_and_plus_four_forms() -> None:
    code, _feet = _rows()[0]
    assert normalize_zip(code) == code
    assert normalize_zip(f"  {code}\t") == code
    assert normalize_zip(f"{code}-1234") == code
    assert normalize_zip(f" {code}-9999 ") == code


def test_normalize_rejects_other_forms_without_echoing_input() -> None:
    code, _feet = _rows()[0]
    unicode_digits = "".join(chr(0x660 + offset) for offset in range(1, 6))
    invalid = [
        "",
        "   ",
        "1" * 4,
        "1" * 6,
        "1" * 5 + "-" + "1" * 3,
        "1" * 5 + "-" + "1" * 5,
        "abcde",
        "bogus!",
        "12 345",
        f"{code}x",
        f"{code}-123x",
        unicode_digits,
    ]
    for bad in invalid:
        with pytest.raises(ValueError) as excinfo:
            normalize_zip(bad)
        assert str(excinfo.value) == "Zip code must be 5 digits, or ZIP+4."
        if bad.strip():
            assert bad.strip() not in str(excinfo.value)


def test_normalize_rejects_non_strings_without_echoing_input() -> None:
    with pytest.raises(ValueError) as excinfo:
        normalize_zip(None)  # type: ignore[arg-type]
    assert str(excinfo.value) == "Zip code must be 5 digits, or ZIP+4."


def test_lookup_returns_clamped_table_value() -> None:
    code, raw_feet = _rows()[0]
    assert lookup_elevation(code) == _clamped(raw_feet)
    assert lookup_elevation(f"{code}-1234") == _clamped(raw_feet)
    assert lookup_elevation(f" {code} ") == _clamped(raw_feet)


def test_lookup_unknown_returns_none() -> None:
    assert lookup_elevation(_missing_code()) is None


def test_lookup_invalid_propagates_without_echoing_input() -> None:
    bad = "bogus!"
    with pytest.raises(ValueError) as excinfo:
        lookup_elevation(bad)
    assert str(excinfo.value) == "Zip code must be 5 digits, or ZIP+4."
    assert bad not in str(excinfo.value)


def test_lookup_clamps_negative_table_entries_to_zero() -> None:
    negative = next(((code, feet) for code, feet in _rows() if feet < 0), None)
    assert negative is not None
    code, _feet = negative
    assert lookup_elevation(code) == 0


def test_lookup_clamps_above_maximum(monkeypatch: pytest.MonkeyPatch) -> None:
    code = "7" * 5
    monkeypatch.setattr(
        elevation, "_load_table", lambda: {code: elevation.MAX_FEET + 777}
    )
    assert lookup_elevation(code) == elevation.MAX_FEET


def test_lookup_clamps_below_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    code = "7" * 5
    monkeypatch.setattr(elevation, "_load_table", lambda: {code: -42})
    assert lookup_elevation(code) == 0


def test_table_size_matches_bundled_csv() -> None:
    assert table_size() == len(_rows())
    assert table_size() > 0
    assert table_size() == table_size()


def test_choose_manual_always_wins() -> None:
    code, _feet = _rows()[0]
    choice = choose_elevation(4242, code)
    assert choice == ElevationChoice(elevation_ft=4242, source="manual", message=None)
    assert choose_elevation(0, code).source == "manual"
    assert choose_elevation(0, code).elevation_ft == 0
    assert choose_elevation(12, "bogus!") == ElevationChoice(
        elevation_ft=12, source="manual", message=None
    )


def test_choose_without_manual_or_saved_zip() -> None:
    expected = (
        "Please enter an elevation in feet to build an altitude prompt, or save "
        "home_zip in your config file to fill it in from your zip code."
    )
    for saved in (None, ""):
        choice = choose_elevation(None, saved)
        assert choice == ElevationChoice(
            elevation_ft=None, source="none", message=expected
        )


def test_choose_unknown_saved_zip() -> None:
    missing = _missing_code()
    expected = (
        "Your saved zip code is not in the bundled table (some PO box and "
        "business zip codes are missing). Please enter the elevation in feet."
    )
    choice = choose_elevation(None, missing)
    assert choice == ElevationChoice(
        elevation_ft=None, source="none", message=expected
    )
    assert choice.message is not None
    assert missing not in choice.message


def test_choose_from_saved_zip() -> None:
    code, feet, expected = _zip_choice_example()
    choice = choose_elevation(None, code)
    assert choice == ElevationChoice(
        elevation_ft=feet, source="zip", message=expected
    )
    assert choice.message is not None
    assert code not in choice.message
    assert choose_elevation(None, f"{code}-1234").source == "zip"


def test_elevation_choice_is_frozen() -> None:
    choice = choose_elevation(12, None)
    with pytest.raises(dataclasses.FrozenInstanceError):
        choice.source = "manual"  # type: ignore[misc]


def test_module_has_no_logging_or_web_import() -> None:
    source = Path(str(elevation.__file__)).read_text(encoding="utf-8")
    assert "import logging" not in source
    assert "getLogger" not in source
    assert "fastapi" not in source.casefold()
