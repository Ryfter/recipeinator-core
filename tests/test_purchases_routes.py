from __future__ import annotations

import csv
import inspect
import io
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from recipeinator.purchases import (
    Purchase,
    add_purchase,
    delete_purchase,
    item_key,
    known_items,
    known_stores,
    list_purchases,
    price_history,
    store_comparison,
    to_csv,
    unit_price,
)
from recipeinator.store import open_store

_SCHEMA = """
CREATE TABLE IF NOT EXISTS purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item TEXT NOT NULL,
    store TEXT NOT NULL DEFAULT '',
    bought_on TEXT NOT NULL,
    price_cents INTEGER NOT NULL,
    quantity INTEGER NOT NULL DEFAULT 1,
    size_amount REAL,
    size_unit TEXT NOT NULL DEFAULT '',
    upc TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
)
"""


@contextmanager
def _connection(db_path: Path) -> Iterator[sqlite3.Connection]:
    with open_store(db_path) as store:
        conn = store._conn
        conn.execute(_SCHEMA)
        conn.commit()
        yield conn


def _purchase(**overrides: object) -> Purchase:
    values: dict[str, object] = {
        "id": 1,
        "item": "Milk",
        "store": "Corner Store",
        "bought_on": date(2024, 1, 1),
        "price_cents": 100,
        "quantity": 1,
        "size_amount": None,
        "size_unit": "",
        "upc": "",
        "note": "",
    }
    values.update(overrides)
    return Purchase(**values)  # type: ignore[arg-type]


def _add(db_path: Path, **overrides: object) -> int:
    values: dict[str, object] = {
        "item": "Milk",
        "price": "3.49",
        "bought_on": "2024-01-01",
        "store": "Corner Store",
        "quantity": 1,
        "size_amount": None,
        "size_unit": "",
        "upc": "",
        "note": "",
    }
    values.update(overrides)
    with _connection(db_path) as conn:
        return add_purchase(conn, **values)  # type: ignore[arg-type]


def _create_app(db_path: Path):  # type: ignore[no-untyped-def]
    from recipeinator.web import create_app

    parameters = inspect.signature(create_app).parameters
    if "db_path" in parameters:
        return create_app(db_path=db_path)
    if parameters:
        return create_app(db_path)
    return create_app()


def _make_client(db_path: Path):  # type: ignore[no-untyped-def]
    app = _create_app(db_path)
    return TestClient(app), app


@pytest.fixture()
def purchase_db_path(tmp_path: Path) -> Path:
    return tmp_path / "purchases.db"


@pytest.fixture()
def client_and_db(tmp_path: Path):  # type: ignore[no-untyped-def]
    db_path = tmp_path / "app.db"
    client, _app = _make_client(db_path)
    return client, db_path


def _csrf_token(client: TestClient) -> str:
    response = client.get("/purchases")
    assert response.status_code == 200
    match = re.search(r'name="csrf_token" value="([^"]*)"', response.text)
    if match and match.group(1):
        return match.group(1)
    app = getattr(client, "app", None)
    token = getattr(getattr(app, "state", None), "csrf_token", "")
    assert token
    return str(token)


def _post_add(client: TestClient, **overrides: object) -> object:
    data: dict[str, object] = {
        "item": "Milk",
        "store": "Corner Store",
        "bought_on": date.today().isoformat(),
        "price": "3.49",
        "quantity": "1",
        "size_amount": "",
        "size_unit": "",
        "note": "",
        "csrf_token": _csrf_token(client),
    }
    data.update(overrides)
    return client.post(
        "/purchases/add", data=data, follow_redirects=False
    )


# ---------------------------------------------------------------------------
# Table / function tests
# ---------------------------------------------------------------------------


