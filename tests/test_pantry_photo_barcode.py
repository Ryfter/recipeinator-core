"""Tests for Brief 23: pantry photo-to-AI, paste-back, barcode scan, use/toss, device label, and activity."""

from __future__ import annotations

import csv
from datetime import date, datetime, timezone
import io
import json
from pathlib import Path
import sqlite3
from typing import Any

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient
import pytest

from recipeinator import useby
from recipeinator.ai_providers import ProviderConfig
from recipeinator.pantry_barcode import (
    LOOKUP_TIMEOUT,
    USER_AGENT,
    apply_pantry_action,
    events_to_csv,
    get_cached_barcode,
    list_events,
    lookup_barcode,
    normalize_barcode,
    record_event,
    save_barcode_name,
    summarize_user_agent,
    wasted_this_month,
)
from recipeinator.pantry_photo import (
    PANTRY_PHOTO_FORMAT,
    PANTRY_PHOTO_PROMPT,
    extract_json_text,
    merge_pantry_results,
    parse_pantry_reply,
)
from recipeinator.store import MIGRATIONS, SCHEMA_VERSION, open_store
import recipeinator.web.pantry_routes as pantry_routes_mod
from recipeinator.web.pantry_routes import register_pantry_routes
from recipeinator.web.settings_routes import register_settings_routes

TEMPLATES_DIR = Path(pantry_routes_mod.__file__).parent / "templates"
STATIC_DIR = TEMPLATES_DIR.parent / "static"


def _make_app(
    db_path: Path,
    *,
    providers: tuple[ProviderConfig, ...] = (),
    supplier_factory: Any = None,
    barcode_http_get: Any = None,
) -> TestClient:
    app = FastAPI()
    app.state.csrf_token = "test-csrf-token"
    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    register_pantry_routes(
        app,
        templates,
        db_path=db_path,
        providers=providers,
        supplier_factory=supplier_factory,
        barcode_http_get=barcode_http_get,
    )
    register_settings_routes(app, templates=templates, db_path=db_path)
    with open_store(db_path):
        pass
    return TestClient(app)


# ---------------------------------------------------------------------------
# Migration 14
# ---------------------------------------------------------------------------


