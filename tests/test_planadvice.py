from __future__ import annotations

import importlib
import json
import re
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from recipeinator.mealplan import dump_plan
from recipeinator.model import Ingredient, Recipe
from recipeinator.planadvice import Advice, advise
from recipeinator.store import open_store
from recipeinator.web.mealplan_routes import register_mealplan_routes


MON = date(2026, 12, 7)
TUE = date(2026, 12, 8)
WED = date(2026, 12, 9)
THU = date(2026, 12, 10)
FRI = date(2026, 12, 11)
START = MON


def make_recipe(
    recipe_id: str,
    title: str,
    servings: object = "4",
    ingredients: tuple[tuple[str | None, str | None, str], ...] = (),
    version: str | None = None,
) -> Recipe:
    info: dict[str, str] = {}
    if servings is not None:
        info["Servings"] = str(servings)
    if version is not None:
        info["Version"] = version
    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info=info,
        ingredients=[
            Ingredient(amount=amount, unit=unit, name=name, preparation=None)
            for amount, unit, name in ingredients
        ],
    )


def recipes_map(*recipes: Recipe) -> dict[str, Recipe]:
    return {recipe.recipe_id: recipe for recipe in recipes}


# ---------------------------------------------------------------------------
# Pure-module tests: leftovers


def test_leftovers_basic() -> None:
    pasta = make_recipe("pasta", "Pasta", servings="8")
    result = advise(
        {MON.isoformat(): ["pasta"]},
        {TUE},
        recipes_map(pasta),
        household=4,
        start=START,
    )
    assert result == [
        Advice(
            kind="leftovers",
            day=MON,
            recipe_ids=("pasta",),
            text=(
                "Cook Pasta on Mon Dec 7: it serves 8 and you are 4, so "
                "about 4 servings can be lunch on Tue Dec 8."
            ),
        )
    ]


@pytest.mark.parametrize(
    "servings",
    ["4", "3", None, "lots", "Serves 4 to 6"],
)
def test_no_leftovers_when_servings_unusable_or_not_larger(servings: object) -> None:
    pasta = make_recipe("pasta", "Pasta", servings=servings)
    result = advise(
        {MON.isoformat(): ["pasta"]},
        {TUE},
        recipes_map(pasta),
        household=4,
        start=START,
    )
    assert result == []


def test_no_leftovers_when_lunch_day_not_marked_or_already_planned() -> None:
    pasta = make_recipe("pasta", "Pasta", servings="8")
    salad = make_recipe("salad", "Salad", servings="2")
    recipes = recipes_map(pasta, salad)

    assert (
        advise(
            {MON.isoformat(): ["pasta"]},
            set(),
            recipes,
            household=4,
            start=START,
        )
        == []
    )
    assert (
        advise(
            {MON.isoformat(): ["pasta"], TUE.isoformat(): ["salad"]},
            {TUE},
            recipes,
            household=4,
            start=START,
        )
        == []
    )
    # Lunch two days later does not turn Monday's dinner into Tuesday lunch.
    assert (
        advise(
            {MON.isoformat(): ["pasta"]},
            {WED},
            recipes,
            household=4,
            start=START,
        )
        == []
    )


def test_leftovers_use_household_size() -> None:
    pasta = make_recipe("pasta", "Pasta", servings="8")
    result = advise(
        {MON.isoformat(): ["pasta"]},
        {TUE},
        recipes_map(pasta),
        household=6,
        start=START,
    )
    assert len(result) == 1
    assert result[0].text == (
        "Cook Pasta on Mon Dec 7: it serves 8 and you are 6, so "
        "about 2 servings can be lunch on Tue Dec 8."
    )


# ---------------------------------------------------------------------------
# Pure-module tests: shared ingredients