def test_add_purchase_stores_values_and_parses_price(
    purchase_db_path: Path,
) -> None:
    with _connection(purchase_db_path) as conn:
        milk_id = add_purchase(
            conn,
            item="  Milk  ",
            price="$3.49",
            bought_on="2024-01-01",
            store="  Corner   Store ",
            quantity=2,
            size_amount="16",
            size_unit="OZ",
            upc="012345678",
            note="weekly shop",
        )
        add_purchase(
            conn,
            item="Eggs",
            price="2.005",
            bought_on="2024-01-02",
            store="Other Store",
        )
        add_purchase(
            conn,
            item="Coffee",
            price="$1,234.56",
            bought_on="2024-01-03",
            store="Other Store",
        )

        by_item = {purchase.item: purchase for purchase in list_purchases(conn)}
        milk = by_item["Milk"]
        assert milk.id == milk_id
        assert milk.store == "Corner Store"
        assert milk.price_cents == 349
        assert milk.quantity == 2
        assert milk.size_amount == 16.0
        assert milk.size_unit == "oz"
        assert milk.upc == "012345678"
        assert milk.note == "weekly shop"
        assert by_item["Eggs"].price_cents == 201
        assert by_item["Coffee"].price_cents == 123456


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"item": ""}, "item must not be blank"),
        ({"item": "x" * 121}, "item must be at most 120"),
        ({"store": "x" * 81}, "store must be at most 80"),
        ({"price": ""}, "price is required"),
        ({"price": "not-a-price"}, "price is invalid"),
        ({"price": "-1.00"}, "price must not be negative"),
        ({"price": "100001"}, "price must not exceed"),
        ({"bought_on": "2024-02-30"}, "must be a valid ISO date"),
        ({"bought_on": "01/01/2024"}, "must be a valid ISO date"),
        ({"quantity": 0}, "quantity must be greater than 0"),
        ({"quantity": "two"}, "quantity must be a positive whole number"),
        ({"quantity": 1.5}, "quantity must be a positive whole number"),
        ({"size_amount": "0"}, "size_amount must be greater than 0"),
        ({"size_amount": "abc"}, "size_amount must be greater than 0"),
        ({"size_unit": "stone"}, "size_unit must be one of"),
        ({"upc": "123"}, "upc must be 8 to 14 digits"),
        ({"note": "x" * 201}, "note must be at most 200"),
    ],
)
def test_add_purchase_validation_errors(
    purchase_db_path: Path, overrides: dict[str, object], message: str
) -> None:
    values: dict[str, object] = {
        "item": "Milk",
        "price": "3.49",
        "bought_on": "2024-01-01",
        "store": "Corner Store",
        "quantity": 1,
        "size_amount": None,
        "size_unit": "",
        "upc": "",
        "note": "",
    }
    values.update(overrides)
    with _connection(purchase_db_path) as conn, pytest.raises(
        ValueError, match=re.escape(message)
    ):
        add_purchase(conn, **values)  # type: ignore[arg-type]


def test_add_purchase_rejects_far_future_date(purchase_db_path: Path) -> None:
    future = (date.today() + timedelta(days=2)).isoformat()
    with _connection(purchase_db_path) as conn, pytest.raises(
        ValueError, match="must not be more than 1 day in the future"
    ):
        add_purchase(conn, item="Milk", price="1.00", bought_on=future)


def test_list_purchases_order_filters_since_and_limit(
    purchase_db_path: Path,
) -> None:
    with _connection(purchase_db_path) as conn:
        add_purchase(
            conn,
            item="Milk",
            price="3.00",
            bought_on="2024-01-01",
            store="Corner Store",
        )
        add_purchase(
            conn,
            item="Eggs",
            price="2.00",
            bought_on="2024-01-03",
            store="Other Store",
        )
        add_purchase(
            conn,
            item="Milk",
            price="4.00",
            bought_on="2024-01-03",
            store="Corner Store",
        )

        all_purchases = list_purchases(conn)
        assert [(p.item, p.bought_on.isoformat()) for p in all_purchases] == [
            ("Milk", "2024-01-03"),
            ("Eggs", "2024-01-03"),
            ("Milk", "2024-01-01"),
        ]
        assert len(list_purchases(conn, item="milks")) == 2
        assert len(list_purchases(conn, item="MILK")) == 2
        assert len(list_purchases(conn, store="corner store")) == 2
        assert len(list_purchases(conn, since="2024-01-03")) == 2
        assert [p.item for p in list_purchases(conn, limit=1)] == ["Milk"]
        assert list_purchases(conn, limit=0) == []

        with pytest.raises(ValueError, match="limit must not be negative"):
            list_purchases(conn, limit=-1)
        with pytest.raises(
            ValueError, match="limit must be a non-negative integer"
        ):
            list_purchases(conn, limit=1.5)  # type: ignore[arg-type]


