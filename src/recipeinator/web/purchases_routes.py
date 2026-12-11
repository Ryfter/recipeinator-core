"""Routes for purchase prices, item histories, and store comparisons."""

from __future__ import annotations

import math
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from recipeinator.purchases import (
    PricePoint,
    Purchase,
    UnitPrice,
    add_purchase,
    delete_purchase,
    item_key,
    known_items,
    known_stores,
    list_purchases,
    price_history,
    store_comparison,
    to_csv,
    unit_price,
)
from recipeinator.store import open_store

_SIZE_UNITS = ("oz", "lb", "g", "kg", "ml", "l", "fl oz", "ct", "each")
_CHART_WIDTH = 640
_CHART_HEIGHT = 260
_CHART_LEFT = 64
_CHART_RIGHT = 20
_CHART_TOP = 28
_CHART_BOTTOM = 42


def _collapse(value: object) -> str:
    if value is None:
        return ""
    return " ".join(str(value).split())


def _money_cents(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    absolute = abs(int(cents))
    return f"{sign}${absolute // 100}.{absolute % 100:02d}"


def _money_value(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "—"
    sign = "-" if value < 0 else ""
    return f"{sign}${abs(value):.2f}"


def _format_unit_value(value: float | None, label: str) -> str:
    if value is None or not math.isfinite(value):
        return "—"
    unit = _collapse(label)
    if unit == "each":
        return f"${value:.2f} each"
    if unit.startswith("$/"):
        return f"${value:.2f}{unit[1:]}"
    if unit:
        return f"${value:.2f} {unit}"
    return _money_value(value)


def _format_unit_price(price: UnitPrice | None) -> str:
    if price is None:
        return "—"
    return _format_unit_value(price.value, price.label)


def _format_percent(value: float | None, *, signed: bool = False) -> str:
    if value is None or not math.isfinite(value):
        return "—"
    nearest = round(value)
    if abs(value - nearest) < 0.05:
        text = f"{int(nearest)}%"
    else:
        text = f"{value:.1f}%"
    if signed and value > 0:
        return f"+{text}"
    return text


def _cheaper_percent(cheapest: float, other: float) -> float | None:
    if other == 0 or not math.isfinite(other) or not math.isfinite(cheapest):
        return None
    return (other - cheapest) / other * 100.0


def _size_display(purchase: Purchase) -> str:
    if purchase.size_amount is None:
        return ""
    amount = f"{float(purchase.size_amount):g}"
    unit = _collapse(purchase.size_unit)
    return f"{amount} {unit}".strip()


def _enrich_purchase(purchase: Purchase) -> dict[str, Any]:
    price = unit_price(purchase)
    return {
        "purchase": purchase,
        "id": purchase.id,
        "date": purchase.bought_on,
        "date_display": purchase.bought_on.isoformat(),
        "item": purchase.item,
        "item_url": f"/purchases/item?name={quote_plus(purchase.item)}",
        "store": purchase.store,
        "store_display": _collapse(purchase.store) or "(no store)",
        "price_cents": purchase.price_cents,
        "price_display": _money_cents(purchase.price_cents),
        "quantity": purchase.quantity,
        "size_amount": purchase.size_amount,
        "size_unit": purchase.size_unit,
        "size_display": _size_display(purchase),
        "unit_price": price,
        "unit_price_display": _format_unit_price(price),
        "note": purchase.note,
    }


def _build_chart_series(history: list[PricePoint]) -> list[dict[str, Any]]:
    grouped: dict[str, list[PricePoint]] = {}
    for point in history:
        if point.value is None:
            continue
        store = _collapse(point.store) or "(no store)"
        grouped.setdefault(store, []).append(point)

    if not grouped:
        return []

    values = [
        float(point.value)
        for points in grouped.values()
        for point in points
        if point.value is not None
    ]
    ordinals = [
        point.date.toordinal()
        for points in grouped.values()
        for point in points
    ]
    min_value = min(values)
    max_value = max(values)
    min_ordinal = min(ordinals)
    max_ordinal = max(ordinals)
    plot_width = _CHART_WIDTH - _CHART_LEFT - _CHART_RIGHT
    plot_height = _CHART_HEIGHT - _CHART_TOP - _CHART_BOTTOM

    colors = (
        "#2563eb",
        "#dc2626",
        "#16a34a",
        "#9333ea",
        "#ea580c",
        "#0891b2",
        "#ca8a04",
        "#db2777",
    )
    markers = ("circle", "square", "triangle", "diamond")
    symbols = ("●", "■", "▲", "◆")
    dash_arrays = ("", "5 3", "9 3 2 3", "3 3")

    series_list: list[dict[str, Any]] = []
    for index, (store, points) in enumerate(grouped.items()):
        marker = markers[index % len(markers)]
        coords: list[dict[str, Any]] = []
        for point in points:
            if point.value is None:
                continue
            ordinal = point.date.toordinal()
            if max_ordinal == min_ordinal:
                x = _CHART_LEFT + plot_width / 2
            else:
                x = _CHART_LEFT + (ordinal - min_ordinal) / (
                    max_ordinal - min_ordinal
                ) * plot_width
            if max_value == min_value:
                y = _CHART_TOP + plot_height / 2
            else:
                y = _CHART_TOP + (
                    1.0 - (float(point.value) - min_value) / (max_value - min_value)
                ) * plot_height

            if marker == "triangle":
                marker_points = (
                    f"{x:.2f},{y - 5:.2f} {x - 5:.2f},{y + 4:.2f} "
                    f"{x + 5:.2f},{y + 4:.2f}"
                )
            elif marker == "diamond":
                marker_points = (
                    f"{x:.2f},{y - 5:.2f} {x + 5:.2f},{y:.2f} "
                    f"{x:.2f},{y + 5:.2f} {x - 5:.2f},{y:.2f}"
                )
            else:
                marker_points = ""

            coords.append(
                {
                    "date": point.date,
                    "date_display": point.date.isoformat(),
                    "store": store,
                    "value": float(point.value),
                    "value_display": _money_value(float(point.value)),
                    "label": point.label,
                    "price_display": _money_cents(point.price_cents),
                    "x": round(x, 2),
                    "y": round(y, 2),
                    "marker_x": round(x - 4, 2),
                    "marker_y": round(y - 4, 2),
                    "marker_points": marker_points,
                }
            )

        polyline_points = " ".join(
            f"{coord['x']:.2f},{coord['y']:.2f}" for coord in coords
        )
        series_list.append(
            {
                "store": store,
                "color": colors[index % len(colors)],
                "dasharray": dash_arrays[index % len(dash_arrays)],
                "marker": marker,
                "marker_symbol": symbols[index % len(symbols)],
                "points": coords,
                "polyline_points": polyline_points,
            }
        )
    return series_list


def _empty_form_values() -> dict[str, str]:
    return {
        "item": "",
        "store": "",
        "bought_on": date.today().isoformat(),
        "price": "",
        "quantity": "1",
        "size_amount": "",
        "size_unit": "",
        "upc": "",
        "note": "",
    }


def _form_text(form: Any, *names: str, default: str = "") -> str:
    for name in names:
        if name in form:
            value = form[name]
            text = "" if value is None else str(value).strip()
            if text:
                return text
    return default


def _back_url(request: Request) -> str:
    referer = request.headers.get("referer", "")
    if referer:
        parsed = urlparse(referer)
        if parsed.path.startswith("/purchases"):
            if parsed.query:
                return f"{parsed.path}?{parsed.query}"
            return parsed.path
    return "/purchases"


def register_purchases_routes(
    app: Any, templates: Any, *, db_path: Path | str
) -> None:
    """Register the purchase price pages."""

    def _purchases_context(
        *,
        error: str = "",
        form_values: dict[str, str] | None = None,
        item_filter: str = "",
        store_filter: str = "",
    ) -> dict[str, Any]:
        values = _empty_form_values()
        if form_values:
            values.update(form_values)

        with open_store(db_path) as store:
            conn = store._conn
            purchases = list_purchases(
                conn,
                item=_collapse(item_filter) or None,
                store=_collapse(store_filter) or None,
                limit=200,
            )
            rows = [_enrich_purchase(purchase) for purchase in purchases]
            known_item_values = known_items(conn)
            known_store_values = known_stores(conn)

        return {
            "purchases": rows,
            "purchase_rows": rows,
            "known_items": known_item_values,
            "known_stores": known_store_values,
            "today": date.today().isoformat(),
            "error": error,
            "form_item": values.get("item", ""),
            "form_store": values.get("store", ""),
            "form_bought_on": values.get("bought_on", ""),
            "form_date": values.get("bought_on", ""),
            "form_price": values.get("price", ""),
            "form_quantity": values.get("quantity", "1"),
            "form_size_amount": values.get("size_amount", ""),
            "form_size_unit": values.get("size_unit", ""),
            "form_upc": values.get("upc", ""),
            "form_note": values.get("note", ""),
            "item_filter": item_filter,
            "filter_item": item_filter,
            "store_filter": store_filter,
            "filter_store": store_filter,
            "unit_options": _SIZE_UNITS,
            "size_units": _SIZE_UNITS,
            "csrf_token": getattr(app.state, "csrf_token", ""),
        }

    @app.get("/purchases", response_class=HTMLResponse)
    def purchases_page(request: Request) -> HTMLResponse:
        item_filter = request.query_params.get("item", "") or ""
        store_filter = request.query_params.get("store", "") or ""
        return templates.TemplateResponse(
            request,
            "purchases.html",
            _purchases_context(
                item_filter=item_filter, store_filter=store_filter
            ),
        )

    @app.post("/purchases/add", response_class=HTMLResponse)
    async def purchases_add(request: Request) -> Any:
        form = await request.form()
        item = _form_text(form, "item", "name", "item_name")
        store = _form_text(form, "store", "store_name")
        bought_on = _form_text(
            form,
            "bought_on",
            "date",
            "purchased_on",
            "purchase_date",
            default=date.today().isoformat(),
        )
        price = _form_text(form, "price", "cost")
        if not price:
            raw_cents = _form_text(form, "price_cents")
            if raw_cents:
                try:
                    price = f"{int(raw_cents) / 100:.2f}"
                except (TypeError, ValueError):
                    price = raw_cents
        quantity = _form_text(form, "quantity", "qty", default="1")
        size_amount = _form_text(form, "size_amount", "size", "amount")
        size_unit = _form_text(form, "size_unit", "unit", "size_units")
        upc = _form_text(form, "upc")
        note = _form_text(form, "note", "notes")

        form_values = {
            "item": item,
            "store": store,
            "bought_on": bought_on,
            "price": price,
            "quantity": quantity,
            "size_amount": size_amount,
            "size_unit": size_unit,
            "upc": upc,
            "note": note,
        }

        try:
            with open_store(db_path) as store_conn:
                add_purchase(
                    store_conn._conn,
                    item=item,
                    price=price,
                    bought_on=bought_on,
                    store=store,
                    quantity=quantity,
                    size_amount=size_amount or None,
                    size_unit=size_unit,
                    upc=upc,
                    note=note,
                )
                if store:
                    try:
                        store_conn.set_setting("last_purchase_store", store)
                    except Exception:
                        pass
        except ValueError as exc:
            return templates.TemplateResponse(
                request,
                "purchases.html",
                _purchases_context(error=str(exc), form_values=form_values),
                status_code=400,
            )

        return RedirectResponse(url="/purchases", status_code=303)

    @app.post("/purchases/delete")
    async def purchases_delete(request: Request) -> RedirectResponse:
        form = await request.form()
        raw_id = _form_text(form, "id", "purchase_id")
        if not raw_id:
            raw_id = (request.query_params.get("id", "") or "").strip()
        try:
            purchase_id = int(raw_id)
        except (TypeError, ValueError):
            return RedirectResponse(url=_back_url(request), status_code=303)

        with open_store(db_path) as store:
            delete_purchase(store._conn, purchase_id)
        return RedirectResponse(url=_back_url(request), status_code=303)

    @app.get("/purchases.csv")
    def purchases_csv(request: Request) -> Response:
        item_filter = request.query_params.get("item", "") or ""
        store_filter = request.query_params.get("store", "") or ""
        with open_store(db_path) as store:
            purchases = list_purchases(
                store._conn,
                item=_collapse(item_filter) or None,
                store=_collapse(store_filter) or None,
                limit=100000,
            )
        csv_text = to_csv(purchases)
        return Response(
            content=csv_text,
            status_code=200,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="purchases.csv"',
            },
        )

    @app.get("/purchases/item", response_class=HTMLResponse)
    def purchase_item_page(request: Request) -> HTMLResponse:
        name_value = request.query_params.get("name", "") or ""
        if not name_value.strip():
            name_value = request.query_params.get("item", "") or ""
        requested_name = name_value.strip()

        with open_store(db_path) as store:
            conn = store._conn
            known_item_values = known_items(conn)
            target_key = item_key(requested_name) if requested_name else ""
            display_name = next(
                (
                    value
                    for value in known_item_values
                    if item_key(value) == target_key
                ),
                requested_name or "Unknown item",
            )
            if requested_name:
                item_purchases = list_purchases(
                    conn, item=requested_name, limit=100000
                )
                history = price_history(conn, requested_name)
                comparison = store_comparison(conn, requested_name)
            else:
                item_purchases = []
                history = []
                comparison = []

        points_with_values = [
            point for point in history if point.value is not None
        ]
        first_point = points_with_values[0] if points_with_values else None
        latest_point = points_with_values[-1] if points_with_values else None
        lowest_point = (
            min(points_with_values, key=lambda point: float(point.value or 0.0))
            if points_with_values
            else None
        )
        highest_point = (
            max(points_with_values, key=lambda point: float(point.value or 0.0))
            if points_with_values
            else None
        )

        change_percent: float | None = None
        if (
            first_point is not None
            and latest_point is not None
            and first_point.value
        ):
            change_percent = (
                float(latest_point.value) - float(first_point.value)
            ) / float(first_point.value) * 100.0

        chart_series = _build_chart_series(history)
        chart_title = f"Unit price history for {display_name}"
        if points_with_values and lowest_point is not None and highest_point is not None:
            store_names = ", ".join(series["store"] for series in chart_series)
            chart_desc = (
                f"Line chart of unit price over time for {display_name}. "
                f"Lowest unit price {_format_unit_value(float(lowest_point.value or 0.0), lowest_point.label)}, "
                f"highest unit price {_format_unit_value(float(highest_point.value or 0.0), highest_point.label)}. "
                f"One line per store: {store_names}."
            )
        else:
            chart_desc = (
                f"Line chart of unit price over time for {display_name}. "
                "No unit prices are available yet."
            )

        chronological_purchases = list(reversed(item_purchases))
        rows = [_enrich_purchase(purchase) for purchase in chronological_purchases]

        comparison_rows: list[dict[str, Any]] = []
        for index, stat in enumerate(comparison):
            comparison_rows.append(
                {
                    "stat": stat,
                    "store": stat.store,
                    "count": stat.count,
                    "purchases": stat.count,
                    "latest_value": stat.latest_value,
                    "average_value": stat.average_value,
                    "label": stat.label,
                    "latest_display": _format_unit_value(
                        stat.latest_value, stat.label
                    ),
                    "average_display": _format_unit_value(
                        stat.average_value, stat.label
                    ),
                    "is_cheapest": index == 0,
                }
            )

        cheapest_store = comparison_rows[0]["store"] if comparison_rows else ""
        next_store = (
            comparison_rows[1]["store"] if len(comparison_rows) > 1 else ""
        )
        cheaper_percent_value: float | None = None
        if len(comparison) > 1:
            cheaper_percent_value = _cheaper_percent(
                comparison[0].average_value, comparison[1].average_value
            )
        cheaper_percent = _format_percent(cheaper_percent_value)
        cheaper_text = (
            f"{cheaper_percent} cheaper than {next_store}"
            if next_store and cheaper_percent_value is not None
            else ""
        )

        context = {
            "item_name": display_name,
            "requested_name": requested_name,
            "name": display_name,
            "purchases": rows,
            "purchase_rows": rows,
            "history": history,
            "price_points": history,
            "purchase_count": len(item_purchases),
            "count": len(item_purchases),
            "first_unit_price": (
                _format_unit_value(float(first_point.value or 0.0), first_point.label)
                if first_point is not None
                else "—"
            ),
            "latest_unit_price": (
                _format_unit_value(
                    float(latest_point.value or 0.0), latest_point.label
                )
                if latest_point is not None
                else "—"
            ),
            "lowest_unit_price": (
                _format_unit_value(
                    float(lowest_point.value or 0.0), lowest_point.label
                )
                if lowest_point is not None
                else "—"
            ),
            "highest_unit_price": (
                _format_unit_value(
                    float(highest_point.value or 0.0), highest_point.label
                )
                if highest_point is not None
                else "—"
            ),
            "change_percent": _format_percent(change_percent, signed=True),
            "change_display": _format_percent(change_percent, signed=True),
            "chart_series": chart_series,
            "series": chart_series,
            "chart_title": chart_title,
            "chart_desc": chart_desc,
            "chart_width": _CHART_WIDTH,
            "chart_height": _CHART_HEIGHT,
            "chart_min_date": (
                min(point.date for point in points_with_values)
                if points_with_values
                else None
            ),
            "chart_max_date": (
                max(point.date for point in points_with_values)
                if points_with_values
                else None
            ),
            "store_comparison": comparison_rows,
            "comparison": comparison_rows,
            "comparison_stats": comparison_rows,
            "cheapest_store": cheapest_store,
            "next_store": next_store,
            "cheaper_percent": cheaper_percent,
            "cheaper_text": cheaper_text,
            "csrf_token": getattr(app.state, "csrf_token", ""),
        }
        return templates.TemplateResponse(
            request, "purchase_item.html", context
        )

    @app.get("/purchases/stores", response_class=HTMLResponse)
    def purchase_stores_page(request: Request) -> HTMLResponse:
        with open_store(db_path) as store:
            conn = store._conn
            all_purchases = list_purchases(conn, limit=100000)
            known_item_values = known_items(conn)

            aggregates: dict[str, dict[str, Any]] = {}
            for purchase in all_purchases:
                collapsed_store = _collapse(purchase.store)
                key = collapsed_store.casefold()
                entry = aggregates.setdefault(
                    key,
                    {
                        "store": collapsed_store or "(no store)",
                        "count": 0,
                        "total_cents": 0,
                    },
                )
                entry["count"] += 1
                entry["total_cents"] += purchase.price_cents

            store_rows = sorted(
                aggregates.values(),
                key=lambda entry: (
                    entry["store"] == "(no store)",
                    str(entry["store"]).casefold(),
                    str(entry["store"]),
                ),
            )
            for entry in store_rows:
                entry["name"] = entry["store"]
                entry["purchases"] = entry["count"]
                entry["purchase_count"] = entry["count"]
                entry["total_display"] = _money_cents(entry["total_cents"])
                entry["total_spent"] = entry["total_display"]
                entry["total"] = entry["total_display"]

            multi_store_items: list[dict[str, Any]] = []
            for known_item in known_item_values:
                stats = store_comparison(conn, known_item)
                distinct_stores = {
                    _collapse(stat.store).casefold() for stat in stats
                }
                if len(distinct_stores) < 2 or len(stats) < 2:
                    continue
                cheapest = stats[0]
                most_expensive = stats[-1]
                cheaper_value = _cheaper_percent(
                    cheapest.average_value, most_expensive.average_value
                )
                if cheapest.average_value:
                    more_value = (
                        most_expensive.average_value - cheapest.average_value
                    ) / cheapest.average_value * 100.0
                else:
                    more_value = None
                cheaper_display = _format_percent(cheaper_value)
                more_display = _format_percent(more_value)
                multi_store_items.append(
                    {
                        "item": known_item,
                        "name": known_item,
                        "item_url": (
                            f"/purchases/item?name={quote_plus(known_item)}"
                        ),
                        "cheapest_store": cheapest.store,
                        "most_expensive_store": most_expensive.store,
                        "cheapest_display": _format_unit_value(
                            cheapest.average_value, cheapest.label
                        ),
                        "most_expensive_display": _format_unit_value(
                            most_expensive.average_value,
                            most_expensive.label,
                        ),
                        "percent_difference": cheaper_display,
                        "percent_display": cheaper_display,
                        "cheaper_percent": cheaper_display,
                        "more_expensive_percent": more_display,
                        "difference_text": (
                            f"{cheaper_display} cheaper than "
                            f"{most_expensive.store} ({more_display} more "
                            f"expensive than {cheapest.store}; "
                            f"{cheaper_display} difference to the most expensive)"
                        ),
                        "stats": stats,
                    }
                )

            context = {
                "stores": store_rows,
                "store_rows": store_rows,
                "store_overview": store_rows,
                "multi_store_items": multi_store_items,
                "multi_items": multi_store_items,
                "items": multi_store_items,
                "csrf_token": getattr(app.state, "csrf_token", ""),
            }

        return templates.TemplateResponse(
            request, "purchase_stores.html", context
        )
