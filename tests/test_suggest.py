"""Tests for recipeinator.suggest and the /suggest route (invented data only)."""

from __future__ import annotations

from dataclasses import MISSING
from dataclasses import fields as dataclass_fields
from dataclasses import is_dataclass
from datetime import date, timedelta
import importlib
import inspect
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from recipeinator.store import RecipeRow, open_store
from recipeinator.suggest import suggest

TODAY = date(2026, 12, 6)


def _days_ago(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


def _days_before_now(days: int) -> str:
    return (date.today() - timedelta(days=days)).isoformat()


def _row(
    recipe_id: str = "r1",
    title: str = "Recipe One",
    flag: str = "",
    rating: int = 0,
    times_made: int = 0,
    last_made: str = "",
    version: str = "",
):
    values = {
        "recipe_id": recipe_id,
        "title": title,
        "flag": flag,
        "rating": rating,
        "times_made": times_made,
        "last_made": last_made,
        "version": version,
    }
    try:
        return RecipeRow(**values)
    except Exception:
        pass
    if is_dataclass(RecipeRow):
        kwargs = {}
        for field in dataclass_fields(RecipeRow):
            if field.name in values:
                kwargs[field.name] = values[field.name]
            elif field.default is not MISSING:
                continue
            elif getattr(field, "default_factory", MISSING) is not MISSING:
                continue
            else:
                ann = str(field.type).lower()
                if "bool" in ann:
                    kwargs[field.name] = False
                elif "int" in ann:
                    kwargs[field.name] = 0
                elif "list" in ann or "tuple" in ann or "sequence" in ann or "dict" in ann:
                    kwargs[field.name] = [] if "dict" not in ann else {}
                else:
                    kwargs[field.name] = ""
        try:
            return RecipeRow(**kwargs)
        except Exception:
            pass
    return SimpleNamespace(**values)


def _by_heading(groups):
    return dict(groups)


def _ids(suggestions):
    return [s.recipe_id for s in suggestions]


def _all_ids(groups):
    return [s.recipe_id for _heading, suggestions in groups for s in suggestions]


def _fav_ids(groups):
    return _ids(_by_heading(groups).get("Favorites you have not made lately", []))


# --- pure suggest() tests -------------------------------------------------


def test_empty_rows():
    assert suggest([], TODAY) == []
    assert suggest((), TODAY, seed=1) == []


@pytest.mark.parametrize(
    "days,expected",
    [(0, False), (1, False), (59, False), (60, True), (61, True), (90, True), (365, True)],
)
def test_favorites_sixty_day_boundary(days, expected):
    row = _row("r-boundary", "Boundary Stew", rating=5, times_made=2, last_made=_days_ago(days))
    groups = suggest([row], TODAY, seed=0)
    favorites = _by_heading(groups).get("Favorites you have not made lately", [])
    assert bool(favorites) is expected
    if expected:
        assert favorites[0].recipe_id == "r-boundary"
        assert favorites[0].reason == f"Not made in {days} days"


@pytest.mark.parametrize("flag", ["up", "Up", "UP", " up ", "Thumbs up", "thumbs up", "THUMBS UP", " Thumbs Up "])
def test_thumbs_up_spellings_qualify_for_favorites(flag):
    row = _row("r-up", "Liked Soup", flag=flag, rating=0, times_made=2, last_made=_days_ago(90))
    groups = suggest([row], TODAY, seed=0)
    assert _fav_ids(groups) == ["r-up"]


@pytest.mark.parametrize("rating,expected", [(5, True), (4, True), (3, False), (1, False), (0, False)])
def test_favorites_rating_rule(rating, expected):
    row = _row("r-rating", "Rated Dish", flag="", rating=rating, times_made=2, last_made=_days_ago(100))
    groups = suggest([row], TODAY, seed=0)
    assert ("r-rating" in _fav_ids(groups)) is expected


def test_favorite_never_made_reason():
    row = _row("r-never-fav", "Never Tried Favorite", flag="up", rating=0, times_made=0, last_made="")
    groups = suggest([row], TODAY, seed=0)
    favorites = _by_heading(groups)["Favorites you have not made lately"]
    assert _ids(favorites) == ["r-never-fav"]
    assert favorites[0].reason == "Liked, never made"
    assert favorites[0].title == "Never Tried Favorite"


@pytest.mark.parametrize(
    "flag",
    ["down", "Down", "DOWN", " down ", "Thumbs down", "thumbs down", "THUMBS DOWN", " Thumbs Down "],
)
def test_thumbs_down_excluded_everywhere(flag):
    # This row would qualify for favorites, never-made, and pick-for-tonight.
    row = _row("r-down", "Down Dish", flag=flag, rating=5, times_made=0, last_made=_days_ago(90))
    assert suggest([row], TODAY, seed=0) == []


def test_long_spellings_also_work():
    up = _row("up-long", "Long Up Dish", flag="Thumbs up", rating=0, times_made=2, last_made=_days_ago(90))
    down = _row("down-long", "Long Down Dish", flag="Thumbs down", rating=5, times_made=0, last_made="")
    groups = suggest([up, down], TODAY, seed=0)
    assert _all_ids(groups) == ["up-long"]
    assert _fav_ids(groups) == ["up-long"]


def test_short_down_excluded_with_other_rows_present():
    fav_down = _row("down-fav", "Down Favorite", flag="down", rating=5, times_made=2, last_made=_days_ago(90))
    never_down = _row("down-never", "Down Never", flag="down", rating=0, times_made=0, last_made="")
    control = _row("control", "Control Pasta", flag="", rating=0, times_made=1, last_made=_days_ago(1))
    groups = suggest([fav_down, never_down, control], TODAY, seed=0)
    assert _all_ids(groups) == ["control"]
    assert [heading for heading, _s in groups] == ["Pick for tonight"]
    assert groups[0][1][0].reason == "Chosen at random"


def test_favorites_ordering():
    rows = [
        _row("mid-z", "Zulu mid", rating=4, times_made=2, last_made=_days_ago(90)),
        _row("old", "Oldest Stew", rating=4, times_made=3, last_made=_days_ago(120)),
        _row("mid-a", "alpha mid", rating=4, times_made=2, last_made=_days_ago(90)),
        _row("never", "Never Bites", flag="up", rating=0, times_made=0, last_made=""),
        _row("mid-high", "Mid High", rating=5, times_made=2, last_made=_days_ago(90)),
    ]
    groups = suggest(rows, TODAY, seed=0, per_group=10)
    favorites = _by_heading(groups)["Favorites you have not made lately"]
    assert _ids(favorites) == ["never", "old", "mid-high", "mid-a", "mid-z"]
    assert favorites[0].reason == "Liked, never made"
    assert favorites[1].reason == "Not made in 120 days"


def test_never_made_group():
    fav_never = _row("fav-never", "Favorite Never", flag="up", rating=0, times_made=0, last_made="")
    plain_a = _row("plain-a", "Plain Never A", rating=0, times_made=0, last_made="")
    plain_b = _row("plain-b", "Plain Never B", rating=1, times_made=0, last_made="")
    made = _row("made", "Already Made", rating=0, times_made=3, last_made=_days_ago(1))
    groups = suggest([plain_a, made, fav_never, plain_b], TODAY, seed=3, per_group=10)
    by_heading = _by_heading(groups)
    assert _fav_ids(groups) == ["fav-never"]
    never = by_heading.get("Never made", [])
    assert set(_ids(never)) == {"plain-a", "plain-b"}
    assert {s.reason for s in never} == {"Not made yet"}
    assert "made" not in _ids(never)


def test_pick_for_tonight_exactly_one():
    rows = [
        _row("recent-1", "Recent One", times_made=1, last_made=_days_ago(1)),
        _row("recent-2", "Recent Two", times_made=2, last_made=_days_ago(2)),
        _row("recent-3", "Recent Three", times_made=1, last_made=_days_ago(3)),
    ]
    groups = suggest(rows, TODAY, seed=11)
    assert [heading for heading, _s in groups] == ["Pick for tonight"]
    pick = groups[0][1]
    assert len(pick) == 1
    assert pick[0].reason == "Chosen at random"
    assert pick[0].recipe_id in {"recent-1", "recent-2", "recent-3"}


def test_pick_omitted_when_no_candidates_left():
    only_favorite = _row("only-fav", "Only Favorite", flag="up", times_made=2, last_made=_days_ago(90))
    groups = suggest([only_favorite], TODAY, seed=0)
    assert [heading for heading, _s in groups] == ["Favorites you have not made lately"]


def test_group_order_and_reasons():
    rows = [
        _row("pick-only", "Pick Only Pasta", times_made=1, last_made=_days_ago(1)),
        _row("never-only", "Never Only Salad", times_made=0, last_made=""),
        _row("fav-only", "Favorite Only Soup", flag="up", times_made=2, last_made=_days_ago(75)),
    ]
    groups = suggest(rows, TODAY, seed=0)
    assert [heading for heading, _s in groups] == [
        "Favorites you have not made lately",
        "Never made",
        "Pick for tonight",
    ]
    by_heading = _by_heading(groups)
    assert by_heading["Favorites you have not made lately"][0].reason == "Not made in 75 days"
    assert by_heading["Never made"][0].reason == "Not made yet"
    assert by_heading["Pick for tonight"][0].recipe_id == "pick-only"
    assert by_heading["Pick for tonight"][0].reason == "Chosen at random"


@pytest.mark.parametrize("per_group,expected_never_count", [(1, 1), (2, 2), (3, 3)])
def test_per_group_cap_never_made(per_group, expected_never_count):
    rows = [_row(f"never-{i}", f"Never {i}", times_made=0, last_made="") for i in range(6)]

    groups = suggest(rows, TODAY, seed=5, per_group=per_group)
    never = _by_heading(groups).get("Never made", [])
    assert len(never) == expected_never_count


def test_per_group_cap_favorites():
    rows = [
        _row(f"fav-{i}", f"Favorite {i}", rating=5, times_made=2, last_made=_days_ago(100 + i))
        for i in range(6)
    ]
    groups = suggest(rows, TODAY, seed=0, per_group=2)
    assert len(_by_heading(groups)["Favorites you have not made lately"]) == 2
    # Oldest first within the cap.
    assert _fav_ids(groups) == ["fav-5", "fav-4"]


def test_per_group_default_is_three():
    rows = [_row(f"never-{i}", f"Never {i}", times_made=0) for i in range(5)]
    groups = suggest(rows, TODAY, seed=5)
    assert len(_by_heading(groups)["Never made"]) == 3


def test_seed_reproducibility_pure():
    never_rows = [_row(f"seed-never-{i}", f"Seeded Never {i}", times_made=0) for i in range(8)]
    first = suggest(never_rows, TODAY, seed=42)
    second = suggest(list(never_rows), TODAY, seed=42)
    assert first == second

    recent_rows = [_row(f"seed-recent-{i}", f"Seeded Recent {i}", times_made=1, last_made=_days_ago(1)) for i in range(6)]
    assert suggest(recent_rows, TODAY, seed=99) == suggest(recent_rows, TODAY, seed=99)


def test_no_repeats_across_groups():
    rows = [
        _row("fav-old", "Fav Old", flag="up", times_made=2, last_made=_days_ago(90)),
        _row("fav-never", "Fav Never", rating=5, times_made=0, last_made=""),
        _row("down-1", "Down One", flag="down", rating=5, times_made=0),
        _row("down-2", "Down Two", flag="Thumbs down", rating=5, times_made=2, last_made=_days_ago(90)),
    ]
    rows += [_row(f"plain-never-{i}", f"Plain Never {i}", times_made=0) for i in range(4)]
    rows += [_row(f"recent-{i}", f"Recent {i}", times_made=1, last_made=_days_ago(1)) for i in range(3)]
    groups = suggest(rows, TODAY, seed=5, per_group=10)
    all_ids = _all_ids(groups)
    assert len(all_ids) == len(set(all_ids))
    assert "down-1" not in all_ids
    assert "down-2" not in all_ids
    assert len(_by_heading(groups)["Pick for tonight"]) == 1


@pytest.mark.parametrize("bad", ["not-a-date", "2026-13-01", "2026-02-30", "32/01/2026", "garbage"])
def test_bad_last_made_counts_as_never_made(bad):
    row = _row("r-bad", "Bad Date Dish", flag="up", rating=0, times_made=2, last_made=bad)
    groups = suggest([row], TODAY, seed=0)
    favorites = _by_heading(groups)["Favorites you have not made lately"]
    assert _ids(favorites) == ["r-bad"]
    assert favorites[0].reason == "Liked, never made"


def test_bad_last_made_orders_before_old_favorites():
    bad = _row("r-bad", "Bad Date Favourite", flag="up", times_made=2, last_made="not-a-date")
    old = _row("r-old", "Old Favourite", rating=5, times_made=2, last_made=_days_ago(100))
    groups = suggest([old, bad], TODAY, seed=0)
    assert _fav_ids(groups) == ["r-bad", "r-old"]


def test_bad_last_made_never_made_row_still_appears():
    row = _row("r-bad-never", "Bad Date Never", times_made=0, last_made="not real")
    groups = suggest([row], TODAY, seed=0, per_group=3)
    assert "r-bad-never" in _ids(_by_heading(groups).get("Never made", []))


@pytest.mark.parametrize(
    "title,version,expected",
    [
        ("Chili", "Venison", "Chili (Venison)"),
        ("Chili", "", "Chili"),
        ("Plain Soup", "   ", "Plain Soup"),
        ("Curry", "Green", "Curry (Green)"),
    ],
)
def test_version_appended_to_title(title, version, expected):
    row = _row("r-version", title, times_made=0, last_made="", version=version)
    groups = suggest([row], TODAY, seed=0)
    suggestions = _by_heading(groups)["Never made"]
    assert suggestions[0].title == expected


def test_empty_groups_are_omitted():
    row = _row("r-never", "Only Never", times_made=0)
    groups = suggest([row], TODAY, seed=0, per_group=3)
    headings = [heading for heading, _s in groups]
    assert headings == ["Never made"]


# --- route helpers ---------------------------------------------------------


def _templates_dir() -> Path:
    candidates: list[Path] = []
    try:
        import recipeinator.web as web_pkg

        candidates.append(Path(web_pkg.__file__).parent / "templates")
    except Exception:
        pass
    root = Path(__file__).resolve().parent.parent
    candidates.extend(
        [
            root / "src" / "recipeinator" / "web" / "templates",
            root / "src" / "recipeinator" / "templates",
            Path("src/recipeinator/web/templates"),
        ]
    )
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0] if candidates else root / "src" / "recipeinator" / "web" / "templates"


