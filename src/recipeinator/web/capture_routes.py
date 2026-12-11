"""Routes for capturing purchases from a receipt photo or a barcode."""

from __future__ import annotations

import inspect
import os
import re
import tempfile
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from recipeinator.aisettings import ById, awake_map
from recipeinator import receipts
from recipeinator.purchases import add_purchase
from recipeinator.store import open_store

try:
    from recipeinator import ai_providers, media
except Exception:
    from recipeinator import ai_providers
    from recipeinator.web import media
if not callable(getattr(media, "sniff_image_type", None)):
    try:
        from recipeinator.web import media as _web_media
        if callable(getattr(_web_media, "sniff_image_type", None)):
            media = _web_media
    except Exception:
        pass

_SUFFIXES = {"local": "(on this computer)", "network": "(on your network)", "internet": "(online)"}
_IMAGE_SUFFIXES = {"jpeg": ".jpg", "png": ".png", "webp": ".webp"}
_OFF = {"0", "false", "off", "no", "disabled", "disable"}
_ALIASES = {"local": "local", "localhost": "local", "loopback": "local", "same machine": "local", "on this computer": "local", "network": "network", "lan": "network", "on your network": "network", "private": "network", "internal": "network", "internet": "internet", "cloud": "internet", "online": "internet", "public": "internet", "remote": "internet", "external": "internet"}


def _get(obj: Any, *names: str) -> Any:
    for name in names:
        try:
            value = obj.get(name) if isinstance(obj, Mapping) else getattr(obj, name, None)
        except Exception:
            value = None
        if value not in (None, ""):
            return value
    return None


def _bare(value: Any) -> str:
    text = str(value or "").strip()
    if "://" in text:
        text = urlparse(text).hostname or text
    text = text.split("/", 1)[0].strip()
    if text.startswith("[") and "]" in text:
        text = text[1 : text.index("]")]
    elif text.count(":") == 1:
        text = text.split(":", 1)[0]
    return text.strip()


def _key(value: Any) -> str:
    return _bare(value).casefold().rstrip(".")


def _label(provider: Any) -> str:
    if isinstance(provider, str):
        return " ".join(provider.split()) or "AI provider"
    value = _get(provider, "label", "name", "title", "id")
    return " ".join(str(value).split()) if value is not None else "AI provider"


def _pid(provider: Any) -> str:
    if isinstance(provider, str):
        return provider.strip()
    value = _get(provider, "id", "provider_id", "key", "name")
    return str(value).strip() if value is not None else _label(provider)


def _host(provider: Any) -> str:
    if isinstance(provider, str):
        text = provider.strip()
        return _bare(text) if "://" in text or "." in text else ""
    try:
        host = ai_providers.provider_host(provider)
    except Exception:
        host = ""
    if host:
        return _bare(host)
    raw = _get(provider, "base_url", "url", "endpoint", "api_url", "host", "hostname", "base")
    return _bare(raw) if raw else ""


def _norm_kind(value: Any) -> str:
    text = " ".join(str(value or "").casefold().replace("_", " ").replace("-", " ").split())
    return _ALIASES.get(text, "")


def _kind(host: str, provider: Any = None) -> str:
    """One classifier for the whole app, so the cloud warning cannot drift from the planner's."""
    return ai_providers.host_kind(ai_providers.provider_host(provider))


def _options(providers: Any, remembered: str = "", awake: Mapping[str, bool] | None = None) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    for provider in providers or ():
        host = _host(provider)
        kind = _kind(host, provider)
        options.append({"id": _pid(provider), "label": _label(provider), "host": host, "kind": kind, "suffix": _SUFFIXES.get(kind, "(online)"), "selected": False})
        if awake is not None:
            options[-1]["awake"] = awake.get(options[-1]["id"], True)
    ids = [option["id"] for option in options]
    if awake is not None and remembered in ids and not awake.get(remembered, True):
        remembered = next((o["id"] for o in options if o["awake"]), remembered)
    selected = remembered if remembered in ids else next((o["id"] for o in options if o["kind"] == "local"), "")
    if not selected and options:
        selected = options[0]["id"]
    for option in options:
        option["selected"] = bool(selected and option["id"] == selected)
    return sorted(options, key=lambda option: option["kind"] != "local")


