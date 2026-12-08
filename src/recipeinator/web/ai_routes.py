"""Web routes for sending a prompt to configured AI providers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from recipeinator.aisettings import ById
from recipeinator.ai_providers import (
    ProviderConfig,
    SupplierFactory,
    default_supplier_factory,
    host_kind,
    provider_host,
    run_prompt,
)
from recipeinator.elevation import choose_elevation
from recipeinator.prompts import (
    METHODS,
    Prompt,
    altitude_prompt,
    conversion_prompt,
    smart_scale_prompt,
)
from recipeinator.sous_vide import PROTEINS, guess_protein
from recipeinator.store import open_store
from recipeinator.variants import variant_label

_NOT_CONFIGURED = (
    "AI providers are not configured. Add [[ai_provider]] entries with id, "
    "base_url and model to your config file, and set any api_key_env "
    "variables in the environment."
)
_KIND_PHRASES = {
    "local": "this computer",
    "network": "a computer on your network",
    "internet": "the internet",
}


@dataclass
class _Resolved:
    status: str  # "ready" | "missing" | "error"
    message: str | None = None
    prompt: Prompt | None = None
    label: str | None = None
    thickness: str | None = None
    protein: str | None = None
    factor: Fraction | None = None
    elevation_ft: int | None = None
    elevation_note: str | None = None
    response: Any = None


def _provider_info(
    provider: ProviderConfig, selected_ids: set[str]
) -> dict[str, Any]:
    host = provider_host(provider)
    env_name = provider.api_key_env
    return {
        "id": provider.id,
        "label": provider.label,
        "model": provider.model,
        "host": host,
        "kind_phrase": _KIND_PHRASES.get(host_kind(host), "the internet"),
        "api_key_env": env_name,
        "api_key_env_is_set": (not env_name) or bool(os.environ.get(env_name)),
        "selected": provider.id in selected_ids,
    }


def register_ai_routes(
    app: FastAPI,
    templates: Jinja2Templates,
    *,
    db_path: Path | str,
    providers: Sequence[ProviderConfig] = (),
    supplier_factory: SupplierFactory | None = None,
    home_zip: str | None = None,
) -> None:
    """Register the AI selection/confirm and AI run routes."""

    from recipeinator.web import (
        _VALID_PROMPT_KINDS,
        _is_truthy_flag,
        _parse_elevation,
        _parse_thickness,
        _resolve_scale,
    )
    from recipeinator.web.settings_routes import effective_home_zip

    providers_tuple = providers if providers is not None else ()  # may change while running
    by_id = ById(providers_tuple)
    effective_factory = (
        supplier_factory if supplier_factory is not None else default_supplier_factory
    )

    def _csrf_token(request: Request) -> str:
        return str(getattr(request.app.state, "csrf_token", "") or "")

    def _load_recipe(recipe_id: str) -> tuple[Any, tuple[str, ...], str | None]:
        with open_store(db_path) as st:
            recipe = st.get(recipe_id)
            if recipe is None:
                return None, (), None
            return recipe, st.private_names(), st.get_home_zip()

    def _check_providers(
        raw_ids: Sequence[Any], *, allow_empty: bool
    ) -> tuple[list[ProviderConfig], Any]:
        ids = [str(value).strip() for value in raw_ids]
        if not ids:
            if allow_empty:
                return [], None
            return [], PlainTextResponse(
                "Select at least one AI provider.", status_code=400
            )
        if len(ids) > 2:
            return [], PlainTextResponse(
                "Select at most two AI providers.", status_code=400
            )
        if len(set(ids)) != len(ids):
            return [], PlainTextResponse(
                "Each AI provider may be selected only once.", status_code=400
            )
        unknown = [provider_id for provider_id in ids if provider_id not in by_id]
        if unknown:
            return [], PlainTextResponse(
                f"Unknown AI provider: {unknown[0]!r}", status_code=400
            )
        return [by_id[provider_id] for provider_id in ids], None

    def _resolve(
        *,
        recipe: Any,
        private_names: tuple[str, ...],
        saved_home_zip: str | None,
        kind: str,
        method: str,
        recommend: bool,
        thickness_raw: str,
        protein_raw: str,
        scale_raw: str,
        servings_raw: str,
        elevation_raw: str,
    ) -> _Resolved:
        if protein_raw and protein_raw not in PROTEINS:
            return _Resolved(
                status="error",
                protein=protein_raw,
                response=PlainTextResponse("Unknown protein", status_code=400),
            )
        protein_val: str | None = (
            protein_raw if protein_raw else guess_protein(recipe)
        )

        if not kind:
            if method and method not in METHODS:
                return _Resolved(
                    status="error",
                    protein=protein_val,
                    response=PlainTextResponse(
                        f"Unknown cooking method: {method!r}", status_code=400
                    ),
                )
            return _Resolved(
                status="missing",
                message=(
                    "Please choose a prompt kind and at least one AI provider."
                ),
                protein=protein_val,
            )

        if kind not in _VALID_PROMPT_KINDS:
            return _Resolved(
                status="error",
                protein=protein_val,
                response=PlainTextResponse(
                    f"Invalid prompt kind {kind!r}; expected convert, "
                    "smart-scale, or altitude.",
                    status_code=400,
                ),
            )

        if method and method not in METHODS:
            return _Resolved(
                status="error",
                protein=protein_val,
                response=PlainTextResponse(
                    f"Unknown cooking method: {method!r}", status_code=400
                ),
            )

        thickness_val: str | None = None
        if thickness_raw:
            try:
                thickness_val = _parse_thickness(thickness_raw)
            except ValueError as exc:
                return _Resolved(
                    status="error",
                    protein=protein_val,
                    response=PlainTextResponse(str(exc), status_code=400),
                )

        elevation_ft: int | None = None
        if elevation_raw:
            try:
                elevation_ft = _parse_elevation(elevation_raw)
            except ValueError as exc:
                return _Resolved(
                    status="error",
                    thickness=thickness_val,
                    protein=protein_val,
                    response=PlainTextResponse(str(exc), status_code=400),
                )

        factor: Fraction | None = None
        if scale_raw or servings_raw:
            try:
                factor, _ = _resolve_scale(recipe, scale_raw, servings_raw)
            except ValueError as exc:
                return _Resolved(
                    status="error",
                    thickness=thickness_val,
                    protein=protein_val,
                    elevation_ft=elevation_ft,
                    response=PlainTextResponse(str(exc), status_code=400),
                )

        if kind == "convert":
            if not method:
                return _Resolved(
                    status="missing",
                    message=(
                        "Please choose a cooking method to build a "
                        "conversion prompt."
                    ),
                    thickness=thickness_val,
                    protein=protein_val,
                    factor=factor,
                    elevation_ft=elevation_ft,
                )
            if method == "sous-vide" and not thickness_val:
                return _Resolved(
                    status="missing",
                    message=(
                        "Please enter the cut thickness in inches for a "
                        "sous vide prompt."
                    ),
                    thickness=thickness_val,
                    protein=protein_val,
                    factor=factor,
                    elevation_ft=elevation_ft,
                )
            prompt_obj = conversion_prompt(
                recipe,
                method,
                recommend=recommend,
                thickness=thickness_val,
                protein=protein_val if method == "sous-vide" else None,
                private_names=private_names,
            )
            return _Resolved(
                status="ready",
                prompt=prompt_obj,
                label=variant_label("convert", method=method),
                thickness=thickness_val,
                protein=protein_val,
                factor=factor,
                elevation_ft=elevation_ft,
            )

        if kind == "smart-scale":
            if factor is None or factor == 1:
                return _Resolved(
                    status="missing",
                    message=(
                        "Please enter a scale factor or target servings "
                        "different from 1 to build a smart-scale prompt."
                    ),
                    thickness=thickness_val,
                    protein=protein_val,
                    factor=factor,
                    elevation_ft=elevation_ft,
                )
            prompt_obj = smart_scale_prompt(
                recipe, factor, private_names=private_names
            )
            return _Resolved(
                status="ready",
                prompt=prompt_obj,
                label=variant_label("smart-scale", factor=factor),
                thickness=thickness_val,
                protein=protein_val,
                factor=factor,
                elevation_ft=elevation_ft,
            )

        choice = choose_elevation(
            elevation_ft,
            effective_home_zip(saved_home_zip, home_zip),
        )
        if choice.elevation_ft is None:
            return _Resolved(
                status="missing",
                message=choice.message,
                thickness=thickness_val,
                protein=protein_val,
                factor=factor,
                elevation_ft=elevation_ft,
            )
        prompt_obj = altitude_prompt(
            recipe, choice.elevation_ft, private_names=private_names
        )
        return _Resolved(
            status="ready",
            prompt=prompt_obj,
            label=variant_label("altitude", elevation_ft=choice.elevation_ft),
            thickness=thickness_val,
            protein=protein_val,
            factor=factor,
            elevation_ft=choice.elevation_ft,
            elevation_note=(
                choice.message if getattr(choice, "source", None) == "zip" else None
            ),
        )

    def _context(
        request: Request,
        *,
        recipe: Any,
        resolved: _Resolved | None,
        selected: Sequence[ProviderConfig],
        kind: str,
        method: str,
        recommend: bool,
        thickness_raw: str,
        protein_raw: str,
        scale_raw: str,
        servings_raw: str,
        elevation_raw: str,
        missing_message: str | None = None,
    ) -> dict[str, Any]:
        selected_ids = {provider.id for provider in selected}
        return {
            "recipe": recipe,
            "methods": METHODS,
            "proteins": PROTEINS,
            "kind": kind,
            "method": method,
            "recommend": recommend,
            "thickness": (
                resolved.thickness
                if resolved is not None and resolved.thickness
                else thickness_raw
            ),
            "protein": (
                (resolved.protein if resolved is not None else None) or protein_raw
            )
            or "",
            "scale": scale_raw,
            "servings": servings_raw,
            "elevation": (
                str(resolved.elevation_ft)
                if resolved is not None and resolved.elevation_ft is not None
                else elevation_raw
            ),
            "missing_message": missing_message,
            "prompt": resolved.prompt if resolved is not None else None,
            "elevation_note": (
                resolved.elevation_note if resolved is not None else None
            ),
            "provider_choices": [
                _provider_info(provider, selected_ids)
                for provider in providers_tuple
            ],
            "selected_providers": [
                _provider_info(provider, selected_ids) for provider in selected
            ],
            "submit_label": (
                "Send to " + " and ".join(provider.label for provider in selected)
                if selected
                else ""
            ),
            "csrf_token": _csrf_token(request),
        }

    @app.get("/recipes/{recipe_id}/ai", response_model=None)
    def ai_page(request: Request, recipe_id: str) -> Any:
        if not providers_tuple:
            return PlainTextResponse(_NOT_CONFIGURED, status_code=404)

        recipe, private_names, saved_home_zip = _load_recipe(recipe_id)
        if recipe is None:
            return PlainTextResponse("Recipe not found", status_code=404)

        selected, error = _check_providers(
            request.query_params.getlist("provider"), allow_empty=True
        )
        if error is not None:
            return error

        kind = request.query_params.get("kind", "").strip()
        method = request.query_params.get("method", "").strip()
        recommend = _is_truthy_flag(request.query_params.get("recommend", ""))
        thickness_raw = request.query_params.get("thickness", "").strip()
        protein_raw = request.query_params.get("protein", "").strip()
        scale_raw = request.query_params.get("scale", "").strip()
        servings_raw = request.query_params.get("servings", "").strip()
        elevation_raw = request.query_params.get("elevation", "").strip()

        resolved = _resolve(
            recipe=recipe,
            private_names=private_names,
            saved_home_zip=saved_home_zip,
            kind=kind,
            method=method,
            recommend=recommend,
            thickness_raw=thickness_raw,
            protein_raw=protein_raw,
            scale_raw=scale_raw,
            servings_raw=servings_raw,
            elevation_raw=elevation_raw,
        )
        if resolved.status == "error":
            return resolved.response

        if resolved.status == "missing":
            ctx = _context(
                request,
                recipe=recipe,
                resolved=resolved,
                selected=selected,
                kind=kind,
                method=method,
                recommend=recommend,
                thickness_raw=thickness_raw,
                protein_raw=protein_raw,
                scale_raw=scale_raw,
                servings_raw=servings_raw,
                elevation_raw=elevation_raw,
                missing_message=resolved.message,
            )
            return templates.TemplateResponse(request, "ai.html", ctx)

        if not selected:
            ctx = _context(
                request,
                recipe=recipe,
                resolved=resolved,
                selected=selected,
                kind=kind,
                method=method,
                recommend=recommend,
                thickness_raw=thickness_raw,
                protein_raw=protein_raw,
                scale_raw=scale_raw,
                servings_raw=servings_raw,
                elevation_raw=elevation_raw,
                missing_message="Select at least one AI provider to continue.",
            )
            return templates.TemplateResponse(request, "ai.html", ctx)

        ctx = _context(
            request,
            recipe=recipe,
            resolved=resolved,
            selected=selected,
            kind=kind,
            method=method,
            recommend=recommend,
            thickness_raw=thickness_raw,
            protein_raw=protein_raw,
            scale_raw=scale_raw,
            servings_raw=servings_raw,
            elevation_raw=elevation_raw,
        )
        return templates.TemplateResponse(request, "ai.html", ctx)

    @app.post("/recipes/{recipe_id}/ai/run", response_model=None)
    async def ai_run(request: Request, recipe_id: str) -> Any:
        if not providers_tuple:
            return PlainTextResponse(_NOT_CONFIGURED, status_code=404)

        form = await request.form()
        try:
            def _form_str(name: str) -> str:
                value = form.get(name, "")
                return value if isinstance(value, str) else ""

            kind = _form_str("kind").strip()
            method = _form_str("method").strip()
            recommend = _is_truthy_flag(_form_str("recommend"))
            thickness_raw = _form_str("thickness").strip()
            protein_raw = _form_str("protein").strip()
            scale_raw = _form_str("scale").strip()
            servings_raw = _form_str("servings").strip()
            elevation_raw = _form_str("elevation").strip()
            provider_ids = [str(v) for v in form.getlist("provider")]
            confirm_hosts = [str(v) for v in form.getlist("confirm_host")]
        finally:
            await form.close()

        recipe, private_names, saved_home_zip = _load_recipe(recipe_id)
        if recipe is None:
            return PlainTextResponse("Recipe not found", status_code=404)

        selected, error = _check_providers(provider_ids, allow_empty=False)
        if error is not None:
            return error

        resolved = _resolve(
            recipe=recipe,
            private_names=private_names,
            saved_home_zip=saved_home_zip,
            kind=kind,
            method=method,
            recommend=recommend,
            thickness_raw=thickness_raw,
            protein_raw=protein_raw,
            scale_raw=scale_raw,
            servings_raw=servings_raw,
            elevation_raw=elevation_raw,
        )
        if resolved.status == "error":
            return resolved.response
        if resolved.status == "missing" or resolved.prompt is None:
            return PlainTextResponse(
                resolved.message or "Incomplete AI request.", status_code=400
            )

        expected_hosts = [provider_host(provider) for provider in selected]
        if confirm_hosts != expected_hosts:
            return PlainTextResponse(
                "The confirmed AI provider hosts do not match the "
                "selected providers; nothing was sent.",
                status_code=400,
            )

        try:
            runs = await run_in_threadpool(
                run_prompt,
                recipe,
                resolved.prompt.text,
                selected,
                supplier_factory=effective_factory,
            )
        except Exception:
            return PlainTextResponse("AI provider failed.", status_code=500)

        ctx = {
            "recipe": recipe,
            "runs": runs,
            "kind": kind,
            "method": method,
            "thickness": resolved.thickness or thickness_raw,
            "protein": resolved.protein or protein_raw,
            "recommend": recommend,
            "scale": scale_raw,
            "servings": servings_raw,
            "elevation": (
                str(resolved.elevation_ft)
                if resolved.elevation_ft is not None
                else elevation_raw
            ),
            "variant_title": f"{recipe.title} \u2014 {resolved.label}",
            "csrf_token": _csrf_token(request),
        }
        return templates.TemplateResponse(request, "ai_result.html", ctx)
