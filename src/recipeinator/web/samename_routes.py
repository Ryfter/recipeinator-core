"""Routes for differentiating same-name recipes with a Version label."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from recipeinator.model import VERSION_MAX_CHARS, Recipe, source_link
from recipeinator.store import open_store
from recipeinator.title_display import (
    display_title,
    normalized_title_key,
    normalized_version_key,
)
from recipeinator.titlesort import title_key


def _recipe_version(recipe: Recipe) -> str:
    return recipe.info.get("Version", "").strip()


def _is_variant(recipe: Recipe) -> bool:
    return bool(recipe.info.get("Variant of", "").strip())


def build_same_name_groups(recipes: list[Recipe]) -> list[list[Recipe]]:
    """Group non-variant recipes by normalized title and blank/equal Version."""
    buckets: dict[tuple[str, str], list[Recipe]] = {}
    for recipe in recipes:
        if _is_variant(recipe):
            continue
        key = (
            normalized_title_key(recipe.title),
            normalized_version_key(recipe.info.get("Version", "")),
        )
        buckets.setdefault(key, []).append(recipe)

    groups = [
        sorted(members, key=lambda recipe: (title_key(recipe.title), recipe.recipe_id))
        for members in buckets.values()
        if len(members) >= 2
    ]
    groups.sort(
        key=lambda group: (
            normalized_title_key(group[0].title),
            title_key(group[0].title),
            group[0].recipe_id,
        )
    )
    return groups


def has_same_name_groups(rows: Any) -> bool:
    """Return True when list rows contain at least one same-name group."""
    counts: dict[tuple[str, str], int] = {}
    for row in rows:
        if str(getattr(row, "variant_of", "") or "").strip():
            continue
        key = (
            normalized_title_key(getattr(row, "title", "")),
            normalized_version_key(getattr(row, "version", "")),
        )
        counts[key] = counts.get(key, 0) + 1
        if counts[key] >= 2:
            return True
    return False


def suggested_version(recipe: Recipe) -> str:
    """Suggest a Version from Shared by, else the source name, else version 2."""
    shared_by = recipe.info.get("Shared by", "").strip()
    if shared_by:
        candidate = shared_by
    else:
        source_text, _source_href = source_link(recipe.info.get("Source"))
        candidate = source_text.strip()
    if not candidate:
        candidate = "version 2"
    candidate = " ".join(candidate.split())
    return candidate[:VERSION_MAX_CHARS].strip()


def _entry(recipe: Recipe) -> dict[str, Any]:
    version = _recipe_version(recipe)
    source_text, source_href = source_link(recipe.info.get("Source"))
    ingredients: list[str] = []
    for ingredient in recipe.ingredients[:5]:
        parts = [
            part.strip()
            for part in (
                ingredient.amount or "",
                ingredient.unit or "",
                ingredient.name or "",
                ingredient.preparation or "",
            )
            if part and part.strip()
        ]
        if parts:
            ingredients.append(" ".join(parts))
    return {
        "recipe_id": recipe.recipe_id,
        "title": recipe.title,
        "display_title": display_title(recipe.title, version),
        "version": version,
        "suggested_version": version or suggested_version(recipe),
        "shared_by": recipe.info.get("Shared by", "").strip(),
        "source": source_text,
        "source_href": source_href,
        "category": recipe.info.get("Category", "").strip(),
        "ingredients": ingredients,
    }


def _groups_payload(store: Any) -> list[dict[str, Any]]:
    recipes: list[Recipe] = []
    for row in store.list_recipes():
        recipe = store.get(row.recipe_id)
        if recipe is not None:
            recipes.append(recipe)

    groups: list[dict[str, Any]] = []
    for group in build_same_name_groups(recipes):
        groups.append(
            {
                "title": group[0].title,
                "recipes": [_entry(recipe) for recipe in group],
            }
        )
    return groups


def register_samename_routes(
    app: Any, *, templates: Any, db_path: Path | str
) -> None:
    """Register the /same-name page and its per-recipe Version save routes."""

    def _page(
        request: Request,
        *,
        error: str | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        with open_store(db_path) as store:
            groups = _groups_payload(store)
        return templates.TemplateResponse(
            request,
            "samename.html",
            {
                "groups": groups,
                "form_error": error,
                "error": error,
                "csrf_token": app.state.csrf_token,
            },
            status_code=status_code,
        )

    @app.get("/same-name", response_class=HTMLResponse)
    def same_name_page(request: Request) -> HTMLResponse:
        return _page(request)

    async def _save_version(request: Request, recipe_id_override: str) -> Any:
        form = await request.form()
        raw_version = form.get("version", "")
        version = raw_version.strip() if isinstance(raw_version, str) else ""
        raw_recipe_id = form.get("recipe_id", "")
        form_recipe_id = raw_recipe_id.strip() if isinstance(raw_recipe_id, str) else ""
        target_id = recipe_id_override.strip() or form_recipe_id

        if not target_id:
            raise HTTPException(status_code=404, detail="Recipe not found")
        if len(version) > VERSION_MAX_CHARS:
            return _page(
                request,
                error=f"Version must be at most {VERSION_MAX_CHARS} characters.",
                status_code=400,
            )

        error: str | None = None
        try:
            with open_store(db_path) as store:
                store.set_version(target_id, version)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Recipe not found") from exc
        except ValueError as exc:
            error = str(exc)

        if error is not None:
            return _page(request, error=error, status_code=400)
        return RedirectResponse(url="/same-name", status_code=303)

    @app.post("/same-name/{recipe_id}/version", response_model=None)
    async def save_same_name_version(
        request: Request, recipe_id: str
    ) -> Any:
        return await _save_version(request, recipe_id)

    @app.post("/same-name/version", response_model=None)
    async def save_same_name_version_from_form(request: Request) -> Any:
        return await _save_version(request, "")
