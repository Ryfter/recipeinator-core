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


# ---------------------------------------------------------------------------
# Rule-based plain-text receipt parser
# ---------------------------------------------------------------------------

_TEXT_SKIP_WORDS = frozenset(
    {
        "subtotal",
        "sub total",
        "sub-total",
        "total",
        "grand total",
        "balance",
        "balance due",
        "tax",
        "sales tax",
        "change",
        "change due",
        "cash",
        "debit",
        "credit",
        "visa",
        "mastercard",
        "amex",
        "discover",
        "tender",
        "card",
        "savings",
        "you saved",
        "total savings",
        "loyalty",
        "rewards",
        "points",
        "coupon",
        "discount",
        "thank you",
        "thanks for shopping",
        "receipt",
        "approved",
        "auth",
        "reference",
        "items sold",
    }
)

_TRAILING_PRICE_RE = re.compile(
    r"^(?P<left>.+?)\s+\$?(?P<price>\d{1,5}\.\d{2})(?:\s*[A-Za-z])?\s*$"
)
_NEG_PRICE_RE = re.compile(r"(?:-\s*\$?\d+\.\d{2}|\$?\d+\.\d{2}\s*-)\s*[A-Za-z]?\s*$")
_QTY_PREFIX_RE = re.compile(
    r"^(?P<qty>\d{1,3})\s*(?:x|×|@)\s+(?P<rest>.+)$", re.IGNORECASE
)
_QTY_AT_UNIT_RE = re.compile(
    r"^(?P<qty>\d{1,3})\s*@\s*\$?\d+(?:\.\d{1,2})?\s+(?P<rest>.+)$", re.IGNORECASE
)
_QTY_SUFFIX_RE = re.compile(r"^(?P<rest>.+?)\s*(?:x|×)\s*(?P<qty>\d{1,3})$", re.IGNORECASE)
_WEIGHT_AT_RE = re.compile(
    r"^(?P<rest>.+?)\s+(?P<amt>\d+(?:\.\d+)?)\s*(?P<unit>lb|lbs|oz|kg|g)\s*@\s*\$?\d+(?:\.\d{1,2})?(?:/\w+)?$",
    re.IGNORECASE,
)
_INLINE_SIZE_RE = re.compile(
    r"\b(?P<amt>\d+(?:\.\d+)?)\s*(?P<unit>fl\s*oz|oz|lbs?|kg|g|ml|l|ct)\b\.?",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_US_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b")
_STORE_LABEL_RE = re.compile(r"^\s*store\s*:\s*(.+?)\s*$", re.IGNORECASE)
_DIVIDER_RE = re.compile(r"^[\s\-=*_#.]+$")


def _normalize_text_unit(raw: str) -> str:
    cleaned = " ".join(raw.casefold().replace(".", "").split())
    if cleaned == "lbs":
        return "lb"
    if cleaned in _ALLOWED_UNITS:
        return cleaned
    return ""


def _parse_receipt_date(text: str, today: date) -> str:
    iso = _ISO_DATE_RE.search(text)
    if iso:
        cleaned = _clean_date(iso.group(1), today)
        if cleaned:
            return cleaned
    us = _US_DATE_RE.search(text)
    if us:
        month, day_num, year_str = int(us.group(1)), int(us.group(2)), us.group(3)
        year = 2000 + int(year_str) if len(year_str) == 2 else int(year_str)
        try:
            candidate = date(year, month, day_num).isoformat()
        except ValueError:
            return ""
        return _clean_date(candidate, today)
    return ""


def _is_skip_line(name: str) -> bool:
    lowered = " ".join(name.casefold().split())
    if not lowered:
        return True
    if lowered in _TEXT_SKIP_WORDS:
        return True
    for word in (
        "subtotal",
        "sub total",
        "sub-total",
        "sales tax",
        "balance due",
        "change due",
        "you saved",
        "total savings",
        "thank you",
        "mastercard",
        "visa",
        "debit",
        "approved",
        "items sold",
    ):
        if word in lowered:
            return True
    if lowered.startswith(("total ", "tax ", "change ", "cash ", "card ", "savings ")):
        return True
    return False


def parse_receipt_text(text: str, *, today: date | None = None) -> Reading:
    """Parse pasted plain-text receipt lines into candidate purchase items."""
    ref_today = today if today is not None else date.today()
    if not isinstance(text, str) or not text.strip():
        return Reading(
            ok=False,
            store="",
            bought_on="",
            lines=(),
            notes=("Paste receipt lines with item names and prices.",),
        )

    store = ""
    bought_on = ""
    lines: list[Line] = []
    skipped = 0

    raw_lines = [line.strip() for line in text.splitlines() if line.strip()]
    for idx, raw in enumerate(raw_lines):
        if _DIVIDER_RE.fullmatch(raw):
            continue

        # Explicit "Store: ..." header
        store_match = _STORE_LABEL_RE.match(raw)
        if store_match and not store:
            store = _clean_text(store_match.group(1), 80)
            continue

        # Extract date if found on a header/date line
        if not bought_on:
            found_date = _parse_receipt_date(raw, ref_today)
            if found_date:
                bought_on = found_date
                if _TRAILING_PRICE_RE.match(raw) is None:
                    continue

        # Skip discounts / negative prices
        if _NEG_PRICE_RE.search(raw):
            skipped += 1
            continue

        # Support comma-separated "item, qty, price" or "item, price"
        parsed_line: Line | None = None
        if "\t" in raw:
            parts = [p.strip() for p in raw.split("\t") if p.strip()]
            if len(parts) >= 2:
                raw_price = _to_float(parts[-1])
                if raw_price is not None and 0 <= raw_price <= 100000:
                    qty_val = 1.0
                    name_part = parts[0]
                    if len(parts) >= 3:
                        q_try = _to_float(parts[1])
                        if q_try is not None and q_try > 0 and q_try <= 1000:
                            qty_val = float(q_try)
                    cleaned_name = _clean_text(name_part, 120)
                    if cleaned_name and not _is_skip_line(cleaned_name):
                        size_amt, size_unit = None, ""
                        m_size = _INLINE_SIZE_RE.search(cleaned_name)
                        if m_size:
                            size_amt = _to_float(m_size.group("amt"))
                            size_unit = _normalize_text_unit(m_size.group("unit"))
                        parsed_line = Line(
                            item=cleaned_name,
                            price=f"{raw_price:.2f}",
                            quantity=qty_val,
                            size_amount=size_amt,
                            size_unit=size_unit,
                            upc="",
                        )

        if parsed_line is None:
            match = _TRAILING_PRICE_RE.match(raw)
            if match is None:
                # Possible store name on the very first non-divider line
                if idx == 0 and not store and not any(ch.isdigit() for ch in raw):
                    candidate_store = _clean_text(raw, 80)
                    if candidate_store and not _is_skip_line(candidate_store):
                        store = candidate_store
                continue

            left = match.group("left").strip()
            price_val = _to_float(match.group("price"))
            if price_val is None or price_val < 0 or price_val > 100000:
                skipped += 1
                continue

            quantity = 1.0
            size_amount: float | None = None
            size_unit = ""

            # Check "Item 2 lb @ 1.99/lb"
            w_match = _WEIGHT_AT_RE.match(left)
            if w_match:
                left = w_match.group("rest").strip()
                size_amount = _to_float(w_match.group("amt"))
                size_unit = _normalize_text_unit(w_match.group("unit"))
            else:
                q_at = _QTY_AT_UNIT_RE.match(left)
                if q_at:
                    quantity = float(int(q_at.group("qty")))
                    left = q_at.group("rest").strip()
                else:
                    q_pre = _QTY_PREFIX_RE.match(left)
                    if q_pre:
                        quantity = float(int(q_pre.group("qty")))
                        left = q_pre.group("rest").strip()
                    else:
                        q_suf = _QTY_SUFFIX_RE.match(left)
                        if q_suf:
                            quantity = float(int(q_suf.group("qty")))
                            left = q_suf.group("rest").strip()

            cleaned_name = _clean_text(left, 120)
            if not cleaned_name or _is_skip_line(cleaned_name):
                skipped += 1
                continue

            if size_amount is None:
                m_size = _INLINE_SIZE_RE.search(cleaned_name)
                if m_size:
                    size_amount = _to_float(m_size.group("amt"))
                    size_unit = _normalize_text_unit(m_size.group("unit"))

            parsed_line = Line(
                item=cleaned_name,
                price=f"{price_val:.2f}",
                quantity=max(1.0, quantity),
                size_amount=size_amount,
                size_unit=size_unit,
                upc="",
            )

        if len(lines) < 200:
            lines.append(parsed_line)

    notes: list[str] = []
    if skipped:
        notes.append(
            f"{skipped} non-item line{'s were' if skipped != 1 else ' was'} skipped."
        )
    if not lines:
        notes.append("No item lines with prices were found in that text.")

    return Reading(
        ok=bool(lines),
        store=store,
        bought_on=bought_on,
        lines=tuple(lines),
        notes=tuple(notes),
    )
