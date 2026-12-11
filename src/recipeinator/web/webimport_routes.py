"""Routes for importing a recipe from a web page."""

from __future__ import annotations

import inspect
import re
from dataclasses import replace as _dataclass_replace
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from recipeinator import webimport
from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import slug_id
from recipeinator.store import open_store

__all__ = ["register_webimport_routes"]

_ID_LINE_RE = webimport._ID_LINE_RE
_TABLE_ID_RE = webimport._TABLE_ID_RE
_rename_markdown = webimport.rename_markdown
_store_has_id = webimport.store_has_id
_next_available_id = webimport.next_available_id

_HEADING_RE = re.compile(r"^#[ \t]+(.+?)[ \t]*$", re.MULTILINE)


def _slug(text: Any) -> str:
    cleaned = " ".join(str(text or "").split()).strip(" #")
    if not cleaned:
        return ""
    try:
        return str(slug_id(cleaned, set()))
    except Exception:
        return re.sub(r"[^a-z0-9]+", "-", cleaned.casefold()).strip("-")


def _parsed_recipe(markdown: str) -> Any:
    try:
        return parse_markdown(markdown)
    except Exception:
        return None


def _extract_id(markdown: str) -> str:
    if not markdown:
        return ""
    match = _TABLE_ID_RE.search(markdown) or _ID_LINE_RE.search(markdown)
    if match:
        return match.group("value")
    recipe = _parsed_recipe(markdown)
    if recipe is not None:
        recipe_id = getattr(recipe, "recipe_id", None)
        if isinstance(recipe_id, str) and recipe_id.strip():
            return recipe_id.strip()
        recipe_id = getattr(recipe, "id", None)
        if isinstance(recipe_id, str) and recipe_id.strip():
            return recipe_id.strip()
    return _slug(_extract_title(markdown))


def _extract_title(markdown: str, fallback: str = "") -> str:
    match = _HEADING_RE.search(markdown or "")
    if match:
        title = match.group(1).strip().rstrip("#").strip().strip("*`").strip()
        if title:
            return title
    recipe = _parsed_recipe(markdown) if markdown else None
    title = getattr(recipe, "title", None) if recipe is not None else None
    if isinstance(title, str) and title.strip():
        return title.strip()
    return fallback


