"""FastAPI web application for browsing, filtering, scaling, printing, and editing recipes.

Print views render standalone HTML/CSS sheets with fixed ``@page`` sizes intended
for the browser's Print / Save as PDF dialog. Headless PNG/PDF rendering without
the browser dialog is a later task.

Vendored static assets:
- ``static/htmx.min.js`` is HTMX 2.0.11 (0BSD license), copied byte-for-byte from
  ``https://registry.npmjs.org/htmx.org/-/htmx.org-2.0.11.tgz``
  (``package/dist/htmx.min.js``).
- To update HTMX, download the official npm tarball for the new version, verify
  its npm registry integrity hash, copy ``package/dist/htmx.min.js`` over
  ``src/recipeinator/web/static/htmx.min.js``, and update ``HTMX_VERSION`` and
  ``HTMX_SHA256`` below.
"""

from __future__ import annotations

import os

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
import base64
import dataclasses
import difflib
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import re
import secrets
from typing import Any
from urllib.parse import urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from recipeinator.notes import add_note as add_cook_note
from recipeinator import methods as cooking_methods
from recipeinator import page_fields
from recipeinator.media import (
    MAX_IMAGE_BYTES,
    MAX_PICTURES,
    MEDIA_TYPES,
    MediaError,
    MediaStore,
    clean_image,
    default_media_dir,
    is_managed_path,
)
from recipeinator.ai_structure import faithfulness_flags
from recipeinator.conversion import conversion_note
from recipeinator.cookbooks import list_cookbooks
from recipeinator.format import parse_markdown, render_markdown
from recipeinator.instructions import (
    build_instruction_blocks,
    has_method_groups,
    split_recipe_steps,
)
from recipeinator.model import (
    CAPTURE_TYPES,
    FLAG_VALUES,
    INFO_FIELDS,
    INFO_LABELS,
    MADE_PERIODS,
    RATING_VALUES,
    REVIEW_MAX_CHARS,
    SOURCE_DETAIL_FIELDS,
    SOURCE_FOLLOW_UP,
    SOURCE_RELATIONS,
    SOURCE_TYPES,
    STATUS_VALUES,
    Recipe,
    parse_made,
    normalize_source_type,
    period_start,
    recipe_pictures,
    slug_id,
    source_link,
)
from recipeinator.prompts import (
    METHODS,
    Prompt,
    altitude_prompt,
    conversion_prompt,
    smart_scale_prompt,
    tidy_import_prompt,
)
from recipeinator.elevation import (
    CREDIT as ELEVATION_CREDIT,
    choose_elevation,
    normalize_zip,
)
from recipeinator.scale import (
    ScaleResult,
    _parse_single_quantity,
    factor_text,
    parse_factor,
    scale_amount,
    scale_recipe,
    servings_number,
)
from recipeinator.share import (
    DEFAULT_LIMITS,
    ImportBundle,
    ShareError,
    apply_import,
    export_zip,
    export_zip_with_report,
    read_zip,
)
from recipeinator import share_size
from recipeinator.share_size import SHARE_ZIP_LIMIT_BYTES
from recipeinator import print_styles
from recipeinator import render as render_mod
from recipeinator import sheet as sheet_mod
from recipeinator import sous_vide
from recipeinator.title_display import display_title
from recipeinator.units import convert_ingredient
from recipeinator.web import icons as web_icons
from recipeinator.web import listcache
from recipeinator.web.render_routes import register_render_routes
from recipeinator.web.shopping_routes import register_shopping_routes
from recipeinator import aisettings
from recipeinator.web.aisettings_routes import register_aisettings_routes
from recipeinator.web.settings_routes import effective_home_zip, register_settings_routes
from recipeinator.web.samename_routes import build_same_name_groups, has_same_name_groups, register_samename_routes
from recipeinator.web.suggest_routes import register_suggest_routes
from recipeinator.web.cook_routes import register_cook_routes
from recipeinator.web.session_routes import register_session_routes
from recipeinator.ai_providers import ProviderConfig, SupplierFactory
from recipeinator.web.ai_routes import register_ai_routes
from recipeinator.private_flag import apply_private_to_markdown, is_private_markdown
from recipeinator.web.private_routes import register_private_routes
from recipeinator.web.purchases_routes import register_purchases_routes
from recipeinator.web.trip_routes import register_trip_routes
from recipeinator.web.export_routes import register_export_routes
from recipeinator.web.tossed_routes import register_tossed_routes
from recipeinator.web.auth_routes import register_auth_routes
from recipeinator.web.webimport_routes import register_webimport_routes
from recipeinator.web.photo_routes import DOCUMENTS, IMAGES, register_photo_routes
from recipeinator.web.api_routes import register_api_routes
from recipeinator.web.activity_routes import register_activity_routes
from recipeinator.web.assistant_routes import register_assistant_routes
from recipeinator.web.guest_routes import register_guest_routes
from recipeinator.web.invite_routes import register_invite_routes
from recipeinator.web.capture_routes import register_capture_routes
from recipeinator.web.mealplan_routes import register_mealplan_routes
from recipeinator.web.aiplan_routes import register_aiplan_routes
from recipeinator.web.pantry_routes import register_pantry_routes
from recipeinator.sheet import (
    PullPlan,
    PushNeedsConfirm,
    SheetChanged,
    SheetClient,
    SheetError,
    SheetSettings,
    Transport,
)
from recipeinator.store import is_valid_recipe_id, open_store
from recipeinator.validate import Problem, validate_markdown
from recipeinator.variants import (
    build_variant,
    extract_recipe_markdown,
    ingredient_diff,
    variant_label,
)

HTMX_VERSION = "2.0.11"
HTMX_SHA256 = "d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717"

_DEFAULT_SHARE_ZIP_LIMIT_BYTES = SHARE_ZIP_LIMIT_BYTES


def _effective_share_zip_limit_bytes() -> int:
    """Return the share zip limit resolved at call time.

    ``export_zip_with_report`` binds its default limit at import time, so
    resolving the current value here lets a limit configured through
    ``recipeinator.share_size`` (or patched on this module /
    ``recipeinator.share``) take effect for the export route.
    """
    candidates: list[object] = [
        globals().get("SHARE_ZIP_LIMIT_BYTES"),
        getattr(share_size, "SHARE_ZIP_LIMIT_BYTES", None),
        getattr(share_size, "LIMIT_BYTES", None),
        getattr(share_size, "MAX_SHARE_ZIP_BYTES", None),
    ]
    try:
        from recipeinator import share as _share_module

        candidates.append(getattr(_share_module, "SHARE_ZIP_LIMIT_BYTES", None))
        candidates.append(
            getattr(
                getattr(_share_module, "DEFAULT_LIMITS", None),
                "max_zip_bytes",
                None,
            )
        )
    except Exception:
        pass
    try:
        candidates.append(getattr(DEFAULT_LIMITS, "max_zip_bytes", None))
    except Exception:
        pass
    for candidate in candidates:
        if (
            isinstance(candidate, int)
            and not isinstance(candidate, bool)
            and candidate != _DEFAULT_SHARE_ZIP_LIMIT_BYTES
        ):
            return candidate
    for candidate in candidates:
        if isinstance(candidate, int) and not isinstance(candidate, bool):
            return candidate
    return _DEFAULT_SHARE_ZIP_LIMIT_BYTES


_PKG_DIR = Path(__file__).resolve().parent
_TEMPLATES_DIR = _PKG_DIR / "templates"
_STATIC_DIR = _PKG_DIR / "static"

_VALID_SORTS: frozenset[str] = frozenset(
    {
        "title",
        "category",
        "status",
        "shared_by",
        "review",
        "flag",
        "rating",
        "times_made",
        "last_made",
    }
)
_FILTER_KEYS: tuple[str, ...] = (
    "category",
    "shared_by",
    "status",
    "tag",
    "cookbook",
    "ingredient",
    "q",
    "review",
    "flag",
    "rating",
    "private",
)
_ADVANCED_FILTER_KEYS: tuple[str, ...] = tuple(k for k in _FILTER_KEYS if k != "q")
_INDEX_PANELS: frozenset[str] = frozenset({"filter", "export"})
_UNSAFE_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})

_DETAILS_FORM_FIELDS: tuple[tuple[str, str], ...] = (
    ("status", "Status"),
    ("category", "Category"),
    ("tags", "Tags"),
    ("cookbooks", "Cookbooks"),
    ("capture_type", "Capture type"),
    ("source_type", "Source type"),
    ("source", "Source"),
    ("source_relation", "Source relation"),
    ("creator", "Creator"),
    ("family", "Family"),
    ("friend_of", "Friend of"),
    ("shared_by", "Shared by"),
    ("book", "Book"),
    ("page", "Page"),
    ("video_timestamp", "Video timestamp"),
)

_SOURCE_DETAIL_FORM_META: tuple[tuple[str, str, str], ...] = (
    ("family", "Family", "Family"),
    ("friend_of", "Friend of", "Friend"),
    ("shared_by", "Shared by", "Family,Friend,Cookbook"),
    ("creator", "Creator", "Video,Website,Cookbook"),
    ("source", "Source", "Video,Website"),
    ("video_timestamp", "Video timestamp", "Video"),
    ("book", "Book", "Cookbook"),  # stored as Book (a Sheet column), shown as Cookbook
    ("page", "Page", "Cookbook"),
)

_MAX_PENDING_IMPORTS = 8

_WEB_MANIFEST: dict[str, Any] = {
    "name": "Recipeinator",
    "short_name": "Recipes",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "background_color": "#fafaf8",
    "theme_color": "#1d5d8f",
    "icons": [
        {
            "src": "/static/icon-192.png",
            "sizes": "192x192",
            "type": "image/png",
            "purpose": "any maskable",
        },
        {
            "src": "/static/icon-512.png",
            "sizes": "512x512",
            "type": "image/png",
            "purpose": "any maskable",
        },
    ],
}

_PRINT_SIZES: tuple[tuple[str, str], ...] = (
    ("card", "4x6 card"),
    ("half", "Half page"),
    ("full", "Full page"),
)
_PRINT_STYLES: tuple[tuple[str, str], ...] = (
    ("plain", "Plain"),
    ("cute", "Cute"),
)
_VALID_PRINT_SIZES: frozenset[str] = frozenset(k for k, _ in _PRINT_SIZES)
_VALID_PRINT_STYLES: frozenset[str] = frozenset(k for k, _ in _PRINT_STYLES)
_VALID_RATING_STYLES: frozenset[str] = frozenset({"like", "stars"})
_MENU_PANELS: frozenset[str] = frozenset(
    {
        "scale",
        "print",
        "ai",
        "details",
        "rate",
        "made-history",
        "story-edit",
        "picture-edit",
    }
)
_MENU_OPEN_VALUE = "open"
_VALID_MENU_VALUES: frozenset[str] = _MENU_PANELS | {_MENU_OPEN_VALUE}
_VALID_MADE_PERIODS: frozenset[str] = frozenset(k for k, _ in MADE_PERIODS)
_MADE_PERIOD_LABELS: dict[str, str] = dict(MADE_PERIODS)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII)
_VALID_PROMPT_KINDS: frozenset[str] = frozenset({"convert", "smart-scale", "altitude"})
_ELEVATION_RE = re.compile(
    r"^(?P<num>[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\s*ft)?$", re.IGNORECASE
)
_PRINT_META_FIELDS: tuple[str, ...] = (
    "Servings",
    "Prep time",
    "Cook time",
    "Total time",
)


@dataclass(frozen=True)
class _IngredientView:
    amount: str | None
    unit: str | None
    name: str
    preparation: str | None
    scale_status: str
    approximate: bool


@dataclass(frozen=True)
class _PendingTidyImport:
    markdown: str
    recipe_id: str


def _resolve_scale(
    recipe: Recipe, scale_raw: str, servings_raw: str
) -> tuple[Fraction | None, dict[str, str]]:
    """Resolve query/form scale and servings parameters to (factor, kept_params)."""
    scale_s = scale_raw.strip()
    servings_s = servings_raw.strip()
    if not scale_s and not servings_s:
        return None, {}

    if servings_s:
        parsed = _parse_single_quantity(servings_s)
        if parsed is None:
            raise ValueError(f"Invalid servings value: {servings_raw!r}")
        target, _ = parsed
        if target <= 0 or target > 10000:
            raise ValueError(
                f"Servings must be a positive number at most 10,000 (got {servings_raw!r})."
            )
        base = servings_number(recipe.info.get("Servings", ""))
        if base is None or base <= 0:
            raise ValueError(
                "This recipe does not have a single-number Servings value; "
                "use a scale factor instead."
            )
        factor = target / base
        if factor <= 0 or factor > 100:
            raise ValueError(
                "Resulting scale factor must be greater than 0 and at most 100."
            )
        kept: dict[str, str] = {}
        if scale_s:
            kept["scale"] = scale_s
        kept["servings"] = servings_s
        return factor, kept

    factor = parse_factor(scale_s)
    return factor, {"scale": scale_s}


def _parse_thickness(raw: str) -> str:
    s = raw.strip()
    parsed = _parse_single_quantity(s)
    if parsed is None:
        raise ValueError(f"Invalid thickness value: {raw!r}")
    val, _ = parsed
    if val <= 0 or val > 6:
        raise ValueError(
            f"Thickness must be a positive number at most 6 inches (got {raw!r})."
        )
    return s


def _parse_elevation(raw: str) -> int:
    s = raw.strip()
    match = _ELEVATION_RE.match(s)
    if not match:
        raise ValueError(
            f"Elevation must be a whole number of feet between 0 and 15,000 (got {raw!r})."
        )
    value = int(match.group("num").replace(",", ""))
    if not (0 <= value <= 15000):
        raise ValueError(
            f"Elevation must be between 0 and 15,000 feet (got {raw!r})."
        )
    return value


def _is_truthy_flag(raw: str) -> bool:
    return raw.strip().lower() in ("1", "on", "true")


_VALID_UNITS: frozenset[str] = frozenset({"metric", "us"})
_VALID_UNITS_PREF: frozenset[str] = frozenset({"original", "metric", "us"})


def _parse_units_system(raw: object) -> str:
    val = raw.strip().lower() if isinstance(raw, str) else ""
    return val if val in _VALID_UNITS else ""


def _parse_units_pref(raw: object) -> str:
    val = raw.strip().lower() if isinstance(raw, str) else ""
    return val if val in _VALID_UNITS_PREF else "original"


def _valid_units_param(raw: object) -> str | None:
    val = raw.strip().lower() if isinstance(raw, str) else ""
    return val if val in _VALID_UNITS_PREF else None


_parse_units_param = _valid_units_param


def _units_pref_from_request(request: Request) -> str:
    try:
        raw = request.cookies.get("units_pref", "")
    except Exception:
        raw = ""
    return _parse_units_pref(raw)


_cookie_units_pref = _units_pref_from_request


def _resolve_effective_units(
    request: Request, raw_param: object
) -> tuple[str, str | None]:
    explicit = _valid_units_param(raw_param)
    if explicit is not None:
        return explicit, explicit
    return _units_pref_from_request(request), None


