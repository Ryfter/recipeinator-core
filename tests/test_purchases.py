from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import pytest

from recipeinator.purchases import (
    PricePoint,
    Purchase,
    StoreStat,
    UnitPrice,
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


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.execute(
        """
        CREATE TABLE purchases (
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
    )
    yield connection
    connection.close()


def add(conn, **overrides):
    values = {
        "item": "Eggs",
        "price": "4.00",
        "bought_on": "2024-01-02",
        "store": "Safeway",
    }
    values.update(overrides)
    return add_purchase(conn, **values)


def make_purchase(**overrides):
    values = {
        "id": 1,
        "item": "Eggs",
        "store": "Safeway",
        "bought_on": date(2024, 1, 2),
        "price_cents": 400,
        "quantity": 1,
        "size_amount": 16.0,
        "size_unit": "oz",
        "upc": "",
        "note": "",
    }
    values.update(overrides)
    return Purchase(**values)


def test_add_purchase_returns_id_and_stores_normalized_row(conn):
    purchase_id = add(
        conn,
        item="  Large   Eggs ",
        store="  Safe   Way ",
        price="$3.005",
        bought_on=date(2024, 1, 2),
        quantity=2,
        size_amount=16,
        size_unit="OZ",
        upc="12345678",
        note="weekly shop",
    )

    assert purchase_id == 1
    assert list_purchases(conn) == [
        Purchase(
            id=1,
            item="Large Eggs",
            store="Safe Way",
            bought_on=date(2024, 1, 2),
            price_cents=301,
            quantity=2,
            size_amount=16.0,
            size_unit="oz",
            upc="12345678",
            note="weekly shop",
        )
    ]


def test_add_purchase_defaults(conn):
    add(conn, item="Milk", price=2, bought_on="2024-01-01", store="")

    purchase = list_purchases(conn)[0]
    assert purchase.store == ""
    assert purchase.quantity == 1
    assert purchase.size_amount is None
    assert purchase.size_unit == ""
    assert purchase.upc == ""
    assert purchase.note == ""


@pytest.mark.parametrize(
    "price,cents",
    [
        ("3.49", 349),
        ("$3.49", 349),
        (3.49, 349),
        (3, 300),
        ("3.005", 301),
        ("0", 0),
        (" $1,000.00 ", 100000),
        ("100000", 10000000),
    ],
)
def test_add_purchase_price_formats(conn, price, cents):
    add(conn, price=price)

    assert list_purchases(conn)[0].price_cents == cents


@pytest.mark.parametrize(
    "given,expected",
    [
        ("OZ", "oz"),
        ("Lb", "lb"),
        ("FL OZ", "fl oz"),
        (" fl  oz ", "fl oz"),
        ("CT", "ct"),
        ("Each", "each"),
        ("kg", "kg"),
    ],
)
def test_add_purchase_size_units_are_normalized(conn, given, expected):
    add(conn, size_amount=1, size_unit=given)

    assert list_purchases(conn)[0].size_unit == expected


def test_add_purchase_accepts_limits(conn):
    add(
        conn,
        item="a" * 120,
        store="s" * 80,
        price="100000",
        quantity=10000,
        size_amount=1,
        size_unit="oz",
        upc="1" * 14,
        note="n" * 200,
    )

    purchase = list_purchases(conn)[0]
    assert len(purchase.item) == 120
    assert len(purchase.store) == 80
    assert purchase.quantity == 10000
    assert len(purchase.upc) == 14
    assert len(purchase.note) == 200


@pytest.mark.parametrize(
    "overrides,message",
    [
        ({"item": ""}, "item must not be blank"),
        ({"item": "   "}, "item must not be blank"),
        ({"item": None}, "item must not be blank"),
        ({"item": "a" * 121}, "item must be at most 120"),
        ({"store": "s" * 81}, "store must be at most 80"),
        ({"price": None}, "price is required"),
        ({"price": ""}, "price is required"),
        ({"price": " $ "}, "price is required"),
        ({"price": -1}, "price must not be negative"),
        ({"price": "100000.01"}, "price must not exceed 100000"),
        ({"price": "abc"}, "price is invalid"),
        ({"quantity": 0}, "quantity must be greater than 0"),
        ({"quantity": -2}, "quantity must be greater than 0"),
        ({"quantity": 10001}, "quantity must be at most 10000"),
        ({"quantity": 1.5}, "quantity must be a positive whole number"),
        ({"quantity": "two"}, "quantity must be a positive whole number"),
        ({"bought_on": "2024-13-01"}, "bought_on must be a valid ISO date"),
        ({"bought_on": "01/01/2024"}, "bought_on must be a valid ISO date"),
        ({"bought_on": ""}, "bought_on must be a valid ISO date"),
        ({"bought_on": None}, "bought_on must be a valid ISO date"),
        (
            {
                "bought_on": (
                    date.today() + timedelta(days=2)
                ).isoformat()
            },
            "bought_on must not be more than 1 day in the future",
        ),
        ({"size_amount": 0}, "size_amount must be greater than 0"),
        ({"size_amount": -1}, "size_amount must be greater than 0"),
        ({"size_unit": "stones"}, "size_unit must be one of"),
        ({"size_unit": "pounds"}, "size_unit must be one of"),
        ({"upc": "1234567"}, "upc must be 8 to 14 digits"),
        ({"upc": "1" * 15}, "upc must be 8 to 14 digits"),
        ({"upc": "1234abcd"}, "upc must be 8 to 14 digits"),
        ({"note": "n" * 201}, "note must be at most 200"),
    ],
)
def test_add_purchase_validation(conn, overrides, message):
    values = {
        "item": "Eggs",
        "price": "4.00",
        "bought_on": "2024-01-02",
        "store": "Safeway",
    }
    values.update(overrides)

    with pytest.raises(ValueError, match=message):
        add_purchase(conn, **values)
    assert list_purchases(conn) == []


def test_add_purchase_allows_tomorrow_but_not_later(conn):
    tomorrow = date.today() + timedelta(days=1)

    add(conn, bought_on=tomorrow)

    assert list_purchases(conn)[0].bought_on == tomorrow
    with pytest.raises(ValueError, match="more than 1 day in the future"):
        add(conn, bought_on=tomorrow + timedelta(days=1))


def test_list_purchases_orders_and_filters(conn):
    add(conn, item="Eggs", store="Safeway", bought_on="2024-01-02")
    add(conn, item="Milk", store="Corner", bought_on="2024-01-03", price="2.00")
    add(conn, item="egg", store="safeway", bought_on="2024-01-02", price="5.00")
    add(
        conn,
        item="Tomatoes",
        store="Safeway Market",
        bought_on="2024-01-04",
        price="3.00",
    )

    assert [p.id for p in list_purchases(conn)] == [4, 2, 3, 1]
    assert [p.id for p in list_purchases(conn, item="EGGS")] == [3, 1]
    assert [p.id for p in list_purchases(conn, item=" egg ")] == [3, 1]
    assert [p.id for p in list_purchases(conn, store="SAFEWAY")] == [3, 1]
    assert [p.id for p in list_purchases(conn, store="Safeway Market")] == [4]
    assert [p.id for p in list_purchases(conn, since="2024-01-03")] == [4, 2]
    assert [p.id for p in list_purchases(conn, since=date(2024, 1, 3))] == [4, 2]
    assert [p.id for p in list_purchases(conn, limit=2)] == [4, 2]
    assert list_purchases(conn, limit=0) == []
    assert [
        p.id
        for p in list_purchases(
            conn,
            item="Eggs",
            store="safeway",
            since="2024-01-02",
            limit=1,
        )
    ] == [3]
    assert list_purchases(conn, item="Cheese") == []


def test_list_purchases_rejects_bad_since_and_limit(conn):
    with pytest.raises(ValueError, match="since must be a valid ISO date"):
        list_purchases(conn, since="not-a-date")
    with pytest.raises(ValueError, match="limit must not be negative"):
        list_purchases(conn, limit=-1)


def test_delete_purchase(conn):
    purchase_id = add(conn)

    assert delete_purchase(conn, purchase_id) is True
    assert list_purchases(conn) == []
    assert delete_purchase(conn, purchase_id) is False
    assert delete_purchase(conn, 999) is False


@pytest.mark.parametrize(
    "name,expected",
    [
        ("Eggs", "egg"),
        ("egg", "egg"),
        ("EGG", "egg"),
        ("Tomatoes", "tomato"),
        ("tomato", "tomato"),
        ("Apples", "apple"),
        ("Peaches", "peach"),
        ("Berries", "berry"),
        ("Milk", "milk"),
        ("Cheese", "cheese"),
        ("Glass", "glass"),
        ("Hummus", "hummus"),
        ("  Large   Eggs ", "large egg"),
        ("Chicken Breast", "chicken breast"),
    ],
)
def test_item_key(name, expected):
    assert item_key(name) == expected


@pytest.mark.parametrize(
    "overrides,expected,label",
    [
        ({}, 4.0, "$/lb"),
        ({"size_amount": 8, "quantity": 2}, 4.0, "$/lb"),
        ({"size_amount": 2, "size_unit": "lb", "price_cents": 600}, 3.0, "$/lb"),
        (
            {"size_amount": 453.592, "size_unit": "g", "price_cents": 400},
            4.0,
            "$/lb",
        ),
        (
            {"size_amount": 0.453592, "size_unit": "kg", "price_cents": 200},
            2.0,
            "$/lb",
        ),
        ({"size_amount": 12, "size_unit": "fl oz", "price_cents": 300}, 0.25, "$/fl oz"),
        (
            {"size_amount": 29.5735, "size_unit": "ml", "price_cents": 100},
            1.0,
            "$/fl oz",
        ),
        (
            {"size_amount": 0.0295735, "size_unit": "l", "price_cents": 100},
            1.0,
            "$/fl oz",
        ),
        (
            {
                "size_amount": 29.5735,
                "size_unit": "ml",
                "quantity": 2,
                "price_cents": 400,
            },
            2.0,
            "$/fl oz",
        ),
        ({"size_amount": None, "size_unit": "", "quantity": 2, "price_cents": 700}, 3.5, "each"),
        (
            {"size_amount": 12, "size_unit": "ct", "quantity": 2, "price_cents": 700},
            3.5,
            "each",
        ),
        (
            {"size_amount": 1, "size_unit": "each", "quantity": 4, "price_cents": 500},
            1.25,
            "each",
        ),
    ],
)
def test_unit_price_table(overrides, expected, label):
    result = unit_price(make_purchase(**overrides))

    assert result is not None
    assert result.value == pytest.approx(expected)
    assert result.label == label


def test_unit_price_returns_unit_price_object():
    assert unit_price(make_purchase()) == UnitPrice(4.0, "$/lb")


@pytest.mark.parametrize(
    "overrides",
    [
        {"quantity": 0},
        {"quantity": -1},
        {"size_amount": 0},
        {"size_amount": -2},
    ],
)
def test_unit_price_returns_none_for_invalid_values(overrides):
    assert unit_price(make_purchase(**overrides)) is None


def test_price_history_is_oldest_first_and_keeps_all_labels(conn):
    add(
        conn,
        item="Eggs",
        store="Safeway",
        bought_on="2024-01-03",
        price="4.00",
        size_amount=16,
        size_unit="oz",
    )
    add(
        conn,
        item="egg",
        store="Corner",
        bought_on="2024-01-01",
        price="2.00",
        size_amount=None,
        size_unit="",
    )
    add(
        conn,
        item="EGGS",
        store="Safeway",
        bought_on="2024-01-02",
        price="5.00",
        size_amount=16,
        size_unit="oz",
    )
    add(conn, item="Milk", bought_on="2024-01-04", price="1.00")

    points = price_history(conn, "egg")

    assert [point.date for point in points] == [
        date(2024, 1, 1),
        date(2024, 1, 2),
        date(2024, 1, 3),
    ]
    assert [(point.store, point.value, point.label, point.price_cents) for point in points] == [
        ("Corner", 2.0, "each", 200),
        ("Safeway", 5.0, "$/lb", 500),
        ("Safeway", 4.0, "$/lb", 400),
    ]
    assert points[0].unit_price == UnitPrice(2.0, "each")
    assert price_history(conn, "Cheese") == []


def test_price_point_accepts_unit_price_object():
    point = PricePoint(date(2024, 1, 1), "Safeway", UnitPrice(2.0, "each"), 200)

    assert point.value == 2.0
    assert point.label == "each"
    assert point.unit_price == UnitPrice(2.0, "each")


def test_store_comparison_uses_common_label_and_sorts_cheapest_first(conn):
    add(
        conn,
        item="Eggs",
        store="Safeway",
        bought_on="2024-01-01",
        price="4.00",
        size_amount=16,
        size_unit="oz",
    )
    add(
        conn,
        item="Eggs",
        store="Corner",
        bought_on="2024-01-02",
        price="3.00",
        size_amount=16,
        size_unit="oz",
    )
    add(
        conn,
        item="Eggs",
        store="Safeway",
        bought_on="2024-01-03",
        price="5.00",
        size_amount=16,
        size_unit="oz",
    )
    add(
        conn,
        item="Eggs",
        store="",
        bought_on="2024-01-02",
        price="6.00",
        size_amount=16,
        size_unit="oz",
    )
    add(
        conn,
        item="Eggs",
        store="Corner",
        bought_on="2024-01-04",
        price="1.00",
        size_amount=None,
        size_unit="",
    )
    add(conn, item="Milk", store="Corner", bought_on="2024-01-05", price="9.00")

    stats = store_comparison(conn, "egg")

    assert [
        (stat.store, stat.count, stat.latest_value, stat.average_value, stat.label)
        for stat in stats
    ] == [
        ("Corner", 1, 3.0, 3.0, "$/lb"),
        ("Safeway", 2, 5.0, 4.5, "$/lb"),
        ("(no store)", 1, 6.0, 6.0, "$/lb"),
    ]
    assert stats[0].latest == 3.0
    assert stats[0].average == 3.0
    assert stats[0].purchases == 1
    assert store_comparison(conn, "Cheese") == []


def test_store_comparison_groups_store_names_case_insensitively(conn):
    add(conn, store="Safeway", bought_on="2024-01-01", price="4.00")
    add(conn, store="SAFEWAY", bought_on="2024-01-02", price="6.00")

    stats = store_comparison(conn, "Eggs")

    assert len(stats) == 1
    assert stats[0].store == "Safeway"
    assert stats[0].count == 2
    assert stats[0].latest_value == 6.0
    assert stats[0].average_value == 5.0


def test_store_stat_accepts_unit_price_objects():
    stat = StoreStat(
        store="Safeway",
        purchases=2,
        latest=UnitPrice(5.0, "$/lb"),
        average=UnitPrice(4.5, "$/lb"),
    )

    assert stat.count == 2
    assert stat.latest_value == 5.0
    assert stat.average_value == 4.5
    assert stat.label == "$/lb"


def test_known_stores(conn):
    assert known_stores(conn) == []

    add(conn, item="Milk", store="Safeway", bought_on="2024-01-01")
    add(conn, item="Eggs", store="SAFEWAY", bought_on="2024-01-02")
    add(conn, item="Eggs", store="", bought_on="2024-01-03")
    add(conn, item="Tomatoes", store=" corner ", bought_on="2024-01-04")
    add(conn, item="Cheese", store="Corner", bought_on="2024-01-05")

    assert known_stores(conn) == ["corner", "Safeway"]


def test_known_items(conn):
    assert known_items(conn) == []

    add(conn, item="Eggs", bought_on="2024-01-01")
    add(conn, item="egg", bought_on="2024-01-02")
    add(conn, item="Milk", bought_on="2024-01-03")
    add(conn, item=" milk ", bought_on="2024-01-04")
    add(conn, item="Tomatoes", bought_on="2024-01-05")
    add(conn, item="tomato", bought_on="2024-01-06")

    assert known_items(conn) == ["Eggs", "Milk", "Tomatoes"]


def test_to_csv():
    rows = [
        make_purchase(
            item="Beans, canned",
            price_cents=349,
            quantity=2,
            size_amount=16.0,
            size_unit="oz",
            upc="12345678",
            note="pantry, weekly",
        ),
        make_purchase(
            id=2,
            item="Milk",
            store="",
            bought_on=date(2024, 1, 1),
            price_cents=5,
            quantity=1,
            size_amount=None,
            size_unit="",
            upc="",
            note="",
        ),
        make_purchase(
            id=3,
            item="Bread",
            store="",
            bought_on=date(2024, 1, 3),
            price_cents=100000,
            quantity=3,
            size_amount=2.5,
            size_unit="lb",
            upc="",
            note="fresh",
        ),
    ]

    assert to_csv(rows) == (
        "date,item,store,price,quantity,size,unit,upc,note\n"
        '2024-01-02,"Beans, canned",Safeway,3.49,2,16,oz,12345678,"pantry, weekly"\n'
        "2024-01-01,Milk,,0.05,1,,,,\n"
        "2024-01-03,Bread,,1000.00,3,2.5,lb,,fresh\n"
    )
    assert to_csv([]) == "date,item,store,price,quantity,size,unit,upc,note\n"
