"""Talking to the recipe box: the Ask page, its JSON endpoints, and the heads-up display for glasses."""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from recipeinator import assistant, mealplan
from recipeinator.aisettings import pick
from recipeinator.ai_providers import ProviderConfig, default_supplier_factory, host_kind, provider_host
from recipeinator.store import open_store
from recipeinator.web.api_routes import _authorise, _error, _read_capped, _success

MAX_BODY_BYTES = 32 * 1024
_ALL_ASLEEP = "None of your AI computers is switched on right now. Cooking moves like next still work."


def register_assistant_routes(
    app: Any,
    templates: Any,
    *,
    db_path: Path | str,
    providers: tuple[ProviderConfig, ...] = (),
    supplier_factory: Any = None,
) -> None:
    factory = supplier_factory or default_supplier_factory
    def own() -> list[ProviderConfig]:
        # Only models you run yourself: the assistant can read allergies, plans and prices.
        return sorted(
            (p for p in providers if host_kind(provider_host(p)) != "internet"),
            key=lambda p: host_kind(provider_host(p)) != "local",
        )

    def answer(text: str, history: list[dict[str, str]]) -> dict[str, Any]:
        supplier = None
        asleep = False
        mine = own()
        if mine:
            # With several computers listed, use the first one that is switched on.
            provider = pick(mine) or (mine[0] if len(mine) == 1 else None)
            if provider is not None:
                key = os.environ.get(provider.api_key_env) if provider.api_key_env else None
                supplier = factory(provider, key)
            else:
                asleep = True
        with open_store(db_path) as store:
            try:
                reply = assistant.ask(store, supplier, text, history)
                if asleep and reply["reply"].startswith("No AI model"):
                    reply["reply"] = _ALL_ASLEEP
                return reply
            except RuntimeError:
                return {"reply": "The AI model did not answer. Check that it is running.", "did": []}

    @app.get("/ask")
    def ask_page(request: Request) -> Any:
        return templates.TemplateResponse(
            request, "ask.html",
            {"csrf_token": app.state.csrf_token, "model": next((p.label for p in own()), "")},
        )

    @app.post("/ask")
    async def ask_form(request: Request) -> Any:
        form = await request.form()
        try:
            history = json.loads(str(form.get("history") or "[]"))
        except ValueError:
            history = []
        if not isinstance(history, list):
            history = []
        history = [turn for turn in history if isinstance(turn, dict)]
        return JSONResponse(await run_in_threadpool(answer, str(form.get("text") or ""), history))

    @app.post("/api/v1/ask")
    async def ask_api(request: Request) -> Any:
        """For watches, phone shortcuts and glasses: {"text": "..."} in, a sentence to speak out."""
        body = await _read_capped(request, MAX_BODY_BYTES)
        if body is None:
            return _error(413, "request body too large")
        with open_store(db_path) as store:
            _scope, error = _authorise(store, request, "write")
        if error is not None:
            return error
        try:
            text = json.loads(body.decode("utf-8"))["text"]
        except (UnicodeDecodeError, ValueError, KeyError, TypeError):
            return _error(400, 'send {"text": "..."}')
        return _success(await run_in_threadpool(answer, str(text), []))

    @app.get("/hud")
    def hud(request: Request) -> Any:
        with open_store(db_path) as store:
            rows = store.list_recipes()
            titles = {row.recipe_id: row.title for row in rows}
            plan = mealplan.parse_plan(store.get_setting("meal_plan") or "")
        choices: list[str] = list(plan.get(date.today().isoformat(), []))
        recent = sorted((row for row in rows if row.last_made), key=lambda row: row.last_made, reverse=True)
        choices.extend(row.recipe_id for row in recent)
        choices.extend(row.recipe_id for row in rows)
        picks = [(rid, titles[rid]) for rid in dict.fromkeys(choices) if rid in titles][:8]
        return templates.TemplateResponse(
            request, "hud.html",
            {"csrf_token": app.state.csrf_token, "picks": picks, "can_ask": bool(own())},
        )

