import pytest
from fastapi.testclient import TestClient

from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.prompts import conversion_prompt
from recipeinator.sous_vide import check_recipe, guess_protein, is_sous_vide
from recipeinator.store import open_store
from recipeinator.web import create_app


def _recipe(
    recipe_id="sv-chicken-test",
    title="Sous vide chicken test",
    ingredient_names=("chicken breast",),
    notes=None,
    instructions=None,
):
    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info={"Servings": "4"},
        ingredients=[
            Ingredient(amount="1", unit="lb", name=name, preparation=None)
            for name in ingredient_names
        ],
        instructions=instructions or ["Cook it gently and serve."],
        story=None,
        picture=None,
        notes=notes,
        source_note=None,
        ingredient_groups={},
        instruction_groups={},
    )


def _client(tmp_path, recipes):
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as store:
        for recipe in recipes:
            problems = store.add_markdown(render_markdown(recipe))
            assert not problems
    return TestClient(create_app(db_path))


def _check_section(html):
    start = html.index('id="sous-vide-check"')
    end = html.index("</section>", start)
    return html[start:end]


def test_conversion_prompt_guidance_for_chicken():
    recipe = _recipe(title="Chicken plate")
    prompt = conversion_prompt(
        recipe, "sous-vide", thickness="1.5", protein="chicken"
    )
    text = prompt.text
    assert "1.5 inches" in text
    assert "USDA" in text
    assert "pasteurization" in text
    assert (
        "Use a water-bath temperature of at least 136°F, the lowest "
        "temperature in the USDA FSIS table for chicken." in text
    )
    pieces = [
        "The cut thickness is 1.5 inches.",
        "Use a water-bath temperature of at least 136°F",
        "dwell times begin only once the center of the food reaches",
        "Keep the total time the food spends between 50°F and 130°F to 6 hours or less.",
        "Remind the cook that pasteurization depends on thickness, temperature and time",
        'In the Notes section, after the changes list, add one line exactly like "Sous vide: 140°F for 2 hours"',
    ]
    positions = [text.index(piece) for piece in pieces]
    assert positions == sorted(positions)


def test_conversion_prompt_without_covered_protein():
    recipe = _recipe(title="Chicken plate")
    for protein in (None, "other"):
        text = conversion_prompt(
            recipe, "sous-vide", thickness="1.5", protein=protein
        ).text
        assert (
            "The USDA FSIS tables cover beef, pork, lamb, veal, chicken and "
            "turkey only." in text
        )
        assert "water-bath temperature of at least" not in text


def test_conversion_prompt_unknown_protein_raises_for_sous_vide():
    recipe = _recipe(title="Chicken plate")
    with pytest.raises(ValueError):
        conversion_prompt(recipe, "sous-vide", thickness="1.5", protein="bogus")


def test_conversion_prompt_ignores_protein_for_other_methods():
    recipe = _recipe(title="Chicken plate")
    text = conversion_prompt(recipe, "grill", protein="meat").text
    assert "water-bath temperature of at least" not in text
    assert "cut thickness is" not in text


def test_guess_and_detection_helpers():
    chicken = _recipe(ingredient_names=("chicken breast",))
    assert guess_protein(chicken) == "chicken"
    mixed = _recipe(ingredient_names=("chicken breast", "beef steak"))
    assert guess_protein(mixed) is None
    broth_only = _recipe(ingredient_names=("chicken broth",))
    assert guess_protein(broth_only) is None
    assert is_sous_vide(_recipe(title="Sous vide chicken test"))
    assert not is_sous_vide(_recipe(title="Roast chicken test"))


def test_check_recipe_statuses():
    dwell = check_recipe(
        _recipe(notes="Sous vide: 150°F for 2 hours"), "chicken"
    )
    assert dwell.status == "dwell"
    assert dwell.requirement is not None
    assert dwell.requirement.table == "Table 3"
    assert dwell.requirement.column == "12% fat"

    short = check_recipe(
        _recipe(notes="Sous vide: 136°F for 1 minute"), "chicken"
    )
    assert short.status == "too-short"
    assert short.requirement is not None
    assert short.requirement.temp_f == 136

    below = check_recipe(
        _recipe(notes="Sous vide: 130°F for 2 hours"), "chicken"
    )
    assert below.status == "below-table"
    assert below.requirement is None
    assert "136°F" in " ".join(below.messages)

    other = check_recipe(_recipe(notes="Sous vide: 150°F for 2 hours"), "other")
    assert other.status == "not-checked"
    assert "cannot check it" in " ".join(other.messages)

    no_plan = check_recipe(_recipe(), "chicken")
    assert no_plan.status == "not-checked"
    assert "No water-bath temperature was found" in " ".join(no_plan.messages)

    unchosen = check_recipe(_recipe(notes="Sous vide: 150°F for 2 hours"), None)
    assert unchosen.status == "not-checked"
    assert "Choose the main protein" in " ".join(unchosen.messages)

    for result in (dwell, short, below, other, no_plan, unchosen):
        assert "safe" not in " ".join(result.messages).casefold()


