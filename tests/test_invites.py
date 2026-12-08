import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from recipeinator import agent_ops, invites
from recipeinator.web.auth_routes import _is_exempt_path
from recipeinator.web.invite_routes import register_invite_routes


class FakeRecipe:
    def __init__(self, title):
        self.title = title


class FakeStore:
    def __init__(self):
        self.settings = {}
        self.recipes = {
            "soup": FakeRecipe("Tomato soup"),
            "salad": FakeRecipe("Green salad"),
            "pudding": FakeRecipe("Rice pudding"),
        }

    def get_setting(self, key):
        return self.settings.get(key, "")

    def set_setting(self, key, value):
        self.settings[key] = value

    def get(self, recipe_id):
        return self.recipes.get(recipe_id)


def make_store():
    store = FakeStore()
    store.set_setting(
        "meal_plan",
        json.dumps(
            {
                "2026-12-07": ["soup", "salad"],
                "2026-12-08": ["pudding"],
            }
        ),
    )
    return store


def test_create_defaults_to_meal_plan():
    store = make_store()
    invite = invites.create(store, date(2026, 12, 7), " Alex ", note=" Bring a jumper ")
    assert invite["guest"] == "Alex"
    assert invite["day"] == "2026-12-07"
    assert invite["recipes"] == ["soup", "salad"]
    assert invite["note"] == "Bring a jumper"
    assert invite["coming"] == ""
    assert invite["feedback"] == ""
    assert invite["token"]
    assert invite["id"]


def test_create_validates_guest_recipes_and_day():
    store = make_store()
    for guest in ("", "   "):
        with pytest.raises(ValueError):
            invites.create(store, date(2026, 12, 7), guest)
    with pytest.raises(ValueError):
        invites.create(store, date(2026, 12, 9), "Alex")
    with pytest.raises(ValueError):
        invites.create(store, date(2026, 12, 7), "Alex", recipes=[])
    with pytest.raises(ValueError) as caught:
        invites.create(store, date(2026, 12, 7), "Alex", recipes=["soup", "missing"])
    assert "missing" in str(caught.value)


def test_by_token_reply_and_feedback_trimming():
    store = make_store()
    invite = invites.create(store, date(2026, 12, 7), "Alex")
    assert invites.by_token(store, invite["token"])["guest"] == "Alex"
    assert invites.by_token(store, "unknown-token") is None
    assert invites.reply(store, "unknown-token", "yes") is False
    with pytest.raises(ValueError):
        invites.reply(store, invite["token"], "sometimes")
    assert invites.reply(store, invite["token"], "maybe", "  " + "x" * 1100 + "  ")
    replied = invites.by_token(store, invite["token"])
    assert replied["coming"] == "maybe"
    assert len(replied["feedback"]) == 1000
    assert replied["replied_on"] == date.today().isoformat()


def test_remove_and_newest_first():
    store = make_store()
    first = invites.create(store, date(2026, 12, 7), "Alex")
    second = invites.create(store, date(2026, 12, 8), "Sam")
    assert [item["guest"] for item in invites.all_invites(store)] == ["Sam", "Alex"]
    assert invites.remove(store, str(first["id"]))
    assert invites.remove(store, first["id"]) is False
    assert [item["guest"] for item in invites.all_invites(store)] == ["Sam"]
    assert invites.remove(store, second["id"])


def test_message_names_guest_day_dishes_and_link_without_allergy_words():
    store = make_store()
    invite = invites.create(
        store, date(2026, 12, 7), "Alex", note="Dessert is welcome"
    )
    text = invites.message(store, invite, "https://example.invalid/r/" + invite["token"])
    assert "Alex" in text
    assert "2026-12-07" in text
    assert "Tomato soup" in text
    assert "Green salad" in text
    assert "https://example.invalid/r/" + invite["token"] in text
    assert "allerg" not in text.casefold()


