"""Download routes for PDF and PNG renders of the print views."""

from __future__ import annotations

import inspect
import re
import threading
from urllib.parse import urlencode

from fastapi import Request
from fastapi.responses import PlainTextResponse, Response
from starlette.concurrency import run_in_threadpool

from recipeinator import render as render_mod

__all__ = ["register_render_routes"]


def _safe_name_part(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", value or "")
    return cleaned.strip("-") or "recipe"


def register_render_routes(
    app,
    print_view=None,
    browser=None,
    runner=None,
    timeout=render_mod.DEFAULT_TIMEOUT,
    **kwargs,
):
    """Register the print download route on ``app``.

    ``print_view`` is the existing print endpoint function.  It is called
    with a sub-request whose query string is replaced by the download
    parameters (minus ``format``) plus ``render=<format>``.
    """
    if print_view is None:
        print_view = kwargs.pop("print_recipe", None)
    if browser is None:
        browser = kwargs.pop("browser_path", None)
    if runner is None:
        runner = kwargs.pop("render_runner", None)
    if "render_timeout" in kwargs:
        timeout = kwargs.pop("render_timeout")

    semaphore = threading.BoundedSemaphore(2)

    @app.get("/recipes/{recipe_id}/print/download")
    async def download_print(request: Request, recipe_id: str) -> Response:
        sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
        if sec_fetch_site == "cross-site":
            return PlainTextResponse(
                "Cross-site downloads are not allowed.", status_code=403
            )

        fmt = (request.query_params.get("format") or "").strip()
        if fmt not in render_mod.FORMATS:
            return PlainTextResponse(
                "Invalid format; expected 'pdf' or 'png'.", status_code=400
            )

        if print_view is None:
            return PlainTextResponse(
                "The print view is unavailable.", status_code=500
            )

        sub_params = [
            (key, value)
            for key, value in request.query_params.multi_items()
            if key not in ("format", "render")
        ]
        sub_params.append(("render", fmt))
        sub_scope = dict(request.scope)
        sub_scope["query_string"] = urlencode(sub_params).encode("utf-8")
        sub_request = Request(sub_scope)

        result = print_view(sub_request, recipe_id)
        if inspect.isawaitable(result):
            result = await result

        if getattr(result, "status_code", 200) != 200:
            return result

        if isinstance(result, (bytes, bytearray)):
            html = bytes(result).decode("utf-8", "replace")
        elif isinstance(result, str):
            html = result
        else:
            body = getattr(result, "body", b"") or b""
            if not body:
                render_method = getattr(result, "render", None)
                if callable(render_method):
                    try:
                        rendered = render_method()
                        if inspect.isawaitable(rendered):
                            await rendered
                    except Exception:
                        pass
                    body = getattr(result, "body", b"") or b""
            if isinstance(body, bytes):
                html = body.decode("utf-8", "replace")
            else:
                html = str(body)

        res_headers = getattr(result, "headers", None) or {}
        raw_size = (request.query_params.get("size") or "").strip()
        size = (
            raw_size
            or (res_headers.get("x-print-size") or "").strip()
            or "full"
        )
        raw_style = (request.query_params.get("style") or "").strip()
        style = (
            (res_headers.get("x-print-style") or "").strip()
            or raw_style
            or "plain"
        )
        scaled = bool(
            (request.query_params.get("scale") or "").strip()
            or (request.query_params.get("servings") or "").strip()
        )

        try:
            found_browser = render_mod.find_browser(browser)
        except render_mod.RenderError as exc:
            message = str(exc) or "No Chrome, Chromium, or Edge browser was found."
            return PlainTextResponse(message, status_code=503)

        if not semaphore.acquire(blocking=False):
            return PlainTextResponse(
                "The renderer is busy, try again in a moment.", status_code=429
            )
        try:
            data = await run_in_threadpool(
                render_mod.render_html,
                html,
                fmt=fmt,
                size=size,
                browser=found_browser,
                timeout=timeout,
                runner=runner,
            )
        except render_mod.RenderTimeout as exc:
            return PlainTextResponse(
                str(exc) or "The browser did not finish in time.", status_code=504
            )
        except render_mod.RenderError as exc:
            return PlainTextResponse(
                str(exc) or "Rendering failed.", status_code=502
            )
        except ValueError as exc:
            return PlainTextResponse(str(exc), status_code=400)
        finally:
            semaphore.release()

        filename = (
            f"{_safe_name_part(recipe_id)}-{_safe_name_part(size)}"
            f"-{_safe_name_part(style)}{'-scaled' if scaled else ''}.{fmt}"
        )
        return Response(
            content=data,
            media_type="application/pdf" if fmt == "pdf" else "image/png",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    return download_print