def test_delete_purchase(purchase_db_path: Path) -> None:
    with _connection(purchase_db_path) as conn:
        purchase_id = add_purchase(
            conn,
            item="Milk",
            price="3.49",
            bought_on="2024-01-01",
            store="Corner Store",
        )
        assert delete_purchase(conn, purchase_id) is True
        assert list_purchases(conn) == []
        assert delete_purchase(conn, purchase_id) is False
        assert delete_purchase(conn, 9999) is False


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("", ""),
        ("Milk", "milk"),
        ("Eggs", "egg"),
        ("Berries", "berry"),
        ("Peaches", "peach"),
        ("Tomatoes", "tomato"),
        ("Boxes", "box"),
        ("Glass", "glass"),
        ("Rice", "rice"),
        ("  Whole   Milk ", "whole milk"),
    ],
)
def test_item_key(name: str, expected: str) -> None:
    assert item_key(name) == expected


@pytest.mark.parametrize(
    (
        "price_cents",
        "quantity",
        "size_amount",
        "size_unit",
        "expected_value",
        "expected_label",
    ),
    [
        (800, 1, 16, "oz", 8.0, "$/lb"),
        (800, 2, 8, "oz", 8.0, "$/lb"),
        (1000, 1, 1, "lb", 10.0, "$/lb"),
        (900, 1, 453.592, "g", 9.0, "$/lb"),
        (1000, 1, 1, "kg", 4.53592, "$/lb"),
        (100, 1, 29.5735, "ml", 1.0, "$/fl oz"),
        (338, 1, 1, "l", 0.1, "$/fl oz"),
        (400, 1, 8, "fl oz", 0.5, "$/fl oz"),
        (600, 3, 12, "ct", 2.0, "each"),
        (1000, 4, None, "", 2.5, "each"),
    ],
)
def test_unit_price_conversions(
    price_cents: int,
    quantity: int,
    size_amount: float | None,
    size_unit: str,
    expected_value: float,
    expected_label: str,
) -> None:
    purchase = _purchase(
        price_cents=price_cents,
        quantity=quantity,
        size_amount=size_amount,
        size_unit=size_unit,
    )
    result = unit_price(purchase)
    assert result is not None
    assert result.value == pytest.approx(expected_value, abs=0.001)
    assert result.label == expected_label


def test_unit_price_none_purchase() -> None:
    assert unit_price(None) is None  # type: ignore[arg-type]


def test_price_history_order_grouping_and_fields(
    purchase_db_path: Path,
) -> None:
    with _connection(purchase_db_path) as conn:
        add_purchase(
            conn,
            item="Milk",
            price="4.00",
            bought_on="2024-02-01",
            store="Other Store",
        )
        add_purchase(
            conn,
            item="Milk",
            price="3.00",
            bought_on="2024-01-01",
            store="Corner Store",
        )
        add_purchase(
            conn,
            item="Eggs",
            price="2.00",
            bought_on="2024-01-01",
            store="Corner Store",
        )
        add_purchase(
            conn,
            item="Milks",
            price="2.00",
            bought_on="2024-01-01",
            store="Third Store",
        )

        history = price_history(conn, "milk")
        assert [point.date.isoformat() for point in history] == [
            "2024-01-01",
            "2024-01-01",
            "2024-02-01",
        ]
        assert [point.store for point in history] == [
            "Corner Store",
            "Third Store",
            "Other Store",
        ]
        assert [point.value for point in history] == [3.0, 2.0, 4.0]
        assert [point.label for point in history] == ["each", "each", "each"]
        assert [point.price_cents for point in history] == [300, 200, 400]
        assert price_history(conn, "Unobtanium") == []
        assert price_history(conn, "   ") == []