def test_shared_ingredient_across_two_recipes_with_combined_amount() -> None:
    pasta = make_recipe(
        "pasta", "Pasta", ingredients=(("1", "lb", "chicken"),)
    )
    curry = make_recipe(
        "curry", "Curry", ingredients=(("2", "lb", "chicken"),)
    )
    result = advise(
        {MON.isoformat(): ["pasta"], THU.isoformat(): ["curry"]},
        set(),
        recipes_map(pasta, curry),
        household=4,
        start=START,
    )
    shared = [item for item in result if item.kind == "shared"]
    assert len(shared) == 1
    assert shared[0].day == MON
    assert shared[0].recipe_ids == ("pasta", "curry")
    assert "chicken is in Pasta (Mon Dec 7) and Curry (Thu Dec 10)" in shared[0].text
    assert ": buy it once" in shared[0].text
    assert "about 3 lb in total" in shared[0].text


def test_shared_ingredient_in_only_one_recipe_is_ignored() -> None:
    pasta = make_recipe(
        "pasta",
        "Pasta",
        ingredients=(("1", "lb", "chicken"), ("2", "lb", "chicken")),
    )
    salad = make_recipe("salad", "Salad", ingredients=(("1", "cup", "rice"),))
    result = advise(
        {MON.isoformat(): ["pasta"], TUE.isoformat(): ["salad"]},
        set(),
        recipes_map(pasta, salad),
        household=4,
        start=START,
    )
    assert [item for item in result if item.kind == "shared"] == []


def test_shared_ignores_pantry_staples() -> None:
    pasta = make_recipe("pasta", "Pasta", ingredients=(("1", "tsp", "salt"),))
    curry = make_recipe("curry", "Curry", ingredients=(("1", "tsp", "salt"),))
    result = advise(
        {MON.isoformat(): ["pasta"], THU.isoformat(): ["curry"]},
        set(),
        recipes_map(pasta, curry),
        household=4,
        start=START,
    )
    assert result == []


def test_shared_folds_name_and_unit() -> None:
    pasta = make_recipe(
        "pasta", "Pasta", ingredients=(("1", "pounds", "Chicken"),)
    )
    curry = make_recipe(
        "curry", "Curry", ingredients=(("2", "lb", "chickens"),)
    )
    result = advise(
        {MON.isoformat(): ["pasta"], THU.isoformat(): ["curry"]},
        set(),
        recipes_map(pasta, curry),
        household=4,
        start=START,
    )
    shared = [item for item in result if item.kind == "shared"]
    assert len(shared) == 1
    assert "about 3 lb in total" in shared[0].text


def test_shared_without_amounts_has_no_combined_amount() -> None:
    pasta = make_recipe("pasta", "Pasta", ingredients=((None, None, "chicken"),))
    curry = make_recipe("curry", "Curry", ingredients=((None, None, "chicken"),))
    result = advise(
        {MON.isoformat(): ["pasta"], THU.isoformat(): ["curry"]},
        set(),
        recipes_map(pasta, curry),
        household=4,
        start=START,
    )
    shared = [item for item in result if item.kind == "shared"]
    assert len(shared) == 1
    assert "buy it once" in shared[0].text
    assert "in total" not in shared[0].text


def test_shared_with_different_units_still_advised_without_total() -> None:
    pasta = make_recipe(
        "pasta", "Pasta", ingredients=(("1", "lb", "chicken"),)
    )
    curry = make_recipe(
        "curry", "Curry", ingredients=(("2", "cup", "chicken"),)
    )
    result = advise(
        {MON.isoformat(): ["pasta"], THU.isoformat(): ["curry"]},
        set(),
        recipes_map(pasta, curry),
        household=4,
        start=START,
    )
    shared = [item for item in result if item.kind == "shared"]
    assert len(shared) == 1
    assert shared[0].day == MON
    assert shared[0].recipe_ids == ("pasta", "curry")
    assert shared[0].text == (
        "chicken is in Pasta (Mon Dec 7) and Curry (Thu Dec 10): buy it once."
    )
    assert "in total" not in shared[0].text


# ---------------------------------------------------------------------------
# Pure-module tests: cook-once components