def _setting(store: Any, key: str) -> str:
    try:
        value = store.get_setting(key)
    except TypeError:
        try:
            value = store.get_setting(key, "")
        except Exception:
            value = ""
    except Exception:
        value = ""
    return "" if value is None else str(value)


def _cfg(db_path: Any) -> tuple[str, set[str], str]:
    try:
        with open_store(db_path) as store:
            hosts = {_key(part) for part in re.split(r"[\r\n,]+", _setting(store, "capture_cloud_hosts")) if _key(part)}
            return _setting(store, "capture_provider").strip(), hosts, _setting(store, "barcode_lookup").strip()
    except Exception:
        return "", set(), ""


def _set(db_path: Any, key: str, value: str) -> None:
    try:
        with open_store(db_path) as store:
            store.set_setting(key, value)
    except Exception:
        pass


def _remember_host(db_path: Any, host: str) -> None:
    key = _key(host)
    if not key:
        return
    try:
        with open_store(db_path) as store:
            lines = [part.strip() for part in re.split(r"[\r\n,]+", _setting(store, "capture_cloud_hosts")) if part.strip()]
            if key not in {_key(line) for line in lines}:
                lines.append(_bare(host) or key)
            store.set_setting("capture_cloud_hosts", "\n".join(lines))
    except Exception:
        pass


def _max_bytes() -> int:
    value = getattr(media, "MAX_IMAGE_BYTES", None)
    if value is None:
        try:
            from recipeinator.web import media as web_media
            value = getattr(web_media, "MAX_IMAGE_BYTES", None)
        except Exception:
            value = None
    try:
        return int(value) if value is not None else 10_000_000
    except Exception:
        return 10_000_000


def _magic(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _sniff(data: bytes) -> str | None:
    fn = getattr(media, "sniff_image_type", None)
    if callable(fn):
        try:
            result = fn(data)
        except Exception:
            result = None
        if result is not None:
            if isinstance(result, (tuple, list)):
                result = result[0] if result else None
            if isinstance(result, (bytes, bytearray)):
                result = bytes(result).decode("utf-8", errors="ignore")
            if result is not None:
                text = str(result).casefold()
                if "jpeg" in text or "jpg" in text:
                    return "jpeg"
                if "png" in text:
                    return "png"
                if "webp" in text:
                    return "webp"
    return _magic(data)


def _fmt(value: Any, *, money: bool = False) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, date):
        return value.isoformat()[:10]
    if isinstance(value, (int, float)):
        return f"{float(value):.2f}" if money else f"{float(value):g}"
    return str(value).strip()


def _line_row(line: Any) -> dict[str, str]:
    quantity = _fmt(_get(line, "quantity", "qty"))
    return {"item": _fmt(_get(line, "item", "name", "title")), "price": _fmt(_get(line, "price", "amount", "cost"), money=True), "quantity": quantity or "1", "size_amount": _fmt(_get(line, "size_amount", "size")), "size_unit": _fmt(_get(line, "size_unit", "unit")), "upc": _fmt(_get(line, "upc", "code", "barcode"))}


def _list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    try:
        return [str(item) for item in value]
    except Exception:
        return [str(value)]


def _text(form: Any, *names: str, default: str = "") -> str:
    for name in names:
        try:
            value = form.get(name, "")
        except Exception:
            continue
        if value is None or hasattr(value, "read"):
            continue
        text = str(value).strip()
        if text:
            return text
    return default


def _is_one(value: Any) -> bool:
    return str(value or "").strip().casefold() in {"1", "true", "on", "yes"}


def _has_field(form: Any, base: str, index: int, keys: set[str]) -> bool:
    return f"{base}-{index}" in keys or f"{base}_{index}" in keys or (index == 0 and base in keys)


