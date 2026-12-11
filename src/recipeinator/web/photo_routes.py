"""Import recipes from files (photos, Word, PDF, RTF, text): convert, review, then save."""

from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import threading
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from recipeinator import cookbooks as books
from recipeinator import media
from recipeinator.categories import with_inferred_category
from recipeinator.methods import with_guessed_methods
from recipeinator.conversion import with_capture_type
from recipeinator.aisettings import ById, awake_map, pick
from recipeinator.ai_providers import (
    ProviderConfig,
    default_supplier_factory,
    host_kind,
    provider_host,
)
from recipeinator.otherapps import paprika_to_text
from recipeinator.pipeline import process_file_all
from recipeinator.plugins.converters.image_ocr import ImageOcr, find_tesseract
from recipeinator.plugins.registry import discover
from recipeinator.store import open_store
from recipeinator.web.webimport_routes import _extract_id, _next_available_id, _rename_markdown

OCR = "ocr"
IMAGES = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic")
DOCUMENTS = (".txt", ".md", ".doc", ".docx", ".rtf", ".odt", ".pdf", ".html", ".htm", ".paprikarecipes")
ACCEPT = ",".join(IMAGES + DOCUMENTS)
MAX_FILES = 20
# One photo at a time: parallel reads on one computer all slow down and all time out.
_ONE_AT_A_TIME = threading.Lock()
_WHERE = {"local": "on this computer", "network": "on your network", "internet": "online"}
_HOSTS_KEY = "photo_cloud_hosts"
_LAST_READER_KEY = "photo_last_reader"
# Files already uploaded while the person chooses a reader or approves a host: kept here, so nothing is picked twice.
_STASH_LIMIT = 6
# The tagging table shows at most this many lines of the first page.
MAX_LAYOUT_LINES = 120
TRANSCRIBE = (
    "Transcribe the recipe in this photo as plain text. Copy every word and number exactly as written, "
    "including amounts and units; never convert, correct or guess. Put the title on the first line. Right after "
    "the title, only when the page shows them: a line 'Servings: N' with the servings or yield as written, and a "
    "line 'From: <name>' with the person or business the recipe is credited to, copied exactly; never invent "
    "either. Then a line 'Ingredients' with one ingredient per line, then a line 'Instructions' with one step per "
    "line. Keep any other notes at the end. Mark anything unreadable as [unreadable]. Reply with the text only."
)


NO_COOKBOOK = {"choice": "", "title": "", "isbn": ""}


def cookbook_choice(form: Any, db_path: Path | str) -> tuple[dict[str, str], list[dict[str, Any]], str]:
    """The cookbook picked on a form, its saved rules, and a problem to show ('' when fine)."""
    choice = str(form.get("cookbook") or "").strip()
    if not choice:
        return NO_COOKBOOK, [], ""
    if choice == "new":
        title = " ".join(str(form.get("cookbook_title") or "").split())[: books.MAX_TITLE]
        state = {"choice": "new", "title": title, "isbn": str(form.get("cookbook_isbn") or "").strip()[:20]}
        if not title:
            return state, [], "Give the new cookbook a title."
        try:
            state["isbn"] = books.normalize_isbn(state["isbn"])
        except ValueError as exc:
            return state, [], str(exc)
        with open_store(db_path) as store:
            found = books.find_cookbook(store, title)
        return state, (found.rules if found else []), ""
    found = None
    if re.fullmatch(r"[0-9]{1,9}", choice):
        with open_store(db_path) as store:
            found = books.get_cookbook(store, int(choice))
    if found is None:
        return NO_COOKBOOK, [], "That cookbook is no longer here; choose another."
    return {"choice": str(found.id), "title": found.title, "isbn": found.isbn}, found.rules, ""


def converted_text(source: Path) -> str:
    """The plain text a document converter reads from a file, or '' when none can."""
    for converter in discover().converters_for(source.suffix.lower()):
        try:
            text = converter.convert(source)
        except Exception:
            continue
        if isinstance(text, str) and text.strip():
            return text
    return ""


