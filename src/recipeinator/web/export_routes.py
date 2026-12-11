"""Export recipes as Cooklang, Markdown, plain text, JSON, or a printable collection ZIP."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import re
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
from starlette.concurrency import run_in_threadpool

from recipeinator import exporters, print_styles, render as render_mod
from recipeinator.otherapps import to_cooklang
from recipeinator.scale import ScaleResult, factor_text, scale_recipe
from recipeinator.store import open_store
from recipeinator.title_display import display_title

_PRINT_META_FIELDS: tuple[str, ...] = (
    "Servings",
    "Prep time",
    "Cook time",
    "Total time",
    "Category",
    "Cuisine",
    "Difficulty",
)


def _safe_filename(value: str, fallback: str = "recipes") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", value or "").strip("-")
    return cleaned or fallback


def _group_sections(
    items: list[Any], groups: dict[int, str]
) -> list[tuple[str | None, list[Any]]]:
    if not items:
        return []
    if not groups:
        return [(None, list(items))]
    sections: list[tuple[str | None, list[Any]]] = []
    current_label: str | None = None
    current_items: list[Any] = []
    for idx, item in enumerate(items):
        if idx in groups:
            if current_items:
                sections.append((current_label, current_items))
            current_label = groups[idx]
            current_items = []
        current_items.append(item)
    if current_items:
        sections.append((current_label, current_items))
    return sections


def _render_embedded_recipe(
    templates: Any,
    recipe: Any,
    style_meta: print_styles.PrintStyle,
    size: str,
) -> str:
    """Render one recipe body in the requested style for inclusion in a collection cookbook."""
    ingredient_sections = _group_sections(
        list(recipe.ingredients), dict(recipe.ingredient_groups)
    )
    instruction_sections = _group_sections(
        list(recipe.instructions), dict(recipe.instruction_groups)
    )
    bom_sections = print_styles.build_bom_sections(ingredient_sections)
    procedure_sections = print_styles.build_procedure_sections(instruction_sections)
    critical_parameters = print_styles.extract_critical_parameters(procedure_sections)
    meta_items = [
        (field, recipe.info[field].strip())
        for field in _PRINT_META_FIELDS
        if recipe.info.get(field, "").strip()
    ]
    engineer_revision = (
        recipe.info.get("Version", "").strip()
        or recipe.info.get("Captured", "").strip()
        or "REV A"
    )

    # Plain and cute use print.html which is a full document; for embedded collection
    # rendering, reuse minimal/cookbook-style clean layout if style is plain/cute.
    template_name = (
        style_meta.template
        if style_meta.template != "print.html"
        else "print_styles/cookbook.html"
    )
    template = templates.env.get_template(template_name)
    return template.render(
        embedded=True,
        render_mode="pdf",
        recipe=recipe,
        size=size,
        style=style_meta.name,
        style_meta=style_meta,
        is_scaled=False,
        factor_display="",
        meta_items=meta_items,
        shared_by=recipe.info.get("Shared by", "").strip() or None,
        show_picture=False,
        print_picture_url=None,
        units_converted=False,
        ingredient_sections=ingredient_sections,
        instruction_sections=instruction_sections,
        bom_sections=bom_sections,
        procedure_sections=procedure_sections,
        critical_parameters=critical_parameters,
        engineer_revision=engineer_revision,
        print_styles_css="",
    )


def register_export_routes(
    app: Any,
    *,
    db_path: Path | str,
    templates: Any = None,
    render_browser: Any = None,
    render_runner: Any = None,
    render_timeout: float = render_mod.DEFAULT_TIMEOUT,
) -> None:
    """Register Cooklang, Markdown, plain text, JSON, and collection export routes."""

    @app.get("/recipes/{recipe_id}/cooklang")
    def cooklang(recipe_id: str) -> Response:
        with open_store(db_path) as store:
            try:
                recipe = store.get(recipe_id)
            except (LookupError, ValueError):
                recipe = None
        if recipe is None:
            raise HTTPException(status_code=404, detail="Recipe not found")
        filename = f"{recipe_id}.cook"
        return Response(
            content=to_cooklang(recipe),
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/recipes/{recipe_id}/export/markdown")
    def export_markdown(recipe_id: str) -> Response:
        with open_store(db_path) as store:
            try:
                raw_md = store.get_markdown(recipe_id)
            except (LookupError, ValueError):
                raw_md = None
        if raw_md is None:
            raise HTTPException(status_code=404, detail="Recipe not found")
        filename = f"{_safe_filename(recipe_id, 'recipe')}.md"
        return Response(
            content=raw_md,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/recipes/{recipe_id}/export/text")
    def export_text(request: Request, recipe_id: str) -> Response:
        with open_store(db_path) as store:
            try:
                recipe = store.get(recipe_id)
            except (LookupError, ValueError):
                recipe = None
        if recipe is None:
            raise HTTPException(status_code=404, detail="Recipe not found")
        scale_raw = (request.query_params.get("scale") or "").strip()
        if scale_raw:
            try:
                from fractions import Fraction

                factor = Fraction(scale_raw)
                if factor <= 0 or factor > 100:
                    raise ValueError("Scale must be between 0 and 100.")
                if factor != 1:
                    sr: ScaleResult = scale_recipe(recipe, factor)
                    recipe = sr.recipe
                    recipe.title = f"{recipe.title} (×{factor_text(factor)})"
            except (ValueError, ZeroDivisionError):
                return PlainTextResponse("Invalid scale value.", status_code=400)
        filename = f"{_safe_filename(recipe_id, 'recipe')}.txt"
        return Response(
            content=exporters.recipe_to_text(recipe),
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/recipes/{recipe_id}/export/json")
    def export_json(recipe_id: str) -> Response:
        with open_store(db_path) as store:
            try:
                recipe = store.get(recipe_id)
            except (LookupError, ValueError):
                recipe = None
        if recipe is None:
            raise HTTPException(status_code=404, detail="Recipe not found")
        filename = f"{_safe_filename(recipe_id, 'recipe')}.json"
        return Response(
            content=exporters.recipe_to_json(recipe),
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/export/collection", response_model=None)
    async def export_collection(request: Request) -> Response:
        form = await request.form()
        raw_scope = form.get("scope", "")
        scope = raw_scope.strip().lower() if isinstance(raw_scope, str) else ""
        raw_cookbook = form.get("cookbook", "")
        cookbook = raw_cookbook.strip() if isinstance(raw_cookbook, str) else ""
        ids = [
            str(v).strip()
            for v in form.getlist("ids")
            if isinstance(v, str) and v.strip()
        ]
        raw_style = form.get("style", "")
        style_param = raw_style.strip() if isinstance(raw_style, str) else ""
        raw_size = form.get("size", "")
        size_param = raw_size.strip() if isinstance(raw_size, str) else ""

        with open_store(db_path) as store:
            default_style = print_styles.load_default_style(store)
            default_paper = print_styles.load_default_paper(store)
            style_meta = print_styles.resolve_style(style_param, default=default_style)
            if size_param and size_param in print_styles.VALID_PRINT_SIZES:
                size = size_param
            else:
                size = print_styles.default_size_for_style(style_meta, default_paper)

            if cookbook:
                rows = store.list_recipes(cookbook=cookbook)
                target_ids = [row.recipe_id for row in rows]
                collection_title = cookbook
            elif scope == "all" or (not ids and scope != "selected"):
                rows = store.list_recipes()
                target_ids = [row.recipe_id for row in rows]
                collection_title = "Recipe Collection"
            else:
                target_ids = list(dict.fromkeys(ids))
                collection_title = "Selected Recipes"

            recipe_pairs: list[tuple[Any, str | None]] = []
            for rid in target_ids:
                rec = store.get(rid)
                if rec is not None:
                    rec.title = display_title(rec.title, rec.info.get("Version"))
                    raw_md = store.get_markdown(rid)
                    recipe_pairs.append((rec, raw_md))

        if not recipe_pairs:
            return PlainTextResponse("No recipes to export.", status_code=400)

        today_str = date.today().isoformat()
        entries: list[dict[str, str]] = []
        for rec, _raw_md in recipe_pairs:
            meta_bits = [
                rec.info.get(k, "").strip()
                for k in ("Category", "Servings", "Total time")
                if rec.info.get(k, "").strip()
            ]
            rendered = (
                _render_embedded_recipe(templates, rec, style_meta, size)
                if templates is not None
                else f"<article><h1>{rec.title}</h1></article>"
            )
            entries.append(
                {
                    "title": rec.title,
                    "meta": " · ".join(meta_bits),
                    "rendered_html": rendered,
                }
            )

        if templates is not None:
            col_tpl = templates.env.get_template(
                "print_styles/cookbook_collection.html"
            )
            cookbook_html = col_tpl.render(
                collection_title=collection_title,
                entries=entries,
                style=style_meta.name,
                style_meta=style_meta,
                size=size,
                exported_date=today_str,
                print_styles_css=print_styles.load_print_styles_css(),
            )
        else:
            cookbook_html = (
                f"<!doctype html><html><body><h1>{collection_title}</h1></body></html>"
            )

        cookbook_pdf: bytes | None = None
        pdf_note: str | None = None
        try:
            found_browser = render_mod.find_browser(render_browser)
            cookbook_pdf = await run_in_threadpool(
                render_mod.render_html,
                cookbook_html,
                fmt="pdf",
                size=size,
                browser=found_browser,
                timeout=render_timeout,
                runner=render_runner,
            )
        except render_mod.RenderError as exc:
            pdf_note = str(exc) or "PDF could not be rendered without a browser."

        zip_bytes = exporters.build_collection_zip(
            recipe_pairs,
            cookbook_html=cookbook_html,
            cookbook_pdf=cookbook_pdf,
            pdf_note=pdf_note,
            collection_title=collection_title,
            style_name=style_meta.name,
            today=today_str,
        )
        slug = _safe_filename(collection_title.lower(), "recipe-collection")
        filename = f"{slug}-{style_meta.name}-{today_str}.zip"
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )
