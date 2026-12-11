"""Fred Meyer / Kroger Developer API client, caching, and store-match choices.

Only generic item names (such as ``butter``) and 5-digit ZIP codes are ever
sent to the Kroger API. Recipes, notes, and personal data are never sent, and
saved credentials are never logged or returned in error messages.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from recipeinator.purchases import item_key

__all__ = [
    "BASE_URL",
    "CACHE_TTL_SECONDS",
    "CLIENT_ID_KEY",
    "CLIENT_SECRET_KEY",
    "DEFAULT_TIMEOUT",
    "FetchSummary",
    "KrogerError",
    "KrogerLocation",
    "KrogerProduct",
    "LAST_CHECK_KEY",
    "LOCATIONS_URL",
    "LOCATION_ID_KEY",
    "LOCATION_NAME_KEY",
    "MAX_ITEMS_PER_CHECK",
    "MIN_CHECK_INTERVAL_SECONDS",
    "PRODUCTS_URL",
    "TOKEN_URL",
    "clear_credentials",
    "clear_token_cache",
    "fetch_shopping_prices",
    "get_cached_matches",
    "get_chosen_product_id",
    "get_credentials",
    "get_location",
    "has_credentials",
    "is_configured",
    "save_cached_matches",
    "save_chosen_product",
    "save_credentials",
    "save_location",
    "search_locations",
    "search_products",
    "select_match",
]

BASE_URL = "https://api.kroger.com/v1"
TOKEN_URL = f"{BASE_URL}/connect/oauth2/token"
LOCATIONS_URL = f"{BASE_URL}/locations"
PRODUCTS_URL = f"{BASE_URL}/products"

CLIENT_ID_KEY = "kroger_client_id"
CLIENT_SECRET_KEY = "kroger_client_secret"
LOCATION_ID_KEY = "kroger_location_id"
LOCATION_NAME_KEY = "kroger_location_name"
LAST_CHECK_KEY = "kroger_last_check_at"

DEFAULT_TIMEOUT = 6.0
CACHE_TTL_SECONDS = 6 * 3600
MAX_ITEMS_PER_CHECK = 30
MIN_CHECK_INTERVAL_SECONDS = 10

_ZIP_RE = re.compile(r"^[0-9]{5}$", re.ASCII)
_TOKEN_LOCK = threading.Lock()
_TOKEN_CACHE: dict[str, tuple[str, float]] = {}  # cred_hash -> (token, expires_at_mono)


class KrogerError(Exception):
    """Safe error raised when a Kroger API call fails (never holds secrets)."""


@dataclass(frozen=True)
class KrogerLocation:
    location_id: str
    name: str
    chain: str
    address: str


@dataclass(frozen=True)
class KrogerProduct:
    product_id: str
    description: str
    brand: str
    size: str
    regular_price: float | None
    promo_price: float | None
    upc: str = ""

    @property
    def effective_price(self) -> float | None:
        if self.promo_price is not None and self.promo_price > 0:
            return self.promo_price
        if self.regular_price is not None and self.regular_price > 0:
            return self.regular_price
        return None

    @property
    def has_promo(self) -> bool:
        return (
            self.promo_price is not None
            and self.promo_price > 0
            and (self.regular_price is None or self.promo_price < self.regular_price)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "product_id": self.product_id,
            "description": self.description,
            "brand": self.brand,
            "size": self.size,
            "regular_price": self.regular_price,
            "promo_price": self.promo_price,
            "upc": self.upc,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> KrogerProduct | None:
        if not isinstance(data, Mapping):
            return None
        product_id = _clean_str(data.get("product_id"), 64)
        description = _clean_str(data.get("description"), 160)
        if not product_id and not description:
            return None
        return cls(
            product_id=product_id,
            description=description,
            brand=_clean_str(data.get("brand"), 80),
            size=_clean_str(data.get("size"), 60),
            regular_price=_positive_float(data.get("regular_price")),
            promo_price=_positive_float(data.get("promo_price")),
            upc=_clean_str(data.get("upc"), 32),
        )


@dataclass(frozen=True)
class FetchSummary:
    fetched: int = 0
    cached: int = 0
    skipped_limit: int = 0
    rate_limited: bool = False
    error: str = ""


def _clean_str(value: Any, limit: int = 120) -> str:
    if value is None or isinstance(value, bool):
        return ""
    return " ".join(str(value).split())[:limit].strip()


def _positive_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return round(number, 4)


def _cred_digest(client_id: str, client_secret: str) -> str:
    raw = f"{client_id}\x00{client_secret}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def clear_token_cache() -> None:
    """Clear the in-memory OAuth2 access token cache (mainly for tests)."""
    with _TOKEN_LOCK:
        _TOKEN_CACHE.clear()


def _get_token(
    client_id: str,
    client_secret: str,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    force_refresh: bool = False,
) -> str:
    cid = client_id.strip()
    csec = client_secret.strip()
    if not cid or not csec:
        raise KrogerError("Kroger API credentials are not configured.")

    digest = _cred_digest(cid, csec)
    now_mono = time.monotonic()
    if not force_refresh:
        with _TOKEN_LOCK:
            cached = _TOKEN_CACHE.get(digest)
            if cached is not None and cached[1] > now_mono:
                return cached[0]

    last_exc: Exception | None = None
    for attempt in range(2):  # at most 1 retry
        try:
            with httpx.Client(transport=transport, timeout=timeout) as client:
                response = client.post(
                    TOKEN_URL,
                    auth=(cid, csec),
                    data={"grant_type": "client_credentials", "scope": "product.compact"},
                    headers={"Accept": "application/json"},
                )
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt == 0:
                continue
            raise KrogerError("Could not reach the Kroger API for authentication.") from None

        if response.status_code in (401, 403):
            raise KrogerError("Kroger API rejected the client ID or secret.")
        if response.status_code >= 500 and attempt == 0:
            continue
        if response.status_code < 200 or response.status_code >= 300:
            raise KrogerError(
                f"Kroger authentication failed (HTTP {response.status_code})."
            )
        try:
            payload = response.json()
        except ValueError:
            raise KrogerError("Kroger authentication returned invalid JSON.") from None
        if not isinstance(payload, Mapping):
            raise KrogerError("Kroger authentication returned an unexpected response.")
        token = _clean_str(payload.get("access_token"), 4096)
        if not token:
            raise KrogerError("Kroger authentication response did not include a token.")
        expires_in = _positive_float(payload.get("expires_in")) or 1800.0
        ttl = max(30.0, expires_in - 60.0)
        with _TOKEN_LOCK:
            _TOKEN_CACHE[digest] = (token, time.monotonic() + ttl)
        return token

    _ = last_exc
    raise KrogerError("Could not reach the Kroger API for authentication.")


def _api_get(
    url: str,
    params: Mapping[str, Any],
    *,
    client_id: str,
    client_secret: str,
    transport: httpx.BaseTransport | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Perform a GET against the Kroger API with at most 1 retry."""
    token = _get_token(
        client_id, client_secret, transport=transport, timeout=timeout
    )
    for attempt in range(2):  # at most 1 retry
        try:
            with httpx.Client(transport=transport, timeout=timeout) as client:
                response = client.get(
                    url,
                    params=dict(params),
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json",
                    },
                )
        except httpx.HTTPError:
            if attempt == 0:
                continue
            raise KrogerError("Could not reach the Kroger API.") from None

        if response.status_code == 401 and attempt == 0:
            token = _get_token(
                client_id,
                client_secret,
                transport=transport,
                timeout=timeout,
                force_refresh=True,
            )
            continue
        if response.status_code >= 500 and attempt == 0:
            continue
        if response.status_code == 429:
            raise KrogerError("Kroger API rate limit reached; try again shortly.")
        if response.status_code < 200 or response.status_code >= 300:
            raise KrogerError(
                f"Kroger API returned HTTP {response.status_code}."
            )
        try:
            payload = response.json()
        except ValueError:
            raise KrogerError("Kroger API returned invalid JSON.") from None
        if not isinstance(payload, Mapping):
            return {}
        return dict(payload)

    raise KrogerError("Could not reach the Kroger API.")