def read_text(path: Path, provider: ProviderConfig | None, factory: Any, api_key: str | None) -> str:
    """Return the text of the photo from a vision model, or Tesseract when no provider is chosen."""
    if provider is None:
        return ImageOcr().convert(path)
    with _ONE_AT_A_TIME:
        reply = factory(provider, api_key).complete(TRANSCRIBE, images=[path])
    lines = [line for line in str(reply).strip().splitlines() if not line.startswith("```")]
    return "\n".join(lines).strip()


def why(exc: Exception) -> str:
    """A short plain reason; never the raw error, which can hold addresses."""
    text = str(exc).lower()
    if "timeout" in text:
        return "the model took too long to answer"
    if "insufficient system resources" in text or "out of memory" in text:
        return "the model needs more memory than is free (try a smaller one)"
    if "failed to load model" in text:
        return "the model could not be loaded"
    return "it could not be read (is the model or converter running?)"


def register_photo_routes(
    app: Any,
    templates: Any,
    *,
    db_path: Path | str,
    providers: tuple[ProviderConfig, ...] = (),
    supplier_factory: Any = None,
) -> None:
    """Register the photo import pages."""
    factory = supplier_factory or default_supplier_factory
    by_id = ById(providers)

    def kind(provider: ProviderConfig) -> str:
        return host_kind(provider_host(provider))

    def options() -> list[dict[str, Any]]:
        awake = awake_map(list(providers))
        found = [
            {"id": p.id, "label": f"{p.label} ({_WHERE[kind(p)]})", "kind": kind(p), "awake": awake.get(p.id, True)}
            for p in sorted(providers, key=lambda p: kind(p) != "local")
        ]
        basic = "Basic reader (on this computer)" if find_tesseract() else "Documents only (on this computer)"
        found.append({"id": OCR, "label": basic, "kind": "local", "awake": True})
        return found

    stash: dict[str, list[tuple[str, str, bytes]]] = {}

    def keep(files: list[tuple[str, str, bytes]]) -> str:
        token = secrets.token_urlsafe(16)
        stash[token] = files
        while len(stash) > _STASH_LIMIT:
            stash.pop(next(iter(stash)))
        return token

    def page(request: Request, status_code: int = 200, **context: Any) -> Any:
        with open_store(db_path) as store:
            known = books.list_cookbooks(store)
        base = {
            "upload_token": "", "kept_names": [],
            "csrf_token": app.state.csrf_token, "options": options(), "selected": "", "accept": ACCEPT,
            "problems": [], "warning": "", "warning_host": "", "items": [], "unread": [], "saved": [],
            "cookbooks": known, "cookbook": NO_COOKBOOK, "rules_json": "[]", "layout": None,
        }
        if not context.get("selected") and len(providers) > 1 and not any(kind(p) == "local" for p in providers):
            ready = pick([p for p in providers if kind(p) == "network"])
            context["selected"] = ready.id if ready else ""
        return templates.TemplateResponse(request, "photo.html", {**base, **context}, status_code=status_code)

    async def handle(request: Request, form: Any) -> Any:
        # Without an explicit choice, only a provider on this computer is used automatically.
        local = [o["id"] for o in options() if o["kind"] == "local"]
        explicit = str(form.get("reader") or "")
        choice = explicit or local[0]
        if not explicit and not local[1:] and providers:
            # No model on this computer: use the one used last time if it is awake, else the first awake one.
            with open_store(db_path) as store:
                last = store.get_setting(_LAST_READER_KEY) or ""
            ready = pick([p for p in providers if kind(p) != "internet"], last)
            if ready is not None:
                choice = ready.id
        if choice != OCR and choice not in by_id:
            return page(request, 400, problems=["Choose how to read the files."])
        files: list[tuple[str, str, bytes]] = []
        problems: list[str] = []
        token = str(form.get("upload_token") or "")
        if token in stash:
            files = stash[token]
        else:
            uploads = [u for u in [*form.getlist("photo"), *form.getlist("file")] if hasattr(u, "read")]
            for upload in uploads[:MAX_FILES]:
                name = Path(str(upload.filename or "")).name
                suffix = Path(name).suffix.lower()
                limit = 10 * 1024 * 1024 if suffix == ".paprikarecipes" else media.MAX_IMAGE_BYTES
                data = await upload.read(limit + 1)
                if suffix not in IMAGES + DOCUMENTS:
                    problems.append(f"{name or 'A file'}: this kind of file cannot be read.")
                elif not data or len(data) > limit:
                    problems.append(f"{name}: the file is empty or over 10 MB.")
                else:
                    stem = re.sub(r"[^\w .,'()&-]", " ", Path(name).stem).strip()[:80] or "recipe"
                    files.append((stem, suffix, data))
            if len(uploads) > MAX_FILES:
                problems.append(f"Only the first {MAX_FILES} files were read.")
        if not files:
            return page(request, 400, selected=choice, problems=problems or ["Choose a file to import."])
        cookbook, rules, wrong = cookbook_choice(form, db_path)
        if wrong:
            return page(
                request, 400, selected=choice, upload_token=keep(files), cookbook=cookbook,
                kept_names=[stem + suffix for stem, suffix, _ in files], problems=problems + [wrong],
            )
        if choice == OCR and not explicit and not local[1:] and len(options()) > 1 and any(f[1] in IMAGES for f in files):
            # Photos came in with no reader chosen and no computer awake: ask once, keeping the files.
            return page(
                request, selected="", upload_token=keep(files), cookbook=cookbook,
                kept_names=[stem + suffix for stem, suffix, _ in files],
                problems=problems + ["No computer with a reader is awake. Wake one, then choose it here, or use the basic reader."],
            )

        provider = by_id.get(choice)
        api_key = None
        if provider is not None and kind(provider) == "internet":
            host = provider_host(provider)
            with open_store(db_path) as store:
                remembered = (store.get_setting(_HOSTS_KEY) or "").split()
            if host not in remembered and form.get("confirm_cloud") != "1":
                return page(
                    request, selected=choice, warning_host=host, upload_token=keep(files), cookbook=cookbook,
                    kept_names=[stem + suffix for stem, suffix, _ in files],
                    warning=f"This sends the files to {host}, which is not this computer. Your files are ready; approve to continue.",
                )
            if form.get("remember") == "1" and host not in remembered:
                with open_store(db_path) as store:
                    store.set_setting(_HOSTS_KEY, " ".join([*remembered, host]))
        if provider is not None and provider.api_key_env:
            api_key = os.environ.get(provider.api_key_env)
            if not api_key:
                return page(
                    request, selected=choice, cookbook=cookbook,
                    problems=[f"{provider.api_key_env} is not set, so nothing was sent."],
                )

        def work(stem: str, suffix: str, data: bytes, taken: set[str]) -> tuple[list[str], str, str]:
            with tempfile.TemporaryDirectory() as folder:
                source = Path(folder) / f"{stem}{suffix}"
                source.write_bytes(data)
                supplier = factory(provider, api_key) if provider is not None else None
                text = ""
                note = ""
                if suffix in IMAGES:
                    try:
                        text = read_text(source, provider, factory, api_key)
                    except Exception as exc:
                        if provider is None or not find_tesseract():
                            raise
                        note = f"{why(exc)}, so the basic reader was used"
                        supplier = None
                        text = read_text(source, None, factory, None)
                    if not text:
                        return [], "", note or "no text was found"
                    source = Path(folder) / f"{stem}.txt"
                    source.write_text(text, encoding="utf-8")
                if suffix == ".paprikarecipes":
                    try:
                        pairs = paprika_to_text(data)
                    except ValueError:
                        return [], "", "not a Paprika recipes file"
                    text = "\n\n".join(recipe_text for _, recipe_text in pairs)
                    results = []
                    for index, (_, recipe_text) in enumerate(pairs):
                        entry = Path(folder) / f"{stem}-{index}.txt"
                        entry.write_text(recipe_text, encoding="utf-8")
                        results.extend(
                            process_file_all(entry, discover(), supplier, taken, date.today().isoformat())
                        )
                else:
                    results = process_file_all(source, discover(), supplier, taken, date.today().isoformat())
                    text = text or converted_text(source)
                found = [markdown for _, markdown in results if markdown]
                if suffix in IMAGES:
                    found = [with_capture_type(md.replace("from a .txt file", "from a photo"), "Photo") for md in found]
                elif suffix == ".paprikarecipes":
                    found = [with_capture_type(md, "Other app file") for md in found]
                if note:
                    notes.append(f"{stem}{suffix}: {note}.")
                detail = "; ".join(dict.fromkeys(outcome.detail for outcome, md in results if not md and outcome.detail))
                return found, text, detail

        notes: list[str] = []
        with open_store(db_path) as store:
            taken = {row.recipe_id for row in store.list_recipes()}
            vocabulary = store.facets()["category"]
        items: list[dict[str, Any]] = []
        unread: list[dict[str, str]] = []
        today = date.today().isoformat()
        for stem, suffix, data in files:
            try:
                found, text, detail = await run_in_threadpool(work, stem, suffix, data, taken)
            except Exception as exc:
                found, text, detail = [], "", why(exc)
            teach = bool(text.strip()) and len(found) <= 1 and suffix != ".paprikarecipes"
            if teach and rules:
                trial = taken - {_extract_id(markdown) for markdown in found}
                built = from_roles(stem + suffix, text, books.apply_rules(books.page_lines(text), rules), trial, today)
                if built:
                    found, detail = [built], ""
                    taken.clear()
                    taken.update(trial)
            for markdown in found:
                items.append(item(stem + suffix, text if teach else "", markdown, cookbook, vocabulary))
            if not found and teach:
                items.append(item(stem + suffix, text, "", cookbook))
            if detail or not found:
                unread.append({"name": stem + suffix, "detail": detail or "no recipe found", "text": text})
        stash.pop(token, None)
        if provider is not None and items:
            with open_store(db_path) as store:
                store.set_setting(_LAST_READER_KEY, provider.id)
        return page(
            request, selected=choice, items=items, unread=unread, problems=problems + notes,
            cookbook=cookbook, rules_json=json.dumps(rules), layout=layout(items, rules),
        )

    def finish(markdown: str, cookbook: dict[str, str], vocabulary: list[str] | tuple[str, ...]) -> str:
        """The cookbook as its source, a Category from the title when it has none, and
        cooking-method tags guessed by rule (shown pre-filled on the review page)."""
        if markdown and cookbook["title"]:
            markdown = books.with_cookbook(markdown, cookbook["title"], cookbook["isbn"])
        if not markdown:
            return markdown
        return with_guessed_methods(with_inferred_category(markdown, vocabulary))

    def item(
        name: str, source: str, markdown: str, cookbook: dict[str, str], vocabulary: list[str] | tuple[str, ...] = ()
    ) -> dict[str, Any]:
        markdown = finish(markdown, cookbook, vocabulary)
        return {"name": name, "source": source, "markdown": markdown, "guess": markdown, "teach": bool(source)}

    def from_roles(name: str, text: str, roles: list[str], taken: set[str], today: str) -> str | None:
        suffix = Path(name).suffix.lower()
        photo = suffix in IMAGES
        filename = f"{Path(name).stem}.txt" if photo else name
        built = books.build_markdown(books.page_lines(text), roles, filename, taken, today)
        if built and photo:
            built = with_capture_type(built.replace("from a .txt file", "from a photo"), "Photo")
        return built

    def layout(
        items: list[dict[str, Any]], rules: list[dict[str, Any]], roles: list[str] | None = None
    ) -> dict[str, Any] | None:
        """The first teachable page, line by line with its role, and how many other pages a change reaches."""
        teach = [i for i, entry in enumerate(items) if entry["teach"]]
        if not teach:
            return None
        lines = books.page_lines(items[teach[0]]["source"])[:MAX_LAYOUT_LINES]
        chosen = roles if roles is not None else books.apply_rules(lines, rules)
        return {
            "first": teach[0], "others": len(teach) - 1, "roles": books.ROLES,
            "lines": list(zip(lines, chosen)), "name": items[teach[0]]["name"],
        }

    app.state.import_files = handle

    @app.get("/import/photo")
    def files_page(request: Request) -> Any:
        return page(request)

    @app.post("/import/photo")
    async def files_read(request: Request) -> Any:
        return await handle(request, await request.form())

    def items_from(form: Any) -> list[dict[str, Any]]:
        count = str(form.get("count") or "0")
        total = min(int(count), 200) if re.fullmatch(r"[0-9]{1,6}", count) else 0
        found = []
        for index in range(total):
            source = str(form.get(f"source-{index}") or "").replace("\r\n", "\n")
            found.append({
                "name": str(form.get(f"name-{index}") or "")[:120],
                "source": source,
                "markdown": str(form.get(f"markdown-{index}") or "").replace("\r\n", "\n"),
                "guess": str(form.get(f"guess-{index}") or "").replace("\r\n", "\n"),
                "teach": form.get(f"teach-{index}") == "1" and bool(source.strip()),
                "keep": form.get(f"keep-{index}") == "1",
            })
        return found

    @app.post("/import/files/layout")
    async def files_layout(request: Request) -> Any:
        form = await request.form()
        cookbook, _, wrong = cookbook_choice(form, db_path)
        rules = books.parse_rules(str(form.get("rules") or "[]"))
        items = items_from(form)
        shown = layout(items, rules)
        if wrong or shown is None:
            return page(
                request, 400, items=items, cookbook=cookbook, rules_json=json.dumps(rules), layout=shown,
                problems=[wrong or "There is no page to tag."],
            )
        first = shown["first"]
        lines = books.page_lines(items[first]["source"])
        final = books.apply_rules(lines, rules)
        for index in range(min(len(lines), MAX_LAYOUT_LINES)):
            picked = str(form.get(f"role-{index}") or "")
            if picked in books.ROLES:
                final[index] = picked
        rules = books.merge_rules(rules, books.rules_from_corrections(lines, final))
        with open_store(db_path) as store:
            taken = {row.recipe_id for row in store.list_recipes()}
            vocabulary = store.facets()["category"]
        taken.update(_extract_id(entry["markdown"]) for entry in items if not entry["teach"] and entry["markdown"])
        today = date.today().isoformat()
        unread: list[dict[str, str]] = []
        for index, entry in enumerate(items):
            if not entry["teach"]:
                continue
            page_text = entry["source"]
            roles = final if index == first else books.apply_rules(books.page_lines(page_text), rules)
            built = from_roles(entry["name"], page_text, roles, taken, today)
            if built:
                entry["markdown"] = entry["guess"] = finish(built, cookbook, vocabulary)
            elif entry["markdown"]:
                taken.add(_extract_id(entry["markdown"]))
            else:
                unread.append({
                    "name": entry["name"], "text": page_text,
                    "detail": "the tagged lines do not make a recipe yet (it needs an ingredient and a step)",
                })
        return page(
            request, items=items, unread=unread, cookbook=cookbook, rules_json=json.dumps(rules),
            layout=layout(items, rules, final[:MAX_LAYOUT_LINES]),
        )

    @app.post("/import/files/save")
    async def files_save(request: Request) -> Any:
        form = await request.form()
        cookbook, _, wrong = cookbook_choice(form, db_path)
        rules = books.parse_rules(str(form.get("rules") or "[]"))
        items = items_from(form)
        saved: list[str] = []
        failed: list[dict[str, Any]] = []
        problems: list[str] = [wrong] if wrong else []
        examples: list[tuple[dict[str, Any], str]] = []
        with open_store(db_path) as store:
            for entry in items if not wrong else []:
                markdown = entry["markdown"]
                if not entry["keep"] or not markdown.strip():
                    continue
                recipe_id = _extract_id(markdown)
                if recipe_id and any(row.recipe_id == recipe_id for row in store.list_recipes()):
                    recipe_id = _next_available_id(store, recipe_id)
                    markdown = _rename_markdown(markdown, recipe_id)
                found = store.add_markdown(markdown)
                if found:
                    failed.append(entry)
                    problems.extend(str(problem.message) for problem in found)
                else:
                    saved.append(recipe_id)
                    if entry["source"].strip():
                        examples.append((entry, markdown))
            if saved:
                book_id = None
                if cookbook["title"]:
                    book_id = books.save_cookbook(store, cookbook["title"], cookbook["isbn"], rules or None).id
                for entry, markdown in examples:
                    books.add_example(
                        store, cookbook_id=book_id, source_text=entry["source"],
                        guessed_markdown=entry["guess"], final_markdown=markdown,
                    )
        if failed or not saved:
            return page(
                request, items=failed, saved=saved, cookbook=cookbook, rules_json=json.dumps(rules),
                problems=problems or ["Nothing was selected."],
            )
        target = f"/recipes/{saved[0]}" if len(saved) == 1 else "/"
        return RedirectResponse(target, status_code=303)
