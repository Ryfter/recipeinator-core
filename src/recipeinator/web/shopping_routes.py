"""Shopping list page and storage for the recipes chosen for a shop."""

from __future__ import annotations

import json
from datetime import date
from fractions import Fraction
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from recipeinator import kroger
from recipeinator.purchases import (
    add_purchase,
    item_key as purchase_item_key,
    known_stores,
    last_used_store,
    shopping_price_summary,
)
from recipeinator.scale import parse_factor, scale_recipe
from recipeinator.units import convert_ingredient
from recipeinator.shoplist import (
    AISLES,
    add_extra,
    aisle_of,
    checked_keys,
    clear_checked,
    item_key,
    list_extras,
    remove_extra,
    set_aisle,
    set_checked,
    version as _shopping_version,
)
from recipeinator.shopping import (
    clean_skip,
    merge_ingredients,
    skip_key,
    without_skipped,
)
from recipeinator.store import open_store

_SETTING_KEY = "shopping_list"
_SIZE_UNITS = ("oz", "lb", "g", "kg", "ml", "l", "fl oz", "ct", "each")
_PRICE_NOTICES = {
    "checked": "Updated Fred Meyer prices.",
    "cached": "Fred Meyer prices are already up to date (cached for 6 hours).",
    "capped": f"Updated {kroger.MAX_ITEMS_PER_CHECK} items (limit {kroger.MAX_ITEMS_PER_CHECK} per check).",
    "rate_limited": "Please wait a few seconds before checking Fred Meyer prices again.",
    "paid": "Purchase recorded.",
}
_PRICE_ERRORS = {
    "paid": "Could not record purchase; check the price and date.",
    "api": "Could not fetch Fred Meyer prices right now. Everything else still works.",
}

_UNIT_PLURALS: dict[str, str] = {
    "cup": "cups",
    "clove": "cloves",
    "can": "cans",
    "pinch": "pinches",
    "slice": "slices",
    "package": "packages",
    "packet": "packets",
    "bunch": "bunches",
    "head": "heads",
    "piece": "pieces",
    "stick": "sticks",
    "sheet": "sheets",
    "sprig": "sprigs",
    "stalk": "stalks",
    "scoop": "scoops",
}


def _normalized_scale_text(text: Any) -> str:
    raw = str(text or "").strip()
    if not raw:
        return "1"
    try:
        parse_factor(raw)
    except Exception:
        return "1"
    return raw


def _parse_scale(text: Any) -> Fraction:
    try:
        return parse_factor(str(text or "").strip() or "1")
    except Exception:
        return Fraction(1, 1)


def _get_recipe(store: Any, recipe_id: str) -> Any:
    try:
        return store.get(recipe_id)
    except Exception:
        return None


def _get_setting(store: Any) -> str:
    getter = getattr(store, "get_setting", None)
    if getter is None:
        return ""
    try:
        value = getter(_SETTING_KEY)
    except TypeError:
        value = getter(_SETTING_KEY, "")
    if value is None:
        return ""
    if isinstance(value, list):
        return json.dumps(value)
    return value if isinstance(value, str) else str(value)


def _load_entries(store: Any) -> list[dict[str, Any]]:
    """Return the saved shopping entries: {id, scale} plus 'skip' when set.

    'skip' lists the ingredient names left off the list for that recipe.
    Entries saved before skip lists existed load unchanged.
    """
    raw = _get_setting(store)
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []

    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in data:
        skip: list[str] = []
        if isinstance(item, dict):
            raw_id = item.get("id", item.get("recipe_id", ""))
            raw_scale = item.get("scale", "1")
            skip = clean_skip(item.get("skip"))
        elif isinstance(item, str):
            raw_id = item
            raw_scale = "1"
        else:
            continue
        recipe_id = str(raw_id or "").strip()
        if not recipe_id or recipe_id in seen:
            continue
        seen.add(recipe_id)
        entry: dict[str, Any] = {
            "id": recipe_id,
            "scale": _normalized_scale_text(raw_scale),
        }
        if skip:
            entry["skip"] = skip
        entries.append(entry)
    return entries


