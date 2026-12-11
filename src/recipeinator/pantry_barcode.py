"""Barcode lookup (cached Open Food Facts), pantry use/toss actions, and event history."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import csv
from dataclasses import dataclass
from datetime import date, datetime, timezone
import io
import json
import re
import sqlite3
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request as UrlRequest, urlopen

from recipeinator.pantry import clean_list, parse_have

OPEN_FOOD_FACTS_URL = "https://world.openfoodfacts.org/api/v2/product/{code}.json"
USER_AGENT = "recipeinator"
LOOKUP_TIMEOUT = 5.0
MAX_ITEM_CHARS = 80
MAX_DEVICE_LABEL_CHARS = 60
VALID_ACTIONS: frozenset[str] = frozenset({"added", "used", "tossed"})

_BARCODE_RE = re.compile(r"^[0-9]{4,32}$")


@dataclass(frozen=True)
class BarcodeLookup:
    barcode: str
    name: str
    found: bool
    source: str
    from_cache: bool
    error: str = ""


def _conn(store: Any) -> sqlite3.Connection:
    return store._conn


def _now_pair(now: datetime | None = None) -> tuple[str, str]:
    """Return ``(utc_iso, local_date_iso)`` for the server's current clock (or *now*)."""
    current = now if now is not None else datetime.now().astimezone()
    if current.tzinfo is None:
        current = current.astimezone()
    utc_iso = current.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    local_date = current.date().isoformat()
    return utc_iso, local_date


def normalize_barcode(raw: str) -> str:
    """Strip spaces and hyphens and validate digits-only barcode (4-32 digits)."""
    cleaned = re.sub(r"[\s-]+", "", str(raw or ""))
    if not _BARCODE_RE.fullmatch(cleaned):
        raise ValueError("Enter a barcode using digits only (4 to 32 digits).")
    return cleaned


def clean_device_label(raw: Any) -> str:
    """Tidy a user-supplied device label."""
    if not isinstance(raw, str):
        return ""
    return " ".join(raw.split())[:MAX_DEVICE_LABEL_CHARS]


def summarize_user_agent(ua: str | None) -> str:
    """Return a short, human-readable device/browser summary such as 'iPhone Safari'."""
    text = str(ua or "")
    low = text.lower()
    if not low.strip():
        return "Browser"

    if "iphone" in low:
        device = "iPhone"
    elif "ipad" in low:
        device = "iPad"
    elif "android" in low:
        device = "Android"
    elif "macintosh" in low or "mac os x" in low:
        device = "Mac"
    elif "windows" in low:
        device = "Windows"
    elif "linux" in low:
        device = "Linux"
    else:
        device = ""

    if "edg/" in low or "edgios" in low or "edga" in low:
        browser = "Edge"
    elif "opr/" in low or "opera" in low:
        browser = "Opera"
    elif "firefox/" in low or "fxios" in low:
        browser = "Firefox"
    elif "chrome/" in low or "crios" in low:
        browser = "Chrome"
    elif "safari/" in low:
        browser = "Safari"
    else:
        browser = ""

    summary = " ".join(part for part in (device, browser) if part).strip()
    return summary or "Browser"


def _default_http_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
    req = UrlRequest(url, headers=headers, method="GET")
    try:
        with urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            return int(status), resp.read(256 * 1024)
    except HTTPError as exc:
        return int(exc.code), b""


