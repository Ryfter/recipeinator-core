"""The operations agents can run, shared by the HTTP API and the MCP server.

Every function takes an open store and returns JSON-ready data. They call the same
modules the web pages use, so the rules cannot drift apart.
"""

from __future__ import annotations

import json
from datetime import date
from fractions import Fraction
from typing import Any

from recipeinator import activity, cooksession, guests, invites, mealplan, notes, pantry, shoplist, tossed, useby, trips
from recipeinator.shopping import clean_skip, merge_ingredients, without_skipped
from recipeinator.suggest import pick_random

PLAN_KEY = "meal_plan"
SHOPPING_KEY = "shopping_list"


class OpError(ValueError):
    """A request the caller got wrong; the message is safe to show."""


def _recipe(store: Any, recipe_id: str) -> Any:
    recipe = store.get(recipe_id)
    if recipe is None:
        raise OpError(f"No recipe with id '{recipe_id}'.")
    return recipe


def _day(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise OpError("Dates look like 2026-12-31.") from None


def _summary(row: Any) -> dict[str, Any]:
    return {
        "id": row.recipe_id, "title": row.title, "category": row.category, "tags": list(row.tags),
        "rating": row.rating, "flag": row.flag, "times_made": row.times_made, "last_made": row.last_made,
    }


def _plan(store: Any) -> Any:
    return mealplan.parse_plan(store.get_setting(PLAN_KEY) or "")


def _shopping_recipes(store: Any) -> list[dict[str, str]]:
    try:
        data = json.loads(store.get_setting(SHOPPING_KEY) or "[]")
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    entries: list[dict[str, Any]] = []
    for e in data:
        if not (isinstance(e, dict) and e.get("id")):
            continue
        entry: dict[str, Any] = {"id": str(e["id"]), "scale": str(e.get("scale") or "1")}
        skip = clean_skip(e.get("skip"))
        if skip:
            entry["skip"] = skip
        entries.append(entry)
    return entries


def search_recipes(store: Any, query: str = "", tag: str = "", ingredient: str = "", limit: int = 20) -> dict[str, Any]:
    filters = {key: value for key, value in (("tag", tag), ("ingredient", ingredient)) if value}
    rows = store.list_recipes(**filters)
    words = query.casefold().split()
    rows = [r for r in rows if all(w in f"{r.title} {r.category} {' '.join(r.tags)}".casefold() for w in words)]
    return {"total": len(rows), "recipes": [_summary(r) for r in rows[: max(1, min(limit, 200))]]}


def get_recipe(store: Any, recipe_id: str) -> dict[str, Any]:
    recipe = _recipe(store, recipe_id)
    row = next((r for r in store.list_recipes() if r.recipe_id == recipe_id), None)
    return {
        **(_summary(row) if row else {"id": recipe_id}),
        "title": recipe.title,
        "info": dict(recipe.info),
        "ingredients": [
            {"amount": i.amount, "unit": i.unit, "name": i.name, "preparation": i.preparation}
            for i in recipe.ingredients
        ],
        "instructions": list(recipe.instructions),
    }


def get_plan(store: Any, start: str = "") -> dict[str, Any]:
    monday = mealplan.week_start(_day(start) if start else date.today())
    plan = _plan(store)
    titles = {r.recipe_id: r.title for r in store.list_recipes()}
    return {
        "days": [
            {
                "date": day.isoformat(),
                "recipes": [{"id": i, "title": titles.get(i, i)} for i in plan.get(day.isoformat(), [])],
            }
            for day in mealplan.week_days(monday)
        ]
    }


def plan_add(store: Any, day: str, recipe_id: str) -> dict[str, Any]:
    _recipe(store, recipe_id)
    when = _day(day)
    store.set_setting(PLAN_KEY, mealplan.dump_plan(mealplan.add_entry(_plan(store), when, recipe_id)))
    return get_plan(store, day)


def plan_remove(store: Any, day: str, recipe_id: str) -> dict[str, Any]:
    when = _day(day)
    store.set_setting(PLAN_KEY, mealplan.dump_plan(mealplan.remove_entry(_plan(store), when, recipe_id)))
    return get_plan(store, day)


def get_shopping_list(store: Any) -> dict[str, Any]:
    entries = []
    recipe_ids = []
    for entry in _shopping_recipes(store):
        recipe = store.get(entry["id"])
        if recipe is None:
            continue
        try:
            scale = Fraction(entry["scale"])
        except (ValueError, ZeroDivisionError):
            scale = Fraction(1)
        entries.append((without_skipped(recipe, entry.get("skip") or []), scale))
        recipe_ids.append(entry["id"])
    checked = shoplist.checked_keys(store)

    def row(name: str, **extra: Any) -> dict[str, Any]:
        return {"name": name, "aisle": shoplist.aisle_of(store, name), "checked": shoplist.item_key(name) in checked, **extra}

    return {
        "recipes": recipe_ids,
        "ingredients": [
            row(line.name, amount=line.amount, unit=line.unit, used_in=list(line.recipes))
            for line in merge_ingredients(entries)
        ],
        "items": [row(e["name"], note=e["note"]) for e in shoplist.list_extras(store)],
    }


def shopping_add_item(store: Any, name: str, note: str = "") -> dict[str, Any]:
    if not shoplist.add_extra(store, name, note):
        raise OpError("The item needs a name of up to 80 characters (note up to 120).")
    return get_shopping_list(store)


def shopping_add_recipe(store: Any, recipe_id: str) -> dict[str, Any]:
    _recipe(store, recipe_id)
    entries = _shopping_recipes(store)
    if recipe_id not in [e["id"] for e in entries]:
        entries.append({"id": recipe_id, "scale": "1"})
        store.set_setting(SHOPPING_KEY, json.dumps(entries))
    return get_shopping_list(store)


def shopping_remove(store: Any, name_or_recipe_id: str) -> dict[str, Any]:
    entries = _shopping_recipes(store)
    kept = [e for e in entries if e["id"] != name_or_recipe_id]
    if len(kept) != len(entries):
        store.set_setting(SHOPPING_KEY, json.dumps(kept) if kept else "")
    elif not shoplist.remove_extra(store, name_or_recipe_id):
        raise OpError(f"'{name_or_recipe_id}' is not on the shopping list.")
    return get_shopping_list(store)


def shopping_check(store: Any, name: str, checked: bool = True) -> dict[str, Any]:
    shoplist.set_checked(store, name, checked)
    return get_shopping_list(store)


def plan_shopping_trip(store: Any, stops: int = 2) -> dict[str, Any]:
    if type(stops) is not int or not 1 <= stops <= 4:
        raise OpError("Stops must be between 1 and 4.")
    shopping = get_shopping_list(store)
    names = [row["name"] for row in shopping["ingredients"] if not row["checked"]]
    names.extend(row["name"] for row in shopping["items"] if not row["checked"])
    plan = trips.plan_trip(store, names, stops, date.today())
    for stop in plan["stops"]:
        for item in stop["items"]:
            bought_on = item.get("bought_on")
            if bought_on is not None and not isinstance(bought_on, str):
                item["bought_on"] = bought_on.isoformat()
    return plan


def list_buying_rules(store: Any) -> dict[str, Any]:
    return {"rules": trips.list_rules(store)}


def set_buying_rule(store_obj: Any, name: Any, kind: Any, store: str = "", every_days: int = 0) -> dict[str, Any]:
    if not isinstance(name, str) or not isinstance(kind, str) or not isinstance(store, str):
        raise OpError("Name, kind and store must be text.")
    if type(every_days) is not int:
        raise OpError("every_days must be a whole number.")
    try:
        rule = trips.set_rule(store_obj, name, kind, store, every_days)
    except ValueError as exc:
        raise OpError(str(exc)) from None
    return {"rule": rule, "rules": trips.list_rules(store_obj)}


def get_pantry(store: Any) -> dict[str, Any]:
    return {"on_hand": pantry.parse_have(store.get_setting("pantry_have") or "")}


def log_tossed(store: Any, item: str, who: str = "", reorder: bool = False, note: str = "") -> dict[str, Any]:
    if not isinstance(item, str) or not isinstance(who, str) or not isinstance(note, str):
        raise OpError("Tossed item, who and note must be text.")
    if type(reorder) is not bool:
        raise OpError("'reorder' must be a boolean.")
    try:
        entry = tossed.add(store, item, who=who, reorder=reorder, note=note, today=date.today())
    except ValueError as exc:
        raise OpError(str(exc)) from None
    return {
        "entry": entry,
        "tossed": entry,
        "id": entry["id"],
        "item": entry["item"],
        "who": entry["who"],
        "on": entry["on"],
        "reorder": entry["reorder"],
        "note": entry["note"],
        "entries": tossed.entries(store),
    }


def list_tossed(store: Any) -> dict[str, Any]:
    log_entries = tossed.entries(store)
    frequent_items = tossed.frequent(store)
    return {
        "entries": log_entries,
        "tossed": log_entries,
        "log": log_entries,
        "frequent": frequent_items,
        "often_thrown_out": frequent_items,
    }


def list_use_by(store: Any) -> dict[str, Any]:
    return {"items": useby.entries(store)}


def set_use_by(store: Any, item: str, day: str) -> dict[str, Any]:
    try:
        useby.add(store, item, day)
    except ValueError as exc:
        raise OpError(str(exc)) from None
    return {"items": useby.entries(store)}


def suggest_dinner(store: Any, ingredient: str = "") -> dict[str, Any]:
    allowed = None
    if ingredient:
        allowed = {r.recipe_id for r in store.list_recipes(ingredient=ingredient)}
    row = pick_random(store.list_recipes(), allowed_ids=allowed)
    return {"recipe": _summary(row) if row else None}


def mark_made(store: Any, recipe_id: str) -> dict[str, Any]:
    _recipe(store, recipe_id)
    return {"id": recipe_id, "times_made": store.add_made(recipe_id)}


def cook_start(store: Any, recipe_id: str) -> dict[str, Any]:
    try:
        return {"session": cooksession.start(store, recipe_id)}
    except ValueError as exc:
        raise OpError(str(exc)) from None


def cook_step(store: Any, to: str) -> dict[str, Any]:
    if not isinstance(to, str):
        raise OpError('Move to "next", "back", "repeat" or a step number.')
    target = to.strip().casefold()
    if target in ("next", "back", "repeat"):
        destination: str | int = target
    else:
        try:
            destination = int(target) - 1
        except ValueError:
            raise OpError('Move to "next", "back", "repeat" or a step number.') from None
    try:
        return {"session": cooksession.move(store, destination)}
    except ValueError as exc:
        raise OpError(str(exc)) from None


def cook_current(store: Any) -> dict[str, Any]:
    return {"session": cooksession.state(store)}


def cook_stop(store: Any) -> dict[str, Any]:
    cooksession.stop(store)
    return {"session": None}


CAUTION_SENTENCE = "This check can miss things. It never means a dish is safe."


def _guest_dict(guest: Any) -> dict[str, Any]:
    return {
        "id": guest.id,
        "name": guest.name,
        "allergies": list(guest.allergies),
        "dislikes": list(guest.dislikes),
        "note": guest.note,
    }


def list_guests(store: Any) -> dict[str, Any]:
    return {"guests": [_guest_dict(guest) for guest in guests.list_guests(store)]}


def check_recipe_for_guests(
    store: Any, recipe_id: str, guest_name: str = ""
) -> dict[str, Any]:
    recipe = _recipe(store, recipe_id)
    all_guests = guests.list_guests(store)
    selected = all_guests
    if guest_name:
        target = guest_name.strip().casefold()
        selected = [guest for guest in all_guests if guest.name.casefold() == target]
        if not selected:
            raise OpError(f"No guest named '{guest_name}'.")
    guest_ids = [guest.id for guest in selected]
    results = guests.check_recipe(store, recipe_id, guest_ids)
    guest_results: list[dict[str, Any]] = []
    all_warnings: list[str] = []
    for result in results:
        warnings = [
            "Contains " + hit["ingredient"] + ": " + hit["allergy"]
            for hit in result["hits"]
        ]
        all_warnings.extend(warnings)
        guest_results.append(
            {
                "id": result["id"],
                "guest_id": result["id"],
                "name": result["name"],
                "guest_name": result["name"],
                "hits": result["hits"],
                "warnings": warnings,
                "dislikes_found": result["dislikes_found"],
                "unsure": result["unsure"],
                "check_the_label": result["unsure"],
            }
        )
    return {
        "recipe_id": recipe_id,
        "recipe_title": recipe.title,
        "guests": guest_results,
        "results": guest_results,
        "warnings": all_warnings,
        "caution": CAUTION_SENTENCE,
        "caution_sentence": CAUTION_SENTENCE,
    }


def add_guest_allergy(store: Any, guest_name: str, allergy: str) -> dict[str, Any]:
    name = guest_name.strip()
    clean_allergy = allergy.strip()
    if not name or len(name) > 80:
        raise OpError("Guest name must be 1 to 80 characters.")
    if not clean_allergy:
        raise OpError("Allergy is required.")
    existing = guests.find_guest_by_name(store, name)
    if existing is None:
        guest_id = guests.add_guest(store, name, [clean_allergy], [], "")
    else:
        guest_id = existing.id
        known = {item.casefold() for item in existing.allergies}
        if clean_allergy.casefold() not in known:
            guests.update_guest(
                store,
                existing.id,
                existing.name,
                list(existing.allergies) + [clean_allergy],
                list(existing.dislikes),
                existing.note,
            )
    guest = guests.get_guest(store, guest_id)
    if guest is None:
        raise OpError("Guest could not be saved.")
    return {
        "id": guest.id,
        "guest_id": guest.id,
        "guest": _guest_dict(guest),
        "name": guest.name,
        "allergies": list(guest.allergies),
    }


def prepare_invitation(store: Any, day: str, guest_name: str, note: str = "") -> dict[str, Any]:
    if not isinstance(day, str) or not isinstance(guest_name, str) or not isinstance(note, str):
        raise OpError("Day, guest name and note must be text.")
    when = _day(day)
    try:
        invitation = invites.create(store, when, guest_name, note=note)
    except ValueError as exc:
        raise OpError(str(exc)) from None
    link_path = "/r/" + invitation["token"]
    return {
        "invitation": invitation,
        "link_path": link_path,
        "message": invites.message(store, invitation, link_path),
        "sent": False,
    }


def list_invitations(store: Any) -> dict[str, Any]:
    invitations: list[dict[str, Any]] = []
    for invitation in invites.all_invites(store):
        dishes: list[str] = []
        for recipe_id in invitation.get("recipes", []):
            recipe = store.get(recipe_id)
            if recipe is None:
                dishes.append(str(recipe_id))
            elif isinstance(recipe, dict):
                dishes.append(str(recipe.get("title") or recipe_id))
            else:
                dishes.append(str(getattr(recipe, "title", None) or recipe_id))
        row = dict(invitation)
        row.pop("token", None)  # the token lets its holder reply, so a read-only caller must not see it
        row["dishes"] = dishes
        invitations.append(row)
    return {"invitations": invitations}


def add_recipe_note(store: Any, recipe_id: str, note: str) -> dict[str, Any]:
    try:
        line = notes.add_note(store, recipe_id, note)
    except KeyError:
        raise OpError(f"No recipe '{recipe_id}'.") from None
    except ValueError as exc:
        raise OpError(str(exc)) from None
    return {"id": recipe_id, "added": line}


_FLAGS = {"up": "Thumbs up", "down": "Thumbs down", "none": ""}


def rate_recipe(store: Any, recipe_id: str, stars: int = 0, flag: str = "", review: str = "") -> dict[str, Any]:
    changes: dict[str, str] = {}
    if stars:
        if stars not in range(1, 6):
            raise OpError("Stars are 1 to 5.")
        changes["Rating"] = str(stars)
    if flag:
        if flag not in _FLAGS:
            raise OpError("The flag is up, down or none.")
        changes["Flag"] = _FLAGS[flag]
    if review:
        changes["Review"] = review
    if not changes:
        raise OpError("Give stars, a flag or a review.")
    try:
        store.update_info(recipe_id, changes)
    except KeyError:
        raise OpError(f"No recipe '{recipe_id}'.") from None
    except ValueError as exc:
        raise OpError(str(exc)) from None
    info = store.get(recipe_id).info
    shown = {"Thumbs up": "up", "Thumbs down": "down"}.get(info.get("Flag", ""), "")
    rating = info.get("Rating", "")
    return {"id": recipe_id, "rating": int(rating) if rating.isdigit() else 0, "flag": shown}


def import_recipe_url(store: Any, url: str) -> dict[str, Any]:
    """Fetch a recipe page, save it marked Needs review."""
    from recipeinator import webimport
    from recipeinator.format import parse_markdown, render_markdown

    result = webimport.import_url(url)
    if not result.ok:
        raise OpError(result.problems[0] if result.problems else "That page could not be imported.")
    recipe = parse_markdown(result.markdown)
    recipe.info["Import review"] = "Needs review"
    markdown = render_markdown(recipe)
    original = recipe.recipe_id
    renamed_from = ""
    if webimport.store_has_id(store, original):
        renamed_from = original
        markdown = webimport.rename_markdown(markdown, webimport.next_available_id(store, original))
    problems = store.add_markdown(markdown)
    if problems:
        raise OpError(str(problems[0].message))
    return {"id": parse_markdown(markdown).recipe_id, "title": result.title, "renamed_from": renamed_from}


_TEXT = {"type": "string"}


def _schema(required: tuple[str, ...] = (), **properties: Any) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


# name -> (function, scope, description, arguments schema)
OPERATIONS: dict[str, tuple[Any, str, str, dict[str, Any]]] = {
    "search_recipes": (search_recipes, "read", "Find saved recipes by words, tag or ingredient.",
                       _schema(query=_TEXT, tag=_TEXT, ingredient=_TEXT, limit={"type": "integer"})),
    "get_recipe": (get_recipe, "read", "One recipe with ingredients and steps.", _schema(("recipe_id",), recipe_id=_TEXT)),
    "get_plan": (get_plan, "read", "Dinners planned for the week containing a date.", _schema(start=_TEXT)),
    "plan_add": (plan_add, "write", "Plan a recipe on a date.", _schema(("day", "recipe_id"), day=_TEXT, recipe_id=_TEXT)),
    "plan_remove": (plan_remove, "write", "Remove a planned recipe.", _schema(("day", "recipe_id"), day=_TEXT, recipe_id=_TEXT)),
    "get_shopping_list": (get_shopping_list, "read", "The shopping list with aisles and check marks.", _schema()),
    "shopping_add_item": (shopping_add_item, "write", "Add something to buy, such as milk.", _schema(("name",), name=_TEXT, note=_TEXT)),
    "shopping_add_recipe": (shopping_add_recipe, "write", "Add a recipe's ingredients to the list.", _schema(("recipe_id",), recipe_id=_TEXT)),
    "shopping_remove": (shopping_remove, "write", "Remove an item or a recipe from the list.", _schema(("name_or_recipe_id",), name_or_recipe_id=_TEXT)),
    "shopping_check": (shopping_check, "write", "Tick or untick an item.", _schema(("name",), name=_TEXT, checked={"type": "boolean"})),
    "plan_shopping_trip": (plan_shopping_trip, "read", "Plan a shopping trip from unchecked items and your purchase prices.", _schema(stops={"type": "integer"})),
    "list_buying_rules": (list_buying_rules, "read", "List buying rules.", _schema()),
    "set_buying_rule": (set_buying_rule, "write", "Set a buying rule.", _schema(("name", "kind"), name=_TEXT, kind=_TEXT, store=_TEXT, every_days={"type": "integer"})),
    "get_pantry": (get_pantry, "read", "What is recorded as on hand.", _schema()),
    "list_use_by": (list_use_by, "read", "Items with use-by dates, soonest first: what to cook before it goes off.", _schema()),
    "set_use_by": (set_use_by, "write", "Record when an item should be used by.", _schema(("item", "day"), item=_TEXT, day=_TEXT)),
    "log_tossed": (log_tossed, "write", "Log something thrown out.", _schema(("item",), item=_TEXT, who=_TEXT, reorder={"type": "boolean"}, note=_TEXT)),
    "list_tossed": (list_tossed, "read", "List the tossed-out log.", _schema()),
    "suggest_dinner": (suggest_dinner, "read", "Pick a saved recipe, optionally using an ingredient.", _schema(ingredient=_TEXT)),
    "mark_made": (mark_made, "write", "Record that a recipe was made today.", _schema(("recipe_id",), recipe_id=_TEXT)),
    "list_guests": (list_guests, "read", "List guests and their allergies.", _schema()),
    "check_recipe_for_guests": (check_recipe_for_guests, "read", "Check a recipe for guests' allergies.", _schema(("recipe_id",), recipe_id=_TEXT, guest_name=_TEXT)),
    "add_guest_allergy": (add_guest_allergy, "write", "Add an allergy to a guest, creating the guest if needed.", _schema(("guest_name", "allergy"), guest_name=_TEXT, allergy=_TEXT)),
    "prepare_invitation": (prepare_invitation, "write", "Prepare a dinner invitation and reply link, without sending it.", _schema(("day", "guest_name"), day=_TEXT, guest_name=_TEXT, note=_TEXT)),
    "list_invitations": (list_invitations, "read", "List dinner invitations and replies.", _schema()),
    "cook_start": (cook_start, "write", "Start cooking a recipe at step 1.", _schema(("recipe_id",), recipe_id=_TEXT)),
    "cook_step": (cook_step, "write", "Move the cook session to next, back, repeat or a step number.", _schema(("to",), to=_TEXT)),
    "cook_current": (cook_current, "read", "The current cook session step.", _schema()),
    "cook_stop": (cook_stop, "write", "Stop the cook session.", _schema()),
    "add_recipe_note": (add_recipe_note, "write", "Add a dated cook's note to a recipe, such as 'less salt next time'.",
                        _schema(("recipe_id", "note"), recipe_id=_TEXT, note=_TEXT)),
    "rate_recipe": (rate_recipe, "write", "Rate a recipe: 1-5 stars, thumbs up or down, or a short review.",
                    _schema(("recipe_id",), recipe_id=_TEXT, stars={"type": "integer"}, flag=_TEXT, review=_TEXT)),
    "import_recipe_url": (import_recipe_url, "write", "Save a recipe from a web page address; it is marked for review.",
                          _schema(("url",), url=_TEXT)),
}

_TYPES = {"string": str, "integer": int, "boolean": bool}


def call(store: Any, name: str, arguments: Any = None, *, channel: str = "", actor: str = "") -> Any:
    """Validate ``arguments`` against the operation's schema and run it.

    With a ``channel``, a write is recorded in the activity log (failed or not); reads never are.
    """
    if not channel or name not in OPERATIONS or OPERATIONS[name][1] != "write":
        return _run(store, name, arguments)
    logged = arguments if isinstance(arguments, dict) else {}
    try:
        result = _run(store, name, arguments)
    except OpError:
        activity.record(store, channel=channel, actor=actor, operation=name, arguments=logged, ok=False)
        raise
    activity.record(store, channel=channel, actor=actor, operation=name, arguments=logged, ok=True)
    return result


def _run(store: Any, name: str, arguments: Any = None) -> Any:
    if name not in OPERATIONS:
        raise OpError(f"Unknown operation '{name}'.")
    function, _, _, schema = OPERATIONS[name]
    arguments = {} if arguments is None else arguments
    if not isinstance(arguments, dict):
        raise OpError("Arguments must be an object.")
    for key, value in arguments.items():
        wanted = schema["properties"].get(key)
        if wanted is None:
            raise OpError(f"Unknown argument '{key}'.")
        if type(value) is not _TYPES[wanted["type"]]:
            raise OpError(f"'{key}' must be a {wanted['type']}.")
        if isinstance(value, str) and len(value) > 500:
            raise OpError(f"'{key}' is too long.")
    missing = [key for key in schema["required"] if not arguments.get(key)]
    if missing:
        raise OpError(f"Missing: {', '.join(missing)}.")
    return function(store, **arguments)
