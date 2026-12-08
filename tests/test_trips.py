from datetime import date, timedelta
from pathlib import Path

import pytest

from recipeinator import agent_ops, purchases, shoplist, trips
from recipeinator.store import open_store


def _stop_for(plan, store_name):
    for stop in plan["stops"]:
        if stop["store"] == store_name:
            return stop
    raise AssertionError(f"no stop for {store_name}")


def _item_for(stop, name):
    for item in stop["items"]:
        if item["name"] == name:
            return item
    raise AssertionError(f"no item {name} at {stop['store']}")


def _buy(store, item, price, store_name, bought_on, quantity=1):
    return purchases.add_purchase(
        store._conn,
        item=item,
        price=price,
        bought_on=bought_on,
        store=store_name,
        quantity=quantity,
    )


def test_rules_are_listed_sorted_and_can_be_removed(tmp_path):
    with open_store(tmp_path / "rules.db") as store:
        trips.set_rule(store, "Milk", "subscription", "Dairy", 7)
        trips.set_rule(store, "Eggs", "store", "Shop B")
        trips.set_rule(store, "Bread", "bulk", "Bakery Warehouse")

        rules = trips.list_rules(store)
        assert [rule["name"] for rule in rules] == ["Bread", "Eggs", "Milk"]
        assert rules[0] == {
            "name": "Bread",
            "kind": "bulk",
            "store": "Bakery Warehouse",
            "every_days": 0,
        }

        assert trips.remove_rule(store, "eggs") is True
        assert trips.remove_rule(store, "Eggs") is False
        assert [rule["name"] for rule in trips.list_rules(store)] == ["Bread", "Milk"]

        with pytest.raises(ValueError):
            trips.set_rule(store, "", "store", "Shop")
        with pytest.raises(ValueError):
            trips.set_rule(store, "Rice", "carrier-pigeon", "Shop")
        with pytest.raises(ValueError):
            trips.set_rule(store, "Rice", "store", "")
        with pytest.raises(ValueError):
            trips.set_rule(store, "Rice", "subscription", "Shop", 0)


def test_damaged_rules_json_means_no_rules(tmp_path):
    with open_store(tmp_path / "damaged.db") as store:
        trips.set_rule(store, "Milk", "subscription", "Dairy", 7)
        store.set_setting("trip_rules", "{damaged")
        assert trips.list_rules(store) == []
        assert trips.remove_rule(store, "Milk") is False
        plan = trips.plan_trip(store, ["Milk"], 1, date.today())
        assert plan["unplaced"] == ["Milk"]


def test_plan_with_fixed_subscribed_old_and_unplaced_items(tmp_path):
    today = date.today()
    recent = (today - timedelta(days=5)).isoformat()
    old = (today - timedelta(days=120)).isoformat()
    with open_store(tmp_path / "plan.db") as store:
        _buy(store, "Eggs", "3.00", "Shop A", recent)
        _buy(store, "Eggs", "4.00", "Shop B", recent)
        _buy(store, "Bread", "2.00", "Shop A", recent)
        _buy(store, "Bread", "5.00", "Shop B", recent)
        _buy(store, "Cheese", "6.00", "Shop A", old, quantity=2)
        trips.set_rule(store, "Milk", "subscription", "Dairy", 7)
        trips.set_rule(store, "Eggs", "store", "Shop B")

        plan = trips.plan_trip(
            store, ["Milk", "Eggs", "Bread", "Cheese", "Mystery"], 2, today
        )

        assert plan["subscribed"] == ["Milk"]
        assert plan["unplaced"] == ["Mystery"]
        assert {stop["store"] for stop in plan["stops"]} == {"Shop A", "Shop B"}

        eggs = _item_for(_stop_for(plan, "Shop B"), "Eggs")
        assert eggs["fixed"] is True
        assert eggs["price_cents"] == 400
        assert eggs["old"] is False

        bread = _item_for(_stop_for(plan, "Shop A"), "Bread")
        assert bread["fixed"] is False
        assert bread["price_cents"] == 200

        cheese = _item_for(_stop_for(plan, "Shop A"), "Cheese")
        assert cheese["price_cents"] == 300
        assert cheese["old"] is True
        assert cheese["bought_on"].isoformat() == old

        assert plan["total_cents"] == 900
        assert len(plan["options"]) == 2
        assert plan["options"][0]["stores"] == ["Shop B"]
        assert plan["options"][0]["priced"] == 2
        assert plan["options"][1]["stores"] == ["Shop A", "Shop B"]
        assert plan["options"][1]["priced"] == 3
        assert plan["options"][1]["total_cents"] == 900