def _save_entries(store: Any, entries: list[dict[str, Any]]) -> None:
    value = json.dumps(entries) if entries else ""
    store.set_setting(_SETTING_KEY, value)


def _shopping_count(db_path: Path | str) -> int:
    try:
        with open_store(db_path) as store:
            entries = _load_entries(store)
            return sum(
                1
                for entry in entries
                if _get_recipe(store, entry["id"]) is not None
            )
    except Exception:
        return 0


def _form_values(form: Any, *names: str) -> list[str]:
    for name in names:
        values: list[Any] = []
        getlist = getattr(form, "getlist", None)
        if callable(getlist):
            try:
                values = list(getlist(name))
            except Exception:
                values = []
        if values:
            cleaned = [
                str(value).strip()
                for value in values
                if value is not None and str(value).strip()
            ]
            if cleaned:
                return cleaned
        single = form.get(name, "")
        if single is not None and str(single).strip():
            return [str(single).strip()]
    return []


def _ids_and_scale(form: Any) -> tuple[list[str], str]:
    raw_ids = _form_values(form, "recipe_id") or _form_values(form, "ids")
    scale_values = _form_values(form, "scale")
    scale_text = _normalized_scale_text(scale_values[0] if scale_values else "1")
    recipe_ids: list[str] = []
    for recipe_id in raw_ids:
        if recipe_id not in recipe_ids:
            recipe_ids.append(recipe_id)
    return recipe_ids, scale_text


def _units_value(text: Any) -> str:
    value = str(text or "").strip().casefold()
    return value if value in ("metric", "us", "original") else ""


def _pick_url(recipe_id: str, scale_text: str = "1", units: str = "") -> str:
    """Return the ingredient picker URL for a recipe, keeping scale and units."""
    params: dict[str, str] = {}
    if scale_text and scale_text != "1":
        params["scale"] = scale_text
    if units:
        params["units"] = units
    url = f"/recipes/{quote(recipe_id, safe='')}/shopping-pick"
    return f"{url}?{urlencode(params)}" if params else url


def _display_unit(unit: str, amount: str) -> str:
    if unit and amount.strip() and amount.strip() != "1":
        return _UNIT_PLURALS.get(unit, unit)
    return unit


