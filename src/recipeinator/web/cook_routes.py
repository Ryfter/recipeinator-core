"""Cook mode route: one large step at a time with tap-to-start timers."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse

from recipeinator.scale import parse_factor, scale_recipe, servings_number
from recipeinator.store import open_store
from recipeinator.timers import find_timers
from recipeinator.units import convert_ingredient

_VALID_UNITS_PREF: frozenset[str] = frozenset({"original", "metric", "us"})


def _parse_units_pref(raw: object) -> str:
    val = raw.strip().lower() if isinstance(raw, str) else ""
    return val if val in _VALID_UNITS_PREF else "original"


def _valid_units_param(raw: object) -> str | None:
    val = raw.strip().lower() if isinstance(raw, str) else ""
    return val if val in _VALID_UNITS_PREF else None


_parse_units_param = _valid_units_param


def _format_duration(seconds: int) -> str:
    hours, remainder = divmod(int(seconds), 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _resolve_factor(request: Request, recipe: Any) -> Fraction:
    scale_raw = (request.query_params.get("scale", "") or "").strip()
    if scale_raw:
        try:
            return parse_factor(scale_raw)
        except Exception:
            return Fraction(1, 1)

    servings_raw = (request.query_params.get("servings", "") or "").strip()
    if servings_raw:
        try:
            desired = servings_number(servings_raw)
            if desired is None:
                desired = parse_factor(servings_raw)
            original_text = str(recipe.info.get("Servings", "") or "")
            original = (
                servings_number(original_text) if original_text.strip() else None
            )
            if original is not None and original > 0:
                return desired / original
        except Exception:
            return Fraction(1, 1)
    return Fraction(1, 1)


def _steps_data(recipe: Any) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    current_label = ""
    for index, text in enumerate(recipe.instructions):
        if index in recipe.instruction_groups:
            current_label = str(recipe.instruction_groups[index] or "").strip()
        timers = [
            {
                "label": timer.label,
                "seconds": timer.seconds,
                "start": timer.start,
                "end": timer.end,
                "display": _format_duration(timer.seconds),
            }
            for timer in find_timers(text)
        ]
        steps.append(
            {
                "index": index,
                "number": index + 1,
                "text": text,
                "label": current_label,
                "group_label": current_label,
                "timers": timers,
            }
        )
    return steps


def _ingredients_data(recipe: Any, units: str = "") -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    current_label = ""
    for index, ingredient in enumerate(recipe.ingredients):
        if index in recipe.ingredient_groups:
            current_label = str(recipe.ingredient_groups[index] or "").strip()
        display_ing = (
            convert_ingredient(ingredient, units)
            if units in ("metric", "us")
            else ingredient
        )
        parts: list[str] = []
        for part in (
            display_ing.amount or "",
            display_ing.unit or "",
            display_ing.name or "",
            display_ing.preparation or "",
        ):
            cleaned = str(part).strip()
            if cleaned:
                parts.append(cleaned)
        items.append(
            {
                "index": index,
                "text": " ".join(parts),
                "amount": display_ing.amount or "",
                "unit": display_ing.unit or "",
                "name": display_ing.name or "",
                "preparation": display_ing.preparation or "",
                "label": current_label,
                "group_label": current_label,
            }
        )
    return items


def register_cook_routes(
    app: Any, templates: Any, *, db_path: Path | str
) -> None:
    """Register the GET /recipes/{id}/cook page."""

    @app.get("/recipes/{recipe_id}/cook", response_class=HTMLResponse)
    def cook_page(request: Request, recipe_id: str) -> HTMLResponse:
        with open_store(db_path) as store:
            recipe = store.get(recipe_id)
        if recipe is None:
            raise HTTPException(status_code=404, detail="Recipe not found")

        factor = _resolve_factor(request, recipe)
        display_recipe = (
            scale_recipe(recipe, factor).recipe if factor != 1 else recipe
        )

        units_cookie_pref = _parse_units_pref(request.cookies.get("units_pref", ""))
        units_explicit = (
            _valid_units_param(request.query_params.get("units", ""))
            if "units" in request.query_params
            else None
        )
        units_effective_pref = (
            units_explicit if units_explicit is not None else units_cookie_pref
        )
        units_system = (
            units_effective_pref if units_effective_pref in ("metric", "us") else ""
        )

        params: dict[str, str] = {}
        for key in ("scale", "servings"):
            value = request.query_params.get(key, "")
            if value and value.strip():
                params[key] = value
        if units_explicit is not None:
            params["units"] = units_explicit
        back_url = f"/recipes/{recipe.recipe_id}"
        if params:
            back_url = f"{back_url}?{urlencode(params)}"

        return templates.TemplateResponse(
            request,
            "cook.html",
            {
                "recipe": display_recipe,
                "steps": _steps_data(display_recipe),
                "ingredients": _ingredients_data(display_recipe, units_system),
                "back_url": back_url,
                "recipe_id": recipe.recipe_id,
                "csrf_token": getattr(app.state, "csrf_token", ""),
                "units": units_system,
                "units_converted": bool(units_system),
                "units_pref": units_effective_pref,
                "effective_units": units_effective_pref,
                "units_cookie_pref": units_cookie_pref,
                "units_param": units_explicit or "",
                "units_from_param": bool(units_explicit is not None),
                "units_from_saved": bool(units_explicit is None and units_system),
                "units_from_cookie": bool(units_explicit is None and units_system),
            },
        )
