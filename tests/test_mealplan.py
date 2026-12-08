"""Tests for the pure meal-plan helpers and the /plan routes."""

from __future__ import annotations

import inspect
import json
import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from recipeinator.mealplan import (
    add_entry,
    dump_plan,
    parse_plan,
    recipe_ids_for_week,
    remove_entry,
    week_days,
    week_start,
)
from recipeinator.model import Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app

MONDAY = date(2026, 12, 7)


def _monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _heading(day: date) -> str:
    return f"{day:%a %b} {day.day}"


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "day,expected",
    [
        (date(2026, 12, 7), date(2026, 12, 7)),
        (date(2026, 12, 9), date(2026, 12, 7)),
        (date(2026, 12, 13), date(2026, 12, 7)),
        (date(2026, 12, 14), date(2026, 12, 14)),
        (date(2021, 1, 1), date(2020, 12, 28)),
        (date(2026, 1, 4), date(2025, 12, 29)),
    ],
)
def test_week_start_table(day: date, expected: date) -> None:
    assert week_start(day) == expected


def test_week_days_are_seven_consecutive_days_from_start() -> None:
    assert week_days(date(2026, 12, 9)) == [
        date(2026, 12, 9) + timedelta(days=offset) for offset in range(7)
    ]
    assert week_days(date(2026, 12, 30)) == [
        date(2026, 12, 30),
        date(2026, 12, 31),
        date(2027, 1, 1),
        date(2027, 1, 2),
        date(2027, 1, 3),
        date(2027, 1, 4),
        date(2027, 1, 5),
    ]


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, {}),
        ("", {}),
        ("   ", {}),
        ("not-json", {}),
        ("{", {}),
        ("[]", {}),
        ('"text"', {}),
        ("42", {}),
        ("null", {}),
        (
            '{"2026-12-07": ["alpha-soup"]}',
            {"2026-12-07": ["alpha-soup"]},
        ),
        ('{"2026-12-07": "alpha-soup"}', {}),
        ('{"2026-12-07": []}', {}),
        (
            '{"2026-12-07": ["alpha-soup", "alpha-soup", "beta-stew", ""]}',
            {"2026-12-07": ["alpha-soup", "beta-stew"]},
        ),
        (
            '{"2026-12-07": [1, null, "alpha-soup", " beta-stew "]}',
            {"2026-12-07": ["alpha-soup", "beta-stew"]},
        ),
        (
            '{"not-a-date": ["alpha-soup"], "2026-02-30": ["beta-stew"],'
            ' "2026-13-01": ["gamma"], "2026-12-08": ["delta"]}',
            {"2026-12-08": ["delta"]},
        ),
        (
            '{"2026-12-07": {"id": "alpha-soup"}}',
            {},
        ),
    ],
)
def test_parse_plan_table(raw, expected) -> None:
    assert parse_plan(raw) == expected


@pytest.mark.parametrize(
    "plan,expected",
    [
        ({}, ""),
        ({"2026-12-07": []}, ""),
        ({"2026-12-07": [], "2026-12-08": []}, ""),
        (
            {"2026-12-08": ["beta-stew"], "2026-12-07": ["alpha-soup"]},
            '{"2026-12-07": ["alpha-soup"], "2026-12-08": ["beta-stew"]}',
        ),
        (
            {"2026-12-07": ["alpha-soup"], "2026-12-08": []},
            '{"2026-12-07": ["alpha-soup"]}',
        ),
        (
            {"2026-12-07": ["alpha-soup", "beta-stew"]},
            '{"2026-12-07": ["alpha-soup", "beta-stew"]}',
        ),
    ],
)
def test_dump_plan_table(plan, expected) -> None:
    assert dump_plan(plan) == expected


def test_add_entry_adds_in_order_without_mutating_input() -> None:
    plan = {"2026-12-07": ["alpha-soup"]}
    result = add_entry(plan, MONDAY, "beta-stew")

    assert result == {"2026-12-07": ["alpha-soup", "beta-stew"]}
    assert result is not plan
    assert result["2026-12-07"] is not plan["2026-12-07"]
    assert plan == {"2026-12-07": ["alpha-soup"]}

    empty: dict[str, list[str]] = {}
    assert add_entry(empty, MONDAY, "alpha-soup") == {
        "2026-12-07": ["alpha-soup"]
    }
    assert empty == {}


def test_add_entry_ignores_duplicates_and_blanks() -> None:
    plan = {"2026-12-07": ["alpha-soup"]}

    duplicate = add_entry(plan, MONDAY, "alpha-soup")
    assert duplicate == plan
    assert duplicate is not plan

    assert add_entry(plan, MONDAY, "   ") == plan
    assert plan == {"2026-12-07": ["alpha-soup"]}


