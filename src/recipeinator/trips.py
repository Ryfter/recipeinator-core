"""Shopping trip rules and plans based only on your own purchase prices."""

from __future__ import annotations

import json
from datetime import date, datetime
from itertools import combinations
from typing import Any

from recipeinator.purchases import item_key as purchase_item_key
from recipeinator.purchases import list_purchases

_KINDS = ("store", "bulk", "subscription")
_RULES_KEY = "trip_rules"

def _collapse(value: Any) -> str:
    if value is None: return ""
    return " ".join(str(value).split())

def _load_rules(store: Any) -> dict[str, dict[str, Any]]:
    raw = store.get_setting(_RULES_KEY) or ""
    try:
        data = json.loads(raw) if isinstance(raw, str) and raw.strip() else {}
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    rules: dict[str, dict[str, Any]] = {}
    for value in data.values():
        if not isinstance(value, dict): continue
        name = _collapse(value.get("name", "")); kind = _collapse(value.get("kind", "")).lower()
        if not name or kind not in _KINDS: continue
        every_days = value.get("every_days", 0)
        if isinstance(every_days, bool) or not isinstance(every_days, int): every_days = 0
        rules[purchase_item_key(name)] = {"name": name, "kind": kind, "store": _collapse(value.get("store", "")), "every_days": every_days}
    return rules

def _save_rules(store: Any, rules: dict[str, dict[str, Any]]) -> None:
    store.set_setting(_RULES_KEY, json.dumps(rules, ensure_ascii=False, sort_keys=True))

def list_rules(store: Any) -> list[dict[str, Any]]:
    rules = [dict(rule) for rule in _load_rules(store).values()]
    return [row[2] for row in sorted((rule["name"].casefold(), rule["name"], rule) for rule in rules)]

def set_rule(store: Any, name: str, kind: str, where: str = "", every_days: Any = 0) -> dict[str, Any]:
    clean_name = _collapse(name)
    if not clean_name: raise ValueError("name must not be empty")
    clean_kind = _collapse(kind).lower()
    if clean_kind not in _KINDS: raise ValueError(f"unknown kind: {clean_kind}")
    clean_where = _collapse(where)
    if isinstance(every_days, bool): raise ValueError("every_days must be a whole number")
    try:
        every = int(every_days.strip() or "0") if isinstance(every_days, str) else int(every_days or 0)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("every_days must be a whole number") from None
    if clean_kind in ("store", "bulk") and not clean_where: raise ValueError("store is required for store and bulk rules")
    if clean_kind == "subscription" and every < 1: raise ValueError("every_days must be at least 1 for subscription rules")
    rule = {"name": clean_name, "kind": clean_kind, "store": clean_where, "every_days": every}
    rules = _load_rules(store); rules[purchase_item_key(clean_name)] = rule
    _save_rules(store, rules)
    return dict(rule)

def remove_rule(store: Any, name: str) -> bool:
    key = purchase_item_key(_collapse(name))
    if not key: return False
    rules = _load_rules(store)
    if key not in rules: return False
    del rules[key]; _save_rules(store, rules)
    return True

def _price_index(store: Any) -> tuple[dict[str, dict[str, tuple[int, date | None]]], dict[str, str]]:
    conn = getattr(store, "_conn", store)
    try:
        purchases = list_purchases(conn, limit=100000)
    except Exception:
        purchases = []
    prices: dict[str, dict[str, tuple[int, date | None]]] = {}; displays: dict[str, str] = {}
    for purchase in purchases:
        store_key = _collapse(purchase.store).casefold()
        displays.setdefault(store_key, _collapse(purchase.store) or "(no store)")
        by_store = prices.setdefault(purchase_item_key(purchase.item), {})
        if store_key in by_store: continue
        quantity = int(purchase.quantity or 1)
        bought_on = purchase.bought_on.date() if isinstance(purchase.bought_on, datetime) else purchase.bought_on
        by_store[store_key] = (int(round(purchase.price_cents / quantity)), bought_on)
    return prices, displays