def _parse_location(entry: Any) -> KrogerLocation | None:
    if not isinstance(entry, Mapping):
        return None
    location_id = _clean_str(entry.get("locationId"), 64)
    if not location_id:
        return None
    name = _clean_str(entry.get("name"), 120) or f"Store {location_id}"
    chain = _clean_str(entry.get("chain"), 60)
    addr = entry.get("address")
    parts: list[str] = []
    if isinstance(addr, Mapping):
        line1 = _clean_str(addr.get("addressLine1"), 120)
        city = _clean_str(addr.get("city"), 60)
        state = _clean_str(addr.get("state"), 20)
        zip_code = _clean_str(addr.get("zipCode"), 16)
        if line1:
            parts.append(line1)
        city_state = ", ".join(p for p in (city, state) if p)
        if city_state and zip_code:
            parts.append(f"{city_state} {zip_code}")
        elif city_state:
            parts.append(city_state)
        elif zip_code:
            parts.append(zip_code)
    return KrogerLocation(
        location_id=location_id,
        name=name,
        chain=chain,
        address=", ".join(parts),
    )


def search_locations(
    client_id: str,
    client_secret: str,
    zip_code: str,
    *,
    chain: str = "",
    limit: int = 10,
    transport: httpx.BaseTransport | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[KrogerLocation]:
    """Look up nearby Fred Meyer / Kroger stores by 5-digit ZIP code."""
    cleaned_zip = zip_code.strip()
    if not _ZIP_RE.fullmatch(cleaned_zip):
        raise ValueError("Enter a 5-digit ZIP code.")
    params: dict[str, Any] = {
        "filter.zipCode.near": cleaned_zip,
        "filter.limit": max(1, min(int(limit), 20)),
    }
    if chain.strip():
        params["filter.chain"] = chain.strip()
    payload = _api_get(
        LOCATIONS_URL,
        params,
        client_id=client_id,
        client_secret=client_secret,
        transport=transport,
        timeout=timeout,
    )
    raw_list = payload.get("data")
    if not isinstance(raw_list, list):
        return []
    locations: list[KrogerLocation] = []
    for entry in raw_list:
        parsed = _parse_location(entry)
        if parsed is not None:
            locations.append(parsed)

    # Sort Fred Meyer stores first so the owner sees them at the top.
    def _is_fred_meyer(loc: KrogerLocation) -> bool:
        joined = f"{loc.chain} {loc.name}".casefold()
        return "fred" in joined

    locations.sort(key=lambda loc: (not _is_fred_meyer(loc), loc.name.casefold()))
    return locations


def _parse_product(entry: Any) -> KrogerProduct | None:
    if not isinstance(entry, Mapping):
        return None
    product_id = _clean_str(entry.get("productId"), 64)
    description = _clean_str(entry.get("description"), 160)
    if not product_id and not description:
        return None
    brand = _clean_str(entry.get("brand"), 80)
    upc = _clean_str(entry.get("upc"), 32)

    size = ""
    regular: float | None = None
    promo: float | None = None
    raw_items = entry.get("items")
    if isinstance(raw_items, list):
        chosen_item: Mapping[str, Any] | None = None
        for candidate in raw_items:
            if not isinstance(candidate, Mapping):
                continue
            if chosen_item is None:
                chosen_item = candidate
            price_block = candidate.get("price") or candidate.get("nationalPrice")
            if isinstance(price_block, Mapping) and (
                _positive_float(price_block.get("regular")) is not None
                or _positive_float(price_block.get("promo")) is not None
            ):
                chosen_item = candidate
                break
        if chosen_item is not None:
            size = _clean_str(chosen_item.get("size"), 60)
            price_block = chosen_item.get("price")
            if not isinstance(price_block, Mapping):
                price_block = chosen_item.get("nationalPrice")
            if isinstance(price_block, Mapping):
                regular = _positive_float(price_block.get("regular"))
                promo = _positive_float(price_block.get("promo"))

    return KrogerProduct(
        product_id=product_id,
        description=description,
        brand=brand,
        size=size,
        regular_price=regular,
        promo_price=promo,
        upc=upc,
    )


def _sanitize_term(name: str) -> str:
    """Keep only a short, generic item name for Kroger product search."""
    cleaned = _clean_str(name, 60)
    cleaned = re.sub(r"[^\w\s&'-]", " ", cleaned)
    return " ".join(cleaned.split())[:60].strip()


def search_products(
    client_id: str,
    client_secret: str,
    term: str,
    location_id: str,
    *,
    limit: int = 5,
    transport: httpx.BaseTransport | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[KrogerProduct]:
    """Search Kroger products by generic item name at a chosen location."""
    clean_term = _sanitize_term(term)
    clean_loc = _clean_str(location_id, 64)
    if not clean_term or not clean_loc:
        return []
    params = {
        "filter.term": clean_term,
        "filter.locationId": clean_loc,
        "filter.limit": max(1, min(int(limit), 10)),
    }
    payload = _api_get(
        PRODUCTS_URL,
        params,
        client_id=client_id,
        client_secret=client_secret,
        transport=transport,
        timeout=timeout,
    )
    raw_list = payload.get("data")
    if not isinstance(raw_list, list):
        return []
    products: list[KrogerProduct] = []
    for entry in raw_list:
        parsed = _parse_product(entry)
        if parsed is not None:
            products.append(parsed)
    return products


# ---------------------------------------------------------------------------
# Store settings, 6-hour SQLite cache, and remembered item matches
# ---------------------------------------------------------------------------


def _setting(store: Any, key: str) -> str:
    try:
        value = store.get_setting(key)
    except Exception:
        return ""
    return "" if value is None else str(value).strip()


def get_credentials(store: Any) -> tuple[str, str]:
    return _setting(store, CLIENT_ID_KEY), _setting(store, CLIENT_SECRET_KEY)


def has_credentials(store: Any) -> bool:
    cid, csec = get_credentials(store)
    return bool(cid and csec)


def save_credentials(store: Any, client_id: str, client_secret: str) -> None:
    cid = client_id.strip()
    csec = client_secret.strip()
    if not cid or not csec:
        raise ValueError("Both Kroger client ID and client secret are required.")
    store.set_setting(CLIENT_ID_KEY, cid)
    store.set_setting(CLIENT_SECRET_KEY, csec)
    clear_token_cache()


def clear_credentials(store: Any) -> None:
    store.set_setting(CLIENT_ID_KEY, "")
    store.set_setting(CLIENT_SECRET_KEY, "")
    clear_token_cache()


def get_location(store: Any) -> tuple[str, str]:
    return _setting(store, LOCATION_ID_KEY), _setting(store, LOCATION_NAME_KEY)


def save_location(store: Any, location_id: str, location_name: str) -> None:
    loc_id = _clean_str(location_id, 64)
    loc_name = _clean_str(location_name, 160)
    if not loc_id:
        raise ValueError("Choose a store location.")
    store.set_setting(LOCATION_ID_KEY, loc_id)
    store.set_setting(LOCATION_NAME_KEY, loc_name or f"Store {loc_id}")


def is_configured(store: Any) -> bool:
    loc_id, _ = get_location(store)
    return has_credentials(store) and bool(loc_id)


def get_cached_matches(
    conn: sqlite3.Connection,
    key: str,
    location_id: str,
    *,
    now: int | None = None,
) -> list[KrogerProduct] | None:
    """Return cached Kroger matches if present and younger than 6 hours."""
    if not key or not location_id:
        return None
    row = conn.execute(
        "SELECT fetched_at, matches_json FROM kroger_price_cache "
        "WHERE item_key = ? AND location_id = ?",
        (key, location_id),
    ).fetchone()
    if row is None:
        return None
    fetched_at = int(row[0] or 0)
    current = int(time.time()) if now is None else int(now)
    if current - fetched_at > CACHE_TTL_SECONDS:
        return None
    try:
        raw = json.loads(row[1] or "[]")
    except ValueError:
        return []
    if not isinstance(raw, list):
        return []
    result: list[KrogerProduct] = []
    for entry in raw:
        product = KrogerProduct.from_dict(entry)
        if product is not None:
            result.append(product)
    return result


def save_cached_matches(
    conn: sqlite3.Connection,
    key: str,
    location_id: str,
    products: Sequence[KrogerProduct],
    *,
    now: int | None = None,
) -> None:
    if not key or not location_id:
        return
    current = int(time.time()) if now is None else int(now)
    payload = json.dumps([p.to_dict() for p in products], separators=(",", ":"))
    conn.execute(
        "INSERT INTO kroger_price_cache (item_key, location_id, fetched_at, matches_json) "
        "VALUES (?, ?, ?, ?) "
        "ON CONFLICT(item_key, location_id) DO UPDATE SET "
        "fetched_at = excluded.fetched_at, matches_json = excluded.matches_json",
        (key, location_id, current, payload),
    )
    conn.commit()


def get_chosen_product_id(conn: sqlite3.Connection, key: str) -> str | None:
    if not key:
        return None
    row = conn.execute(
        "SELECT product_id FROM kroger_item_choices WHERE item_key = ?",
        (key,),
    ).fetchone()
    if row is None or not row[0]:
        return None
    return str(row[0])


def save_chosen_product(
    conn: sqlite3.Connection,
    key: str,
    product_id: str,
    description: str = "",
    size: str = "",
    *,
    now: int | None = None,
) -> None:
    if not key or not product_id:
        return
    current = int(time.time()) if now is None else int(now)
    conn.execute(
        "INSERT INTO kroger_item_choices (item_key, product_id, description, size, updated_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(item_key) DO UPDATE SET "
        "product_id = excluded.product_id, "
        "description = excluded.description, "
        "size = excluded.size, "
        "updated_at = excluded.updated_at",
        (key, _clean_str(product_id, 64), _clean_str(description, 160), _clean_str(size, 60), current),
    )
    conn.commit()


def select_match(
    matches: Sequence[KrogerProduct], chosen_product_id: str | None
) -> KrogerProduct | None:
    if not matches:
        return None
    if chosen_product_id:
        for product in matches:
            if product.product_id == chosen_product_id:
                return product
    for product in matches:
        if product.effective_price is not None:
            return product
    return matches[0]


def fetch_shopping_prices(
    store: Any,
    item_names: Sequence[str],
    *,
    transport: httpx.BaseTransport | None = None,
    now: int | None = None,
    min_interval: int = MIN_CHECK_INTERVAL_SECONDS,
) -> FetchSummary:
    """Fetch current Fred Meyer prices for shopping list items (cached 6h, max 30/click)."""
    client_id, client_secret = get_credentials(store)
    location_id, _ = get_location(store)
    if not (client_id and client_secret and location_id):
        return FetchSummary(error="Fred Meyer prices are not configured.")

    current = int(time.time()) if now is None else int(now)
    last_raw = _setting(store, LAST_CHECK_KEY)
    try:
        last_check = int(last_raw) if last_raw else 0
    except ValueError:
        last_check = 0
    if min_interval > 0 and last_check and (current - last_check) < min_interval:
        return FetchSummary(rate_limited=True)

    # Deduplicate by item_key while keeping a clean generic name per key.
    unique_items: list[tuple[str, str]] = []
    seen_keys: set[str] = set()
    for name in item_names:
        key = item_key(name)
        term = _sanitize_term(name)
        if not key or not term or key in seen_keys:
            continue
        seen_keys.add(key)
        unique_items.append((key, term))

    conn = store._conn
    fetched = 0
    cached = 0
    skipped_limit = 0
    error_message = ""

    for key, term in unique_items:
        existing = get_cached_matches(conn, key, location_id, now=current)
        if existing is not None:
            cached += 1
            continue
        if fetched >= MAX_ITEMS_PER_CHECK:
            skipped_limit += 1
            continue
        try:
            matches = search_products(
                client_id,
                client_secret,
                term,
                location_id,
                limit=5,
                transport=transport,
            )
        except KrogerError as exc:
            error_message = str(exc)
            break
        save_cached_matches(conn, key, location_id, matches, now=current)
        fetched += 1

    if fetched > 0:
        store.set_setting(LAST_CHECK_KEY, str(current))

    return FetchSummary(
        fetched=fetched,
        cached=cached,
        skipped_limit=skipped_limit,
        rate_limited=False,
        error=error_message,
    )
