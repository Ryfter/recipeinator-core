"""Tests for menu-plan skip detection and duplicate title detection."""

import pytest

from recipeinator.skip import find_duplicates, is_menu_plan, normalize_title


class TestIsMenuPlan:
    @pytest.mark.parametrize(
        "title",
        [
            "Dinner Menu - Week of 2026-10-05",
            "Week of 2026-09-28 — Family dinner menu",
            "Menu for October",
            "dinner menu",
            "  MENU: Spring Meals",
            "Meal Ideas (week of 2026-03-02)",
        ],
    )
    def test_detects_menu_plan_titles(self, title: str) -> None:
        assert is_menu_plan(title, "") is True

    @pytest.mark.parametrize(
        "title",
        [
            "Smothered Chops - Sous Vide & Instant Pot conversions",
            "Recipe: Black and Blue Burger",
            "Menus and Meal Prep Tips",
            "Week of Flavor Chili",
        ],
    )
    def test_allows_recipe_titles(self, title: str) -> None:
        assert is_menu_plan(title, "") is False

    def test_detects_text_with_three_or_more_weekdays_and_no_headings(self) -> None:
        text = (
            "Monday: Grilled chicken\n"
            "Wednesday: Vegetable stir fry\n"
            "Friday: Homemade pizza\n"
        )
        assert is_menu_plan("October Meals", text) is True

    def test_allows_text_with_fewer_than_three_distinct_weekdays(self) -> None:
        text = "Prep on Saturday, roast on Sunday, enjoy leftovers on Sunday."
        assert is_menu_plan("Sunday Roast", text) is False

    @pytest.mark.parametrize(
        "heading",
        [
            "Ingredients",
            "Ingredients:",
            "## Ingredients",
            "**Ingredients:**",
            "Directions",
            "### Directions",
            "Instructions:",
            "Ingredients\r\n",
        ],
    )
    def test_allows_recipe_text_with_headings_even_with_weekdays(
        self, heading: str
    ) -> None:
        text = (
            "Great for Monday, Tuesday, and Wednesday lunches.\n\n"
            f"{heading}\n"
            "- 1 cup rice\n"
            "- 2 cups broth\n"
        )
        assert is_menu_plan("Make-Ahead Soup", text) is False


class TestNormalizeTitle:
    def test_strips_leading_recipe_prefix_and_lowercases(self) -> None:
        assert (
            normalize_title("Recipe: Black and Blue Burger")
            == "black and blue burger"
        )

    def test_collapses_whitespace_and_punctuation(self) -> None:
        assert (
            normalize_title("  RECIPE:  Spinach---Dip, (Hot)!  ")
            == "spinach dip hot"
        )

    def test_preserves_non_prefix_recipe_word(self) -> None:
        assert normalize_title("Recipe Box Chili") == "recipe box chili"

    def test_empty_or_punctuation_only(self) -> None:
        assert normalize_title("") == ""
        assert normalize_title("Recipe: ---") == ""


class TestFindDuplicates:
    def test_groups_matching_titles(self) -> None:
        assert find_duplicates(["Spinach Dip", "Guacamole", "Spinach Dip"]) == [
            [0, 2]
        ]

    def test_groups_by_normalized_title(self) -> None:
        titles = (
            "Recipe: Spinach Dip",
            "Guacamole",
            "spinach-dip!",
            "GUACAMOLE",
            "Spinach   Dip",
            "Salsa",
        )
        assert find_duplicates(titles) == [[0, 2, 4], [1, 3]]

    def test_returns_empty_when_no_duplicates(self) -> None:
        assert find_duplicates(["Tacos", "Pasta", "Salad"]) == []
        assert find_duplicates([]) == []

    def test_ignores_empty_normalized_titles(self) -> None:
        assert find_duplicates(["", "   ", "Recipe:", "Tacos"]) == []
