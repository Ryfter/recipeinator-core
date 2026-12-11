"""The page that lists what agents changed."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import Request

from recipeinator import activity
from recipeinator.store import open_store


def register_activity_routes(app: Any, templates: Any, *, db_path: Path | str) -> None:
    @app.get("/activity")
    def activity_page(request: Request) -> Any:
        guests_off = os.environ.get("RECIPEINATOR_GUESTS") == "off"
        with open_store(db_path) as store:
            rows = activity.recent(store)
        entries = [
            {
                "at": row.at.replace("T", " ").removesuffix("+00:00") + " UTC",
                "channel": row.channel,
                "actor": row.actor,
                "operation": row.operation,
                "details": "(hidden)" if guests_off and "guest" in row.operation else row.summary,
                "ok": row.ok,
            }
            for row in rows
        ]
        return templates.TemplateResponse(request, "activity.html", {"entries": entries})