def _make_templates():
    from fastapi.templating import Jinja2Templates

    return Jinja2Templates(directory=str(_templates_dir()))


def _register_suggest(app, templates, db_path) -> None:
    last_error: Exception | None = None
    for module_name in (
        "recipeinator.web.suggest_routes",
        "recipeinator.suggest_routes",
        "web.suggest_routes",
    ):
        try:
            module = importlib.import_module(module_name)
            register = getattr(module, "register_suggest_routes", None)
            if register is not None:
                register(app, templates, db_path=db_path)
                return
        except Exception as exc:  # pragma: no cover - import path probing
            last_error = exc
    raise RuntimeError(f"could not register suggest routes: {last_error!r}")


def _try_create_app(db_path):
    for module_name in (
        "recipeinator.web",
        "recipeinator.app",
        "recipeinator.main",
        "recipeinator.web.app",
        "recipeinator",
    ):
        try:
            module = importlib.import_module(module_name)
        except Exception:
            continue
        factory = None
        for attr in ("create_app", "make_app", "build_app"):
            candidate = getattr(module, attr, None)
            if callable(candidate):
                factory = candidate
                break
        if factory is None:
            continue
        attempts = []
        try:
            params = list(inspect.signature(factory).parameters.values())
        except Exception:
            params = []
        param_names = [
            p.name
            for p in params
            if p.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
        ]
        if param_names:
            kwargs = {}
            templates_obj = None
            for name in param_names:
                if name in {"db_path", "database_path", "db", "database", "sqlite_path"}:
                    kwargs[name] = db_path
                elif name == "templates":
                    try:
                        if templates_obj is None:
                            templates_obj = _make_templates()
                        kwargs[name] = templates_obj
                    except Exception:
                        pass
            if kwargs:
                attempts.append(lambda fn=factory, kw=dict(kwargs): fn(**kw))
        attempts.append(lambda fn=factory, p=db_path: fn(p))
        attempts.append(lambda fn=factory, p=str(db_path): fn(p))
        attempts.append(lambda fn=factory: fn())
        for attempt in attempts:
            try:
                app = attempt()
            except Exception:
                continue
            if app is None:
                continue
            if isinstance(app, TestClient):
                return app
            if isinstance(app, tuple) and app:
                return app[0]
            if hasattr(app, "routes") or hasattr(app, "get"):
                return app
    return None


