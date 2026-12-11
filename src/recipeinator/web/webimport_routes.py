"""Routes for importing a recipe from a web page."""

from __future__ import annotations

import inspect
import os
import re
import secrets
import tempfile
from dataclasses import replace as _dataclass_replace
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from recipeinator import webimport
from recipeinator.ai_providers import ProviderConfig, default_supplier_factory, host_kind, provider_host
from recipeinator.aisettings import ById, awake_map, pick
from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import slug_id
from recipeinator.store import open_store

__all__ = ["register_webimport_routes", "READ_PAGE"]

# Pages fetched with no recipe markup, kept while the cook chooses what to do with the text.
_PAGE_STASH_LIMIT = 6
_NO_RECIPE = "NO RECIPE"
READ_PAGE = (
    "Find the single recipe in this web page text and copy it exactly. Copy every word and number as written, "
    "including amounts and units; never invent, convert, correct or guess an amount. Ignore menus, links, comments "
    "and copyright lines. Reply as plain text: the recipe title on the first line. Right after the title, only "
    "when the page states them: a line 'Servings: N' with the servings or yield as written, and a line "
    "'From: <author>' with the person the recipe is credited to; never invent either. Then a line 'Ingredients' "
    "with one ingredient per line, then a line 'Instructions' with one step per line. Put any notes at the end. "
    f"If there is no recipe in the text, reply exactly {_NO_RECIPE}. Reply with the text only."
)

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


def _as_web_page(markdown: str, url: str) -> str:
    """The converted recipe marked as from the web page at url: Source type Website, Source, Capture type."""
    markdown = markdown.replace("from a .txt file", "from a web page")
    try:
        recipe = parse_markdown(markdown)
    except ValueError:
        return markdown
    recipe.info["Source type"] = "Website"
    if url:
        recipe.info["Source"] = url
        recipe.info.setdefault("Source relation", "Based on")
    recipe.info["Capture type"] = "Web page"
    try:
        return render_markdown(recipe)
    except ValueError:
        return markdown


def _converted(text: str, taken: set[str]) -> tuple[str, str]:
    """The first recipe the rule-based converter finds in text, and why not when it finds none."""
    from recipeinator.pipeline import process_file_all
    from recipeinator.plugins.registry import discover

    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "web page.txt"
        source.write_text(text, encoding="utf-8")
        # No AI here: the reader computer has already answered, and nothing else leaves this computer.
        results = process_file_all(source, discover(), None, taken, date.today().isoformat())
    found = [markdown for _, markdown in results if markdown]
    detail = "; ".join(dict.fromkeys(outcome.detail for outcome, md in results if not md and outcome.detail))
    return (found[0] if found else ""), detail


