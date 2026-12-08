"""Shopping trip page and buying-rule forms."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from recipeinator import trips
from recipeinator.agent_ops import get_shopping_list
from recipeinator.store import open_store


def _money(cents: Any) -> str:
    try:
        total = int(cents)
    except (TypeError, ValueError, OverflowError):
        return "—"
    sign = "-" if total < 0 else ""
    total = abs(total)
    return f"{sign}${total // 100}.{total % 100:02d}"


def _date_display(value: Any) -> str:
    if value is None:
        return "—"
    isoformat = getattr(value, "isoformat", None)
    return isoformat() if callable(isoformat) else str(value)


def _form_text(form: Any, *names: str, default: str = "") -> str:
    for name in names:
        if name in form:
            value = form[name]
            text = "" if value is None else str(value).strip()
            if text:
                return text
    return default


def _stops_value(raw: Any) -> int:
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return 2
    return max(1, min(4, value))


def _option_rows(plan: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    previous_total: int | None = None
    for option in plan.get("options", []):
        total = int(option.get("total_cents", 0) or 0)
        saves = 0 if previous_total is None else previous_total - total
        rows.append(
            {
                **option,
                "stores_text": ", ".join(option.get("stores", [])) or "No stores",
                "total_display": _money(total),
                "saves_cents": saves,
                "saves_display": _money(saves),
            }
        )
        previous_total = total
    return rows


def register_trip_routes(app: Any, templates: Any, *, db_path: Path | str) -> None:
    """Register the shopping trip page and its buying-rule routes."""

    @app.get("/shopping/trip", response_class=HTMLResponse)
    def trip_page(request: Request) -> HTMLResponse:
        stops_count = _stops_value(request.query_params.get("stops", "2"))
        with open_store(db_path) as store:
            shopping = get_shopping_list(store)
            names = [row["name"] for row in shopping["ingredients"] if not row["checked"]]
            names.extend(row["name"] for row in shopping["items"] if not row["checked"])
            plan = trips.plan_trip(store, names, stops_count, date.today())
            rules = trips.list_rules(store)

        for stop in plan["stops"]:
            stop_total = 0
            for item in stop["items"]:
                price_cents = item.get("price_cents")
                item["price_display"] = _money(price_cents) if price_cents is not None else "—"
                item["bought_on_display"] = _date_display(item.get("bought_on"))
                if price_cents is not None:
                    stop_total += int(price_cents)
            stop["total_cents"] = stop_total
            stop["total_display"] = _money(stop_total)

        context = {
            "plan": plan,
            "stops": plan["stops"],
            "subscribed": plan["subscribed"],
            "unplaced": plan["unplaced"],
            "options": _option_rows(plan),
            "rules": rules,
            "rule_rows": rules,
            "total_cents": plan["total_cents"],
            "total_display": _money(plan["total_cents"]),
            "stops_count": stops_count,
            "stop_count": stops_count,
            "requested_stops": stops_count,
            "csrf_token": getattr(app.state, "csrf_token", ""),
        }
        return templates.TemplateResponse(request, "trips.html", context)

    @app.post("/shopping/trip/rule", response_model=None)
    async def add_trip_rule(request: Request) -> Any:
        form = await request.form()
        name = _form_text(form, "name")
        kind = _form_text(form, "kind")
        where = _form_text(form, "store", "where")
        every_days = _form_text(form, "every_days", default="0") or "0"
        try:
            with open_store(db_path) as store:
                trips.set_rule(store, name, kind, where, every_days)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return RedirectResponse(url="/shopping/trip", status_code=303)

    @app.post("/shopping/trip/rule/remove", response_model=None)
    async def remove_trip_rule(request: Request) -> Any:
        form = await request.form()
        name = _form_text(form, "name")
        with open_store(db_path) as store:
            trips.remove_rule(store, name)
        return RedirectResponse(url="/shopping/trip", status_code=303)