def _extract_product_name(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    if payload.get("status") != 1:
        return ""
    product = payload.get("product")
    if not isinstance(product, dict):
        return ""
    for key in ("product_name", "product_name_en", "generic_name"):
        value = product.get(key)
        if isinstance(value, str):
            cleaned = " ".join(value.split())[:MAX_ITEM_CHARS]
            if cleaned:
                return cleaned
    return ""


def get_cached_barcode(store: Any, raw_code: str) -> BarcodeLookup | None:
    """Return a cached barcode entry if present, or None."""
    code = normalize_barcode(raw_code)
    row = _conn(store).execute(
        "SELECT barcode, name, source FROM barcode_cache WHERE barcode = ?",
        (code,),
    ).fetchone()
    if row is None:
        return None
    name = str(row["name"] or "")
    return BarcodeLookup(
        barcode=str(row["barcode"]),
        name=name,
        found=bool(name),
        source=str(row["source"] or ""),
        from_cache=True,
    )


def save_barcode_name(
    store: Any, raw_code: str, name: str, *, now: datetime | None = None
) -> str:
    """Remember a manually typed product name for *raw_code* in ``barcode_cache``."""
    code = normalize_barcode(raw_code)
    clean_name = " ".join(str(name or "").split())[:MAX_ITEM_CHARS]
    if not clean_name:
        return ""
    utc_iso, _ = _now_pair(now)
    _conn(store).execute(
        "INSERT OR REPLACE INTO barcode_cache (barcode, name, source, fetched_at) "
        "VALUES (?, ?, 'manual', ?)",
        (code, clean_name, utc_iso),
    )
    return clean_name


def lookup_barcode(
    store: Any,
    raw_code: str,
    *,
    http_get: Callable[[str, dict[str, str], float], tuple[int, bytes]] | None = None,
    now: datetime | None = None,
) -> BarcodeLookup:
    """Look up *raw_code* in ``barcode_cache`` first, then Open Food Facts (once)."""
    code = normalize_barcode(raw_code)
    cached = get_cached_barcode(store, code)
    if cached is not None:
        return cached

    fetcher = http_get or _default_http_get
    url = OPEN_FOOD_FACTS_URL.format(code=code)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    try:
        status, body = fetcher(url, headers, LOOKUP_TIMEOUT)
    except (URLError, TimeoutError, OSError):
        return BarcodeLookup(
            barcode=code,
            name="",
            found=False,
            source="error",
            from_cache=False,
            error="Could not reach Open Food Facts right now. Type the item name below.",
        )

    utc_iso, _ = _now_pair(now)
    if status == 404:
        _conn(store).execute(
            "INSERT OR REPLACE INTO barcode_cache (barcode, name, source, fetched_at) "
            "VALUES (?, '', 'not_found', ?)",
            (code, utc_iso),
        )
        return BarcodeLookup(
            barcode=code,
            name="",
            found=False,
            source="not_found",
            from_cache=False,
        )

    if status < 200 or status >= 300:
        return BarcodeLookup(
            barcode=code,
            name="",
            found=False,
            source="error",
            from_cache=False,
            error="Could not reach Open Food Facts right now. Type the item name below.",
        )

    try:
        payload = json.loads(body.decode("utf-8", errors="replace"))
    except ValueError:
        return BarcodeLookup(
            barcode=code,
            name="",
            found=False,
            source="error",
            from_cache=False,
            error="Received an unreadable reply from Open Food Facts. Type the item name below.",
        )

    name = _extract_product_name(payload)
    source = "openfoodfacts" if name else "not_found"
    _conn(store).execute(
        "INSERT OR REPLACE INTO barcode_cache (barcode, name, source, fetched_at) "
        "VALUES (?, ?, ?, ?)",
        (code, name, source, utc_iso),
    )
    return BarcodeLookup(
        barcode=code,
        name=name,
        found=bool(name),
        source=source,
        from_cache=False,
    )


def item_in_have(saved_have: str | None, item: str) -> bool:
    """Return True if *item* is present in *saved_have* under ``parse_have`` rules."""
    wanted = parse_have(item)
    if not wanted:
        return False
    current = set(parse_have(saved_have or ""))
    return wanted[0] in current


def add_to_have(saved_have: str | None, items: Sequence[str]) -> str:
    """Append *items* to *saved_have* using ``clean_list`` / ``parse_have`` rules."""
    parts: list[str] = []
    if saved_have:
        parts.append(saved_have)
    parts.extend(str(entry) for entry in items if str(entry).strip())
    return "\n".join(clean_list("\n".join(parts)))


def remove_from_have(saved_have: str | None, item: str) -> tuple[str, bool]:
    """Remove *item* from *saved_have* under ``parse_have`` rules."""
    current = parse_have(saved_have or "")
    targets = set(parse_have(item))
    if not targets:
        return "\n".join(current), False
    kept = [entry for entry in current if entry not in targets]
    return "\n".join(kept), len(kept) != len(current)


def record_event(
    store: Any,
    *,
    item: str,
    action: str,
    barcode: str = "",
    device_label: str = "",
    device_summary: str = "",
    who: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Insert a pantry event row with UTC timestamp and local date."""
    clean_action = str(action or "").strip().lower()
    if clean_action not in VALID_ACTIONS:
        raise ValueError("Action must be added, used, or tossed.")
    clean_item = " ".join(str(item or "").split())[:MAX_ITEM_CHARS]
    if not clean_item:
        raise ValueError("Say what the item is.")
    clean_code = ""
    if str(barcode or "").strip():
        clean_code = normalize_barcode(str(barcode))
    label = clean_device_label(device_label)
    summary = clean_device_label(device_summary)
    actor = clean_device_label(who) or label or summary
    utc_iso, local_date = _now_pair(now)

    cur = _conn(store).execute(
        "INSERT INTO pantry_events "
        "(item, barcode, action, timestamp, local_date, device_label, device_summary, who) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (clean_item, clean_code, clean_action, utc_iso, local_date, label, summary, actor),
    )
    return {
        "id": int(cur.lastrowid or 0),
        "item": clean_item,
        "barcode": clean_code,
        "action": clean_action,
        "timestamp": utc_iso,
        "local_date": local_date,
        "device_label": label,
        "device_summary": summary,
        "who": actor,
    }


def apply_pantry_action(
    store: Any,
    *,
    item: str,
    action: str,
    barcode: str = "",
    device_label: str = "",
    device_summary: str = "",
    who: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Apply added/used/tossed to ``pantry_have``, remember barcode name, and log the event."""
    clean_action = str(action or "").strip().lower()
    if clean_action not in VALID_ACTIONS:
        raise ValueError("Action must be added, used, or tossed.")
    clean_item = " ".join(str(item or "").split())[:MAX_ITEM_CHARS]
    if not clean_item:
        raise ValueError("Say what the item is.")

    clean_code = ""
    if str(barcode or "").strip():
        clean_code = normalize_barcode(str(barcode))
        existing = get_cached_barcode(store, clean_code)
        if existing is None or not existing.name or existing.source == "not_found":
            save_barcode_name(store, clean_code, clean_item, now=now)

    saved_have = store.get_setting("pantry_have") or ""
    if clean_action == "added":
        updated_have = add_to_have(saved_have, [clean_item])
        store.set_setting("pantry_have", updated_have)
    else:
        updated_have, _ = remove_from_have(saved_have, clean_item)
        store.set_setting("pantry_have", updated_have)

    return record_event(
        store,
        item=clean_item,
        action=clean_action,
        barcode=clean_code,
        device_label=device_label,
        device_summary=device_summary,
        who=who,
        now=now,
    )


def list_events(
    store: Any, *, action: str = "", limit: int = 200
) -> list[dict[str, Any]]:
    """Return pantry events newest first, optionally filtered by *action*."""
    clean_action = str(action or "").strip().lower()
    capped_limit = max(1, min(int(limit), 2000))
    if clean_action in VALID_ACTIONS:
        rows = _conn(store).execute(
            "SELECT id, item, barcode, action, timestamp, local_date, "
            "device_label, device_summary, who "
            "FROM pantry_events WHERE action = ? ORDER BY id DESC LIMIT ?",
            (clean_action, capped_limit),
        ).fetchall()
    else:
        rows = _conn(store).execute(
            "SELECT id, item, barcode, action, timestamp, local_date, "
            "device_label, device_summary, who "
            "FROM pantry_events ORDER BY id DESC LIMIT ?",
            (capped_limit,),
        ).fetchall()
    return [
        {
            "id": int(row["id"]),
            "item": str(row["item"]),
            "barcode": str(row["barcode"]),
            "action": str(row["action"]),
            "timestamp": str(row["timestamp"]),
            "local_date": str(row["local_date"]),
            "device_label": str(row["device_label"]),
            "device_summary": str(row["device_summary"]),
            "who": str(row["who"]),
        }
        for row in rows
    ]


def wasted_this_month(store: Any, *, today: date | None = None) -> int:
    """Count 'tossed' events in the current calendar month (by ``local_date``)."""
    current_day = today or date.today()
    prefix = f"{current_day.year:04d}-{current_day.month:02d}-%"
    row = _conn(store).execute(
        "SELECT COUNT(*) FROM pantry_events WHERE action = 'tossed' AND local_date LIKE ?",
        (prefix,),
    ).fetchone()
    return int(row[0]) if row else 0


def events_to_csv(events: Sequence[dict[str, Any]]) -> str:
    """Render pantry events as RFC 4180 CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        ["date", "timestamp", "item", "barcode", "action", "device_label", "device_summary", "who"]
    )
    for event in events:
        writer.writerow(
            [
                event.get("local_date", ""),
                event.get("timestamp", ""),
                event.get("item", ""),
                event.get("barcode", ""),
                event.get("action", ""),
                event.get("device_label", ""),
                event.get("device_summary", ""),
                event.get("who", ""),
            ]
        )
    return buf.getvalue()
