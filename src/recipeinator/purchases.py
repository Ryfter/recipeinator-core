"""Purchase history storage, unit-price calculations, and comparisons."""

from __future__ import annotations

import csv
import io
import math
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

__all__ = [
    "ItemPriceSummary",
    "PricePoint",
    "Purchase",
    "RecipeCostEstimate",
    "ShoppingPriceSummary",
    "StoreStat",
    "UnitPrice",
    "add_purchase",
    "delete_purchase",
    "estimate_recipe_cost",
    "format_unit_price",
    "item_key",
    "known_items",
    "known_stores",
    "last_used_store",
    "list_purchases",
    "price_history",
    "shopping_price_summary",
    "store_comparison",
    "to_csv",
    "unit_price",
]

_COLUMNS = (
    "id, item, store, bought_on, price_cents, quantity, "
    "size_amount, size_unit, upc, note"
)
_ALLOWED_UNITS = ("oz", "lb", "g", "kg", "ml", "l", "fl oz", "ct", "each")
_WEIGHT_TO_LB = {"oz": 16.0, "lb": 1.0, "g": 453.592, "kg": 0.453592}
_VOLUME_TO_FL_OZ = {"fl oz": 1.0, "ml": 29.5735, "l": 0.0295735}
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_UPC_RE = re.compile(r"\d{8,14}")


def _text(value: object) -> str:
    return "" if value is None else str(value)


def _collapse(value: object) -> str:
    return " ".join(_text(value).split())


def _unit_key(value: object) -> str:
    text = _collapse(value).lower()
    if text.endswith("."):
        text = text[:-1].strip()
    return text


