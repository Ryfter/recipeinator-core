"""Receipt photo reading and barcode lookup for Recipeinator."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from recipeinator.ai_providers import default_supplier_factory

_ALLOWED_UNITS = frozenset({"oz", "lb", "g", "kg", "ml", "l", "fl oz", "ct", "each"})
_SUMMARY_WORDS = frozenset(
    {"subtotal", "total", "tax", "change", "balance", "visa", "mastercard", "debit", "cash"}
)
_NOTHING = "Nothing readable was found in that photo."


@dataclass(frozen=True)
class Line:
    item: str
    price: str
    quantity: float
    size_amount: float | None
    size_unit: str
    upc: str


@dataclass(frozen=True)
class Reading:
    ok: bool
    store: str
    bought_on: str
    lines: tuple[Line, ...]
    notes: tuple[str, ...]


@dataclass(frozen=True)
class Product:
    upc: str
    name: str
    brand: str
    size_amount: float | None
    size_unit: str


def build_prompt() -> str:
    template = (
        '{"store": "", "date": "YYYY-MM-DD", "items": [{"name": "", '
        '"price": 0.00, "quantity": 1, "size_amount": null, '
        '"size_unit": "", "upc": ""}]}'
    )
    return (
        "Read the photo and reply with ONLY a JSON object, with no other text:\n"
        f"{template}\n"
        "Include food and household purchases only. "
        "Skip subtotal, tax, total, payment, change, loyalty and card lines. "
        "Never include card numbers, names, addresses or phone numbers. "
        "price is the line total. Leave unknown fields empty rather than guessing. "
        "The photo may also be a single product or a barcode; then items holds "
        "that one product, with price 0 when none is visible."
    )


def valid_upc(code: str) -> str | None:
    if isinstance(code, bool):
        return None
    if isinstance(code, int):
        code = str(code)
    if not isinstance(code, str):
        return None
    digits = re.sub(r"[\s-]", "", code)
    if not digits or not digits.isascii() or not digits.isdigit():
        return None
    if len(digits) not in {8, 12, 13, 14}:
        return None
    total = 0
    for position, character in enumerate(reversed(digits[:-1]), start=1):
        digit = int(character)
        total += digit * 3 if position % 2 == 1 else digit
    check = (10 - (total % 10)) % 10
    return digits if check == int(digits[-1]) else None


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    text = text.replace("$", "").replace("€", "").replace("£", "").strip()
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"(?i)(usd|eur|gbp|cad|aud)$", "", text)
    if not text:
        return None
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        if re.fullmatch(r"-?\d{1,3}(,\d{3})+", text):
            text = text.replace(",", "")
        else:
            text = text.replace(",", ".")
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _clean_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = re.sub(r"\d{12,}", "", value)
    text = " ".join(text.split())
    return text[:limit].strip()


def _clean_date(value: Any, today: date) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) is None:
        return ""
    try:
        day = date.fromisoformat(text)
        limit_day = today.date() if isinstance(today, datetime) else today
        if day < date(2000, 1, 1) or day > limit_day + timedelta(days=1):
            return ""
    except (TypeError, ValueError, OverflowError):
        return ""
    return day.isoformat()


def _clean_size(amount_value: Any, unit_value: Any) -> tuple[float | None, str]:
    if not isinstance(unit_value, str):
        return None, ""
    unit = " ".join(unit_value.casefold().split()).replace(".", "").strip()
    unit = " ".join(unit.split())
    if unit not in _ALLOWED_UNITS:
        return None, ""
    amount = _to_float(amount_value)
    if amount is None or amount <= 0:
        return None, ""
    return amount, unit


def _extract_object(reply: Any) -> dict[str, Any] | None:
    if isinstance(reply, Mapping):
        return dict(reply)
    if isinstance(reply, (bytes, bytearray)):
        text = bytes(reply).decode("utf-8", errors="replace")
    elif isinstance(reply, str):
        text = reply
    elif reply is None:
        return None
    else:
        text = str(reply)
    decoder = json.JSONDecoder()
    for index, character in enumerate(text):
        if character != "{":
            continue
        try:
            parsed, _end = decoder.raw_decode(text[index:])
        except Exception:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def parse_reading(reply: str, *, today: date) -> Reading:
    data = _extract_object(reply)
    if data is None:
        return Reading(ok=False, store="", bought_on="", lines=(), notes=(_NOTHING,))

    store = _clean_text(data.get("store"), 80)
    bought_on = _clean_date(data.get("date"), today)

    raw_items: list[Any] | None = None
    for key in ("items", "lines", "products"):
        candidate = data.get(key)
        if isinstance(candidate, list):
            raw_items = candidate
            break
    if raw_items is None:
        return Reading(
            ok=False, store=store, bought_on=bought_on, lines=(), notes=(_NOTHING,)
        )

    lines: list[Line] = []
    dropped = 0
    missing_price = False

    for raw_item in raw_items:
        if len(lines) >= 200:
            dropped += 1
            continue
        if not isinstance(raw_item, Mapping):
            dropped += 1
            continue

        name = _clean_text(raw_item.get("name"), 120)
        if not name or name.casefold() in _SUMMARY_WORDS:
            dropped += 1
            continue

        price_value = raw_item.get("price")
        if (
            "price" not in raw_item
            or price_value is None
            or (isinstance(price_value, str) and not price_value.strip())
        ):
            price = "0.00"
            missing_price = True
        else:
            parsed_price = _to_float(price_value)
            if parsed_price is None or parsed_price < 0 or parsed_price > 100000:
                dropped += 1
                continue
            price = f"{parsed_price:.2f}"

        quantity = _to_float(raw_item.get("quantity"))
        if quantity is None or quantity <= 0:
            quantity = 1.0

        size_amount, size_unit = _clean_size(
            raw_item.get("size_amount"), raw_item.get("size_unit")
        )

        upc = ""
        upc_value = raw_item.get("upc")
        if isinstance(upc_value, (str, int)) and not isinstance(upc_value, bool):
            upc = valid_upc(upc_value) or ""

        lines.append(
            Line(
                item=name,
                price=price,
                quantity=float(quantity),
                size_amount=size_amount,
                size_unit=size_unit,
                upc=upc,
            )
        )

    notes: list[str] = []
    if dropped:
        notes.append(f"{dropped} item{'s were' if dropped != 1 else ' was'} dropped.")
    if missing_price and lines:
        notes.append("Some prices need filling in.")
    if not lines and not notes:
        notes.append(_NOTHING)

    return Reading(
        ok=bool(lines),
        store=store,
        bought_on=bought_on,
        lines=tuple(lines),
        notes=tuple(notes),
    )


def _provider_label(provider: Any, api_key: Any = None) -> str:
    label = ""
    if isinstance(provider, str):
        label = provider
    else:
        for attr in ("label", "id", "name"):
            value = getattr(provider, attr, None)
            if value is None:
                continue
            label = value if isinstance(value, str) else str(value)
            if label.strip():
                break
    label = " ".join(label.split())
    if label.casefold() == "none":
        label = ""
    if isinstance(api_key, str) and api_key:
        label = " ".join(label.replace(api_key, "").split())
    return label[:80].strip() or "Provider"


def read_photo(
    provider: Any,
    image: Path,
    *,
    today: date,
    supplier_factory: Any = None,
    api_key: Any = None,
) -> Reading:
    factory = supplier_factory if supplier_factory is not None else default_supplier_factory
    try:
        supplier = factory(provider, api_key)
        reply = supplier.complete(build_prompt(), images=[image])
    except Exception:
        label = _provider_label(provider, api_key)
        return Reading(
            ok=False,
            store="",
            bought_on="",
            lines=(),
            notes=(f"{label} could not read the photo.",),
        )
    return parse_reading(reply, today=today)


def _parse_quantity(value: Any) -> tuple[float | None, str]:
    if not isinstance(value, str):
        return None, ""
    match = re.fullmatch(
        r"\s*([0-9]+(?:[.,][0-9]+)?)\s*([A-Za-z][A-Za-z .]*)\s*", value
    )
    if match is None:
        return None, ""
    return _clean_size(_to_float(match.group(1)), match.group(2))


def lookup_barcode(
    code: str,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 8.0,
) -> Product | None:
    valid = valid_upc(code)
    if valid is None:
        return None
    url = (
        f"https://world.openfoodfacts.org/api/v2/product/{valid}.json"
        "?fields=product_name,brands,quantity"
    )
    try:
        with httpx.Client(transport=transport, timeout=timeout) as client:
            response = client.get(url, headers={"User-Agent": "Recipeinator"})
    except Exception:
        return None
    if response.status_code < 200 or response.status_code >= 300:
        return None
    try:
        data = response.json()
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("status") == 0 or data.get("status") == "0":
        return None
    product = data.get("product")
    if not isinstance(product, dict):
        return None
    name_value = product.get("product_name")
    if not isinstance(name_value, str):
        return None
    name = " ".join(name_value.split())
    if not name:
        return None
    brand_value = product.get("brands")
    brand = " ".join(brand_value.split()) if isinstance(brand_value, str) else ""
    size_amount, size_unit = _parse_quantity(product.get("quantity"))
    return Product(
        upc=valid,
        name=name,
        brand=brand,
        size_amount=size_amount,
        size_unit=size_unit,
    )
