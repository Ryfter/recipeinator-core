"""Tests for Brief 20: shopping prices, quick Paid, receipt text, Fred Meyer API, recipe cost.

All HTTP calls are mocked with httpx.MockTransport; no real network calls are made.
All sample data is invented and contains no email-shaped strings or personal details.
"""

from __future__ import annotations

import json
import sqlite3
import zipfile
from datetime import date
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from recipeinator import kroger, page_fields, receipts
from recipeinator.backup import create_backup
from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.purchases import (
    add_purchase,
    estimate_recipe_cost,
    list_purchases,
    shopping_price_summary,
)
from recipeinator.store import SCHEMA_VERSION, open_store
from recipeinator.web import create_app

INVENTED_CLIENT_ID = "invented-kroger-client-9911"
INVENTED_CLIENT_SECRET = "invented-kroger-secret-8822"
TODAY = date.today().isoformat()


def _make_recipe(
    recipe_id: str = "garlic-butter-pasta",
    title: str = "Garlic Butter Pasta",
    servings: str = "4",
    ingredients: list[Ingredient] | None = None,
) -> Recipe:
    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info={"Recipe ID": recipe_id, "Servings": servings, "Total time": "20 min"},
        ingredients=ingredients
        or [
            Ingredient("1", "lb", "pasta", None),
            Ingredient("4", "oz", "butter", None),
            Ingredient("2", "oz", "parmesan", None),
            Ingredient("1", "pinch", "saffron", None),
        ],
        instructions=["Boil pasta.", "Toss with butter and parmesan."],
        notes="Simple weeknight test dish.",
        story="",
    )


def _setup_app(tmp_path: Path, recipes: list[Recipe] | None = None) -> tuple[TestClient, Path, str, object]:
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as st:
        for r in recipes or [_make_recipe()]:
            assert st.add_markdown(render_markdown(r)) == []
    app = create_app(db_path)
    return TestClient(app), db_path, app.state.csrf_token, app


# ---------------------------------------------------------------------------
# 1. Shopping list estimates & 2. Quick 'Paid' form
# ---------------------------------------------------------------------------