def _field(form: Any, base: str, index: int) -> str:
    names = [f"{base}-{index}", f"{base}_{index}"]
    if index == 0:
        names.append(base)
    for name in names:
        try:
            if name in form:
                value = form.get(name)
                return "" if value is None else str(value).strip()
        except Exception:
            continue
    return ""


async def _upload_bytes(photo: Any) -> bytes:
    if photo is None:
        return b""
    if isinstance(photo, (bytes, bytearray)):
        return bytes(photo)
    if isinstance(photo, str):
        return photo.encode()
    for method in ("seek", "read"):
        fn = getattr(photo, method, None)
        if not callable(fn):
            continue
        try:
            result = fn(0) if method == "seek" else fn()
            if inspect.isawaitable(result):
                result = await result
        except TypeError:
            if method != "read":
                continue
            try:
                result = fn(-1)
                if inspect.isawaitable(result):
                    result = await result
            except Exception:
                continue
        except Exception:
            continue
        if method == "read":
            if isinstance(result, (bytes, bytearray)):
                return bytes(result)
            if isinstance(result, str):
                return result.encode()
    underlying = getattr(photo, "file", None)
    if underlying is not None:
        try:
            underlying.seek(0)
            raw = underlying.read()
            if isinstance(raw, (bytes, bytearray)):
                return bytes(raw)
        except Exception:
            pass
    return b""