def test_migration_14_upgrades_v13_database(tmp_path: Path) -> None:
    assert SCHEMA_VERSION == 14
    db_path = tmp_path / "upgrade14.db"
    conn = sqlite3.connect(db_path)
    conn.executescript("\n".join(MIGRATIONS[:13]))
    conn.execute("PRAGMA user_version = 13")
    conn.commit()
    conn.close()

    with open_store(db_path) as store:
        tables = {
            row[0]
            for row in store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert "barcode_cache" in tables
        assert "pantry_events" in tables
        assert store._conn.execute("PRAGMA user_version").fetchone()[0] == 14


# ---------------------------------------------------------------------------
# Pantry photo JSON validation (Brief 15 + 23)
# ---------------------------------------------------------------------------


def test_parse_pantry_reply_valid_and_code_fenced() -> None:
    payload = {
        "format": PANTRY_PHOTO_FORMAT,
        "have": ["oat milk", "brown eggs"],
        "use_soon": [{"item": "plain yogurt", "day": "2026-12-14"}, {"item": "oat milk", "day": "2026-12-15"}],
        "unsure": ["mystery jar"],
    }
    fenced = f"Here is what I see:\n```json\n{json.dumps(payload)}\n```\nHope that helps!"
    result = parse_pantry_reply(fenced)
    assert len(result.items) == 4
    by_name = {entry.item: entry for entry in result.items}
    assert by_name["oat milk"].day == "2026-12-15"
    assert by_name["oat milk"].checked is True
    assert by_name["brown eggs"].day == ""
    assert by_name["plain yogurt"].day == "2026-12-14"
    assert by_name["mystery jar"].unsure is True
    assert by_name["mystery jar"].checked is False


def test_parse_pantry_reply_prose_without_fence() -> None:
    raw = 'Sure! {"format": "recipeinator-pantry-1", "have": ["lentils"], "use_soon": [], "unsure": []} Done.'
    result = parse_pantry_reply(raw)
    assert [i.item for i in result.items] == ["lentils"]


@pytest.mark.parametrize(
    "bad_input,expected_fragment",
    [
        ("", "Paste the JSON"),
        ("no json here", "Could not find a JSON object"),
        ('{"format": "wrong-1", "have": ["rice"]}', "recipeinator-pantry-1"),
        ('{"have": ["rice"]}', "recipeinator-pantry-1"),
        ('{"format": "recipeinator-pantry-1", "have": "rice"}', '"have" must be a list'),
        ('{"format": "recipeinator-pantry-1", "have": [123]}', "must be text"),
        (
            json.dumps({"format": PANTRY_PHOTO_FORMAT, "have": ["x" * 81]}),
            "80 characters",
        ),
        (
            json.dumps({"format": PANTRY_PHOTO_FORMAT, "have": [f"item {i}" for i in range(201)]}),
            "maximum 200",
        ),
        (
            json.dumps(
                {"format": PANTRY_PHOTO_FORMAT, "use_soon": [{"item": "tofu", "day": "12/20/2026"}]}
            ),
            "YYYY-MM-DD",
        ),
        (
            json.dumps(
                {"format": PANTRY_PHOTO_FORMAT, "use_soon": [{"item": "tofu", "day": "2026-02-30"}]}
            ),
            "not a real calendar date",
        ),
    ],
)
def test_parse_pantry_reply_rejects_invalid(bad_input: str, expected_fragment: str) -> None:
    with pytest.raises(ValueError, match=expected_fragment):
        parse_pantry_reply(bad_input)


def test_merge_pantry_results_dedupes_and_prefers_confident() -> None:
    r1 = parse_pantry_reply(
        json.dumps({"format": PANTRY_PHOTO_FORMAT, "have": ["chickpeas"], "unsure": ["tahini"]})
    )
    r2 = parse_pantry_reply(
        json.dumps(
            {
                "format": PANTRY_PHOTO_FORMAT,
                "have": ["tahini"],
                "use_soon": [{"item": "chickpeas", "day": "2026-12-20"}],
            }
        )
    )
    merged = merge_pantry_results([r1, r2])
    by_name = {entry.item: entry for entry in merged.items}
    assert by_name["chickpeas"].day == "2026-12-20"
    assert by_name["tahini"].unsure is False
    assert by_name["tahini"].checked is True


# ---------------------------------------------------------------------------
# Paste-back & Preview-before-save routes
# ---------------------------------------------------------------------------


def test_paste_preview_does_not_save_until_apply(tmp_path: Path) -> None:
    db_path = tmp_path / "paste.db"
    client = _make_app(db_path)

    with open_store(db_path) as store:
        store.set_setting("pantry_have", "oats")

    reply = json.dumps(
        {
            "format": PANTRY_PHOTO_FORMAT,
            "have": ["almond milk", "spinach"],
            "use_soon": [{"item": "spinach", "day": "2026-12-16"}],
            "unsure": ["green bottle"],
        }
    )
    resp = client.post(
        "/pantry/photo/paste",
        data={"csrf_token": "test-csrf-token", "reply": reply},
    )
    assert resp.status_code == 200
    assert "Review items before adding" in resp.text
    assert "almond milk" in resp.text
    assert "Use by 2026-12-16" in resp.text
    assert "Unsure" in resp.text

    # Nothing saved yet!
    with open_store(db_path) as store:
        assert store.get_setting("pantry_have") == "oats"
        assert useby.entries(store) == []
        assert list_events(store) == []

    # Now apply selected (keep almond milk and spinach; leave green bottle unticked).
    apply_resp = client.post(
        "/pantry/photo/apply",
        data={
            "csrf_token": "test-csrf-token",
            "device_label": "Counter tablet",
            "count": "3",
            "keep-0": "1",
            "item-0": "almond milk",
            "day-0": "",
            "keep-1": "1",
            "item-1": "spinach",
            "day-1": "2026-12-16",
            "item-2": "green bottle",
            "day-2": "",
        },
        follow_redirects=False,
    )
    assert apply_resp.status_code == 303

    with open_store(db_path) as store:
        have = store.get_setting("pantry_have") or ""
        assert have.splitlines() == ["oats", "almond milk", "spinach"]
        dates = useby.entries(store)
        assert len(dates) == 1
        assert dates[0]["item"] == "spinach"
        assert dates[0]["day"] == "2026-12-16"
        events = list_events(store)
        assert len(events) == 2
        assert {e["item"] for e in events} == {"almond milk", "spinach"}
        assert all(e["action"] == "added" and e["device_label"] == "Counter tablet" for e in events)


def test_paste_bad_json_returns_400_plain_message(tmp_path: Path) -> None:
    client = _make_app(tmp_path / "badpaste.db")
    resp = client.post(
        "/pantry/photo/paste",
        data={"csrf_token": "test-csrf-token", "reply": '{"format": "nope"}'},
    )
    assert resp.status_code == 400
    assert "recipeinator-pantry-1" in resp.text


# ---------------------------------------------------------------------------
# Direct photo-to-AI (local auto-pick, cloud approval, stash)
# ---------------------------------------------------------------------------


def test_direct_photo_local_auto_pick_and_preview(tmp_path: Path) -> None:
    calls: list[tuple[str, list[Path]]] = []

    class FakeSupplier:
        def complete(self, prompt: str, *, images: list[Path] | None = None) -> str:
            calls.append((prompt, list(images or [])))
            return json.dumps(
                {
                    "format": PANTRY_PHOTO_FORMAT,
                    "have": ["black beans"],
                    "use_soon": [{"item": "tofu", "day": "2026-12-18"}],
                    "unsure": ["spice tin"],
                }
            )

    local_provider = ProviderConfig(
        id="local-vision",
        label="Local Vision",
        model="vision-model",
        base_url="http://127.0.0.1:11434/v1",
    )
    db_path = tmp_path / "photo-local.db"
    client = _make_app(
        db_path,
        providers=(local_provider,),
        supplier_factory=lambda provider, key: FakeSupplier(),
    )

    resp = client.post(
        "/pantry/photo",
        data={"csrf_token": "test-csrf-token"},
        files=[("photo", ("shelf.jpg", b"\xff\xd8\xff\xe0fakejpg", "image/jpeg"))],
    )
    assert resp.status_code == 200
    assert len(calls) == 1
    assert PANTRY_PHOTO_FORMAT in calls[0][0]
    assert "black beans" in resp.text
    assert "tofu" in resp.text
    assert "spice tin" in resp.text
    # Nothing saved before Add selected
    with open_store(db_path) as store:
        assert not (store.get_setting("pantry_have") or "")


def test_direct_photo_internet_requires_approval_and_stashes_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    class FakeSupplier:
        def complete(self, prompt: str, *, images: list[Path] | None = None) -> str:
            calls.append("called")
            return json.dumps({"format": PANTRY_PHOTO_FORMAT, "have": ["quinoa"]})

    cloud_provider = ProviderConfig(
        id="cloud-vision",
        label="Cloud Vision",
        model="cloud-v",
        base_url="https://api.example.invalid/v1",
        api_key_env="TEST_PANTRY_KEY",
    )
    monkeypatch.setenv("TEST_PANTRY_KEY", "fake-token-value")
    db_path = tmp_path / "photo-cloud.db"
    client = _make_app(
        db_path,
        providers=(cloud_provider,),
        supplier_factory=lambda provider, key: FakeSupplier(),
    )

    # 1. Without explicit selection, internet reader is NOT auto-picked.
    resp_auto = client.post(
        "/pantry/photo",
        data={"csrf_token": "test-csrf-token"},
        files=[("photo", ("fridge.png", b"\x89PNG\r\n\x1a\nfake", "image/png"))],
    )
    assert resp_auto.status_code == 200
    assert calls == []
    assert "No computer with a vision reader is awake" in resp_auto.text

    # 2. Explicitly choose cloud provider -> asks for host approval and stashes file.
    resp_warn = client.post(
        "/pantry/photo",
        data={"csrf_token": "test-csrf-token", "reader": "cloud-vision"},
        files=[("photo", ("fridge.png", b"\x89PNG\r\n\x1a\nfake", "image/png"))],
    )
    assert resp_warn.status_code == 200
    assert calls == []
    assert "api.example.invalid" in resp_warn.text
    assert "upload_token" in resp_warn.text

    # Extract upload_token and approve without re-uploading file.
    import re

    m = re.search(r'name="upload_token" value="([^"]+)"', resp_warn.text)
    assert m
    token = m.group(1)

    resp_ok = client.post(
        "/pantry/photo",
        data={
            "csrf_token": "test-csrf-token",
            "reader": "cloud-vision",
            "upload_token": token,
            "confirm_cloud": "1",
            "remember": "1",
        },
    )
    assert resp_ok.status_code == 200
    assert calls == ["called"]
    assert "quinoa" in resp_ok.text
    with open_store(db_path) as store:
        assert "api.example.invalid" in (store.get_setting("photo_cloud_hosts") or "")


# ---------------------------------------------------------------------------
# Barcode lookup, cache, and Open Food Facts request discipline
# ---------------------------------------------------------------------------


def test_barcode_lookup_caches_and_sends_only_barcode_and_generic_ua(tmp_path: Path) -> None:
    requests_made: list[tuple[str, dict[str, str], float]] = []

    def fake_http_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
        requests_made.append((url, dict(headers), timeout))
        body = json.dumps(
            {"status": 1, "product": {"product_name": "Crunchy Oat Granola"}}
        ).encode("utf-8")
        return 200, body

    db_path = tmp_path / "barcode.db"
    with open_store(db_path) as store:
        first = lookup_barcode(store, "0001 1122 23334", http_get=fake_http_get)
        assert first.barcode == "0001112223334"
        assert first.name == "Crunchy Oat Granola"
        assert first.found is True
        assert first.from_cache is False

        # Verify request sent ONLY barcode URL, generic UA, 5s timeout.
        assert len(requests_made) == 1
        url, headers, timeout = requests_made[0]
        assert url == "https://world.openfoodfacts.org/api/v2/product/0001112223334.json"
        assert headers["User-Agent"] == USER_AGENT
        assert timeout == LOOKUP_TIMEOUT

        # Second lookup hits cache -> NO second HTTP call.
        second = lookup_barcode(store, "0001112223334", http_get=fake_http_get)
        assert second.from_cache is True
        assert second.name == "Crunchy Oat Granola"
        assert len(requests_made) == 1


def test_barcode_unknown_cached_and_manual_name_remembered(tmp_path: Path) -> None:
    calls = 0

    def fake_http_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
        nonlocal calls
        calls += 1
        return 404, b""

    db_path = tmp_path / "barcode-unknown.db"
    with open_store(db_path) as store:
        r1 = lookup_barcode(store, "0009998887776", http_get=fake_http_get)
        assert r1.found is False
        assert r1.source == "not_found"
        assert calls == 1

        # Second lookup of unknown code does NOT hit HTTP again.
        r2 = lookup_barcode(store, "0009998887776", http_get=fake_http_get)
        assert r2.from_cache is True
        assert r2.found is False
        assert calls == 1

        # Owner types a name for the unknown code -> remembered.
        save_barcode_name(store, "0009998887776", "Smoked Paprika Tin")
        r3 = lookup_barcode(store, "0009998887776", http_get=fake_http_get)
        assert r3.from_cache is True
        assert r3.found is True
        assert r3.name == "Smoked Paprika Tin"
        assert r3.source == "manual"
        assert calls == 1


def test_normalize_barcode_rejects_bad_codes() -> None:
    assert normalize_barcode(" 0123-4567 ") == "01234567"
    with pytest.raises(ValueError, match="digits only"):
        normalize_barcode("abc123")
    with pytest.raises(ValueError, match="digits only"):
        normalize_barcode("12")


# ---------------------------------------------------------------------------
# Scan -> Use / Toss / Add flow & Activity + CSV
# ---------------------------------------------------------------------------


def test_scan_use_toss_add_and_activity_csv(tmp_path: Path) -> None:
    def fake_http_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
        if "0001112223334" in url:
            return 200, json.dumps({"status": 1, "product": {"product_name": "Tomato Paste"}}).encode()
        return 404, b""

    db_path = tmp_path / "scan-flow.db"
    client = _make_app(db_path, barcode_http_get=fake_http_get)
    ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"

    # 1. Lookup barcode not yet in pantry -> shows Use, Toss, and Add to pantry.
    resp = client.post(
        "/pantry/barcode/lookup",
        data={"csrf_token": "test-csrf-token", "barcode": "0001112223334", "device_label": "Pocket phone"},
        headers={"User-Agent": ua},
    )
    assert resp.status_code == 200
    assert "Tomato Paste" in resp.text
    assert "Add to pantry" in resp.text
    assert "Use" in resp.text
    assert "Toss" in resp.text

    # 2. Add to pantry -> adds to pantry_have and logs 'added'.
    add_resp = client.post(
        "/pantry/barcode/action",
        data={
            "csrf_token": "test-csrf-token",
            "barcode": "0001112223334",
            "item": "Tomato Paste",
            "action": "added",
            "device_label": "Pocket phone",
        },
        headers={"User-Agent": ua},
        follow_redirects=False,
    )
    assert add_resp.status_code == 303
    with open_store(db_path) as store:
        assert "tomato paste" in (store.get_setting("pantry_have") or "")

    # 3. Lookup again now that it IS in pantry -> 'Add to pantry' button is hidden.
    resp2 = client.post(
        "/pantry/barcode/lookup",
        data={"csrf_token": "test-csrf-token", "barcode": "0001112223334"},
        headers={"User-Agent": ua},
    )
    assert resp2.status_code == 200
    assert "Add to pantry" not in resp2.text

    # 4. Use -> removes from pantry_have and logs 'used'.
    use_resp = client.post(
        "/pantry/barcode/action",
        data={
            "csrf_token": "test-csrf-token",
            "barcode": "0001112223334",
            "item": "Tomato Paste",
            "action": "used",
            "device_label": "Pocket phone",
        },
        headers={"User-Agent": ua},
        follow_redirects=False,
    )
    assert use_resp.status_code == 303
    with open_store(db_path) as store:
        assert "tomato paste" not in (store.get_setting("pantry_have") or "")

    # 5. Unknown barcode -> owner types name and taps Toss -> remembers name, removes from have, counts waste.
    with open_store(db_path) as store:
        store.set_setting("pantry_have", "old salsa\ncorn tortillas")

    toss_resp = client.post(
        "/pantry/barcode/action",
        data={
            "csrf_token": "test-csrf-token",
            "barcode": "0005556667778",
            "item": "Old Salsa",
            "action": "tossed",
            "device_label": "Pocket phone",
        },
        headers={"User-Agent": ua},
        follow_redirects=False,
    )
    assert toss_resp.status_code == 303

    with open_store(db_path) as store:
        assert (store.get_setting("pantry_have") or "") == "corn tortillas"
        cached = get_cached_barcode(store, "0005556667778")
        assert cached is not None and cached.name == "Old Salsa"
        events = list_events(store)
        assert [e["action"] for e in events] == ["tossed", "used", "added"]
        assert events[0]["device_label"] == "Pocket phone"
        assert events[0]["device_summary"] == "iPhone Safari"
        assert events[0]["timestamp"].endswith("Z")
        assert len(events[0]["local_date"]) == 10
        assert wasted_this_month(store) == 1

    # 6. Pantry page shows Activity list, wasted count, and action filter.
    page = client.get("/pantry?activity_action=tossed")
    assert page.status_code == 200
    assert "Wasted this month: <strong>1</strong>" in page.text
    assert "Old Salsa" in page.text
    assert "Pocket phone" in page.text

    # 7. CSV export works and respects action filter.
    csv_resp = client.get("/pantry/activity.csv?action=tossed")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    rows = list(csv.reader(io.StringIO(csv_resp.text)))
    assert rows[0] == [
        "date",
        "timestamp",
        "item",
        "barcode",
        "action",
        "device_label",
        "device_summary",
        "who",
    ]
    assert len(rows) == 2
    assert rows[1][2] == "Old Salsa"
    assert rows[1][4] == "tossed"
    assert rows[1][5] == "Pocket phone"


def test_wasted_this_month_ignores_previous_months(tmp_path: Path) -> None:
    db_path = tmp_path / "waste-month.db"
    with open_store(db_path) as store:
        record_event(
            store,
            item="wilted lettuce",
            action="tossed",
            now=datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc),
        )
        record_event(
            store,
            item="sour cream",
            action="tossed",
            now=datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc),
        )
        record_event(
            store,
            item="butter",
            action="used",
            now=datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
        )
        assert wasted_this_month(store, today=date(2026, 12, 11)) == 1


