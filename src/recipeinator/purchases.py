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
    "PricePoint",
    "Purchase",
    "StoreStat",
    "UnitPrice",
    "add_purchase",
    "delete_purchase",
    "item_key",
    "known_items",
    "known_stores",
    "list_purchases",
    "price_history",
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


def _money(value: object) -> str:
    try:
        cents = int(value)
    except (TypeError, ValueError, OverflowError):
        return _text(value)
    sign = "-" if cents < 0 else ""
    absolute = abs(cents)
    return f"{sign}{absolute // 100}.{absolute % 100:02d}"


def _fmt_number(value: object) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return _text(value).strip()
    if math.isfinite(number) and number.is_integer():
        return str(int(number))
    return str(number)


def _date_text(value: object) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return _text(value).strip()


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
                _text(purchase.item),
                _text(purchase.store),
                _money(purchase.price_cents),
                _fmt_number(purchase.quantity),
                _fmt_number(purchase.size_amount),
                _text(purchase.size_unit),
                _text(purchase.upc),
                _text(purchase.note),
            ]
        )
    return output.getvalue()