def plan_trip(store: Any, names: list[str], max_stops: int, today: date) -> dict[str, Any]:
    if isinstance(today, datetime): today = today.date()
    try:
        stop_limit = int(max_stops)
    except (TypeError, ValueError, OverflowError):
        stop_limit = 2
    stop_limit = max(1, stop_limit)
    rules = _load_rules(store)
    prices, displays = _price_index(store)
    seen: set[str] = set(); clean_names: list[str] = []; subscribed: list[str] = []
    fixed: dict[str, str] = {}; fixed_stores: dict[str, str] = {}; free: list[str] = []
    for raw_name in names or []:
        name = _collapse(raw_name)
        if not name: continue
        key = purchase_item_key(name)
        if not key or key in seen: continue
        seen.add(key); clean_names.append(name)
        rule = rules.get(key)
        if rule is not None and rule["kind"] == "subscription":
            subscribed.append(name)
        elif rule is not None and rule["kind"] in ("store", "bulk"):
            store_key = _collapse(rule["store"]).casefold()
            fixed[key] = store_key; fixed_stores.setdefault(store_key, _collapse(rule["store"]) or "(no store)")
        else:
            free.append(key)
    counts: dict[str, int] = {}
    for key in free:
        for store_key in prices.get(key, {}):
            counts[store_key] = counts.get(store_key, 0) + 1
    ranked = sorted((-count, displays[store_key].casefold(), displays[store_key], store_key) for store_key, count in counts.items())
    top = [row[3] for row in ranked[:10]]
    candidates = [row[2] for row in sorted((displays[store_key].casefold(), displays[store_key], store_key) for store_key in top)]
    def display_for(store_key: str) -> str:
        if store_key in fixed_stores: return fixed_stores[store_key]
        return displays.get(store_key) or store_key or "(no store)"
    def evaluate(chosen: set[str]) -> tuple[int, int]:
        priced = 0; total = 0
        for key, store_key in fixed.items():
            entry = prices.get(key, {}).get(store_key)
            if entry is not None: priced += 1; total += entry[0]
        for key in free:
            values = [entry[0] for store_key, entry in prices.get(key, {}).items() if store_key in chosen]
            if values: priced += 1; total += min(values)
        return priced, total
    def best_combo(wanted: int) -> tuple[str, ...]:
        if wanted <= 0 or not candidates: return ()
        best: tuple[str, ...] = (); best_score: tuple[int, int, tuple[str, ...]] | None = None
        for combo in combinations(candidates, min(wanted, len(candidates))):
            priced, total = evaluate(set(fixed_stores) | set(combo))
            score = (-priced, total, tuple(display_for(store_key).casefold() for store_key in combo))
            if best_score is None or score < best_score: best = combo; best_score = score
        return best
    options: list[dict[str, Any]] = []
    for stop_count in range(1, stop_limit + 1):
        chosen = set(fixed_stores) if len(fixed_stores) >= stop_count else set(fixed_stores) | set(best_combo(stop_count - len(fixed_stores)))
        priced, total = evaluate(chosen)
        store_names = [row[1] for row in sorted((display_for(store_key).casefold(), display_for(store_key)) for store_key in chosen)]
        options.append({"stops": stop_count, "stores": store_names, "priced": priced, "total_cents": total})
    stops_by_store = {store_key: {"store": display_for(store_key), "items": []} for store_key in chosen}
    unplaced: list[str] = []; total_cents = 0
    for name in clean_names:
        key = purchase_item_key(name)
        rule = rules.get(key)
        if rule is not None and rule["kind"] == "subscription": continue
        if key in fixed:
            store_key = fixed[key]; entry = prices.get(key, {}).get(store_key)
        else:
            store_key = ""; entry = None; best_score = None
            for candidate_key in chosen:
                candidate = prices.get(key, {}).get(candidate_key)
                if candidate is None: continue
                score = (candidate[0], display_for(candidate_key).casefold(), display_for(candidate_key))
                if best_score is None or score < best_score: best_score = score; store_key = candidate_key; entry = candidate
            if entry is None: unplaced.append(name); continue
        price_cents = entry[0] if entry is not None else None
        bought_on = entry[1] if entry is not None else None
        if price_cents is not None: total_cents += price_cents
        old = bought_on is not None and (today - bought_on).days > 90
        stops_by_store[store_key]["items"].append({"name": name, "price_cents": price_cents, "bought_on": bought_on, "old": bool(old), "fixed": key in fixed})
    ordered = sorted((display_for(store_key).casefold(), display_for(store_key), store_key) for store_key in stops_by_store)
    stops = [stops_by_store[row[2]] for row in ordered if stops_by_store[row[2]]["items"]]
    return {"subscribed": subscribed, "stops": stops, "unplaced": unplaced, "total_cents": total_cents, "options": options}
