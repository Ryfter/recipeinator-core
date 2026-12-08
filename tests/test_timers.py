"""Table-driven tests for recipeinator.timers.find_timers."""

from __future__ import annotations

import pytest

from recipeinator.timers import Timer, find_timers


@pytest.mark.parametrize(
    "step,expected",
    [
        ("", []),
        ("Bake for 20 minutes.", [("20 minutes", 1200)]),
        ("Rest for 20 min.", [("20 min", 1200)]),
        ("Cook for 1 hour.", [("1 hour", 3600)]),
        ("Cook for 1 hr 30 min.", [("1 hr 30 min", 5400)]),
        ("Cook for 1 hour and 30 minutes.", [("1 hour and 30 minutes", 5400)]),
        ("Cook for 1 hour 30 minutes.", [("1 hour 30 minutes", 5400)]),
        ("Wait 45 seconds.", [("45 seconds", 45)]),
        ("Wait 90 sec.", [("90 sec", 90)]),
        ("Bake for 1½ hours.", [("1½ hours", 5400)]),
        ("Bake for 1 1/2 hours.", [("1 1/2 hours", 5400)]),
        ("Bake for 1.5 hours.", [("1.5 hours", 5400)]),
        ("Rest for half an hour.", [("half an hour", 1800)]),
        ("Rest for an hour.", [("an hour", 3600)]),
        ("Bake 10-15 minutes.", [("10-15 minutes", 900)]),
        ("Bake 10 to 15 minutes.", [("10 to 15 minutes", 900)]),
        ("Bake 10–15 minutes.", [("10–15 minutes", 900)]),
        (
            "Heat the oven to 350°F, use 2 cups of flour, see step 3, "
            "and grease a 9x13 pan.",
            [],
        ),
        ("Wait 25 hours.", []),
        ("Simmer for 2 hours.", [("2 hours", 7200)]),
        ("Chill for ½ hour.", [("½ hour", 1800)]),
        ("Cook for 1/2 hour.", [("1/2 hour", 1800)]),
        ("Rest for 20 Minutes.", [("20 Minutes", 1200)]),
    ],
)
def test_find_timers_table(step, expected):
    timers = find_timers(step)
    assert [(timer.label, timer.seconds) for timer in timers] == expected


def test_find_timers_offsets_point_at_label():
    step = "Bake for 20 minutes."
    timers = find_timers(step)
    assert timers == [
        Timer(label="20 minutes", seconds=1200, start=9, end=19)
    ]
    assert step[timers[0].start : timers[0].end] == "20 minutes"


def test_find_timers_multiple_in_order():
    timers = find_timers("Boil for 10 minutes, then bake for 1 hour.")
    assert [(timer.label, timer.seconds) for timer in timers] == [
        ("10 minutes", 600),
        ("1 hour", 3600),
    ]
