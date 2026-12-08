"""Routes for dinner invitations and guest replies."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse

from recipeinator import guests as guest_store
from recipeinator import invites as invite_store
from recipeinator.store import open_store


def _csrf_token(app: Any) -> str:
    return str(getattr(app.state, "csrf_token", "") or "")


def _form_text(form: Any, *names: str) -> str:
    for name in names:
        if name in form:
            value = form.get(name)
            return "" if value is None else str(value)
    return ""


def _recipe_title(store: Any, recipe_id: str) -> str:
    recipe = store.get(recipe_id)
    if recipe is None:
        return str(recipe_id)
    if isinstance(recipe, dict):
        return str(recipe.get("title") or recipe_id)
    return str(getattr(recipe, "title", None) or recipe_id)


def _invitation_views(store: Any, request: Request) -> list[dict[str, Any]]:
    base = str(request.base_url)
    views: list[dict[str, Any]] = []
    for invite in invite_store.all_invites(store):
        if base.endswith("/"):
            link = base + "r/" + invite["token"]
        else:
            link = base + "/r/" + invite["token"]
        guest = guest_store.find_guest_by_name(store, invite["guest"])
        dishes: list[dict[str, Any]] = []
        for recipe_id in invite["recipes"]:
            warnings: list[str] = []
            if guest is not None:
                try:
                    results = guest_store.check_recipe(store, recipe_id, [guest.id])
                except (KeyError, ValueError):
                    results = []
                for result in results:
                    warnings.extend(str(item) for item in result.get("warnings", []))
            dishes.append(
                {"id": recipe_id, "title": _recipe_title(store, recipe_id), "warnings": warnings}
            )
        view = dict(invite)
        view["link"] = link
        view["reply_link"] = link
        view["message"] = invite_store.message(store, invite, link)
        view["dishes"] = dishes
        view["dish_titles"] = [dish["title"] for dish in dishes]
        views.append(view)
    return views


def _context(app: Any, store: Any, request: Request, **extra: Any) -> dict[str, Any]:
    saved_guests = guest_store.list_guests(store)
    context: dict[str, Any] = {
        "invites": _invitation_views(store, request),
        "guests": [{"id": guest.id, "name": guest.name} for guest in saved_guests],
        "guest_names": [guest.name for guest in saved_guests],
        "guest_suggestions": [guest.name for guest in saved_guests],
        "csrf_token": _csrf_token(app),
        "error": "",
        "today": date.today().isoformat(),
        "form_day": "",
        "form_guest": "",
        "form_note": "",
    }
    context.update(extra)
    return context


def _reply_context(
    app: Any, store: Any, invite: dict[str, Any], **extra: Any
) -> dict[str, Any]:
    titles = [_recipe_title(store, recipe_id) for recipe_id in invite["recipes"]]
    context: dict[str, Any] = {
        "invite": invite,
        "invitation": invite,
        "token": invite["token"],
        "day": invite["day"],
        "note": invite["note"],
        "coming": invite["coming"],
        "feedback": invite["feedback"],
        "dishes": titles,
        "dish_titles": titles,
        "titles": titles,
        "csrf_token": _csrf_token(app),
        "error": "",
        "thanked": False,
    }
    context.update(extra)
    return context


def _render_invites(
    request: Request, templates: Any, context: dict[str, Any], status_code: int = 200
) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "invites.html", context, status_code=status_code
    )


def _render_reply(
    request: Request, templates: Any, context: dict[str, Any], status_code: int = 200
) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "invite_reply.html", context, status_code=status_code
    )


def register_invite_routes(app: Any, templates: Any, *, db_path: Path | str) -> None:
    """Register invitation pages and guest reply pages."""

    @app.get("/invites", response_class=HTMLResponse)
    def invites_page(request: Request) -> HTMLResponse:
        with open_store(db_path) as store:
            context = _context(app, store, request)
        return _render_invites(request, templates, context)

    @app.post("/invites")
    async def create_invite_page(request: Request) -> Any:
        form = await request.form()
        raw_day = _form_text(form, "day", "date").strip()
        raw_guest = _form_text(form, "guest", "guest_name", "name")
        note = _form_text(form, "note")
        with open_store(db_path) as store:
            try:
                day = date.fromisoformat(raw_day)
            except ValueError:
                context = _context(
                    app,
                    store,
                    request,
                    error="Date must look like 2026-12-31.",
                    form_day=raw_day,
                    form_guest=raw_guest,
                    form_note=note,
                )
                return _render_invites(request, templates, context, status_code=400)
            try:
                invite_store.create(store, day, raw_guest, note=note)
            except ValueError as exc:
                context = _context(
                    app,
                    store,
                    request,
                    error=str(exc),
                    form_day=raw_day,
                    form_guest=raw_guest,
                    form_note=note,
                )
                return _render_invites(request, templates, context, status_code=400)
        return RedirectResponse(url="/invites", status_code=303)

    @app.post("/invites/remove")
    async def remove_invite_page(request: Request) -> Any:
        form = await request.form()
        invite_id = _form_text(form, "id", "invite_id")
        with open_store(db_path) as store:
            invite_store.remove(store, invite_id)
        return RedirectResponse(url="/invites", status_code=303)

    @app.get("/r/{token}", response_class=HTMLResponse)
    def reply_page(request: Request, token: str) -> Any:
        with open_store(db_path) as store:
            invite = invite_store.by_token(store, token)
            if invite is None:
                return HTMLResponse("Invitation not found.", status_code=404)
            context = _reply_context(app, store, invite)
        return _render_reply(request, templates, context)

    @app.post("/r/{token}", response_class=HTMLResponse)
    async def reply_submit(request: Request, token: str) -> Any:
        form = await request.form()
        coming = _form_text(form, "coming")
        feedback = _form_text(form, "feedback")
        with open_store(db_path) as store:
            invite = invite_store.by_token(store, token)
            if invite is None:
                return HTMLResponse("Invitation not found.", status_code=404)
            try:
                invite_store.reply(store, token, coming, feedback)
            except ValueError as exc:
                refreshed = invite_store.by_token(store, token) or invite
                context = _reply_context(app, store, refreshed, error=str(exc))
                return _render_reply(request, templates, context, status_code=400)
            refreshed = invite_store.by_token(store, token) or invite
            context = _reply_context(app, store, refreshed, thanked=True)
        return _render_reply(request, templates, context)