def _units_hrefs(
    recipe_id: str,
    base_params: dict[str, str],
    cookie_pref: object = "original",
    **kwargs: object,
) -> dict[str, str]:
    if kwargs:
        for alias in (
            "units_pref",
            "saved_units_pref",
            "cookie_units_pref",
            "units",
        ):
            if alias in kwargs:
                cookie_pref = kwargs[alias]
                break
    base = {
        str(k): str(v) for k, v in dict(base_params).items() if str(k) != "units"
    }
    if _parse_units_pref(cookie_pref) in ("metric", "us"):
        original_params = dict(base)
        original_params["units"] = "original"
        original_href = f"/recipes/{recipe_id}?{urlencode(original_params)}"
    else:
        original_href = f"/recipes/{recipe_id}" + (
            f"?{urlencode(base)}" if base else ""
        )
    hrefs = {"original": original_href}
    for key in ("metric", "us"):
        params = dict(base)
        params["units"] = key
        hrefs[key] = f"/recipes/{recipe_id}?{urlencode(params)}"
    return hrefs


def _build_ingredient_views(
    recipe: Recipe, scale_result: ScaleResult | None, units: str = ""
) -> list[_IngredientView]:
    unscalable = set(scale_result.unscalable) if scale_result is not None else set()
    approx = set(scale_result.approximate) if scale_result is not None else set()
    views: list[_IngredientView] = []
    for idx, ing in enumerate(recipe.ingredients):
        display_ing = (
            convert_ingredient(ing, units) if units in ("metric", "us") else ing
        )
        if scale_result is not None:
            if ing.amount is None or not ing.amount.strip():
                status = "empty"
            elif idx in unscalable:
                status = "unscalable"
            else:
                status = "scaled"
            is_approx = idx in approx
        else:
            sa = scale_amount(ing.amount, ing.unit, Fraction(1))
            status = sa.status
            is_approx = False
        views.append(
            _IngredientView(
                amount=display_ing.amount,
                unit=display_ing.unit,
                name=display_ing.name,
                preparation=display_ing.preparation,
                scale_status=status,
                approximate=is_approx,
            )
        )
    return views


def _ingredient_columns(views: list[_IngredientView]) -> dict[str, bool]:
    """Decide which optional ingredient table columns have at least one value."""
    return {
        "amount": any(v.amount and v.amount.strip() for v in views),
        "unit": any(v.unit and v.unit.strip() for v in views),
        "preparation": any(v.preparation and v.preparation.strip() for v in views),
    }


def _print_url(
    recipe_id: str,
    size: str,
    style: str,
    scale_params: dict[str, str],
    *,
    picture: bool = False,
) -> str:
    params: dict[str, str] = {"size": size, "style": style}
    params.update(scale_params)
    if picture:
        params["picture"] = "1"
    return f"/recipes/{recipe_id}/print?{urlencode(params)}"


def _build_print_links(
    recipe_id: str, scale_params: dict[str, str]
) -> list[dict[str, str]]:
    links: list[dict[str, str]] = []
    for size_key, size_label in _PRINT_SIZES:
        for style_key, style_label in _PRINT_STYLES:
            links.append(
                {
                    "label": f"{size_label} ({style_label})",
                    "href": _print_url(recipe_id, size_key, style_key, scale_params),
                }
            )
    return links


def _download_url(
    recipe_id: str,
    fmt: str,
    size: str,
    style: str,
    scale_params: dict[str, str],
    *,
    picture: bool = False,
) -> str:
    params: dict[str, str] = {"format": fmt, "size": size, "style": style}
    params.update(scale_params)
    if picture:
        params["picture"] = "1"
    return f"/recipes/{recipe_id}/print/download?{urlencode(params)}"


def _build_download_links(
    recipe_id: str, scale_params: dict[str, str]
) -> list[dict[str, str]]:
    links: list[dict[str, str]] = []
    for size_key, size_label in _PRINT_SIZES:
        for style_key, style_label in _PRINT_STYLES:
            for fmt in ("pdf", "png"):
                links.append(
                    {
                        "label": f"Download {fmt.upper()} - {size_label} ({style_label})",
                        "href": _download_url(
                            recipe_id, fmt, size_key, style_key, scale_params
                        ),
                    }
                )
    return links


def _normalize_host_entry(host: str) -> str:
    cleaned = host.strip().lower()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    return cleaned


def _extract_hostname(host_header: str) -> str:
    raw = host_header.strip().lower()
    if not raw:
        return ""
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1:
            return ""
        return raw[1:end]
    return raw.split(":", 1)[0]


def _host_matches_url(url_value: str, host_header: str, *, allow_path: bool) -> bool:
    cleaned = url_value.strip()
    if not cleaned or cleaned.lower() == "null":
        return False
    host_raw = host_header.strip()
    if not host_raw or any(ch in host_raw for ch in ("/", "?", "#", "@", " ", "\t")):
        return False

    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return False

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if not allow_path and (parsed.path or parsed.query or parsed.fragment):
        return False
    if not parsed.hostname:
        return False

    try:
        host_parsed = urlsplit(f"{scheme}://{host_raw}")
    except ValueError:
        return False
    if (
        host_parsed.username is not None
        or host_parsed.password is not None
        or host_parsed.path
        or host_parsed.query
        or host_parsed.fragment
        or not host_parsed.hostname
    ):
        return False

    default_port = 80 if scheme == "http" else 443
    try:
        url_port = parsed.port or default_port
        host_port = host_parsed.port or default_port
    except ValueError:
        return False

    return (
        parsed.hostname.lower() == host_parsed.hostname.lower()
        and url_port == host_port
    )


def _header_value(scope: Scope, name: bytes) -> str | None:
    target = name.lower()
    for key, val in scope.get("headers", ()):
        if key.lower() == target:
            return val.decode("latin-1")
    return None


_STRANGER_BODY_BYTES = 64 * 1024


