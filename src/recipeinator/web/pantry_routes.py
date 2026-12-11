"""Routes for the Pantry page: what can I make, photo-to-AI, barcode scan, and activity."""

from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
from typing import Any
from urllib.parse import urlencode

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from recipeinator import media, useby
from recipeinator.ai_providers import (
    ProviderConfig,
    default_supplier_factory,
    host_kind,
    provider_host,
)
from recipeinator.aisettings import ById, awake_map, pick
from recipeinator.pantry import (
    PantryMatch,
    clean_list,
    effective_staples,
    parse_have,
    rank_recipes,
)
from recipeinator.pantry_barcode import (
    VALID_ACTIONS,
    add_to_have,
    apply_pantry_action,
    clean_device_label,
    events_to_csv,
    item_in_have,
    list_events,
    lookup_barcode,
    record_event,
    summarize_user_agent,
    wasted_this_month,
)
from recipeinator.pantry_photo import (
    MAX_ITEMS,
    PANTRY_PHOTO_PROMPT,
    PantryPhotoResult,
    PreviewItem,
    merge_pantry_results,
    parse_pantry_reply,
)
from recipeinator.store import open_store
from recipeinator.web.photo_routes import IMAGES, why as photo_why

_ONE_AT_A_TIME = threading.Lock()
_WHERE = {"local": "on this computer", "network": "on your network", "internet": "online"}
_HOSTS_KEY = "photo_cloud_hosts"
_LAST_READER_KEY = "photo_last_reader"
_STASH_LIMIT = 6
_MAX_PHOTO_FILES = 10


def _load_recipes(db_path: Path | str) -> list[Any]:
    recipes: list[Any] = []
    with open_store(db_path) as store:
        for row in store.list_recipes():
            recipe_id = getattr(row, "recipe_id", None)
            if recipe_id is None:
                continue
            recipe = store.get(recipe_id)
            if recipe is not None:
                recipes.append(recipe)
    return recipes


def _get_setting(store: Any, key: str) -> str | None:
    try:
        value = store.get_setting(key)
    except TypeError:
        try:
            value = store.get_setting(key, None)
        except TypeError:
            value = store.get_setting(key, "")
    except Exception:
        return None
    if value is None:
        return None
    text = str(value)
    return text or None


def _set_setting(store: Any, key: str, value: str) -> None:
    store.set_setting(key, value)


def _saved_settings(db_path: Path | str) -> tuple[str | None, str | None]:
    with open_store(db_path) as store:
        return (
            _get_setting(store, "pantry_staples"),
            _get_setting(store, "pantry_have"),
        )


def _staples_display(saved: str | None) -> list[str]:
    if saved is None:
        return sorted(effective_staples(None))
    if saved.strip() == "-":
        return []
    return clean_list(saved)


def _group_matches(matches: list[PantryMatch]) -> list[dict[str, Any]]:
    ready = [match for match in matches if len(match.missing) == 0]
    almost = [match for match in matches if 1 <= len(match.missing) <= 2]
    more = [match for match in matches if len(match.missing) >= 3]

    groups: list[dict[str, Any]] = []
    for heading, items in (
        ("Ready to cook", ready),
        ("Almost there", almost),
        ("More shopping", more),
    ):
        if items:
            groups.append(
                {
                    "heading": heading,
                    "title": heading,
                    "matches": items,
                    "items": items,
                    "results": items,
                }
            )
    return groups


def _device_label_from(request: Request, form: Any = None) -> str:
    if form is not None:
        raw = form.get("device_label")
        if isinstance(raw, str) and raw.strip():
            return clean_device_label(raw)
    return clean_device_label(request.cookies.get("device_label", ""))


