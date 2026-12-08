"""Shopping list page and storage for the recipes chosen for a shop."""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from recipeinator.scale import parse_factor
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
from recipeinator.shopping import merge_ingredients
from recipeinator.store import open_store

_SETTING_KEY = "shopping_list"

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


def _load_entries(store: Any) -> list[dict[str, str]]:
    raw = _get_setting(store)
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []

    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in data:
        if isinstance(item, dict):
            raw_id = item.get("id", item.get("recipe_id", ""))
            raw_scale = item.get("scale", "1")
        elif isinstance(item, str):
            raw_id = item
            raw_scale = "1"
        else:
            continue
        recipe_id = str(raw_id or "").strip()
        if not recipe_id or recipe_id in seen:
            continue
        seen.add(recipe_id)
        entries.append(
            {
                "id": recipe_id,
                "scale": _normalized_scale_text(raw_scale),
            }
        )
    return entries


def _save_entries(store: Any, entries: list[dict[str, str]]) -> None:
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
                chosen.append(
                    {
                        "recipe_id": recipe.recipe_id,
                        "id": recipe.recipe_id,
                        "title": recipe.title,
                        "scale": scale_text,
                        "recipe": recipe,
                    }
                )
                merge_entries.append((recipe, _parse_scale(scale_text)))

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
                if recipe_id in positions:
                    entries[positions[recipe_id]]["scale"] = scale_text
                else:
                    positions[recipe_id] = len(entries)
                    entries.append({"id": recipe_id, "scale": scale_text})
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
