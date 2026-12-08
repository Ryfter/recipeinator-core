"""Shared cook session endpoints for the cook page and speakers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import Form, HTTPException
from fastapi.responses import JSONResponse

from recipeinator import cooksession
from recipeinator.store import open_store


def register_session_routes(app: Any, *, db_path: Path | str) -> None:
    @app.get("/cook-session")
    def get_cook_session() -> JSONResponse:
        with open_store(db_path) as store:
            return JSONResponse({"session": cooksession.state(store)})

    @app.post("/cook-session")
    def post_cook_session(
        csrf_token: str = Form(...),
        recipe_id: str = Form(...),
        step: int = Form(...),
    ) -> JSONResponse:
        with open_store(db_path) as store:
            try:
                current = cooksession.state(store)
                if current is not None and current["recipe_id"] == recipe_id:
                    session = cooksession.move(store, step)
                else:
                    session = cooksession.start(store, recipe_id)
                    if step != 0:
                        session = cooksession.move(store, step)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None
        return JSONResponse({"session": session})

    @app.post("/cook-session/stop")
    def stop_cook_session(csrf_token: str = Form(...)) -> JSONResponse:
        with open_store(db_path) as store:
            cooksession.stop(store)
        return JSONResponse({"session": None})
