import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

import recipeinator.receipts as receipts
from recipeinator.receipts import (
    Line,
    Product,
    build_prompt,
    lookup_barcode,
    parse_reading,
    read_photo,
    valid_upc,
)

TODAY = date(2024, 5, 10)
VALID_UPC = "012345678905"


def item(name="Milk", **overrides):
    data = {
        "name": name,
        "price": 3.49,
        "quantity": 1,
        "size_amount": None,
        "size_unit": "",
        "upc": "",
    }
    data.update(overrides)
    return data


def reply(items, *, store="Corner Shop", bought_on="2024-05-09"):
    return json.dumps(
        {"store": store, "date": bought_on, "items": items}
    )


def test_build_prompt():
    prompt = build_prompt()
    template = (
        '{"store": "", "date": "YYYY-MM-DD", "items": [{"name": "", '
        '"price": 0.00, "quantity": 1, "size_amount": null, '
        '"size_unit": "", "upc": ""}]}'
    )
    assert template in prompt
    lowered = prompt.lower()
    for phrase in [
        "only a json object",
        "food and household purchases only",
        "skip subtotal, tax, total, payment, change, loyalty and card lines",
        "never include card numbers, names, addresses or phone numbers",
        "price is the line total",
        "leave unknown fields empty rather than guessing",
        "single product or a barcode",
        "then items holds that one product",
        "price 0 when none is visible",
    ]:
        assert phrase in lowered


@pytest.mark.parametrize(
    "code,expected",
    [
        ("012345678905", "012345678905"),
        ("0123 4567 8905", "012345678905"),
        ("0-123-45678-905", "012345678905"),
        ("4006381333931", "4006381333931"),
        ("96385074", "96385074"),
        ("10063813339313", "10063813339313"),
        ("012345678906", None),
        ("123", None),
        ("01234567890", None),
        ("abcdefghijkl", None),
        ("", None),
        (None, None),
    ],
)
def test_valid_upc(code, expected):
    assert valid_upc(code) == expected


@pytest.mark.parametrize(
    "wrapped",
    [
        lambda text: f"Here is the result:\n```json\n{text}\n```\nDone.",
        lambda text: f"Sure! {text} Hope that helps.",
        lambda text: text,
    ],
)
def test_parse_finds_json_in_fence_or_chatter(wrapped):
    result = parse_reading(wrapped(reply([item()])), today=TODAY)
    assert result.ok is True
    assert result.store == "Corner Shop"
    assert result.bought_on == "2024-05-09"
    assert result.lines == (
        Line(
            item="Milk",
            price="3.49",
            quantity=1.0,
            size_amount=None,
            size_unit="",
            upc="",
        ),
    )


@pytest.mark.parametrize("text", ["", "not json at all", "{not closed", "[]"])
def test_parse_garbage(text):
    result = parse_reading(text, today=TODAY)
    assert result.ok is False
    assert result.lines == ()
    assert result.notes == ("Nothing readable was found in that photo.",)


def test_parse_empty_items():
    result = parse_reading(reply([]), today=TODAY)
    assert result.ok is False
    assert result.lines == ()
    assert result.notes == ("Nothing readable was found in that photo.",)


def test_parse_cleans_names_and_removes_card_numbers():
    result = parse_reading(
        reply(
            [
                item("  Whole   Milk\t 1234567890123456 "),
                item("A" * 130),
            ]
        ),
        today=TODAY,
    )
    assert result.ok is True
    assert result.lines[0].item == "Whole Milk"
    assert result.lines[1].item == "A" * 120


def test_parse_drops_blank_discount_and_summary_lines():
    result = parse_reading(
        reply(
            [
                item("   "),
                item("Discount applied", price=-0.5),
                item("TOTAL", price=9.99),
                item("Subtotal", price=8.0),
                item("Visa", price=2.0),
                item("Milk"),
            ]
        ),
        today=TODAY,
    )
    assert result.ok is True
    assert [line.item for line in result.lines] == ["Milk"]
    assert result.notes == ("5 items were dropped.",)


@pytest.mark.parametrize(
    "raw,expected",
    [
        (3.49, "3.49"),
        ("$3.49", "3.49"),
        ("3,49", "3.49"),
        (4, "4.00"),
        (" 12.5 ", "12.50"),
        ("1,234.56", "1234.56"),
    ],
)
def test_parse_price_formats(raw, expected):
    result = parse_reading(reply([item(price=raw)]), today=TODAY)
    assert result.ok is True
    assert result.lines[0].price == expected