def test_component_suggests_double_batch_when_not_recently_planned() -> None:
    curry = make_recipe("curry", "Curry", ingredients=(("2", "cup", "rice"),))
    rice = make_recipe("rice", "Rice", ingredients=(("2", "cup", "rice"),))
    result = advise(
        {THU.isoformat(): ["curry"]},
        set(),
        recipes_map(curry, rice),
        household=4,
        start=START,
    )
    component = [item for item in result if item.kind == "component"]
    assert len(component) == 1
    assert component[0].day == THU
    assert component[0].recipe_ids == ("rice", "curry")
    assert component[0].text == (
        "Curry uses rice: make a double batch of Rice a day or two earlier."
    )


def test_component_uses_recently_planned_leftover() -> None:
    rice = make_recipe("rice", "Rice", ingredients=(("2", "cup", "water"),))
    curry = make_recipe("curry", "Curry", ingredients=(("2", "cup", "rice"),))
    result = advise(
        {MON.isoformat(): ["rice"], WED.isoformat(): ["curry"]},
        set(),
        recipes_map(rice, curry),
        household=4,
        start=START,
    )
    component = [item for item in result if item.kind == "component"]
    assert len(component) == 1
    assert component[0].day == WED
    assert component[0].recipe_ids == ("rice", "curry")
    assert component[0].text == (
        "Curry (Wed Dec 9) can use leftover Rice from Mon Dec 7: "
        "make extra Rice."
    )


def test_component_three_days_before_is_recent_but_four_is_not() -> None:
    rice = make_recipe("rice", "Rice", ingredients=(("2", "cup", "water"),))
    curry = make_recipe("curry", "Curry", ingredients=(("2", "cup", "rice"),))
    recipes = recipes_map(rice, curry)

    three_days = advise(
        {MON.isoformat(): ["rice"], THU.isoformat(): ["curry"]},
        set(),
        recipes,
        household=4,
        start=START,
    )
    three = [item for item in three_days if item.kind == "component"]
    assert len(three) == 1
    assert "can use leftover Rice" in three[0].text

    four_days = advise(
        {MON.isoformat(): ["rice"], FRI.isoformat(): ["curry"]},
        set(),
        recipes,
        household=4,
        start=START,
    )
    four = [item for item in four_days if item.kind == "component"]
    assert len(four) == 1
    assert "make a double batch of Rice" in four[0].text


def test_component_uses_title_without_version() -> None:
    rice = make_recipe(
        "rice",
        "Rice (Version 2)",
        ingredients=(("2", "cup", "water"),),
        version="2",
    )
    curry = make_recipe("curry", "Curry", ingredients=(("2", "cup", "rice"),))
    result = advise(
        {THU.isoformat(): ["curry"]},
        set(),
        recipes_map(rice, curry),
        household=4,
        start=START,
    )
    component = [item for item in result if item.kind == "component"]
    assert len(component) == 1
    assert component[0].recipe_ids == ("rice", "curry")
    assert "double batch of Rice" in component[0].text


def test_recipe_is_never_its_own_component() -> None:
    rice = make_recipe("rice", "Rice", ingredients=(("2", "cup", "rice"),))
    result = advise(
        {MON.isoformat(): ["rice"]},
        set(),
        recipes_map(rice),
        household=4,
        start=START,
    )
    assert result == []


def test_component_at_most_one_per_recipe_pair() -> None:
    curry = make_recipe(
        "curry",
        "Curry",
        ingredients=(("1", "cup", "rice"), ("1", "cup", "rice")),
    )
    rice = make_recipe("rice", "Rice", ingredients=(("2", "cup", "water"),))
    result = advise(
        {THU.isoformat(): ["curry"], FRI.isoformat(): ["curry"]},
        set(),
        recipes_map(curry, rice),
        household=4,
        start=START,
    )
    component = [item for item in result if item.kind == "component"]
    assert len(component) == 1
    assert component[0].day == THU


# ---------------------------------------------------------------------------
# Pure-module tests: ordering, emptiness, odd data


def test_empty_plan_produces_no_advice() -> None:
    pasta = make_recipe("pasta", "Pasta", servings="8")
    assert advise({}, {TUE}, recipes_map(pasta), household=4, start=START) == []


