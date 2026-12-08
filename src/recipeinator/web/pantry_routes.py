"""Routes for the Pantry page: what can I make from what is on hand?"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from urllib.parse import urlencode

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse

from recipeinator import useby
from recipeinator.pantry import (
    PantryMatch,
    clean_list,
    effective_staples,
    parse_have,
    rank_recipes,
)
from recipeinator.store import open_store


def _load_recipes(db_path: Path | str) -> list[Any]:
    recipes: list[Any] = []
    with open_store(db_path) as store:
        for row in store.list_recipes():
            recipe_id = getattr(row, "recipe_id", None)
            if recipe_id is None:
                continue
            recipe = store.get(recipe_id)
            if recipe is not None:
                recipes.append(recipe)
    return recipes


def _get_setting(store: Any, key: str) -> str | None:
    try:
        value = store.get_setting(key)
    except TypeError:
        try:
            value = store.get_setting(key, None)
        except TypeError:
            value = store.get_setting(key, "")
    except Exception:
        return None
    if value is None:
        return None
    text = str(value)
    return text or None


def _set_setting(store: Any, key: str, value: str) -> None:
    store.set_setting(key, value)


def _saved_settings(db_path: Path | str) -> tuple[str | None, str | None]:
    with open_store(db_path) as store:
        return (
            _get_setting(store, "pantry_staples"),
            _get_setting(store, "pantry_have"),
        )


def _staples_display(saved: str | None) -> list[str]:
    if saved is None:
        return sorted(effective_staples(None))
    if saved.strip() == "-":
        return []
    return clean_list(saved)


def _group_matches(matches: list[PantryMatch]) -> list[dict[str, Any]]:
    ready = [match for match in matches if len(match.missing) == 0]
    almost = [match for match in matches if 1 <= len(match.missing) <= 2]
    more = [match for match in matches if len(match.missing) >= 3]

    groups: list[dict[str, Any]] = []
    for heading, items in (
        ("Ready to cook", ready),
        ("Almost there", almost),
        ("More shopping", more),
    ):
        if items:
            groups.append(
                {
                    "heading": heading,
                    "title": heading,
                    "matches": items,
                    "items": items,
                    "results": items,
                }
            )
    return groups


def register_pantry_routes(
    app: Any, templates: Any, *, db_path: Path | str
) -> None:
    """Register the Pantry page and its POST endpoints."""

    @app.get("/pantry", response_class=HTMLResponse)
    def pantry_page(request: Request) -> HTMLResponse:
        saved_staples, saved_have = _saved_settings(db_path)
        staples = effective_staples(saved_staples)
        staples_display = _staples_display(saved_staples)
        saved_have_list = clean_list(saved_have or "")

        if "have" in request.query_params:
            have_text = request.query_params.get("have", "")
        else:
            have_text = saved_have or ""
        have_list = parse_have(have_text)
        searched = bool(have_list)

        matches: list[PantryMatch] = []
        if searched:
            matches = rank_recipes(
                have_list, _load_recipes(db_path), staples=staples
            )[:50]

        groups = _group_matches(matches)
        with open_store(db_path) as store:
            use_by = useby.entries(store)
        return templates.TemplateResponse(
            request,
            "pantry.html",
            {
                "use_by": use_by,
                "use_first": "\n".join(row["item"] for row in use_by if row["soon"] and row["days_left"] >= 0),
                "use_by_error": request.query_params.get("use_by_error", ""),
                "have_text": have_text,
                "have": have_text,
                "have_list": have_list,
                "parsed_have": have_list,
                "matches": matches,
                "results": matches,
                "groups": groups,
                "searched": searched,
                "csrf_token": getattr(app.state, "csrf_token", ""),
                "saved_staples": saved_staples,
                "staples": staples,
                "effective_staples": staples,
                "staples_list": staples_display,
                "current_staples": staples_display,
                "staples_text": "\n".join(staples_display),
                "saved_have": saved_have,
                "have_saved": bool(saved_have_list),
                "remember_checked": bool(saved_have_list),
                "remember": bool(saved_have_list),
            },
        )

    @app.post("/pantry/find")
    async def pantry_find(request: Request) -> RedirectResponse:
        form = await request.form()
        raw_have = str(form.get("have", "") or "")
        remember_value = form.get("remember")
        remember = (
            remember_value is not None
            and str(remember_value).strip().lower()
            not in {"", "0", "false", "off", "no"}
        )
        cleaned = clean_list(raw_have)
        if remember:
            with open_store(db_path) as store:
                _set_setting(store, "pantry_have", "\n".join(cleaned))
        query = urlencode({"have": "\n".join(cleaned)})
        return RedirectResponse(url=f"/pantry?{query}", status_code=303)

    @app.post("/pantry/staples")
    async def pantry_save_staples(request: Request) -> RedirectResponse:
        form = await request.form()
        raw_staples = str(form.get("staples", "") or "")
        cleaned = clean_list(raw_staples)
        stored = "\n".join(cleaned) if cleaned else "-"
        with open_store(db_path) as store:
            _set_setting(store, "pantry_staples", stored)
        return RedirectResponse(url="/pantry", status_code=303)

    @app.post("/pantry/use-by")
    async def pantry_use_by(request: Request) -> RedirectResponse:
        form = await request.form()
        with open_store(db_path) as store:
            try:
                useby.add(store, str(form.get("item") or ""), str(form.get("day") or ""))
            except ValueError as exc:
                return RedirectResponse(url="/pantry?" + urlencode({"use_by_error": str(exc)}), status_code=303)
        return RedirectResponse(url="/pantry", status_code=303)

    @app.post("/pantry/use-by/remove")
    async def pantry_use_by_remove(request: Request) -> RedirectResponse:
        form = await request.form()
        with open_store(db_path) as store:
            useby.remove(store, str(form.get("item") or ""))
        return RedirectResponse(url="/pantry", status_code=303)

    @app.post("/pantry/staples/reset")
    async def pantry_reset_staples(request: Request) -> RedirectResponse:
        with open_store(db_path) as store:
            _set_setting(store, "pantry_staples", "")
        return RedirectResponse(url="/pantry", status_code=303)