def _make_client(tmp_path):
    db_path = tmp_path / "recipes-test.db"
    app = _try_create_app(db_path)
    if app is None or isinstance(app, TestClient):
        if isinstance(app, TestClient):
            return app, db_path
        from fastapi import FastAPI

        app = FastAPI()
        _register_suggest(app, _make_templates(), db_path)
    client = TestClient(app)
    try:
        client.__enter__()
    except Exception:
        pass
    return client, db_path


def _title_of(row) -> str:
    if isinstance(row, dict):
        return str(row.get("title") or row.get("name") or "")
    return str(getattr(row, "title", "") or getattr(row, "name", "") or "")


def _kwargs_for(method, spec):
    try:
        sig = inspect.signature(method)
    except Exception:
        return {}
    kwargs = {}
    has_var_kw = False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            has_var_kw = True
            continue
        if param.kind == inspect.Parameter.VAR_POSITIONAL:
            continue
        if param.name in spec:
            kwargs[param.name] = spec[param.name]
        elif param.name == "name":
            kwargs[param.name] = spec.get("title", "")
        elif param.name in {"id", "slug", "recipe_slug"}:
            kwargs[param.name] = spec.get("recipe_id", "")
        elif param.default is not inspect.Parameter.empty:
            continue
        elif param.name in {"rating", "times_made"}:
            kwargs[param.name] = spec.get(param.name, 0)
        elif param.name in {"flag", "last_made", "version", "title"}:
            kwargs[param.name] = spec.get(param.name, "")
        else:
            ann = str(param.annotation).lower()
            if "bool" in ann:
                kwargs[param.name] = False
            elif "int" in ann:
                kwargs[param.name] = 0
            elif "list" in ann or "tuple" in ann or "sequence" in ann:
                kwargs[param.name] = []
            else:
                kwargs[param.name] = ""
    if has_var_kw:
        for key, value in spec.items():
            kwargs.setdefault(key, value)
    return kwargs