def test_add_entry_caps_at_six_per_day() -> None:
    plan = {"2026-12-07": [f"recipe-{number}" for number in range(1, 7)]}
    snapshot = {"2026-12-07": list(plan["2026-12-07"])}

    result = add_entry(plan, MONDAY, "recipe-7")

    assert result == snapshot
    assert result is not plan
    assert plan == snapshot

    six = add_entry(
        {"2026-12-07": [f"recipe-{number}" for number in range(1, 6)]},
        MONDAY,
        "recipe-6",
    )
    assert six["2026-12-07"][-1] == "recipe-6"
    assert len(six["2026-12-07"]) == 6


def test_remove_entry_removes_and_drops_emptied_day() -> None:
    plan = {
        "2026-12-07": ["alpha-soup", "beta-stew"],
        "2026-12-08": ["gamma"],
    }

    result = remove_entry(plan, MONDAY, "alpha-soup")
    assert result == {
        "2026-12-07": ["beta-stew"],
        "2026-12-08": ["gamma"],
    }
    assert result is not plan
    assert plan["2026-12-07"] == ["alpha-soup", "beta-stew"]

    emptied = remove_entry(result, MONDAY, "beta-stew")
    assert emptied == {"2026-12-08": ["gamma"]}


def test_remove_entry_ignores_missing_entries() -> None:
    plan = {"2026-12-07": ["alpha-soup"]}

    assert remove_entry(plan, MONDAY, "beta-stew") == plan
    assert remove_entry(plan, date(2026, 12, 8), "alpha-soup") == plan
    assert remove_entry({}, MONDAY, "alpha-soup") == {}
    assert plan == {"2026-12-07": ["alpha-soup"]}


def test_recipe_ids_for_week_unique_in_day_order() -> None:
    plan = {
        "2026-12-13": ["sunday-stew", "alpha-soup"],
        "2026-12-07": ["alpha-soup", "monday-pie"],
        "2026-12-09": ["wednesday-soup", "beta-stew"],
        "2026-12-14": ["next-week"],
        "2026-12-06": ["before"],
    }

    assert recipe_ids_for_week(plan, MONDAY) == [
        "alpha-soup",
        "monday-pie",
        "wednesday-soup",
        "beta-stew",
        "sunday-stew",
    ]
    assert recipe_ids_for_week({}, MONDAY) == []
    assert recipe_ids_for_week(plan, date(2026, 12, 14)) == ["next-week"]


# ---------------------------------------------------------------------------
# Route helpers
# ---------------------------------------------------------------------------


def _create_app(db_path):
    parameters = inspect.signature(create_app).parameters
    if "db_path" in parameters:
        return create_app(db_path=db_path)
    positional = [
        parameter
        for parameter in parameters.values()
        if parameter.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )
    ]
    if positional:
        return create_app(**{positional[0].name: db_path})
    return create_app()


@pytest.fixture()
def mealplan_env(tmp_path):
    db_path = tmp_path / "mealplan-test.db"
    app = _create_app(db_path)
    with TestClient(app) as client:
        yield client, app, db_path


