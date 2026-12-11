"""Import recipes from files (photos, Word, PDF, RTF, text): convert, review, then save."""

from __future__ import annotations

import os
import re
import tempfile
import threading
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from recipeinator import media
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
TRANSCRIBE = (
    "Transcribe the recipe in this photo as plain text. Copy every word and number exactly as written, "
    "including amounts and units; never convert, correct or guess. Put the title on the first line, then a line "
    "'Ingredients' with one ingredient per line, then a line 'Instructions' with one step per line. Keep notes and "
    "who it is from at the end. Mark anything unreadable as [unreadable]. Reply with the text only."
)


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

    def page(request: Request, status_code: int = 200, **context: Any) -> Any:
        base = {
            "csrf_token": app.state.csrf_token, "options": options(), "selected": "", "accept": ACCEPT,
            "problems": [], "warning": "", "warning_host": "", "recipes": [], "unread": [], "saved": [],
        }
        if not context.get("selected") and len(providers) > 1 and not any(kind(p) == "local" for p in providers):
            ready = pick([p for p in providers if kind(p) == "network"])
            context["selected"] = ready.id if ready else ""
        return templates.TemplateResponse(request, "photo.html", {**base, **context}, status_code=status_code)

    async def handle(request: Request, form: Any) -> Any:
        # Without an explicit choice, only a provider on this computer is used automatically.
        local = [o["id"] for o in options() if o["kind"] == "local"]
        choice = str(form.get("reader") or local[0])
        if choice != OCR and choice not in by_id:
            return page(request, 400, problems=["Choose how to read the files."])
        uploads = [u for u in [*form.getlist("photo"), *form.getlist("file")] if hasattr(u, "read")]
        files: list[tuple[str, str, bytes]] = []
        problems: list[str] = []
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

        provider = by_id.get(choice)
        api_key = None
        if provider is not None and kind(provider) != "local":
            host = provider_host(provider)
            with open_store(db_path) as store:
                remembered = (store.get_setting(_HOSTS_KEY) or "").split()
            if host not in remembered and form.get("confirm_cloud") != "1":
                return page(
                    request, selected=choice, warning_host=host,
                    warning=f"This sends the files to {host}, which is not this computer. Choose them again to continue.",
                )
            if form.get("remember") == "1" and host not in remembered:
                with open_store(db_path) as store:
                    store.set_setting(_HOSTS_KEY, " ".join([*remembered, host]))
        if provider is not None and provider.api_key_env:
            api_key = os.environ.get(provider.api_key_env)
            if not api_key:
                return page(request, selected=choice, problems=[f"{provider.api_key_env} is not set, so nothing was sent."])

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
                found = [markdown for _, markdown in results if markdown]
                if suffix in IMAGES:
                    found = [md.replace("from a .txt file", "from a photo") for md in found]
                if note:
                    notes.append(f"{stem}{suffix}: {note}.")
                detail = "; ".join(dict.fromkeys(outcome.detail for outcome, md in results if not md and outcome.detail))
                return found, text, detail

        notes: list[str] = []
        with open_store(db_path) as store:
            taken = {row.recipe_id for row in store.list_recipes()}
        recipes: list[str] = []
        unread: list[dict[str, str]] = []
        for stem, suffix, data in files:
            try:
                found, text, detail = await run_in_threadpool(work, stem, suffix, data, taken)
            except Exception as exc:
                found, text, detail = [], "", why(exc)
            recipes.extend(found)
            if detail or not found:
                unread.append({"name": stem + suffix, "detail": detail or "no recipe found", "text": text})
        return page(request, selected=choice, recipes=recipes, unread=unread, problems=problems + notes)

    app.state.import_files = handle

    @app.get("/import/photo")
    def files_page(request: Request) -> Any:
        return page(request)

    @app.post("/import/photo")
    async def files_read(request: Request) -> Any:
        return await handle(request, await request.form())

    @app.post("/import/files/save")
    async def files_save(request: Request) -> Any:
        form = await request.form()
        saved: list[str] = []
        failed: list[str] = []
        problems: list[str] = []
        count = str(form.get("count") or "0")
        total = min(int(count), 200) if re.fullmatch(r"[0-9]{1,6}", count) else 0
        with open_store(db_path) as store:
            for index in range(total):
                markdown = str(form.get(f"markdown-{index}") or "").replace("\r\n", "\n")
                if form.get(f"keep-{index}") != "1" or not markdown.strip():
                    continue
                recipe_id = _extract_id(markdown)
                if recipe_id and any(row.recipe_id == recipe_id for row in store.list_recipes()):
                    recipe_id = _next_available_id(store, recipe_id)
                    markdown = _rename_markdown(markdown, recipe_id)
                found = store.add_markdown(markdown)
                if found:
                    failed.append(markdown)
                    problems.extend(str(problem.message) for problem in found)
                else:
                    saved.append(recipe_id)
        if failed or not saved:
            return page(request, recipes=failed, saved=saved, problems=problems or ["Nothing was selected."])
        target = f"/recipes/{saved[0]}" if len(saved) == 1 else "/"
        return RedirectResponse(target, status_code=303)
