import pytest

from recipeinator import sous_vide
from recipeinator.model import Ingredient, Recipe


def _ingredient(name):
    return Ingredient(amount=None, unit=None, name=name, preparation=None)


def _recipe(title="Tomorrow Table Test", ingredients=None, instructions=None, notes=None, info=None):
    return Recipe(
        title=title,
        recipe_id="tomorrow-table-test",
        info=info or {},
        ingredients=ingredients or [],
        instructions=instructions or [],
        notes=notes,
        source_note=None,
        ingredient_groups={},
        instruction_groups={},
        extra_pictures=[],
    )


def _notes_recipe(temp_text, duration_text="2 hours", protein_word="beef steak"):
    notes = f"Sous vide: {temp_text} for {duration_text}"
    return _recipe(
        ingredients=[_ingredient(protein_word)],
        instructions=["Cook it gently."],
        notes=notes,
        info={"Variant": "Sous vide"},
    )


def test_load_table_and_spot_values_from_source():
    table = sous_vide.load_table()
    assert table is sous_vide.load_table()
    assert table["meat"]["columns"][1] == "7-log"
    assert table["meat"]["rows"]["130"][1] == 7260.0


def test_required_dwell_meat_uses_seven_log_and_lower_row():
    requirement = sous_vide.required_dwell("meat", 130)
    assert requirement is not None
    assert requirement.protein == "meat"
    assert requirement.temp_f == 130
    assert requirement.seconds == 7260.0
    assert requirement.table == "Table 2"
    assert requirement.column == "7-log"

    between = sous_vide.required_dwell("meat", 139.9)
    assert between is not None
    assert between.temp_f == 139
    assert between.seconds == 900.0

    faster = sous_vide.required_dwell("meat", 140)
    assert faster is not None
    assert faster.seconds == 720.0


def test_required_dwell_meat_zero_and_above_top():
    at_zero = sous_vide.required_dwell("meat", 158)
    assert at_zero is not None
    assert at_zero.seconds == 0.0

    above = sous_vide.required_dwell("meat", 200)
    assert above is not None
    assert above.seconds == 0.0
    assert above.temp_f >= 158


def test_required_dwell_poultry_columns_and_tables():
    chicken = sous_vide.required_dwell("chicken", 136)
    turkey = sous_vide.required_dwell("turkey", 136)

    assert chicken is not None
    assert turkey is not None
    assert chicken.temp_f == 136
    assert turkey.temp_f == 136
    assert chicken.table == "Table 3"
    assert turkey.table == "Table 4"
    assert chicken.column == "12% fat"
    assert turkey.column == "12% fat"
    assert chicken.seconds > 0
    assert turkey.seconds > 0

    chicken_top = sous_vide.required_dwell("chicken", 165)
    turkey_top = sous_vide.required_dwell("turkey", 165)
    assert chicken_top is not None
    assert turkey_top is not None
    assert chicken_top.seconds == 0.0
    assert turkey_top.seconds == 0.0


def test_required_dwell_other_poultry_uses_larger_value():
    chicken = sous_vide.required_dwell("chicken", 140)
    turkey = sous_vide.required_dwell("turkey", 140)
    other = sous_vide.required_dwell("other-poultry", 140)

    assert chicken is not None
    assert turkey is not None
    assert other is not None
    assert other.protein == "other-poultry"
    assert other.table == "Tables 3 and 4"
    assert other.column == "12% fat"
    assert other.seconds == max(chicken.seconds, turkey.seconds)


def test_required_dwell_below_table_other_and_unknown():
    assert sous_vide.required_dwell("meat", 129.9) is None
    assert sous_vide.required_dwell("chicken", 135.9) is None
    assert sous_vide.required_dwell("turkey", 135.9) is None
    assert sous_vide.required_dwell("other-poultry", 135.9) is None
    assert sous_vide.required_dwell("other", 140) is None
    with pytest.raises(ValueError, match="Unknown protein"):
        sous_vide.required_dwell("mystery", 140)


def test_format_dwell():
    assert sous_vide.format_dwell(0) == "no hold time (instant)"
    assert sous_vide.format_dwell(30) == "30 seconds"
    assert sous_vide.format_dwell(45.24) == "45.2 seconds"
    assert sous_vide.format_dwell(60) == "1 minute"
    assert sous_vide.format_dwell(90) == "1.5 minutes"
    assert sous_vide.format_dwell(7260) == "121 minutes"


def test_guess_protein_single_categories():
    assert sous_vide.guess_protein(_recipe(ingredients=[_ingredient("chicken breast")])) == "chicken"
    assert sous_vide.guess_protein(_recipe(ingredients=[_ingredient("beef steak")])) == "meat"
    assert sous_vide.guess_protein(_recipe(ingredients=[_ingredient("ground turkey")])) == "turkey"
    assert sous_vide.guess_protein(_recipe(ingredients=[_ingredient("duck breast")])) == "other-poultry"
    assert sous_vide.guess_protein(_recipe(ingredients=[_ingredient("pork chop")])) == "meat"


