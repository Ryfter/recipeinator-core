"""Private-flag routes: per-recipe toggle and bulk private / not private."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse

from recipeinator.private_flag import parse_private_value
from recipeinator.store import open_store

_FILTER_KEYS: tuple[str, ...] = (
    "category",
    "shared_by",
    "status",
    "tag",
    "cookbook",
    "ingredient",
    "q",
    "review",
    "flag",
    "rating",
    "private",
)


def _safe_next(form: Any) -> str | None:
    raw = form.get("next", "")
    if not isinstance(raw, str):
        return None
    target = raw.strip()
    if (
        target.startswith("/")
        and not target.startswith("//")
        and "\\" not in target
        and "\r" not in target
        and "\n" not in target
    ):
        return target
    return None


def _bulk_redirect(form: Any) -> str:
    safe_next = _safe_next(form)
    if safe_next:
        return safe_next
    params: dict[str, str] = {}
    for key in _FILTER_KEYS:
        raw = form.get(f"_f_{key}", "")
        if isinstance(raw, str) and raw.strip():
            params[key] = raw.strip()
    raw_sort = form.get("_f_sort", "")
    sort_val = raw_sort.strip() if isinstance(raw_sort, str) else ""
    raw_dir = form.get("_f_dir", "")
    dir_val = raw_dir.strip().lower() if isinstance(raw_dir, str) else ""
    if sort_val and sort_val != "title":
        params["sort"] = sort_val
    if dir_val == "desc":
        params["dir"] = "desc"
    if params:
        return f"/?{urlencode(params)}"
    return "/"


def register_private_routes(app: Any, *, db_path: Path | str) -> None:
    """Register POST /recipes/{id}/private and POST /bulk/private."""

    @app.post("/recipes/{recipe_id}/private", response_model=None)
    async def set_recipe_private(request: Request, recipe_id: str) -> Any:
        form = await request.form()
        desired: bool | None = None
        if "private" in form:
            desired = parse_private_value(form.get("private"))
        if desired is None and "value" in form:
            desired = parse_private_value(form.get("value"))
        if desired is None and "private_form" in form:
            desired = False
        if desired is None:
            return PlainTextResponse(
                "Invalid private value; expected yes or no.", status_code=400
            )

        with open_store(db_path) as st:
            try:
                st.set_private(recipe_id, desired)
            except KeyError as exc:
                raise HTTPException(
                    status_code=404, detail="Recipe not found"
                ) from exc
            except ValueError as exc:
                return PlainTextResponse(str(exc), status_code=400)
        return RedirectResponse(
            url=f"/recipes/{recipe_id}?menu=details", status_code=303
        )

    @app.post("/bulk/private", response_model=None)
    async def bulk_private(request: Request) -> Any:
        form = await request.form()
        ids = [str(v) for v in form.getlist("ids") if isinstance(v, str) and v.strip()]
        desired: bool | None = None
        if "private" in form:
            desired = parse_private_value(form.get("private"))
        if desired is None and "value" in form:
            desired = parse_private_value(form.get("value"))
        if desired is None:
            return PlainTextResponse(
                "Invalid private value; expected yes or no.", status_code=400
            )
        if not ids:
            return PlainTextResponse("no recipes selected", status_code=400)

        try:
            with open_store(db_path) as st:
                st.bulk_apply(
                    ids,
                    field="private",
                    value="Yes" if desired else "No",
                )
        except ValueError as exc:
            return PlainTextResponse(str(exc), status_code=400)
        return RedirectResponse(url=_bulk_redirect(form), status_code=303)
