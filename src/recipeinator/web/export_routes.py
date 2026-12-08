"""Export one recipe as Cooklang."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import HTTPException
from fastapi.responses import Response

from recipeinator.otherapps import to_cooklang
from recipeinator.store import open_store


def register_export_routes(app: Any, *, db_path: Path | str) -> None:
    """Register the Cooklang download route."""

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