def _seed_via_store(store, specs) -> bool:
    for name in (
        "add_recipe",
        "create_recipe",
        "insert_recipe",
        "save_recipe",
        "upsert_recipe",
        "create",
        "add",
        "insert",
        "save",
    ):
        method = getattr(store, name, None)
        if not callable(method):
            continue
        attempts = [
            lambda spec, m=method: m(**_kwargs_for(m, spec)),
            lambda spec, m=method: m(_row(**spec)),
            lambda spec, m=method: m(dict(spec)),
        ]
        for attempt in attempts:
            try:
                attempt(specs[0])
            except Exception:
                continue
            try:
                for spec in specs[1:]:
                    attempt(spec)
            except Exception:
                break
            try:
                rows = store.list_recipes()
            except Exception:
                return True
            titles = {_title_of(row) for row in rows}
            if titles & {spec["title"] for spec in specs}:
                return True
            if rows:
                return True
            continue
    return False


def _seed_via_sqlite(db_path, specs) -> None:
    db_path = Path(db_path)
    if not db_path.exists() or db_path.stat().st_size == 0:
        try:
            with open_store(db_path):
                pass
        except Exception:
            pass
    con = sqlite3.connect(str(db_path))
    try:
        tables = [
            row[0]
            for row in con.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        if not tables:
            return
        table = next((t for t in ("recipes", "recipe") if t in tables), None) or next(
            (t for t in tables if "recipe" in t.lower()), tables[0]
        )
        cols = con.execute(f"PRAGMA table_info({table})").fetchall()
        for spec in specs:
            row: dict = {}
            for info in cols:
                col = info[1]
                ctype = (info[2] or "").upper()
                notnull = info[3]
                default = info[4]
                if col in spec:
                    row[col] = spec[col]
                elif col == "id":
                    if "INT" not in ctype:
                        row[col] = spec["recipe_id"]
                elif col == "name":
                    row[col] = spec["title"]
                elif col == "slug":
                    row[col] = spec["recipe_id"]
                elif notnull and default is None:
                    row[col] = 0 if ("INT" in ctype or "REAL" in ctype or "NUM" in ctype) else ""
            if not row:
                continue
            names = list(row)
            placeholders = ",".join("?" for _ in names)
            con.execute(
                f"INSERT INTO {table} ({','.join(names)}) VALUES ({placeholders})",
                [row[name] for name in names],
            )
        con.commit()
    finally:
        con.close()


def _seed_recipes(db_path, specs) -> None:
    try:
        with open_store(db_path) as store:
            if _seed_via_store(store, specs):
                return
    except Exception:
        pass
    _seed_via_sqlite(db_path, specs)


def _recipe_links(text: str):
    return re.findall(r'href="/recipes/([^"]+)"', text)


# --- route tests -----------------------------------------------------------


def test_suggest_route_200_groups_rendered(tmp_path):
    client, db_path = _make_client(tmp_path)
    _seed_recipes(
        db_path,
        [
            dict(recipe_id="fav-route", title="Route Favorite Soup", flag="up", rating=0, times_made=2, last_made=_days_before_now(90), version=""),
            dict(recipe_id="never-route", title="Route Never Salad", flag="", rating=0, times_made=0, last_made="", version=""),
            dict(recipe_id="pick-route", title="Route Pick Pasta", flag="", rating=0, times_made=1, last_made=_days_before_now(1), version=""),
        ],
    )
    response = client.get("/suggest?seed=7")
    assert response.status_code == 200
    assert "Favorites you have not made lately" in response.text
    assert "Never made" in response.text
    assert "Pick for tonight" in response.text
    assert "Route Favorite Soup" in response.text
    assert "Route Never Salad" in response.text
    assert "Route Pick Pasta" in response.text
    assert "Not made in 90 days" in response.text
    assert "Not made yet" in response.text
    assert "Chosen at random" in response.text
    assert "/suggest?seed=" in response.text


def test_suggest_route_short_down_flag_excluded(tmp_path):
    client, db_path = _make_client(tmp_path)
    _seed_recipes(
        db_path,
        [
            dict(recipe_id="down-route", title="Route Down Stew", flag="down", rating=5, times_made=0, last_made=_days_before_now(90), version=""),
            dict(recipe_id="up-route", title="Route Up Stew", flag="up", rating=0, times_made=2, last_made=_days_before_now(90), version=""),
        ],
    )
    response = client.get("/suggest?seed=1")
    assert response.status_code == 200
    assert "Route Down Stew" not in response.text
    assert "Route Up Stew" in response.text


def test_suggest_route_seed_honored(tmp_path):
    client, db_path = _make_client(tmp_path)
    _seed_recipes(
        db_path,
        [
            dict(recipe_id=f"seeded-{i}", title=f"Seeded Never {i}", flag="", rating=0, times_made=0, last_made="", version="")
            for i in range(8)
        ],
    )
    first = client.get("/suggest?seed=42")
    second = client.get("/suggest?seed=42")
    assert first.status_code == 200
    assert second.status_code == 200
    assert _recipe_links(first.text) == _recipe_links(second.text)
    assert len(_recipe_links(first.text)) >= 4


def test_suggest_route_bad_seed_ignored(tmp_path):
    client, db_path = _make_client(tmp_path)
    _seed_recipes(
        db_path,
        [
            dict(recipe_id="never-bad-seed", title="Bad Seed Never", flag="", rating=0, times_made=0, last_made="", version=""),
        ],
    )
    response = client.get("/suggest?seed=not-a-number")
    assert response.status_code == 200
    assert "Bad Seed Never" in response.text
    assert "Never made" in response.text


def test_suggest_route_empty_state(tmp_path):
    client, _db_path = _make_client(tmp_path)
    response = client.get("/suggest")
    assert response.status_code == 200
    assert "Nothing to suggest yet. Add some recipes first." in response.text


def test_suggest_route_nav_link(tmp_path):
    client, _db_path = _make_client(tmp_path)
    response = client.get("/suggest")
    assert response.status_code == 200
    assert re.search(r"""href=["']/suggest["']""", response.text)
    assert re.search(r">\s*Suggest\s*<", response.text)