def test_plan_chooses_stores_by_coverage_then_price(tmp_path):
    today = date.today()
    recent = (today - timedelta(days=10)).isoformat()
    with open_store(tmp_path / "choice.db") as store:
        _buy(store, "Apples", "3.00", "Alpha", recent)
        _buy(store, "Apples", "2.00", "Beta", recent)
        _buy(store, "Bananas", "2.00", "Alpha", recent)
        _buy(store, "Bananas", "4.00", "Beta", recent)
        _buy(store, "Coffee", "10.00", "Gamma", recent)

        plan = trips.plan_trip(store, ["Apples", "Bananas", "Coffee"], 2, today)

        assert plan["options"][0] == {
            "stops": 1,
            "stores": ["Alpha"],
            "priced": 2,
            "total_cents": 500,
        }
        assert plan["options"][1]["stores"] == ["Alpha", "Gamma"]
        assert plan["options"][1]["priced"] == 3
        assert plan["options"][1]["total_cents"] == 1500
        assert plan["total_cents"] == 1500
        assert _item_for(_stop_for(plan, "Alpha"), "Apples")["price_cents"] == 300
        assert _item_for(_stop_for(plan, "Alpha"), "Bananas")["price_cents"] == 200
        assert _item_for(_stop_for(plan, "Gamma"), "Coffee")["price_cents"] == 1000


def test_plan_uses_all_fixed_stores_when_they_exceed_the_limit(tmp_path):
    today = date.today()
    recent = (today - timedelta(days=10)).isoformat()
    with open_store(tmp_path / "fixed.db") as store:
        _buy(store, "Apples", "1.00", "Alpha", recent)
        _buy(store, "Bananas", "2.00", "Beta", recent)
        _buy(store, "Coffee", "3.00", "Gamma", recent)
        trips.set_rule(store, "Apples", "store", "Alpha")
        trips.set_rule(store, "Bananas", "store", "Beta")

        plan = trips.plan_trip(store, ["Apples", "Bananas", "Coffee"], 1, today)

        assert {stop["store"] for stop in plan["stops"]} == {"Alpha", "Beta"}
        assert plan["unplaced"] == ["Coffee"]
        assert plan["total_cents"] == 300
        assert len(plan["options"]) == 1


def test_plan_uses_latest_purchase_price_for_one_unit(tmp_path):
    today = date.today()
    latest = today - timedelta(days=5)
    with open_store(tmp_path / "latest.db") as store:
        _buy(store, "Rice", "10.00", "Alpha", (today - timedelta(days=100)).isoformat(), quantity=2)
        _buy(store, "Rice", "9.00", "Alpha", latest.isoformat(), quantity=3)
        _buy(store, "Rice", "4.00", "Beta", (today - timedelta(days=20)).isoformat())
        _buy(store, "Beans", "2.00", "Alpha", (today - timedelta(days=100)).isoformat())

        plan = trips.plan_trip(store, ["Rice", "Beans"], 1, today)

        stop = _stop_for(plan, "Alpha")
        rice = _item_for(stop, "Rice")
        assert rice["price_cents"] == 300
        assert rice["bought_on"] == latest
        assert rice["old"] is False
        beans = _item_for(stop, "Beans")
        assert beans["price_cents"] == 200
        assert beans["old"] is True
        assert plan["total_cents"] == 500