def test_store_comparison_ordering_latest_average_and_no_store(
    purchase_db_path: Path,
) -> None:
    with _connection(purchase_db_path) as conn:
        add_purchase(
            conn,
            item="Milk",
            price="2.00",
            bought_on="2024-01-01",
            store="",
        )
        add_purchase(
            conn,
            item="Milk",
            price="3.00",
            bought_on="2024-01-01",
            store="Cheap Store",
        )
        add_purchase(
            conn,
            item="Milk",
            price="5.00",
            bought_on="2024-02-01",
            store="Cheap Store",
        )
        add_purchase(
            conn,
            item="Milk",
            price="6.00",
            bought_on="2024-01-01",
            store="Expensive Store",
        )
        add_purchase(
            conn,
            item="Milk",
            price="8.00",
            bought_on="2024-02-01",
            store="Expensive Store",
        )

        stats = store_comparison(conn, "Milk")
        assert [stat.store for stat in stats] == [
            "(no store)",
            "Cheap Store",
            "Expensive Store",
        ]
        assert [stat.count for stat in stats] == [1, 2, 2]
        assert [stat.latest_value for stat in stats] == [2.0, 5.0, 8.0]
        assert [stat.average_value for stat in stats] == [2.0, 4.0, 7.0]
        assert [stat.label for stat in stats] == ["each", "each", "each"]
        assert store_comparison(conn, "   ") == []


def test_store_comparison_uses_most_common_unit_label(
    purchase_db_path: Path,
) -> None:
    with _connection(purchase_db_path) as conn:
        add_purchase(
            conn,
            item="Rice",
            price="2.00",
            bought_on="2024-01-01",
            store="Store A",
        )
        add_purchase(
            conn,
            item="Rice",
            price="4.00",
            bought_on="2024-01-01",
            store="Store B",
        )
        add_purchase(
            conn,
            item="Rice",
            price="4.00",
            bought_on="2024-01-01",
            store="Store C",
            size_amount=16,
            size_unit="oz",
        )
        stats = store_comparison(conn, "Rice")
        assert [stat.store for stat in stats] == ["Store A", "Store B"]


def test_known_stores_and_items(purchase_db_path: Path) -> None:
    with _connection(purchase_db_path) as conn:
        assert known_stores(conn) == []
        assert known_items(conn) == []
        add_purchase(
            conn,
            item="Milk",
            price="1.00",
            bought_on="2024-01-01",
            store="Corner Store",
        )
        add_purchase(
            conn,
            item="Eggs",
            price="1.00",
            bought_on="2024-01-01",
            store="Other Store",
        )
        add_purchase(
            conn,
            item="milk",
            price="1.00",
            bought_on="2024-01-02",
            store="corner store",
        )
        add_purchase(
            conn,
            item="Cheese",
            price="1.00",
            bought_on="2024-01-01",
            store="",
        )
        assert known_stores(conn) == ["Corner Store", "Other Store"]
        assert known_items(conn) == ["Cheese", "Eggs", "Milk"]


