"""Routes for viewing and restoring recipe history."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from recipeinator.history import (
    deleted_recipes,
    diff_lines,
    list_history,
)
from recipeinator.history import restore as restore_entry
from recipeinator.store import open_store


def _problem_texts(problems: Any) -> list[str]:
    texts: list[str] = []
    for problem in problems or []:
        code = getattr(problem, "code", "")
        message = getattr(problem, "message", str(problem))
        texts.append(f"{code}: {message}" if code else str(message))
    return texts


def _entry_view(
    entry: Any, diff: list[tuple[str, str]] | None = None
) -> dict[str, Any]:
    return {
        "entry": entry,
        "id": entry.id,
        "recipe_id": entry.recipe_id,
        "markdown": entry.markdown,
        "reason": entry.reason,
        "saved_at": entry.saved_at,
        "title": entry.title,
        "diff": diff or [],
    }


def _history_context(
    app: Any, store: Any, recipe_id: str, *, problems: Any = None
) -> dict[str, Any]:
    entries = list_history(store, recipe_id)
    try:
        current = store.get_markdown(recipe_id)
    except KeyError:
        current = None
    if current is None and not entries:
        raise HTTPException(status_code=404, detail="Recipe not found")

    title = ""
    if current is not None:
        try:
            recipe = store.get(recipe_id)
            title = recipe.title if recipe is not None else ""
        except Exception:
            title = ""
    if not title and entries:
        title = entries[0].title

    views = [
        _entry_view(entry, diff_lines(entry.markdown, current or ""))
        for entry in entries
    ]
    texts = _problem_texts(problems)
    return {
        "recipe_id": recipe_id,
        "recipe_title": title,
        "title": title,
        "recipe": {"recipe_id": recipe_id, "title": title},
        "entries": views,
        "versions": views,
        "history_entries": views,
        "current_markdown": current or "",
        "problems": texts,
        "error": texts[0] if texts else "",
        "csrf_token": getattr(app.state, "csrf_token", ""),
        "deleted_mode": False,
        "deleted": [],
        "deleted_entries": [],
    }


def register_history_routes(
    app: Any, templates: Any, *, db_path: Path | str
) -> None:
    """Register the recipe history pages."""

    @app.get("/recipes/{recipe_id}/history", response_class=HTMLResponse)
    def recipe_history_page(request: Request, recipe_id: str) -> HTMLResponse:
        with open_store(db_path) as store:
            context = _history_context(app, store, recipe_id)
        return templates.TemplateResponse(request, "history.html", context)

    @app.post("/recipes/{recipe_id}/history/restore")
    async def restore_history_version(request: Request, recipe_id: str) -> Any:
        form = await request.form()
        raw_entry = form.get("entry") or form.get("entry_id") or form.get("id") or ""
        try:
            entry_id = int(str(raw_entry).strip())
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=404, detail="History entry not found"
            ) from None

        with open_store(db_path) as store:
            entry = next(
                (
                    item
                    for item in list_history(store, recipe_id)
                    if item.id == entry_id
                ),
                None,
            )
            if entry is None:
                raise HTTPException(
                    status_code=404, detail="History entry not found"
                )
            problems = restore_entry(store, entry_id)
            if problems:
                context = _history_context(
                    app, store, recipe_id, problems=problems
                )
                return templates.TemplateResponse(
                    request, "history.html", context, status_code=200
                )
        return RedirectResponse(url=f"/recipes/{recipe_id}", status_code=303)

    @app.get("/history/deleted", response_class=HTMLResponse)
    def deleted_recipes_page(request: Request) -> HTMLResponse:
        with open_store(db_path) as store:
            views = [_entry_view(entry) for entry in deleted_recipes(store)]
        context = {
            "recipe_id": "",
            "recipe_title": "",
            "title": "",
            "recipe": {"recipe_id": "", "title": ""},
            "entries": views,
            "versions": views,
            "history_entries": views,
            "deleted": views,
            "deleted_entries": views,
            "current_markdown": "",
            "problems": [],
            "error": "",
            "csrf_token": getattr(app.state, "csrf_token", ""),
            "deleted_mode": True,
        }
        return templates.TemplateResponse(request, "history.html", context)