def test_prompt_page_protein_guess_and_explicit_choice(tmp_path):
    recipe = _recipe(recipe_id="sv-chicken-test", title="Chicken plate")
    client = _client(tmp_path, [recipe])

    guessed = client.get(
        "/recipes/sv-chicken-test/prompt",
        params={"kind": "convert", "method": "sous-vide", "thickness": "1.5"},
    )
    assert guessed.status_code == 200
    assert 'Main protein (for sous vide)' in guessed.text
    assert '<select name="protein">' in guessed.text
    assert 'value="chicken" selected' in guessed.text
    assert "at least 136°F" in guessed.text
    assert 'name="protein" value="chicken"' in guessed.text

    explicit = client.get(
        "/recipes/sv-chicken-test/prompt",
        params={
            "kind": "convert",
            "method": "sous-vide",
            "thickness": "1.5",
            "protein": "meat",
        },
    )
    assert explicit.status_code == 200
    assert 'value="meat" selected' in explicit.text
    assert "at least 130°F" in explicit.text
    assert "for beef, pork, lamb or veal" in explicit.text


def test_prompt_page_unknown_protein_is_400(tmp_path):
    client = _client(tmp_path, [_recipe(recipe_id="sv-chicken-test")])
    response = client.get(
        "/recipes/sv-chicken-test/prompt", params={"protein": "bogus"}
    )
    assert response.status_code == 400
    assert "Unknown protein" in response.text


def test_recipe_detail_shows_check_section(tmp_path):
    recipe = _recipe(
        recipe_id="sv-dwell-test", notes="Sous vide: 150°F for 2 hours"
    )
    client = _client(tmp_path, [recipe])
    response = client.get("/recipes/sv-dwell-test")
    assert response.status_code == 200
    section = _check_section(response.text)
    assert 'data-status="dwell"' in section
    assert "Sous vide check (USDA FSIS table)" in section
    assert "Table 3" in section
    assert "150°F" in section
    assert "FSIS-GD-2021-14" in section
    assert 'value="chicken" selected' in section
    assert "safe" not in section.casefold()


def test_recipe_detail_below_table_and_too_short(tmp_path):
    below = _recipe(
        recipe_id="sv-below-test",
        title="Sous vide chicken below test",
        notes="Sous vide: 130°F for 2 hours",
    )
    short = _recipe(
        recipe_id="sv-short-test",
        title="Sous vide chicken short test",
        notes="Sous vide: 136°F for 1 minute",
    )
    client = _client(tmp_path, [below, short])

    below_response = client.get("/recipes/sv-below-test")
    assert below_response.status_code == 200
    assert 'data-status="below-table"' in _check_section(below_response.text)

    short_response = client.get("/recipes/sv-short-test")
    assert short_response.status_code == 200
    assert 'data-status="too-short"' in _check_section(short_response.text)


def test_recipe_detail_other_protein_and_unknown_protein(tmp_path):
    recipe = _recipe(
        recipe_id="sv-other-test", notes="Sous vide: 150°F for 2 hours"
    )
    client = _client(tmp_path, [recipe])

    other = client.get("/recipes/sv-other-test", params={"protein": "other"})
    assert other.status_code == 200
    section = _check_section(other.text)
    assert 'data-status="not-checked"' in section
    assert "tables cover beef, pork, lamb, veal, chicken and turkey only" in section

    bad = client.get("/recipes/sv-other-test", params={"protein": "bogus"})
    assert bad.status_code == 400
    assert "Unknown protein" in bad.text


def test_recipe_detail_keeps_scale_in_check_form(tmp_path):
    recipe = _recipe(
        recipe_id="sv-scale-test", notes="Sous vide: 150°F for 2 hours"
    )
    client = _client(tmp_path, [recipe])
    response = client.get(
        "/recipes/sv-scale-test", params={"scale": "2", "protein": "chicken"}
    )
    assert response.status_code == 200
    section = _check_section(response.text)
    assert 'name="scale" value="2"' in section
    assert 'data-status="dwell"' in section


def test_recipe_detail_non_sous_vide_shows_nothing_extra(tmp_path):
    recipe = _recipe(recipe_id="plain-chicken-test", title="Roast chicken test")
    client = _client(tmp_path, [recipe])
    response = client.get("/recipes/plain-chicken-test")
    assert response.status_code == 200
    assert 'id="sous-vide-check"' not in response.text
    assert "Sous vide check (USDA FSIS table)" not in response.text