# ---------------------------------------------------------------------------
# Settings > This device & User-Agent summary
# ---------------------------------------------------------------------------


def test_settings_this_device_saves_and_clears_cookie(tmp_path: Path) -> None:
    client = _make_app(tmp_path / "device.db")
    ua = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"

    get_resp = client.get("/settings", headers={"User-Agent": ua})
    assert get_resp.status_code == 200
    assert "This device" in get_resp.text
    assert "Mac Chrome" in get_resp.text

    save_resp = client.post(
        "/settings/device",
        data={"csrf_token": "test-csrf-token", "device_label": "Kitchen phone"},
        follow_redirects=False,
    )
    assert save_resp.status_code == 303
    assert "device_label=" in save_resp.headers.get("set-cookie", "")

    after = client.get("/settings")
    assert 'value="Kitchen phone"' in after.text

    clear_resp = client.post(
        "/settings/device",
        data={"csrf_token": "test-csrf-token", "clear": "1"},
        follow_redirects=False,
    )
    assert clear_resp.status_code == 303


@pytest.mark.parametrize(
    ("ua", "expected"),
    [
        ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0) Safari/604.1", "iPhone Safari"),
        ("Mozilla/5.0 (Linux; Android 15) Chrome/130.0.0.0 Mobile Safari/537.36", "Android Chrome"),
        ("Mozilla/5.0 (Windows NT 10.0) Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0", "Windows Edge"),
        ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Firefox/132.0", "Mac Firefox"),
        ("", "Browser"),
    ],
)
def test_summarize_user_agent(ua: str, expected: str) -> None:
    assert summarize_user_agent(ua) == expected