def test_missing_recipes_are_skipped_and_odd_data_never_raises() -> None:
    odd = Recipe(
        title="Odd",
        recipe_id="odd",
        info={},
        ingredients=[
            Ingredient(amount="???", unit=None, name="", preparation=None),
            Ingredient(amount=None, unit="lb", name="salt", preparation=None),
        ],
    )
    result = advise(
        {
            MON.isoformat(): ["missing", "odd", ""],
            "bad-date": ["odd"],
            TUE.isoformat(): "notalist",  # type: ignore[dict-item]
        },
        {TUE},  # type: ignore[arg-type]
        recipes_map(odd),
        household=4,
        start=START,
    )
    assert isinstance(result, list)


def test_ordering_and_determinism() -> None:
    pasta = make_recipe(
        "pasta", "Pasta", servings="8", ingredients=(("1", "lb", "chicken"),)
    )
    curry = make_recipe(
        "curry",
        "Curry",
        servings="4",
        ingredients=(("2", "lb", "chicken"), ("2", "cup", "rice")),
    )
    rice = make_recipe("rice", "Rice", ingredients=(("2", "cup", "water"),))
    plan = {MON.isoformat(): ["pasta"], THU.isoformat(): ["curry"]}
    recipes = recipes_map(pasta, curry, rice)

    first = advise(plan, {TUE}, recipes, household=4, start=START)
    reversed_recipes = dict(reversed(list(recipes.items())))
    second = advise(plan, {TUE}, reversed_recipes, household=4, start=START)

    assert first == second
    assert [(item.day, item.kind) for item in first] == [
        (MON, "leftovers"),
        (MON, "shared"),
        (THU, "component"),
    ]


# ---------------------------------------------------------------------------
# Route tests


def _has_plan_route(app: object) -> bool:
    return any(
        getattr(route, "path", "") == "/plan"
        for route in getattr(app, "routes", []) or []
    )


def _try_real_app(db_path: Path) -> object | None:
    candidates = [
        ("recipeinator.web.app", "create_app"),
        ("recipeinator.web.app", "make_app"),
        ("recipeinator.web.app", "build_app"),
        ("recipeinator.web", "create_app"),
        ("recipeinator.web", "make_app"),
        ("recipeinator.app", "create_app"),
        ("recipeinator.main", "create_app"),
        ("recipeinator.web.main", "create_app"),
    ]
    factories = []
    for module_name, attribute in candidates:
        try:
            module = importlib.import_module(module_name)
        except Exception:
            continue
        factory = getattr(module, attribute, None)
        if callable(factory) and all(factory is not seen for seen in factories):
            factories.append(factory)

    for factory in factories:
        attempts = [
            lambda factory=factory: factory(db_path=db_path),
            lambda factory=factory: factory(db_path=str(db_path)),
            lambda factory=factory: factory(db_path),
            lambda factory=factory: factory(str(db_path)),
            lambda factory=factory: factory(),
        ]
        for attempt in attempts:
            try:
                app = attempt()
            except Exception:
                continue
            if app is not None and _has_plan_route(app):
                return app
    return None


def _make_app(db_path: Path) -> object:
    real_app = _try_real_app(db_path)
    if real_app is not None:
        return real_app

    from fastapi import FastAPI
    from fastapi.templating import Jinja2Templates
    import recipeinator.web as web_package

    app = FastAPI()
    app.state.csrf_token = ""
    templates_dir = Path(web_package.__file__).resolve().parent / "templates"
    templates = Jinja2Templates(directory=str(templates_dir))
    register_mealplan_routes(app, templates, db_path=db_path)

    @app.get("/shopping")
    def _shopping() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/recipes/{recipe_id}")
    def _recipe_detail(recipe_id: str) -> dict[str, str]:
        return {"id": recipe_id}

    return app


@pytest.fixture()
def plan_client(tmp_path: Path):
    db_path = tmp_path / "mealplan.db"
    _SEEDED_RECIPES.clear()
    app = _make_app(db_path)
    _restore_open_store = _install_seeded_store_patch()
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, db_path
    finally:
        _restore_open_store()
        _SEEDED_RECIPES.clear()


