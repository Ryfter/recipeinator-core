"""The "AI models" page under Settings."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from recipeinator import aisettings, auth
from recipeinator.ai_providers import host_kind, provider_host
from recipeinator.store import open_store

_WHERE = {"local": "on this computer", "network": "on your network", "internet": "on the internet"}
_PROXY_HEADERS = ("cf-connecting-ip", "x-forwarded-for", "forwarded")


def register_aisettings_routes(app: Any, templates: Any, *, db_path: Path | str, providers: aisettings.Providers) -> None:
    def locked(request: Request) -> str:
        """Why this copy may not change AI models, or an empty string when it may."""
        if os.environ.get("RECIPEINATOR_AI_SETUP") == "off":
            return "Adding AI models is turned off on this copy."
        if any(name in request.headers for name in _PROXY_HEADERS):
            with open_store(db_path) as store:
                if not auth.password_enabled(store):
                    return "This copy is reachable from outside with no password, so AI models cannot be changed here."
        return ""

    def page(request: Request, status_code: int = 200, **context: Any) -> Any:
        reason = locked(request)
        saved_ids = {provider.id for provider in aisettings.saved(db_path)}
        models = [] if reason else [
            {
                "id": p.id, "label": p.label, "model": p.model, "address": p.base_url,
                "where": _WHERE[host_kind(provider_host(p))], "has_key": bool(p.api_key_env),
                "editable": p.id in saved_ids and p not in providers.configured,
            }
            for p in providers
        ]
        base = {"csrf_token": app.state.csrf_token, "locked": reason, "models": models, "error": "", "result": ""}
        return templates.TemplateResponse(request, "ai_models.html", {**base, **context}, status_code=status_code)

    @app.get("/settings/ai")
    def ai_models(request: Request) -> Any:
        return page(request)

    @app.post("/settings/ai")
    async def add_model(request: Request) -> Any:
        if locked(request):
            return page(request, 403)
        form = await request.form()
        values = {name: str(form.get(name) or "") for name in ("name", "base_url", "model", "key")}
        try:
            provider = aisettings.add(db_path, taken=[p.id for p in providers.configured], **values)
        except ValueError as exc:
            return page(request, 400, error=str(exc))
        result = await run_in_threadpool(aisettings.check, provider)
        return page(request, result=f"Saved {provider.label}. {result}")

    @app.post("/settings/ai/{provider_id}/test")
    async def test_model(request: Request, provider_id: str) -> Any:
        if locked(request):
            return page(request, 403)
        provider = aisettings.ById(providers).get(provider_id)
        if provider is None:
            return page(request, 404, error="That model is no longer there.")
        result = await run_in_threadpool(aisettings.check, provider)
        return page(request, result=f"{provider.label}: {result}")

    @app.post("/settings/ai/{provider_id}/remove")
    def remove_model(request: Request, provider_id: str) -> Any:
        if locked(request):
            return page(request, 403)
        aisettings.remove(db_path, provider_id)
        return RedirectResponse(url="/settings/ai", status_code=303)