def test_guess_protein_skips_supporting_ingredients_and_ambiguity():
    broth_only = _recipe(ingredients=[_ingredient("chicken broth")])
    assert sous_vide.guess_protein(broth_only) is None

    mixed = _recipe(
        ingredients=[
            _ingredient("chicken broth"),
            _ingredient("chicken breast"),
        ]
    )
    assert sous_vide.guess_protein(mixed) == "chicken"

    ambiguous = _recipe(
        ingredients=[_ingredient("beef"), _ingredient("chicken")]
    )
    assert sous_vide.guess_protein(ambiguous) is None
    assert sous_vide.guess_protein(_recipe(ingredients=[_ingredient("mushrooms")])) is None


def test_is_sous_vide():
    by_info = _recipe(info={"Variant": "Sous vide"})
    by_title = _recipe(title="Weekend sous vide pork")
    plain = _recipe(title="Weekend pork")
    assert sous_vide.is_sous_vide(by_info)
    assert sous_vide.is_sous_vide(by_title)
    assert not sous_vide.is_sous_vide(plain)


def test_find_bath_plan_from_notes_fahrenheit_and_celsius():
    fahrenheit = _notes_recipe("140°F", "2 hours")
    plan = sous_vide.find_bath_plan(fahrenheit)
    assert plan is not None
    assert plan.temp_f == 140.0
    assert plan.minutes == 120.0
    assert plan.source == "notes-line"

    celsius = _notes_recipe("60°C", "90 minutes")
    celsius_plan = sous_vide.find_bath_plan(celsius)
    assert celsius_plan is not None
    assert celsius_plan.temp_f == 140.0
    assert celsius_plan.minutes == 90.0
    assert celsius_plan.source == "notes-line"


def test_find_bath_plan_notes_without_duration_and_out_of_range():
    recipe = _recipe(notes="Sous vide: 140°F")
    plan = sous_vide.find_bath_plan(recipe)
    assert plan is not None
    assert plan.minutes is None

    out_of_range = _recipe(notes="Sous vide: 300°F for 2 hours")
    assert sous_vide.find_bath_plan(out_of_range) is None


def test_find_bath_plan_from_instructions():
    recipe = _recipe(
        instructions=["Set the water bath to 140°F and cook for 2 hours."]
    )
    plan = sous_vide.find_bath_plan(recipe)
    assert plan is not None
    assert plan.temp_f == 140.0
    assert plan.minutes == 120.0
    assert plan.source == "instructions"


def test_find_bath_plan_instructions_celsius_and_combined_duration():
    recipe = _recipe(
        instructions=["Cook sous vide at 60°C for 1 hour 30 minutes."]
    )
    plan = sous_vide.find_bath_plan(recipe)
    assert plan is not None
    assert plan.temp_f == 140.0
    assert plan.minutes == 90.0


def test_find_bath_plan_duration_ranges_use_lower_end():
    hyphen = _recipe(
        instructions=["Set the water bath to 140°F and cook for 2-3 hours."]
    )
    en_dash = _recipe(
        instructions=["Set the water bath to 140°F and cook for 2\u20133 hours."]
    )
    to_range = _recipe(
        instructions=["Set the water bath to 140°F and cook for 2 to 3 hours."]
    )

    for recipe in (hyphen, en_dash, to_range):
        plan = sous_vide.find_bath_plan(recipe)
        assert plan is not None
        assert plan.minutes == 120.0


def test_find_bath_plan_multiple_instruction_temperatures():
    recipe = _recipe(
        instructions=[
            "Cook sous vide at 140°F, then finish it at 145°F for 2 hours."
        ]
    )
    assert sous_vide.find_bath_plan(recipe) is None


def test_check_recipe_requires_protein_choice():
    recipe = _notes_recipe("140°F")
    result = sous_vide.check_recipe(recipe, None)
    assert result.status == "not-checked"
    assert result.protein is None
    assert result.requirement is None
    assert result.messages == ("Choose the main protein to check this recipe.",)
    assert result.citation == sous_vide.CITATION


def test_check_recipe_other_protein_is_not_checked():
    recipe = _notes_recipe("140°F")
    result = sous_vide.check_recipe(recipe, "other")
    assert result.status == "not-checked"
    assert result.protein == "other"
    assert result.requirement is None
    assert any(
        "cover beef, pork, lamb, veal, chicken and turkey only" in message
        for message in result.messages
    )
    assert any("cannot check it" in message for message in result.messages)


def test_check_recipe_unknown_protein_raises():
    with pytest.raises(ValueError, match="Unknown protein"):
        sous_vide.check_recipe(_notes_recipe("140°F"), "mystery")