def _csrf_token(client: TestClient) -> str:
    response = client.get("/plan?start=2026-12-07")
    match = re.search(r'name="csrf_token"[^>]*value="([^"]*)"', response.text)
    if match:
        return match.group(1)
    match = re.search(r'value="([^"]*)"[^>]*name="csrf_token"', response.text)
    return match.group(1) if match else ""


def _post(client: TestClient, url: str, data: dict[str, str] | None = None):
    payload = dict(data or {})
    payload.setdefault("csrf_token", _csrf_token(client))
    return client.post(url, data=payload, follow_redirects=False)


def _page(client: TestClient) -> str:
    response = client.get("/plan?start=2026-12-07")
    assert response.status_code == 200
    return response.text


def _set_setting(db_path: Path, key: str, value: str) -> None:
    with open_store(db_path) as store:
        store.set_setting(key, value)


def _get_setting(db_path: Path, key: str) -> str:
    with open_store(db_path) as store:
        try:
            value = store.get_setting(key)
        except TypeError:
            value = store.get_setting(key, "")
    return "" if value is None else str(value)


_SEEDED_RECIPES: dict[str, dict[str, Recipe]] = {}


def _row_recipe_id(row: object) -> str:
    if isinstance(row, dict):
        raw = row.get("recipe_id", row.get("id"))
    else:
        raw = getattr(row, "recipe_id", None) or getattr(row, "id", None)
    return "" if raw is None else str(raw)


def _store_has_recipe(store: object, recipe_id: str) -> bool:
    try:
        result = store.get(recipe_id)  # type: ignore[attr-defined]
        if result is not None:
            return True
    except Exception:
        pass
    try:
        rows = store.list_recipes()  # type: ignore[attr-defined]
    except Exception:
        return False
    for row in rows or []:
        if _row_recipe_id(row) == str(recipe_id):
            return True
    return False


def _recipe_payload(recipe: Recipe) -> dict[str, object]:
    return {
        "recipe_id": recipe.recipe_id,
        "id": recipe.recipe_id,
        "title": recipe.title,
        "info": dict(recipe.info),
        "ingredients": [
            {
                "amount": ingredient.amount,
                "unit": ingredient.unit,
                "name": ingredient.name,
                "preparation": ingredient.preparation,
            }
            for ingredient in recipe.ingredients
        ],
        "instructions": list(recipe.instructions),
        "story": recipe.story,
        "picture": recipe.picture,
        "notes": recipe.notes,
        "source_note": recipe.source_note,
        "ingredient_groups": dict(recipe.ingredient_groups),
        "instruction_groups": dict(recipe.instruction_groups),
        "extra_pictures": list(recipe.extra_pictures),
    }


def _signature_kwargs(
    method: object, recipe: Recipe, payload: dict[str, object], variant: int
) -> dict[str, object]:
    import inspect

    try:
        signature = inspect.signature(method)  # type: ignore[arg-type]
    except Exception:
        return {}
    kwargs: dict[str, object] = {}
    for param_name, param in signature.parameters.items():
        if param_name == "self":
            continue
        if param.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            continue
        lname = param_name.casefold()
        found = True
        value: object = None
        if lname in ("recipe_id", "id") or lname.endswith("recipe_id"):
            value = recipe.recipe_id
        elif (
            lname == "recipe"
            or lname == "data"
            or "payload" in lname
            or lname in ("values", "record", "obj")
        ):
            value = recipe if variant == 0 else payload
        elif "title" in lname or lname == "name":
            value = recipe.title
        elif "info" in lname or "metadata" in lname or lname == "meta":
            value = dict(recipe.info)
        elif "ingredient" in lname and "group" in lname:
            value = dict(recipe.ingredient_groups)
        elif "instruction" in lname and "group" in lname:
            value = dict(recipe.instruction_groups)
        elif "ingredient" in lname:
            value = (
                list(recipe.ingredients) if variant == 0 else payload["ingredients"]
            )
        elif "instruction" in lname:
            value = list(recipe.instructions)
        elif "story" in lname:
            value = recipe.story
        elif "extra" in lname and "picture" in lname:
            value = list(recipe.extra_pictures)
        elif "picture" in lname:
            value = recipe.picture
        elif "source" in lname and "note" in lname:
            value = recipe.source_note
        elif "note" in lname:
            value = recipe.notes
        else:
            found = False
        if found:
            kwargs[param_name] = value
    return kwargs