def test_shopping_list_prices_hidden_when_no_data_and_shown_when_recorded(tmp_path: Path) -> None:
    client, db_path, token, _app = _setup_app(tmp_path)
    # Add recipe to shopping list
    resp = client.post(
        "/shopping/add",
        data={"csrf_token": token, "recipe_id": "garlic-butter-pasta", "scale": "1"},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    # No purchase data -> price estimate and cheapest text are hidden
    html_empty = client.get("/shopping").text
    assert "Estimated total:" not in html_empty
    assert "cheapest at" not in html_empty
    # Without Kroger credentials, Fred Meyer button is absent
    assert "Check Fred Meyer prices" not in html_empty

    # Record purchases at two stores for butter and one store for pasta
    with open_store(db_path) as st:
        add_purchase(
            st._conn,
            item="butter",
            store="North Mart",
            price="5.60",
            bought_on="2026-03-01",
            size_amount=16,
            size_unit="oz",
        )
        add_purchase(
            st._conn,
            item="Butter",
            store="Pine Grocer",
            price="4.00",
            bought_on="2026-03-10",
            size_amount=16,
            size_unit="oz",
        )
        add_purchase(
            st._conn,
            item="pasta",
            store="Pine Grocer",
            price="2.50",
            bought_on="2026-03-10",
            size_amount=1,
            size_unit="lb",
        )

    html = client.get("/shopping").text
    assert "Estimated total:" in html
    assert "$3.50" in html  # 1 lb pasta ($2.50) + 4 oz butter ($1.00)
    assert "2 items had no price" in html
    assert "$4.00/lb" in html
    assert "cheapest at Pine Grocer $4.00/lb" in html


def test_shopping_paid_quick_form_records_purchase_and_defaults_last_store(tmp_path: Path) -> None:
    client, db_path, token, _app = _setup_app(tmp_path)
    client.post(
        "/shopping/add",
        data={"csrf_token": token, "recipe_id": "garlic-butter-pasta", "scale": "1"},
        follow_redirects=False,
    )

    # CSRF check: missing token is rejected
    bad = client.post(
        "/shopping/paid",
        data={"item": "butter", "store": "Cedar Market", "price": "4.50", "bought_on": TODAY},
        follow_redirects=False,
    )
    assert bad.status_code == 403

    # Valid quick Paid submission
    ok = client.post(
        "/shopping/paid",
        data={
            "csrf_token": token,
            "item": "butter",
            "store": "Cedar Market",
            "price": "4.50",
            "size_amount": "16",
            "size_unit": "oz",
            "quantity": "1",
            "bought_on": TODAY,
        },
        follow_redirects=False,
    )
    assert ok.status_code == 303
    assert ok.headers["location"].startswith("/shopping")

    with open_store(db_path) as st:
        rows = list_purchases(st._conn)
    assert len(rows) == 1
    assert rows[0].item == "butter"
    assert rows[0].store == "Cedar Market"
    assert rows[0].price_cents == 450

    # Next render defaults store input in Paid form to last-used store
    html = client.get("/shopping").text
    assert 'name="store" list="shopping-known-stores" value="Cedar Market"' in html


# ---------------------------------------------------------------------------
# 3. Receipt text parser & review-before-save flow
# ---------------------------------------------------------------------------


def test_parse_receipt_text_extracts_items_skips_totals_and_strips_card_digits() -> None:
    sample = """
    Pine Grocer
    2026-04-02
    ------------------------------
    Unsalted Butter 16 oz   $4.99 F
    2 x Whole Milk 64 fl oz  7.98
    Gala Apples 2.5 lb @ 1.99/lb  4.98
    Card 4111222233334444 Approved
    Coupon Savings -1.00
    SUBTOTAL 17.95
    TAX 0.00
    TOTAL 17.95
    VISA 17.95
    """
    reading = receipts.parse_receipt_text(sample, today=date(2026, 4, 10))
    assert reading.ok is True
    assert reading.store == "Pine Grocer"
    assert reading.bought_on == "2026-04-02"
    assert len(reading.lines) == 3

    butter, milk, apples = reading.lines
    assert "Butter" in butter.item
    assert butter.price == "4.99"
    assert butter.size_amount == 16.0
    assert butter.size_unit == "oz"

    assert milk.quantity == 2.0
    assert milk.price == "7.98"
    assert milk.size_amount == 64.0
    assert milk.size_unit == "fl oz"

    assert apples.price == "4.98"
    assert apples.size_amount == 2.5
    assert apples.size_unit == "lb"


def test_receipt_text_route_requires_review_and_saves_only_ticked_rows(tmp_path: Path) -> None:
    client, db_path, token, _app = _setup_app(tmp_path)

    # Link on /purchases points to receipt capture
    purchases_html = client.get("/purchases").text
    assert "Add from a receipt" in purchases_html

    # Parse receipt text -> review table shown, NOTHING saved yet
    receipt_text = "Valley Market\n2026-04-03\nOats 32 oz  3.79\nHoney 12 oz  6.49\nTOTAL 10.28\n"
    review = client.post(
        "/purchases/capture/text",
        data={"csrf_token": token, "receipt_text": receipt_text},
    )
    assert review.status_code == 200
    assert "Review purchases" in review.text
    assert "Oats" in review.text
    assert "Honey" in review.text

    with open_store(db_path) as st:
        assert list_purchases(st._conn) == []

    # Unticking all rows saves nothing
    none_saved = client.post(
        "/purchases/capture/save",
        data={
            "csrf_token": token,
            "review_submit": "1",
            "rows": "2",
            "store": "Valley Market",
            "bought_on": "2026-04-03",
            "item-0": "Oats",
            "price-0": "3.79",
            "quantity-0": "1",
            "item-1": "Honey",
            "price-1": "6.49",
            "quantity-1": "1",
        },
        follow_redirects=False,
    )
    assert none_saved.status_code == 303
    with open_store(db_path) as st:
        assert list_purchases(st._conn) == []

    # Ticking only row 0 saves only Oats
    one_saved = client.post(
        "/purchases/capture/save",
        data={
            "csrf_token": token,
            "review_submit": "1",
            "rows": "2",
            "store": "Valley Market",
            "bought_on": "2026-04-03",
            "keep-0": "1",
            "item-0": "Oats",
            "price-0": "3.79",
            "quantity-0": "1",
            "size_amount-0": "32",
            "size_unit-0": "oz",
            "item-1": "Honey",
            "price-1": "6.49",
            "quantity-1": "1",
        },
        follow_redirects=False,
    )
    assert one_saved.status_code == 303
    with open_store(db_path) as st:
        saved = list_purchases(st._conn)
    assert [p.item for p in saved] == ["Oats"]


# ---------------------------------------------------------------------------
# 4. Fred Meyer / Kroger API, Settings > Prices, backup exclusion, shopping check
# ---------------------------------------------------------------------------


def _mock_kroger_transport(calls: list[dict[str, object]], *, fail_products: bool = False) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append({"method": request.method, "url": str(request.url)})
        if request.url.path.endswith("/connect/oauth2/token"):
            return httpx.Response(
                200,
                json={"access_token": "mock-token-abc", "expires_in": 1800, "token_type": "bearer"},
            )
        if request.url.path.endswith("/locations"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "locationId": "70100111",
                            "name": "QFC Oak Street",
                            "chain": "QFC",
                            "address": {
                                "addressLine1": "100 Oak St",
                                "city": "Riverton",
                                "state": "OR",
                                "zipCode": "97001",
                            },
                        },
                        {
                            "locationId": "70100222",
                            "name": "Fred Meyer Riverfront",
                            "chain": "FRED",
                            "address": {
                                "addressLine1": "200 River Rd",
                                "city": "Riverton",
                                "state": "OR",
                                "zipCode": "97001",
                            },
                        },
                    ]
                },
            )
        if request.url.path.endswith("/products"):
            if fail_products:
                return httpx.Response(503, json={"error": "upstream down"})
            term = request.url.params.get("filter.term", "")
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "productId": f"pid-{term}-1",
                            "description": f"Store Brand {term.title()}",
                            "brand": "Store Brand",
                            "items": [
                                {"size": "16 oz", "price": {"regular": 4.49, "promo": 3.99}}
                            ],
                        },
                        {
                            "productId": f"pid-{term}-2",
                            "description": f"Organic {term.title()}",
                            "brand": "Organic Co",
                            "items": [
                                {"size": "16 oz", "price": {"regular": 5.99, "promo": 0}}
                            ],
                        },
                    ]
                },
            )
        return httpx.Response(404, json={"error": "not found"})

    return httpx.MockTransport(handler)