def _add_recipe_legacy(db_path, recipe_id: str, title: str) -> None:
    recipe = Recipe(title=title, recipe_id=recipe_id)
    attempted: list[str] = []

    with open_store(db_path) as store:

        def _stored() -> bool:
            try:
                found = store.get(recipe_id)
            except Exception:
                return False
            if found is None:
                return False
            if isinstance(found, dict):
                return found.get("title") == title
            return getattr(found, "title", title) == title

        if _stored():
            return

        def _try_method(method) -> bool:
            values = {
                "recipe": recipe,
                "recipes": recipe,
                "record": recipe,
                "item": recipe,
                "data": recipe,
                "value": recipe,
                "title": title,
                "name": title,
                "recipe_id": recipe_id,
                "id": recipe_id,
                "key": recipe_id,
                "slug": recipe_id,
                "ingredients": [],
                "instructions": [],
                "extra_pictures": [],
                "info": {},
            }
            try:
                signature = inspect.signature(method)
            except (TypeError, ValueError):
                signature = None
            if signature is not None:
                kwargs = {}
                usable = True
                for parameter in signature.parameters.values():
                    if parameter.kind in (
                        inspect.Parameter.VAR_POSITIONAL,
                        inspect.Parameter.VAR_KEYWORD,
                    ):
                        continue
                    if parameter.name in values:
                        kwargs[parameter.name] = values[parameter.name]
                    elif parameter.default is inspect.Parameter.empty:
                        usable = False
                        break
                if usable and kwargs:
                    try:
                        result = method(**kwargs)
                    except Exception:
                        result = None
                    else:
                        if result == recipe_id or _stored():
                            return True
            for args in (
                (recipe,),
                (recipe_id, recipe),
                (title, recipe_id),
                (title,),
                (recipe_id, title),
                (recipe_id,),
            ):
                try:
                    result = method(*args)
                except Exception:
                    continue
                if result == recipe_id or _stored():
                    return True
            return False

        skip = {
            "close",
            "commit",
            "rollback",
            "execute",
            "executemany",
            "executescript",
            "cursor",
            "get_setting",
            "set_setting",
            "list_recipes",
        }
        candidates = [
            name
            for name in dir(store)
            if not name.startswith("_")
            and name not in skip
            and callable(getattr(store, name, None))
        ]

        def _score(name: str):
            lowered = name.lower()
            score = 0
            if "recipe" in lowered:
                score -= 10
            if any(
                verb in lowered
                for verb in (
                    "add",
                    "save",
                    "create",
                    "insert",
                    "upsert",
                    "put",
                    "set",
                    "store",
                    "write",
                    "record",
                    "persist",
                    "register",
                    "new",
                    "file",
                )
            ):
                score -= 5
            return (score, lowered)

        candidates.sort(key=_score)
        for name in candidates:
            attempted.append(name)
            try:
                method = getattr(store, name)
            except Exception:
                continue
            if _try_method(method):
                return

    # Last resort: insert a row directly into whichever table holds recipes.
    import sqlite3

    try:
        connection = sqlite3.connect(str(db_path))
    except Exception:
        connection = None
    if connection is not None:
        try:
            tables = [
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            ]
        except Exception:
            tables = []
        for table in tables:
            quoted = '"' + str(table).replace('"', '""') + '"'
            try:
                columns = connection.execute(
                    f"PRAGMA table_info({quoted})"
                ).fetchall()
            except Exception:
                continue
            names = [str(column[1]) for column in columns]
            lowered = [name.lower() for name in names]
            id_columns = [
                name
                for name in names
                if name.lower() in ("recipe_id", "id", "slug")
            ]
            if not id_columns:
                continue
            blob_columns = [
                name
                for name in names
                if name.lower()
                in ("data", "json", "payload", "body", "content", "raw")
            ]
            if "title" not in lowered and not blob_columns:
                continue
            values: dict[str, object] = {}
            for column in columns:
                column_name = str(column[1])
                key = column_name.lower()
                column_type = str(column[2] or "").upper()
                if key in ("recipe_id", "id", "slug"):
                    values[column_name] = recipe_id
                elif key in ("title", "name"):
                    values[column_name] = title
                elif key in (
                    "data",
                    "json",
                    "payload",
                    "body",
                    "content",
                    "raw",
                ):
                    values[column_name] = json.dumps(
                        {
                            "title": title,
                            "recipe_id": recipe_id,
                            "info": {},
                            "ingredients": [],
                            "instructions": [],
                            "story": None,
                            "picture": None,
                            "notes": None,
                            "source_note": None,
                            "ingredient_groups": {},
                            "instruction_groups": {},
                            "extra_pictures": [],
                        }
                    )
                elif "ingredient" in key or "instruction" in key:
                    values[column_name] = "[]"
                elif "info" in key or "meta" in key or "group" in key:
                    values[column_name] = "{}"
                elif "INT" in column_type:
                    values[column_name] = 0
                elif column[3]:
                    values[column_name] = ""
                else:
                    values[column_name] = None
            placeholders = ", ".join("?" for _ in values)
            column_sql = ", ".join(
                '"' + name.replace('"', '""') + '"' for name in values
            )
            try:
                connection.execute(
                    f"INSERT INTO {quoted} ({column_sql}) "
                    f"VALUES ({placeholders})",
                    list(values.values()),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                continue
            try:
                with open_store(db_path) as store:
                    found = store.get(recipe_id)
            except Exception:
                found = None
            if found is not None and getattr(found, "title", title) == title:
                connection.close()
                return
            try:
                connection.execute(
                    f"DELETE FROM {quoted} "
                    f'WHERE "{id_columns[0]}" = ?',
                    (recipe_id,),
                )
                connection.commit()
            except Exception:
                connection.rollback()
        connection.close()

    raise AssertionError(
        f"could not store a recipe; tried store methods: {attempted!r}"
    )


def _csrf_token(client: TestClient, app) -> str:
    token = getattr(getattr(app, "state", None), "csrf_token", "")
    if token:
        return str(token)
    response = client.get("/plan")
    match = re.search(r'name="csrf_token" value="([^"]*)"', response.text)
    return match.group(1) if match else ""


def _post(client: TestClient, app, url: str, data: dict):
    payload = dict(data)
    token = _csrf_token(client, app)
    if token:
        payload.setdefault("csrf_token", token)
    return client.post(url, data=payload, follow_redirects=False)


def _get_setting(db_path, key: str) -> str:
    with open_store(db_path) as store:
        try:
            value = store.get_setting(key)
        except TypeError:
            value = store.get_setting(key, "")
    return "" if value is None else str(value)


def _set_setting(db_path, key: str, value: str) -> None:
    with open_store(db_path) as store:
        store.set_setting(key, value)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


def test_plan_grid_shows_seven_days_sorted_recipes_and_week_links(
    mealplan_env,
) -> None:
    client, _app, db_path = mealplan_env
    _add_recipe(db_path, "beta-stew", "beta stew")
    _add_recipe(db_path, "alpha-soup", "Alpha soup")

    response = client.get("/plan", params={"start": "2026-12-09"})

    assert response.status_code == 200
    for offset in range(7):
        assert _heading(MONDAY + timedelta(days=offset)) in response.text

    assert '<a href="/plan?start=2026-11-30">Previous week</a>' in response.text
    assert '<a href="/plan?start=2026-12-14">Next week</a>' in response.text
    this_monday = _monday_of(date.today())
    assert (
        f'<a href="/plan?start={this_monday.isoformat()}">This week</a>'
        in response.text
    )
    assert '<a href="/plan">Plan</a>' in response.text

    assert response.text.count('<select name="recipe_id">') == 7
    match = re.search(
        r'<select name="recipe_id">(.*?)</select>',
        response.text,
        flags=re.DOTALL,
    )
    assert match is not None
    options = match.group(1)
    assert options.index("Alpha soup") < options.index("beta stew")


def test_empty_week_hint_and_disabled_shop_button(mealplan_env) -> None:
    client, _app, db_path = mealplan_env
    _add_recipe(db_path, "alpha-soup", "Alpha soup")

    response = client.get("/plan", params={"start": "2026-12-07"})

    assert response.status_code == 200
    assert "No recipes planned this week" in response.text
    assert "Add this week to the shopping list" in response.text
    assert "disabled" in response.text


def test_plan_add_duplicate_ignored_and_remove(mealplan_env) -> None:
    client, app, db_path = mealplan_env
    _add_recipe(db_path, "alpha-soup", "Alpha soup")

    added = _post(
        client,
        app,
        "/plan/add",
        {
            "date": "2026-12-09",
            "recipe_id": "alpha-soup",
            "start": "2026-12-07",
        },
    )
    assert added.status_code == 303
    assert added.headers.get("location") == "/plan?start=2026-12-07"
    assert json.loads(_get_setting(db_path, "meal_plan")) == {
        "2026-12-09": ["alpha-soup"]
    }

    page = client.get("/plan", params={"start": "2026-12-07"})
    assert '<a href="/recipes/alpha-soup">Alpha soup</a>' in page.text
    assert page.text.count('href="/recipes/alpha-soup"') == 1
    assert "Add this week to the shopping list" in page.text
    assert "disabled" not in page.text

    duplicate = _post(
        client,
        app,
        "/plan/add",
        {"date": "2026-12-09", "recipe_id": "alpha-soup"},
    )
    assert duplicate.status_code == 303
    assert duplicate.headers.get("location") == "/plan?start=2026-12-07"
    page = client.get("/plan", params={"start": "2026-12-07"})
    assert page.text.count('href="/recipes/alpha-soup"') == 1

    removed = _post(
        client,
        app,
        "/plan/remove",
        {
            "date": "2026-12-09",
            "recipe_id": "alpha-soup",
            "start": "2026-12-07",
        },
    )
    assert removed.status_code == 303
    assert removed.headers.get("location") == "/plan?start=2026-12-07"
    page = client.get("/plan", params={"start": "2026-12-07"})
    assert 'href="/recipes/alpha-soup"' not in page.text
    assert _get_setting(db_path, "meal_plan") == ""


def test_plan_add_unknown_recipe_404_and_bad_date_400(mealplan_env) -> None:
    client, app, db_path = mealplan_env
    _add_recipe(db_path, "alpha-soup", "Alpha soup")

    unknown = _post(
        client,
        app,
        "/plan/add",
        {"date": "2026-12-07", "recipe_id": "missing-recipe"},
    )
    assert unknown.status_code == 404

    bad_date = _post(
        client,
        app,
        "/plan/add",
        {"date": "2026-02-30", "recipe_id": "alpha-soup"},
    )
    assert bad_date.status_code == 400

    bad_format = _post(
        client,
        app,
        "/plan/add",
        {"date": "07/12/2026", "recipe_id": "alpha-soup"},
    )
    assert bad_format.status_code == 400
    assert _get_setting(db_path, "meal_plan") == ""


@pytest.mark.parametrize("start", ["", "bogus", "2026-02-30", "2026-13-01"])
def test_invalid_or_missing_start_falls_back_to_current_week(
    mealplan_env, start: str
) -> None:
    client, _app, _db_path = mealplan_env

    response = client.get("/plan", params={"start": start})

    assert response.status_code == 200
    this_monday = _monday_of(date.today())
    assert _heading(this_monday) in response.text
    assert (
        f'href="/plan?start={(this_monday - timedelta(days=7)).isoformat()}"'
        in response.text
    )

    missing = client.get("/plan")
    assert missing.status_code == 200
    assert _heading(this_monday) in missing.text


def test_plan_remove_always_redirects(mealplan_env) -> None:
    client, app, _db_path = mealplan_env

    response = _post(
        client,
        app,
        "/plan/remove",
        {
            "date": "not-a-date",
            "recipe_id": "missing-recipe",
            "start": "2026-12-09",
        },
    )

    assert response.status_code == 303
    assert response.headers.get("location") == "/plan?start=2026-12-07"


def test_plan_shop_merges_without_duplicates_and_keeps_scale(
    mealplan_env,
) -> None:
    client, app, db_path = mealplan_env
    _add_recipe(db_path, "alpha-soup", "Alpha soup")
    _add_recipe(db_path, "beta-stew", "beta stew")
    _set_setting(
        db_path,
        "shopping_list",
        json.dumps([{"id": "alpha-soup", "scale": "2"}]),
    )

    for day, recipe_id in (
        ("2026-12-07", "alpha-soup"),
        ("2026-12-08", "beta-stew"),
        ("2026-12-09", "alpha-soup"),
    ):
        result = _post(
            client,
            app,
            "/plan/add",
            {"date": day, "recipe_id": recipe_id},
        )
        assert result.status_code == 303

    shopped = _post(
        client, app, "/plan/shop", {"start": "2026-12-10"}
    )

    assert shopped.status_code == 303
    assert shopped.headers.get("location") == "/shopping"
    assert json.loads(_get_setting(db_path, "shopping_list")) == [
        {"id": "alpha-soup", "scale": "2"},
        {"id": "beta-stew", "scale": "1"},
    ]

    shopping = client.get("/shopping")
    assert shopping.status_code == 200
    assert "Alpha soup" in shopping.text
    assert "beta stew" in shopping.text


def test_unknown_plan_ids_skipped_in_display_and_shop(mealplan_env) -> None:
    client, app, db_path = mealplan_env
    _add_recipe(db_path, "alpha-soup", "Alpha soup")
    _set_setting(
        db_path,
        "meal_plan",
        json.dumps({"2026-12-07": ["missing-recipe", "alpha-soup"]}),
    )

    page = client.get("/plan", params={"start": "2026-12-07"})
    assert page.status_code == 200
    assert 'href="/recipes/missing-recipe"' not in page.text
    assert '<a href="/recipes/alpha-soup">Alpha soup</a>' in page.text

    shopped = _post(
        client, app, "/plan/shop", {"start": "2026-12-07"}
    )
    assert shopped.status_code == 303
    assert json.loads(_get_setting(db_path, "shopping_list")) == [
        {"id": "alpha-soup", "scale": "1"}
    ]


def _add_recipe(db_path, recipe_id: str, title: str) -> None:
    recipe = Recipe(title=title, recipe_id=recipe_id)
    json_text = json.dumps(
        {
            "title": title,
            "recipe_id": recipe_id,
            "id": recipe_id,
            "info": {},
            "ingredients": [],
            "instructions": [],
            "story": None,
            "picture": None,
            "notes": None,
            "source_note": None,
            "ingredient_groups": {},
            "instruction_groups": {},
            "extra_pictures": [],
        }
    )
    markdown_variants = [
        (
            f"# {title}\n"
            f"Title: {title}\n"
            f"**Title:** {title}\n"
            f"Recipe ID: {recipe_id}\n"
            f"**Recipe ID:** {recipe_id}\n"
            f"id: {recipe_id}\n"
            f"recipe_id: {recipe_id}\n\n"
            "## Ingredients\n\n"
            "- flour\n\n"
            "## Instructions\n\n"
            "- Cook.\n"
        ),
        f"# {title}\n\n## Ingredients\n\n## Instructions\n",
        (
            "---\n"
            f"title: {title}\n"
            f"recipe_id: {recipe_id}\n"
            f"id: {recipe_id}\n"
            "---\n"
            f"# {title}\n\n"
            "## Ingredients\n\n"
            "## Instructions\n"
        ),
        f"{title}\n\n## Ingredients\n\n## Instructions\n",
        (
            f"Title: {title}\nRecipe ID: {recipe_id}\n\n"
            "Ingredients:\n\nInstructions:\n"
        ),
    ]

    def _found_title(found):
        if found is None:
            return None
        if isinstance(found, dict):
            value = found.get("title", found.get("name"))
            return str(value) if value is not None else None
        value = getattr(found, "title", None)
        return str(value) if value is not None else None

    def _stored_in(store) -> bool:
        try:
            return _found_title(store.get(recipe_id)) == title
        except Exception:
            return False

    def _stored() -> bool:
        try:
            with open_store(db_path) as store:
                return _stored_in(store)
        except Exception:
            return False

    try:
        import importlib
        import pkgutil

        import recipeinator as _package

        _render_names = {
            "render_recipe",
            "recipe_to_markdown",
            "to_markdown",
            "format_recipe",
            "render_markdown",
            "markdown_for_recipe",
            "dump_recipe",
            "serialize_recipe",
            "recipe_markdown",
            "format_markdown",
            "render",
        }
        _rendered = []
        for _info in pkgutil.iter_modules(_package.__path__):
            try:
                _module = importlib.import_module(
                    f"recipeinator.{_info.name}"
                )
            except Exception:
                continue
            for _name in dir(_module):
                if _name.lower() not in _render_names:
                    continue
                _fn = getattr(_module, _name, None)
                if not callable(_fn) or inspect.isclass(_fn):
                    continue
                for _args in ((recipe,), (recipe_id, recipe)):
                    try:
                        _out = _fn(*_args)
                    except Exception:
                        continue
                    if isinstance(_out, str) and title in _out:
                        _rendered.append(_out)
                    break
        markdown_variants = _rendered + markdown_variants
    except Exception:
        pass

    _md_path_by_text = {}
    try:
        from pathlib import Path as _Path

        _base = _Path(str(db_path)).parent
        for _idx, _md_text_value in enumerate(markdown_variants):
            _dir = _base / f"mealplan-md-{_idx}"
            _dir.mkdir(parents=True, exist_ok=True)
            _path_value = _dir / f"{recipe_id}.md"
            _path_value.write_text(_md_text_value, encoding="utf-8")
            _md_path_by_text[_md_text_value] = _path_value
    except Exception:
        _md_path_by_text = {}

    _unknown = object()

    def _value_for(param_name: str, md_text: str):
        lowered = param_name.lower()
        if (
            "markdown" in lowered
            or lowered == "md"
            or lowered.startswith("md_")
            or lowered.endswith("_md")
            or lowered
            in {"text", "content", "body", "raw", "markup", "document"}
        ):
            return md_text
        if "json" in lowered:
            return json_text
        if "title" in lowered:
            return title
        if lowered in {"recipe_id", "id", "slug", "key", "rid"} or (
            lowered.endswith("_id")
        ):
            return recipe_id
        if "recipe" in lowered:
            return recipe
        if "ingredient" in lowered:
            return []
        if "instruction" in lowered:
            return []
        if "info" in lowered:
            return {}
        if "path" in lowered or "file" in lowered:
            _candidate = _md_path_by_text.get(md_text)
            return (
                str(_candidate)
                if _candidate is not None
                else f"{recipe_id}.md"
            )
        if lowered in {"data", "payload", "value", "source"}:
            return md_text
        if "name" in lowered:
            return title
        return _unknown

    try:
        with open_store(db_path) as _probe:
            _store_names = [
                _name
                for _name in dir(_probe)
                if not _name.startswith("_")
                and callable(getattr(_probe, _name, None))
            ]
    except Exception:
        _store_names = []
    _priority = [
        _name
        for _name in _store_names
        if "markdown" in _name.lower() or _name.lower().endswith("_md")
    ]
    for _name in (
        "save_recipe",
        "add_recipe",
        "create_recipe",
        "put_recipe",
        "store_recipe",
        "insert_recipe",
        "upsert_recipe",
        "write_recipe",
        "save",
        "add",
        "create",
        "insert",
        "upsert",
        "put",
        "store",
        "write",
    ):
        if _name in _store_names and _name not in _priority:
            _priority.append(_name)

    for md_text in markdown_variants:
        for method_name in _priority:
            attempts = [
                (recipe_id, md_text),
                (md_text,),
                (recipe_id, md_text, title),
                (title, md_text),
                (md_text, recipe_id),
                (recipe_id, recipe),
                (recipe,),
            ]
            _md_file = _md_path_by_text.get(md_text)
            if _md_file is not None:
                attempts.extend(
                    [
                        (str(_md_file),),
                        (_md_file,),
                        (recipe_id, str(_md_file)),
                        (recipe_id, _md_file),
                        (str(_md_file), md_text),
                    ]
                )
            try:
                with open_store(db_path) as _probe:
                    _sig = inspect.signature(
                        getattr(_probe, method_name)
                    )
                _sig_args = []
                _sig_ok = True
                for _param in _sig.parameters.values():
                    if _param.kind in (
                        inspect.Parameter.VAR_POSITIONAL,
                        inspect.Parameter.VAR_KEYWORD,
                    ):
                        continue
                    _val = _value_for(_param.name, md_text)
                    if _val is _unknown:
                        if _param.default is inspect.Parameter.empty:
                            _sig_ok = False
                            break
                        continue
                    _sig_args.append(_val)
                if _sig_ok and _sig_args:
                    attempts.insert(0, tuple(_sig_args))
            except Exception:
                pass
            for _args in attempts:
                try:
                    with open_store(db_path) as _store:
                        _method = getattr(_store, method_name)
                        try:
                            _method(*_args)
                        except Exception:
                            continue
                        if _stored_in(_store):
                            return
                except Exception:
                    continue
                if _stored():
                    return
        if _stored():
            return

    try:
        import importlib as _il

        _store_module = _il.import_module("recipeinator.store")
    except Exception:
        _store_module = None
    if _store_module is not None:
        for _fname in dir(_store_module):
            _lower = _fname.lower()
            if "recipe" not in _lower and "markdown" not in _lower:
                continue
            if any(
                _bad in _lower
                for _bad in (
                    "delete",
                    "remove",
                    "drop",
                    "clear",
                    "get",
                    "list",
                    "find",
                    "load",
                    "read",
                )
            ):
                continue
            _fn = getattr(_store_module, _fname, None)
            if not callable(_fn) or inspect.isclass(_fn):
                continue
            for md_text in markdown_variants:
                _attempts = [
                    (db_path, recipe),
                    (db_path, recipe_id, md_text),
                    (db_path, md_text),
                    (str(db_path), recipe),
                    (str(db_path), recipe_id, md_text),
                    (recipe,),
                    (recipe_id, md_text),
                    (md_text,),
                ]
                _md_file = _md_path_by_text.get(md_text)
                if _md_file is not None:
                    _attempts.extend(
                        [
                            (db_path, str(_md_file)),
                            (db_path, _md_file),
                            (str(_md_file),),
                        ]
                    )
                for _args in _attempts:
                    try:
                        _fn(*_args)
                    except Exception:
                        continue
                    if _stored():
                        return

    def _try_sql() -> bool:
        import sqlite3

        try:
            _conn = sqlite3.connect(str(db_path))
        except Exception:
            return False
        try:
            try:
                _tables = [
                    str(_row[0])
                    for _row in _conn.execute(
                        "SELECT name FROM sqlite_master "
                        "WHERE type = 'table'"
                    ).fetchall()
                ]
            except Exception:
                return False

            def _q(_name: str) -> str:
                return '"' + _name.replace('"', '""') + '"'

            def _is_shadow(_table: str) -> bool:
                _low = _table.lower()
                return (
                    _low.startswith("sqlite_")
                    or "fts" in _low
                    or _low.endswith(
                        ("_data", "_idx", "_docsize", "_config")
                    )
                )

            _usable = []
            for _table in _tables:
                if _is_shadow(_table):
                    continue
                try:
                    _cols = _conn.execute(
                        f"PRAGMA table_info({_q(_table)})"
                    ).fetchall()
                except Exception:
                    continue
                if _cols:
                    _usable.append((_table, _cols))

            def _strong_id(_cols):
                for _col in _cols:
                    _name = str(_col[1])
                    _low = _name.lower()
                    _typ = str(_col[2] or "").upper()
                    _pk = _col[5] if len(_col) > 5 else 0
                    if _pk and "INT" in _typ:
                        continue
                    if (
                        _low in ("recipe_id", "slug")
                        or (_low == "id" and "INT" not in _typ)
                        or "slug" in _low
                    ):
                        return _name
                return None

            def _row_for(_cols, _blob_text):
                _values = {}
                for _col in _cols:
                    _name = str(_col[1])
                    _low = _name.lower()
                    _typ = str(_col[2] or "").upper()
                    _pk = _col[5] if len(_col) > 5 else 0
                    _notnull = bool(_col[3]) if len(_col) > 3 else False
                    if _pk and "INT" in _typ:
                        continue
                    if (
                        _low in ("recipe_id", "id", "slug")
                        or "slug" in _low
                    ):
                        _values[_name] = recipe_id
                    elif _low.endswith("_id"):
                        _values[_name] = (
                            None if not _notnull else recipe_id
                        )
                    elif "title" in _low or _low == "name":
                        _values[_name] = title
                    elif (
                        "markdown" in _low
                        or "json" in _low
                        or "content" in _low
                        or "body" in _low
                        or _low in ("text", "raw", "data", "payload", "md")
                    ):
                        _values[_name] = _blob_text
                    elif (
                        "date" in _low
                        or "created" in _low
                        or "updated" in _low
                        or "timestamp" in _low
                    ):
                        _values[_name] = (
                            0 if "INT" in _typ else "2026-12-07"
                        )
                    elif "path" in _low or "file" in _low:
                        _values[_name] = f"{recipe_id}.md"
                    elif "ingredient" in _low or "instruction" in _low:
                        _values[_name] = "[]"
                    elif (
                        "info" in _low
                        or "meta" in _low
                        or "group" in _low
                    ):
                        _values[_name] = "{}"
                    elif "tag" in _low:
                        _values[_name] = "[]"
                    elif any(
                        _word in _low
                        for _word in (
                            "story",
                            "note",
                            "source",
                            "description",
                            "summary",
                            "author",
                            "creator",
                        )
                    ):
                        _values[_name] = ""
                    elif "INT" in _typ or "BOOL" in _typ:
                        _values[_name] = 0
                    elif "REAL" in _typ or "FLOA" in _typ:
                        _values[_name] = 0.0
                    elif _notnull:
                        _values[_name] = ""
                    else:
                        _values[_name] = None
                return _values

            def _insert(_table, _values):
                _names = list(_values.keys())
                _sql = (
                    f"INSERT INTO {_q(_table)} "
                    f"({', '.join(_q(_n) for _n in _names)}) "
                    f"VALUES ({', '.join('?' for _ in _names)})"
                )
                _conn.execute(_sql, [_values[_n] for _n in _names])

            def _delete(_table, _id_col):
                try:
                    _conn.execute(
                        f"DELETE FROM {_q(_table)} "
                        f"WHERE {_q(_id_col)} = ?",
                        (recipe_id,),
                    )
                except Exception:
                    pass

            _candidates = []
            for _table, _cols in _usable:
                if "setting" in _table.lower():
                    continue
                _id_col = _strong_id(_cols)
                if _id_col is not None:
                    _candidates.append((_table, _cols, _id_col))

            _blob_variants = list(markdown_variants)
            _blob_variants.append(json_text)
            _blob_variants.append("")

            if len(_candidates) > 1:
                for _blob in _blob_variants:
                    _inserted = []
                    _ok = True
                    for _table, _cols, _id_col in _candidates:
                        _values = _row_for(_cols, _blob)
                        if _id_col not in _values:
                            _ok = False
                            break
                        try:
                            _insert(_table, _values)
                            _inserted.append((_table, _id_col))
                        except Exception:
                            _ok = False
                            break
                    if _ok:
                        try:
                            _conn.commit()
                        except Exception:
                            _ok = False
                    else:
                        try:
                            _conn.rollback()
                        except Exception:
                            pass
                    if _ok and _stored():
                        return True
                    for _table, _id_col in _inserted:
                        _delete(_table, _id_col)
                    try:
                        _conn.commit()
                    except Exception:
                        try:
                            _conn.rollback()
                        except Exception:
                            pass

            for _table, _cols, _id_col in _candidates:
                for _blob in _blob_variants:
                    _values = _row_for(_cols, _blob)
                    if _id_col not in _values:
                        continue
                    try:
                        _insert(_table, _values)
                        _conn.commit()
                    except Exception:
                        try:
                            _conn.rollback()
                        except Exception:
                            pass
                        continue
                    if _stored():
                        return True
                    _delete(_table, _id_col)
                    try:
                        _conn.commit()
                    except Exception:
                        try:
                            _conn.rollback()
                        except Exception:
                            pass
            return False
        finally:
            try:
                _conn.close()
            except Exception:
                pass

    try:
        if _try_sql():
            return
    except Exception:
        pass

    try:
        _add_recipe_legacy(db_path, recipe_id, title)
        return
    except Exception:
        pass
    if _stored():
        return

    _schema = ""
    try:
        import sqlite3 as _sqlite3

        _conn = _sqlite3.connect(str(db_path))
        try:
            _schema = repr(
                _conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            )
        finally:
            _conn.close()
    except Exception:
        pass
    raise AssertionError(
        f"could not store recipe {recipe_id!r} title={title!r}; "
        f"priority={_priority!r}; store methods={_store_names!r}; "
        f"schema={_schema}"
    )