def test_to_csv(purchase_db_path: Path) -> None:
    with _connection(purchase_db_path) as conn:
        add_purchase(
            conn,
            item="Milk, whole",
            price="3.49",
            bought_on="2024-01-01",
            store="Corner Store",
            quantity=2,
            size_amount=16,
            size_unit="oz",
            upc="012345678",
            note="weekly, shop",
        )
        add_purchase(
            conn,
            item="Eggs",
            price="2.00",
            bought_on="2024-01-02",
            store="Other Store",
        )
        csv_text = to_csv(list_purchases(conn))
        rows = list(csv.reader(io.StringIO(csv_text)))
        assert rows[0] == [
            "date",
            "item",
            "store",
            "price",
            "quantity",
            "size",
            "unit",
            "upc",
            "note",
        ]
        assert rows[1] == [
            "2024-01-02",
            "Eggs",
            "Other Store",
            "2.00",
            "1",
            "",
            "",
            "",
            "",
        ]
        assert rows[2] == [
            "2024-01-01",
            "Milk, whole",
            "Corner Store",
            "3.49",
            "2",
            "16",
            "oz",
            "012345678",
            "weekly, shop",
        ]
        assert to_csv([]) == (
            "date,item,store,price,quantity,size,unit,upc,note\n"
        )


def _table_names(db_path: Path) -> set[str]:
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
        return {str(row[0]) for row in rows}
    finally:
        conn.close()


def test_fresh_database_has_purchases_table(tmp_path: Path) -> None:
    db_path = tmp_path / "fresh.db"
    _create_app(db_path)
    assert "purchases" in _table_names(db_path)
    with open_store(db_path) as store:
        purchase_id = add_purchase(
            store._conn,
            item="Milk",
            price="3.49",
            bought_on="2024-01-01",
            store="Corner Store",
        )
        assert purchase_id > 0
        assert len(list_purchases(store._conn)) == 1


def test_upgraded_database_has_purchases_table(tmp_path: Path) -> None:
    db_path = tmp_path / "upgraded.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE legacy_note (value TEXT NOT NULL)")
        conn.execute("INSERT INTO legacy_note (value) VALUES ('keep me')")
        conn.commit()
    finally:
        conn.close()

    _create_app(db_path)

    tables = _table_names(db_path)
    assert "purchases" in tables
    assert "legacy_note" in tables
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute("SELECT value FROM legacy_note").fetchone()
        assert row == ("keep me",)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Route tests
# ---------------------------------------------------------------------------


def test_purchases_page_empty_state_and_form(client_and_db) -> None:  # type: ignore[no-untyped-def]
    client, _db_path = client_and_db
    response = client.get("/purchases")
    assert response.status_code == 200
    text = response.text
    assert "No purchases yet" in text
    assert "Download CSV" in text
    assert 'href="/purchases.csv"' in text
    assert 'name="csrf_token"' in text
    assert 'name="item"' in text
    assert 'list="known-items"' in text
    assert 'id="known-items"' in text
    assert 'name="store"' in text
    assert 'list="known-stores"' in text
    assert 'id="known-stores"' in text
    assert 'name="bought_on"' in text
    assert 'type="date"' in text
    assert date.today().isoformat() in text
    assert 'name="price"' in text
    assert 'name="quantity"' in text
    assert 'value="1"' in text
    assert 'name="size_amount"' in text
    assert 'name="size_unit"' in text
    assert 'value="oz"' in text
    assert 'value="lb"' in text
    assert 'value="fl oz"' in text
    assert 'name="note"' in text