@pytest.mark.parametrize(
    "raw", ["abc", 100000.01, "100001", -1, "-2.00", True]
)
def test_parse_bad_prices_drop_item(raw):
    result = parse_reading(reply([item(price=raw)]), today=TODAY)
    assert result.ok is False
    assert result.lines == ()
    assert result.notes == ("1 item was dropped.",)


def test_parse_missing_price_becomes_zero_with_note():
    first = item("Milk")
    del first["price"]
    result = parse_reading(
        reply([first, item("Bread", price="")]), today=TODAY
    )
    assert result.ok is True
    assert [line.price for line in result.lines] == ["0.00", "0.00"]
    assert any("prices need filling in" in note for note in result.notes)


@pytest.mark.parametrize(
    "overrides,expected",
    [
        (
            {"quantity": 0, "size_amount": 12, "size_unit": "OZ", "upc": "0123 4567 8905"},
            (1.0, 12.0, "oz", VALID_UPC),
        ),
        (
            {"quantity": 2.5, "size_amount": 0, "size_unit": "g", "upc": "bad"},
            (2.5, None, "", ""),
        ),
        (
            {"quantity": "3", "size_amount": 500, "size_unit": "stones", "upc": ""},
            (3.0, None, "", ""),
        ),
        (
            {"quantity": -1, "size_amount": None, "size_unit": "ml", "upc": ""},
            (1.0, None, "", ""),
        ),
        (
            {"quantity": 1, "size_amount": "250", "size_unit": "Fl Oz", "upc": "123"},
            (1.0, 250.0, "fl oz", ""),
        ),
    ],
)
def test_parse_quantity_size_and_upc(overrides, expected):
    result = parse_reading(reply([item(**overrides)]), today=TODAY)
    assert result.ok is True
    line = result.lines[0]
    assert (line.quantity, line.size_amount, line.size_unit, line.upc) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2024-05-09", "2024-05-09"),
        ("2024-05-11", "2024-05-11"),
        ("2024-05-12", ""),
        ("1999-12-31", ""),
        ("2000-01-01", "2000-01-01"),
        ("09/05/2024", ""),
        ("2024-02-30", ""),
        ("2024-05-09T10:00:00", ""),
    ],
)
def test_parse_date_rules(raw, expected):
    result = parse_reading(reply([item()], bought_on=raw), today=TODAY)
    assert result.bought_on == expected


def test_parse_store_cleaned_and_truncated():
    cleaned = parse_reading(
        reply([item()], store="  Corner\n\t Shop  "), today=TODAY
    )
    assert cleaned.store == "Corner Shop"
    long_result = parse_reading(
        reply([item()], store="S" * 100), today=TODAY
    )
    assert long_result.store == "S" * 80


def test_parse_at_most_200_items():
    items = [item(f"Item {index}") for index in range(205)]
    result = parse_reading(reply(items), today=TODAY)
    assert result.ok is True
    assert len(result.lines) == 200
    assert result.lines[0].item == "Item 0"
    assert result.lines[-1].item == "Item 199"
    assert "5 items were dropped." in result.notes


class FakeSupplier:
    def __init__(self, reply_text=None, exc=None):
        self.reply_text = reply_text
        self.exc = exc
        self.prompt = None
        self.images = None

    def complete(self, prompt, *, images=()):
        self.prompt = prompt
        self.images = list(images)
        if self.exc is not None:
            raise self.exc
        return self.reply_text


def test_read_photo_success(tmp_path):
    image = tmp_path / "receipt.jpg"
    image.write_bytes(b"invented image bytes")
    provider = SimpleNamespace(label="Fake Vision", id="fake")
    supplier = FakeSupplier(reply([item()]))
    seen = {}

    def factory(passed_provider, passed_key):
        seen["provider"] = passed_provider
        seen["api_key"] = passed_key
        return supplier

    result = read_photo(
        provider,
        image,
        today=TODAY,
        supplier_factory=factory,
        api_key="invented-key",
    )
    assert result.ok is True
    assert result.lines[0].item == "Milk"
    assert seen == {"provider": provider, "api_key": "invented-key"}
    assert supplier.prompt == build_prompt()
    assert supplier.images == [image]


def test_read_photo_default_factory(monkeypatch, tmp_path):
    image = tmp_path / "receipt.jpg"
    image.write_bytes(b"invented image bytes")
    supplier = FakeSupplier(reply([item()]))
    monkeypatch.setattr(
        receipts,
        "default_supplier_factory",
        lambda provider, api_key: supplier,
    )
    result = read_photo(
        SimpleNamespace(label="Fake Vision"), image, today=TODAY
    )
    assert result.ok is True
    assert supplier.images == [image]