def test_damaged_json_means_no_invites():
    store = make_store()
    store.set_setting("invites", "{not json")
    assert invites.all_invites(store) == []
    assert invites.by_token(store, "something") is None
    invite = invites.create(store, date(2026, 12, 8), "Alex")
    assert [item["id"] for item in invites.all_invites(store)] == [invite["id"]]


def test_keeps_at_most_newest_200():
    store = make_store()
    base = date(2026, 1, 1)
    for offset in range(205):
        invites.create(store, base + timedelta(days=offset), "Guest", recipes=["soup"])
    kept = invites.all_invites(store)
    assert len(kept) == 200
    assert kept[0]["day"] == (base + timedelta(days=204)).isoformat()
    assert kept[-1]["day"] == (base + timedelta(days=5)).isoformat()


def test_agent_prepare_and_list_invitations():
    store = make_store()
    result = agent_ops.prepare_invitation(
        store, "2026-12-07", "Alex", note="Bring a jumper"
    )
    invitation = result["invitation"]
    assert result["sent"] is False
    assert result["link_path"] == "/r/" + invitation["token"]
    assert result["link_path"] in result["message"]
    assert "Alex" in result["message"]
    assert "Tomato soup" in result["message"]

    invites.reply(store, invitation["token"], "yes", "Soup sounds good")
    listed = agent_ops.list_invitations(store)
    assert listed["invitations"][0]["guest"] == "Alex"
    assert listed["invitations"][0]["day"] == "2026-12-07"
    assert listed["invitations"][0]["dishes"] == ["Tomato soup", "Green salad"]
    assert listed["invitations"][0]["coming"] == "yes"
    assert listed["invitations"][0]["feedback"] == "Soup sounds good"

    prepare_op = agent_ops.OPERATIONS["prepare_invitation"]
    list_op = agent_ops.OPERATIONS["list_invitations"]
    assert prepare_op[1] == "write"
    assert list_op[1] == "read"
    assert prepare_op[3]["required"] == ["day", "guest_name"]


def test_agent_prepare_rejects_bad_input():
    store = make_store()
    with pytest.raises(agent_ops.OpError):
        agent_ops.prepare_invitation(store, "07-12-2026", "Alex")
    with pytest.raises(agent_ops.OpError):
        agent_ops.prepare_invitation(store, "2026-12-07", " ")
    with pytest.raises(agent_ops.OpError):
        agent_ops.prepare_invitation(store, "2026-12-09", "Alex")
    with pytest.raises(agent_ops.OpError):
        agent_ops.prepare_invitation(store, "2026-12-07", "Alex", note=123)


def test_reply_path_needs_no_login_but_invites_page_does():
    assert _is_exempt_path("/r/some-token")
    assert _is_exempt_path("/r/")
    assert not _is_exempt_path("/invites")
    assert not _is_exempt_path("/restaurant")


def test_register_function_is_available():
    assert callable(register_invite_routes)


def test_templates_and_plan_link():
    templates = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "recipeinator"
        / "web"
        / "templates"
    )
    reply_text = (templates / "invite_reply.html").read_text(encoding="utf-8")
    assert "extends" not in reply_text
    assert "base.html" not in reply_text
    assert "/invites" not in reply_text
    assert 'name="coming"' in reply_text
    assert 'value="yes"' in reply_text
    assert 'value="no"' in reply_text
    assert 'value="maybe"' in reply_text
    assert 'name="feedback"' in reply_text
    assert 'name="csrf_token"' in reply_text
    assert "allerg" not in reply_text.casefold()

    invites_text = (templates / "invites.html").read_text(encoding="utf-8")
    assert '{% extends "base.html" %}' in invites_text
    assert "readonly" in invites_text
    assert 'action="/invites/remove"' in invites_text
    assert "guest-suggestions" in invites_text

    plan_text = (templates / "plan.html").read_text(encoding="utf-8")
    assert "{% if guests_on %}" in plan_text
    assert 'href="/invites"' in plan_text
    assert ">Invitations</a>" in plan_text