def test_add_purchase_via_form(client_and_db) -> None:  # type: ignore[no-untyped-def]
    client, _db_path = client_and_db
    response = _post_add(
        client,
        item="Milk",
        store="Corner Store",
        price="3.49",
        quantity="1",
        size_amount="16",
        size_unit="oz",
        note="weekly",
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("/purchases")

    page = client.get("/purchases")
    assert page.status_code == 200
    assert "$3.49" in page.text
    assert "$3.49/lb" in page.text
    assert "Corner Store" in page.text
    assert 'href="/purchases/item?name=Milk"' in page.text
    assert 'action="/purchases/delete"' in page.text
    assert 'name="id"' in page.text
    assert ">Delete</button>" in page.text
    assert 'value="Milk"' in page.text
    assert 'value="Corner Store"' in page.text


def test_add_purchase_validation_rerenders_with_400(client_and_db) -> None:  # type: ignore[no-untyped-def]
    client, _db_path = client_and_db
    token = _csrf_token(client)
    response = client.post(
        "/purchases/add",
        data={
            "item": "",
            "store": "Corner Store",
            "bought_on": date.today().isoformat(),
            "price": "3.49",
            "quantity": "1",
            "size_amount": "",
            "size_unit": "",
            "note": "",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "item must not be blank" in response.text
    assert 'name="item"' in response.text
    assert 'value="Corner Store"' in response.text

    bad_date = client.post(
        "/purchases/add",
        data={
            "item": "Milk",
            "store": "Corner Store",
            "date": "2024-02-30",
            "price": "3.49",
            "quantity": "1",
            "size_amount": "",
            "size_unit": "",
            "note": "",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert bad_date.status_code == 400
    assert "must be a valid ISO date" in bad_date.text


def test_delete_purchase_via_form(client_and_db) -> None:  # type: ignore[no-untyped-def]
    client, db_path = client_and_db
    purchase_id = _add(db_path, item="Milk", store="Corner Store")
    response = client.post(
        "/purchases/delete",
        data={"id": str(purchase_id), "csrf_token": _csrf_token(client)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("/purchases")
    with _connection(db_path) as conn:
        assert list_purchases(conn) == []
    page = client.get("/purchases")
    recent = page.text.split("Recent purchases", 1)[-1]
    assert "Milk" not in recent


def test_purchases_filters(client_and_db) -> None:  # type: ignore[no-untyped-def]
    client, db_path = client_and_db
    _add(db_path, item="Milk", store="Corner Store", price="3.00")
    _add(
        db_path,
        item="Eggs",
        store="Other Store",
        price="2.00",
        bought_on="2024-01-02",
    )

    milk_page = client.get("/purchases", params={"item": "Milk"})
    assert milk_page.status_code == 200
    recent = milk_page.text.split("Recent purchases", 1)[-1]
    assert "Milk" in recent
    assert "Eggs" not in recent

    eggs_page = client.get("/purchases", params={"store": "other store"})
    assert eggs_page.status_code == 200
    recent = eggs_page.text.split("Recent purchases", 1)[-1]
    assert "Eggs" in recent
    assert "Milk" not in recent


def test_purchase_item_page_chart_summary_and_comparison(client_and_db) -> None:  # type: ignore[no-untyped-def]
    client, db_path = client_and_db
    _add(
        db_path,
        item="Milk",
        store="Cheap Store",
        price="3.00",
        bought_on="2024-01-01",
    )
    _add(
        db_path,
        item="Milk",
        store="Other Store",
        price="4.00",
        bought_on="2024-02-01",
    )

    response = client.get("/purchases/item", params={"name": "Milk"})
    assert response.status_code == 200
    text = response.text
    assert "Purchases:" in text
    assert "First unit price:" in text
    assert "$3.00" in text
    assert "Latest unit price:" in text
    assert "$4.00" in text
    assert "33.3%" in text
    assert "Lowest unit price:" in text
    assert "Highest unit price:" in text
    assert "2024-01-01" in text
    assert "2024-02-01" in text

    svg_match = re.search(r"<svg.*?</svg>", text, flags=re.DOTALL)
    assert svg_match is not None
    svg = svg_match.group(0)
    assert "<title" in svg
    assert "Unit price history for Milk" in svg
    assert "<desc" in svg
    assert "<polyline" in svg
    assert "<circle" in svg
    assert "<rect" in svg
    assert "Cheap Store" in text
    assert "Other Store" in text
    assert "●" in text
    assert "■" in text
    assert "circle" in text
    assert "square" in text

    assert "Store comparison" in text
    assert "Cheapest" in text
    assert "25% cheaper than Other Store" in text


def test_purchase_item_unknown_item_is_friendly_200(client_and_db) -> None:  # type: ignore[no-untyped-def]
    client, _db_path = client_and_db
    response = client.get(
        "/purchases/item", params={"name": "Unobtanium"}
    )
    assert response.status_code == 200
    assert "Unobtanium" in response.text
    assert "No purchases" in response.text
    assert "<svg" not in response.text


def test_stores_overview(client_and_db) -> None:  # type: ignore[no-untyped-def]
    client, db_path = client_and_db
    _add(
        db_path,
        item="Milk",
        store="Cheap Store",
        price="2.00",
        bought_on="2024-01-01",
    )
    _add(
        db_path,
        item="Milk",
        store="Expensive Store",
        price="4.00",
        bought_on="2024-01-02",
    )
    _add(
        db_path,
        item="Eggs",
        store="Only Store",
        price="1.50",
        bought_on="2024-01-01",
    )

    response = client.get("/purchases/stores")
    assert response.status_code == 200
    text = response.text
    assert "Cheap Store" in text
    assert "Expensive Store" in text
    assert "Only Store" in text
    assert "$2.00" in text
    assert "$4.00" in text
    assert "$1.50" in text

    multi_section = text.split(
        "Items bought at two or more stores", 1
    )[-1]
    assert "Milk" in multi_section
    assert "Cheap Store" in multi_section
    assert "Expensive Store" in multi_section
    assert "50% cheaper than Expensive Store" in multi_section
    assert "Eggs" not in multi_section


def test_purchases_csv_route(client_and_db) -> None:  # type: ignore[no-untyped-def]
    client, db_path = client_and_db
    _add(
        db_path,
        item="Milk, whole",
        store="Corner Store",
        price="3.49",
        bought_on="2024-01-01",
        quantity=2,
        size_amount=16,
        size_unit="oz",
        upc="012345678",
        note="weekly, shop",
    )

    response = client.get("/purchases.csv")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="purchases.csv"'
    )
    lines = response.text.splitlines()
    assert lines[0] == "date,item,store,price,quantity,size,unit,upc,note"
    assert '"Milk, whole"' in response.text
    assert "3.49" in response.text
    assert '"weekly, shop"' in response.text
    assert "charset=utf-8" in response.headers["content-type"].lower()


def test_purchases_csv_escapes_formula_prefixes(client_and_db) -> None:  # type: ignore[no-untyped-def]
    import csv
    import io

    client, db_path = client_and_db
    _add(
        db_path,
        item="=HYPERLINK(\"https://example.com\",\"deal\")",
        store="+Store",
        price="4.50",
        bought_on="2024-02-01",
        quantity=1,
        size_amount=12,
        size_unit="oz",
        upc="012345678",
        note="  =CMD|' /C calc'!A0",
    )
    _add(
        db_path,
        item="-Discount Beans",
        store="@Market",
        price="2.00",
        bought_on="2024-02-02",
        note="\t=SUM(A1:A2)",
    )

    response = client.get("/purchases.csv")
    assert response.status_code == 200
    assert response.headers["content-type"].lower() == "text/csv; charset=utf-8"
    rows = list(csv.reader(io.StringIO(response.text)))
    assert rows[0] == ["date", "item", "store", "price", "quantity", "size", "unit", "upc", "note"]
    by_date = {row[0]: row for row in rows[1:]}
    r1 = by_date["2024-02-01"]
    assert r1[1].startswith("'=")
    assert r1[2] == "'+Store"
    assert r1[3] == "4.50"
    assert r1[4] == "1"
    assert r1[5] == "12"
    assert r1[6] == "oz"
    assert r1[7] == "012345678"
    assert r1[8] == "'  =CMD|' /C calc'!A0"

    r2 = by_date["2024-02-02"]
    assert r2[1] == "'-Discount Beans"
    assert r2[2] == "'@Market"
    assert r2[8] == "'\t=SUM(A1:A2)"


def test_nav_link_after_shopping(client_and_db) -> None:  # type: ignore[no-untyped-def]
    client, _db_path = client_and_db
    response = client.get("/purchases")
    assert response.status_code == 200
    shopping_index = response.text.find('<a href="/shopping">')
    prices_index = response.text.find('<a href="/purchases">Prices</a>')
    assert shopping_index != -1
    assert prices_index != -1
    assert shopping_index < prices_index
