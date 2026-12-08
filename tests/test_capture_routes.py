"""Tests for capture routes with invented data only."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse

from recipeinator.purchases import list_purchases
from recipeinator.store import open_store
from recipeinator.web.capture_routes import register_capture_routes

CODE = "036000291452"
JPEG = b"\xff\xd8\xff\xe0" + b"x" * 24


class Templates:
    def TemplateResponse(self, request, name, context, status_code=200):
        return JSONResponse({"template": name, "context": context}, status_code=status_code)


class Supplier:
    def __init__(self):
        self.images = []

    def complete(self, prompt, images=None):
        self.images.append(Path(images[0]))
        return json.dumps({"store": "Corner Shop", "date": "2020-01-02", "items": [{"name": "Milk", "price": 1.5, "quantity": 2, "size_amount": 1, "size_unit": "l", "upc": ""}]})


def ctx(response):
    return response.json()["context"]


def saved_items(db):
    with open_store(db) as store:
        return [purchase.item for purchase in list_purchases(store._conn)]


def setting(db, key):
    with open_store(db) as store:
        return store.get_setting(key)


@pytest.fixture
def captured(tmp_path):
    app = FastAPI()
    app.state.csrf_token = "token"
    supplier = Supplier()
    calls = []

    def lookup(code):
        calls.append(code)
        return SimpleNamespace(upc=code, name="Invented Beans", brand="", size_amount=400, size_unit="g")

    local = SimpleNamespace(id="local-model", label="Local model", base_url="http://localhost:11434", api_key_env="")
    cloud = SimpleNamespace(id="cloud-model", label="Cloud model", base_url="https://example.invalid", api_key_env="CAPTURE_TEST_KEY")
    db = tmp_path / "purchases.db"
    register_capture_routes(app, Templates(), db_path=db, providers=[cloud, local], supplier_factory=lambda provider, api_key=None: supplier, lookup=lookup)
    with TestClient(app) as client:
        yield client, supplier, calls, db


def photo():
    return {"photo": ("receipt.jpg", JPEG, "image/jpeg")}


def test_page_lists_local_first(captured):
    client, _supplier, _calls, _db = captured
    context = ctx(client.get("/purchases/capture"))
    assert context["providers"][0]["id"] == "local-model"
    assert context["providers"][0]["suffix"] == "(on this computer)"
    assert context["providers"][0]["selected"] is True
    assert context["providers"][1]["suffix"] == "(online)"
    assert context["barcode_lookup_enabled"] is True


def test_local_photo_review_temp_deleted_and_provider_remembered(captured):
    client, supplier, _calls, db = captured
    response = client.post("/purchases/capture", files=photo(), data={"provider": "local-model", "csrf_token": "token"})
    context = ctx(response)
    assert response.status_code == 200
    assert context["mode"] == "review"
    assert context["rows"][0] == {"item": "Milk", "price": "1.50", "quantity": "2", "size_amount": "1", "size_unit": "l", "upc": ""}
    assert context["store"] == "Corner Shop"
    assert context["bought_on"] == "2020-01-02"
    assert supplier.images[0].suffix == ".jpg"
    assert not supplier.images[0].exists()
    assert setting(db, "capture_provider") == "local-model"


def test_cloud_warning_missing_key_then_remembered(monkeypatch, captured):
    client, supplier, _calls, db = captured
    monkeypatch.delenv("CAPTURE_TEST_KEY", raising=False)
    first = ctx(client.post("/purchases/capture", files=photo(), data={"provider": "cloud-model", "csrf_token": "token"}))
    assert supplier.images == []
    assert "example.invalid" in first["warning"]
    assert "Receipts can show card digits, names and addresses." in first["warning"]
    missing = ctx(client.post("/purchases/capture", files=photo(), data={"provider": "cloud-model", "csrf_token": "token", "confirm_cloud": "1"}))
    assert supplier.images == []
    assert "not set" in missing["error"]
    monkeypatch.setenv("CAPTURE_TEST_KEY", "test-key")
    confirmed = ctx(client.post("/purchases/capture", files=photo(), data={"provider": "cloud-model", "csrf_token": "token", "confirm_cloud": "1", "remember": "1"}))
    assert confirmed["mode"] == "review"
    assert len(supplier.images) == 1
    assert "example.invalid" in setting(db, "capture_cloud_hosts")
    again = ctx(client.post("/purchases/capture", files=photo(), data={"provider": "cloud-model", "csrf_token": "token"}))
    assert again["mode"] == "review"
    assert len(supplier.images) == 2


def test_invalid_image_is_400(captured):
    client, supplier, _calls, _db = captured
    response = client.post("/purchases/capture", files={"photo": ("x.jpg", b"not an image", "image/jpeg")}, data={"provider": "local-model", "csrf_token": "token"})
    assert response.status_code == 400
    assert supplier.images == []


def test_no_providers_still_allows_barcode(tmp_path):
    app = FastAPI()
    app.state.csrf_token = "token"
    register_capture_routes(app, Templates(), db_path=tmp_path / "p.db", providers=[], lookup=lambda code: None)
    with TestClient(app) as client:
        context = ctx(client.get("/purchases/capture"))
        assert context["providers"] == []
        assert context["has_providers"] is False
        row = ctx(client.post("/purchases/barcode", data={"code": CODE, "csrf_token": "token"}))["rows"][0]
        assert row["item"] == ""
        assert row["upc"] == CODE
        assert row["price"] == ""


def test_barcode_flow_and_setting(captured):
    client, _supplier, calls, _db = captured
    invalid = client.post("/purchases/barcode", data={"code": "123", "csrf_token": "token"})
    assert invalid.status_code == 200
    assert calls == []
    assert "not valid" in ctx(invalid)["error"]
    found = ctx(client.post("/purchases/barcode", data={"code": CODE, "csrf_token": "token"}))["rows"][0]
    assert found["item"] == "Invented Beans"
    assert found["upc"] == CODE
    assert found["price"] == ""
    assert found["size_amount"] == "400"
    assert found["size_unit"] == "g"
    assert calls == [CODE]
    off = client.post("/purchases/barcode/setting", data={"csrf_token": "token"}, follow_redirects=False)
    assert off.status_code == 303
    disabled = ctx(client.post("/purchases/barcode", data={"code": CODE, "csrf_token": "token"}))["rows"][0]
    assert disabled["item"] == ""
    assert calls == [CODE]
    client.post("/purchases/barcode/setting", data={"csrf_token": "token", "enabled": "1"}, follow_redirects=False)
    client.post("/purchases/barcode", data={"code": CODE, "csrf_token": "token"})
    assert calls == [CODE, CODE]


def test_save_invalid_reshown_valid_saved(captured):
    client, _supplier, _calls, db = captured
    response = client.post("/purchases/capture/save", data={"csrf_token": "token", "rows": "2", "store": "Shop", "bought_on": "2024-01-03", "keep-0": "1", "item-0": "Milk", "price-0": "1.50", "quantity-0": "1", "size_amount-0": "", "size_unit-0": "", "upc-0": "", "keep-1": "1", "item-1": "Broken", "price-1": "", "quantity-1": "1", "size_amount-1": "", "size_unit-1": "", "upc-1": ""})
    context = ctx(response)
    assert response.status_code == 200
    assert "Broken" in " ".join(context["errors"])
    assert [row["item"] for row in context["rows"]] == ["Broken"]
    assert saved_items(db) == ["Milk"]


def test_save_all_valid_redirects(captured):
    client, _supplier, _calls, db = captured
    response = client.post("/purchases/capture/save", data={"csrf_token": "token", "rows": "1", "store": "Shop", "bought_on": "2024-01-03", "keep-0": "1", "item-0": "Milk", "price-0": "2.00", "quantity-0": "1", "size_amount-0": "", "size_unit-0": "", "upc-0": ""}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/purchases"
    assert saved_items(db) == ["Milk"]