def register_capture_routes(app: Any, templates: Any, *, db_path: Path | str, providers: Any, supplier_factory: Any = None, lookup: Any = None) -> None:
    """Register receipt-photo and barcode purchase capture routes."""
    providers_tuple = providers if providers is not None else ()  # may change while running
    by_id = ById(providers_tuple)

    def _csrf() -> str:
        try:
            return str(getattr(getattr(app, "state", None), "csrf_token", "") or "")
        except Exception:
            return ""

    def _render(request: Request, *, mode: str = "form", status_code: int = 200, selected_id: str = "", warning: str = "", warning_host: str = "", error: str = "", notes: Any = (), errors: Any = (), rows: Any = (), store: str = "", bought_on: Any = "") -> Any:
        remembered, _hosts, lookup_setting = _cfg(db_path)
        options = _options(providers_tuple, remembered, awake_map(list(providers_tuple)))
        if selected_id and any(option["id"] == selected_id for option in options):
            for option in options:
                option["selected"] = option["id"] == selected_id
        rows_list = [] if isinstance(rows, (str, bytes)) else list(rows or ())
        date_value = _fmt(bought_on) or date.today().isoformat()
        enabled = lookup_setting.strip().casefold() not in _OFF
        context = {"mode": mode, "providers": options, "provider_options": options, "has_providers": bool(options), "selected_provider": next((o["id"] for o in options if o["selected"]), ""), "warning": warning, "provider_warning": warning, "warning_host": warning_host, "error": error, "message": error, "notes": _list(notes), "errors": _list(errors), "rows": rows_list, "rows_count": len(rows_list), "store": _fmt(store), "bought_on": date_value, "date": date_value, "barcode_lookup_enabled": enabled, "barcode_enabled": enabled, "csrf_token": _csrf()}
        return templates.TemplateResponse(request, "capture.html", context, status_code=status_code)

    @app.get("/purchases/capture", response_class=HTMLResponse)
    def capture_page(request: Request) -> Any:
        return _render(request, mode="form")

    @app.post("/purchases/capture/text", response_class=HTMLResponse)
    async def capture_text_submit(request: Request) -> Any:
        form = await request.form()
        raw_text = _text(form, "receipt_text", "text", "lines")
        store_override = _text(form, "store", "store_name")
        date_override = _text(form, "bought_on", "date", "purchase_date")
        if not raw_text:
            return _render(
                request,
                mode="form",
                status_code=400,
                error="Paste receipt text before parsing.",
                store=store_override,
                bought_on=date_override,
            )
        reading = receipts.parse_receipt_text(raw_text, today=date.today())
        rows = [_line_row(line) for line in reading.lines]
        return _render(
            request,
            mode="review",
            rows=rows,
            notes=reading.notes,
            store=store_override or reading.store,
            bought_on=reading.bought_on or date_override or date.today().isoformat(),
        )

    @app.post("/purchases/capture", response_class=HTMLResponse)
    async def capture_submit(request: Request) -> Any:
        form = await request.form()
        provider_text = _text(form, "provider", "provider_id", "id")
        provider = by_id.get(provider_text) if provider_text else None
        if provider_text and provider is None:
            return _render(request, status_code=400, selected_id=provider_text, error=f"Unknown provider: {provider_text}")
        remembered, remembered_hosts, _lookup_setting = _cfg(db_path)
        if provider is None:
            options = _options(providers_tuple, remembered)
            provider_text = next((o["id"] for o in options if o["selected"]), "")
            provider = by_id.get(provider_text) if provider_text else None
        if provider is None:
            return _render(request, status_code=400, error="A vision-capable model must be added to read receipt photos ([[ai_provider]]).")
        provider_id = _pid(provider) or provider_text
        if provider_id:
            _set(db_path, "capture_provider", provider_id)
        try:
            photo = form.get("photo")
        except Exception:
            photo = None
        data = await _upload_bytes(photo)
        if not data:
            return _render(request, status_code=400, selected_id=provider_id, error="That is not a supported image. Use a JPEG, PNG or WebP image.")
        if len(data) > _max_bytes():
            return _render(request, status_code=400, selected_id=provider_id, error="That image is too large. Use a smaller JPEG, PNG or WebP image.")
        image_kind = _sniff(data)
        if image_kind is None:
            return _render(request, status_code=400, selected_id=provider_id, error="That is not a supported image. Use a JPEG, PNG or WebP image.")
        host = _host(provider)
        kind = _kind(host, provider)
        confirmed = _is_one(_text(form, "confirm_cloud", "confirm"))
        if kind != "local" and _key(host) not in remembered_hosts and not confirmed:
            shown_host = host or _label(provider)
            warning = f"This sends the photo to {shown_host}, an outside service. Receipts can show card digits, names and addresses."
            return _render(request, selected_id=provider_id, warning=warning, warning_host=shown_host)
        env_name = str(_get(provider, "api_key_env", "api_key_env_name") or "")
        api_key = None
        if env_name:
            api_key = os.environ.get(env_name)
            if not api_key:
                return _render(request, selected_id=provider_id, error=f"The API key environment variable {env_name} is not set, so nothing was sent.")
        if kind != "local" and _is_one(_text(form, "remember")) and host:
            _remember_host(db_path, host)
        tmp_path: Path | None = None
        reading = None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=_IMAGE_SUFFIXES.get(image_kind, ".jpg")) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(data)
            reading = await run_in_threadpool(receipts.read_photo, provider, tmp_path, today=date.today(), supplier_factory=supplier_factory, api_key=api_key)
        except Exception:
            reading = None
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
        if reading is None:
            return _render(request, mode="review", selected_id=provider_id, rows=[], notes=("That photo could not be read.",))
        lines = _get(reading, "lines", "items", "rows") or ()
        rows: list[dict[str, str]] = []
        if not isinstance(lines, (str, bytes)):
            try:
                rows = [_line_row(line) for line in lines]
            except Exception:
                rows = []
        return _render(request, mode="review", selected_id=provider_id, rows=rows, notes=_list(_get(reading, "notes")), store=_fmt(_get(reading, "store")), bought_on=_get(reading, "bought_on", "date") or "")

    @app.post("/purchases/barcode", response_class=HTMLResponse)
    async def barcode_submit(request: Request) -> Any:
        form = await request.form()
        code_raw = _text(form, "code", "barcode", "upc")
        valid_code = receipts.valid_upc(code_raw)
        if valid_code is None:
            return _render(request, error="Invalid barcode: that barcode is not valid.")
        _remembered, _hosts, lookup_setting = _cfg(db_path)
        enabled = lookup_setting.strip().casefold() not in _OFF
        product = None
        if enabled:
            lookup_fn = lookup if lookup is not None else receipts.lookup_barcode
            try:
                product = lookup_fn(valid_code)
                if inspect.isawaitable(product):
                    product = await product
            except Exception:
                product = None
        row = {"item": _fmt(_get(product, "name", "item", "title")) if product is not None else "", "price": "", "quantity": "1", "size_amount": _fmt(_get(product, "size_amount", "size")) if product is not None else "", "size_unit": _fmt(_get(product, "size_unit", "unit")) if product is not None else "", "upc": _fmt(_get(product, "upc", "code", "barcode")) if product is not None else ""}
        if not row["upc"]:
            row["upc"] = _fmt(valid_code)
        return _render(request, mode="review", rows=[row], store="", bought_on=date.today().isoformat())

    @app.post("/purchases/barcode/setting")
    async def barcode_setting_submit(request: Request) -> Any:
        form = await request.form()
        try:
            has_enabled = "enabled" in form
        except Exception:
            has_enabled = bool(_text(form, "enabled"))
        enabled = bool(has_enabled and _text(form, "enabled").casefold() not in _OFF)
        _set(db_path, "barcode_lookup", "on" if enabled else "off")
        return RedirectResponse(url="/purchases/capture", status_code=303)

    @app.post("/purchases/capture/save", response_class=HTMLResponse)
    async def capture_save(request: Request) -> Any:
        form = await request.form()
        store_value = _text(form, "store", "store_name")
        bought_value = _text(form, "bought_on", "date", "purchase_date", default=date.today().isoformat())
        try:
            keys = {str(key) for key in form.keys()}
        except Exception:
            keys = set()
        indices: set[int] = set()
        for key in keys:
            match = re.fullmatch(r"(?:item|price|quantity|size_amount|size_unit|upc|keep)[-_]([0-9]{1,4})", key.strip())
            if match:
                indices.add(int(match.group(1)))
        rows_raw = _text(form, "rows", "row_count", "count")
        rows_n = None
        if rows_raw:
            try:
                rows_n = int(float(rows_raw))
            except Exception:
                rows_n = None
        if not indices and "item" in keys:
            indices = {0}
        elif not indices and rows_n is not None:
            indices = set(range(min(max(rows_n, 0), 500)))  # a receipt never has more lines
        review_submit = _is_one(_text(form, "review_submit"))
        has_keep = review_submit or any(key == "keep" or key.startswith("keep-") or key.startswith("keep_") for key in keys)
        invalid_rows: list[dict[str, str]] = []
        errors: list[str] = []
        saved_any = False
        with open_store(db_path) as store_conn:
            conn = store_conn._conn
            for index in sorted(indices):
                keep_present = _has_field(form, "keep", index, keys)
                if has_keep and not keep_present:
                    continue
                if keep_present and _field(form, "keep", index).casefold() in _OFF:
                    continue
                row = {"item": _field(form, "item", index), "price": _field(form, "price", index), "quantity": _field(form, "quantity", index) or "1", "size_amount": _field(form, "size_amount", index), "size_unit": _field(form, "size_unit", index), "upc": _field(form, "upc", index)}
                try:
                    add_purchase(conn, item=row["item"], price=row["price"], bought_on=bought_value, store=store_value, quantity=row["quantity"], size_amount=row["size_amount"] or None, size_unit=row["size_unit"], upc=row["upc"], note="")
                    saved_any = True
                except Exception as exc:
                    reason = str(exc) or exc.__class__.__name__
                    errors.append(f"{row['item']}: {reason}" if row["item"] else reason)
                    invalid_rows.append(row)
            if saved_any and store_value:
                try:
                    store_conn.set_setting("last_purchase_store", store_value)
                except Exception:
                    pass
        if errors:
            return _render(request, mode="review", status_code=200, rows=invalid_rows, errors=errors, store=store_value, bought_on=bought_value)
        return RedirectResponse(url="/purchases", status_code=303)