def test_agent_buying_rules_and_trip(tmp_path):
    today = date.today()
    recent = (today - timedelta(days=5)).isoformat()
    with open_store(tmp_path / "agents.db") as store:
        result = agent_ops.call(
            store,
            "set_buying_rule",
            {"name": "Milk", "kind": "subscription", "store": "Dairy", "every_days": 7},
        )
        assert result["rules"][0]["name"] == "Milk"
        listed = agent_ops.call(store, "list_buying_rules", {})
        assert listed["rules"] == result["rules"]

        agent_ops.shopping_add_item(store, "Milk")
        agent_ops.shopping_add_item(store, "Bread")
        _buy(store, "Bread", "2.50", "Alpha", recent)

        plan = agent_ops.call(store, "plan_shopping_trip", {"stops": 1})
        assert plan["subscribed"] == ["Milk"]
        bread = _item_for(_stop_for(plan, "Alpha"), "Bread")
        assert bread["bought_on"] == recent

        direct = agent_ops.set_buying_rule(store, "Eggs", "store", store="Alpha")
        assert direct["rule"]["store"] == "Alpha"

        with pytest.raises(agent_ops.OpError):
            agent_ops.call(store, "set_buying_rule", {"name": "Tea", "kind": "subscription"})
        with pytest.raises(agent_ops.OpError):
            agent_ops.call(store, "plan_shopping_trip", {"stops": 0})
        with pytest.raises(agent_ops.OpError):
            agent_ops.call(store, "plan_shopping_trip", {"stops": 9})


def test_trip_page_and_rule_posts(tmp_path):
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles
    from fastapi.templating import Jinja2Templates
    from fastapi.testclient import TestClient

    from recipeinator.web.purchases_routes import register_purchases_routes
    from recipeinator.web.shopping_routes import register_shopping_routes
    from recipeinator.web.trip_routes import register_trip_routes

    db_path = tmp_path / "web.db"
    today = date.today()
    old = (today - timedelta(days=120)).isoformat()
    with open_store(db_path) as store:
        trips.set_rule(store, "Milk", "subscription", "Dairy", 7)
        shoplist.add_extra(store, "Bread")
        shoplist.add_extra(store, "Milk")
        shoplist.add_extra(store, "Mystery")
        shoplist.add_extra(store, "CheckedItem")
        shoplist.set_checked(store, "CheckedItem", True)
        _buy(store, "Bread", "2.00", "Shop A", old)

    template_dir = Path(__file__).resolve().parents[1] / "src" / "recipeinator" / "web" / "templates"
    templates = Jinja2Templates(directory=str(template_dir))
    app = FastAPI()
    app.state.csrf_token = "test-token"
    register_shopping_routes(app, templates, db_path=db_path)
    register_purchases_routes(app, templates, db_path=db_path)
    register_trip_routes(app, templates, db_path=db_path)
    static_dir = Path(__file__).resolve().parents[1] / "src" / "recipeinator" / "web" / "static"
    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    client = TestClient(app)
    response = client.get("/shopping/trip?stops=2")
    assert response.status_code == 200
    text = response.text
    assert "Prices are from your own purchases" in text
    assert "Bread" in text
    assert "$2.00" in text
    assert "old price" in text
    assert "Subscribed" in text
    assert "Milk" in text
    assert "Unplaced" in text
    assert "Mystery" in text
    assert "saves" in text
    assert "CheckedItem" not in text

    posted = client.post(
        "/shopping/trip/rule",
        data={
            "csrf_token": "test-token",
            "name": "Eggs",
            "kind": "store",
            "store": "Shop B",
            "every_days": "0",
        },
        follow_redirects=False,
    )
    assert posted.status_code == 303
    assert posted.headers["location"] == "/shopping/trip"
    assert "Eggs" in client.get("/shopping/trip").text

    removed = client.post(
        "/shopping/trip/rule/remove",
        data={"csrf_token": "test-token", "name": "Eggs"},
        follow_redirects=False,
    )
    assert removed.status_code == 303
    assert "Eggs" not in client.get("/shopping/trip").text
