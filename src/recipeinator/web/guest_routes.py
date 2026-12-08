"""Routes for guests, allergy checks and invitation messages."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse

from recipeinator import guests as guest_store
from recipeinator.store import open_store


def _csrf_token(app: Any) -> str:
    return str(getattr(app.state, "csrf_token", "") or "")


def _guest_view(guest: Any) -> dict[str, Any]:
    return {
        "id": guest.id,
        "name": guest.name,
        "allergies": guest.allergies_text,
        "dislikes": guest.dislikes_text,
        "note": guest.note,
        "allergies_list": list(guest.allergies),
        "dislikes_list": list(guest.dislikes),
    }


def _context(app: Any, store: Any, **extra: Any) -> dict[str, Any]:
    context: dict[str, Any] = {
        "guests": [_guest_view(guest) for guest in guest_store.list_guests(store)],
        "csrf_token": _csrf_token(app),
        "error": "",
        "message": "",
        "confirm_delete_id": None,
        "confirm_delete_guest": None,
        "confirm_update_id": None,
        "pending_update": None,
        "check_mode": False,
        "check_results": None,
        "recipe_title": "",
        "recipe": None,
        "invitation": "",
    }
    context.update(extra)
    return context


def _render(
    request: Request,
    templates: Any,
    context: dict[str, Any],
    status_code: int = 200,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "guests.html", context, status_code=status_code
    )


def _form_has(form: Any, *names: str) -> bool:
    for name in names:
        if name in form:
            return True
    return False


def _form_text(form: Any, *names: str) -> str:
    for name in names:
        if name in form:
            value = form.get(name)
            return "" if value is None else str(value)
    return ""


def _multi_text(form: Any, *names: str) -> str:
    parts: list[str] = []
    for name in names:
        for value in form.getlist(name):
            parts.append(str(value))
    return "\n".join(parts)


def _parse_int(value: object) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def register_guest_routes(app: Any, templates: Any, *, db_path: Path | str) -> None:
    """Register guest and guest-check pages."""

    def guests_exist() -> bool:
        with open_store(db_path) as store:
            return len(guest_store.list_guests(store)) > 0

    templates_env = getattr(templates, "env", None)
    if templates_env is not None:
        templates_env.globals["guests_exist"] = guests_exist
        templates_env.globals["guest_count"] = guests_exist

    @app.get("/guests", response_class=HTMLResponse)
    def guests_page(request: Request) -> HTMLResponse:
        with open_store(db_path) as store:
            context = _context(app, store)
        return _render(request, templates, context)

    @app.post("/guests/add")
    async def add_guest_page(request: Request) -> Any:
        form = await request.form()
        name = _form_text(form, "name", "guest_name")
        allergies = _multi_text(form, "allergies", "allergy")
        dislikes = _multi_text(form, "dislikes", "dislike")
        note = _form_text(form, "note", "notes")
        with open_store(db_path) as store:
            try:
                guest_store.add_guest(store, name, allergies, dislikes, note)
            except ValueError as exc:
                context = _context(app, store, error=str(exc))
                return _render(request, templates, context)
        return RedirectResponse(url="/guests", status_code=303)

    @app.post("/guests/update")
    async def update_guest_page(request: Request) -> Any:
        form = await request.form()
        guest_id = _parse_int(_form_text(form, "id", "guest_id", "guest"))
        with open_store(db_path) as store:
            existing = guest_store.get_guest(store, guest_id) if guest_id is not None else None
            if existing is None:
                context = _context(app, store, error="Guest not found.")
                return _render(request, templates, context, status_code=404)

            submitted_name = (
                _form_text(form, "name", "guest_name")
                if _form_has(form, "name", "guest_name")
                else existing.name
            )
            submitted_allergies = (
                _multi_text(form, "allergies", "allergy")
                if _form_has(form, "allergies", "allergy")
                else existing.allergies_text
            )
            submitted_dislikes = (
                _multi_text(form, "dislikes", "dislike")
                if _form_has(form, "dislikes", "dislike")
                else existing.dislikes_text
            )
            submitted_note = (
                _form_text(form, "note", "notes")
                if _form_has(form, "note", "notes")
                else existing.note
            )

            new_allergy_keys = {
                item.casefold() for item in guest_store.parse_lines(submitted_allergies)
            }
            removing_allergy = False
            for old_allergy in existing.allergies:
                if old_allergy.casefold() not in new_allergy_keys:
                    removing_allergy = True
                    break

            confirmed = _form_text(form, "confirm").strip() == "1"
            if removing_allergy and not confirmed:
                pending = {
                    "id": existing.id,
                    "name": submitted_name,
                    "allergies": submitted_allergies,
                    "dislikes": submitted_dislikes,
                    "note": submitted_note,
                }
                context = _context(
                    app,
                    store,
                    message="Confirm removing an allergy from this guest.",
                    confirm_update_id=existing.id,
                    pending_update=pending,
                )
                return _render(request, templates, context)

            try:
                guest_store.update_guest(
                    store,
                    existing.id,
                    submitted_name,
                    submitted_allergies,
                    submitted_dislikes,
                    submitted_note,
                )
            except ValueError as exc:
                context = _context(app, store, error=str(exc))
                return _render(request, templates, context)
        return RedirectResponse(url="/guests", status_code=303)

    @app.post("/guests/delete")
    async def delete_guest_page(request: Request) -> Any:
        form = await request.form()
        guest_id = _parse_int(_form_text(form, "id", "guest_id", "guest"))
        with open_store(db_path) as store:
            existing = guest_store.get_guest(store, guest_id) if guest_id is not None else None
            if existing is None:
                context = _context(app, store, error="Guest not found.")
                return _render(request, templates, context, status_code=404)
            confirmed = _form_text(form, "confirm").strip() == "1"
            if not confirmed:
                context = _context(
                    app,
                    store,
                    message="Confirm deleting this guest.",
                    confirm_delete_id=existing.id,
                    confirm_delete_guest=_guest_view(existing),
                )
                return _render(request, templates, context)
            guest_store.delete_guest(store, existing.id)
        return RedirectResponse(url="/guests", status_code=303)

    @app.get("/guests/check", response_class=HTMLResponse)
    def check_guests_page(request: Request) -> HTMLResponse:
        params = request.query_params
        recipe_id = ""
        for param_name in ("recipe", "recipe_id", "id"):
            if param_name in params:
                recipe_id = str(params.get(param_name) or "").strip()
            if recipe_id:
                break

        raw_guest_values: list[str] = []
        for param_name in ("guest", "guest_id", "guest_ids", "guests"):
            raw_guest_values.extend(params.getlist(param_name))

        parsed_guest_ids: list[int] = []
        seen_guest_ids: set[int] = set()
        for raw_value in raw_guest_values:
            for part in str(raw_value).split(","):
                parsed_id = _parse_int(part)
                if parsed_id is not None and parsed_id not in seen_guest_ids:
                    seen_guest_ids.add(parsed_id)
                    parsed_guest_ids.append(parsed_id)

        with open_store(db_path) as store:
            recipe = store.get(recipe_id) if recipe_id else None
            if recipe is None:
                context = _context(
                    app,
                    store,
                    error="Choose a saved recipe to check.",
                    check_mode=True,
                    check_results=[],
                )
                return _render(request, templates, context, status_code=404)

            selected_ids: list[int] | None = parsed_guest_ids if raw_guest_values else None
            checked = guest_store.check_recipe(store, recipe_id, selected_ids)
            check_results: list[dict[str, Any]] = []
            for result in checked:
                view = dict(result)
                view["check_the_label"] = [
                    "Check the label: " + item for item in result["unsure"]
                ]
                check_results.append(view)

            invitation = (
                "Hi! We are having "
                + recipe.title
                + ". Please reply with anything you cannot eat."
            )
            context = _context(
                app,
                store,
                check_mode=True,
                check_results=check_results,
                recipe_title=recipe.title,
                recipe={"recipe_id": recipe_id, "title": recipe.title},
                invitation=invitation,
            )
        return _render(request, templates, context)