def test_kroger_token_cache_locations_products_and_secret_safety() -> None:
    kroger.clear_token_cache()
    calls: list[dict[str, object]] = []
    transport = _mock_kroger_transport(calls)

    locs = kroger.search_locations(
        INVENTED_CLIENT_ID, INVENTED_CLIENT_SECRET, "97001", transport=transport
    )
    assert len(locs) == 2
    # Fred Meyer sorted first
    assert locs[0].location_id == "70100222"
    assert "Fred Meyer" in locs[0].name

    prods = kroger.search_products(
        INVENTED_CLIENT_ID, INVENTED_CLIENT_SECRET, "butter", "70100222", transport=transport
    )
    assert len(prods) == 2
    assert prods[0].promo_price == 3.99
    assert prods[0].regular_price == 4.49
    assert prods[0].effective_price == 3.99
    assert prods[0].has_promo is True

    # Token endpoint was called only once (cached across both API calls)
    token_calls = [c for c in calls if "/connect/oauth2/token" in str(c["url"])]
    assert len(token_calls) == 1

    # On 503 error, at most 1 retry (2 product calls total) and never leaks secrets
    kroger.clear_token_cache()
    err_calls: list[dict[str, object]] = []
    err_transport = _mock_kroger_transport(err_calls, fail_products=True)
    with pytest.raises(kroger.KrogerError) as exc_info:
        kroger.search_products(
            INVENTED_CLIENT_ID, INVENTED_CLIENT_SECRET, "butter", "70100222", transport=err_transport
        )
    assert INVENTED_CLIENT_ID not in str(exc_info.value)
    assert INVENTED_CLIENT_SECRET not in str(exc_info.value)
    product_calls = [c for c in err_calls if "/products" in str(c["url"])]
    assert len(product_calls) == 2  # initial + 1 retry max