def register_pantry_routes(
    app: Any,
    templates: Any,
    *,
    db_path: Path | str,
    providers: tuple[ProviderConfig, ...] = (),
    supplier_factory: Any = None,
    barcode_http_get: Callable[[str, dict[str, str], float], tuple[int, bytes]] | None = None,
) -> None:
    """Register the Pantry page and its photo, barcode, and activity endpoints."""
    factory = supplier_factory or default_supplier_factory
    by_id = ById(providers)
    stash: dict[str, list[tuple[str, str, bytes]]] = {}

    def kind(provider: ProviderConfig) -> str:
        return host_kind(provider_host(provider))

    def reader_options() -> list[dict[str, Any]]:
        if not providers:
            return []
        awake = awake_map(list(providers))
        return [
            {
                "id": p.id,
                "label": f"{p.label} ({_WHERE[kind(p)]})",
                "kind": kind(p),
                "awake": awake.get(p.id, True),
            }
            for p in sorted(providers, key=lambda p: kind(p) != "local")
        ]

    def keep(files: list[tuple[str, str, bytes]]) -> str:
        token = secrets.token_urlsafe(16)
        stash[token] = files
        while len(stash) > _STASH_LIMIT:
            stash.pop(next(iter(stash)))
        return token

    def render_pantry(
        request: Request, *, status_code: int = 200, **extra: Any
    ) -> HTMLResponse:
        saved_staples, saved_have = _saved_settings(db_path)
        staples = effective_staples(saved_staples)
        staples_display = _staples_display(saved_staples)
        saved_have_list = clean_list(saved_have or "")

        if "have" in request.query_params:
            have_text = request.query_params.get("have", "")
        else:
            have_text = saved_have or ""
        have_list = parse_have(have_text)
        searched = bool(have_list)

        matches: list[PantryMatch] = []
        if searched:
            matches = rank_recipes(
                have_list, _load_recipes(db_path), staples=staples
            )[:50]

        groups = _group_matches(matches)
        activity_action = str(
            extra.pop("activity_action", request.query_params.get("activity_action", "")) or ""
        ).strip().lower()
        if activity_action not in VALID_ACTIONS:
            activity_action = ""

        with open_store(db_path) as store:
            use_by = useby.entries(store)
            activity_events = list_events(store, action=activity_action, limit=100)
            wasted_count = wasted_this_month(store)

        opts = reader_options()
        selected_reader = str(extra.pop("selected_reader", "") or "")
        if not selected_reader and providers:
            local_opts = [o for o in opts if o["kind"] == "local"]
            if local_opts:
                selected_reader = local_opts[0]["id"]
            else:
                ready = pick([p for p in providers if kind(p) == "network"])
                selected_reader = ready.id if ready else ""

        context: dict[str, Any] = {
            "use_by": use_by,
            "use_first": "\n".join(
                row["item"] for row in use_by if row["soon"] and row["days_left"] >= 0
            ),
            "use_by_error": request.query_params.get("use_by_error", ""),
            "have_text": have_text,
            "have": have_text,
            "have_list": have_list,
            "parsed_have": have_list,
            "matches": matches,
            "results": matches,
            "groups": groups,
            "searched": searched,
            "csrf_token": getattr(app.state, "csrf_token", ""),
            "saved_staples": saved_staples,
            "staples": staples,
            "effective_staples": staples,
            "staples_list": staples_display,
            "current_staples": staples_display,
            "staples_text": "\n".join(staples_display),
            "saved_have": saved_have,
            "have_saved": bool(saved_have_list),
            "remember_checked": bool(saved_have_list),
            "remember": bool(saved_have_list),
            # Photo-to-AI & paste-back
            "pantry_prompt": PANTRY_PHOTO_PROMPT,
            "reader_options": opts,
            "selected_reader": selected_reader,
            "photo_problems": [],
            "photo_warning": "",
            "photo_warning_host": "",
            "photo_upload_token": "",
            "photo_kept_names": [],
            "photo_preview": [],
            "paste_text": "",
            "paste_error": "",
            "pantry_notice": request.query_params.get("notice", ""),
            # Barcode scan & device
            "barcode_input": "",
            "barcode_error": "",
            "scanned": None,
            "device_label": _device_label_from(request),
            "device_summary": summarize_user_agent(request.headers.get("user-agent", "")),
            # Activity history
            "activity_action": activity_action,
            "activity_events": activity_events,
            "wasted_this_month": wasted_count,
        }
        context.update(extra)
        return templates.TemplateResponse(
            request, "pantry.html", context, status_code=status_code
        )

    @app.get("/pantry", response_class=HTMLResponse)
    def pantry_page(request: Request) -> HTMLResponse:
        return render_pantry(request)

    @app.post("/pantry/find")
    async def pantry_find(request: Request) -> RedirectResponse:
        form = await request.form()
        raw_have = str(form.get("have", "") or "")
        remember_value = form.get("remember")
        remember = (
            remember_value is not None
            and str(remember_value).strip().lower()
            not in {"", "0", "false", "off", "no"}
        )
        cleaned = clean_list(raw_have)
        if remember:
            with open_store(db_path) as store:
                _set_setting(store, "pantry_have", "\n".join(cleaned))
        query = urlencode({"have": "\n".join(cleaned)})
        return RedirectResponse(url=f"/pantry?{query}", status_code=303)

    @app.post("/pantry/staples")
    async def pantry_save_staples(request: Request) -> RedirectResponse:
        form = await request.form()
        raw_staples = str(form.get("staples", "") or "")
        cleaned = clean_list(raw_staples)
        stored = "\n".join(cleaned) if cleaned else "-"
        with open_store(db_path) as store:
            _set_setting(store, "pantry_staples", stored)
        return RedirectResponse(url="/pantry", status_code=303)

    @app.post("/pantry/use-by")
    async def pantry_use_by(request: Request) -> RedirectResponse:
        form = await request.form()
        with open_store(db_path) as store:
            try:
                useby.add(store, str(form.get("item") or ""), str(form.get("day") or ""))
            except ValueError as exc:
                return RedirectResponse(
                    url="/pantry?" + urlencode({"use_by_error": str(exc)}),
                    status_code=303,
                )
        return RedirectResponse(url="/pantry", status_code=303)

    @app.post("/pantry/use-by/remove")
    async def pantry_use_by_remove(request: Request) -> RedirectResponse:
        form = await request.form()
        with open_store(db_path) as store:
            useby.remove(store, str(form.get("item") or ""))
        return RedirectResponse(url="/pantry", status_code=303)

    @app.post("/pantry/staples/reset")
    async def pantry_reset_staples(request: Request) -> RedirectResponse:
        with open_store(db_path) as store:
            _set_setting(store, "pantry_staples", "")
        return RedirectResponse(url="/pantry", status_code=303)

    # --- Photo to AI (direct) and paste-back fallback -------------------------

    @app.post("/pantry/photo", response_class=HTMLResponse)
    async def pantry_photo_read(request: Request) -> HTMLResponse:
        form = await request.form()
        files: list[tuple[str, str, bytes]] = []
        problems: list[str] = []
        token = str(form.get("upload_token") or "")
        if token and token in stash:
            files = stash[token]
        else:
            uploads = [u for u in form.getlist("photo") if hasattr(u, "read")]
            for upload in uploads[:_MAX_PHOTO_FILES]:
                name = Path(str(upload.filename or "")).name
                suffix = Path(name).suffix.lower()
                data = await upload.read(media.MAX_IMAGE_BYTES + 1)
                if suffix not in IMAGES:
                    problems.append(f"{name or 'A file'}: choose a photo (JPG, PNG, WebP, or HEIC).")
                elif not data or len(data) > media.MAX_IMAGE_BYTES:
                    problems.append(f"{name}: the photo is empty or over 10 MB.")
                else:
                    stem = re.sub(r"[^\w .,'()&-]", " ", Path(name).stem).strip()[:80] or "pantry"
                    files.append((stem, suffix, data))
            if len(uploads) > _MAX_PHOTO_FILES:
                problems.append(f"Only the first {_MAX_PHOTO_FILES} photos were read.")

        if not files:
            return render_pantry(
                request,
                status_code=400,
                photo_problems=problems or ["Choose a pantry photo first."],
            )

        # Auto-pick reader: local computers only (this computer, then awake network);
        # internet readers are never auto-picked and require explicit selection + host approval.
        opts = reader_options()
        local_ids = [o["id"] for o in opts if o["kind"] == "local"]
        explicit = str(form.get("reader") or "").strip()
        choice = explicit
        if not choice:
            if local_ids:
                choice = local_ids[0]
            elif providers:
                with open_store(db_path) as store:
                    last = store.get_setting(_LAST_READER_KEY) or ""
                ready = pick([p for p in providers if kind(p) != "internet"], last)
                if ready is not None:
                    choice = ready.id

        if not choice or choice not in by_id:
            return render_pantry(
                request,
                status_code=400 if explicit else 200,
                selected_reader="",
                photo_upload_token=keep(files),
                photo_kept_names=[stem + suffix for stem, suffix, _ in files],
                photo_problems=problems
                + [
                    "No computer with a vision reader is awake. Wake one and choose it here, "
                    "or copy the prompt below into any AI and paste the reply back."
                ],
            )

        provider = by_id[choice]
        api_key = None
        if kind(provider) == "internet":
            host = provider_host(provider)
            with open_store(db_path) as store:
                remembered = (store.get_setting(_HOSTS_KEY) or "").split()
            if host not in remembered and form.get("confirm_cloud") != "1":
                return render_pantry(
                    request,
                    selected_reader=choice,
                    photo_warning_host=host,
                    photo_upload_token=keep(files),
                    photo_kept_names=[stem + suffix for stem, suffix, _ in files],
                    photo_warning=(
                        f"This sends your photos to {host}, which is not this computer. "
                        "Your photos are ready; approve to continue."
                    ),
                )
            if form.get("remember") == "1" and host not in remembered:
                with open_store(db_path) as store:
                    store.set_setting(_HOSTS_KEY, " ".join([*remembered, host]))

        if provider.api_key_env:
            api_key = os.environ.get(provider.api_key_env)
            if not api_key:
                return render_pantry(
                    request,
                    status_code=400,
                    selected_reader=choice,
                    photo_upload_token=keep(files),
                    photo_kept_names=[stem + suffix for stem, suffix, _ in files],
                    photo_problems=problems
                    + [f"{provider.api_key_env} is not set, so nothing was sent."],
                )

        def read_one(stem: str, suffix: str, data: bytes) -> str:
            with tempfile.TemporaryDirectory() as folder:
                source = Path(folder) / f"{stem}{suffix}"
                source.write_bytes(data)
                with _ONE_AT_A_TIME:
                    reply = factory(provider, api_key).complete(
                        PANTRY_PHOTO_PROMPT, images=[source]
                    )
                return str(reply)

        parsed_results: list[PantryPhotoResult] = []
        for stem, suffix, data in files:
            try:
                raw_reply = await run_in_threadpool(read_one, stem, suffix, data)
            except Exception as exc:
                problems.append(f"{stem}{suffix}: {photo_why(exc)}.")
                continue
            try:
                parsed_results.append(parse_pantry_reply(raw_reply))
            except ValueError as exc:
                problems.append(f"{stem}{suffix}: {exc}")

        stash.pop(token, None)
        if not parsed_results:
            return render_pantry(
                request,
                status_code=400,
                selected_reader=choice,
                photo_problems=problems or ["No pantry items could be read from the photo."],
            )

        with open_store(db_path) as store:
            store.set_setting(_LAST_READER_KEY, provider.id)

        merged = merge_pantry_results(parsed_results)
        return render_pantry(
            request,
            selected_reader=choice,
            photo_preview=list(merged.items),
            photo_problems=problems,
        )

    @app.post("/pantry/photo/paste", response_class=HTMLResponse)
    async def pantry_photo_paste(request: Request) -> HTMLResponse:
        form = await request.form()
        raw_reply = str(form.get("reply") or "")
        try:
            result = parse_pantry_reply(raw_reply)
        except ValueError as exc:
            return render_pantry(
                request,
                status_code=400,
                paste_text=raw_reply,
                paste_error=str(exc),
            )
        if not result.items:
            return render_pantry(
                request,
                status_code=400,
                paste_text=raw_reply,
                paste_error="The reply had no items to add.",
            )
        return render_pantry(
            request,
            photo_preview=list(result.items),
            paste_text=raw_reply,
        )

    @app.post("/pantry/photo/apply")
    async def pantry_photo_apply(request: Request) -> RedirectResponse:
        form = await request.form()
        count_raw = str(form.get("count") or "0")
        total = min(int(count_raw), MAX_ITEMS) if re.fullmatch(r"[0-9]{1,4}", count_raw) else 0
        selected_items: list[tuple[str, str]] = []
        for index in range(total):
            if form.get(f"keep-{index}") != "1":
                continue
            name = " ".join(str(form.get(f"item-{index}") or "").split())[:80]
            day = str(form.get(f"day-{index}") or "").strip()
            if name:
                selected_items.append((name, day))

        if not selected_items:
            return RedirectResponse(
                url="/pantry?" + urlencode({"notice": "Nothing was selected."}),
                status_code=303,
            )

        label = _device_label_from(request, form)
        summary = summarize_user_agent(request.headers.get("user-agent", ""))
        with open_store(db_path) as store:
            saved_have = _get_setting(store, "pantry_have") or ""
            updated_have = add_to_have(saved_have, [name for name, _ in selected_items])
            _set_setting(store, "pantry_have", updated_have)
            for name, day in selected_items:
                if day:
                    try:
                        useby.add(store, name, day)
                    except ValueError:
                        pass
                record_event(
                    store,
                    item=name,
                    action="added",
                    device_label=label,
                    device_summary=summary,
                )

        noun = "item" if len(selected_items) == 1 else "items"
        response = RedirectResponse(
            url="/pantry?" + urlencode({"notice": f"Added {len(selected_items)} {noun} to your pantry."}),
            status_code=303,
        )
        if label and request.cookies.get("device_label", "") != label:
            response.set_cookie(
                "device_label",
                label,
                max_age=60 * 60 * 24 * 365,
                path="/",
                samesite="lax",
                httponly=False,
            )
        return response

    # --- Barcode scan, lookup, and use/toss actions ---------------------------

    @app.post("/pantry/barcode/lookup", response_class=HTMLResponse)
    async def pantry_barcode_lookup(request: Request) -> HTMLResponse:
        form = await request.form()
        raw_code = str(form.get("barcode") or "").strip()
        label = _device_label_from(request, form)

        def do_lookup() -> tuple[Any, bool]:
            with open_store(db_path) as store:
                res = lookup_barcode(store, raw_code, http_get=barcode_http_get)
                saved_have = _get_setting(store, "pantry_have") or ""
                in_pantry_flag = item_in_have(saved_have, res.name) if res.name else False
                return res, in_pantry_flag

        try:
            result, in_pantry = await run_in_threadpool(do_lookup)
        except ValueError as exc:
            return render_pantry(
                request,
                status_code=400,
                barcode_input=raw_code,
                barcode_error=str(exc),
                device_label=label,
            )

        scanned = {
            "barcode": result.barcode,
            "name": result.name,
            "found": result.found,
            "source": result.source,
            "from_cache": result.from_cache,
            "in_pantry": in_pantry,
        }
        response = render_pantry(
            request,
            barcode_input=result.barcode,
            barcode_error=result.error,
            scanned=scanned,
            device_label=label,
        )
        if label and request.cookies.get("device_label", "") != label:
            response.set_cookie(
                "device_label",
                label,
                max_age=60 * 60 * 24 * 365,
                path="/",
                samesite="lax",
                httponly=False,
            )
        return response

    @app.post("/pantry/barcode/action")
    async def pantry_barcode_action(request: Request) -> Response:
        form = await request.form()
        raw_code = str(form.get("barcode") or "").strip()
        raw_item = str(form.get("item") or "").strip()
        action = str(form.get("action") or "").strip().lower()
        label = _device_label_from(request, form)
        summary = summarize_user_agent(request.headers.get("user-agent", ""))

        with open_store(db_path) as store:
            try:
                event = apply_pantry_action(
                    store,
                    item=raw_item,
                    action=action,
                    barcode=raw_code,
                    device_label=label,
                    device_summary=summary,
                )
            except ValueError as exc:
                saved_have = _get_setting(store, "pantry_have") or ""
                return render_pantry(
                    request,
                    status_code=400,
                    barcode_input=raw_code,
                    barcode_error=str(exc),
                    device_label=label,
                    scanned={
                        "barcode": raw_code,
                        "name": raw_item,
                        "found": bool(raw_item),
                        "source": "manual",
                        "from_cache": False,
                        "in_pantry": item_in_have(saved_have, raw_item) if raw_item else False,
                    },
                )

        verb = {"added": "Added", "used": "Used", "tossed": "Tossed"}[event["action"]]
        notice = f"{verb}: {event['item']}."
        response = RedirectResponse(
            url="/pantry?" + urlencode({"notice": notice}) + "#pantry-barcode",
            status_code=303,
        )
        if label and request.cookies.get("device_label", "") != label:
            response.set_cookie(
                "device_label",
                label,
                max_age=60 * 60 * 24 * 365,
                path="/",
                samesite="lax",
                httponly=False,
            )
        return response

    # --- Activity CSV export --------------------------------------------------

    @app.get("/pantry/activity.csv")
    def pantry_activity_csv(request: Request) -> Response:
        action = str(request.query_params.get("action", "") or "").strip().lower()
        if action not in VALID_ACTIONS:
            action = ""
        with open_store(db_path) as store:
            events = list_events(store, action=action, limit=2000)
        return Response(
            content=events_to_csv(events),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="pantry-activity.csv"'},
        )