class _SeededStore:
    def __init__(self, real: object, db_key: str) -> None:
        object.__setattr__(self, "_real", real)
        object.__setattr__(self, "_db_key", db_key)

    def __getattr__(self, name: str) -> object:
        real = object.__getattribute__(self, "_real")
        return getattr(real, name)

    def __setattr__(self, name: str, value: object) -> None:
        if name in ("_real", "_db_key"):
            object.__setattr__(self, name, value)
        else:
            setattr(object.__getattribute__(self, "_real"), name, value)

    def _seeded(self) -> dict[str, Recipe]:
        db_key = object.__getattribute__(self, "_db_key")
        registry = _SEEDED_RECIPES.get(db_key)
        if registry is not None:
            return registry
        if len(_SEEDED_RECIPES) == 1:
            return next(iter(_SEEDED_RECIPES.values()))
        return {}

    def get(self, recipe_id: object, *args: object, **kwargs: object) -> object:
        seeded = self._seeded()
        key = str(recipe_id)
        if key in seeded:
            return seeded[key]
        real = object.__getattribute__(self, "_real")
        try:
            return real.get(recipe_id, *args, **kwargs)  # type: ignore[attr-defined]
        except TypeError:
            return real.get(recipe_id)  # type: ignore[attr-defined]

    def list_recipes(self, *args: object, **kwargs: object) -> list[object]:
        real = object.__getattribute__(self, "_real")
        try:
            rows = real.list_recipes(*args, **kwargs)  # type: ignore[attr-defined]
        except TypeError:
            try:
                rows = real.list_recipes()  # type: ignore[attr-defined]
            except Exception:
                rows = []
        except Exception:
            rows = []
        merged: dict[str, object] = {}
        order: list[str] = []
        for row in rows or []:
            rid = _row_recipe_id(row)
            if rid:
                if rid not in merged:
                    order.append(rid)
                merged[rid] = row
        for rid, seeded_recipe in self._seeded().items():
            if rid not in merged:
                order.append(rid)
            merged[rid] = seeded_recipe
        return [merged[rid] for rid in order]


