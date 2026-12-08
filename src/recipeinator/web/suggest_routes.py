"""Routes for the Suggest page: what should I cook?"""

from __future__ import annotations

from datetime import date
from pathlib import Path
import random
import re
from typing import Any
from urllib.parse import urlencode

from fastapi import Request
from fastapi.responses import HTMLResponse

from recipeinator.store import open_store
from recipeinator.suggest import pick_random, suggest


def _parse_seed(raw: str | None) -> int | None:
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _route_field(row: Any, name: str, default: Any = "") -> Any:
    if isinstance(row, dict):
        return row.get(name, default)
    return getattr(row, name, default)


def _route_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def _route_int(value: Any) -> int:
    if isinstance(value, bool):
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            return int(float(value))  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            return 0


def _recipe_id(row: Any) -> str:
    return _route_text(_route_field(row, "recipe_id", ""))


def _display_title(row: Any) -> str:
    title = _route_text(_route_field(row, "title", ""))
    version = _route_text(_route_field(row, "version", "")).strip()
    if version:
        return f"{title} ({version})"
    return title


def _normalize_pool(raw: Any) -> str:
    if raw is None:
        return "any"
    value = _route_text(raw).strip().casefold()
    return value if value in {"any", "never", "made", "top"} else "any"


def _normalize_match(raw: Any) -> str:
    if raw is not None and _route_text(raw).strip().casefold() == "any":
        return "any"
    return "all"


def _split_terms(raw: str) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    for part in re.split(r"[,;\r\n]+", raw or ""):
        term = part.strip().lower()
        if not term or term in seen:
            continue
        seen.add(term)
        terms.append(term)
        if len(terms) >= 8:
            break
    return terms


def _reason_for(row: Any, pool: str, terms: list[str]) -> str:
    parts: list[str] = []
    if pool == "never":
        parts.append("Never made")
    elif pool == "made":
        times_made = _route_int(_route_field(row, "times_made", 0))
        parts.append(
            f"Made {times_made} time" if times_made == 1 else f"Made {times_made} times"
        )
    elif pool == "top":
        rating = _route_int(_route_field(row, "rating", 0))
        parts.append(
            f"Rated {rating} star" if rating == 1 else f"Rated {rating} stars"
        )
    if terms:
        parts.append("uses " + ", ".join(terms))
    if not parts:
        parts.append("Random pick")
    return " · ".join(parts)


def register_suggest_routes(
    app: Any, templates: Any, *, db_path: Path | str
) -> None:
    """Register the GET /suggest page."""

    @app.get("/suggest", response_class=HTMLResponse)
    def suggest_page(request: Request) -> HTMLResponse:
        seed = _parse_seed(request.query_params.get("seed"))
        shuffle_seed = random.randint(0, 999_999_999)
        today = date.today()

        with open_store(db_path) as store:
            rows = store.list_recipes()

        groups = suggest(rows, today, seed=seed)

        return templates.TemplateResponse(
            request,
            "suggest.html",
            {
                "groups": groups,
                "suggestion_groups": groups,
                "seed": seed,
                "shuffle_seed": shuffle_seed,
                "random_seed": shuffle_seed,
                "today": today,
                "csrf_token": getattr(app.state, "csrf_token", ""),
            },
        )

    @app.get("/suggest/random", response_class=HTMLResponse)
    def random_pick_page(request: Request) -> HTMLResponse:
        seed = _parse_seed(request.query_params.get("seed"))
        raw_pool = request.query_params.get("pool")
        raw_have = request.query_params.get("have")
        raw_match = request.query_params.get("match")
        submitted = raw_pool is not None or raw_have is not None
        pool = _normalize_pool(raw_pool)
        match = _normalize_match(raw_match)
        have = raw_have or ""
        terms = _split_terms(have)
        last = request.query_params.get("last") or ""
        exclude: tuple[str, ...] = (last,) if last else ()

        picked: Any = None
        picked_id = ""
        picked_title = ""
        reason = ""
        pick_again_url = ""

        if submitted:
            with open_store(db_path) as store:
                rows = store.list_recipes()
                if terms:
                    id_sets = [
                        {
                            _recipe_id(row)
                            for row in store.list_recipes(ingredient=term)
                        }
                        for term in terms
                    ]
                    if match == "any":
                        allowed_ids: set[str] | None = (
                            set().union(*id_sets) if id_sets else set()
                        )
                    else:
                        allowed_ids = (
                            set.intersection(*id_sets) if id_sets else set()
                        )
                else:
                    allowed_ids = None
            picked = pick_random(
                rows,
                pool=pool,
                allowed_ids=allowed_ids,
                seed=seed,
                exclude=exclude,
            )
            if picked is not None:
                picked_id = _recipe_id(picked)
                picked_title = _display_title(picked)
                reason = _reason_for(picked, pool, terms)
                new_seed = random.randint(0, 999_999_999)
                attempts = 0
                while new_seed == seed and attempts < 10:
                    new_seed = random.randint(0, 999_999_999)
                    attempts += 1
                if new_seed == seed and seed is not None:
                    new_seed = seed + 1
                pick_again_url = "/suggest/random?" + urlencode(
                    {
                        "pool": pool,
                        "have": have,
                        "match": match,
                        "seed": new_seed,
                        "last": picked_id,
                    }
                )

        return templates.TemplateResponse(
            request,
            "random.html",
            {
                "pool": pool,
                "match": match,
                "have": have,
                "terms": terms,
                "submitted": submitted,
                "picked": picked,
                "pick": picked,
                "result": picked,
                "recipe": picked,
                "picked_id": picked_id,
                "recipe_id": picked_id,
                "picked_title": picked_title,
                "display_title": picked_title,
                "title": picked_title,
                "reason": reason,
                "pick_again_url": pick_again_url,
                "seed": seed,
                "last": last,
                "csrf_token": getattr(app.state, "csrf_token", ""),
            },
        )
