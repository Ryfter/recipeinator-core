"""Routes for AI-suggested weekly meal plans."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from recipeinator.aisettings import ById, awake_map, pick
from recipeinator.ai_providers import (
    default_supplier_factory,
    host_kind,
    provider_host,
)
from recipeinator.aiplan import (
    Candidate,
    Proposal,
    apply_proposals,
    propose_week,
    provider_warning,
)
from recipeinator.mealplan import dump_plan, parse_plan, week_days, week_start
from recipeinator.pantry import parse_have
from recipeinator.store import open_store

_PROVIDER_KEY = "ai_plan_provider"
_HOSTS_KEY = "ai_plan_cloud_hosts"
_CLOUD_OK_KEY = "ai_plan_cloud_ok"
_PLAN_KEY = "meal_plan"  # same setting key the meal-plan routes use
_LUNCH_KEY = "meal_plan_lunch"
_HOUSEHOLD_KEY = "household_size"
_PANTRY_KEY = "pantry_have"
_SUFFIXES = {
    "local": "(on this computer)",
    "network": "(on your network)",
    "internet": "(online)",
}
_TRUTHY = {"1", "true", "on", "yes"}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII)


def _is_one(value: Any) -> bool:
    return str(value or "").strip().casefold() in _TRUTHY


def _parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if _DATE_RE.fullmatch(text) is None:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _monday(value: Any) -> date:
    return week_start(_parse_date(value) or date.today())


def _form(form: Any, name: str) -> str:
    try:
        value = form.get(name, "")
    except Exception:
        return ""
    if value is None:
        return ""
    return str(value).strip()


def _form_raw(form: Any, name: str) -> str:
    try:
        value = form.get(name, "")
    except Exception:
        return ""
    return "" if value is None else str(value)


def _form_list(form: Any, name: str) -> list[str]:
    getlist = getattr(form, "getlist", None)
    if callable(getlist):
        try:
            return [str(value).strip() for value in getlist(name) if str(value).strip()]
        except Exception:
            pass
    value = _form(form, name)
    return [value] if value else []


def _get_setting(store: Any, key: str) -> str:
    getter = getattr(store, "get_setting", None)
    if getter is None:
        return ""
    try:
        value = getter(key)
    except TypeError:
        try:
            value = getter(key, "")
        except Exception:
            return ""
    except Exception:
        return ""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, dict)):
        try:
            return json.dumps(value)
        except Exception:
            return ""
    return str(value)


def _remembered_hosts(store: Any) -> set[str]:
    hosts: set[str] = set()
    for key in (_HOSTS_KEY, _CLOUD_OK_KEY):
        raw = _get_setting(store, key)
        for part in re.split(r"[\r\n,]+", raw):
            host = part.strip()
            if host and host != "1":
                hosts.add(host.casefold())
    return hosts


def _load_lunch_days(store: Any) -> set[date]:
    raw = _get_setting(store, _LUNCH_KEY)
    if not raw.strip():
        return set()
    try:
        data = json.loads(raw)
    except Exception:
        return set()
    if not isinstance(data, list):
        return set()
    result: set[date] = set()
    for item in data:
        parsed = _parse_date(item if isinstance(item, str) else "")
        if parsed is not None:
            result.add(parsed)
    return result


def _load_household_size(store: Any) -> int:
    try:
        value = int(_get_setting(store, _HOUSEHOLD_KEY).strip())
    except Exception:
        return 4
    return value if 1 <= value <= 20 else 4


def _pantry_names(store: Any) -> list[str]:
    try:
        values = parse_have(_get_setting(store, _PANTRY_KEY)) or []
    except Exception:
        return []
    result: list[str] = []
    for value in values:
        text = " ".join(str(value).split())
        if text:
            result.append(text)
    return result


def _load_plan(store: Any) -> Any:
    return parse_plan(_get_setting(store, _PLAN_KEY))


def _planned_map(plan: Any, monday: date) -> dict[date, list[str]]:
    result: dict[date, list[str]] = {}
    if not isinstance(plan, dict):
        return result
    for day in week_days(monday):
        values = plan.get(day.isoformat(), [])
        if values:
            result[day] = [str(value) for value in values]
    return result


def _provider_host(provider: Any) -> str:
    try:
        host = provider_host(provider)
    except Exception:
        host = ""
    if host:
        return str(host).strip()
    raw = str(
        getattr(provider, "base_url", "")
        or getattr(provider, "url", "")
        or getattr(provider, "endpoint", "")
        or ""
    )
    parsed = urlparse(raw)
    return (parsed.hostname or raw.rstrip("/")).strip()


def _provider_kind(host: str) -> str:
    try:
        return str(host_kind(host))
    except Exception:
        lowered = host.casefold()
        if lowered in {"localhost", "::1"} or lowered.startswith("127."):
            return "local"
        return "internet"


def _provider_options(providers: Sequence[Any], selected_id: str) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    awake = awake_map(list(providers))
    for provider in providers:
        provider_id = str(getattr(provider, "id", "") or "")
        host = _provider_host(provider)
        kind = _provider_kind(host)
        label = str(getattr(provider, "label", "") or provider_id or "AI provider")
        options.append(
            {
                "id": provider_id,
                "label": label,
                "host": host,
                "kind": kind,
                "suffix": _SUFFIXES.get(kind, "(online)"),
                "selected": provider_id == selected_id,
                "awake": awake.get(provider_id, True),
            }
        )
    return options


def _source_value(sources: Sequence[Any], names: Sequence[str]) -> Any:
    for source in sources:
        if source is None:
            continue
        for name in names:
            try:
                value = source.get(name) if isinstance(source, dict) else getattr(source, name, None)
            except Exception:
                value = None
            if value is None:
                continue
            if isinstance(value, str) and not value.strip():
                continue
            if isinstance(value, (list, tuple, set)) and len(value) == 0:
                continue
            return value
    return None


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return _parse_date(value.strip()[:10])
    return None


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except Exception:
        try:
            return int(float(str(value).strip()))
        except Exception:
            return default


def _as_servings(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = int(float(str(value).strip())) if isinstance(value, str) else int(value)
    except Exception:
        match = re.search(r"\d+", str(value))
        if match is None:
            return None
        number = int(match.group(0))
    return number if number > 0 else None


def _clean_title(value: Any, version: Any = None) -> str:
    text = " ".join(str(value or "").split())
    text = re.sub(r"\s*[\(\[]\s*(?:v|version|ver|rev\.?)\s*\d+\s*[\)\]]\s*$", "", text, flags=re.I)
    text = re.sub(r"\s*(?:\u2014|--|\u2013|-)\s*(?:v|version|ver|rev\.?)\s*\d+\s*$", "", text, flags=re.I)
    text = re.sub(r"\s+(?:v|version)\s*\d+\s*$", "", text, flags=re.I)
    if version not in (None, ""):
        try:
            number = int(version)
        except Exception:
            number = None
        if number is not None:
            text = re.sub(rf"\s*(?:[\(\[]|-|\u2014)?\s*v{number}\s*[\)\]]?\s*$", "", text, flags=re.I)
    if " \u2014 " in text:
        head, tail = text.split(" \u2014 ", 1)
        if re.search(r"\d|version|variant|scale|scaled|convert|altitude|smart", tail, flags=re.I):
            text = head
    return text.strip(" \t-")


def _tags_value(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return tuple(part.strip() for part in re.split(r"[,\n;]+", value) if part.strip())
    try:
        return tuple(str(item).strip() for item in value if str(item).strip())
    except Exception:
        text = str(value).strip()
        return (text,) if text else ()


def _rating_up(sources: Sequence[Any]) -> bool:
    raw = _source_value(sources, ("rating_up", "liked", "is_liked", "favorite", "is_favorite", "is_favourite"))
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str) and raw.strip():
        return raw.strip().casefold() in {"up", "liked", "yes", "true", "1", "thumbs_up", "thumb_up", "positive"}
    rating = _source_value(sources, ("rating", "user_rating", "vote"))
    if isinstance(rating, str):
        return rating.strip().casefold() in {"up", "liked", "yes", "true", "1", "thumbs_up", "thumb_up", "positive"}
    return False


def _candidate(recipe_id: str, sources: Sequence[Any]) -> Candidate | None:
    resolved_id = str(_source_value(sources, ("recipe_id", "id")) or recipe_id).strip()
    title_raw = _source_value(
        sources,
        ("base_title", "title_without_version", "title", "display_title", "name"),
    )
    title = _clean_title(title_raw or resolved_id, _source_value(sources, ("version", "recipe_version")))
    if not resolved_id or not title:
        return None
    made_count = _as_int(
        _source_value(sources, ("times_made", "made_count", "times_cooked", "cook_count", "make_count")),
        0,
    )
    return Candidate(
        recipe_id=resolved_id,
        title=title,
        servings=_as_servings(_source_value(sources, ("servings", "serves", "yield_servings", "portions"))),
        tags=_tags_value(_source_value(sources, ("tags", "keywords", "categories"))),
        last_made=_as_date(_source_value(sources, ("last_made", "last_made_on", "last_cooked", "last_prepared"))),
        made_count=max(0, made_count),
        rating_up=_rating_up(sources),
    )


def _load_candidates(store: Any) -> list[Candidate]:
    candidates: list[Candidate] = []
    seen: set[str] = set()
    try:
        rows = store.list_recipes()
    except Exception:
        return candidates
    for row in rows or []:
        if isinstance(row, dict):
            raw_id = row.get("recipe_id", row.get("id"))
        elif isinstance(row, str):
            raw_id = row
        else:
            raw_id = getattr(row, "recipe_id", None) or getattr(row, "id", None)
        recipe_id = "" if raw_id is None else str(raw_id).strip()
        if not recipe_id:
            continue
        full = None
        try:
            full = store.get(recipe_id)
        except Exception:
            full = None
        sources = [source for source in (full, row) if source is not None]
        candidate = _candidate(recipe_id, sources)
        if candidate is not None and candidate.recipe_id not in seen:
            seen.add(candidate.recipe_id)
            candidates.append(candidate)
    return candidates


def register_aiplan_routes(
    app: Any,
    templates: Any,
    *,
    db_path: Path | str,
    providers: Sequence[Any],
    supplier_factory: Any = None,
    environ: Any = None,
) -> None:
    """Register the AI weekly-plan suggestion, review and accept routes."""

    providers_tuple = providers if providers is not None else ()  # may change while running
    by_id = ById(providers_tuple)
    effective_factory = supplier_factory if supplier_factory is not None else default_supplier_factory
    env_map = os.environ if environ is None else environ

    def _csrf(request: Request) -> str:
        try:
            state = getattr(app, "state", None)
            return str(getattr(state, "csrf_token", "") or "")
        except Exception:
            return ""

    def _render_form(
        request: Request,
        *,
        monday: date,
        selected_id: str,
        wishes: str = "",
        warning: str | None = None,
        warning_host: str = "",
        notes: Sequence[str] = (),
    ) -> Any:
        options = _provider_options(providers_tuple, selected_id)
        note_list = list(notes or ())
        return templates.TemplateResponse(
            request,
            "aiplan.html",
            {
                "providers": options,
                "has_providers": bool(options),
                "start": monday,
                "start_iso": monday.isoformat(),
                "week_start_iso": monday.isoformat(),
                "selected_provider": selected_id,
                "provider_id": selected_id,
                "wishes": wishes,
                "warning": warning,
                "provider_warning": warning,
                "warning_host": warning_host,
                "notes": note_list,
                "error": note_list[0] if note_list else "",
                "csrf_token": _csrf(request),
            },
        )

    @app.get("/plan/ai", response_class=HTMLResponse)
    def ai_plan_page(request: Request) -> Any:
        monday = _monday(request.query_params.get("start", ""))
        selected = ""
        try:
            with open_store(db_path) as store:
                selected = _get_setting(store, _PROVIDER_KEY).strip()
        except Exception:
            selected = ""
        if selected not in by_id:
            selected = str(getattr(providers_tuple[0], "id", "") or "") if providers_tuple else ""
        awake = pick(list(providers_tuple), selected)
        if awake is not None:
            selected = awake.id
        return _render_form(request, monday=monday, selected_id=selected)

    @app.post("/plan/ai", response_model=None)
    async def ai_plan_submit(request: Request) -> Any:
        form = await request.form()
        monday = _monday(_form(form, "start") or _form(form, "date") or _form(form, "day"))
        provider_id = _form(form, "provider") or _form(form, "provider_id") or _form(form, "id")
        wishes = _form_raw(form, "wishes")
        confirm_cloud = _form(form, "confirm_cloud") or _form(form, "confirm")
        remember = _form(form, "remember")

        provider = by_id.get(provider_id)
        if provider is None:
            return PlainTextResponse(f"Unknown AI provider: {provider_id!r}", status_code=400)

        host = _provider_host(provider)
        remembered: set[str] = set()
        try:
            with open_store(db_path) as store:
                remembered = _remembered_hosts(store)
                store.set_setting(_PROVIDER_KEY, provider_id)
        except Exception:
            remembered = set()

        try:
            warning_text = provider_warning(provider)
        except Exception:
            warning_text = None
        if warning_text is not None and host.casefold() not in remembered and not _is_one(confirm_cloud):
            return _render_form(
                request,
                monday=monday,
                selected_id=provider_id,
                wishes=wishes,
                warning=warning_text,
                warning_host=host or str(getattr(provider, "label", "") or provider_id),
            )

        env_name = str(getattr(provider, "api_key_env", "") or "")
        api_key = None
        if env_name:
            try:
                api_key = env_map.get(env_name) if hasattr(env_map, "get") else None
            except Exception:
                api_key = None
            if not api_key:
                return _render_form(
                    request,
                    monday=monday,
                    selected_id=provider_id,
                    wishes=wishes,
                    notes=(f"The API key environment variable {env_name} is not set, so nothing was sent.",),
                )

        candidates: list[Candidate] = []
        planned: dict[date, list[str]] = {}
        lunch_days: set[date] = set()
        household = 4
        pantry_names: list[str] = []
        try:
            with open_store(db_path) as store:
                store.set_setting(_PROVIDER_KEY, provider_id)
                if _is_one(confirm_cloud) and _is_one(remember) and host:
                    hosts = _remembered_hosts(store)
                    hosts.add(host.casefold())
                    store.set_setting(_HOSTS_KEY, "\n".join(sorted(hosts)))
                    store.set_setting(_CLOUD_OK_KEY, "1")
                candidates = _load_candidates(store)
                planned = _planned_map(_load_plan(store), monday)
                lunch_days = _load_lunch_days(store)
                household = _load_household_size(store)
                pantry_names = _pantry_names(store)
        except Exception:
            candidates = []
            planned = {}
            lunch_days = set()
            household = 4
            pantry_names = []

        try:
            result = await run_in_threadpool(
                propose_week,
                provider,
                candidates,
                start=monday,
                lunch_days=lunch_days,
                planned=planned,
                household=household,
                pantry=pantry_names,
                wishes=wishes,
                supplier_factory=effective_factory,
                api_key=api_key,
            )
        except Exception:
            result = None

        if result is None or not getattr(result, "ok", False):
            notes = tuple(getattr(result, "notes", ()) or ()) if result is not None else ()
            if not notes:
                notes = ("The AI did not return a usable plan.",)
            return _render_form(
                request,
                monday=monday,
                selected_id=provider_id,
                wishes=wishes,
                notes=notes,
            )

        proposal_rows: list[dict[str, Any]] = []
        for proposal in getattr(result, "proposals", ()) or ():
            day = _as_date(getattr(proposal, "day", None)) or monday
            recipe_id = str(getattr(proposal, "recipe_id", "") or "")
            proposal_rows.append(
                {
                    "day": day,
                    "day_iso": day.isoformat(),
                    "date": day.isoformat(),
                    "label": f"{day:%a} {day.isoformat()}",
                    "day_label": f"{day:%a} {day.isoformat()}",
                    "recipe_id": recipe_id,
                    "title": str(getattr(proposal, "title", "") or recipe_id),
                    "reason": str(getattr(proposal, "reason", "") or ""),
                    "value": f"{day.isoformat()}|{recipe_id}",
                }
            )
        return templates.TemplateResponse(
            request,
            "aiplan_review.html",
            {
                "proposals": proposal_rows,
                "notes": list(getattr(result, "notes", ()) or ()),
                "start": monday,
                "start_iso": monday.isoformat(),
                "week_start_iso": monday.isoformat(),
                "provider_id": provider_id,
                "csrf_token": _csrf(request),
            },
        )

    @app.post("/plan/ai/accept", response_model=None)
    async def ai_plan_accept(request: Request) -> Any:
        form = await request.form()
        monday = _monday(_form(form, "start") or _form(form, "date") or _form(form, "day"))

        proposal_values = _form_list(form, "proposals") or _form_list(form, "proposal")
        selected_values: list[str] = []
        for name in ("selected", "selected_proposals", "chosen", "checked"):
            values = _form_list(form, name)
            if values:
                selected_values = values
                break
        if _form(form, "use_selected") == "1":
            if proposal_values:
                effective = [value for value in proposal_values if value in set(selected_values)] if selected_values else []
            else:
                effective = list(selected_values)
        elif selected_values:
            if proposal_values:
                effective = [value for value in proposal_values if value in set(selected_values)]
            else:
                effective = list(selected_values)
        else:
            effective = list(proposal_values)

        deduplicated: list[str] = []
        seen_values: set[str] = set()
        for value in effective:
            if value not in seen_values:
                seen_values.add(value)
                deduplicated.append(value)

        week = set(week_days(monday))
        with open_store(db_path) as store:
            candidates_by_id = {candidate.recipe_id: candidate for candidate in _load_candidates(store)}
            valid: list[Proposal] = []
            seen_pairs: set[tuple[date, str]] = set()
            for raw in deduplicated:
                if "|" not in raw:
                    continue
                day_text, recipe_id = raw.split("|", 1)
                day = _parse_date(day_text.strip())
                recipe_id = recipe_id.strip()
                if day is None or day not in week or not recipe_id:
                    continue
                canonical = None
                title = ""
                recipe = None
                try:
                    recipe = store.get(recipe_id)
                except Exception:
                    recipe = None
                if recipe is not None:
                    canonical = str(getattr(recipe, "recipe_id", "") or getattr(recipe, "id", "") or recipe_id)
                    title = _clean_title(getattr(recipe, "title", "") or canonical)
                elif recipe_id in candidates_by_id:
                    canonical = recipe_id
                    title = candidates_by_id[recipe_id].title
                else:
                    continue
                pair = (day, canonical)
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                if canonical in candidates_by_id:
                    title = candidates_by_id[canonical].title
                valid.append(Proposal(day=day, recipe_id=canonical, title=title, reason=""))
            if valid:
                plan = _load_plan(store)
                store.set_setting(_PLAN_KEY, dump_plan(apply_proposals(plan, valid)))

        return RedirectResponse(url=f"/plan?start={monday.isoformat()}", status_code=303)
