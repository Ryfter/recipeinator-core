"""Settings page routes for Recipeinator."""

from __future__ import annotations

from datetime import datetime, timezone
from importlib import metadata as importlib_metadata
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from recipeinator.backup import BackupError, create_backup
from recipeinator.backup_status import describe, read_status
from recipeinator.cookbooks import count_examples
from recipeinator.elevation import choose_elevation, normalize_zip
from recipeinator import kroger
from recipeinator import measurements as measurement_tidy
from recipeinator import methods as cooking_methods
from recipeinator import page_fields
from recipeinator.pantry_barcode import clean_device_label, summarize_user_agent
from recipeinator import print_styles
from recipeinator.store import open_store

HOME_ZIP_ENV = "RECIPEINATOR_HOME_ZIP"
_ZIP_RE = re.compile(r"[0-9]{5}", re.ASCII)
_ZIP_ALIASES: tuple[str, ...] = (
    "home_zip",
    "zip",
    "zip_code",
    "home_zip_code",
    "postal_code",
)
_RATING_STYLE_ALIASES: dict[str, str] = {
    "like": "like",
    "thumbs": "like",
    "thumbs-up": "like",
    "thumbs_up": "like",
    "thumbs up": "like",
    "stars": "stars",
    "star": "stars",
}
_SHOW_TRUE: frozenset[str] = frozenset({"1", "on", "true", "yes", "show"})
_SHOW_FALSE: frozenset[str] = frozenset({"0", "off", "false", "no", "hide"})
_SOURCE_LABELS: dict[str, str] = {
    "environment": "environment variable",
    "saved": "saved setting",
    "config": "config.toml",
}
_UNITS_PREF_VALUES: frozenset[str] = frozenset({"original", "metric", "us"})


def _parse_units_pref(value: object) -> str:
    cleaned = value.strip().lower() if isinstance(value, str) else ""
    return cleaned if cleaned in _UNITS_PREF_VALUES else "original"


def _units_pref_from_request(request: Request) -> str:
    try:
        raw = request.cookies.get("units_pref", "")
    except Exception:
        raw = ""
    return _parse_units_pref(raw)


_cookie_units_pref = _units_pref_from_request