def test_read_photo_supplier_exception_hides_details(tmp_path):
    image = tmp_path / "receipt.jpg"
    image.write_bytes(b"invented image bytes")
    provider = SimpleNamespace(label="Fake Vision", id="fake")
    supplier = FakeSupplier(
        exc=RuntimeError(
            "failed for invented-secret at https://example.invalid/private"
        )
    )
    result = read_photo(
        provider,
        image,
        today=TODAY,
        supplier_factory=lambda provider, api_key: supplier,
        api_key="invented-secret",
    )
    assert result.ok is False
    assert len(result.notes) == 1
    assert "Fake Vision" in result.notes[0]
    assert "could not read the photo" in result.notes[0]
    assert "invented-secret" not in result.notes[0]
    assert "https://" not in result.notes[0]
    assert "example.invalid" not in result.notes[0]


def test_read_photo_factory_exception(tmp_path):
    image = tmp_path / "receipt.jpg"
    image.write_bytes(b"invented image bytes")

    def bad_factory(provider, api_key):
        raise RuntimeError(f"bad key {api_key}")

    result = read_photo(
        SimpleNamespace(label="Fake Vision"),
        image,
        today=TODAY,
        supplier_factory=bad_factory,
        api_key="invented-secret",
    )
    assert result.ok is False
    assert result.notes == ("Fake Vision could not read the photo.",)
    assert "invented-secret" not in result.notes[0]


def make_transport(payload=None, *, status_code=200, text=None, exc=None):
    captured = []

    def handler(request):
        captured.append(request)
        if exc is not None:
            raise exc
        if text is not None:
            return httpx.Response(status_code, text=text)
        return httpx.Response(status_code, json=payload)

    return httpx.MockTransport(handler), captured


def product_payload(name="Oat Milk", brand="Invented Farms", quantity="500 g"):
    return {
        "status": 1,
        "product": {
            "product_name": name,
            "brands": brand,
            "quantity": quantity,
        },
    }


def test_lookup_barcode_success_only_code_in_url():
    transport, captured = make_transport(product_payload())
    result = lookup_barcode("0123 4567 8905", transport=transport)
    assert result == Product(
        upc=VALID_UPC,
        name="Oat Milk",
        brand="Invented Farms",
        size_amount=500.0,
        size_unit="g",
    )
    assert len(captured) == 1
    request = captured[0]
    assert str(request.url) == (
        "https://world.openfoodfacts.org/api/v2/product/"
        "012345678905.json?fields=product_name,brands,quantity"
    )
    assert str(request.url).count(VALID_UPC) == 1
    assert request.headers["User-Agent"] == "Recipeinator"
    assert request.headers.get("cookie") is None
    assert "invented-key" not in str(request.url)


@pytest.mark.parametrize("code", ["123", "012345678906", "not-a-code", ""])
def test_lookup_invalid_code_makes_no_request(code):
    transport, captured = make_transport(product_payload())
    assert lookup_barcode(code, transport=transport) is None
    assert captured == []


@pytest.mark.parametrize(
    "payload,status_code,text",
    [
        ({"status": 1, "product": {"product_name": "X"}}, 500, None),
        ({"status": 0, "product": {"product_name": "X"}}, 200, None),
        ({"status": 1, "product": {"product_name": "  "}}, 200, None),
        ({"status": 1, "product": {}}, 200, None),
        (None, 200, "not json"),
    ],
)
def test_lookup_returns_none_for_bad_responses(payload, status_code, text):
    transport, captured = make_transport(
        payload, status_code=status_code, text=text
    )
    assert lookup_barcode(VALID_UPC, transport=transport) is None
    assert len(captured) == 1


def test_lookup_timeout_returns_none():
    transport, captured = make_transport(
        exc=httpx.TimeoutException("timed out")
    )
    assert lookup_barcode(VALID_UPC, transport=transport) is None
    assert len(captured) == 1


@pytest.mark.parametrize(
    "quantity,amount,unit",
    [
        ("500 g", 500.0, "g"),
        ("12 fl oz", 12.0, "fl oz"),
        ("500g", 500.0, "g"),
        ("1 L", 1.0, "l"),
        ("500 grams", None, ""),
        ("12 pack", None, ""),
        ("", None, ""),
    ],
)
def test_lookup_quantity_parsing(quantity, amount, unit):
    transport, _captured = make_transport(
        product_payload(quantity=quantity)
    )
    result = lookup_barcode(VALID_UPC, transport=transport)
    assert result is not None
    assert (result.size_amount, result.size_unit) == (amount, unit)