def register_webimport_routes(
    app: Any,
    templates: Any,
    *,
    db_path: Path | str,
    importer=None,
    providers: Any = (),
    supplier_factory: Any = None,
) -> None:
    """Register the web-page import pages."""
    factory = supplier_factory or default_supplier_factory
    by_id = ById(providers)
    pages: dict[str, dict[str, str]] = {}

    def kind(provider: ProviderConfig) -> str:
        return host_kind(provider_host(provider))

    def reader_options() -> list[dict[str, Any]]:
        from recipeinator.web.photo_routes import _WHERE

        awake = awake_map(list(providers))
        return [
            {"id": p.id, "label": f"{p.label} ({_WHERE[kind(p)]})", "kind": kind(p), "awake": awake.get(p.id, True)}
            for p in sorted(providers, key=lambda p: kind(p) != "local")
        ]

    def default_reader() -> ProviderConfig | None:
        """Like the photo import: a model on this computer; else the last one used, or the first awake on your
        network. A model online is only used when chosen."""
        from recipeinator.web.photo_routes import _LAST_READER_KEY

        local = [p for p in providers if kind(p) == "local"]
        if local:
            return local[0]
        with open_store(db_path) as store:
            last = store.get_setting(_LAST_READER_KEY) or ""
        return pick([p for p in providers if kind(p) != "internet"], last)

    def keep_page(url: str, title: str, text: str) -> str:
        token = secrets.token_urlsafe(16)
        pages[token] = {"url": url, "title": title, "text": text[: webimport.MAX_PAGE_TEXT]}
        while len(pages) > _PAGE_STASH_LIMIT:
            pages.pop(next(iter(pages)))
        return token

    def choice_page(request: Request, token: str, *, selected: str = "", **extra: Any) -> HTMLResponse:
        found = pages[token]
        if not selected:
            ready = default_reader()
            selected = ready.id if ready else ""
        context = _context(request, url=found["url"], title=found["title"])
        context.update({
            "fallback": True, "page_token": token, "page_title": found["title"], "page_url": found["url"],
            "readers": reader_options() if providers else [], "selected": selected,
            "no_reader": not providers or not selected, "warning": "", "warning_host": "",
            "page_text": "", "show_text": False,
        })
        context.update(extra)
        if "problems" in extra:
            context["problems"] = _problem_texts(extra["problems"])
        return templates.TemplateResponse(request, "webimport.html", context)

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
        text = (result.get("page_text") if isinstance(result, dict) else getattr(result, "page_text", "")) or ""
        if (ok is False or not markdown_text.strip()) and str(text).strip():
            # No recipe markup, but the page has text: offer to read it rather than stop here.
            if isinstance(result, dict):
                page_title, page_url = result.get("page_title", ""), result.get("page_url", "")
            else:
                page_title, page_url = getattr(result, "page_title", ""), getattr(result, "page_url", "")
            token = keep_page(str(page_url or url), str(page_title or ""), str(text))
            return choice_page(request, token)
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

    @app.post("/import/web/text", response_class=HTMLResponse)
    async def web_import_text(request: Request) -> HTMLResponse:
        """The no-markup fallback: show the page text, or have the reader computer pick the recipe out of it."""
        from recipeinator.web.photo_routes import _HOSTS_KEY, _LAST_READER_KEY, _ONE_AT_A_TIME, why

        form = await request.form()
        token = str(form.get("page_token") or "")
        if token not in pages:
            return templates.TemplateResponse(
                request, "webimport.html",
                _context(request, problems=["That page is no longer ready. Fetch it again."]),
            )
        found = pages[token]
        if form.get("action") != "ai":
            return choice_page(request, token, show_text=True, page_text=found["text"])

        explicit = str(form.get("reader") or "")
        provider = by_id.get(explicit) if explicit else default_reader()
        if provider is None:
            if explicit:
                return choice_page(request, token, problems=["Choose a reader computer."])
            return choice_page(
                request, token,
                problems=["No reader computer is awake. Wake one and try again, or use Show me the page text."],
            )
        if kind(provider) == "internet":
            host = provider_host(provider)
            with open_store(db_path) as store:
                remembered = (store.get_setting(_HOSTS_KEY) or "").split()
            if host not in remembered and form.get("confirm_cloud") != "1":
                return choice_page(
                    request, token, selected=provider.id, warning_host=host,
                    warning=f"This sends the text of that public page to {host}, which is not this computer. "
                    "Approve to continue.",
                )
            if form.get("remember") == "1" and host not in remembered:
                with open_store(db_path) as store:
                    store.set_setting(_HOSTS_KEY, " ".join([*remembered, host]))
        api_key = None
        if provider.api_key_env:
            api_key = os.environ.get(provider.api_key_env)
            if not api_key:
                return choice_page(
                    request, token, selected=provider.id,
                    problems=[f"{provider.api_key_env} is not set, so nothing was sent."],
                )

        # Only the fetched page's visible text and its address go to the reader computer.
        prompt = f"{READ_PAGE}\n\nWeb page address: {found['url']}\n\nWeb page text:\n{found['text'][: webimport.MAX_PAGE_TEXT]}"

        def ask() -> str:
            with _ONE_AT_A_TIME:
                reply = factory(provider, api_key).complete(prompt)
            lines = [line for line in str(reply).strip().splitlines() if not line.startswith("```")]
            return "\n".join(lines).strip()

        try:
            reply = await run_in_threadpool(ask)
        except Exception as exc:
            return choice_page(
                request, token, selected=provider.id,
                problems=[f"The page text could not be read: {why(exc)}. You can still use Show me the page text."],
            )
        if not reply or reply.strip().strip(".").upper() == _NO_RECIPE:
            return choice_page(
                request, token, selected=provider.id,
                problems=["The reader found no recipe in that page's text. You can look for yourself with Show me "
                          "the page text."],
            )
        with open_store(db_path) as store:
            taken = {row.recipe_id for row in store.list_recipes()}
        markdown, detail = await run_in_threadpool(_converted, reply, taken)
        if not markdown:
            reason = f" ({detail})" if detail else ""
            return choice_page(
                request, token, selected=provider.id, show_text=True, page_text=reply,
                problems=[f"The reader's answer could not be turned into a recipe{reason}. Its text is below."],
            )
        with open_store(db_path) as store:
            store.set_setting(_LAST_READER_KEY, provider.id)
        markdown = _as_web_page(markdown, found["url"])
        pages.pop(token, None)
        return templates.TemplateResponse(
            request, "webimport.html",
            _context(
                request, markdown=markdown, title=_extract_title(markdown, found["title"]), url=found["url"],
                duplicate_id=_existing_id(markdown), show_review=True,
            ),
        )