def _coerce_count(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None


def _count_via_connection(conn: Any) -> int | None:
    try:
        row = conn.execute("SELECT COUNT(*) FROM recipes").fetchone()
    except Exception:
        row = None
    count = _coerce_count(row[0] if row else None)
    if count is not None:
        return count
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    except Exception:
        return None
    tables: list[str] = []
    for table_row in rows or []:
        try:
            table_name = table_row[0]
        except Exception:
            continue
        if isinstance(table_name, str) and table_name:
            tables.append(table_name)
    candidates: list[str] = []
    for preferred in ("recipes", "recipe"):
        if preferred in tables:
            candidates.append(preferred)
    for table_name in tables:
        if "recipe" in table_name.lower() and table_name not in candidates:
            candidates.append(table_name)
    for table_name in candidates:
        safe_name = table_name.replace('"', '""')
        try:
            row = conn.execute(
                f'SELECT COUNT(*) FROM "{safe_name}"'
            ).fetchone()
        except Exception:
            continue
        count = _coerce_count(row[0] if row else None)
        if count is not None:
            return count
    return None


def _recipe_count_from_store(store: Any) -> int | None:
    for name in (
        "count_recipes",
        "get_recipe_count",
        "recipe_count",
        "count",
        "total_recipes",
    ):
        try:
            member = getattr(store, name, None)
        except Exception:
            continue
        if callable(member):
            try:
                count = _coerce_count(member())
            except Exception:
                continue
            if count is not None:
                return count
        else:
            count = _coerce_count(member)
            if count is not None:
                return count
    for name in (
        "list_recipes",
        "get_recipes",
        "all_recipes",
        "list_all_recipes",
        "recipes",
    ):
        try:
            member = getattr(store, name, None)
        except Exception:
            continue
        if member is None:
            continue
        if callable(member):
            try:
                items = member()
            except Exception:
                continue
        else:
            items = member
        if items is None or isinstance(items, (str, bytes, dict)):
            continue
        try:
            return len(items)
        except Exception:
            pass
        try:
            return sum(1 for _ in items)
        except Exception:
            continue
    for name in (
        "conn",
        "connection",
        "_conn",
        "_connection",
        "db",
        "_db",
        "sqlite_conn",
    ):
        try:
            conn = getattr(store, name, None)
        except Exception:
            continue
        if conn is not None and hasattr(conn, "execute"):
            count = _count_via_connection(conn)
            if count is not None:
                return count
    if hasattr(store, "execute"):
        count = _count_via_connection(store)
        if count is not None:
            return count
    return None


def _load_example_count(db_path: Path | str) -> int:
    try:
        with open_store(db_path) as store:
            return count_examples(store)
    except Exception:
        return 0


def _load_recipe_count(db_path: Path | str) -> int | None:
    try:
        with open_store(db_path) as store:
            count = _recipe_count_from_store(store)
            if count is not None:
                return count
    except Exception:
        pass
    if str(db_path) == ":memory:":
        return None
    try:
        path = Path(db_path)
    except Exception:
        return None
    try:
        if not path.is_file():
            return None
    except Exception:
        return None
    conn: Any = None
    try:
        uri = "file:" + quote(str(path.absolute())) + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        return _count_via_connection(conn)
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _database_filename(db_path: Path | str) -> str:
    text = str(db_path or "")
    if not text:
        return ""
    return Path(text).name


def _resolve_app_version(
    app: FastAPI,
    templates: Jinja2Templates,
    override: object = None,
) -> str | None:
    if isinstance(override, str) and override.strip():
        return override.strip()
    try:
        globals_map = templates.env.globals
    except Exception:
        globals_map = {}
    if isinstance(globals_map, dict):
        for key in ("app_version", "version"):
            value = globals_map.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    try:
        state = getattr(app, "state", None)
        for key in ("app_version", "version"):
            value = getattr(state, key, None) if state is not None else None
            if isinstance(value, str) and value.strip():
                return value.strip()
    except Exception:
        pass
    app_version_value = getattr(app, "version", None)
    if (
        isinstance(app_version_value, str)
        and app_version_value.strip()
        and app_version_value.strip() != "0.1.0"
    ):
        return app_version_value.strip()
    try:
        for dist_name in ("recipeinator", "Recipeinator"):
            try:
                value = importlib_metadata.version(dist_name)
            except Exception:
                continue
            if isinstance(value, str) and value.strip():
                return value.strip()
    except Exception:
        pass
    try:
        import recipeinator as package

        value = getattr(package, "__version__", None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    except Exception:
        pass
    if isinstance(app_version_value, str) and app_version_value.strip():
        return app_version_value.strip()
    return None


def _normalize_home_zip(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if _ZIP_RE.fullmatch(cleaned) is None:
        return None
    try:
        return normalize_zip(cleaned)
    except ValueError:
        return None


def _resolve_effective_home_zip(
    saved_home_zip: str | None,
    config_home_zip: str | None,
) -> tuple[str | None, str | None]:
    """Resolve home zip with env > saved > config precedence."""
    env_zip = _normalize_home_zip(os.environ.get(HOME_ZIP_ENV))
    if env_zip is not None:
        return env_zip, "environment"
    saved_zip = _normalize_home_zip(saved_home_zip)
    if saved_zip is not None:
        return saved_zip, "saved"
    config_zip = _normalize_home_zip(config_home_zip)
    if config_zip is not None:
        return config_zip, "config"
    return None, None


def effective_home_zip(
    saved_home_zip: str | None,
    config_home_zip: str | None,
) -> str | None:
    """Return the effective home zip (environment, saved setting, then config)."""
    resolved, _source = _resolve_effective_home_zip(saved_home_zip, config_home_zip)
    return resolved


def _form_str(form: Any, name: str) -> str:
    value = form.get(name, "")
    return value if isinstance(value, str) else ""


def _clear_requested(form: Any, *, force_clear: bool = False) -> bool:
    if force_clear:
        return True
    if _form_str(form, "action").strip().lower() in {"clear", "remove", "delete"}:
        return True
    for name in ("clear", "clear_home_zip", "home_zip_clear", "remove_home_zip"):
        if name in form and _form_str(form, name).strip().lower() not in {
            "0",
            "false",
            "no",
            "off",
        }:
            return True
    return False


def register_settings_routes(
    app: FastAPI,
    *,
    templates: Jinja2Templates,
    db_path: Path | str,
    config_home_zip: str | None = None,
    media_dir: Path | str | None = None,
    app_version: str | None = None,
    version: str | None = None,
) -> None:
    """Register the /settings page on app."""

    version_override = app_version or version

    def _read_saved_home_zip() -> str | None:
        with open_store(db_path) as st:
            return st.get_home_zip()

    def _read_page_fields() -> tuple[str, ...]:
        try:
            with open_store(db_path) as st:
                return page_fields.load_page_fields(st)
        except Exception:
            return page_fields.DEFAULT_PAGE_FIELDS

    def _read_default_print_style() -> str:
        try:
            with open_store(db_path) as st:
                return print_styles.load_default_style(st)
        except Exception:
            return print_styles.DEFAULT_STYLE

    def _read_default_print_paper() -> str:
        try:
            with open_store(db_path) as st:
                return print_styles.load_default_paper(st)
        except Exception:
            return print_styles.DEFAULT_PAPER

    def _refresh_home_zip_global() -> tuple[str | None, str | None]:
        try:
            saved = _read_saved_home_zip()
        except Exception:
            saved = None
        resolved = _resolve_effective_home_zip(saved, config_home_zip)
        try:
            templates.env.globals["home_zip_set"] = resolved[0] is not None
        except Exception:
            pass
        return resolved

    def _settings_context(
        request: Request, *, error: str | None = None
    ) -> dict[str, Any]:
        try:
            saved_home_zip = _read_saved_home_zip()
        except Exception:
            saved_home_zip = None
        effective_zip, source_key = _resolve_effective_home_zip(
            saved_home_zip, config_home_zip
        )
        try:
            templates.env.globals["home_zip_set"] = effective_zip is not None
        except Exception:
            pass
        elevation_ft: int | None = None
        elevation_message = ""
        if effective_zip is not None:
            choice = choose_elevation(None, effective_zip)
            raw_elevation = getattr(choice, "elevation_ft", None)
            elevation_ft = raw_elevation if isinstance(raw_elevation, int) else None
            raw_message = getattr(choice, "message", "")
            elevation_message = raw_message if isinstance(raw_message, str) else ""
        rating_raw = (request.cookies.get("rating_style") or "").strip().lower()
        rating_style = "stars" if rating_raw == "stars" else "like"
        units_pref = _parse_units_pref(request.cookies.get("units_pref", ""))
        instance_app_version = _resolve_app_version(app, templates, version_override)
        database_filename = _database_filename(db_path)
        recipe_count = _load_recipe_count(db_path)
        return {
            "csrf_token": getattr(app.state, "csrf_token", ""),
            "error": error,
            "form_error": error,
            "home_zip": effective_zip or "",
            "effective_home_zip": effective_zip or "",
            "saved_home_zip": saved_home_zip or "",
            "home_zip_set": effective_zip is not None,
            "home_zip_source": _SOURCE_LABELS.get(source_key or "", ""),
            "home_zip_source_key": source_key or "",
            "elevation_ft": elevation_ft,
            "elevation": elevation_ft,
            "elevation_message": elevation_message,
            "zip_in_table": effective_zip is not None and elevation_ft is not None,
            "rating_style": rating_style,
            "current_rating_style": rating_style,
            "units_pref": units_pref,
            "current_units_pref": units_pref,
            "saved_units_pref": units_pref,
            "units": units_pref,
            "show_pictures": request.cookies.get("show_pictures") != "0",
            "app_version": instance_app_version or "",
            "version": instance_app_version or "",
            "instance_version": instance_app_version or "",
            "database_filename": database_filename,
            "db_filename": database_filename,
            "backup_status": describe(read_status(db_path), datetime.now(timezone.utc)),
            "database_file": database_filename,
            "recipe_count": recipe_count,
            "recipes_count": recipe_count,
            "example_count": _load_example_count(db_path),
            "page_field_items": page_fields.PAGE_FIELDS,
            "page_fields_chosen": _read_page_fields(),
            "device_label": clean_device_label(request.cookies.get("device_label", "")),
            "device_summary": summarize_user_agent(request.headers.get("user-agent", "")),
            "print_styles": print_styles.PRINT_STYLES,
            "paper_sizes": print_styles.PAPER_SIZES,
            "default_print_style": _read_default_print_style(),
            "default_print_paper": _read_default_print_paper(),
        }

    def _render_settings(
        request: Request, *, error: str | None = None, status_code: int = 200
    ) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "settings.html",
            _settings_context(request, error=error),
            status_code=status_code,
        )

    _refresh_home_zip_global()

    async def _handle_settings_post(
        request: Request, *, force_clear: bool = False
    ) -> Any:
        form = await request.form()
        clear = _clear_requested(form, force_clear=force_clear)

        rating_style_value: str | None = None
        if "rating_style" in form:
            rating_style_value = _RATING_STYLE_ALIASES.get(
                _form_str(form, "rating_style").strip().lower()
            )
            if rating_style_value is None:
                return _render_settings(
                    request, error="Invalid rating style.", status_code=400
                )

        show_pictures_value: str | None = None
        if "show_pictures" in form:
            raw_show = _form_str(form, "show_pictures").strip().lower()
            if raw_show in _SHOW_TRUE:
                show_pictures_value = "1"
            elif raw_show in _SHOW_FALSE:
                show_pictures_value = "0"
            else:
                return _render_settings(
                    request,
                    error="Invalid show pictures value.",
                    status_code=400,
                )

        units_pref_value: str | None = None
        if "units" in form:
            units_pref_value = _parse_units_pref(_form_str(form, "units"))

        zip_raw: str | None = None
        for alias in _ZIP_ALIASES:
            if alias in form:
                zip_raw = _form_str(form, alias)
                break
        has_zip_field = zip_raw is not None
        normalized_zip: str | None = None
        if not clear and has_zip_field:
            if (
                units_pref_value is not None
                and zip_raw is not None
                and not zip_raw.strip()
            ):
                normalized_zip = None
            else:
                normalized_zip = _normalize_home_zip(zip_raw)
                if normalized_zip is None:
                    return _render_settings(
                        request,
                        error="Home zip must be five digits.",
                        status_code=400,
                    )

        try:
            if clear:
                with open_store(db_path) as st:
                    st.clear_home_zip()
            elif normalized_zip is not None:
                with open_store(db_path) as st:
                    st.set_home_zip(normalized_zip)
        except ValueError:
            return _render_settings(
                request,
                error="Home zip must be five digits.",
                status_code=400,
            )

        _refresh_home_zip_global()
        response = RedirectResponse(url="/settings", status_code=303)
        if rating_style_value is not None:
            response.set_cookie(
                "rating_style",
                rating_style_value,
                max_age=60 * 60 * 24 * 365,
                path="/",
                samesite="lax",
                httponly=True,
            )
        if show_pictures_value is not None:
            response.set_cookie(
                "show_pictures",
                show_pictures_value,
                max_age=60 * 60 * 24 * 365,
                path="/",
                samesite="lax",
                httponly=True,
            )
        if units_pref_value is not None:
            response.set_cookie(
                "units_pref",
                units_pref_value,
                max_age=60 * 60 * 24 * 365,
                path="/",
                samesite="lax",
                httponly=True,
            )
        return response

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request) -> HTMLResponse:
        return _render_settings(request)

    @app.post("/settings", response_model=None)
    async def settings_post(request: Request) -> Any:
        return await _handle_settings_post(request)

    @app.post("/settings/home-zip", response_model=None)
    async def settings_home_zip_post(request: Request) -> Any:
        return await _handle_settings_post(request)

    @app.post("/settings/home-zip/clear", response_model=None)
    async def settings_home_zip_clear(request: Request) -> Any:
        return await _handle_settings_post(request, force_clear=True)

    @app.post("/settings/device", response_model=None)
    async def settings_device_post(request: Request) -> Any:
        """Save or clear this device's label cookie for pantry scans."""
        form = await request.form()
        clear = _clear_requested(form)
        label = "" if clear else clean_device_label(_form_str(form, "device_label"))
        response = RedirectResponse(url="/settings#this-device-settings", status_code=303)
        if label:
            response.set_cookie(
                "device_label",
                label,
                max_age=60 * 60 * 24 * 365,
                path="/",
                samesite="lax",
                httponly=False,
            )
        else:
            response.delete_cookie("device_label", path="/")
        return response

    @app.post("/settings/recipe-page", response_model=None)
    async def settings_recipe_page_post(request: Request) -> Any:
        """Save which details show on the main recipe page (the rest stay in Recipe info)."""
        form = await request.form()
        chosen = [v for v in form.getlist("field") if isinstance(v, str)]
        with open_store(db_path) as st:
            page_fields.save_page_fields(st, chosen)
        return RedirectResponse(url="/settings#recipe-page-settings", status_code=303)

    @app.post("/settings/printing", response_model=None)
    async def settings_printing_post(request: Request) -> Any:
        """Save default print style and default paper size."""
        form = await request.form()
        raw_style = form.get("default_print_style", "")
        raw_paper = form.get("default_print_paper", "")
        with open_store(db_path) as st:
            print_styles.save_default_style(
                st, raw_style if isinstance(raw_style, str) else ""
            )
            print_styles.save_default_paper(
                st, raw_paper if isinstance(raw_paper, str) else ""
            )
        return RedirectResponse(url="/settings#printing-settings", status_code=303)

    def _method_plan() -> dict[str, list[tuple[str, str]]]:
        """What 'Tag cooking methods' would add, worked out from the recipes as they are now."""
        with open_store(db_path) as st:
            recipes = [st.get(row.recipe_id) for row in st.list_recipes()]
        return cooking_methods.plan_library(r for r in recipes if r is not None)

    def _methods_page(request: Request, plan: dict[str, list[tuple[str, str]]], *, applied: bool) -> HTMLResponse:
        rows = [
            {"method": method, "count": len(found), "examples": [title for _rid, title in found[:3]]}
            for method, found in plan.items()
        ]
        recipe_count = len({rid for found in plan.values() for rid, _title in found})
        return templates.TemplateResponse(
            request,
            "cooking_methods.html",
            {
                "csrf_token": getattr(app.state, "csrf_token", ""),
                "rows": rows,
                "recipe_count": recipe_count,
                "applied": applied,
            },
        )

    @app.get("/settings/cooking-methods", response_class=HTMLResponse)
    def settings_cooking_methods_preview(request: Request) -> HTMLResponse:
        """Preview only: per method, how many recipes would get the tag and a few examples."""
        return _methods_page(request, _method_plan(), applied=False)

    @app.post("/settings/cooking-methods", response_model=None)
    async def settings_cooking_methods_apply(request: Request) -> Any:
        """Add the guessed method tags after the owner confirms. Only adds: no tag is removed
        or changed, and a recipe that already has a method tag is left as the owner set it."""
        form = await request.form()
        if str(form.get("confirm") or "") != "yes":
            return RedirectResponse(url="/settings/cooking-methods", status_code=303)
        plan = _method_plan()
        with open_store(db_path) as st:
            for method, found in plan.items():
                st.bulk_apply([rid for rid, _title in found], field="tag", value=method)
        return _methods_page(request, plan, applied=True)

    _MEASUREMENT_GROUPS: tuple[tuple[str, str], ...] = tuple(
        (key, measurement_tidy.GROUP_LABELS[key])
        for key in measurement_tidy.GROUP_KEYS
    )

    @app.get("/settings/measurements", response_class=HTMLResponse)
    def settings_measurements_preview(request: Request) -> HTMLResponse:
        """Preview only: list per-recipe measurement changes grouped by kind; writes nothing."""
        with open_store(db_path) as st:
            plan = measurement_tidy.plan_library(st)
        select_all = request.query_params.get("select", "all").strip().lower() != "none"
        return templates.TemplateResponse(
            request,
            "measurements.html",
            {
                "csrf_token": getattr(app.state, "csrf_token", ""),
                "plan": plan,
                "group_order": _MEASUREMENT_GROUPS,
                "select_all": select_all,
                "applied": False,
                "result": None,
            },
        )

    @app.post("/settings/measurements", response_model=None)
    async def settings_measurements_apply(request: Request) -> Any:
        """Apply confirmed measurement cleanup to selected recipes."""
        form = await request.form()
        if str(form.get("confirm") or "") != "yes":
            return RedirectResponse(url="/settings/measurements", status_code=303)
        selected_ids = [
            str(v) for v in form.getlist("recipe_id") if isinstance(v, str) and v
        ]
        digests: dict[str, str] = {}
        ambiguous_choices: dict[tuple[str, int], str] = {}
        for key, value in form.multi_items():
            if not isinstance(key, str) or not isinstance(value, str):
                continue
            if key.startswith("digest__"):
                digests[key[len("digest__") :]] = value
            elif key.startswith("choice__"):
                rest = key[len("choice__") :]
                if "__" in rest:
                    rid, idx_str = rest.rsplit("__", 1)
                    if idx_str.isdigit():
                        ambiguous_choices[(rid, int(idx_str))] = value
        with open_store(db_path) as st:
            result = measurement_tidy.apply_cleanup(
                st,
                db_path,
                selected_ids,
                digests,
                ambiguous_choices,
            )
        return templates.TemplateResponse(
            request,
            "measurements.html",
            {
                "csrf_token": getattr(app.state, "csrf_token", ""),
                "plan": None,
                "group_order": _MEASUREMENT_GROUPS,
                "select_all": True,
                "applied": True,
                "result": result,
            },
        )

    @app.post("/settings/backup", response_model=None)
    async def settings_backup_post(request: Request) -> Any:
        try:
            with tempfile.TemporaryDirectory(
                prefix="recipeinator-backup-"
            ) as temp_dir:
                backup_path = create_backup(temp_dir, db_path, media_dir)
                backup_bytes = Path(backup_path).read_bytes()
        except (BackupError, OSError, ValueError):
            return _render_settings(
                request, error="Could not create backup.", status_code=500
            )
        filename = f"recipeinator-backup-{datetime.now().strftime('%Y%m%d')}.zip"
        return Response(
            content=backup_bytes,
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"'
            },
        )

    def _render_prices_settings(
        request: Request,
        *,
        error: str = "",
        notice: str = "",
        zip_code: str = "",
        locations: list[kroger.KrogerLocation] | None = None,
        status_code: int = 200,
    ) -> Any:
        with open_store(db_path) as st:
            has_creds = kroger.has_credentials(st)
            loc_id, loc_name = kroger.get_location(st)
        default_zip = zip_code
        if not default_zip:
            effective_zip = effective_home_zip(
                db_path, config_home_zip=config_home_zip
            )
            default_zip = effective_zip or ""
        return templates.TemplateResponse(
            request,
            "settings_prices.html",
            {
                "csrf_token": getattr(app.state, "csrf_token", ""),
                "has_credentials": has_creds,
                "location_id": loc_id,
                "location_name": loc_name,
                "zip_code": default_zip,
                "locations": locations,
                "error": error,
                "notice": notice,
            },
            status_code=status_code,
        )

    @app.get("/settings/prices", response_model=None)
    def settings_prices_page(request: Request) -> Any:
        notice = ""
        flag = (request.query_params.get("saved") or "").strip()
        if flag == "credentials":
            notice = "Kroger credentials saved."
        elif flag == "cleared":
            notice = "Kroger credentials cleared."
        elif flag == "location":
            notice = "Fred Meyer store saved."
        return _render_prices_settings(request, notice=notice)

    @app.post("/settings/prices/credentials", response_model=None)
    async def settings_prices_credentials(request: Request) -> Any:
        form = await request.form()
        client_id = str(form.get("client_id") or "").strip()
        client_secret = str(form.get("client_secret") or "").strip()
        try:
            with open_store(db_path) as st:
                kroger.save_credentials(st, client_id, client_secret)
        except ValueError as exc:
            return _render_prices_settings(
                request, error=str(exc), status_code=400
            )
        return RedirectResponse(
            url="/settings/prices?saved=credentials", status_code=303
        )

    @app.post("/settings/prices/clear", response_model=None)
    async def settings_prices_clear(request: Request) -> Any:
        with open_store(db_path) as st:
            kroger.clear_credentials(st)
        return RedirectResponse(
            url="/settings/prices?saved=cleared", status_code=303
        )

    @app.post("/settings/prices/locations", response_model=None)
    async def settings_prices_locations(request: Request) -> Any:
        form = await request.form()
        zip_code = str(form.get("zip_code") or "").strip()
        with open_store(db_path) as st:
            client_id, client_secret = kroger.get_credentials(st)
        if not (client_id and client_secret):
            return _render_prices_settings(
                request,
                error="Save your Kroger client ID and secret first.",
                zip_code=zip_code,
                status_code=400,
            )
        transport = getattr(app.state, "kroger_transport", None)
        try:
            found = kroger.search_locations(
                client_id,
                client_secret,
                zip_code,
                transport=transport,
            )
        except ValueError as exc:
            return _render_prices_settings(
                request, error=str(exc), zip_code=zip_code, status_code=400
            )
        except kroger.KrogerError as exc:
            return _render_prices_settings(
                request, error=str(exc), zip_code=zip_code, status_code=200
            )
        return _render_prices_settings(
            request, zip_code=zip_code, locations=found
        )

    @app.post("/settings/prices/location", response_model=None)
    async def settings_prices_location(request: Request) -> Any:
        form = await request.form()
        loc_id = str(form.get("location_id") or "").strip()
        loc_name = str(form.get("location_name") or "").strip()
        try:
            with open_store(db_path) as st:
                kroger.save_location(st, loc_id, loc_name)
        except ValueError as exc:
            return _render_prices_settings(
                request, error=str(exc), status_code=400
            )
        return RedirectResponse(
            url="/settings/prices?saved=location", status_code=303
        )
