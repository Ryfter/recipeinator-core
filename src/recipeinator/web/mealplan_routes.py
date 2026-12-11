"""Routes for the weekly meal-plan page."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from recipeinator.titlesort import title_key
from recipeinator.mealplan import (
    MealPlan,
    add_entry,
    dump_plan,
    parse_plan,
    recipe_ids_for_week,
    remove_entry,
    week_days,
    week_start,
)
from recipeinator.planadvice import advise
from recipeinator.store import open_store
from recipeinator.web.shopping_routes import (
    _load_entries as _shopping_load_entries,
    _save_entries as _shopping_save_entries,
)

_SETTING_KEY = "meal_plan"
_LUNCH_SETTING_KEY = "meal_plan_lunch"
_HOUSEHOLD_SETTING_KEY = "household_size"

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII)


def _parse_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or _ISO_DATE_RE.fullmatch(text) is None:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _form_value(form: Any, name: str) -> str:
    try:
        value = form.get(name, "")
    except Exception:
        return ""
    if value is None:
        return ""
    return str(value).strip()


def _recipe_id_from_form(form: Any) -> str:
    return _form_value(form, "recipe_id") or _form_value(form, "id")


def _get_recipe(store: Any, recipe_id: str) -> Any:
    try:
        return store.get(recipe_id)
    except Exception:
        return None


def _get_setting(store: Any, key: str) -> str:
    getter = getattr(store, "get_setting", None)
    if getter is None:
        return ""
    try:
        value = getter(key)
    except TypeError:
        try:
            value = getter(key, "")
        except Exception:
            return ""
    except Exception:
        return ""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, dict)):
        try:
            return json.dumps(value)
        except Exception:
            return ""
    return str(value)


def _load_plan(store: Any) -> MealPlan:
    return parse_plan(_get_setting(store, _SETTING_KEY))


def _load_lunch_days(store: Any) -> set[date]:
    raw = _get_setting(store, _LUNCH_SETTING_KEY)
    if not raw.strip():
        return set()
    try:
        data = json.loads(raw)
    except Exception:
        return set()
    if not isinstance(data, list):
        return set()
    result: set[date] = set()
    for item in data:
        parsed = _parse_date(item if isinstance(item, str) else "")
        if parsed is not None:
            result.add(parsed)
    return result


def _dump_lunch_days(days: Any) -> str:
    cleaned: set[date] = set()
    if days is None:
        return ""
    try:
        iterator = iter(days)
    except Exception:
        return ""
    for item in iterator:
        parsed = None
        if isinstance(item, str):
            parsed = _parse_date(item)
        elif hasattr(item, "isoformat"):
            try:
                parsed = _parse_date(item.isoformat())
            except Exception:
                parsed = None
        if parsed is not None:
            cleaned.add(parsed)
    if not cleaned:
        return ""
    return json.dumps([day.isoformat() for day in sorted(cleaned)])


def _load_household_size(store: Any) -> int:
    raw = _get_setting(store, _HOUSEHOLD_SETTING_KEY).strip()
    try:
        value = int(raw)
    except Exception:
        return 4
    if 1 <= value <= 20:
        return value
    return 4


def _needed_from_form(form: Any) -> bool:
    values: list[str] = []
    getlist = getattr(form, "getlist", None)
    if callable(getlist):
        try:
            values = [str(value).strip().casefold() for value in getlist("needed")]
        except Exception:
            values = []
    if not values:
        values = [_form_value(form, "needed").strip().casefold()]
    return any(value in {"1", "true", "on", "yes"} for value in values)


# One reader/writer for the saved shopping list, so per-recipe skip lists
# survive "Shop this week" (see shopping_routes._load_entries).
_load_shopping_entries = _shopping_load_entries
_save_shopping_entries = _shopping_save_entries


def _load_recipes(store: Any) -> list[Any]:
    recipes: list[Any] = []
    try:
        rows = store.list_recipes()
    except Exception:
        return recipes
    for row in rows or []:
        if isinstance(row, dict):
            raw_id = row.get("recipe_id", row.get("id"))
            if raw_id is None:
                continue
            recipe = _get_recipe(store, str(raw_id))
            if recipe is not None:
                recipes.append(recipe)
            continue

        recipe_id = getattr(row, "recipe_id", None)
        if recipe_id is None:
            recipe_id = getattr(row, "id", None)
            if recipe_id is None:
                continue
            if hasattr(row, "title"):
                recipes.append(row)
                continue

        recipe = _get_recipe(store, str(recipe_id))
        if recipe is None and hasattr(row, "title"):
            recipe = row
        if recipe is not None:
            recipes.append(recipe)
    return recipes


def _day_heading(day: date) -> str:
    return f"{day:%a %b} {day.day}"


def _plan_day_choices(days: int = 7) -> list[dict[str, str]]:
    """Return today and the following days as {iso, label} for a day picker."""
    today = date.today()
    choices: list[dict[str, str]] = []
    for offset in range(days):
        day = today + timedelta(days=offset)
        label = _day_heading(day)
        if offset == 0:
            label = f"Today ({label})"
        elif offset == 1:
            label = f"Tomorrow ({label})"
        choices.append({"iso": day.isoformat(), "label": label})
    return choices


def _requested_week_monday(form: Any) -> date:
    for name in ("start", "date", "day"):
        parsed = _parse_date(_form_value(form, name))
        if parsed is not None:
            return week_start(parsed)
    return week_start(date.today())


def register_mealplan_routes(
    app: Any, templates: Any, *, db_path: Path | str
) -> None:
    """Register the meal-plan grid and its add/remove/shop actions."""
    env = getattr(templates, "env", None)
    if env is not None:
        env.globals["plan_day_choices"] = _plan_day_choices

    @app.get("/plan", response_class=HTMLResponse)
    def plan_page(request: Request) -> HTMLResponse:
        requested = _parse_date(request.query_params.get("start", ""))
        monday = week_start(requested or date.today())
        days_dates = week_days(monday)

        with open_store(db_path) as store:
            all_recipes = sorted(
                _load_recipes(store),
                key=lambda recipe: title_key(str(getattr(recipe, "title", "") or "")),
            )
            recipes_by_id: dict[str, Any] = {}
            for recipe in all_recipes:
                recipe_id = str(getattr(recipe, "recipe_id", "") or "")
                if recipe_id and recipe_id not in recipes_by_id:
                    recipes_by_id[recipe_id] = recipe
            plan = _load_plan(store)
            lunch_days = _load_lunch_days(store)
            household_size = _load_household_size(store)
            try:
                advice_list = advise(
                    plan,
                    lunch_days,
                    recipes_by_id,
                    household=household_size,
                    start=monday,
                )
            except Exception:
                advice_list = []

        days: list[dict[str, Any]] = []
        week_has_recipes = False
        for day_date in days_dates:
            entries: list[dict[str, Any]] = []
            for recipe_id in plan.get(day_date.isoformat(), []):
                recipe = recipes_by_id.get(recipe_id)
                if recipe is None:
                    continue
                canonical = str(
                    getattr(recipe, "recipe_id", recipe_id) or recipe_id
                )
                entries.append(
                    {
                        "recipe_id": canonical,
                        "id": canonical,
                        "title": str(getattr(recipe, "title", "") or ""),
                        "recipe": recipe,
                    }
                )
            if entries:
                week_has_recipes = True
            heading = _day_heading(day_date)
            days.append(
                {
                    "date": day_date,
                    "iso": day_date.isoformat(),
                    "date_iso": day_date.isoformat(),
                    "heading": heading,
                    "label": heading,
                    "title": heading,
                    "weekday": f"{day_date:%a}",
                    "month_day": f"{day_date:%b} {day_date.day}",
                    "entries": entries,
                    "recipes": entries,
                    "items": entries,
                    "needs_lunch": day_date in lunch_days,
                    "lunch": day_date in lunch_days,
                    "is_lunch_day": day_date in lunch_days,
                }
            )

        previous_start = monday - timedelta(days=7)
        next_start = monday + timedelta(days=7)
        this_start = week_start(date.today())

        _kind_labels = {
            "leftovers": "Leftovers",
            "shared": "Shared ingredient",
            "component": "Component",
        }
        advice_items: list[dict[str, Any]] = []
        for _advice in advice_list:
            _links: list[dict[str, Any]] = []
            for _rid in getattr(_advice, "recipe_ids", ()) or ():
                _recipe = recipes_by_id.get(str(_rid))
                if _recipe is not None:
                    _link_title = str(getattr(_recipe, "title", "") or _rid)
                else:
                    _link_title = str(_rid)
                _links.append(
                    {
                        "recipe_id": str(_rid),
                        "id": str(_rid),
                        "title": _link_title,
                        "url": f"/recipes/{_rid}",
                    }
                )
            advice_items.append(
                {
                    "kind": getattr(_advice, "kind", ""),
                    "kind_label": _kind_labels.get(
                        getattr(_advice, "kind", ""), getattr(_advice, "kind", "")
                    ),
                    "day": getattr(_advice, "day", None),
                    "recipe_ids": getattr(_advice, "recipe_ids", ()),
                    "text": getattr(_advice, "text", ""),
                    "recipe_links": _links,
                    "links": _links,
                    "recipes": _links,
                }
            )

        return templates.TemplateResponse(
            request,
            "plan.html",
            {
                "days": days,
                "week_days_list": days,
                "start": monday,
                "start_iso": monday.isoformat(),
                "week_start": monday,
                "week_start_iso": monday.isoformat(),
                "monday": monday,
                "monday_iso": monday.isoformat(),
                "previous_start": previous_start,
                "previous_start_iso": previous_start.isoformat(),
                "prev_start": previous_start,
                "prev_start_iso": previous_start.isoformat(),
                "next_start": next_start,
                "next_start_iso": next_start.isoformat(),
                "this_start": this_start,
                "this_start_iso": this_start.isoformat(),
                "has_recipes": week_has_recipes,
                "week_has_recipes": week_has_recipes,
                "recipes": all_recipes,
                "all_recipes": all_recipes,
                "plan": plan,
                "lunch_days": sorted(lunch_days),
                "lunch_days_iso": [day.isoformat() for day in sorted(lunch_days)],
                "household_size": household_size,
                "household": household_size,
                "advices": advice_items,
                "advice": advice_items,
                "plan_advice": advice_items,
                "csrf_token": getattr(app.state, "csrf_token", ""),
            },
        )

    @app.get("/recipes/{recipe_id}/plan-pick", response_class=HTMLResponse)
    def plan_pick_page(request: Request, recipe_id: str) -> HTMLResponse:
        with open_store(db_path) as store:
            recipe = _get_recipe(store, recipe_id)
        if recipe is None:
            raise HTTPException(status_code=404, detail="Recipe not found")
        return templates.TemplateResponse(
            request,
            "plan_pick.html",
            {
                "recipe": recipe,
                "csrf_token": getattr(app.state, "csrf_token", ""),
            },
        )

    @app.post("/plan/add", response_model=None)
    async def add_plan_entry(request: Request) -> Any:
        form = await request.form()
        day = _parse_date(
            _form_value(form, "date") or _form_value(form, "day")
        )
        if day is None:
            raise HTTPException(status_code=400, detail="Invalid date")
        recipe_id = _recipe_id_from_form(form)

        with open_store(db_path) as store:
            recipe = _get_recipe(store, recipe_id) if recipe_id else None
            if recipe is None:
                raise HTTPException(
                    status_code=404, detail="Recipe not found"
                )
            canonical = str(getattr(recipe, "recipe_id", "") or recipe_id)
            plan = add_entry(_load_plan(store), day, canonical)
            store.set_setting(_SETTING_KEY, dump_plan(plan))

        target = _parse_date(_form_value(form, "start")) or day
        return RedirectResponse(
            url=f"/plan?start={week_start(target).isoformat()}",
            status_code=303,
        )

    @app.post("/plan/remove", response_model=None)
    async def remove_plan_entry(request: Request) -> Any:
        form = await request.form()
        day = _parse_date(
            _form_value(form, "date") or _form_value(form, "day")
        )
        recipe_id = _recipe_id_from_form(form)

        with open_store(db_path) as store:
            if day is not None and recipe_id:
                plan = remove_entry(_load_plan(store), day, recipe_id)
                store.set_setting(_SETTING_KEY, dump_plan(plan))

        target = _requested_week_monday(form)
        return RedirectResponse(
            url=f"/plan?start={target.isoformat()}",
            status_code=303,
        )

    @app.post("/plan/lunch", response_model=None)
    async def set_lunch_day(request: Request) -> Any:
        form = await request.form()
        day = _parse_date(
            _form_value(form, "date") or _form_value(form, "day")
        )
        if day is None:
            raise HTTPException(status_code=400, detail="Invalid date")
        needed = _needed_from_form(form)

        with open_store(db_path) as store:
            lunch_days = _load_lunch_days(store)
            if needed:
                lunch_days.add(day)
            else:
                lunch_days.discard(day)
            store.set_setting(_LUNCH_SETTING_KEY, _dump_lunch_days(lunch_days))

        target = _requested_week_monday(form)
        return RedirectResponse(
            url=f"/plan?start={target.isoformat()}",
            status_code=303,
        )

    @app.post("/plan/household", response_model=None)
    async def set_household_size(request: Request) -> Any:
        form = await request.form()
        raw = (
            _form_value(form, "size")
            or _form_value(form, "household_size")
            or _form_value(form, "household")
        )
        if re.fullmatch(r"[+-]?\d+", raw) is None:
            raise HTTPException(status_code=400, detail="Invalid household size")
        try:
            size = int(raw)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid household size")
        if not 1 <= size <= 20:
            raise HTTPException(status_code=400, detail="Invalid household size")

        with open_store(db_path) as store:
            store.set_setting(_HOUSEHOLD_SETTING_KEY, str(size))

        target = _requested_week_monday(form)
        return RedirectResponse(
            url=f"/plan?start={target.isoformat()}",
            status_code=303,
        )

    @app.post("/plan/shop", response_model=None)
    async def shop_plan(request: Request) -> Any:
        form = await request.form()
        monday = _requested_week_monday(form)

        with open_store(db_path) as store:
            plan = _load_plan(store)
            entries = _load_shopping_entries(store)
            seen = {entry["id"] for entry in entries}
            for recipe_id in recipe_ids_for_week(plan, monday):
                if recipe_id in seen:
                    continue
                if _get_recipe(store, recipe_id) is None:
                    continue
                entries.append({"id": recipe_id, "scale": "1"})
                seen.add(recipe_id)
            _save_shopping_entries(store, entries)

        return RedirectResponse(url="/shopping", status_code=303)
