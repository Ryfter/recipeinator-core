"""Tossed log page and its add/remove forms."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse

from recipeinator import tossed
from recipeinator.store import open_store


def _form_text(form: Any, *names: str) -> str:
    for name in names:
        if name in form:
            value = form[name]
            text = "" if value is None else str(value).strip()
            if text:
                return text
    return ""


def _reorder_value(form: Any) -> bool:
    names = ("reorder", "put_back", "put_it_back", "shopping_list", "restock", "rebuy")
    for name in names:
        if name in form:
            value = str(form.get(name) or "").strip().casefold()
            return value not in {"", "0", "false", "off", "no"}
    return False


def _render(
    request: Request,
    app: Any,
    templates: Any,
    db_path: Path | str,
    *,
    message: str = "",
    item: str = "",
    who: str = "",
    note: str = "",
    reorder: bool = False,
    status_code: int = 200,
) -> Any:
    with open_store(db_path) as store:
        log_entries = tossed.entries(store)
        frequent_items = tossed.frequent(store)
    context = {
        "entries": log_entries,
        "log_entries": log_entries,
        "frequent": frequent_items,
        "often_thrown_out": frequent_items,
        "message": message,
        "error": message,
        "errors": [message] if message else [],
        "item": item,
        "who": who,
        "note": note,
        "reorder": reorder,
        "csrf_token": getattr(app.state, "csrf_token", ""),
    }
    response = templates.TemplateResponse(request, "tossed.html", context)
    response.status_code = status_code
    return response


def register_tossed_routes(app: Any, templates: Any, *, db_path: Path | str) -> None:
    """Register the tossed-out log page and its forms."""

    @app.get("/tossed", response_class=HTMLResponse)
    def tossed_page(request: Request) -> Any:
        return _render(request, app, templates, db_path)

    @app.post("/tossed", response_model=None)
    async def add_tossed(request: Request) -> Any:
        form = await request.form()
        item = _form_text(form, "item")
        who = _form_text(form, "who")
        note = _form_text(form, "note")
        reorder = _reorder_value(form)
        try:
            with open_store(db_path) as store:
                tossed.add(store, item, who=who, reorder=reorder, note=note, today=date.today())
        except ValueError:
            return _render(
                request,
                app,
                templates,
                db_path,
                message="An item is required.",
                item=item,
                who=who,
                note=note,
                reorder=reorder,
                status_code=400,
            )
        return RedirectResponse(url="/tossed", status_code=303)

    @app.post("/tossed/remove", response_model=None)
    async def remove_tossed(request: Request) -> Any:
        form = await request.form()
        entry_id = _form_text(form, "id", "entry_id")
        with open_store(db_path) as store:
            tossed.remove(store, entry_id)
        return RedirectResponse(url="/tossed", status_code=303)