def register_shopping_routes(
    app: Any, templates: Any, *, db_path: Path | str
) -> None:
    """Register the shopping list page and its add/remove/clear routes."""
    env = getattr(templates, "env", None)
    if env is not None:
        try:
            env.globals["shopping_count"] = lambda: _shopping_count(db_path)
            env.globals["shopping_pick_url"] = (
                lambda recipe_id, scale="", units="": _pick_url(
                    str(recipe_id), _normalized_scale_text(scale), _units_value(units)
                )
            )
        except Exception:
            pass

    @app.get("/static/convert-icon.svg")
    def convert_icon() -> FileResponse:
        return FileResponse(
            Path(__file__).parent / "static" / "convert-icon.svg",
            media_type="image/svg+xml",
        )

    @app.get("/shopping", response_class=HTMLResponse)
    def shopping_page(request: Request) -> HTMLResponse:
        chosen: list[dict[str, Any]] = []
        merge_entries: list[tuple[Any, Fraction]] = []
        extras: list[dict[str, Any]] = []
        checked: set[str] = set()
        shopping_version = ""

        with open_store(db_path) as store:
            for entry in _load_entries(store):
                recipe = _get_recipe(store, entry["id"])
                if recipe is None:
                    continue
                scale_text = _normalized_scale_text(entry["scale"])
                skip = entry.get("skip") or []
                kept = without_skipped(recipe, skip)
                skipped_count = len(recipe.ingredients) - len(kept.ingredients)
                chosen.append(
                    {
                        "recipe_id": recipe.recipe_id,
                        "id": recipe.recipe_id,
                        "title": recipe.title,
                        "scale": scale_text,
                        "recipe": recipe,
                        "skipped_count": skipped_count,
                        "pick_url": _pick_url(recipe.recipe_id, scale_text),
                    }
                )
                merge_entries.append((kept, _parse_scale(scale_text)))

            extras = list_extras(store)
            checked = checked_keys(store)
            shopping_version = _shopping_version(store)

        lines: list[dict[str, Any]] = []
        for line in merge_ingredients(merge_entries):
            display_unit = _display_unit(line.unit, line.amount)
            parts: list[str] = []
            if line.amount:
                parts.append(line.amount)
            if display_unit:
                parts.append(display_unit)
            parts.append(line.name)
            text = " ".join(parts)
            if line.recipes:
                text = f"{text} — {', '.join(line.recipes)}"
            alternatives = getattr(line, "alternatives", ()) or ()
            alternatives_json = json.dumps(
                [
                    {"amount": alternative.amount, "unit": alternative.unit}
                    for alternative in alternatives
                ],
                ensure_ascii=False,
                separators=(",", ":"),
            )
            tip = " ".join(
                f"= {alternative.amount} {alternative.unit}"
                for alternative in alternatives
            )
            lines.append(
                {
                    "name": line.name,
                    "amount": line.amount,
                    "unit": display_unit,
                    "canonical_unit": line.unit,
                    "recipes": line.recipes,
                    "text": text,
                    "line": line,
                    "alternatives": alternatives,
                    "alternatives_json": alternatives_json,
                    "tip": tip,
                }
            )

        with open_store(db_path) as store:
            for line in lines:
                line["aisle"] = aisle_of(store, line["name"])
                line["checked"] = item_key(line["name"]) in checked
            for extra in extras:
                extra["aisle"] = aisle_of(store, extra["name"])
                extra["checked"] = item_key(extra["name"]) in checked

            pricing_inputs = [
                (line["name"], line["amount"], line["canonical_unit"])
                for line in lines
            ] + [(extra["name"], "", "") for extra in extras]
            price_summary = shopping_price_summary(store._conn, pricing_inputs)
            last_store = last_used_store(store)
            store_options = known_stores(store._conn)
            kroger_ready = kroger.is_configured(store)
            loc_id, loc_name = kroger.get_location(store)

            def _attach_prices(entry: dict[str, Any]) -> None:
                pkey = purchase_item_key(entry["name"])
                entry["purchase_key"] = pkey
                entry["price_info"] = price_summary.by_key.get(pkey)
                if kroger_ready and pkey and loc_id:
                    matches = kroger.get_cached_matches(store._conn, pkey, loc_id) or []
                    chosen_pid = kroger.get_chosen_product_id(store._conn, pkey)
                    entry["kroger_matches"] = matches
                    entry["kroger_match"] = kroger.select_match(matches, chosen_pid)
                    entry["kroger_chosen_id"] = chosen_pid or ""
                else:
                    entry["kroger_matches"] = []
                    entry["kroger_match"] = None
                    entry["kroger_chosen_id"] = ""

            for line in lines:
                _attach_prices(line)
            for extra in extras:
                _attach_prices(extra)

        groups: list[dict[str, Any]] = []
        for aisle in AISLES:
            items: list[dict[str, Any]] = []
            for is_checked in (False, True):
                items.extend(
                    {
                        "kind": "line",
                        "line": line,
                        "name": line["name"],
                        "aisle": aisle,
                        "checked": line["checked"],
                    }
                    for line in lines
                    if line["aisle"] == aisle and line["checked"] == is_checked
                )
                items.extend(
                    {
                        "kind": "extra",
                        "extra": extra,
                        "name": extra["name"],
                        "aisle": aisle,
                        "checked": extra["checked"],
                    }
                    for extra in extras
                    if extra["aisle"] == aisle and extra["checked"] == is_checked
                )
            groups.append({"aisle": aisle, "rows": items})

        notice_key = (request.query_params.get("price_notice") or "").strip()
        error_key = (request.query_params.get("price_error") or "").strip()

        return templates.TemplateResponse(
            request,
            "shopping.html",
            {
                "chosen": chosen,
                "entries": chosen,
                "recipes": chosen,
                "lines": lines,
                "extras": extras,
                "groups": groups,
                "aisles": AISLES,
                "shopping_version": shopping_version,
                "version": shopping_version,
                "price_summary": price_summary,
                "last_store": last_store,
                "known_stores": store_options,
                "size_units": _SIZE_UNITS,
                "today": date.today().isoformat(),
                "kroger_ready": kroger_ready,
                "kroger_location_name": loc_name,
                "price_notice": _PRICE_NOTICES.get(notice_key, ""),
                "price_error": _PRICE_ERRORS.get(error_key, ""),
                "csrf_token": getattr(app.state, "csrf_token", ""),
            },
        )

    @app.post("/shopping/add", response_model=None)
    async def add_to_shopping(request: Request) -> Any:
        form = await request.form()
        recipe_ids, scale_text = _ids_and_scale(form)
        with open_store(db_path) as store:
            for recipe_id in recipe_ids:
                if _get_recipe(store, recipe_id) is None:
                    raise HTTPException(status_code=404, detail="Recipe not found")
            entries = _load_entries(store)
            positions = {
                entry["id"]: index for index, entry in enumerate(entries)
            }
            for recipe_id in recipe_ids:
                # Adding the whole recipe brings back any skipped ingredients.
                if recipe_id in positions:
                    entries[positions[recipe_id]] = {"id": recipe_id, "scale": scale_text}
                else:
                    positions[recipe_id] = len(entries)
                    entries.append({"id": recipe_id, "scale": scale_text})
            _save_entries(store, entries)
        return RedirectResponse(url="/shopping", status_code=303)

    def _render_picker(
        request: Request,
        recipe: Any,
        *,
        scale_text: str,
        units: str,
        selected_keys: set[str],
        error: str = "",
        status_code: int = 200,
    ) -> HTMLResponse:
        shown = recipe
        factor = _parse_scale(scale_text)
        if factor != 1:
            try:
                shown = scale_recipe(recipe, factor).recipe
            except Exception:
                shown = recipe
        items: list[dict[str, Any]] = []
        for index, ingredient in enumerate(recipe.ingredients):
            name = " ".join(str(ingredient.name or "").split())
            if not name:
                continue
            display = shown.ingredients[index] if index < len(shown.ingredients) else ingredient
            if units in ("metric", "us"):
                try:
                    display = convert_ingredient(display, units)
                except Exception:
                    pass
            amount = str(display.amount or "").strip()
            items.append(
                {
                    "index": index,
                    "name": name,
                    "amount": amount,
                    "unit": _display_unit(str(display.unit or ""), amount),
                    "preparation": str(ingredient.preparation or "").strip(),
                    "checked": skip_key(name) in selected_keys,
                }
            )
        base_url = _pick_url(recipe.recipe_id, scale_text, units)
        joiner = "&" if "?" in base_url else "?"
        return templates.TemplateResponse(
            request,
            "shopping_pick.html",
            {
                "recipe": recipe,
                "items": items,
                "scale_text": scale_text,
                "units": units,
                "select_all_url": f"{base_url}{joiner}all=1",
                "clear_all_url": f"{base_url}{joiner}all=0",
                "error": error,
                "csrf_token": getattr(app.state, "csrf_token", ""),
            },
            status_code=status_code,
        )

    @app.get("/recipes/{recipe_id}/shopping-pick", response_class=HTMLResponse)
    def shopping_pick_page(request: Request, recipe_id: str) -> HTMLResponse:
        params = request.query_params
        scale_text = _normalized_scale_text(params.get("scale", ""))
        units = _units_value(params.get("units", ""))
        with open_store(db_path) as store:
            recipe = _get_recipe(store, recipe_id)
            if recipe is None:
                raise HTTPException(status_code=404, detail="Recipe not found")
            saved = next(
                (e for e in _load_entries(store) if e["id"] == recipe.recipe_id),
                None,
            )
        all_keys = {skip_key(i.name) for i in recipe.ingredients}
        choice = params.get("all", "")
        if choice == "0":
            selected = set()
        elif choice == "1" or saved is None:
            selected = all_keys
        else:
            # Coming back to a recipe already on the list: show what was skipped.
            selected = all_keys - {skip_key(n) for n in saved.get("skip") or []}
        return _render_picker(
            request, recipe, scale_text=scale_text, units=units, selected_keys=selected
        )

    @app.post("/shopping/add-picked", response_model=None)
    async def add_picked_to_shopping(request: Request) -> Any:
        form = await request.form()
        recipe_id = (_form_values(form, "recipe_id") or [""])[0]
        scale_text = _normalized_scale_text((_form_values(form, "scale") or ["1"])[0])
        units = _units_value((_form_values(form, "units") or [""])[0])
        picked = {skip_key(name) for name in _form_values(form, "ingredient")}
        with open_store(db_path) as store:
            recipe = _get_recipe(store, recipe_id) if recipe_id else None
            if recipe is None:
                raise HTTPException(status_code=404, detail="Recipe not found")
            names: list[str] = []
            for ingredient in recipe.ingredients:
                name = " ".join(str(ingredient.name or "").split())
                if name and name not in names:
                    names.append(name)
            kept = [name for name in names if skip_key(name) in picked]
            if not kept:
                return _render_picker(
                    request,
                    recipe,
                    scale_text=scale_text,
                    units=units,
                    selected_keys=set(),
                    error="Nothing was added: check at least one ingredient.",
                    status_code=400,
                )
            skip = clean_skip([name for name in names if skip_key(name) not in picked])
            entry: dict[str, Any] = {"id": recipe.recipe_id, "scale": scale_text}
            if skip:
                entry["skip"] = skip
            entries = _load_entries(store)
            for index, existing in enumerate(entries):
                if existing["id"] == recipe.recipe_id:
                    entries[index] = entry
                    break
            else:
                entries.append(entry)
            _save_entries(store, entries)
        return RedirectResponse(url="/shopping", status_code=303)

    @app.post("/shopping/remove", response_model=None)
    async def remove_from_shopping(request: Request) -> Any:
        form = await request.form()
        recipe_ids, _scale_text = _ids_and_scale(form)
        with open_store(db_path) as store:
            entries = [
                entry
                for entry in _load_entries(store)
                if entry["id"] not in recipe_ids
            ]
            _save_entries(store, entries)
        return RedirectResponse(url="/shopping", status_code=303)

    @app.post("/shopping/clear", response_model=None)
    async def clear_shopping(request: Request) -> Any:
        with open_store(db_path) as store:
            _save_entries(store, [])
            store.set_setting("shopping_extras", "[]")
            clear_checked(store)
        return RedirectResponse(url="/shopping", status_code=303)

    @app.post("/shopping/check", response_model=None)
    async def check_shopping_item(request: Request) -> Any:
        form = await request.form()
        name = (_form_values(form, "name") or [""])[0]
        checked = any(
            value.casefold() in {"1", "true", "on", "yes"}
            for value in _form_values(form, "checked")
        )
        if name:
            with open_store(db_path) as store:
                set_checked(store, name, checked)
        return RedirectResponse(url="/shopping", status_code=303)

    @app.post("/shopping/extra/add", response_model=None)
    async def add_shopping_extra(request: Request) -> Any:
        form = await request.form()
        name = (_form_values(form, "name") or [""])[0]
        note = (_form_values(form, "note") or [""])[0]
        with open_store(db_path) as store:
            add_extra(store, name, note)
        return RedirectResponse(url="/shopping", status_code=303)

    @app.post("/shopping/extra/remove", response_model=None)
    async def remove_shopping_extra(request: Request) -> Any:
        form = await request.form()
        name = (_form_values(form, "name") or [""])[0]
        with open_store(db_path) as store:
            remove_extra(store, name)
        return RedirectResponse(url="/shopping", status_code=303)

    @app.post("/shopping/checked/clear", response_model=None)
    async def clear_checked_items(request: Request) -> Any:
        with open_store(db_path) as store:
            clear_checked(store)
        return RedirectResponse(url="/shopping", status_code=303)

    @app.post("/shopping/aisle", response_model=None)
    async def set_shopping_aisle(request: Request) -> Any:
        form = await request.form()
        name = (_form_values(form, "name") or [""])[0]
        aisle = (_form_values(form, "aisle") or [""])[0]
        with open_store(db_path) as store:
            try:
                set_aisle(store, name, aisle)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400, detail="Unknown aisle"
                ) from exc
        return RedirectResponse(url="/shopping", status_code=303)

    @app.get("/shopping/version")
    def shopping_version_endpoint() -> dict[str, str]:
        with open_store(db_path) as store:
            return {"version": _shopping_version(store)}

    @app.post("/shopping/paid", response_model=None)
    async def record_shopping_paid(request: Request) -> Any:
        form = await request.form()
        item = (_form_values(form, "item", "name") or [""])[0]
        store_name = (_form_values(form, "store") or [""])[0]
        price = (_form_values(form, "price") or [""])[0]
        quantity = (_form_values(form, "quantity", "qty") or ["1"])[0]
        size_amount = (_form_values(form, "size_amount", "size") or [""])[0]
        size_unit = (_form_values(form, "size_unit", "unit") or [""])[0]
        bought_on = (_form_values(form, "bought_on", "date") or [date.today().isoformat()])[0]

        try:
            with open_store(db_path) as store:
                add_purchase(
                    store._conn,
                    item=item,
                    price=price,
                    bought_on=bought_on,
                    store=store_name,
                    quantity=quantity,
                    size_amount=size_amount or None,
                    size_unit=size_unit,
                )
                if store_name:
                    store.set_setting("last_purchase_store", store_name)
        except ValueError:
            return RedirectResponse(url="/shopping?price_error=paid", status_code=303)
        return RedirectResponse(url="/shopping?price_notice=paid", status_code=303)

    @app.post("/shopping/check-prices", response_model=None)
    async def check_fred_meyer_prices(request: Request) -> Any:
        with open_store(db_path) as store:
            if not kroger.is_configured(store):
                return RedirectResponse(url="/shopping", status_code=303)

            merge_entries: list[tuple[Any, Fraction]] = []
            for entry in _load_entries(store):
                recipe = _get_recipe(store, entry["id"])
                if recipe is None:
                    continue
                scale_text = _normalized_scale_text(entry["scale"])
                kept = without_skipped(recipe, entry.get("skip") or [])
                merge_entries.append((kept, _parse_scale(scale_text)))

            item_names = [line.name for line in merge_ingredients(merge_entries)]
            item_names.extend(extra["name"] for extra in list_extras(store))

            transport = getattr(app.state, "kroger_transport", None)
            summary = kroger.fetch_shopping_prices(
                store, item_names, transport=transport
            )

        if summary.error:
            return RedirectResponse(url="/shopping?price_error=api", status_code=303)
        if summary.rate_limited:
            return RedirectResponse(url="/shopping?price_notice=rate_limited", status_code=303)
        if summary.skipped_limit > 0:
            return RedirectResponse(url="/shopping?price_notice=capped", status_code=303)
        if summary.fetched == 0 and summary.cached > 0:
            return RedirectResponse(url="/shopping?price_notice=cached", status_code=303)
        return RedirectResponse(url="/shopping?price_notice=checked", status_code=303)

    @app.post("/shopping/price-match", response_model=None)
    async def pick_fred_meyer_match(request: Request) -> Any:
        form = await request.form()
        raw_key = (_form_values(form, "item_key") or [""])[0]
        if not raw_key:
            raw_key = purchase_item_key((_form_values(form, "item", "name") or [""])[0])
        product_id = (_form_values(form, "product_id") or [""])[0]
        if raw_key and product_id:
            with open_store(db_path) as store:
                loc_id, _ = kroger.get_location(store)
                matches = kroger.get_cached_matches(store._conn, raw_key, loc_id) or []
                picked = next((m for m in matches if m.product_id == product_id), None)
                kroger.save_chosen_product(
                    store._conn,
                    raw_key,
                    product_id,
                    description=picked.description if picked else "",
                    size=picked.size if picked else "",
                )
        return RedirectResponse(url="/shopping", status_code=303)