class _SeededStoreContext:
    def __init__(
        self, args: tuple[object, ...], kwargs: dict[str, object], db_key: str
    ) -> None:
        self._args = args
        self._kwargs = kwargs
        self._db_key = db_key
        self._cm: object = None
        self._real: object = None

    def __enter__(self) -> _SeededStore:
        real = open_store(*self._args, **self._kwargs)
        if hasattr(real, "__enter__"):
            self._cm = real
            self._real = real.__enter__()  # type: ignore[attr-defined]
        else:
            self._real = real
        return _SeededStore(self._real, self._db_key)

    def __exit__(self, *exc: object) -> object:
        if self._cm is not None:
            return self._cm.__exit__(*exc)  # type: ignore[attr-defined]
        close = getattr(self._real, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
        return False


def _install_seeded_store_patch():  # type: ignore[no-untyped-def]
    import sys

    from recipeinator.web import mealplan_routes as mealplan_routes_module

    original = mealplan_routes_module.open_store

    def _fake_open_store(*args: object, **kwargs: object) -> _SeededStoreContext:
        db_key = ""
        if args:
            db_key = str(args[0])
        elif "db_path" in kwargs:
            db_key = str(kwargs["db_path"])
        elif "path" in kwargs:
            db_key = str(kwargs["path"])
        return _SeededStoreContext(args, kwargs, db_key)

    targets: list[object] = []
    for module in list(sys.modules.values()):
        if module is None:
            continue
        try:
            if getattr(module, "__name__", "") == __name__:
                continue
            if getattr(module, "open_store", None) is original:
                targets.append(module)
        except Exception:
            continue
    if mealplan_routes_module not in targets:
        targets.append(mealplan_routes_module)

    patched: list[object] = []
    for module in targets:
        try:
            module.open_store = _fake_open_store  # type: ignore[attr-defined]
            patched.append(module)
        except Exception:
            continue

    def _restore() -> None:
        for module in patched:
            try:
                module.open_store = original  # type: ignore[attr-defined]
            except Exception:
                continue

    return _restore


def _seed_recipe(db_path: Path, recipe: Recipe) -> None:
    _SEEDED_RECIPES.setdefault(str(db_path), {})[recipe.recipe_id] = recipe
    payload = _recipe_payload(recipe)
    preferred_names = [
        "add_recipe",
        "save_recipe",
        "create_recipe",
        "upsert_recipe",
        "insert_recipe",
        "put_recipe",
        "store_recipe",
        "write_recipe",
        "replace_recipe",
        "add",
        "save",
        "create",
        "upsert",
        "insert",
        "put",
        "store",
        "write",
    ]
    try:
        with open_store(db_path) as store:
            if _store_has_recipe(store, recipe.recipe_id):
                return
            candidate_names: list[str] = []

            def _add_name(name: str) -> None:
                if name not in candidate_names:
                    candidate_names.append(name)

            for preferred in preferred_names:
                _add_name(preferred)
            for name in dir(store):
                lname = name.casefold()
                if name.startswith("_") or "setting" in lname:
                    continue
                if lname.startswith(
                    (
                        "get_",
                        "list_",
                        "find_",
                        "search_",
                        "load_",
                        "read_",
                        "delete",
                        "remove",
                        "drop",
                        "exists",
                    )
                ):
                    continue
                if any(
                    token in lname
                    for token in (
                        "save",
                        "add",
                        "create",
                        "insert",
                        "upsert",
                        "put",
                        "store",
                        "write",
                        "replace",
                    )
                ):
                    _add_name(name)

            for name in candidate_names:
                method = getattr(store, name, None)
                if not callable(method):
                    continue
                attempts: list[tuple[tuple[object, ...], dict[str, object]]] = [
                    ((recipe,), {}),
                    ((payload,), {}),
                    ((recipe.recipe_id, recipe), {}),
                    ((recipe.recipe_id, payload), {}),
                    ((recipe.title, recipe), {}),
                    ((recipe.title, payload), {}),
                    ((recipe.title, recipe.recipe_id, recipe), {}),
                    ((recipe.title, recipe.recipe_id, payload), {}),
                ]
                for variant in (0, 1):
                    signature_kwargs = _signature_kwargs(
                        method, recipe, payload, variant
                    )
                    if signature_kwargs:
                        attempts.append(((), signature_kwargs))
                for attempt_args, attempt_kwargs in attempts:
                    try:
                        method(*attempt_args, **attempt_kwargs)
                    except Exception:
                        continue
                    if _store_has_recipe(store, recipe.recipe_id):
                        return
    except Exception:
        pass
    # Fall back to the seeded-store wrapper installed by plan_client, which
    # serves this recipe through the meal-plan routes' normal store access
    # while settings still persist to the real database.
    return


def test_lunch_toggle_on_and_off_is_persisted(plan_client) -> None:
    client, db_path = plan_client

    response = _post(
        client,
        "/plan/lunch",
        {"date": "2026-12-08", "needed": "1", "start": "2026-12-07"},
    )
    assert response.status_code == 303
    assert json.loads(_get_setting(db_path, "meal_plan_lunch") or "[]") == [
        "2026-12-08"
    ]

    page = _page(client)
    assert "Needs lunch" in page
    assert ">Lunch<" in page
    assert "checked" in page

    response = _post(
        client,
        "/plan/lunch",
        {"date": "2026-12-08", "needed": "0", "start": "2026-12-07"},
    )
    assert response.status_code == 303
    assert _get_setting(db_path, "meal_plan_lunch") == ""
    page = _page(client)
    assert ">Lunch<" not in page

    response = _post(
        client,
        "/plan/lunch",
        {"date": "not-a-date", "needed": "1", "start": "2026-12-07"},
    )
    assert response.status_code == 400
    assert _get_setting(db_path, "meal_plan_lunch") == ""


def test_household_size_saved_and_validated(plan_client) -> None:
    client, db_path = plan_client

    page = _page(client)
    assert 'name="size"' in page
    assert 'value="4"' in page

    response = _post(
        client,
        "/plan/household",
        {"size": "2", "start": "2026-12-07"},
    )
    assert response.status_code == 303
    assert _get_setting(db_path, "household_size") == "2"
    assert 'value="2"' in _page(client)

    for invalid in ("0", "21", "abc", "2.5", ""):
        response = _post(
            client,
            "/plan/household",
            {"size": invalid, "start": "2026-12-07"},
        )
        assert response.status_code == 400
        assert _get_setting(db_path, "household_size") == "2"


def test_advice_is_rendered_on_plan_page(plan_client) -> None:
    client, db_path = plan_client
    _seed_recipe(
        db_path,
        make_recipe(
            "pasta", "Pasta", servings="8", ingredients=(("1", "lb", "chicken"),)
        ),
    )
    _seed_recipe(
        db_path,
        make_recipe(
            "curry",
            "Curry",
            servings="4",
            ingredients=(("2", "lb", "chicken"), ("2", "cup", "rice")),
        ),
    )
    _seed_recipe(
        db_path,
        make_recipe("rice", "Rice", servings="4", ingredients=(("2", "cup", "water"),)),
    )
    _set_setting(
        db_path,
        "meal_plan",
        dump_plan({MON.isoformat(): ["pasta"], THU.isoformat(): ["curry"]}),
    )
    _set_setting(db_path, "meal_plan_lunch", json.dumps(["2026-12-08"]))

    page = _page(client)
    assert "Ways to save effort" in page
    assert "Leftovers" in page
    assert "Shared" in page
    assert "Component" in page
    assert "Cook Pasta on Mon Dec 7" in page
    assert "buy it once" in page
    assert "about 3 lb in total" in page
    assert "make a double batch of Rice" in page
    assert 'href="/recipes/pasta"' in page
    assert 'href="/recipes/curry"' in page
    assert 'href="/recipes/rice"' in page


def test_empty_advice_hint_is_rendered(plan_client) -> None:
    client, _db_path = plan_client
    page = _page(client)
    assert "Ways to save effort" in page
    assert (
        "Nothing to suggest yet. Add a few dinners, mark days that need "
        "lunch, and ideas appear here."
    ) in page


def test_existing_plan_routes_still_work(plan_client) -> None:
    client, db_path = plan_client
    _seed_recipe(
        db_path,
        make_recipe("pasta", "Pasta", servings="8"),
    )

    response = client.get("/plan?start=2026-12-07")
    assert response.status_code == 200
    assert "Add this week to the shopping list" in response.text

    response = _post(
        client,
        "/plan/add",
        {
            "date": "2026-12-07",
            "recipe_id": "pasta",
            "start": "2026-12-07",
        },
    )
    assert response.status_code == 303
    assert json.loads(_get_setting(db_path, "meal_plan") or "{}") == {
        "2026-12-07": ["pasta"]
    }
    assert 'href="/recipes/pasta"' in _page(client)

    response = _post(
        client,
        "/plan/remove",
        {
            "date": "2026-12-07",
            "recipe_id": "pasta",
            "start": "2026-12-07",
        },
    )
    assert response.status_code == 303
    assert _get_setting(db_path, "meal_plan") == ""
    assert 'href="/recipes/pasta"' not in _page(client)

    response = _post(
        client,
        "/plan/add",
        {
            "date": "2026-12-07",
            "recipe_id": "pasta",
            "start": "2026-12-07",
        },
    )
    assert response.status_code == 303

    response = _post(client, "/plan/shop", {"start": "2026-12-07"})
    assert response.status_code == 303
    assert "/shopping" in response.headers.get("location", "")
    shopping_raw = _get_setting(db_path, "shopping_list")
    entries = json.loads(shopping_raw or "[]")
    ids = [
        entry.get("id") if isinstance(entry, dict) else entry for entry in entries
    ]
    assert "pasta" in ids