def test_check_recipe_no_plan():
    recipe = _recipe(instructions=["Roast until tender."])
    result = sous_vide.check_recipe(recipe, "chicken")
    assert result.status == "not-checked"
    assert result.plan is None
    assert result.requirement is None
    assert any("No water-bath temperature was found" in message for message in result.messages)
    assert any("Sous vide: 140°F for 2 hours" in message for message in result.messages)


def test_check_recipe_below_table():
    recipe = _notes_recipe("135°F", "2 hours", "chicken breast")
    result = sous_vide.check_recipe(recipe, "chicken")
    assert result.status == "below-table"
    assert result.plan is not None
    assert result.plan.temp_f == 135.0
    assert result.requirement is None

    joined = "\n".join(result.messages)
    assert "135°F" in joined
    assert "Table 3" in joined
    assert "136°F" in joined
    assert "no USDA time" in joined
    assert "cannot check it" in joined
    assert "starts only once the center" in joined
    assert "6 hours or less" in joined


def test_check_recipe_too_short():
    recipe = _notes_recipe("140°F", "5 minutes")
    result = sous_vide.check_recipe(recipe, "meat")
    assert result.status == "too-short"
    assert result.requirement is not None
    assert result.requirement.temp_f == 140
    assert result.requirement.seconds == 720.0

    joined = "\n".join(result.messages)
    assert "shorter than the 12 minutes the table needs at 140°F" in joined
    assert "even before the center has heated up" in joined
    assert "starts only once the center" in joined
    assert "does not estimate it" in joined
    assert "thermometer in the thickest part" in joined


def test_check_recipe_dwell():
    recipe = _notes_recipe("140°F", "2 hours")
    result = sous_vide.check_recipe(recipe, "meat")
    assert result.status == "dwell"
    assert result.requirement is not None
    assert result.requirement.table == "Table 2"

    joined = "\n".join(result.messages)
    assert "USDA FSIS Table 2 needs the center at 140°F or above for 12 minutes" in joined
    assert "does not confirm this recipe meets it" in joined
    assert "starts only once the center" in joined
    assert "Keep the total time the food spends between 50°F and 130°F to 6 hours or less" in joined


def test_check_recipe_dwell_without_time_to_compare():
    recipe = _recipe(notes="Sous vide: 140°F", info={"Variant": "Sous vide"})
    result = sous_vide.check_recipe(recipe, "meat")
    assert result.status == "dwell"
    assert result.plan is not None
    assert result.plan.minutes is None
    assert any("gives no time to compare" in message for message in result.messages)


def test_check_recipe_long_low_bath_come_up_note():
    recipe = _notes_recipe("130°F", "7 hours")
    result = sous_vide.check_recipe(recipe, "meat")
    assert result.status == "dwell"
    joined = "\n".join(result.messages)
    assert "never rises above 130°F" in joined
    assert "longer than 6 hours goes over that limit" in joined


def test_check_messages_never_use_approval_words():
    recipes = [
        (_notes_recipe("140°F"), None),
        (_notes_recipe("140°F"), "other"),
        (_recipe(instructions=["Roast."]), "chicken"),
        (_notes_recipe("135°F", "2 hours", "chicken breast"), "chicken"),
        (_notes_recipe("140°F", "5 minutes"), "meat"),
        (_notes_recipe("140°F", "2 hours"), "meat"),
    ]
    for recipe, protein in recipes:
        result = sous_vide.check_recipe(recipe, protein)
        joined = "\n".join(result.messages).casefold()
        assert "safe" not in joined
        assert "guaranteed" not in joined
        assert "pasteurized" not in joined


def test_prompt_guidance_meat_content_and_order():
    text = sous_vide.prompt_guidance("1.5", "meat")
    expected_in_order = [
        "The cut thickness is 1.5 inches.",
        "water-bath temperature and time",
        "finishing or searing",
        "at least 130°F, the lowest temperature in the USDA FSIS table for beef, pork, lamb or veal",
        "dwell times begin only once the center",
        "Keep the total time the food spends between 50°F and 130°F to 6 hours or less",
        "pasteurization depends on thickness, temperature and time",
        "thermometer in the thickest part",
        'add one line exactly like "Sous vide: 140°F for 2 hours"',
    ]
    positions = [text.index(fragment) for fragment in expected_in_order]
    assert positions == sorted(positions)


def test_prompt_guidance_chicken_other_and_none():
    chicken = sous_vide.prompt_guidance("2", "chicken")
    assert "at least 136°F, the lowest temperature in the USDA FSIS table for chicken" in chicken

    for protein in (None, "other"):
        text = sous_vide.prompt_guidance("2", protein)
        assert "The USDA FSIS tables cover beef, pork, lamb, veal, chicken and turkey only." in text
        assert "at least" not in text


def test_prompt_guidance_unknown_protein_raises():
    with pytest.raises(ValueError, match="Unknown protein"):
        sous_vide.prompt_guidance("1.5", "mystery")