def _problem_texts(value: Any, depth: int = 0) -> list[str]:
    if depth > 6 or value is None:
        return []
    if isinstance(value, bool):
        return [] if value else ["That recipe is not valid."]
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, (int, float)):
        return []
    if isinstance(value, dict):
        for key in ("message", "problem", "detail", "error", "text", "msg", "description"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return [candidate.strip()]
        texts: list[str] = []
        for item in value.values():
            texts.extend(_problem_texts(item, depth + 1))
        if texts:
            return texts
        for key in ("code", "name", "type"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return [candidate.strip()]
        return []
    if isinstance(value, (list, tuple, set, frozenset)):
        texts = []
        for item in value:
            texts.extend(_problem_texts(item, depth + 1))
        return texts
    for attr in ("problems", "errors", "issues", "messages"):
        nested = getattr(value, attr, None)
        if nested is not None:
            texts = _problem_texts(nested, depth + 1)
            if texts:
                return texts
    for attr in ("message", "problem", "detail", "error", "text", "msg", "description"):
        candidate = getattr(value, attr, None)
        if isinstance(candidate, str) and candidate.strip():
            return [candidate.strip()]
    if isinstance(value, BaseException):
        text = str(value).strip()
        return [text] if text else []
    return []


def _exception_problems(exc: Exception) -> list[str]:
    for attr in ("problems", "errors", "issues"):
        if hasattr(exc, attr):
            texts = _problem_texts(getattr(exc, attr))
            if texts:
                return texts
    return _problem_texts(str(exc)) or ["That recipe could not be saved."]


def _result_problems(result: Any) -> list[str]:
    """``Store.add_markdown`` returns a list of Problem; empty means saved."""
    return [str(problem.message) for problem in result or []]


def _result_id(result: Any) -> str:
    if isinstance(result, bool):
        return ""
    if isinstance(result, str):
        text = result.strip()
        return text if text and " " not in text and "\n" not in text else ""
    if isinstance(result, (list, tuple)) and result:
        return _result_id(result[0])
    recipe_id = getattr(result, "recipe_id", None)
    if isinstance(recipe_id, str) and recipe_id.strip():
        return recipe_id.strip()
    recipe_id = getattr(result, "id", None)
    if isinstance(recipe_id, str) and recipe_id.strip():
        return recipe_id.strip()
    return ""


def register_webimport_routes(
    app: Any, templates: Any, *, db_path: Path | str, importer=None
) -> None:
    """Register the web-page import pages."""

    def _context(
        request: Request,
        *,
        problems: Any = (),
        markdown: str = "",
        title: str = "",
        url: str = "",
        duplicate_id: str = "",
        show_review: bool = False,
    ) -> dict[str, Any]:
        return {
            "csrf_token": getattr(app.state, "csrf_token", ""),
            "problems": _problem_texts(problems),
            "markdown": markdown,
            "title": title,
            "recipe_title": title,
            "url": url,
            "entered_url": url,
            "duplicate_id": duplicate_id,
            "existing_id": duplicate_id,
            "is_duplicate": bool(duplicate_id),
            "show_review": show_review,
            "review": show_review,
        }

    def _existing_id(markdown: str) -> str:
        recipe_id = _extract_id(markdown)
        if not recipe_id:
            return ""
        try:
            with open_store(db_path) as store:
                return recipe_id if _store_has_id(store, recipe_id) else ""
        except Exception:
            return ""

    @app.get("/import/web", response_class=HTMLResponse)
    def web_import_page(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request, "webimport.html", _context(request)
        )

    @app.post("/import/web", response_class=HTMLResponse)
    async def web_import_fetch(request: Request) -> HTMLResponse:
        form = await request.form()
        url = str(form.get("url") or "").strip()
        fetch = importer if importer is not None else webimport.import_url
        try:
            if inspect.iscoroutinefunction(fetch):
                result = await fetch(url)
            else:
                result = await run_in_threadpool(fetch, url)
        except Exception as exc:
            return templates.TemplateResponse(
                request,
                "webimport.html",
                _context(request, problems=_exception_problems(exc), url=url),
                status_code=200,
            )
        if isinstance(result, dict):
            ok = result.get("ok")
            markdown = result.get("markdown", "")
            title = result.get("title", "")
            problems = result.get("problems", ())
        else:
            ok = getattr(result, "ok", None)
            markdown = getattr(result, "markdown", "")
            title = getattr(result, "title", "")
            problems = getattr(result, "problems", ())
        markdown_text = "" if markdown is None else str(markdown)
        problem_list = _problem_texts(problems)
        if ok is False or not markdown_text.strip():
            if not problem_list:
                problem_list = ["That recipe could not be imported."]
            return templates.TemplateResponse(
                request,
                "webimport.html",
                _context(request, problems=problem_list, url=url),
                status_code=200,
            )
        title_text = str(title or "").strip() or _extract_title(markdown_text)
        return templates.TemplateResponse(
            request,
            "webimport.html",
            _context(
                request,
                problems=problem_list,
                markdown=markdown_text,
                title=title_text,
                url=url,
                duplicate_id=_existing_id(markdown_text),
                show_review=True,
            ),
            status_code=200,
        )

    @app.post("/import/web/save")
    async def web_import_save(request: Request) -> Any:
        form = await request.form()
        markdown = str(form.get("markdown") or "")
        recipe_id = _extract_id(markdown)
        title = _extract_title(markdown)
        final_markdown = markdown
        final_id = recipe_id
        duplicate_id = ""
        result = None
        problems: list[str] = []
        if not markdown.strip() or not recipe_id:
            return templates.TemplateResponse(
                request,
                "webimport.html",
                _context(
                    request,
                    problems=["That recipe is not valid."],
                    markdown=markdown,
                    title=title,
                    show_review=True,
                ),
                status_code=200,
            )
        try:
            with open_store(db_path) as store:
                if recipe_id and _store_has_id(store, recipe_id):
                    duplicate_id = recipe_id
                    final_id = _next_available_id(store, recipe_id)
                    final_markdown = _rename_markdown(markdown, final_id)
                result = store.add_markdown(final_markdown)
                problems = _result_problems(result)
        except Exception as exc:
            problems = _exception_problems(exc)
        if problems:
            if not duplicate_id:
                duplicate_id = _existing_id(markdown)
            return templates.TemplateResponse(
                request,
                "webimport.html",
                _context(
                    request,
                    problems=problems,
                    markdown=markdown,
                    title=title,
                    duplicate_id=duplicate_id,
                    show_review=True,
                ),
                status_code=200,
            )
        redirect_id = _result_id(result) or final_id or _extract_id(final_markdown)
        return RedirectResponse(url=f"/recipes/{redirect_id}", status_code=303)