def test_settings_prices_hides_secrets_and_backup_excludes_them(tmp_path: Path) -> None:
    kroger.clear_token_cache()
    client, db_path, token, app = _setup_app(tmp_path)
    calls: list[dict[str, object]] = []
    app.state.kroger_transport = _mock_kroger_transport(calls)

    # Save credentials
    resp = client.post(
        "/settings/prices/credentials",
        data={
            "csrf_token": token,
            "client_id": INVENTED_CLIENT_ID,
            "client_secret": INVENTED_CLIENT_SECRET,
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303

    # Secrets are NEVER shown on the settings page
    html = client.get("/settings/prices").text
    assert "Saved (hidden)" in html
    assert INVENTED_CLIENT_ID not in html
    assert INVENTED_CLIENT_SECRET not in html

    # Backup ZIP must NOT contain Kroger credentials (neither in table nor raw bytes)
    backup_zip = create_backup(tmp_path / "backups", db_path)
    with zipfile.ZipFile(backup_zip) as zf:
        raw_db_bytes = zf.read("recipes.db")
    assert INVENTED_CLIENT_ID.encode("utf-8") not in raw_db_bytes
    assert INVENTED_CLIENT_SECRET.encode("utf-8") not in raw_db_bytes

    # Look up stores by ZIP and choose Fred Meyer
    loc_resp = client.post(
        "/settings/prices/locations",
        data={"csrf_token": token, "zip_code": "97001"},
    )
    assert loc_resp.status_code == 200
    assert "Fred Meyer Riverfront" in loc_resp.text

    pick_resp = client.post(
        "/settings/prices/location",
        data={
            "csrf_token": token,
            "location_id": "70100222",
            "location_name": "Fred Meyer Riverfront — 200 River Rd",
        },
        follow_redirects=False,
    )
    assert pick_resp.status_code == 303

    # Clear credentials works
    clear_resp = client.post(
        "/settings/prices/clear",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert clear_resp.status_code == 303
    assert "Not configured" in client.get("/settings/prices").text


def test_shopping_fred_meyer_check_cache_limit_and_match_picker(tmp_path: Path) -> None:
    kroger.clear_token_cache()
    client, db_path, token, app = _setup_app(tmp_path)
    calls: list[dict[str, object]] = []
    app.state.kroger_transport = _mock_kroger_transport(calls)

    with open_store(db_path) as st:
        kroger.save_credentials(st, INVENTED_CLIENT_ID, INVENTED_CLIENT_SECRET)
        kroger.save_location(st, "70100222", "Fred Meyer Riverfront")

    client.post(
        "/shopping/add",
        data={"csrf_token": token, "recipe_id": "garlic-butter-pasta", "scale": "1"},
        follow_redirects=False,
    )

    # Button now appears
    html_before = client.get("/shopping").text
    assert "Check Fred Meyer prices" in html_before

    # Click 'Check Fred Meyer prices'
    check_resp = client.post(
        "/shopping/check-prices",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert check_resp.status_code == 303

    # Verify ONLY generic item names were sent (never recipe title or notes)
    product_urls = [str(c["url"]) for c in calls if "/products" in str(c["url"])]
    assert len(product_urls) == 4
    for u in product_urls:
        assert "Garlic" not in u
        assert "weeknight" not in u

    html_after = client.get("/shopping").text
    assert "Fred Meyer:" in html_after
    assert "$3.99" in html_after
    assert "16 oz" in html_after

    # Pick the second match (Organic Butter, $5.99) and verify it is remembered
    pick = client.post(
        "/shopping/price-match",
        data={"csrf_token": token, "item_key": "butter", "product_id": "pid-butter-2"},
        follow_redirects=False,
    )
    assert pick.status_code == 303
    html_picked = client.get("/shopping").text
    assert "$5.99" in html_picked

    # Second fetch within 6 hours uses cache (no additional product API calls)
    before_count = len(calls)
    with open_store(db_path) as st:
        summary = kroger.fetch_shopping_prices(
            st,
            ["butter", "pasta"],
            transport=app.state.kroger_transport,
            min_interval=0,
        )
    assert summary.cached == 2
    assert summary.fetched == 0
    assert len(calls) == before_count

    # Max 30 items per click cap
    kroger.clear_token_cache()
    cap_calls: list[dict[str, object]] = []
    cap_transport = _mock_kroger_transport(cap_calls)
    many_items = [f"item{i}" for i in range(35)]
    with open_store(db_path) as st:
        cap_summary = kroger.fetch_shopping_prices(
            st, many_items, transport=cap_transport, min_interval=0
        )
    assert cap_summary.fetched == 30
    assert cap_summary.skipped_limit == 5

    # API error never crashes shopping list
    kroger.clear_token_cache()
    app.state.kroger_transport = _mock_kroger_transport([], fail_products=True)
    with open_store(db_path) as st:
        st.set_setting(kroger.LAST_CHECK_KEY, "0")
    client.post(
        "/shopping/extra/add",
        data={"csrf_token": token, "name": "paprika", "note": ""},
        follow_redirects=False,
    )
    err_resp = client.post(
        "/shopping/check-prices",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert err_resp.status_code == 303
    assert "price_error=api" in err_resp.headers["location"]
    assert client.get(err_resp.headers["location"]).status_code == 200


# ---------------------------------------------------------------------------
# 5. Recipe cost per serving (page_fields default OFF, >= half threshold)
# ---------------------------------------------------------------------------


def test_recipe_cost_per_serving_default_off_and_half_threshold(tmp_path: Path) -> None:
    assert "Cost per serving" in page_fields.PAGE_FIELDS
    assert "Cost per serving" not in page_fields.DEFAULT_PAGE_FIELDS

    client, db_path, token, _app = _setup_app(tmp_path)

    # Record prices for 1 of 4 ingredients (fewer than half)
    with open_store(db_path) as st:
        add_purchase(
            st._conn,
            item="pasta",
            store="Pine Grocer",
            price="2.00",
            bought_on="2026-03-10",
            size_amount=1,
            size_unit="lb",
        )

    # Default OFF: not shown
    assert "per serving" not in client.get("/recipes/garlic-butter-pasta").text

    # Enable "Cost per serving" in Settings > On the recipe page
    client.post(
        "/settings/recipe-page",
        data={"csrf_token": token, "field": ["Servings", "Cost per serving"]},
        follow_redirects=False,
    )

    # Still skipped when only 1 of 4 ingredients is priced (< half)
    assert "per serving" not in client.get("/recipes/garlic-butter-pasta").text

    # Add butter ($4.00/lb -> 4 oz = $1.00) -> 2 of 4 ingredients priced (== half -> shown!)
    with open_store(db_path) as st:
        add_purchase(
            st._conn,
            item="butter",
            store="Pine Grocer",
            price="4.00",
            bought_on="2026-03-10",
            size_amount=16,
            size_unit="oz",
        )

    html = client.get("/recipes/garlic-butter-pasta").text
    # ($2.00 + $1.00) / 4 servings = $0.75 per serving
    assert "About $0.75 per serving" in html
    assert "based on 2 of 4 ingredients" in html
    assert "Prices are estimates and vary by store." in html


# ---------------------------------------------------------------------------
# 6. Schema version & user guide documentation
# ---------------------------------------------------------------------------


def test_schema_version_and_user_guide_prices_section() -> None:
    assert SCHEMA_VERSION == 14
    guide = Path(__file__).resolve().parents[1] / "docs" / "user-guide.md"
    text = guide.read_text(encoding="utf-8")
    assert "## Prices" in text
    assert "estimates" in text.lower()
    assert "vary by store" in text.lower()