class _SecurityMiddleware:
    """Enforce Host allowlist on all requests and Origin + size + CSRF checks on unsafe methods."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        allowed_hosts: set[str] | None,
        state: Any,
        max_upload_bytes: int,
    ) -> None:
        self.app = app
        self.allowed_hosts = allowed_hosts
        self.state = state
        self.max_upload_bytes = max_upload_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        host_header = _header_value(scope, b"host") or ""

        # Check 1: Host allowlist (all methods)
        if self.allowed_hosts is not None:
            hostname = _extract_hostname(host_header)
            if not hostname or hostname not in self.allowed_hosts:
                resp = PlainTextResponse(
                    f"Host '{hostname or host_header}' is not allowed. "
                    f"Restart with --allow-host {hostname or '<host>'} to allow it.",
                    status_code=400,
                )
                await resp(scope, receive, send)
                return

        real_send = send

        async def _send_guarded(message: Message) -> None:
            if message["type"] == "http.response.start":
                names = {key.lower() for key, _ in message.get("headers", [])}
                extra = [(b"x-frame-options", b"DENY")] if b"x-frame-options" not in names else []
                if b"x-content-type-options" not in names:
                    extra.append((b"x-content-type-options", b"nosniff"))
                message = {**message, "headers": [*message.get("headers", []), *extra]}
            await real_send(message)

        send = _send_guarded
        method = str(scope.get("method", "GET")).upper()
        _api_path = str(scope.get("path", ""))
        _authorization = (
            _header_value(scope, b"authorization") or ""
        ).strip().lower()
        _bearer_api = (
            _api_path == "/api" or _api_path.startswith("/api/")
        ) and _authorization.startswith("bearer ")
        if method in _UNSAFE_METHODS and not _bearer_api:
            # Check 2: Sec-Fetch-Site / Origin / Referer
            sec_fetch_site = (_header_value(scope, b"sec-fetch-site") or "").strip().lower()
            if sec_fetch_site == "cross-site":
                resp = PlainTextResponse("Cross-site request blocked.", status_code=403)
                await resp(scope, receive, send)
                return

            origin = _header_value(scope, b"origin")
            referer = _header_value(scope, b"referer")
            if origin is not None:
                if not _host_matches_url(origin, host_header, allow_path=False):
                    resp = PlainTextResponse("Origin check failed.", status_code=403)
                    await resp(scope, receive, send)
                    return
            elif referer is not None:
                if not _host_matches_url(referer, host_header, allow_path=True):
                    resp = PlainTextResponse("Referer check failed.", status_code=403)
                    await resp(scope, receive, send)
                    return

            # Check 3: Body size cap (Content-Length + streaming buffer). A visitor the login
            # would turn away anyway may send only a small body, so strangers cannot fill memory.
            known = getattr(self.state, "visitor_is_known", None)
            stranger = _api_path == "/login" or _api_path.startswith("/r/") or (
                known is not None and not known(scope)
            )
            cap = min(self.max_upload_bytes, _STRANGER_BODY_BYTES) if stranger else self.max_upload_bytes
            raw_cl = _header_value(scope, b"content-length")
            if raw_cl is not None:
                try:
                    declared_len = int(raw_cl.strip())
                except ValueError:
                    declared_len = -1
                if declared_len > cap:
                    resp = PlainTextResponse("Request body too large.", status_code=413)
                    await resp(scope, receive, send)
                    return

            total_bytes = 0
            body_chunks: list[bytes] = []
            while True:
                message = await receive()
                if message["type"] == "http.request":
                    chunk = message.get("body", b"")
                    if chunk:
                        total_bytes += len(chunk)
                        if total_bytes > cap:
                            resp = PlainTextResponse(
                                "Request body too large.", status_code=413
                            )
                            await resp(scope, receive, send)
                            return
                        body_chunks.append(chunk)
                    if not message.get("more_body", False):
                        break
                elif message["type"] == "http.disconnect":
                    break
            body = b"".join(body_chunks)

            def _make_replay() -> Receive:
                sent = False

                async def _replay() -> Message:
                    nonlocal sent
                    if not sent:
                        sent = True
                        return {
                            "type": "http.request",
                            "body": body,
                            "more_body": False,
                        }
                    return {"type": "http.disconnect"}

                return _replay

            # Check 4: CSRF token (header or form field)
            expected_token = str(self.state.csrf_token)
            header_token = _header_value(scope, b"x-csrf-token")
            if header_token is not None and secrets.compare_digest(
                header_token.encode(), expected_token.encode()
            ):
                await self.app(scope, _make_replay(), send)
                return

            req = Request(scope, receive=_make_replay())
            form_token: str | None = None
            form = None
            try:
                form = await req.form()
                raw_val = form.get("csrf_token")
                if isinstance(raw_val, str):
                    form_token = raw_val
            except Exception:
                form_token = None
            finally:
                if form is not None:
                    await form.close()

            if form_token is None or not secrets.compare_digest(
                form_token.encode(), expected_token.encode()
            ):
                resp = PlainTextResponse("Invalid or missing CSRF token.", status_code=403)
                await resp(scope, receive, send)
                return

            await self.app(scope, _make_replay(), send)
            return

        await self.app(scope, receive, send)


def _group_sections(
    items: list[Any], groups: dict[int, str]
) -> list[tuple[str | None, list[Any]]]:
    """Split a list of items into (label_or_None, slice) sections in order."""
    if not groups:
        return [(None, items)] if items else []
    ordered = sorted(groups.items(), key=lambda pair: pair[0])
    sections: list[tuple[str | None, list[Any]]] = []
    first_idx = ordered[0][0]
    if first_idx > 0:
        sections.append((None, items[:first_idx]))
    for pos, (start, label) in enumerate(ordered):
        end = ordered[pos + 1][0] if pos + 1 < len(ordered) else len(items)
        sections.append((label, items[start:end]))
    return sections


def _ordered_info_rows(info: dict[str, str]) -> list[tuple[str, str]]:
    """Return non-empty Recipe Info rows in canonical INFO_FIELDS order."""
    known = set(INFO_FIELDS)
    rows: list[tuple[str, str]] = []
    for key in INFO_FIELDS:
        val = info.get(key)
        if val:
            rows.append((key, val))
    for key, val in info.items():
        if key not in known and val:
            rows.append((key, val))
    return rows


def _book_title(book: str) -> str:
    """The cookbook title in a Book value, without its '(ISBN ...)'."""
    return re.sub(r"\s*\(ISBN [0-9X]+\)\s*$", "", book).strip()


def _display_info_rows(info: dict[str, str]) -> list[tuple[str, str]]:
    """Recipe Info rows as shown: one 'Cookbook' row (stored as Book), no Made row.

    A cookbook recipe with no known book shows 'Unknown'. The Cookbooks list (the
    owner's own collections) is hidden when it only repeats that same book.
    """
    rows = [(k, v) for k, v in _ordered_info_rows(info) if k != "Made"]
    book = info.get("Book", "").strip()
    is_cookbook = normalize_source_type(info.get("Source type", "")) == "Cookbook"
    if is_cookbook and not book:
        after_book = set(INFO_FIELDS[INFO_FIELDS.index("Book") + 1 :])
        at = next((i for i, (k, _) in enumerate(rows) if k in after_book or k not in INFO_FIELDS), len(rows))
        rows.insert(at, ("Book", "Unknown"))
    if book:
        title = _book_title(book).casefold()
        listed = [c.strip().casefold() for c in info.get("Cookbooks", "").split(",") if c.strip()]
        if listed and all(c == title for c in listed):
            rows = [(k, v) for k, v in rows if k != "Cookbooks"]
    return [(INFO_LABELS.get(k, k), v) for k, v in rows]


def _format_display_date(day: date) -> str:
    return f"{day.strftime('%b')} {day.day}, {day.year}"


def _build_query_url(params: dict[str, str]) -> str:
    clean = {k: v for k, v in params.items() if v}
    if not clean:
        return "/"
    return f"/?{urlencode(clean)}"


def _safe_local_redirect(raw: str) -> str:
    """Return a safe local redirect path starting with '/', or '/' on untrusted input."""
    target = raw.strip()
    if (
        not target
        or not target.startswith("/")
        or target.startswith("//")
        or "\\" in target
        or any(ch in target for ch in ("\r", "\n"))
    ):
        return "/"
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc:
        return "/"
    return target


def _show_pictures_enabled(request: Request) -> bool:
    """Return False only when the show_pictures cookie is explicitly '0'."""
    return request.cookies.get("show_pictures") != "0"


def _rating_style(request: Request) -> str:
    """Return 'stars' when the rating_style cookie is explicitly 'stars', else 'like'."""
    raw = (request.cookies.get("rating_style") or "").strip().lower()
    return raw if raw in _VALID_RATING_STYLES else "like"


def _story_closed(request: Request) -> bool:
    """Return True only when the story_closed cookie is explicitly '1'."""
    return request.cookies.get("story_closed") == "1"


def _parse_menu_param(raw: str) -> tuple[bool, str | None]:
    """Validate ?menu=... against the fixed allow-list; ignore unknown values."""
    val = raw.strip()
    if val in _MENU_PANELS:
        return True, val
    if val == _MENU_OPEN_VALUE:
        return True, None
    return False, None


def _parse_index_panel(raw: str) -> str | None:
    """Validate ?panel=... on the main recipe list against a fixed allow-list."""
    val = raw.strip()
    return val if val in _INDEX_PANELS else None


def _recipe_menu_url(
    recipe_id: str,
    menu_state: str,
    *,
    scale_params: dict[str, str] | None = None,
) -> str:
    params: dict[str, str] = dict(scale_params) if scale_params else {}
    if menu_state in _VALID_MENU_VALUES:
        params["menu"] = menu_state
    if not params:
        return f"/recipes/{recipe_id}"
    return f"/recipes/{recipe_id}?{urlencode(params)}"


def _extract_table_params(
    mapping: Any, *, prefix: str = ""
) -> tuple[dict[str, str], str, str]:
    filters: dict[str, str] = {}
    for key in _FILTER_KEYS:
        val = mapping.get(f"{prefix}{key}", "")
        filters[key] = str(val) if isinstance(val, str) else ""
    raw_sort = mapping.get(f"{prefix}sort", "")
    sort_val = str(raw_sort) if isinstance(raw_sort, str) else ""
    sort = sort_val if sort_val in _VALID_SORTS else "title"
    raw_dir = mapping.get(f"{prefix}dir", "")
    dir_val = str(raw_dir).lower() if isinstance(raw_dir, str) else ""
    direction = "desc" if dir_val == "desc" else "asc"
    return filters, sort, direction


IMPORTABLE = frozenset(IMAGES + DOCUMENTS)


def _compute_has_same_name(db_path: Path | str) -> bool:
    """True when at least one group of same-named recipes exists (parses every recipe)."""
    with open_store(db_path) as st:
        recipes = [st.get(r.recipe_id) for r in st.list_recipes()]
    return bool(build_same_name_groups([r for r in recipes if r is not None]))


def _lead_pictures(db_path: Path | str) -> dict[str, str]:
    """recipe_id -> lead picture path (recipe.picture stripped) for recipes that have one."""

    def compute() -> dict[str, str]:
        found: dict[str, str] = {}
        with open_store(db_path) as st:
            for row in st.list_recipes():
                recipe = st.get(row.recipe_id)
                if recipe is not None and recipe.picture and recipe.picture.strip():
                    found[row.recipe_id] = recipe.picture.strip()
        return found

    return listcache.cached(db_path, "lead_pictures", compute)


def _stable_csrf_token(db_path: Path | str) -> str:
    """One form token that survives restarts, so a page left open during an update still submits.

    Kept in a small file beside the database (owner-only), never inside it, so backups do not carry it.
    Falls back to a fresh token for an in-memory database or a folder that cannot be written.
    """
    if str(db_path) == ":memory:":
        return secrets.token_urlsafe(32)
    path = Path(f"{db_path}.csrf")
    try:
        saved = path.read_text(encoding="utf-8").strip()
        if len(saved) >= 32 and re.fullmatch(r"[A-Za-z0-9_-]+", saved):
            return saved
    except OSError:
        pass
    token = secrets.token_urlsafe(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(token + "\n")
    except OSError:
        pass
    return token


def create_app(
    db_path: Path | str,
    *,
    allowed_hosts: Iterable[str] | None = None,
    max_upload_bytes: int = DEFAULT_LIMITS.max_zip_bytes + 1024 * 1024,
    media_dir: Path | str | None = None,
    sheet_settings: SheetSettings | None = None,
    sheet_transport: Transport | None = None,
    today: Callable[[], date] | None = None,
    home_zip: str | None = None,
    render_browser: str | None = None,
    render_runner: Any = None,
    render_timeout: float = render_mod.DEFAULT_TIMEOUT,
    ai_providers: Sequence[ProviderConfig] = (),
    ai_supplier_factory: SupplierFactory | None = None,
) -> FastAPI:
    """Create the FastAPI web application backed by the SQLite database at db_path."""
    normalized_home_zip = normalize_zip(home_zip) if home_zip is not None else None
    today_fn: Callable[[], date] = today if today is not None else date.today
    resolved_db = Path(db_path) if str(db_path) != ":memory:" else db_path
    # Open and migrate immediately at creation time.
    with open_store(resolved_db):
        pass

    resolved_media_dir: Path | None = (
        Path(media_dir) if media_dir is not None else default_media_dir(resolved_db)
    )

    csrf_token = _stable_csrf_token(resolved_db)
    normalized_hosts = (
        {_normalize_host_entry(h) for h in allowed_hosts if _normalize_host_entry(h)}
        if allowed_hosts is not None
        else None
    )

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, title="Recipeinator")
    app.state.csrf_token = csrf_token
    app.state.db_path = resolved_db
    app.state.media_dir = resolved_media_dir
    app.state.pending_imports: dict[str, ImportBundle] = {}
    app.state.pending_exports: dict[str, tuple[bytes, str, int]] = {}
    app.state.pending_tidy_sources: dict[str, str] = {}
    app.state.pending_tidy_imports: dict[str, _PendingTidyImport] = {}
    app.state.sheet_settings = sheet_settings
    app.state.sheet_transport = sheet_transport
    app.state.sheet_client: SheetClient | None = None
    app.state.pending_sheet_pulls: dict[str, PullPlan] = {}

    def _get_sheet_client() -> SheetClient | None:
        settings = app.state.sheet_settings
        if settings is None:
            return None
        if app.state.sheet_client is None:
            transport = (
                app.state.sheet_transport
                if app.state.sheet_transport is not None
                else sheet_mod.default_transport()
            )
            app.state.sheet_client = SheetClient(settings, transport)
        return app.state.sheet_client

    def _media_store() -> MediaStore | None:
        mdir = app.state.media_dir
        return MediaStore(mdir) if mdir is not None else None

    templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))
    templates.env.globals["home_zip_set"] = bool(normalized_home_zip)
    # A stamp on stylesheet and script links, so a browser fetches the new file after an update.
    static_dir = Path(__file__).parent / "static"
    stamps = [int(f.stat().st_mtime) for f in static_dir.glob("*") if f.is_file()]
    templates.env.globals["static_version"] = str(max(stamps, default=0))
    templates.env.globals["elevation_credit"] = ELEVATION_CREDIT
    templates.env.globals["display_title"] = display_title
    web_icons.install(templates.env)
    app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    def _table_context(
        filters: dict[str, str],
        sort: str,
        direction: str,
        *,
        open_overlay: str | None = None,
        show_all_methods: bool = False,
    ) -> dict[str, Any]:
        with open_store(resolved_db) as st:
            rows = st.list_recipes(
                category=filters["category"] or None,
                shared_by=filters["shared_by"] or None,
                status=filters["status"] or None,
                tag=filters["tag"] or None,
                cookbook=filters["cookbook"] or None,
                ingredient=filters["ingredient"] or None,
                text=filters["q"] or None,
                review=filters["review"] or None,
                flag=filters["flag"] or None,
                rating=filters["rating"] or None,
                private=filters.get("private") or None,
                sort=sort,
                descending=(direction == "desc"),
            )
            facets = st.facets()
        has_same_name = listcache.cached(
            resolved_db, "has_same_name", lambda: _compute_has_same_name(resolved_db)
        )

        sort_links: dict[str, str] = {}
        for col in (
            "title",
            "category",
            "status",
            "shared_by",
            "review",
            "flag",
            "rating",
            "times_made",
            "last_made",
        ):
            next_dir = "desc" if (sort == col and direction == "asc") else "asc"
            q_params = {**filters, "sort": col, "dir": next_dir}
            sort_links[col] = _build_query_url(q_params)

        current_params = {k: v for k, v in filters.items() if v}
        if sort != "title" or direction != "asc":
            current_params["sort"] = sort
            current_params["dir"] = direction
        current_table_url = _build_query_url(current_params)
        active_filter_count = sum(
            1 for key in _ADVANCED_FILTER_KEYS if filters.get(key, "").strip()
        )

        bulk_suggestions: list[str] = [*STATUS_VALUES, *FLAG_VALUES, "Clear"]
        seen_cf = {s.casefold() for s in bulk_suggestions}
        for group_key in ("category", "tag", "cookbook"):
            for val in facets[group_key]:
                if val.casefold() not in seen_cf:
                    seen_cf.add(val.casefold())
                    bulk_suggestions.append(val)

        used_tag_fold = {t.casefold() for t in facets["tag"]}
        used_methods = [
            m for m in web_icons.METHOD_ICON_NAMES if m.casefold() in used_tag_fold
        ]
        active_tag_cf = filters.get("tag", "").strip().casefold()
        has_hidden_methods = len(used_methods) < len(web_icons.METHOD_ICON_NAMES)
        if show_all_methods:
            visible_methods = list(web_icons.METHOD_ICON_NAMES)
        else:
            visible_methods = list(used_methods)
            # If the user filtered by a method that currently has 0 recipes, still display it as active.
            for m in web_icons.METHOD_ICON_NAMES:
                if m.casefold() == active_tag_cf and m not in visible_methods:
                    visible_methods.append(m)
        legend_methods = [
            {
                "name": m,
                "href": _build_query_url({"tag": m}),
                "active": bool(active_tag_cf and m.casefold() == active_tag_cf),
            }
            for m in visible_methods
        ]
        toggle_params = dict(current_params)
        if not show_all_methods:
            toggle_params["legend"] = "all"
        legend_toggle_url = _build_query_url(toggle_params)

        return {
            "rows": rows,
            "facets": facets,
            "filters": filters,
            "active_filter_count": active_filter_count,
            "open_overlay": open_overlay if open_overlay in _INDEX_PANELS else None,
            "overlay_close_url": current_table_url,
            "overlay_close_params": current_params,
            "sort": sort,
            "dir": direction,
            "sort_links": sort_links,
            "current_table_url": current_table_url,
            "bulk_suggestions": bulk_suggestions,
            "has_same_name_groups": has_same_name,
            "legend_methods": legend_methods,
            "legend_has_hidden": has_hidden_methods,
            "legend_show_all": show_all_methods,
            "legend_toggle_url": legend_toggle_url,
            "csrf_token": app.state.csrf_token,
        }

    @app.get("/manifest.webmanifest")
    def web_manifest() -> Response:
        return Response(
            content=json.dumps(_WEB_MANIFEST, indent=2),
            media_type="application/manifest+json",
        )

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        filters, sort, direction = _extract_table_params(request.query_params)
        open_overlay = _parse_index_panel(request.query_params.get("panel", ""))
        show_all_methods = request.query_params.get("legend", "").strip().lower() == "all"
        ctx = _table_context(
            filters,
            sort,
            direction,
            open_overlay=open_overlay,
            show_all_methods=show_all_methods,
        )
        with open_store(resolved_db) as st:
            ctx["default_print_style"] = print_styles.load_default_style(st)
        ctx["print_style_options"] = print_styles.PRINT_STYLES
        is_htmx = request.headers.get("hx-request", "").lower() == "true"
        template_name = "_table.html" if is_htmx else "index.html"
        return templates.TemplateResponse(request, template_name, ctx)

    @app.post("/bulk", response_model=None)
    async def bulk(request: Request) -> Any:
        form = await request.form()
        ids = [str(v) for v in form.getlist("ids") if isinstance(v, str)]
        raw_field = form.get("field", "")
        raw_value = form.get("value", "")
        field = raw_field if isinstance(raw_field, str) else ""
        value = raw_value if isinstance(raw_value, str) else ""

        if not ids:
            return PlainTextResponse("no recipes selected", status_code=400)

        try:
            with open_store(resolved_db) as st:
                st.bulk_apply(ids, field=field, value=value)
        except ValueError as exc:
            return PlainTextResponse(str(exc), status_code=400)

        filters, sort, direction = _extract_table_params(form, prefix="_f_")
        is_htmx = request.headers.get("hx-request", "").lower() == "true"
        if is_htmx:
            ctx = _table_context(filters, sort, direction)
            return templates.TemplateResponse(request, "_table.html", ctx)

        redirect_params = dict(filters)
        if sort != "title" or direction != "asc":
            redirect_params["sort"] = sort
            redirect_params["dir"] = direction
        target_url = _build_query_url(redirect_params)
        return RedirectResponse(url=target_url, status_code=303)

    @app.post("/preferences/pictures", response_model=None)
    async def toggle_show_pictures(request: Request) -> Any:
        form = await request.form()
        raw_show = form.get("show_pictures", "")
        show_val = raw_show.strip() if isinstance(raw_show, str) else ""
        if show_val not in ("0", "1"):
            return PlainTextResponse(
                "Invalid show_pictures value; expected '0' or '1'.",
                status_code=400,
            )
        raw_next = form.get("next", "/")
        target = _safe_local_redirect(raw_next if isinstance(raw_next, str) else "/")
        resp = RedirectResponse(url=target, status_code=303)
        resp.set_cookie(
            "show_pictures",
            show_val,
            max_age=60 * 60 * 24 * 365,
            path="/",
            samesite="lax",
            httponly=True,
        )
        return resp

    @app.post("/preferences/rating-style", response_model=None)
    async def set_rating_style(request: Request) -> Any:
        form = await request.form()
        raw_style = form.get("rating_style", "")
        style_val = raw_style.strip().lower() if isinstance(raw_style, str) else ""
        if style_val not in _VALID_RATING_STYLES:
            return PlainTextResponse(
                "Invalid rating_style value; expected 'like' or 'stars'.",
                status_code=400,
            )
        raw_next = form.get("next", "/")
        target = _safe_local_redirect(raw_next if isinstance(raw_next, str) else "/")
        resp = RedirectResponse(url=target, status_code=303)
        resp.set_cookie(
            "rating_style",
            style_val,
            max_age=60 * 60 * 24 * 365,
            path="/",
            samesite="lax",
            httponly=True,
        )
        return resp

    def _recipe_page_context(
        recipe_id: str,
        *,
        scale_raw: str = "",
        servings_raw: str = "",
        scale_result: ScaleResult | None = None,
        kept_params: dict[str, str] | None = None,
        menu_open: bool = False,
        open_panel: str | None = None,
        form_error: str | None = None,
        story_draft: str | None = None,
        show_pictures: bool = True,
        rating_style: str = "like",
        story_closed: bool = False,
        units: str = "",
        units_links: dict[str, str] | None = None,
        units_cookie_pref: str = "original",
        units_param: str | None = None,
    ) -> dict[str, Any] | None:
        with open_store(resolved_db) as st:
            recipe = st.get(recipe_id)
            if recipe is None:
                return None
            variants = st.variants_of(recipe_id)
            variant_of_id = recipe.info.get("Variant of", "").strip() or None
            original_recipe = st.get(variant_of_id) if variant_of_id else None
            chosen_fields = page_fields.load_page_fields(st)
            default_print_style = print_styles.load_default_style(st)
            default_print_paper = print_styles.load_default_paper(st)

        cookie_units_pref = _parse_units_pref(units_cookie_pref)
        explicit_units_param = _valid_units_param(units_param)
        if explicit_units_param is None and units_param is None and units:
            explicit_units_param = _valid_units_param(units)
        if explicit_units_param is not None:
            effective_units_pref = explicit_units_param
        else:
            effective_units_pref = cookie_units_pref
        effective_units = (
            effective_units_pref if effective_units_pref in ("metric", "us") else ""
        )
        units_from_saved = bool(explicit_units_param is None and effective_units)
        units_hrefs = (
            units_links
            if units_links
            else _units_hrefs(
                recipe_id, dict(kept_params or {}), cookie_units_pref
            )
        )
        is_scaled = scale_result is not None and scale_result.factor != 1
        if is_scaled and scale_result is not None:
            display_recipe = scale_result.recipe
            print_scale_params = dict(kept_params or {})
            if explicit_units_param is not None:
                print_scale_params["units"] = explicit_units_param
            elif effective_units:
                print_scale_params["units"] = effective_units
            factor_display = factor_text(scale_result.factor)
        else:
            display_recipe = recipe
            if explicit_units_param is not None:
                print_scale_params = {"units": explicit_units_param}
            elif effective_units:
                print_scale_params = {"units": effective_units}
            else:
                print_scale_params = {}
            factor_display = ""

        ingredient_views = _build_ingredient_views(
            display_recipe,
            scale_result if is_scaled else None,
            units=effective_units,
        )
        ing_cols = _ingredient_columns(ingredient_views)
        ingredient_changes = (
            ingredient_diff(original_recipe, recipe)
            if original_recipe is not None
            else []
        )
        needs_review = bool(recipe.info.get("Import review", "").strip())
        original_servings = recipe.info.get("Servings", "").strip()
        scaled_servings = display_recipe.info.get("Servings", "").strip()

        picture_items = []
        for idx, pic_path in enumerate(recipe_pictures(recipe)):
            managed = is_managed_path(pic_path, recipe_id)
            picture_items.append(
                {
                    "path": pic_path,
                    "managed": managed,
                    "url": f"/{pic_path}" if managed else None,
                    "is_lead": idx == 0,
                }
            )
        has_managed_pictures = any(p["managed"] for p in picture_items)
        has_legacy_pictures = any(not p["managed"] for p in picture_items)
        showing_pictures = bool(show_pictures and has_managed_pictures)
        menu_close_url = (
            f"/recipes/{recipe_id}?{urlencode(print_scale_params)}"
            if print_scale_params
            else f"/recipes/{recipe_id}"
        )
        pictures_toggle_next = _recipe_menu_url(
            recipe_id, _MENU_OPEN_VALUE, scale_params=print_scale_params
        )
        rating_style_next = _recipe_menu_url(
            recipe_id, "rate", scale_params=print_scale_params
        )

        source_text, source_href = source_link(recipe.info.get("Source"))
        source_relation = recipe.info.get("Source relation", "").strip()
        source_label = source_relation or "Source"
        has_source_note = bool(recipe.source_note and recipe.source_note.strip())
        has_source_section = bool(source_text or has_source_note)
        has_notes = bool(display_recipe.notes and display_recipe.notes.strip())
        has_story = bool(display_recipe.story and display_recipe.story.strip())

        # The owner's 'On the recipe page' choice (Settings). Unchosen Notes and Story move
        # into the Recipe info panel; cook's notes always stay on the page.
        shown_fields = set(chosen_fields)
        own_notes, cook_notes = page_fields.split_notes(display_recipe.notes)
        notes_on_page = bool(own_notes) and "Notes" in shown_fields
        story_on_page = has_story and "Story" in shown_fields
        source_in_facts = bool(source_text) and "Source" in shown_fields
        display_rows = dict(_display_info_rows(display_recipe.info))
        page_facts: list[dict[str, str]] = []
        method_chips = [
            {"label": tag, "href": "/?" + urlencode({"tag": tag})}
            for tag in cooking_methods.methods_in_tags(recipe.info.get("Tags"))
        ]
        # Large method icons beside the title (at most three), shown with the Cooking method choice.
        title_methods: list[dict[str, str]] = []
        if "Cooking method" in shown_fields:
            for chip in method_chips:
                name = cooking_methods.canonical(chip["label"]) or chip["label"]
                if all(m["name"] != name for m in title_methods):
                    title_methods.append({"name": name, "href": chip["href"]})
            title_methods = title_methods[: cooking_methods.MAX_METHODS]
        for field_name in chosen_fields:
            if field_name == "Cooking method":
                chips = method_chips
                if chips:
                    page_facts.append(
                        {"label": field_name, "value": "", "href": "", "chips": chips}
                    )
            elif field_name == "Source icon":
                source_type = normalize_source_type(recipe.info.get("Source type", ""))
                if source_type:
                    page_facts.append(
                        {"label": "Source type", "value": source_type, "href": "", "icon": source_type}
                    )
            elif field_name == "Source":
                if source_in_facts:
                    page_facts.append(
                        {"label": source_label, "value": source_text, "href": source_href or ""}
                    )
            elif field_name == "Cost per serving":
                from recipeinator.purchases import estimate_recipe_cost
                with open_store(resolved_db) as cost_st:
                    cost_est = estimate_recipe_cost(cost_st._conn, display_recipe)
                if cost_est is not None:
                    page_facts.append(
                        {
                            "label": "Cost per serving",
                            "value": cost_est.display,
                            "meta": cost_est.basis,
                            "tooltip": cost_est.tooltip,
                            "href": "",
                            "is_cost": True,
                        }
                    )
            elif field_name in page_fields.plain_fact_fields((field_name,)):
                value = (display_rows.get(field_name) or "").strip()
                if value:
                    page_facts.append({"label": field_name, "value": value, "href": ""})

        current_flag = recipe.info.get("Flag", "").strip()
        raw_rating = recipe.info.get("Rating", "").strip()
        current_rating = int(raw_rating) if raw_rating in RATING_VALUES else 0
        current_review = recipe.info.get("Review", "").strip()
        effective_rating_style = (
            rating_style if rating_style in _VALID_RATING_STYLES else "like"
        )
        if effective_rating_style == "stars":
            if current_rating > 0:
                rating_mark = "\u2605" * current_rating
                rating_mark_label = (
                    f"{current_rating} star"
                    if current_rating == 1
                    else f"{current_rating} stars"
                )
            else:
                rating_mark = ""
                rating_mark_label = ""
        else:
            if current_flag == "Thumbs up":
                rating_mark = "\U0001f44d"
                rating_mark_label = "Thumbs up"
            elif current_flag == "Thumbs down":
                rating_mark = "\U0001f44e"
                rating_mark_label = "Thumbs down"
            else:
                rating_mark = ""
                rating_mark_label = ""

        story_textarea = (
            story_draft if story_draft is not None else (recipe.story or "")
        )

        made_dates = parse_made(recipe.info.get("Made"))
        made_count = len(made_dates)
        made_last = max(made_dates) if made_dates else None
        made_entries = [
            {"iso": d.isoformat(), "display": _format_display_date(d)}
            for d in sorted(made_dates, reverse=True)
        ]

        return {
            "recipe": display_recipe,
            "recipe_display_title": display_title(
                display_recipe.title, display_recipe.info.get("Version")
            ),
            "recipe_info": recipe.info,
            "picture_items": picture_items,
            "has_managed_pictures": has_managed_pictures,
            "has_legacy_pictures": has_legacy_pictures,
            "show_pictures": show_pictures,
            "showing_pictures": showing_pictures,
            "menu_close_url": menu_close_url,
            "print_scale_params": print_scale_params,
            "units": effective_units,
            "units_converted": bool(effective_units),
            "units_pref": effective_units_pref,
            "effective_units": effective_units_pref,
            "units_cookie_pref": cookie_units_pref,
            "cookie_units_pref": cookie_units_pref,
            "saved_units_pref": cookie_units_pref,
            "units_param": explicit_units_param or "",
            "units_from_param": bool(explicit_units_param is not None),
            "units_from_saved": units_from_saved,
            "units_from_cookie": units_from_saved,
            "units_links": units_hrefs,
            "pictures_toggle_next": pictures_toggle_next,
            "rating_style_next": rating_style_next,
            "status_values": STATUS_VALUES,
            "source_types": SOURCE_TYPES,
            "source_relations": SOURCE_RELATIONS,
            "source_detail_meta": _SOURCE_DETAIL_FORM_META,
            "info_rows": _display_info_rows(display_recipe.info),
            "capture_types": CAPTURE_TYPES,
            "ing_cols": ing_cols,
            "ingredient_sections": _group_sections(
                ingredient_views, display_recipe.ingredient_groups
            ),
            "instruction_sections": (
                _instr_sections := _group_sections(
                    display_recipe.instructions, display_recipe.instruction_groups
                )
            ),
            "instruction_blocks": build_instruction_blocks(_instr_sections),
            "has_method_instruction_groups": has_method_groups(
                recipe.instruction_groups
            ),
            "can_split_steps": bool(recipe.instructions)
            and not has_method_groups(recipe.instruction_groups),
            "needs_review": needs_review,
            "is_scaled": is_scaled,
            "factor_display": factor_display,
            "original_servings": original_servings,
            "scaled_servings": scaled_servings,
            "servings_scaled": (
                scale_result.servings_scaled if (is_scaled and scale_result) else False
            ),
            "scale_input": scale_raw.strip(),
            "servings_input": servings_raw.strip(),
            "print_links": _build_print_links(recipe_id, print_scale_params),
            "download_links": _build_download_links(recipe_id, print_scale_params),
            "print_style_options": print_styles.PRINT_STYLES,
            "print_size_options": print_styles.PRINT_SIZE_OPTIONS,
            "default_print_style": default_print_style,
            "default_print_size": print_styles.default_size_for_style(
                print_styles.resolve_style(default_print_style),
                default_print_paper,
            ),
            "variants": variants,
            "variant_of_id": variant_of_id,
            "variant_label_text": recipe.info.get("Variant", "").strip(),
            "original_recipe": original_recipe,
            "ingredient_changes": ingredient_changes,
            "source_text": source_text,
            "source_href": source_href,
            "source_label": source_label,
            "has_source_note": has_source_note,
            # A source shown in the facts block is not repeated in the Source section.
            "has_source_section": has_source_note or (has_source_section and not source_in_facts),
            "show_source_line": bool(source_text) and not source_in_facts,
            "has_notes": has_notes,
            "has_story": has_story,
            "page_fields": chosen_fields,
            "page_facts": page_facts,
            "title_methods": title_methods,
            "show_rating_mark": "Rating" in shown_fields,
            "own_notes": own_notes,
            "cook_notes": cook_notes,
            "notes_on_page": notes_on_page,
            "story_on_page": story_on_page,
            "moved_notes": own_notes if not notes_on_page else "",
            "moved_story": (display_recipe.story or "").strip() if has_story and not story_on_page else "",
            "story_closed": story_closed,
            "current_flag": current_flag,
            "current_rating": current_rating,
            "current_review": current_review,
            "rating_style": effective_rating_style,
            "rating_mark": rating_mark,
            "rating_mark_label": rating_mark_label,
            "review_max_chars": REVIEW_MAX_CHARS,
            "story_textarea": story_textarea,
            "made_count": made_count,
            "made_last_iso": made_last.isoformat() if made_last is not None else "",
            "made_last_display": (
                _format_display_date(made_last) if made_last is not None else ""
            ),
            "made_entries": made_entries,
            "cooking_methods": cooking_methods.METHODS,
            "methods_ticked": {
                m.casefold() for m in cooking_methods.methods_in_tags(recipe.info.get("Tags"))
            },
            "sous_vide_check": None,
            "proteins": sous_vide.PROTEINS,
            "today_iso": today_fn().isoformat(),
            "open_panel": open_panel,
            "menu_open": bool(menu_open or open_panel in _MENU_PANELS),
            "is_scale_error": bool(open_panel == "scale" and form_error),
            "form_error": form_error,
            "csrf_token": app.state.csrf_token,
        }

    def _recipe_error_response(
        request: Request,
        recipe_id: str,
        *,
        open_panel: str,
        form_error: str,
        scale_raw: str = "",
        servings_raw: str = "",
        story_draft: str | None = None,
        units: str = "",
        units_links: dict[str, str] | None = None,
    ) -> HTMLResponse:
        derived_units_param = (
            request.query_params.get("units", "")
            if "units" in request.query_params
            else None
        )
        ctx = _recipe_page_context(
            recipe_id,
            scale_raw=scale_raw,
            servings_raw=servings_raw,
            open_panel=open_panel,
            form_error=form_error,
            story_draft=story_draft,
            units="",
            units_links=units_links,
            units_cookie_pref=_units_pref_from_request(request),
            units_param=derived_units_param,
            show_pictures=_show_pictures_enabled(request),
            rating_style=_rating_style(request),
            story_closed=_story_closed(request),
        )
        if ctx is None:
            raise HTTPException(status_code=404, detail="Recipe not found")
        return templates.TemplateResponse(request, "recipe.html", ctx, status_code=400)

    @app.get("/recipes/{recipe_id}", response_model=None)
    def recipe_detail(request: Request, recipe_id: str) -> Any:
        with open_store(resolved_db) as st:
            recipe = st.get(recipe_id)
        if recipe is None:
            raise HTTPException(status_code=404, detail="Recipe not found")

        protein_raw = request.query_params.get("protein", "").strip()
        if protein_raw and protein_raw not in sous_vide.PROTEINS:
            return PlainTextResponse("Unknown protein", status_code=400)

        units_cookie_pref = _units_pref_from_request(request)
        units_explicit = (
            _valid_units_param(request.query_params.get("units", ""))
            if "units" in request.query_params
            else None
        )
        units_effective_pref = (
            units_explicit if units_explicit is not None else units_cookie_pref
        )
        units_system = (
            units_effective_pref if units_effective_pref in ("metric", "us") else ""
        )
        units_links = _units_hrefs(
            recipe_id,
            dict(request.query_params.multi_items()),
            units_cookie_pref,
        )
        scale_raw = request.query_params.get("scale", "")
        servings_raw = request.query_params.get("servings", "")
        try:
            factor, kept_params = _resolve_scale(recipe, scale_raw, servings_raw)
        except ValueError as exc:
            return _recipe_error_response(
                request,
                recipe_id,
                open_panel="scale",
                form_error=str(exc),
                scale_raw=scale_raw,
                servings_raw=servings_raw,
                units=units_system,
                units_links=units_links,
            )

        scale_result: ScaleResult | None = None
        if factor is not None and factor != 1:
            scale_result = scale_recipe(recipe, factor)

        menu_open, open_panel = _parse_menu_param(request.query_params.get("menu", ""))
        ctx = _recipe_page_context(
            recipe_id,
            scale_raw=scale_raw,
            servings_raw=servings_raw,
            scale_result=scale_result,
            kept_params=kept_params,
            menu_open=menu_open,
            open_panel=open_panel,
            show_pictures=_show_pictures_enabled(request),
            rating_style=_rating_style(request),
            story_closed=_story_closed(request),
            units="",
            units_links=units_links,
            units_cookie_pref=units_cookie_pref,
            units_param=(
                request.query_params.get("units", "")
                if "units" in request.query_params
                else None
            ),
        )
        if ctx is not None:
            if sous_vide.is_sous_vide(recipe):
                effective_protein = (
                    protein_raw if protein_raw else sous_vide.guess_protein(recipe)
                )
                ctx["sous_vide_check"] = sous_vide.check_recipe(
                    recipe, effective_protein
                )
                ctx["proteins"] = sous_vide.PROTEINS
            else:
                ctx["sous_vide_check"] = None
        if ctx is None:
            raise HTTPException(status_code=404, detail="Recipe not found")
        return templates.TemplateResponse(request, "recipe.html", ctx)

    @app.get("/recipes/{recipe_id}/print", response_model=None)
    def print_recipe(request: Request, recipe_id: str) -> Any:
        raw_size = request.query_params.get("size", "").strip()
        raw_style = request.query_params.get("style", "").strip()
        render_mode = request.query_params.get("render", "").strip()
        if render_mode not in ("", "pdf", "png"):
            return PlainTextResponse(
                f"Invalid render mode {render_mode!r}; expected 'pdf' or 'png'.",
                status_code=400,
            )
        if raw_size and raw_size not in print_styles.VALID_PRINT_SIZES:
            return PlainTextResponse(
                f"Invalid print size {raw_size!r}; expected one of: card, card58, half, full, a4.",
                status_code=400,
            )

        with open_store(resolved_db) as st:
            recipe = st.get(recipe_id)
            default_style = print_styles.load_default_style(st)
            default_paper = print_styles.load_default_paper(st)
        if recipe is None:
            raise HTTPException(status_code=404, detail="Recipe not found")

        style_meta = print_styles.resolve_style(raw_style, default=default_style)
        style = style_meta.name
        size = (
            raw_size
            if raw_size
            else print_styles.default_size_for_style(style_meta, default_paper)
        )

        units_cookie_pref = _units_pref_from_request(request)
        units_explicit = (
            _valid_units_param(request.query_params.get("units", ""))
            if "units" in request.query_params
            else None
        )
        units_effective_pref = (
            units_explicit if units_explicit is not None else units_cookie_pref
        )
        units_system = (
            units_effective_pref if units_effective_pref in ("metric", "us") else ""
        )
        scale_raw = request.query_params.get("scale", "")
        servings_raw = request.query_params.get("servings", "")
        try:
            factor, kept_params = _resolve_scale(recipe, scale_raw, servings_raw)
        except ValueError as exc:
            return PlainTextResponse(str(exc), status_code=400)

        is_scaled = factor is not None and factor != 1
        scale_result: ScaleResult | None = None
        if is_scaled and factor is not None:
            scale_result = scale_recipe(recipe, factor)
            display_recipe = scale_result.recipe
            print_scale_params = kept_params
            factor_display = factor_text(factor)
        else:
            display_recipe = recipe
            print_scale_params = {}
            factor_display = ""
        if units_explicit is not None:
            print_scale_params = {**print_scale_params, "units": units_explicit}
        elif units_system:
            print_scale_params = {**print_scale_params, "units": units_system}

        print_display_title = display_title(
            display_recipe.title, display_recipe.info.get("Version")
        )
        display_recipe.title = print_display_title
        ingredient_views = _build_ingredient_views(
            display_recipe, scale_result, units=units_system
        )
        meta_items = [
            (field, display_recipe.info[field].strip())
            for field in _PRINT_META_FIELDS
            if display_recipe.info.get(field, "").strip()
        ]
        shared_by = display_recipe.info.get("Shared by", "").strip() or None

        show_picture = _is_truthy_flag(request.query_params.get("picture", ""))
        lead_pic = recipe.picture.strip() if recipe.picture else ""
        has_managed_lead = bool(lead_pic and is_managed_path(lead_pic, recipe_id))
        print_picture_url = (
            f"/{lead_pic}" if (show_picture and has_managed_lead) else None
        )
        if render_mode and print_picture_url is not None:
            print_picture_url = None
            try:
                media_store = _media_store()
                if media_store is not None:
                    picture_bytes = media_store.read(lead_pic)
                    extension = (
                        lead_pic.rsplit(".", 1)[-1].lower() if "." in lead_pic else ""
                    )
                    mime_type = MEDIA_TYPES.get(
                        extension, "application/octet-stream"
                    )
                    encoded_picture = base64.b64encode(picture_bytes).decode("ascii")
                    print_picture_url = f"data:{mime_type};base64,{encoded_picture}"
            except Exception:
                print_picture_url = None
        picture_toggle_link = (
            {
                "label": "Hide picture" if show_picture else "Add picture",
                "href": _print_url(
                    recipe_id,
                    size,
                    style,
                    print_scale_params,
                    picture=(not show_picture),
                ),
            }
            if has_managed_lead
            else None
        )

        size_links = [
            {
                "label": s_label,
                "href": _print_url(
                    recipe_id,
                    s_key,
                    style,
                    print_scale_params,
                    picture=show_picture,
                ),
                "active": s_key == size,
            }
            for s_key, s_label in print_styles.PRINT_SIZE_OPTIONS
        ]
        style_links = [
            {
                "name": st_opt.name,
                "label": st_opt.label,
                "description": st_opt.description,
                "href": _print_url(
                    recipe_id,
                    size,
                    st_opt.name,
                    print_scale_params,
                    picture=show_picture,
                ),
                "active": st_opt.name == style,
            }
            for st_opt in print_styles.PRINT_STYLES
        ]
        back_params = {
            key: val for key, val in print_scale_params.items() if key != "units"
        }
        if units_explicit is not None:
            back_params["units"] = units_explicit
        back_href = (
            f"/recipes/{recipe_id}?{urlencode(back_params)}"
            if back_params
            else f"/recipes/{recipe_id}"
        )
        download_pdf_href = _download_url(
            recipe_id,
            "pdf",
            size,
            style,
            print_scale_params,
            picture=show_picture,
        )
        download_png_href = _download_url(
            recipe_id,
            "png",
            size,
            style,
            print_scale_params,
            picture=show_picture,
        )

        ingredient_sections = _group_sections(
            ingredient_views, display_recipe.ingredient_groups
        )
        instruction_sections = _group_sections(
            display_recipe.instructions, display_recipe.instruction_groups
        )
        bom_sections = print_styles.build_bom_sections(ingredient_sections)
        procedure_sections = print_styles.build_procedure_sections(
            instruction_sections
        )
        critical_parameters = print_styles.extract_critical_parameters(
            procedure_sections
        )
        engineer_revision = (
            display_recipe.info.get("Version", "").strip()
            or display_recipe.info.get("Captured", "").strip()
            or "REV A"
        )

        ctx = {
            "recipe": display_recipe,
            "recipe_display_title": print_display_title,
            "size": size,
            "style": style,
            "style_meta": style_meta,
            "embedded": False,
            "print_styles_css": print_styles.load_print_styles_css(),
            "bom_sections": bom_sections,
            "procedure_sections": procedure_sections,
            "critical_parameters": critical_parameters,
            "engineer_revision": engineer_revision,
            "units": units_system,
            "units_converted": bool(units_system),
            "units_pref": units_effective_pref,
            "effective_units": units_effective_pref,
            "units_cookie_pref": units_cookie_pref,
            "cookie_units_pref": units_cookie_pref,
            "saved_units_pref": units_cookie_pref,
            "units_param": units_explicit or "",
            "units_from_param": bool(units_explicit is not None),
            "units_from_saved": bool(units_explicit is None and units_system),
            "units_from_cookie": bool(units_explicit is None and units_system),
            "is_scaled": is_scaled,
            "factor_display": factor_display,
            "meta_items": meta_items,
            "shared_by": shared_by,
            "show_picture": show_picture,
            "print_picture_url": print_picture_url,
            "picture_toggle_link": picture_toggle_link,
            "ingredient_sections": ingredient_sections,
            "instruction_sections": instruction_sections,
            "size_links": size_links,
            "style_links": style_links,
            "back_href": back_href,
            "render_mode": render_mode,
            "download_pdf_href": download_pdf_href,
            "download_png_href": download_png_href,
        }
        response = templates.TemplateResponse(request, style_meta.template, ctx)
        response.headers["X-Print-Style"] = style
        response.headers["X-Print-Size"] = size
        return response

    register_render_routes(
        app,
        print_view=print_recipe,
        browser=render_browser,
        runner=render_runner,
        timeout=render_timeout,
    )
    providers = aisettings.Providers(ai_providers, resolved_db)
    templates.env.globals["ai_enabled"] = providers  # truthy when any model exists, now
    register_aisettings_routes(app, templates, db_path=resolved_db, providers=providers)
    register_settings_routes(
        app,
        templates=templates,
        db_path=resolved_db,
        config_home_zip=normalized_home_zip,
    )
    register_samename_routes(app, templates=templates, db_path=resolved_db)
    register_suggest_routes(app, templates=templates, db_path=resolved_db)
    register_cook_routes(app, templates=templates, db_path=resolved_db)
    register_session_routes(app, db_path=resolved_db)
    register_ai_routes(
        app,
        templates,
        db_path=resolved_db,
        providers=providers,
        supplier_factory=ai_supplier_factory,
        home_zip=normalized_home_zip,
    )
    from recipeinator.web.shopping_routes import register_shopping_routes
    register_shopping_routes(app, templates=templates, db_path=resolved_db)
    register_private_routes(app, db_path=resolved_db)
    from recipeinator.web.history_routes import register_history_routes
    register_history_routes(app, templates, db_path=resolved_db)
    register_webimport_routes(
        app, templates, db_path=resolved_db, providers=providers, supplier_factory=ai_supplier_factory
    )
    register_api_routes(app, db_path=resolved_db)
    register_activity_routes(app, templates, db_path=resolved_db)
    register_assistant_routes(app, templates, db_path=resolved_db, providers=providers, supplier_factory=ai_supplier_factory)
    # Guest allergies are other people's health details: a public copy turns the pages off.
    templates.env.globals["guests_on"] = os.environ.get("RECIPEINATOR_GUESTS") != "off"
    if templates.env.globals["guests_on"]:
        register_guest_routes(app, templates, db_path=resolved_db)
        register_invite_routes(app, templates, db_path=resolved_db)
    register_photo_routes(app, templates, db_path=resolved_db, providers=providers, supplier_factory=ai_supplier_factory)
    register_auth_routes(app, templates, db_path=resolved_db)
    register_purchases_routes(app, templates, db_path=resolved_db)
    register_trip_routes(app, templates, db_path=resolved_db)
    register_export_routes(
        app,
        db_path=resolved_db,
        templates=templates,
        render_browser=render_browser,
        render_runner=render_runner,
        render_timeout=render_timeout,
    )
    register_tossed_routes(app, templates, db_path=resolved_db)
    register_capture_routes(app, templates, db_path=resolved_db, providers=providers, supplier_factory=ai_supplier_factory)
    register_mealplan_routes(app, templates, db_path=resolved_db)
    register_aiplan_routes(app, templates, db_path=resolved_db, providers=providers, supplier_factory=ai_supplier_factory)
    register_pantry_routes(
        app,
        templates=templates,
        db_path=resolved_db,
        providers=providers,
        supplier_factory=ai_supplier_factory,
    )

    @app.get("/pictures/{recipe_id}/{filename}")
    def get_picture(recipe_id: str, filename: str) -> Response:
        rel_path = f"pictures/{recipe_id}/{filename}"
        if not is_managed_path(rel_path, recipe_id):
            raise HTTPException(status_code=404, detail="Picture not found")
        ms = _media_store()
        if ms is None:
            raise HTTPException(status_code=404, detail="Picture not found")
        with open_store(resolved_db) as st:
            recipe = st.get(recipe_id)
        if recipe is None or rel_path not in recipe_pictures(recipe):
            raise HTTPException(status_code=404, detail="Picture not found")
        try:
            data = ms.read(rel_path)
        except (MediaError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail="Picture not found") from exc

        ext = filename.rsplit(".", 1)[1]
        return Response(
            content=data,
            media_type=MEDIA_TYPES[ext],
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, max-age=31536000, immutable",
                "Content-Security-Policy": "default-src 'none'",
            },
        )

    @app.post("/recipes/{recipe_id}/pictures", response_model=None)
    async def upload_pictures(request: Request, recipe_id: str) -> Any:
        ms = _media_store()
        if ms is None:
            ctx = _recipe_page_context(
                recipe_id,
                open_panel="picture-edit",
                form_error="Pictures need a media folder",
                show_pictures=_show_pictures_enabled(request),
                rating_style=_rating_style(request),
                story_closed=_story_closed(request),
                units_cookie_pref=_units_pref_from_request(request),
                units_param=(
                    request.query_params.get("units", "")
                    if "units" in request.query_params
                    else None
                ),
            )
            if ctx is not None:
                return templates.TemplateResponse(
                    request, "recipe.html", ctx, status_code=400
                )
            return PlainTextResponse("Pictures need a media folder", status_code=400)

        with open_store(resolved_db) as st:
            recipe = st.get(recipe_id)
        if recipe is None:
            raise HTTPException(status_code=404, detail="Recipe not found")

        form = await request.form()
        try:
            uploads = [
                item
                for item in form.getlist("file")
                if not isinstance(item, str) and hasattr(item, "read")
            ]
            if not uploads:
                return _recipe_error_response(
                    request,
                    recipe_id,
                    open_panel="picture-edit",
                    form_error="Please choose at least one picture to upload.",
                )

            raw_lead = form.get("lead", "")
            make_lead = (
                _is_truthy_flag(raw_lead) if isinstance(raw_lead, str) else False
            )

            raw_payloads: list[bytes] = []
            for upload in uploads:
                raw = await upload.read(MAX_IMAGE_BYTES + 1)
                if len(raw) > MAX_IMAGE_BYTES:
                    return PlainTextResponse(
                        f"Picture is too large (max {MAX_IMAGE_BYTES} bytes).",
                        status_code=413,
                    )
                raw_payloads.append(raw)
        finally:
            await form.close()

        # All-or-nothing validation and cleaning before touching disk or DB.
        cleaned_items: list[tuple[bytes, str]] = []
        for raw in raw_payloads:
            try:
                cleaned_bytes, ext = clean_image(raw)
            except MediaError as exc:
                return _recipe_error_response(
                    request,
                    recipe_id,
                    open_panel="picture-edit",
                    form_error=str(exc),
                )
            digest = hashlib.sha256(cleaned_bytes).hexdigest()[:16]
            rel_path = f"pictures/{recipe_id}/{digest}.{ext}"
            cleaned_items.append((cleaned_bytes, rel_path))

        existing_pics = set(recipe_pictures(recipe))
        projected_pics = set(existing_pics)
        for _, rel_path in cleaned_items:
            projected_pics.add(rel_path)
        if len(projected_pics) > MAX_PICTURES:
            return _recipe_error_response(
                request,
                recipe_id,
                open_panel="picture-edit",
                form_error=f"Too many pictures (maximum {MAX_PICTURES} per recipe).",
            )

        saved_rels: list[str] = []
        try:
            for cleaned_bytes, _ in cleaned_items:
                saved_rels.append(ms.save(recipe_id, cleaned_bytes))
        except MediaError as exc:
            return _recipe_error_response(
                request,
                recipe_id,
                open_panel="picture-edit",
                form_error=str(exc),
            )

        with open_store(resolved_db) as st:
            try:
                for idx, rel_path in enumerate(saved_rels):
                    st.add_picture(
                        recipe_id, rel_path, lead=(make_lead and idx == 0)
                    )
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="Recipe not found") from exc
            except ValueError as exc:
                return _recipe_error_response(
                    request,
                    recipe_id,
                    open_panel="picture-edit",
                    form_error=str(exc),
                )

        return RedirectResponse(
            url=_recipe_menu_url(recipe_id, "picture-edit"), status_code=303
        )

    @app.post("/recipes/{recipe_id}/pictures/lead", response_model=None)
    async def set_lead_picture(request: Request, recipe_id: str) -> Any:
        form = await request.form()
        raw_path = form.get("path", "")
        rel_path = raw_path if isinstance(raw_path, str) else ""

        with open_store(resolved_db) as st:
            try:
                st.set_lead_picture(recipe_id, rel_path)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="Recipe not found") from exc
            except ValueError as exc:
                return _recipe_error_response(
                    request,
                    recipe_id,
                    open_panel="picture-edit",
                    form_error=str(exc),
                )

        return RedirectResponse(
            url=_recipe_menu_url(recipe_id, "picture-edit"), status_code=303
        )

    @app.post("/recipes/{recipe_id}/pictures/delete", response_model=None)
    async def delete_picture(request: Request, recipe_id: str) -> Any:
        form = await request.form()
        raw_path = form.get("path", "")
        rel_path = raw_path.strip() if isinstance(raw_path, str) else ""

        with open_store(resolved_db) as st:
            try:
                removed = st.remove_picture(recipe_id, rel_path)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="Recipe not found") from exc
        if not removed:
            return _recipe_error_response(
                request,
                recipe_id,
                open_panel="picture-edit",
                form_error="Picture not found on recipe.",
            )

        ms = _media_store()
        if ms is not None and is_managed_path(rel_path, recipe_id):
            try:
                ms.delete(rel_path)
            except (MediaError, OSError):
                pass

        return RedirectResponse(
            url=_recipe_menu_url(recipe_id, "picture-edit"), status_code=303
        )

    @app.post("/recipes/{recipe_id}/story", response_model=None)
    async def update_story(request: Request, recipe_id: str) -> Any:
        form = await request.form()
        raw_story = form.get("story", "")
        story_text = raw_story if isinstance(raw_story, str) else ""

        with open_store(resolved_db) as st:
            try:
                st.set_story(recipe_id, story_text)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="Recipe not found") from exc
            except ValueError as exc:
                return _recipe_error_response(
                    request,
                    recipe_id,
                    open_panel="story-edit",
                    form_error=str(exc),
                    story_draft=story_text,
                )

        return RedirectResponse(
            url=_recipe_menu_url(recipe_id, "story-edit"), status_code=303
        )

    @app.post("/recipes/{recipe_id}/rating", response_model=None)
    async def update_rating(request: Request, recipe_id: str) -> Any:
        form = await request.form()
        changes: dict[str, str] = {}
        for form_key, info_key in (
            ("flag", "Flag"),
            ("rating", "Rating"),
            ("review", "Review"),
        ):
            if form_key in form:
                raw_val = form.get(form_key)
                if isinstance(raw_val, str):
                    changes[info_key] = raw_val

        with open_store(resolved_db) as st:
            try:
                st.update_info(recipe_id, changes)
            except KeyError as exc:
                raise HTTPException(
                    status_code=404, detail="Recipe not found"
                ) from exc
            except ValueError as exc:
                return _recipe_error_response(
                    request,
                    recipe_id,
                    open_panel="rate",
                    form_error=str(exc),
                )

        return RedirectResponse(
            url=_recipe_menu_url(recipe_id, "rate"), status_code=303
        )

    @app.post("/recipes/{recipe_id}/notes", response_model=None)
    async def add_note_route(request: Request, recipe_id: str) -> Any:
        form = await request.form()
        raw_note = form.get("note", "")
        note_text = raw_note if isinstance(raw_note, str) else ""
        with open_store(resolved_db) as st:
            try:
                add_cook_note(st, recipe_id, note_text, today=today_fn())
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="Recipe not found") from exc
            except ValueError as exc:
                return _recipe_error_response(
                    request, recipe_id, open_panel="", form_error=str(exc)
                )
        return RedirectResponse(url=f"/recipes/{recipe_id}#notes", status_code=303)

    @app.post("/recipes/{recipe_id}/made", response_model=None)
    async def add_made_route(request: Request, recipe_id: str) -> Any:
        form = await request.form()
        raw_made_on = form.get("made_on", "")
        made_on_str = raw_made_on.strip() if isinstance(raw_made_on, str) else ""
        raw_next = form.get("next", "")
        next_str = raw_next.strip() if isinstance(raw_next, str) else ""
        raw_menu = form.get("menu", "")
        menu_str = raw_menu.strip() if isinstance(raw_menu, str) else ""

        with open_store(resolved_db) as st:
            if st.get(recipe_id) is None:
                raise HTTPException(status_code=404, detail="Recipe not found")

            when: date | None = None
            if made_on_str:
                if _ISO_DATE_RE.fullmatch(made_on_str) is None:
                    return _recipe_error_response(
                        request,
                        recipe_id,
                        open_panel="made-history",
                        form_error=(
                            f"Invalid date {made_on_str!r}; expected YYYY-MM-DD."
                        ),
                    )
                try:
                    when = date.fromisoformat(made_on_str)
                except ValueError:
                    return _recipe_error_response(
                        request,
                        recipe_id,
                        open_panel="made-history",
                        form_error=(
                            f"Invalid date {made_on_str!r}; not a real calendar date."
                        ),
                    )

            try:
                st.add_made(recipe_id, when, today=today_fn())
            except KeyError as exc:
                raise HTTPException(
                    status_code=404, detail="Recipe not found"
                ) from exc
            except ValueError as exc:
                return _recipe_error_response(
                    request,
                    recipe_id,
                    open_panel="made-history",
                    form_error=str(exc),
                )

        if next_str:
            target = _safe_local_redirect(next_str)
        elif menu_str in _VALID_MENU_VALUES:
            target = _recipe_menu_url(recipe_id, menu_str)
        elif made_on_str:
            target = _recipe_menu_url(recipe_id, "made-history")
        else:
            target = f"/recipes/{recipe_id}#made"
        return RedirectResponse(url=target, status_code=303)

    @app.post("/recipes/{recipe_id}/made/undo", response_model=None)
    def undo_made_route(recipe_id: str) -> Any:
        with open_store(resolved_db) as st:
            try:
                st.undo_made(recipe_id)
            except KeyError as exc:
                raise HTTPException(
                    status_code=404, detail="Recipe not found"
                ) from exc
        return RedirectResponse(
            url=_recipe_menu_url(recipe_id, "made-history"), status_code=303
        )

    @app.get("/top", response_class=HTMLResponse)
    def top_page(request: Request) -> HTMLResponse:
        raw_period = request.query_params.get("period", "").strip()
        period = raw_period if raw_period in _VALID_MADE_PERIODS else "all"
        since = period_start(period, today_fn())

        with open_store(resolved_db) as st:
            top_stats = st.top_made(since=since, limit=10)
            not_lately_stats = st.not_made_lately(limit=10)

        top_items = [
            {
                "recipe_id": s.recipe_id,
                "title": display_title(s.title, s.version),
                "count": s.count,
                "last_iso": s.last_made.isoformat(),
                "last_display": _format_display_date(s.last_made),
            }
            for s in top_stats
        ]
        not_lately_items = [
            {
                "recipe_id": s.recipe_id,
                "title": display_title(s.title, s.version),
                "count": s.count,
                "last_iso": s.last_made.isoformat(),
                "last_display": _format_display_date(s.last_made),
            }
            for s in not_lately_stats
        ]
        return templates.TemplateResponse(
            request,
            "top.html",
            {
                "period": period,
                "period_label": _MADE_PERIOD_LABELS[period],
                "made_periods": MADE_PERIODS,
                "top_items": top_items,
                "not_lately_items": not_lately_items,
                "has_any_makes": bool(not_lately_items),
                "csrf_token": app.state.csrf_token,
            },
        )

    @app.get("/recipes/{recipe_id}/prompt", response_model=None)
    def prompt_page(request: Request, recipe_id: str) -> Any:
        with open_store(resolved_db) as st:
            recipe = st.get(recipe_id)
            if recipe is None:
                raise HTTPException(status_code=404, detail="Recipe not found")
            private_names = st.private_names()
            saved_home_zip = st.get_home_zip()

        kind = request.query_params.get("kind", "").strip()
        method = request.query_params.get("method", "").strip()
        recommend_raw = request.query_params.get("recommend", "")
        recommend = _is_truthy_flag(recommend_raw)
        thickness_raw = request.query_params.get("thickness", "").strip()
        protein_raw = request.query_params.get("protein", "").strip()
        if protein_raw and protein_raw not in sous_vide.PROTEINS:
            return PlainTextResponse("Unknown protein", status_code=400)
        protein_val: str | None = (
            protein_raw if protein_raw else sous_vide.guess_protein(recipe)
        )
        scale_raw = request.query_params.get("scale", "").strip()
        servings_raw = request.query_params.get("servings", "").strip()
        elevation_raw = request.query_params.get("elevation", "").strip()

        base_ctx: dict[str, Any] = {
            "recipe": recipe,
            "methods": METHODS,
            "kind": kind,
            "method": method,
            "recommend": recommend,
            "thickness": thickness_raw,
            "proteins": sous_vide.PROTEINS,
            "protein": protein_val or "",
            "scale": scale_raw,
            "servings": servings_raw,
            "elevation": elevation_raw,
            "original_servings": recipe.info.get("Servings", "").strip(),
            "missing_message": None,
            "prompt": None,
            "show_variant_form": False,
            "variant_title": "",
            "pasted_markdown": "",
            "problems": [],
            "csrf_token": app.state.csrf_token,
        }

        if not kind:
            if method and method not in METHODS:
                return PlainTextResponse(
                    f"Unknown cooking method: {method!r}", status_code=400
                )
            return templates.TemplateResponse(request, "prompt.html", base_ctx)

        if kind not in _VALID_PROMPT_KINDS:
            return PlainTextResponse(
                f"Invalid prompt kind {kind!r}; expected convert, smart-scale, or altitude.",
                status_code=400,
            )

        if method and method not in METHODS:
            return PlainTextResponse(
                f"Unknown cooking method: {method!r}", status_code=400
            )

        thickness_val: str | None = None
        if thickness_raw:
            try:
                thickness_val = _parse_thickness(thickness_raw)
            except ValueError as exc:
                return PlainTextResponse(str(exc), status_code=400)

        elevation_ft: int | None = None
        if elevation_raw:
            try:
                elevation_ft = _parse_elevation(elevation_raw)
            except ValueError as exc:
                return PlainTextResponse(str(exc), status_code=400)

        factor: Fraction | None = None
        if scale_raw or servings_raw:
            try:
                factor, _ = _resolve_scale(recipe, scale_raw, servings_raw)
            except ValueError as exc:
                return PlainTextResponse(str(exc), status_code=400)

        prompt_obj: Prompt | None = None
        label: str | None = None

        if kind == "convert":
            if not method:
                base_ctx["missing_message"] = (
                    "Please choose a cooking method to build a conversion prompt."
                )
                return templates.TemplateResponse(request, "prompt.html", base_ctx)
            if method == "sous-vide" and not thickness_val:
                base_ctx["missing_message"] = (
                    "Please enter the cut thickness in inches for a sous vide prompt."
                )
                return templates.TemplateResponse(request, "prompt.html", base_ctx)
            prompt_obj = conversion_prompt(
                recipe,
                method,
                recommend=recommend,
                thickness=thickness_val,
                protein=protein_val if method == "sous-vide" else None,
                private_names=private_names,
            )
            label = variant_label("convert", method=method)

        elif kind == "smart-scale":
            if factor is None or factor == 1:
                base_ctx["missing_message"] = (
                    "Please enter a scale factor or target servings different from 1 "
                    "to build a smart-scale prompt."
                )
                return templates.TemplateResponse(request, "prompt.html", base_ctx)
            prompt_obj = smart_scale_prompt(
                recipe, factor, private_names=private_names
            )
            label = variant_label("smart-scale", factor=factor)

        elif kind == "altitude":
            choice = choose_elevation(
                elevation_ft,
                effective_home_zip(saved_home_zip, normalized_home_zip),
            )
            if choice.elevation_ft is None:
                base_ctx["missing_message"] = choice.message
                return templates.TemplateResponse(request, "prompt.html", base_ctx)
            prompt_obj = altitude_prompt(
                recipe, choice.elevation_ft, private_names=private_names
            )
            label = variant_label("altitude", elevation_ft=choice.elevation_ft)
            base_ctx["elevation"] = str(choice.elevation_ft)
            if choice.source == "zip":
                base_ctx["elevation_note"] = choice.message

        assert prompt_obj is not None and label is not None
        base_ctx["prompt"] = prompt_obj
        base_ctx["show_variant_form"] = True
        base_ctx["variant_title"] = f"{recipe.title} \u2014 {label}"
        return templates.TemplateResponse(request, "prompt.html", base_ctx)

    @app.post("/recipes/{recipe_id}/variants", response_model=None)
    async def save_variant(request: Request, recipe_id: str) -> Any:
        form = await request.form()

        def _fstr(name: str) -> str:
            val = form.get(name, "")
            return val if isinstance(val, str) else ""

        markdown = _fstr("markdown")
        raw_title = _fstr("title")
        kind = _fstr("kind").strip()
        method = _fstr("method").strip()
        thickness_raw = _fstr("thickness").strip()
        recommend = _is_truthy_flag(_fstr("recommend"))
        scale_raw = _fstr("scale").strip()
        servings_raw = _fstr("servings").strip()
        elevation_raw = _fstr("elevation").strip()
        protein_raw = _fstr("protein").strip()

        with open_store(resolved_db) as st:
            original = st.get(recipe_id)
            if original is None:
                raise HTTPException(status_code=404, detail="Recipe not found")

            if kind not in _VALID_PROMPT_KINDS:
                return PlainTextResponse(
                    f"Invalid variant kind {kind!r}; expected convert, smart-scale, or altitude.",
                    status_code=400,
                )
            if method and method not in METHODS:
                return PlainTextResponse(
                    f"Unknown cooking method: {method!r}", status_code=400
                )

            factor: Fraction | None = None
            elevation_ft: int | None = None

            if kind == "convert":
                if not method:
                    return PlainTextResponse(
                        "Cooking method is required for a conversion variant.",
                        status_code=400,
                    )
                label = variant_label("convert", method=method)
                suffix = method
            elif kind == "smart-scale":
                try:
                    factor, _ = _resolve_scale(original, scale_raw, servings_raw)
                except ValueError as exc:
                    return PlainTextResponse(str(exc), status_code=400)
                if factor is None or factor == 1:
                    return PlainTextResponse(
                        "A scale factor or target servings different from 1 is required.",
                        status_code=400,
                    )
                label = variant_label("smart-scale", factor=factor)
                suffix = "scaled"
            else:
                if not elevation_raw:
                    return PlainTextResponse(
                        "Elevation in feet is required for an altitude variant.",
                        status_code=400,
                    )
                try:
                    elevation_ft = _parse_elevation(elevation_raw)
                except ValueError as exc:
                    return PlainTextResponse(str(exc), status_code=400)
                label = variant_label("altitude", elevation_ft=elevation_ft)
                suffix = "altitude"

            default_title = f"{original.title} \u2014 {label}"
            effective_title = raw_title if raw_title.strip() else default_title

            taken = {r.recipe_id for r in st.list_recipes()}
            new_id = slug_id(f"{recipe_id} {suffix}", taken=taken)

            canonical_md, problems = build_variant(
                original,
                markdown,
                title=effective_title,
                label=label,
                new_id=new_id,
            )
            if not problems and canonical_md is not None:
                problems = st.add_markdown(canonical_md)

        if not problems:
            return RedirectResponse(url=f"/recipes/{new_id}", status_code=303)

        ctx = {
            "recipe": original,
            "methods": METHODS,
            "kind": kind,
            "method": method,
            "recommend": recommend,
            "thickness": thickness_raw,
            "proteins": sous_vide.PROTEINS,
            "protein": protein_raw or sous_vide.guess_protein(original) or "",
            "scale": scale_raw,
            "servings": servings_raw,
            "elevation": elevation_raw,
            "original_servings": original.info.get("Servings", "").strip(),
            "missing_message": None,
            "prompt": None,
            "show_variant_form": True,
            "variant_title": effective_title,
            "pasted_markdown": markdown,
            "problems": problems,
            "csrf_token": app.state.csrf_token,
        }
        return templates.TemplateResponse(
            request, "prompt.html", ctx, status_code=422
        )

    @app.post("/recipes/{recipe_id}/details", response_model=None)
    async def update_details(request: Request, recipe_id: str) -> Any:
        form = await request.form()
        changes: dict[str, str] = {}
        for form_key, info_key in _DETAILS_FORM_FIELDS:
            if form_key in form:
                raw_val = form.get(form_key)
                if isinstance(raw_val, str):
                    changes[info_key] = raw_val

        if "methods_form" in form:
            # The Cooking method boxes edit only the method tags; other tags stay as written.
            with open_store(resolved_db) as st:
                current = st.get(recipe_id)
            if current is None:
                raise HTTPException(status_code=404, detail="Recipe not found")
            stored_tags = current.info.get("Tags", "")
            submitted_tags = changes.get("Tags", stored_tags)
            ticked = [v for v in form.getlist("methods") if isinstance(v, str)]
            changes["Tags"] = cooking_methods.edit_method_tags(
                submitted_tags, stored_tags, ticked
            )

        if "private_form" in form or "private" in form:
            raw_private = form.get("private", "")
            if isinstance(raw_private, str) and raw_private.strip().casefold() in (
                "yes",
                "on",
                "1",
                "true",
                "y",
            ):
                changes["Private"] = "Yes"
            else:
                changes["Private"] = ""

        if "Source type" in changes:
            st_val = normalize_source_type(changes["Source type"])
            changes["Source type"] = st_val
            if st_val and st_val in SOURCE_FOLLOW_UP:
                allowed_follow_ups = set(SOURCE_FOLLOW_UP[st_val])
                for detail_field in SOURCE_DETAIL_FIELDS:
                    if detail_field not in allowed_follow_ups:
                        changes[detail_field] = ""

        with open_store(resolved_db) as st:
            try:
                st.update_info(recipe_id, changes)
            except KeyError as exc:
                raise HTTPException(
                    status_code=404, detail="Recipe not found"
                ) from exc
            except ValueError as exc:
                return _recipe_error_response(
                    request,
                    recipe_id,
                    open_panel="details",
                    form_error=str(exc),
                )

        return RedirectResponse(
            url=_recipe_menu_url(recipe_id, "details"), status_code=303
        )

    @app.post("/recipes/{recipe_id}/split-steps", response_model=None)
    async def split_steps_action(request: Request, recipe_id: str) -> Any:
        with open_store(resolved_db) as st:
            current = st.get(recipe_id)
            if current is None:
                raise HTTPException(status_code=404, detail="Recipe not found")
            updated = split_recipe_steps(current)
            if (
                updated.instructions != current.instructions
                or updated.instruction_groups != current.instruction_groups
            ):
                try:
                    rendered = render_markdown(updated)
                except ValueError as exc:
                    return _recipe_error_response(
                        request,
                        recipe_id,
                        open_panel="details",
                        form_error=str(exc),
                    )
                problems = st.save_markdown(recipe_id, rendered)
                if problems:
                    return _recipe_error_response(
                        request,
                        recipe_id,
                        open_panel="details",
                        form_error=problems[0].message,
                    )
        return RedirectResponse(url=f"/recipes/{recipe_id}", status_code=303)

    @app.post("/export", response_model=None)
    async def export_recipes(request: Request) -> Any:
        form = await request.form()
        raw_cookbook = form.get("cookbook", "")
        cookbook = raw_cookbook.strip() if isinstance(raw_cookbook, str) else ""
        ids = [
            str(v).strip()
            for v in form.getlist("ids")
            if isinstance(v, str) and v.strip()
        ]
        raw_public = form.get("public", "")
        is_public = _is_truthy_flag(raw_public) if isinstance(raw_public, str) else False
        raw_pub_pics = form.get("public_pictures", "")
        public_pictures = (
            _is_truthy_flag(raw_pub_pics) if isinstance(raw_pub_pics, str) else False
        )
        raw_include_pictures = form.get("include_pictures")
        if raw_include_pictures is None:
            raw_include_pictures = request.query_params.get("include_pictures")
        include_pictures = share_size.parse_include_pictures(raw_include_pictures)
        effective_include_pictures = (
            (public_pictures and include_pictures) if is_public else include_pictures
        )

        with open_store(resolved_db) as st:
            if cookbook:
                rows = st.list_recipes(cookbook=cookbook)
                target_ids = [row.recipe_id for row in rows]
            else:
                target_ids = list(dict.fromkeys(ids))

            recipes: list[Recipe] = []
            for rid in target_ids:
                rec = st.get(rid)
                if rec is not None:
                    recipes.append(rec)

            if not recipes:
                return PlainTextResponse("No recipes to export.", status_code=400)

            pnames = st.private_names() if is_public else ()
            public_versions: dict[str, str] = {}
            if is_public:
                private_cf = {name.casefold() for name in pnames}
                for exported_recipe in recipes:
                    version_value = exported_recipe.info.get("Version", "").strip()
                    if version_value and version_value.casefold() in private_cf:
                        exported_recipe.info.pop("Version", None)
                    elif version_value:
                        public_versions[exported_recipe.recipe_id] = version_value

        excluded_private_count = (
            sum(
                1
                for rec in recipes
                if rec.info.get("Private", "").strip().casefold() == "yes"
            )
            if is_public
            else 0
        )
        today_str = date.today().isoformat()
        share_zip_limit_bytes = _effective_share_zip_limit_bytes()
        report = export_zip_with_report(
            recipes,
            public=is_public,
            private_names=pnames,
            today=today_str,
            media=_media_store(),
            include_pictures=effective_include_pictures,
            limit_bytes=share_zip_limit_bytes,
        )
        zip_bytes = report.data
        estimated_size = int(getattr(report, "estimated_size", len(zip_bytes)))
        report_limit_bytes = getattr(report, "limit_bytes", share_zip_limit_bytes)
        if not isinstance(report_limit_bytes, int) or isinstance(
            report_limit_bytes, bool
        ):
            report_limit_bytes = share_zip_limit_bytes
        over_limit = bool(
            getattr(report, "over_limit", False)
            or estimated_size > share_zip_limit_bytes
            or estimated_size > report_limit_bytes
        )
        if is_public and public_versions:
            import io as _io
            import zipfile as _zipfile

            _src_zip = _zipfile.ZipFile(_io.BytesIO(zip_bytes), "r")
            _out_buf = _io.BytesIO()
            with _zipfile.ZipFile(
                _out_buf, "w", compression=_zipfile.ZIP_DEFLATED
            ) as _dst_zip:
                for _entry in _src_zip.infolist():
                    _data = _src_zip.read(_entry.filename)
                    if _entry.filename.endswith(".md"):
                        try:
                            _text = _data.decode("utf-8")
                        except UnicodeDecodeError:
                            _text = None
                        if _text is not None and "| Version |" not in _text:
                            _lines = _text.splitlines()
                            for _idx, _line in enumerate(_lines):
                                if _line.startswith("| Recipe ID |"):
                                    _parts = _line.split("|")
                                    _rid = _parts[2].strip() if len(_parts) >= 3 else ""
                                    _ver = public_versions.get(_rid)
                                    if _ver:
                                        _lines.insert(
                                            _idx + 1,
                                            f"| Version | {_ver.replace('|', '\\|')} |",
                                        )
                                    break
                            _data = ("\n".join(_lines) + "\n").encode("utf-8")
                    _new_entry = _zipfile.ZipInfo(
                        _entry.filename, date_time=_entry.date_time
                    )
                    _new_entry.external_attr = _entry.external_attr
                    _new_entry.compress_type = _zipfile.ZIP_DEFLATED
                    _dst_zip.writestr(_new_entry, _data)
            _src_zip.close()
            zip_bytes = _out_buf.getvalue()
        prefix = "recipeinator-public" if is_public else "recipeinator-export"
        filename = f"{prefix}-{today_str}.zip"
        if over_limit:
            pending_exports = getattr(app.state, "pending_exports", None)
            if not isinstance(pending_exports, dict):
                pending_exports = {}
                app.state.pending_exports = pending_exports
            while len(pending_exports) >= _MAX_PENDING_IMPORTS:
                del pending_exports[next(iter(pending_exports))]
            download_token = secrets.token_urlsafe(16)
            pending_exports[download_token] = (
                zip_bytes,
                filename,
                excluded_private_count,
            )
            try:
                result_ctx = dict(share_size.export_result_context(report))
            except Exception:
                result_ctx = {}
            result_ctx.update(
                {
                    "report": report,
                    "over_limit": True,
                    "estimated_size": estimated_size,
                    "size_bytes": len(zip_bytes),
                    "actual_size": len(zip_bytes),
                    "limit_bytes": report_limit_bytes,
                    "include_pictures": effective_include_pictures,
                    "warning": result_ctx.get("warning")
                    or share_size.over_limit_message(
                        estimated_size, report_limit_bytes
                    ),
                    "download_url": f"/export/download/{download_token}",
                    "filename": filename,
                    "export_ids": list(target_ids),
                    "export_cookbook": cookbook,
                    "export_public": is_public,
                    "export_public_pictures": public_pictures,
                    "excluded_private_count": excluded_private_count,
                    "csrf_token": app.state.csrf_token,
                }
            )
            return templates.TemplateResponse(
                request, "export_result.html", result_ctx
            )
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Excluded-Private-Count": str(excluded_private_count),
                "X-Private-Excluded-Count": str(excluded_private_count),
            },
        )

    @app.get("/export/download/{token}")
    def download_export(token: str) -> Response:
        pending_exports = getattr(app.state, "pending_exports", {})
        if not isinstance(pending_exports, dict):
            raise HTTPException(status_code=404, detail="Export not found")
        item = pending_exports.get(token)
        if item is None:
            raise HTTPException(status_code=404, detail="Export not found")
        zip_bytes, filename, excluded_private_count = item
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "X-Excluded-Private-Count": str(excluded_private_count),
                "X-Private-Excluded-Count": str(excluded_private_count),
            },
        )

    def _tidy_import_page_response(
        request: Request,
        *,
        source_text: str = "",
        source_token: str = "",
        prompt: Prompt | None = None,
        pasted_markdown: str = "",
        problems: list[Problem] | None = None,
        faithfulness_reasons: list[str] | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "import.html",
            {
                "error": None,
                "source_text": source_text,
                "source_token": source_token,
                "tidy_prompt": prompt,
                "pasted_markdown": pasted_markdown,
                "problems": problems or [],
                "faithfulness_reasons": faithfulness_reasons or [],
                "csrf_token": app.state.csrf_token,
                "cookbooks": _known_cookbooks(),
            },
            status_code=status_code,
        )

    def _known_cookbooks() -> list[Any]:
        with open_store(resolved_db) as st:
            return list_cookbooks(st)

    @app.get("/import", response_class=HTMLResponse)
    def import_page(request: Request) -> HTMLResponse:
        return _tidy_import_page_response(request)

    @app.post("/import/tidy/prompt", response_model=None)
    async def import_tidy_prompt(request: Request) -> HTMLResponse:
        form = await request.form()
        raw_source = form.get("source_text", "")
        source_text = raw_source if isinstance(raw_source, str) else ""
        if not source_text.strip():
            return _tidy_import_page_response(
                request,
                source_text=source_text,
                faithfulness_reasons=["Paste recipe text before building the prompt."],
                status_code=400,
            )

        with open_store(resolved_db) as st:
            private_names = st.private_names()
        prompt = tidy_import_prompt(source_text, private_names=private_names)
        pending_sources: dict[str, str] = app.state.pending_tidy_sources
        while len(pending_sources) >= _MAX_PENDING_IMPORTS:
            del pending_sources[next(iter(pending_sources))]
        source_token = secrets.token_urlsafe(16)
        pending_sources[source_token] = source_text
        return _tidy_import_page_response(
            request,
            source_text=source_text,
            source_token=source_token,
            prompt=prompt,
        )

    def _faithfulness_reason(flag: str) -> str:
        kind, _, detail = flag.partition(":")
        if kind == "invented_ingredient":
            return f"Added ingredient {detail}; it does not appear in the source text."
        if kind == "changed_amount":
            return f"Changed amount for {detail}; the pasted answer does not match the source text."
        if kind == "changed_unit":
            return f"Changed unit for {detail}; the pasted answer does not match the source text."
        if kind == "missing_ingredients":
            count = int(detail) if detail.isdigit() else 0
            noun = "ingredient" if count == 1 else "ingredients"
            return f"Dropped {count} {noun} from the source text."
        if kind == "extra_ingredients":
            count = int(detail) if detail.isdigit() else 0
            noun = "ingredient" if count == 1 else "ingredients"
            return f"Added {count} extra {noun} beyond the source text."
        if kind == "no_ingredients":
            return "Dropped all ingredients from the source text."
        if kind == "unverifiable_ingredients":
            return (
                "Could not verify the source ingredient list, so the pasted answer "
                "was rejected rather than risking changed, dropped, or added ingredients."
            )
        return f"The pasted answer failed the faithfulness check: {flag}."

    @app.post("/import/tidy/preview", response_model=None)
    async def import_tidy_preview(request: Request) -> Any:
        form = await request.form()
        raw_source_token = form.get("source_token", "")
        source_token = raw_source_token if isinstance(raw_source_token, str) else ""
        pending_sources: dict[str, str] = app.state.pending_tidy_sources
        source_text = pending_sources.get(source_token, "")
        if not source_text:
            return PlainTextResponse(
                "Tidy source token is unknown or expired; build the prompt again.",
                status_code=400,
            )
        raw_markdown = form.get("markdown", "")
        pasted_markdown = raw_markdown if isinstance(raw_markdown, str) else ""

        extracted = extract_recipe_markdown(pasted_markdown)
        problems = [
            problem
            for problem in validate_markdown(extracted)
            if not (
                problem.code == "UNKNOWN_FIELD" and "Private" in problem.message
            )
        ]
        recipe: Recipe | None = None
        if not problems:
            try:
                recipe = parse_markdown(extracted)
            except ValueError as exc:
                problems = [Problem("UNPARSEABLE", str(exc), None)]

        reasons: list[str] = []
        if recipe is not None:
            reasons = [
                _faithfulness_reason(flag)
                for flag in faithfulness_flags(source_text, recipe)
            ]
            if not is_valid_recipe_id(recipe.recipe_id):
                problems.append(
                    Problem(
                        "BAD_RECIPE_ID",
                        "Recipe ID must use lowercase letters, digits, and single hyphens.",
                        None,
                    )
                )
            else:
                with open_store(resolved_db) as st:
                    if st.get(recipe.recipe_id) is not None:
                        problems.append(
                            Problem(
                                "ID_EXISTS",
                                f"Recipe ID '{recipe.recipe_id}' already exists.",
                                None,
                            )
                        )

        if problems or reasons or recipe is None:
            with open_store(resolved_db) as st:
                private_names = st.private_names()
            return _tidy_import_page_response(
                request,
                source_text=source_text,
                source_token=source_token,
                prompt=tidy_import_prompt(source_text, private_names=private_names),
                pasted_markdown=pasted_markdown,
                problems=problems,
                faithfulness_reasons=reasons,
                status_code=422,
            )

        stamped_info = dict(recipe.info)
        stamped_info.setdefault("Capture type", "Text")
        stamped_info["Conversion"] = conversion_note(
            "Tidied by an AI", "", date.today().isoformat(), []
        )
        recipe = dataclasses.replace(recipe, info=stamped_info)
        try:
            canonical = render_markdown(recipe)
        except ValueError as exc:
            return _tidy_import_page_response(
                request,
                source_text=source_text,
                pasted_markdown=pasted_markdown,
                problems=[Problem("UNPARSEABLE", str(exc), None)],
                status_code=422,
            )

        diff = "\n".join(
            difflib.unified_diff(
                source_text.splitlines(),
                canonical.splitlines(),
                fromfile="source text",
                tofile="previewed Markdown",
                lineterm="",
            )
        )
        pending: dict[str, _PendingTidyImport] = app.state.pending_tidy_imports
        while len(pending) >= _MAX_PENDING_IMPORTS:
            del pending[next(iter(pending))]
        token = secrets.token_urlsafe(16)
        pending[token] = _PendingTidyImport(canonical, recipe.recipe_id)
        pending_sources.pop(source_token, None)
        return templates.TemplateResponse(
            request,
            "import_preview.html",
            {
                "tidy_preview": True,
                "token": token,
                "recipe": recipe,
                "markdown": canonical,
                "diff": diff,
                "csrf_token": app.state.csrf_token,
            },
        )

    @app.post("/import/tidy/confirm", response_model=None)
    async def import_tidy_confirm(request: Request) -> Any:
        form = await request.form()
        raw_token = form.get("token", "")
        token = raw_token if isinstance(raw_token, str) else ""
        pending: dict[str, _PendingTidyImport] = app.state.pending_tidy_imports
        item = pending.pop(token, None)
        if item is None:
            return PlainTextResponse(
                "Tidy import token is unknown or already used; preview the text again.",
                status_code=400,
            )
        with open_store(resolved_db) as st:
            problems = st.add_markdown(item.markdown)
        if problems:
            reason = "; ".join(f"{p.code}: {p.message}" for p in problems)
            return PlainTextResponse(
                f"Could not save the previewed recipe: {reason}", status_code=409
            )
        return RedirectResponse(url=f"/recipes/{item.recipe_id}", status_code=303)

    @app.post("/import", response_model=None)
    async def import_upload(request: Request) -> Any:
        form = await request.form()
        try:
            upload = form.get("file")
            name = str(getattr(upload, "filename", "") or "").lower()
            if Path(name).suffix in IMPORTABLE:
                return await app.state.import_files(request, form)
            if upload is None or isinstance(upload, str) or not hasattr(upload, "read"):
                return templates.TemplateResponse(
                    request,
                    "import.html",
                    {
                        "error": "Please choose a zip file to upload.",
                        "csrf_token": app.state.csrf_token,
                    },
                    status_code=400,
                )
            data = await upload.read(DEFAULT_LIMITS.max_zip_bytes + 1)
        finally:
            await form.close()

        try:
            bundle = read_zip(data)
        except ShareError as exc:
            return templates.TemplateResponse(
                request,
                "import.html",
                {"error": str(exc), "csrf_token": app.state.csrf_token},
                status_code=400,
            )

        pending: dict[str, ImportBundle] = app.state.pending_imports
        while len(pending) >= _MAX_PENDING_IMPORTS:
            oldest = next(iter(pending))
            del pending[oldest]
        token = secrets.token_urlsafe(16)
        pending[token] = bundle

        with open_store(resolved_db) as st:
            existing_titles = {row.recipe_id: row.title for row in st.list_recipes()}

        new_items = []
        conflict_items = []
        invalid_items = []
        for item in bundle.items:
            if item.problem is not None or item.markdown is None or item.recipe_id is None:
                invalid_items.append(item)
            elif item.recipe_id in existing_titles:
                conflict_items.append(
                    {
                        "item": item,
                        "existing_title": existing_titles[item.recipe_id],
                    }
                )
            else:
                new_items.append(item)

        return templates.TemplateResponse(
            request,
            "import_preview.html",
            {
                "token": token,
                "bundle": bundle,
                "new_items": new_items,
                "conflict_items": conflict_items,
                "invalid_items": invalid_items,
                "csrf_token": app.state.csrf_token,
            },
        )

    @app.post("/import/confirm", response_model=None)
    async def import_confirm(request: Request) -> Any:
        form = await request.form()
        raw_token = form.get("token", "")
        token = raw_token if isinstance(raw_token, str) else ""

        pending: dict[str, ImportBundle] = app.state.pending_imports
        if not token or token not in pending:
            return PlainTextResponse(
                "Import token is unknown or already used; please upload the zip again.",
                status_code=400,
            )

        bundle = pending.pop(token)
        choices: dict[str, str] = {}
        for key, val in form.multi_items():
            if key.startswith("choice-") and isinstance(val, str):
                choices[key[len("choice-") :]] = val

        with open_store(resolved_db) as st:
            try:
                result = apply_import(st, bundle, choices, media=_media_store())
            except ValueError as exc:
                return PlainTextResponse(str(exc), status_code=400)

        return templates.TemplateResponse(
            request,
            "import_result.html",
            {
                "result": result,
                "csrf_token": app.state.csrf_token,
            },
        )

    def _sheet_result_response(
        request: Request,
        *,
        heading: str,
        status_code: int = 200,
        error: str | None = None,
        push_result: Any = None,
        pull_result: Any = None,
    ) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "sheet_result.html",
            {
                "heading": heading,
                "error": error,
                "push_result": push_result,
                "pull_result": pull_result,
                "csrf_token": app.state.csrf_token,
            },
            status_code=status_code,
        )

    def _sheet_push_context(plan: Any, *, error: str | None = None) -> dict[str, Any]:
        preserved_count = sum(1 for w in plan.warnings if w.kind == "unknown")
        app_row_count = max(0, len(plan.rows) - 1 - preserved_count)
        return {
            "plan": plan,
            "app_row_count": app_row_count,
            "preserved_count": preserved_count,
            "error": error,
            "csrf_token": app.state.csrf_token,
        }

    # Private-flag parcel: Sheet sync is intentionally unchanged. Private
    # recipes are still included in sheet push/pull as before; no read-only
    # Private column is added, to avoid changing the established sheet
    # layout and pull mapping.
    @app.get("/sheet", response_class=HTMLResponse)
    def sheet_page(request: Request) -> HTMLResponse:
        settings: SheetSettings | None = app.state.sheet_settings
        if settings is None:
            return templates.TemplateResponse(
                request,
                "sheet.html",
                {
                    "configured": False,
                    "tab": None,
                    "last_push": None,
                    "csrf_token": app.state.csrf_token,
                },
            )
        target = sheet_mod._sheet_target(settings)
        with open_store(resolved_db) as st:
            last_push = st.sheet_last_push(target)
        return templates.TemplateResponse(
            request,
            "sheet.html",
            {
                "configured": True,
                "tab": settings.tab,
                "last_push": last_push,
                "csrf_token": app.state.csrf_token,
            },
        )

    @app.post("/sheet/push/preview", response_model=None)
    def sheet_push_preview(request: Request) -> Any:
        client = _get_sheet_client()
        if client is None:
            return _sheet_result_response(
                request,
                heading="Sheet sync unavailable",
                status_code=400,
                error="Sheet sync is not set up",
            )
        try:
            with open_store(resolved_db) as st:
                plan = sheet_mod.plan_push(st, client)
        except SheetError as exc:
            return _sheet_result_response(
                request,
                heading="Google Sheet error",
                status_code=502,
                error=str(exc),
            )
        return templates.TemplateResponse(
            request,
            "sheet_push.html",
            _sheet_push_context(plan),
        )

    @app.post("/sheet/push", response_model=None)
    async def sheet_push_execute(request: Request) -> Any:
        client = _get_sheet_client()
        if client is None:
            return _sheet_result_response(
                request,
                heading="Sheet sync unavailable",
                status_code=400,
                error="Sheet sync is not set up",
            )
        form = await request.form()
        raw_fp = form.get("fingerprint", "")
        fingerprint = raw_fp.strip() if isinstance(raw_fp, str) and raw_fp.strip() else None
        raw_confirm = form.get("confirm_overwrite", "")
        force = isinstance(raw_confirm, str) and raw_confirm == "1"

        try:
            with open_store(resolved_db) as st:
                result = sheet_mod.push(
                    st, client, fingerprint=fingerprint, force=force
                )
        except PushNeedsConfirm as exc:
            return templates.TemplateResponse(
                request,
                "sheet_push.html",
                _sheet_push_context(
                    exc.plan,
                    error="Check the confirmation box to overwrite the Sheet edits listed below.",
                ),
                status_code=409,
            )
        except SheetChanged:
            return _sheet_result_response(
                request,
                heading="Sheet changed",
                status_code=409,
                error="The Sheet changed since the preview; preview again",
            )
        except SheetError as exc:
            return _sheet_result_response(
                request,
                heading="Google Sheet error",
                status_code=502,
                error=str(exc),
            )

        return _sheet_result_response(
            request,
            heading="Push complete",
            status_code=200,
            push_result=result,
        )

    @app.post("/sheet/pull", response_model=None)
    def sheet_pull_preview(request: Request) -> Any:
        client = _get_sheet_client()
        if client is None:
            return _sheet_result_response(
                request,
                heading="Sheet sync unavailable",
                status_code=400,
                error="Sheet sync is not set up",
            )
        try:
            with open_store(resolved_db) as st:
                plan = sheet_mod.plan_pull(st, client)
        except SheetError as exc:
            return _sheet_result_response(
                request,
                heading="Google Sheet error",
                status_code=502,
                error=str(exc),
            )

        pending: dict[str, PullPlan] = app.state.pending_sheet_pulls
        while len(pending) >= _MAX_PENDING_IMPORTS:
            oldest = next(iter(pending))
            del pending[oldest]
        token = secrets.token_urlsafe(16)
        pending[token] = plan

        return templates.TemplateResponse(
            request,
            "sheet_pull.html",
            {
                "plan": plan,
                "token": token,
                "csrf_token": app.state.csrf_token,
            },
        )

    @app.post("/sheet/pull/apply", response_model=None)
    async def sheet_pull_apply(request: Request) -> Any:
        client = _get_sheet_client()
        if client is None:
            return _sheet_result_response(
                request,
                heading="Sheet sync unavailable",
                status_code=400,
                error="Sheet sync is not set up",
            )
        form = await request.form()
        raw_token = form.get("token", "")
        token = raw_token if isinstance(raw_token, str) else ""

        pending: dict[str, PullPlan] = app.state.pending_sheet_pulls
        if not token or token not in pending:
            return _sheet_result_response(
                request,
                heading="Pull preview expired",
                status_code=400,
                error="Pull token is unknown or already used; check the Sheet again.",
            )

        plan = pending.pop(token)
        accepted = [str(v) for v in form.getlist("accept") if isinstance(v, str)]
        with open_store(resolved_db) as st:
            result = sheet_mod.apply_pull(st, plan, accepted)

        return _sheet_result_response(
            request,
            heading="Pull complete",
            status_code=200,
            pull_result=result,
        )

    @app.post("/recipes/{recipe_id}/reviewed")
    def mark_reviewed(recipe_id: str) -> RedirectResponse:
        with open_store(resolved_db) as st:
            try:
                st.mark_reviewed(recipe_id)
            except KeyError as exc:
                raise HTTPException(status_code=404, detail="Recipe not found") from exc
        return RedirectResponse(
            url=_recipe_menu_url(recipe_id, _MENU_OPEN_VALUE), status_code=303
        )

    @app.get("/recipes/{recipe_id}/edit", response_class=HTMLResponse)
    def edit_form(request: Request, recipe_id: str) -> HTMLResponse:
        with open_store(resolved_db) as st:
            recipe = st.get(recipe_id)
            if recipe is None:
                raise HTTPException(status_code=404, detail="Recipe not found")
            markdown = st.get_markdown(recipe_id)
        ctx = {
            "recipe_id": recipe_id,
            "title": recipe.title,
            "markdown": markdown,
            "problems": [],
            "is_private": recipe.info.get("Private", "").strip().casefold() == "yes",
            "csrf_token": app.state.csrf_token,
        }
        return templates.TemplateResponse(request, "edit.html", ctx)

    @app.post("/recipes/{recipe_id}/edit", response_model=None)
    async def save_edit(request: Request, recipe_id: str) -> Any:
        form = await request.form()
        raw_md = form.get("markdown", "")
        markdown = raw_md if isinstance(raw_md, str) else ""

        private_checked = is_private_markdown(markdown)
        if "methods_form" in form:
            # The Cooking method boxes edit only the method tags; other tags stay as written.
            with open_store(resolved_db) as st:
                current = st.get(recipe_id)
            if current is None:
                raise HTTPException(status_code=404, detail="Recipe not found")
            stored_tags = current.info.get("Tags", "")
            submitted_tags = changes.get("Tags", stored_tags)
            ticked = [v for v in form.getlist("methods") if isinstance(v, str)]
            changes["Tags"] = cooking_methods.edit_method_tags(
                submitted_tags, stored_tags, ticked
            )

        if "private_form" in form or "private" in form:
            raw_private = form.get("private", "")
            private_checked = isinstance(raw_private, str) and raw_private.strip().casefold() in (
                "yes",
                "on",
                "1",
                "true",
                "y",
            )
            markdown = apply_private_to_markdown(markdown, private_checked)

        with open_store(resolved_db) as st:
            recipe = st.get(recipe_id)
            if recipe is None:
                raise HTTPException(status_code=404, detail="Recipe not found")
            problems = st.save_markdown(recipe_id, markdown)

        if not problems:
            return RedirectResponse(url=f"/recipes/{recipe_id}", status_code=303)

        ctx = {
            "recipe_id": recipe_id,
            "title": recipe.title,
            "markdown": markdown,
            "problems": problems,
            "is_private": private_checked,
            "csrf_token": app.state.csrf_token,
        }
        return templates.TemplateResponse(
            request, "edit.html", ctx, status_code=422
        )

    app.add_middleware(
        _SecurityMiddleware,
        allowed_hosts=normalized_hosts,
        state=app.state,
        max_upload_bytes=max_upload_bytes,
    )
    return app