def _parse_date(value: object, field_name: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if _DATE_RE.fullmatch(text):
            try:
                return date.fromisoformat(text)
            except ValueError:
                pass
    raise ValueError(f"{field_name} must be a valid ISO date (YYYY-MM-DD)")


@dataclass(frozen=True)
class Purchase:
    id: int
    item: str
    store: str
    bought_on: date
    price_cents: int
    quantity: int
    size_amount: float | None
    size_unit: str
    upc: str
    note: str


@dataclass(frozen=True)
class UnitPrice:
    value: float
    label: str


@dataclass(frozen=True, init=False)
class PricePoint:
    date: date
    store: str
    value: float | None
    label: str
    price_cents: int

    def __init__(self, *args: object, **kwargs: object) -> None:
        fields = ("date", "store", "value", "label", "price_cents")
        aliases = {
            "bought_on": "date",
            "purchased_on": "date",
            "unit_price": "value",
            "unit_price_value": "value",
            "unit_value": "value",
            "unit": "label",
            "unit_label": "label",
            "price": "price_cents",
            "total_cents": "price_cents",
        }
        values: dict[str, object] = {}
        if len(args) == 4 and isinstance(args[2], UnitPrice):
            values = {
                "date": args[0],
                "store": args[1],
                "value": args[2],
                "price_cents": args[3],
            }
        else:
            if len(args) > len(fields):
                raise TypeError(
                    f"PricePoint expected at most {len(fields)} arguments, "
                    f"got {len(args)}"
                )
            values.update(zip(fields, args))
        for key, value in kwargs.items():
            name = aliases.get(key, key)
            if name not in fields:
                raise TypeError(f"unexpected keyword argument {key!r}")
            if name in values:
                raise TypeError(f"multiple values for argument {name!r}")
            values[name] = value
        if "date" not in values:
            raise TypeError("missing required argument 'date'")

        raw_value = values.get("value")
        if isinstance(raw_value, UnitPrice):
            values.setdefault("label", raw_value.label)
            raw_value = raw_value.value

        raw_date = values["date"]
        if isinstance(raw_date, datetime):
            parsed_date = raw_date.date()
        elif isinstance(raw_date, date):
            parsed_date = raw_date
        elif isinstance(raw_date, str):
            parsed_date = _parse_date(raw_date, "date")
        else:
            raise TypeError("date must be a date or ISO date string")

        object.__setattr__(self, "date", parsed_date)
        object.__setattr__(self, "store", _text(values.get("store")))
        object.__setattr__(
            self, "value", None if raw_value is None else float(raw_value)
        )
        object.__setattr__(self, "label", _text(values.get("label")))
        object.__setattr__(
            self, "price_cents", int(values.get("price_cents", 0) or 0)
        )

    @property
    def bought_on(self) -> date:
        return self.date

    @property
    def unit_price(self) -> UnitPrice | None:
        if self.value is None:
            return None
        return UnitPrice(self.value, self.label)

    @property
    def unit_price_value(self) -> float | None:
        return self.value

    @property
    def unit_value(self) -> float | None:
        return self.value

    @property
    def unit_label(self) -> str:
        return self.label

    @property
    def price(self) -> int:
        return self.price_cents


@dataclass(frozen=True, init=False)
class StoreStat:
    store: str
    count: int
    latest_value: float
    average_value: float
    label: str = field(default="", compare=False)

    def __init__(self, *args: object, **kwargs: object) -> None:
        fields = ("store", "count", "latest_value", "average_value", "label")
        aliases = {
            "purchases": "count",
            "purchase_count": "count",
            "purchases_count": "count",
            "num_purchases": "count",
            "n": "count",
            "latest": "latest_value",
            "latest_price": "latest_value",
            "latest_unit_price": "latest_value",
            "average": "average_value",
            "avg": "average_value",
            "average_price": "average_value",
            "avg_price": "average_value",
            "average_unit_price": "average_value",
            "avg_unit_price": "average_value",
            "unit_label": "label",
        }
        if len(args) > len(fields):
            raise TypeError(
                f"StoreStat expected at most {len(fields)} arguments, "
                f"got {len(args)}"
            )
        values: dict[str, object] = dict(zip(fields, args))
        for key, value in kwargs.items():
            name = aliases.get(key, key)
            if name not in fields:
                raise TypeError(f"unexpected keyword argument {key!r}")
            if name in values:
                raise TypeError(f"multiple values for argument {name!r}")
            values[name] = value

        latest_raw = values.get("latest_value", 0.0)
        latest_label = ""
        if isinstance(latest_raw, UnitPrice):
            latest_label = latest_raw.label
            latest_raw = latest_raw.value
        average_raw = values.get("average_value", 0.0)
        average_label = ""
        if isinstance(average_raw, UnitPrice):
            average_label = average_raw.label
            average_raw = average_raw.value

        label_value = values.get("label")
        if label_value is None:
            label_value = latest_label or average_label

        object.__setattr__(self, "store", _text(values.get("store")))
        object.__setattr__(self, "count", int(values.get("count", 0) or 0))
        object.__setattr__(
            self,
            "latest_value",
            0.0 if latest_raw is None else float(latest_raw),
        )
        object.__setattr__(
            self,
            "average_value",
            0.0 if average_raw is None else float(average_raw),
        )
        object.__setattr__(self, "label", _text(label_value))

    @property
    def purchases(self) -> int:
        return self.count

    @property
    def purchase_count(self) -> int:
        return self.count

    @property
    def purchases_count(self) -> int:
        return self.count

    @property
    def latest(self) -> float:
        return self.latest_value

    @property
    def latest_price(self) -> float:
        return self.latest_value

    @property
    def latest_unit_price(self) -> float:
        return self.latest_value

    @property
    def average(self) -> float:
        return self.average_value

    @property
    def avg(self) -> float:
        return self.average_value

    @property
    def average_price(self) -> float:
        return self.average_value

    @property
    def average_unit_price(self) -> float:
        return self.average_value

    @property
    def unit_label(self) -> str:
        return self.label


def _price_to_cents(price: object) -> int:
    if price is None or isinstance(price, bool):
        raise ValueError("price is required")
    if isinstance(price, str):
        text = price.strip()
        if text.startswith("$"):
            text = text[1:].strip()
        if not text:
            raise ValueError("price is required")
        try:
            amount = Decimal(text.replace(",", ""))
        except InvalidOperation:
            raise ValueError(f"price is invalid: {price!r}") from None
    elif isinstance(price, Decimal):
        amount = price
    elif isinstance(price, int):
        amount = Decimal(price)
    elif isinstance(price, float):
        if not math.isfinite(price):
            raise ValueError(f"price is invalid: {price!r}")
        amount = Decimal(str(price))
    else:
        raise ValueError(f"price is invalid: {price!r}")

    if not amount.is_finite():
        raise ValueError(f"price is invalid: {price!r}")
    if amount < 0:
        raise ValueError("price must not be negative")
    if amount > Decimal("100000"):
        raise ValueError("price must not exceed 100000")
    cents = (amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(cents)


def _quantity_value(quantity: object) -> int:
    if isinstance(quantity, bool):
        raise ValueError("quantity must be a positive whole number")
    if isinstance(quantity, float) and not quantity.is_integer():
        raise ValueError("quantity must be a positive whole number")
    if isinstance(quantity, Decimal) and quantity != quantity.to_integral_value():
        raise ValueError("quantity must be a positive whole number")
    try:
        value = int(quantity.strip()) if isinstance(quantity, str) else int(quantity)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("quantity must be a positive whole number") from None
    if value <= 0:
        raise ValueError("quantity must be greater than 0")
    if value > 10000:
        raise ValueError("quantity must be at most 10000")
    return value


def _size_amount_value(size_amount: object) -> float | None:
    if size_amount is None:
        return None
    if isinstance(size_amount, str) and not size_amount.strip():
        return None
    if isinstance(size_amount, bool):
        raise ValueError("size_amount must be greater than 0")
    try:
        if isinstance(size_amount, str):
            amount = Decimal(size_amount.strip().replace(",", ""))
        else:
            amount = Decimal(str(size_amount))
    except InvalidOperation:
        raise ValueError("size_amount must be greater than 0") from None
    if not amount.is_finite() or amount <= 0:
        raise ValueError("size_amount must be greater than 0")
    return float(amount)


def _most_common_label(labels: list[str]) -> str:
    counts: dict[str, int] = {}
    for label in labels:
        counts[label] = counts.get(label, 0) + 1
    if not counts:
        return ""
    return max(counts, key=lambda label: counts[label])


def _purchase_from_row(row: object) -> Purchase:
    bought_raw = row[3]
    if isinstance(bought_raw, datetime):
        bought = bought_raw.date()
    elif isinstance(bought_raw, date):
        bought = bought_raw
    else:
        bought = _parse_date(_text(bought_raw)[:10], "bought_on")

    size_raw = row[6]
    if size_raw is None or size_raw == "":
        size_amount = None
    else:
        size_amount = float(size_raw)

    return Purchase(
        id=int(row[0]),
        item=_text(row[1]),
        store=_text(row[2]),
        bought_on=bought,
        price_cents=int(row[4]) if row[4] is not None else 0,
        quantity=int(row[5]) if row[5] is not None else 1,
        size_amount=size_amount,
        size_unit=_text(row[7]),
        upc=_text(row[8]),
        note=_text(row[9]),
    )


def _fetch(conn: sqlite3.Connection, order_by: str) -> list[Purchase]:
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM purchases ORDER BY {order_by}"
    ).fetchall()
    return [_purchase_from_row(row) for row in rows]


def add_purchase(
    conn: sqlite3.Connection,
    *,
    item: str,
    price: str | int | float | Decimal,
    bought_on: str | date,
    store: str = "",
    quantity: int = 1,
    size_amount: int | float | str | None = None,
    size_unit: str = "",
    upc: str = "",
    note: str = "",
) -> int:
    item_text = _collapse(item)
    if not item_text:
        raise ValueError("item must not be blank")
    if len(item_text) > 120:
        raise ValueError("item must be at most 120 characters")

    store_text = _collapse(store)
    if len(store_text) > 80:
        raise ValueError("store must be at most 80 characters")

    price_cents = _price_to_cents(price)
    quantity_value = _quantity_value(quantity)
    bought = _parse_date(bought_on, "bought_on")
    if bought > date.today() + timedelta(days=1):
        raise ValueError("bought_on must not be more than 1 day in the future")

    size_value = _size_amount_value(size_amount)
    size_unit_text = _unit_key(size_unit)
    if size_unit_text and size_unit_text not in _ALLOWED_UNITS:
        raise ValueError(
            "size_unit must be one of: " + ", ".join(_ALLOWED_UNITS)
        )

    upc_text = _text(upc).strip()
    if upc_text and not _UPC_RE.fullmatch(upc_text):
        raise ValueError("upc must be 8 to 14 digits")

    note_text = _text(note)
    if len(note_text) > 200:
        raise ValueError("note must be at most 200 characters")

    cursor = conn.execute(
        "INSERT INTO purchases "
        "(item, store, bought_on, price_cents, quantity, "
        "size_amount, size_unit, upc, note) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            item_text,
            store_text,
            bought.isoformat(),
            price_cents,
            quantity_value,
            size_value,
            size_unit_text,
            upc_text,
            note_text,
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)


def list_purchases(
    conn: sqlite3.Connection,
    *,
    item: str | None = None,
    store: str | None = None,
    since: str | date | None = None,
    limit: int = 200,
) -> list[Purchase]:
    if limit is None:
        limit_value = None
    else:
        if isinstance(limit, bool) or (
            isinstance(limit, float) and not limit.is_integer()
        ):
            raise ValueError("limit must be a non-negative integer")
        try:
            limit_value = int(limit)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("limit must be a non-negative integer") from None
        if limit_value < 0:
            raise ValueError("limit must not be negative")

    since_date = _parse_date(since, "since") if since is not None else None
    item_filter = item_key(item) if item is not None else None
    store_filter = _collapse(store).casefold() if store is not None else None

    result: list[Purchase] = []
    for purchase in _fetch(conn, "bought_on DESC, id DESC"):
        if item_filter is not None and item_key(purchase.item) != item_filter:
            continue
        if (
            store_filter is not None
            and _collapse(purchase.store).casefold() != store_filter
        ):
            continue
        if since_date is not None and purchase.bought_on < since_date:
            continue
        result.append(purchase)
    return result if limit_value is None else result[:limit_value]


def delete_purchase(conn: sqlite3.Connection, purchase_id: int) -> bool:
    cursor = conn.execute(
        "DELETE FROM purchases WHERE id = ?", (purchase_id,)
    )
    conn.commit()
    return cursor.rowcount > 0


def item_key(name: str) -> str:
    text = _collapse(name).lower()
    if not text:
        return ""
    words = text.split(" ")
    last = words[-1]
    if len(last) > 3 and last.endswith("ies") and last[-4] not in "aeiou":
        last = last[:-3] + "y"
    elif len(last) > 2 and last.endswith(
        ("ches", "shes", "sses", "xes", "zes", "oes")
    ):
        last = last[:-2]
    elif (
        len(last) > 1
        and last.endswith("s")
        and not last.endswith(("ss", "us", "is"))
    ):
        last = last[:-1]
    words[-1] = last
    return " ".join(words)


def unit_price(p: Purchase) -> UnitPrice | None:
    if p is None:
        return None
    try:
        quantity = float(p.quantity)
        dollars = float(p.price_cents) / 100
    except (AttributeError, TypeError, ValueError):
        return None
    if (
        quantity <= 0
        or not math.isfinite(quantity)
        or not math.isfinite(dollars)
    ):
        return None

    if p.size_amount is not None:
        try:
            total_size = float(p.size_amount) * quantity
        except (TypeError, ValueError):
            return None
        if total_size <= 0 or not math.isfinite(total_size):
            return None
        unit = _unit_key(p.size_unit)
        if unit in _WEIGHT_TO_LB:
            pounds = total_size / _WEIGHT_TO_LB[unit]
            return UnitPrice(dollars / pounds, "$/lb")
        if unit in _VOLUME_TO_FL_OZ:
            fluid_ounces = total_size / _VOLUME_TO_FL_OZ[unit]
            return UnitPrice(dollars / fluid_ounces, "$/fl oz")

    return UnitPrice(dollars / quantity, "each")


def price_history(conn: sqlite3.Connection, item: str) -> list[PricePoint]:
    key = item_key(item)
    if not key:
        return []
    points: list[PricePoint] = []
    for purchase in _fetch(conn, "bought_on ASC, id ASC"):
        if item_key(purchase.item) != key:
            continue
        price = unit_price(purchase)
        points.append(
            PricePoint(
                date=purchase.bought_on,
                store=purchase.store,
                value=price.value if price is not None else None,
                label=price.label if price is not None else "",
                price_cents=purchase.price_cents,
            )
        )
    return points


def store_comparison(
    conn: sqlite3.Connection, item: str
) -> list[StoreStat]:
    key = item_key(item)
    if not key:
        return []

    pairs: list[tuple[Purchase, UnitPrice]] = []
    for purchase in _fetch(conn, "bought_on ASC, id ASC"):
        if item_key(purchase.item) != key:
            continue
        price = unit_price(purchase)
        if price is not None:
            pairs.append((purchase, price))
    if not pairs:
        return []

    common_label = _most_common_label([price.label for _, price in pairs])
    groups: dict[str, list[tuple[Purchase, UnitPrice]]] = {}
    for purchase, price in pairs:
        if price.label != common_label:
            continue
        group_key = _collapse(purchase.store).casefold()
        groups.setdefault(group_key, []).append((purchase, price))

    stats: list[StoreStat] = []
    for group in groups.values():
        display = _collapse(group[0][0].store) or "(no store)"
        latest_purchase, latest_price = max(
            group, key=lambda pair: (pair[0].bought_on, pair[0].id)
        )
        average = sum(price.value for _, price in group) / len(group)
        stats.append(
            StoreStat(
                store=display,
                count=len(group),
                latest_value=latest_price.value,
                average_value=average,
                label=common_label,
            )
        )
    stats.sort(
        key=lambda stat: (stat.average_value, stat.store.casefold(), stat.store)
    )
    return stats


def known_stores(conn: sqlite3.Connection) -> list[str]:
    seen: dict[str, str] = {}
    for purchase in _fetch(conn, "id ASC"):
        display = _collapse(purchase.store)
        if display:
            seen.setdefault(display.casefold(), display)
    return sorted(seen.values(), key=lambda value: (value.casefold(), value))


def known_items(conn: sqlite3.Connection) -> list[str]:
    seen: dict[str, str] = {}
    for purchase in _fetch(conn, "id ASC"):
        key = item_key(purchase.item)
        if key:
            seen.setdefault(key, _collapse(purchase.item))
    return sorted(seen.values(), key=lambda value: (value.casefold(), value))


_FORMULA_LEADING = ("=", "+", "-", "@", "\t", "\r")
_FORMULA_STRIPPED_LEADING = ("=", "+", "-", "@")


def _csv_safe_text(value: object) -> str:
    text = _text(value)
    if not text:
        return ""
    stripped = text.lstrip()
    if text[0] in _FORMULA_LEADING or (
        stripped and stripped[0] in _FORMULA_STRIPPED_LEADING
    ):
        return f"'{text}"
    return text


def _money(value: object) -> str:
    try:
        cents = int(value)
    except (TypeError, ValueError, OverflowError):
        return _csv_safe_text(value)
    sign = "-" if cents < 0 else ""
    absolute = abs(cents)
    return f"{sign}{absolute // 100}.{absolute % 100:02d}"


def _fmt_number(value: object) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return _csv_safe_text(_text(value).strip())
    if math.isfinite(number) and number.is_integer():
        return str(int(number))
    return str(number)


def _date_text(value: object) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return _csv_safe_text(_text(value).strip())


def to_csv(purchases: list[Purchase]) -> str:
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(
        ["date", "item", "store", "price", "quantity", "size", "unit", "upc", "note"]
    )
    for purchase in purchases:
        writer.writerow(
            [
                _date_text(purchase.bought_on),
                _csv_safe_text(purchase.item),
                _csv_safe_text(purchase.store),
                _money(purchase.price_cents),
                _fmt_number(purchase.quantity),
                _fmt_number(purchase.size_amount),
                _csv_safe_text(purchase.size_unit),
                _csv_safe_text(purchase.upc),
                _csv_safe_text(purchase.note),
            ]
        )
    return output.getvalue()


# ---------------------------------------------------------------------------
# Shopping-list price summaries & recipe cost-per-serving estimates
# ---------------------------------------------------------------------------

_ING_WEIGHT_TO_LB: dict[str, float] = {
    "oz": 1.0 / 16.0,
    "ounce": 1.0 / 16.0,
    "ounces": 1.0 / 16.0,
    "lb": 1.0,
    "lbs": 1.0,
    "pound": 1.0,
    "pounds": 1.0,
    "g": 1.0 / 453.592,
    "gram": 1.0 / 453.592,
    "grams": 1.0 / 453.592,
    "kg": 1.0 / 0.453592,
    "kilogram": 1.0 / 0.453592,
    "kilograms": 1.0 / 0.453592,
}

_ING_VOLUME_TO_FL_OZ: dict[str, float] = {
    "fl oz": 1.0,
    "fluid ounce": 1.0,
    "fluid ounces": 1.0,
    "ml": 1.0 / 29.5735,
    "milliliter": 1.0 / 29.5735,
    "milliliters": 1.0 / 29.5735,
    "l": 1.0 / 0.0295735,
    "liter": 1.0 / 0.0295735,
    "liters": 1.0 / 0.0295735,
    "cup": 8.0,
    "cups": 8.0,
    "tbsp": 0.5,
    "tablespoon": 0.5,
    "tablespoons": 0.5,
    "tsp": 1.0 / 6.0,
    "teaspoon": 1.0 / 6.0,
    "teaspoons": 1.0 / 6.0,
    "pt": 16.0,
    "pint": 16.0,
    "pints": 16.0,
    "qt": 32.0,
    "quart": 32.0,
    "quarts": 32.0,
    "gal": 128.0,
    "gallon": 128.0,
    "gallons": 128.0,
}

_COUNT_UNITS: frozenset[str] = frozenset(
    {
        "",
        "each",
        "ct",
        "count",
        "piece",
        "pieces",
        "whole",
        "can",
        "cans",
        "package",
        "packages",
        "pkg",
        "bunch",
        "bunches",
        "head",
        "heads",
        "clove",
        "cloves",
        "stick",
        "sticks",
        "slice",
        "slices",
        "stalk",
        "stalks",
        "sprig",
        "sprigs",
        "sheet",
        "sheets",
        "packet",
        "packets",
        "bag",
        "bags",
        "box",
        "boxes",
        "jar",
        "jars",
        "bottle",
        "bottles",
    }
)

_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")


@dataclass(frozen=True)
class ItemPriceSummary:
    item_key: str
    latest_unit_price: UnitPrice
    latest_display: str
    latest_store: str
    cheapest_store: str
    cheapest_unit_price: UnitPrice | None
    cheapest_display: str
    estimated_cost: float


@dataclass(frozen=True)
class ShoppingPriceSummary:
    by_key: dict[str, ItemPriceSummary]
    estimated_total: float | None
    priced_count: int
    unpriced_count: int
    total_count: int


@dataclass(frozen=True)
class RecipeCostEstimate:
    per_serving: float
    total_cost: float
    servings: float
    priced_count: int
    total_count: int
    display: str
    basis: str
    tooltip: str


def format_unit_price(price: UnitPrice | None) -> str:
    """Format a UnitPrice as '$X.XX/lb', '$X.XX/fl oz', or '$X.XX each'."""
    if price is None or not math.isfinite(price.value):
        return ""
    label = _collapse(price.label)
    if label == "each":
        return f"${price.value:.2f} each"
    if label.startswith("$/"):
        return f"${price.value:.2f}{label[1:]}"
    if label:
        return f"${price.value:.2f} {label}"
    return f"${price.value:.2f}"


def _parse_amount_number(raw: object) -> float | None:
    """Parse an ingredient amount string ('1 1/2', '3/4', '2-3', '2.5') into a float."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if math.isfinite(val) and val > 0 else None
    text = _collapse(raw)
    if not text:
        return None
    # Range like "2-3" or "2 to 3" -> midpoint.
    range_match = re.fullmatch(
        r"(\d+(?:\.\d+)?(?:\s+\d+/\d+|/\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?(?:\s+\d+/\d+|/\d+)?)",
        text,
        re.IGNORECASE,
    )
    if range_match:
        lo = _parse_amount_number(range_match.group(1))
        hi = _parse_amount_number(range_match.group(2))
        if lo is not None and hi is not None:
            return (lo + hi) / 2.0
    # Mixed fraction like "1 1/2"
    mixed = re.fullmatch(r"(\d+)\s+(\d+)/(\d+)", text)
    if mixed:
        denom = int(mixed.group(3))
        if denom > 0:
            return int(mixed.group(1)) + int(mixed.group(2)) / denom
    # Simple fraction like "3/4"
    frac = re.fullmatch(r"(\d+)/(\d+)", text)
    if frac:
        denom = int(frac.group(2))
        if denom > 0:
            return int(frac.group(1)) / denom
    try:
        val = float(text)
    except ValueError:
        return None
    return val if math.isfinite(val) and val > 0 else None


def _estimate_line_cost(
    purchase: Purchase,
    up: UnitPrice,
    amount: object = "",
    unit: object = "",
    *,
    fallback_package: bool = True,
) -> float | None:
    """Estimate cost of an ingredient or shopping-list line from a recorded purchase."""
    qty_num = _parse_amount_number(amount)
    unit_norm = _unit_key(unit)

    if qty_num is not None:
        if up.label == "$/lb" and unit_norm in _ING_WEIGHT_TO_LB:
            return qty_num * _ING_WEIGHT_TO_LB[unit_norm] * up.value
        if up.label == "$/fl oz" and unit_norm in _ING_VOLUME_TO_FL_OZ:
            return qty_num * _ING_VOLUME_TO_FL_OZ[unit_norm] * up.value
        if up.label == "each" and unit_norm in _COUNT_UNITS:
            return qty_num * up.value

    if not fallback_package:
        return None
    # For a shopping list item with no compatible unit, use the per-package price.
    pkg_qty = max(1, int(purchase.quantity or 1))
    return (float(purchase.price_cents) / 100.0) / pkg_qty


def _group_purchases_by_key(conn: sqlite3.Connection) -> dict[str, list[Purchase]]:
    grouped: dict[str, list[Purchase]] = {}
    for purchase in _fetch(conn, "bought_on ASC, id ASC"):
        key = item_key(purchase.item)
        if key:
            grouped.setdefault(key, []).append(purchase)
    return grouped


def _summary_for_group(
    key: str,
    group: list[Purchase],
    *,
    amount: object = "",
    unit: object = "",
) -> ItemPriceSummary | None:
    pairs: list[tuple[Purchase, UnitPrice]] = []
    for p in group:
        up = unit_price(p)
        if up is not None:
            pairs.append((p, up))
    if not pairs:
        return None

    latest_purchase, latest_up = max(
        pairs, key=lambda pair: (pair[0].bought_on, pair[0].id)
    )
    common_label = _most_common_label([up.label for _, up in pairs])
    comparable_with_store = [
        (p, up)
        for p, up in pairs
        if up.label == common_label and _collapse(p.store)
    ]
    cheapest_store = ""
    cheapest_up: UnitPrice | None = None
    cheapest_display = ""
    if comparable_with_store:
        cheap_p, cheap_up = min(
            comparable_with_store,
            key=lambda pair: (pair[1].value, pair[0].store.casefold()),
        )
        cheapest_store = _collapse(cheap_p.store)
        cheapest_up = cheap_up
        cheapest_display = (
            f"cheapest at {cheapest_store} {format_unit_price(cheap_up)}"
        )

    est = _estimate_line_cost(
        latest_purchase, latest_up, amount=amount, unit=unit, fallback_package=True
    )
    if est is None:
        est = (float(latest_purchase.price_cents) / 100.0) / max(
            1, int(latest_purchase.quantity or 1)
        )

    return ItemPriceSummary(
        item_key=key,
        latest_unit_price=latest_up,
        latest_display=format_unit_price(latest_up),
        latest_store=_collapse(latest_purchase.store),
        cheapest_store=cheapest_store,
        cheapest_unit_price=cheapest_up,
        cheapest_display=cheapest_display,
        estimated_cost=est,
    )


def shopping_price_summary(
    conn: sqlite3.Connection,
    items: list[tuple[str, str, str]],
) -> ShoppingPriceSummary:
    """Compute per-item recorded price info and an estimated total for a shopping list.

    ``items`` is a list of ``(name, amount, unit)`` tuples (both recipe lines
    and extra items).
    """
    grouped = _group_purchases_by_key(conn)
    by_key: dict[str, ItemPriceSummary] = {}
    total_dollars = 0.0
    priced = 0
    unpriced = 0

    for name, amount, unit in items:
        key = item_key(name)
        group = grouped.get(key) if key else None
        if not group:
            unpriced += 1
            continue
        summary = _summary_for_group(key, group, amount=amount, unit=unit)
        if summary is None:
            unpriced += 1
            continue
        by_key[key] = summary
        total_dollars += summary.estimated_cost
        priced += 1

    return ShoppingPriceSummary(
        by_key=by_key,
        estimated_total=round(total_dollars, 2) if priced > 0 else None,
        priced_count=priced,
        unpriced_count=unpriced,
        total_count=len(items),
    )


def _parse_servings(raw: object) -> float | None:
    text = _collapse(raw)
    if not text:
        return None
    range_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)", text, re.IGNORECASE)
    if range_match:
        lo = float(range_match.group(1))
        hi = float(range_match.group(2))
        if lo > 0 and hi > 0:
            return (lo + hi) / 2.0
    match = _NUMBER_RE.search(text)
    if not match:
        return None
    value = float(match.group(0))
    return value if math.isfinite(value) and value > 0 else None


def estimate_recipe_cost(
    conn: sqlite3.Connection, recipe: object
) -> RecipeCostEstimate | None:
    """Estimate cost per serving from recorded unit prices.

    Returns ``None`` if servings is missing/invalid, the recipe has no
    ingredients, or fewer than half of the ingredients have a matching
    recorded unit price.
    """
    info = getattr(recipe, "info", None) or {}
    servings = _parse_servings(info.get("Servings") if isinstance(info, dict) else "")
    if servings is None or servings <= 0:
        return None

    ingredients = [
        ing
        for ing in (getattr(recipe, "ingredients", None) or ())
        if _collapse(getattr(ing, "name", ""))
    ]
    total_count = len(ingredients)
    if total_count == 0:
        return None

    grouped = _group_purchases_by_key(conn)
    if not grouped:
        return None

    total_cost = 0.0
    priced_count = 0

    for ing in ingredients:
        key = item_key(getattr(ing, "name", ""))
        group = grouped.get(key) if key else None
        if not group:
            continue
        pairs: list[tuple[Purchase, UnitPrice]] = []
        for p in group:
            up = unit_price(p)
            if up is not None:
                pairs.append((p, up))
        if not pairs:
            continue
        latest_purchase, latest_up = max(
            pairs, key=lambda pair: (pair[0].bought_on, pair[0].id)
        )
        cost = _estimate_line_cost(
            latest_purchase,
            latest_up,
            amount=getattr(ing, "amount", ""),
            unit=getattr(ing, "unit", ""),
            fallback_package=False,
        )
        if cost is None:
            continue
        total_cost += cost
        priced_count += 1

    # Skip when fewer than half the ingredients are priced.
    if priced_count == 0 or priced_count * 2 < total_count:
        return None

    per_serving = total_cost / servings
    display = f"About ${per_serving:.2f} per serving"
    basis = f"based on {priced_count} of {total_count} ingredients"
    tooltip = (
        f"Estimated from recorded purchase prices ({basis}). "
        "Prices are estimates and vary by store."
    )
    return RecipeCostEstimate(
        per_serving=round(per_serving, 2),
        total_cost=round(total_cost, 2),
        servings=servings,
        priced_count=priced_count,
        total_count=total_count,
        display=display,
        basis=basis,
        tooltip=tooltip,
    )


def last_used_store(store: object) -> str:
    """Return the last-used store name from settings or the most recent purchase."""
    getter = getattr(store, "get_setting", None)
    if callable(getter):
        try:
            saved = getter("last_purchase_store")
            if isinstance(saved, str) and saved.strip():
                return _collapse(saved)
        except Exception:
            pass
    conn = getattr(store, "_conn", store)
    if isinstance(conn, sqlite3.Connection):
        try:
            row = conn.execute(
                "SELECT store FROM purchases WHERE TRIM(store) <> '' "
                "ORDER BY bought_on DESC, id DESC LIMIT 1"
            ).fetchone()
            if row and row[0]:
                return _collapse(row[0])
        except sqlite3.Error:
            pass
    return ""
